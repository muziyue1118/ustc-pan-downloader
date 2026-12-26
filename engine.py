"""File planning and verified downloads. No network writes or credential storage."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha1, sha256
from itertools import islice
import errno
import ntpath
import os
import shutil
import stat
import tempfile
import threading
import time

from models import Cancelled, LoginRequired, Plan, Problem, Progress, Result, Snapshot, noop


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """Local version approved by the user. Size and time alone cannot identify edits."""
    size: int
    mtime_ns: int
    digest: bytes
    identity: tuple

    @property
    def mtime(self):
        return self.mtime_ns // 1_000_000_000


def _cancel(stop):
    if stop.is_set():
        raise Cancelled("任务已暂停。")


def _reason(exc):
    if isinstance(exc, Problem):
        return str(exc)
    if isinstance(exc, FileExistsError):
        return "目标已存在或刚刚出现，请重新检查。"
    if isinstance(exc, FileNotFoundError):
        return "文件或目录已移动，请重新检查。"
    if getattr(exc, 'winerror', None) in (39, 112) or getattr(exc, 'errno', None) == errno.ENOSPC:
        return "磁盘空间不足，请释放空间后重试。"
    if getattr(exc, 'winerror', None) in (32, 33):
        return "文件正被占用，请关闭相关程序后重试。"
    if isinstance(exc, PermissionError):
        return "没有访问权限，或文件已被其他程序占用。"
    if isinstance(exc, OSError):
        return exc.strerror or "读写磁盘失败。"
    # Avoid rendering network exceptions containing signed URLs.
    return "处理失败，请重试。"


def _map_bounded(func, items, workers, stop):
    """Bound pending jobs even for a collection with hundreds of thousands of files."""
    iterator = iter(items)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="USTC-io") as pool:
        try:
            while True:
                _cancel(stop)
                futures = [pool.submit(func, item) for item in islice(iterator, 384)]
                if not futures:
                    return
                for fut in as_completed(futures):
                    yield fut.result()
        except BaseException:
            stop.set()
            raise


class _Meter:
    def __init__(self, progress, label, total, size):
        self.callback, self.label, self.total, self.size = progress, label, total, size
        self.count = self.done = self.received = self.last = 0
        self.inflight = {}
        self.lock = threading.Lock()
        self.add(force=True)

    def add(self, count=0, size=0, received=0, force=False, item=None):
        with self.lock:
            self.count += count
            self.done += size
            self.received += received
            # A single multi-gigabyte file should advance the byte progress
            # while it is in flight, without counting it twice on verification.
            if item is not None:
                if count:
                    self.inflight.pop(item, None)
                else:
                    self.inflight[item] = self.inflight.get(item, 0) + received
            now = time.monotonic()
            if force or now - self.last >= .2:
                self.last = now
                seen = min(self.size, self.done + sum(self.inflight.values()))
                self.callback(self.label, self.count, self.total, seen, self.size, self.received)


# Remote paths are relative to the library. Backslashes, ADS, device names,
# empty components, parent traversal and ambiguous trailing dots are invalid.
def _validate(rel):
    if not rel or "\\" in rel or ":" in rel or "\0" in rel or ntpath.isreserved(rel):
        raise Problem("名称在 Windows 中不可用，请在云端改名后重试。")
    for part in rel.split("/"):
        if part in ("", ".", "..") or len(part.encode("utf-16-le")) > 510:
            raise Problem("路径包含无效或过长的名称。")


def _nt(path):
    if os.name != 'nt':
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _root_path(path):
    raw = os.fspath(path)
    if not raw or not os.path.isabs(raw) or "\x00" in raw:
        raise Problem("请选择完整的本地保存路径。")
    if os.name == "nt" and raw.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\", "\\??\\")):
        raise Problem("请选择常规文件夹，不能使用设备路径。")
    root = os.path.abspath(raw)
    if os.name == "nt" and ntpath.isreserved(root):
        raise Problem("本地保存路径包含 Windows 不支持的名称。")
    return root


def _join(root, rel):
    return os.path.join(root, rel.replace("/", os.sep)) if rel else root


def _key(rel):
    return rel.upper()


def _lstat(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise Problem("路径包含链接、目录联接或重解析点，为保护本地文件已跳过。")
    return st


def _dir(path, create=False):
    st = _lstat(path)
    created = False
    if st is None:
        if not create:
            return None
        try:
            os.mkdir(path)
            created = True
        except FileExistsError:
            pass
        st = _lstat(path)
    if st is None or not stat.S_ISDIR(st.st_mode):
        raise Problem("需要文件夹的位置存在同名文件。")
    return created


def _ancestors(folder, create=False, required=False):
    """Walk from the volume root down, including ancestors above the chosen folder."""
    chain = []
    while True:
        chain.append(folder)
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    for path in reversed(chain):
        if _dir(path, create) is None:
            if required:
                raise Problem("目标目录已移动，请重新检查。")
            return


def _layout(snap, stop, errors):
    """Derive missing parent entries and quarantine ambiguous paths on both sides."""
    dirs = dict(snap.dirs)
    dirs.pop("", None)
    names = {}
    for path in (*dirs, *snap.files):
        _cancel(stop)
        try:
            _validate(path)
        except (Problem, UnicodeError) as exc:
            errors[path] = _reason(exc)
            continue
        parent = path.rpartition("/")[0]
        while parent and parent not in dirs:
            dirs[parent] = 0
            parent = parent.rpartition("/")[0]

    for path in (*dirs, *snap.files):
        _cancel(stop)
        if path in errors:
            continue
        previous = names.setdefault(_key(path), path)
        if previous != path or path in dirs and path in snap.files:
            errors[previous] = errors[path] = "多个云端路径对应同一个 Windows 文件名。"
    return sorted(dirs, key=lambda s: s.count("/")), set(names)


def _check_entry(snap, name, entry):
    blocks = snap.blocks.get(entry.oid)
    sizes = snap.lengths(entry)
    if (entry.path != name or entry.is_dir or entry.size < 0 or blocks is None
            or len(blocks) != len(sizes) or sum(sizes) != entry.size or any(n <= 0 for n in sizes)):
        raise Problem("云端分块清单不完整，请刷新重试。")


def _regular(path):
    st = _lstat(path)
    if st is not None and not stat.S_ISREG(st.st_mode):
        raise Problem("文件位置存在同名文件夹或特殊文件。")
    return st


def _local(path, snap, entry, stop):
    """Return None for a missing file, True for a match, or a conflict fingerprint."""
    before = _regular(path)
    if before is None:
        return None
    size = before.st_size
    matched = size == entry.size
    digest = sha256()
    with open(path, "rb") as f:
        if matched:
            for n, bid in zip(snap.lengths(entry), snap.blocks[entry.oid], strict=True):
                _cancel(stop)
                data = f.read(n)
                if len(data) != n or sha1(data).hexdigest() != bid:
                    matched = False
                digest.update(data)
            if f.read(1):
                raise Problem("读取期间文件已变化，请重新检查。")
        else:
            while True:
                _cancel(stop)
                data = f.read(2**20)
                if not data:
                    break
                digest.update(data)
        fst = os.fstat(f.fileno())
    after = _regular(path)
    if (after is None or size != after.st_size or size != fst.st_size
            or before.st_mtime_ns != after.st_mtime_ns or fst.st_mtime_ns != after.st_mtime_ns):
        raise Problem("读取期间文件已变化，请重新检查。")
    if matched:
        return True
    return Fingerprint(size, fst.st_mtime_ns, digest.digest(), (fst.st_dev, fst.st_ino))


def preview(snapshot: Snapshot, root: str, stop: threading.Event, progress: Progress = noop) -> Plan:
    """Read-only comparison. No folders or files are created at this stage."""
    _cancel(stop)
    root = _root_path(root)
    plan = Plan(snapshot, root)
    base = _nt(root)
    try:
        _ancestors(base)
    except OSError as exc:
        raise Problem(_reason(exc)) from exc
    progress("检查保存路径", 0, 0, 0, 0, 0)
    folders, _ = _layout(snapshot, stop, plan.errors)
    absent = set()
    for name in folders:
        _cancel(stop)
        if name in plan.errors:
            continue
        parent = name.rpartition("/")[0]
        if parent in plan.errors:
            plan.errors[name] = "上级目录不可用。"
            continue
        try:
            if parent in absent or _dir(_join(base, name)) is None:
                absent.add(name)
        except (Problem, OSError) as exc:
            plan.errors[name] = _reason(exc)

    def compare(item):
        _cancel(stop)
        name, entry = item
        if name in plan.errors:
            return name, None, plan.errors[name]
        parent = name.rpartition("/")[0]
        if parent in plan.errors:
            return name, None, "上级目录不可用。"
        try:
            _check_entry(snapshot, name, entry)
            info = None if parent in absent else _local(_join(base, name), snapshot, entry, stop)
            return name, info, None
        except Cancelled:
            raise
        except (OSError, Problem, ValueError) as exc:
            return name, None, _reason(exc)

    meter = _Meter(progress, "核对本地文件", len(snapshot.files), sum(e.size for e in snapshot.files.values()))
    for name, info, error in _map_bounded(compare, snapshot.files.items(), 5, stop):
        if error:
            plan.errors[name] = error
        elif info is None:
            plan.missing.append(name)
        elif info is True:
            plan.same.append(name)
        else:
            plan.conflicts[name] = info
        meter.add(1, snapshot.files[name].size)
    meter.add(force=True)
    return plan



class _LoginGate:
    def __init__(self, plan, cloud, stop):
        self.account, self.cloud, self.stop = plan.account, cloud, stop
        self.lock = threading.Lock()
        self.checked = 0.0
        self.error = None

    def __call__(self, force=False):
        with self.lock:
            if self.error:
                raise self.error
            _cancel(self.stop)
            if self.account and self.cloud.account != self.account:
                raise LoginRequired("账号已切换，请重新选择资料库并核对保存位置。")
            if force or time.monotonic() - self.checked > 1.5:
                try:
                    self.cloud.check_account()
                except LoginRequired as exc:
                    self.error = exc
                    self.stop.set()
                    raise
                self.checked = time.monotonic()


def _copy_path(name, root, reserved, stop):
    parent, _, leaf = name.rpartition("/")
    stem, ext = ntpath.splitext(leaf)
    date = datetime.now().strftime("%Y%m%d")
    for i in range(1, 10001):
        _cancel(stop)
        tag = f"（云端 {date}）" if i == 1 else f"（云端 {date}-{i}）"
        # Truncate only our new copy's name. Never silently rename the original.
        if len((tag + ext).encode("utf-16-le")) >= 506:
            ext = ""
        while len((stem + tag + ext).encode("utf-16-le")) > 510:
            stem = stem[:-1]
        candidate = (parent + "/" if parent else "") + stem + tag + ext
        key = _key(candidate)
        if key not in reserved and not os.path.lexists(_join(root, candidate)):
            reserved.add(key)
            return candidate
    raise Problem("未找到可用的另存文件名，请更换目录。")


def _publish(tmp, dst, replace):
    if replace:
        os.replace(tmp, dst)
    elif os.name == "nt":
        # Windows MoveFile refuses to replace an existing target.
        os.rename(tmp, dst)
    else:
        os.link(tmp, dst)
        os.unlink(tmp)


def _copy_verified(src, out, snap, entry, gate):
    """Reuse a duplicate only if every block still matches the selected snapshot."""
    try:
        _ancestors(os.path.dirname(src), required=True)
        info = _regular(src)
        if info is None or info.st_size != entry.size:
            return False
        with open(src, 'rb') as f:
            for length, bid in zip(snap.lengths(entry), snap.blocks[entry.oid], strict=True):
                gate()
                data = f.read(length)
                if len(data) != length or sha1(data).hexdigest() != bid:
                    return False
                out.write(data)
            return not f.read(1)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise
        return False
    except (LoginRequired, Cancelled):
        raise
    except Problem:
        return False


def _download_one(plan, cloud, gate, meter, source, target, existing):
    snap, stop = plan.snapshot, gate.stop
    entry = snap.files[source]
    dst = _join(_nt(plan.root), target)
    parent = os.path.dirname(dst)
    approved = plan.conflicts.get(source) if source == target else None
    if approved is not None and plan.actions.get(source) != "overwrite":
        raise Problem("未授权覆盖此文件。")
    gate()
    _ancestors(parent, required=True)
    if approved is None and _regular(dst) is not None:
        raise Problem("预览后出现同名文件，请重新检查。")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', prefix='.ustc-', suffix='.part',
                                         dir=parent, delete=False) as out:
            tmp = out.name
            if not existing or not _copy_verified(existing, out, snap, entry, gate):
                out.seek(0)
                out.truncate()
                for length, bid in zip(snap.lengths(entry), snap.blocks[entry.oid], strict=True):
                    gate()
                    data = cloud.block(snap.repo, bid, stop)
                    meter.add(received=len(data), item=source)
                    gate()
                    if len(data) != length or sha1(data).hexdigest() != bid:
                        raise Problem("下载的数据块校验失败，请重试。")
                    out.write(data)
            if out.tell() != entry.size:
                raise Problem("文件大小与云端不一致。")
        if _local(tmp, snap, entry, stop) is not True:
            raise Problem("本地文件校验失败，请重试。")
        if entry.mtime:
            os.utime(tmp, (entry.mtime, entry.mtime))
        gate()
        _ancestors(parent, required=True)
        if approved is not None:
            if _local(dst, snap, entry, stop) != approved:
                raise Problem("预览后本地文件已变化，已保留原件。请重新检查。")
        gate(force=approved is not None)
        _publish(tmp, dst, approved is not None)
        tmp = None
        return dst
    finally:
        if tmp:
            try:
                _ancestors(parent, required=True)
                os.unlink(tmp)
            except (OSError, Problem):
                pass


def _run(plan, cloud, stop, progress, result):
    gate = _LoginGate(plan, cloud, stop)
    gate(force=True)
    snap, root = plan.snapshot, _nt(_root_path(plan.root))
    progress("检查云端版本", 0, 0, 0, 0, 0)
    if cloud.head(snap.repo) != snap.head:
        raise Problem("云端版本已更新，请重新检查下载内容。")
    folder_names, reserved = _layout(snap, stop, result.failed)
    tasks = defaultdict(list)
    total = required = 0
    for name in (*plan.missing, *plan.conflicts):
        _cancel(stop)
        if name in result.failed:
            continue
        entry = snap.files[name]
        target = name
        if name in plan.conflicts:
            action = plan.actions.get(name, "skip")
            if action == "copy":
                try:
                    target = _copy_path(name, root, reserved, stop)
                except Cancelled:
                    raise
                except (Problem, OSError) as exc:
                    result.failed[name] = _reason(exc)
                    continue
            elif action != "overwrite":
                result.skipped += 1
                continue
        tasks[entry.oid].append((name, target))
        total += 1
        required += entry.size

    # Check before making the directory tree. An overwrite only needs room for
    # its staging copy plus growth, so do not sum all original sizes as overhead.
    gate()
    closest = root
    while not os.path.isdir(closest):
        parent = os.path.dirname(closest)
        if parent == closest:
            raise Problem("无法访问该磁盘，请重新选择保存位置。")
        closest = parent
    space = shutil.disk_usage(closest).free
    reclaimable = [min(snap.files[p].size, fp.size) for p, fp in plan.conflicts.items()
                   if plan.actions.get(p) == "overwrite" and p not in result.failed]
    estimate = required - sum(reclaimable) + sum(sorted(reclaimable, reverse=True)[:10])
    if estimate > space:
        raise Problem(f"磁盘可用空间不足。预计需要 {estimate / 1e9:.2f} GB，可用 {space / 1e9:.2f} GB。")

    _ancestors(root, create=True)
    made = []
    folders = _Meter(progress, "创建文件夹", len(folder_names), 0)
    for name in folder_names:
        gate()
        if name not in result.failed:
            parent = name.rpartition("/")[0]
            if parent in result.failed:
                result.failed[name] = "上级目录不可用。"
            else:
                try:
                    path = _join(root, name)
                    _ancestors(os.path.dirname(path), required=True)
                    if _dir(path, create=True):
                        made.append(name)
                except (OSError, Problem) as exc:
                    result.failed[name] = _reason(exc)
        folders.add(count=1)
    folders.add(force=True)

    reuse = {}
    for name in plan.same:
        entry = snap.files[name]
        if entry.oid in tasks:
            reuse.setdefault(entry.oid, _join(root, name))
    meter = _Meter(progress, "下载并校验", total, required)
    lock = threading.Lock()

    def group(oid):
        existing = reuse.get(oid)
        for name, target in tasks[oid]:
            gate()
            entry = snap.files[name]
            try:
                if name.rpartition("/")[0] in result.failed:
                    raise Problem("上级目录不可用。")
                existing = _download_one(plan, cloud, gate, meter, name, target, existing)
                with lock:
                    result.written += 1
                    result.verified += 1
                    if target != name:
                        result.copies[name] = target
            except (Cancelled, LoginRequired):
                raise
            except (Problem, OSError, ValueError, OverflowError) as exc:
                with lock:
                    result.failed[name] = _reason(exc)
            meter.add(count=1, size=entry.size, item=name)

    try:
        # Start large jobs early, so the last few small files are not stuck behind them.
        ordered = sorted(tasks, key=lambda oid: -snap.files[tasks[oid][0][0]].size)
        try:
            for _ in _map_bounded(group, ordered, 10, stop):
                pass
        except Cancelled:
            # A parallel transfer could see the pause flag before the thread
            # that originally detected the expired account reaches the caller.
            if gate.error:
                raise gate.error
            raise
        gate(force=True)
        try:
            result.changed = cloud.head(snap.repo) != snap.head
        except (Cancelled, LoginRequired):
            raise
        except Problem:
            result.changed = True
        # Only restore times for new folders, never retime an existing local folder.
        for name in reversed(made):
            _cancel(stop)
            stamp = snap.dirs.get(name)
            if stamp:
                try:
                    folder = _join(root, name)
                    _ancestors(folder, required=True)
                    os.utime(folder, (stamp, stamp))
                except (OSError, Problem, OverflowError, ValueError):
                    result.failed[name] = "无法恢复目录修改时间。"
    finally:
        result.received = meter.received
        meter.add(force=True)


def execute(plan: Plan, cloud, stop: threading.Event, progress: Progress = noop) -> Result:
    """Apply the user's batch decisions. Files skipped by policy remain untouched."""
    result = Result(same=len(plan.same), failed=plan.errors.copy())
    try:
        _run(plan, cloud, stop, progress, result)
    except Cancelled:
        result.cancelled = True
    except OSError as exc:
        raise Problem(_reason(exc)) from exc
    return result
