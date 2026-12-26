"""Conservative, one-way sync of one library into a single bound directory.

Only a verified local version may serve as a baseline for an automatic
replacement.  Cloud deletions drop their baseline and never delete local data.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import zlib

import engine
from models import Cancelled, Entry, LoginRequired, Problem, Progress, Repo, Snapshot, noop


@dataclass(slots=True)
class SyncResult:
    head: str = ""
    total: int = 0
    written: int = 0
    conflicts: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    unchanged: bool = False
    changed: bool = False
    cancelled: bool = False


_STATE = "sync-v1.bin"
_CORRUPT = "同步记录损坏。为保护本地文件，已停止自动覆盖。请重新建立此同步任务。"
_WRONG_ROOT = "同步文件夹已移动、被替换或所在磁盘已变更，请重新确认保存位置。"
_CONFLICT = "本地文件与云端内容不同，已保留本地版本。请在下载预览中选择处理方式。"


def _identity(base):
    engine._ancestors(base, required=True)
    st = os.lstat(base)
    return [st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", 0)]


@contextmanager
def _exclusive(folder):
    """A nonblocking, cross-process lock. The OS releases it on process exit."""
    path = os.path.join(folder, "sync.lock")
    engine._regular(path)
    with open(path, "a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Problem("此同步任务已经在运行，请稍后再试。") from exc
        yield


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _read(path, binding):
    if engine._regular(path) is None:
        return None, None
    try:
        with open(path, "rb") as f:
            checksum = f.read(32)
            raw = f.readline()
            compressed = f.read()
        h = hashlib.sha256(raw)
        h.update(compressed)
        if h.digest() != checksum or not compressed:
            raise ValueError
        header = json.loads(raw)
        if header["schema"] != 1 or not isinstance(header["head"], str) or not header["head"]:
            raise ValueError
        if header["binding"] != binding:
            raise Problem("同步记录与当前账号、资料库或保存位置不符，请分别建立同步任务。")
        if (not isinstance(header["total"], int) or header["total"] < 0
                or not isinstance(header["conflicts"], dict) or not isinstance(header["errors"], dict)):
            raise ValueError
        return header, compressed
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError) as exc:
        raise Problem(_CORRUPT) from exc


def _decode(compressed):
    if compressed is None:
        return {}, {}, set()
    try:
        files, objects, folders = json.loads(zlib.decompress(compressed))
        if not isinstance(files, dict) or not isinstance(objects, dict) or not isinstance(folders, list):
            raise ValueError
        for oid in set(files.values()):
            size, blocks, lengths = objects[oid]
            if (not isinstance(size, int) or size < 0 or not isinstance(blocks, list)
                    or not isinstance(lengths, list) or len(blocks) != len(lengths)
                    or sum(lengths) != size or any(not isinstance(n, int) or n < 1 for n in lengths)
                    or any(not isinstance(b, str) or len(b) != 40 for b in blocks)):
                raise ValueError
        return files, objects, set(folders)
    except (ValueError, TypeError, KeyError, IndexError, UnicodeError, zlib.error) as exc:
        raise Problem(_CORRUPT) from exc


def _save(path, binding, root_id, result, baseline, objects, folders, guard):
    header = _encode({
        "schema": 1, "binding": binding, "root_id": root_id,
        "head": result.head, "total": result.total,
        "conflicts": result.conflicts, "errors": result.errors,
    }) + b"\n"
    body = zlib.compress(_encode([baseline, objects, list(folders)]), level=1)
    checksum = hashlib.sha256(header)
    checksum.update(body)
    folder = os.path.dirname(path)
    guard()
    engine._ancestors(folder, required=True)
    engine._regular(path)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix="sync-", suffix=".tmp",
                                         delete=False) as f:
            tmp = f.name
            f.write(checksum.digest())
            f.write(header)
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        guard()
        engine._ancestors(folder, required=True)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp:
            try:
                engine._ancestors(folder, required=True)
                os.unlink(tmp)
            except (OSError, Problem):
                pass


class _Bound:
    """Recheck the same destination volume and account throughout the engine run."""
    def __init__(self, cloud, account, base, root_id):
        self.cloud, self.account, self.base, self.root_id = cloud, account, base, root_id

    def check_account(self):
        self.cloud.check_account()
        if self.cloud.account != self.account:
            raise LoginRequired("云盘账号已变更，请重新登录原账号。")
        if _identity(self.base) != self.root_id:
            raise Problem(_WRONG_ROOT)

    def head(self, repo):
        return self.cloud.head(repo)

    def block(self, repo, bid, stop):
        return self.cloud.block(repo, bid, stop)


def _subset(snap, baseline, previous_dirs, pending, full, stop):
    if full:
        return snap
    # Validate the complete *remote* namespace first. A new case-only collision
    # with an unchanged file must not disappear when reducing the local scan.
    invalid = {}
    engine._layout(snap, stop, invalid)
    retry = pending.union(invalid)
    files = {n: e for n, e in snap.files.items()
             if baseline.get(n) != e.oid or n in retry}
    dirs = {n: t for n, t in snap.dirs.items() if n not in previous_dirs or n in retry}
    for n in list(files) + list(dirs):
        parent = n.rpartition("/")[0]
        while parent and parent not in dirs:
            dirs[parent] = snap.dirs.get(parent, 0)
            parent = parent.rpartition("/")[0]
    return Snapshot(snap.repo, snap.head, dirs, files, snap.blocks, snap.maps)


def _unchanged_local(base, name, old_oid, record, fp, stop):
    """Bind the proof of an old-version match to the exact pending fingerprint."""
    size, blocks, lengths = record
    if fp.size != size:
        return False
    path = engine._join(base, name)
    engine._ancestors(os.path.dirname(path), required=True)
    old = Entry(name, False, size, 0, old_oid)
    previous = Snapshot(None, "", {}, {name: old}, {old_oid: blocks}, {old_oid: lengths})
    if engine._local(path, previous, old, stop) is not True:
        return False
    # A local edit between preview and the baseline check must not turn an
    # unrelated preview fingerprint into an overwrite authorization. Compute
    # both the block digests and the preview digest from the *same* bytes.
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if ((st.st_dev, st.st_ino) != fp.identity or st.st_mtime_ns != fp.mtime_ns
                or st.st_size != fp.size):
            return False
        for length, bid in zip(lengths, blocks, strict=True):
            engine._cancel(stop)
            data = f.read(length)
            if len(data) != length or hashlib.sha1(data).hexdigest() != bid:
                return False
            digest.update(data)
        return not f.read(1) and digest.digest() == fp.digest


def _authorize(plan, baseline, old_objects, result, stop, progress):
    base = engine._nt(plan.root)
    meter = engine._Meter(progress, "核对上次同步版本", len(plan.conflicts), 0)
    for name, fp in plan.conflicts.items():
        engine._cancel(stop)
        oid = baseline.get(name)
        try:
            if (oid and oid != plan.snapshot.files[name].oid
                    and _unchanged_local(base, name, oid, old_objects[oid], fp, stop)):
                plan.actions[name] = "overwrite"
            else:
                result.conflicts[name] = _CONFLICT
        except Cancelled:
            raise
        except (OSError, Problem) as exc:
            plan.errors[name] = engine._reason(exc)
        meter.add(count=1)
    meter.add(force=True)


def _next_baseline(snap, plan, result, prior, old_objects, stop):
    """Advance only files known to match. Keep older versions for unresolved items."""
    updated, objects = {}, {}
    for name, entry in snap.files.items():
        engine._cancel(stop)
        if name in result.errors or name in result.conflicts or name not in plan.snapshot.files:
            oid = prior.get(name)
            if not oid:
                continue
            objects[oid] = old_objects[oid]
        else:
            oid = entry.oid
            if oid not in objects:
                objects[oid] = (entry.size, snap.blocks[oid], snap.lengths(entry))
        updated[name] = oid
    return updated, objects


def _sync(cloud, repo, root, folder, stop, progress, force, result):
    engine._cancel(stop)
    cloud.check_account()
    account = cloud.account
    if not account:
        raise LoginRequired("请先在科大云盘客户端中登录。")
    binding = [hashlib.sha256(account.encode()).hexdigest(), repo.id, os.path.normcase(root)]
    path = os.path.join(folder, _STATE)
    base = engine._nt(root)
    header, compressed = _read(path, binding)
    if header is not None:
        if not os.path.isdir(base) or _identity(base) != header.get("root_id"):
            raise Problem(_WRONG_ROOT)
        result.total = header["total"]
        result.conflicts = header["conflicts"].copy()
        result.errors = header["errors"].copy()

    progress("检查云端版本", 0, 0, 0, 0, 0)
    current_head = cloud.head(repo)
    engine._cancel(stop)
    if header and not force and not result.errors and current_head == header["head"]:
        cloud.check_account()
        if cloud.account != account:
            raise LoginRequired("云盘账号已切换，已暂停同步。")
        result.head, result.unchanged = current_head, True
        return
    baseline, objects, previous_dirs = _decode(compressed)
    del compressed
    pending = set(result.conflicts) | set(result.errors)
    snap = cloud.snapshot(repo, [""], stop, progress, cache_dir=Path(folder))
    if snap.repo.id != repo.id or not snap.head:
        raise Problem("云端资料库标识不一致，请刷新后重试。")
    engine._cancel(stop)
    result.head, result.total = snap.head, len(snap.files)
    result.conflicts, result.errors = {}, {}
    cloud.check_account()
    if cloud.account != account:
        raise LoginRequired("云盘账号已切换，已暂停同步。")
    engine._ancestors(base, create=header is None, required=True)
    root_id = header["root_id"] if header else _identity(base)
    bound = _Bound(cloud, account, base, root_id)
    bound.check_account()
    progress("整理需要核对的文件", 0, 0, 0, 0, 0)
    subset = _subset(snap, baseline, previous_dirs, pending, force or header is None, stop)
    plan = engine.preview(subset, root, stop, progress)
    plan.account = account
    if plan.conflicts:
        _authorize(plan, baseline, objects, result, stop, progress)
    bound.check_account()
    engine._cancel(stop)
    transferred = engine.execute(plan, bound, stop, progress)
    result.written = transferred.written
    result.changed = transferred.changed
    result.errors = transferred.failed.copy()
    if transferred.cancelled or stop.is_set():
        result.cancelled = True
        return
    # Never rely on a partial result to authorize replacements on the next run.
    scheduled = set(plan.missing) | {p for p, a in plan.actions.items() if a == "overwrite"}
    if transferred.verified != len(scheduled - result.errors.keys()):
        raise Problem("同步结果未能完整核验，保留上次记录，稍后可重试。")
    progress("保存本次同步记录", result.total, result.total, 0, 0, transferred.received)
    updated, metadata = _next_baseline(snap, plan, result, baseline, objects, stop)
    engine._cancel(stop)
    _save(path, binding, root_id, result, updated, metadata, snap.dirs, bound.check_account)


def sync_once(cloud, repo: Repo, root: str, state_dir: Path, stop: Event,
              progress: Progress = noop, force=False) -> SyncResult:
    """One non-destructive cloud-to-disk pass. True force rechecks all local files."""
    result = SyncResult()
    try:
        engine._cancel(stop)
        root = engine._root_path(root)
        state = engine._root_path(str(state_dir))
        try:
            common = os.path.normcase(os.path.commonpath([root, state]))
        except ValueError:  # different Windows volumes
            common = None
        if common in (os.path.normcase(root), os.path.normcase(state)):
            raise Problem("同步文件夹与工具记录目录不能互相包含。")
        engine._ancestors(engine._nt(root))
        folder = engine._nt(state)
        engine._ancestors(folder, create=True)
        with _exclusive(folder):
            _sync(cloud, repo, root, folder, stop, progress, force, result)
    except Cancelled:
        result.cancelled = True
    except OSError as exc:
        raise Problem(engine._reason(exc)) from exc
    return result
