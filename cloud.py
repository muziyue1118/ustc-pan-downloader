"""Read-only USTC Seafile connection. Authentication never leaves process memory."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
from threading import Event, Lock, local
import time
from urllib.parse import urlencode, urlsplit
from uuid import UUID
import zlib

import requests

from models import Cancelled, Entry, LoginRequired, Problem, Progress, Repo, Snapshot, noop

BASE = "https://pan.ustc.edu.cn/seafile"
ZERO = "0" * 40
LOGIN = "请先在科大云盘客户端登录，再刷新账号。"
ACCOUNT_CHANGE = "科大云盘账号或登录状态已改变，请刷新账号后重新核对文件。"
BAD_DATA = "云盘返回的数据不完整或格式异常，请刷新后重试。"
ENCRYPTED = "这是加密资料库，当前工具不处理解密。请在官方客户端中打开。"
NO_READ = "当前账号无权下载此内容，请在科大云盘中确认下载权限。"


def _local_volume(anchor):
    if os.name != "nt":
        return True
    from ctypes import windll
    # Removable, fixed, optical and RAM drives. Exclude mapped network drives.
    return windll.kernel32.GetDriveTypeW(anchor) in (2, 3, 5, 6)


def _client_file(path):
    """Reject remote/device paths before probing them, including indirect links."""
    raw = str(path).replace("/", "\\")
    if (not path.is_absolute() or raw.startswith(("\\\\", "\\??\\")) or ".." in path.parts
            or (os.name == "nt" and (not re.fullmatch("[a-zA-Z]:", path.drive)
                                      or ntpath.isreserved(path)))
            or not _local_volume(path.anchor)):
        raise LoginRequired("科大云盘的配置和账号数据必须位于本机绝对路径下。")
    for item in (*reversed(path.parents), path):
        try:
            st = item.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise LoginRequired("客户端配置目录或账号文件含链接，请改用本机目录。")
    return stat.S_ISREG(st.st_mode)


def _account():
    """Read only the currently active, automatically logged-in USTC account."""
    home = Path.home()
    config = home / "ustc_ccnet" / "seafile.ini"
    try:
        path = (Path(config.read_text(encoding="utf-8-sig").strip()) if _client_file(config)
                else home / "科大云盘" / "seafile-data")
        db = path / "accounts.db"
        if not _client_file(db):
            raise LoginRequired(LOGIN)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as con:
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            row = con.execute(
                "SELECT username, token, AutomaticLogin FROM Accounts "
                "WHERE rtrim(url,'/')=? ORDER BY lastVisited DESC LIMIT 1", (BASE,)
            ).fetchone()
    except (sqlite3.Error, OSError, ValueError, UnicodeError):
        raise LoginRequired("无法读取客户端登录状态。请打开科大云盘，确认已登录后重试。") from None
    if (not row or row[2] not in (1, "1") or not isinstance(row[0], str) or not row[0]
            or not isinstance(row[1], str) or not re.fullmatch(r"[!-~]+", row[1])):
        raise LoginRequired(LOGIN)
    return row[:2]


def _keep_headers(request):
    """Keep the app's explicit credentials instead of looking them up in .netrc."""
    return request


def _endpoint(path, library):
    """Only send auth headers to their corresponding fixed HTTPS API."""
    prefix = "/seafhttp/repo/" if library else "/api2/"
    if not isinstance(path, str) or not path.startswith(prefix):
        raise Problem(BAD_DATA)
    url = BASE + path
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "pan.ustc.edu.cn"
            or not parts.path.startswith("/seafile" + prefix)
            or not re.fullmatch(r"[/a-zA-Z0-9_-]+", parts.path)
            or "#" in path or "\\" in path or any(ord(c) < 32 for c in path)):
        raise Problem(BAD_DATA)
    return url


def _oid(ident: str) -> str:
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{40}", ident):
        raise Problem(BAD_DATA)
    return ident


def _repo_id(ident: str) -> str:
    try:
        return str(UUID(ident))
    except (ValueError, AttributeError, TypeError):
        raise Problem("资料库标识无效，请刷新资料库。") from None


def _component(name: str) -> str:
    if not isinstance(name, str) or name in {"", ".", ".."} or any(c in name for c in ("/", "\\", "\0")):
        raise Problem("遇到无法识别的文件名，已停止该次读取。")
    return name


def _parts(path: str):
    return [_component(p) for p in path.split("/")] if path else []


def _stop(stop: Event | None):
    if stop is not None and stop.is_set():
        raise Cancelled("操作已停止。")


def _data(buf: bytes):
    try:
        return json.loads(buf)
    except (ValueError, UnicodeError):
        raise Problem(BAD_DATA) from None


def _restricted(info):
    if info.get("encrypted"):
        raise Problem(ENCRYPTED)
    if info.get("permission", "r") not in ("r", "rw"):
        raise Problem(NO_READ)


def _trie(paths):
    """None marks selection of an entire subtree. Duplicate and nested selections coalesce."""
    if not paths:
        raise Problem("请选择要下载的资料库、文件夹或文件。")
    root = {}
    for path in paths:
        parts = _parts(path)
        if not parts:
            return None
        node = root
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if node is None:
                break
        if node is not None:
            node[parts[-1]] = None
    return root


def _parallel(fn, jobs, stop, workers=6):
    """Bound the number of outstanding network calls when cancelled."""
    jobs = iter(jobs)
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="cloud-meta")
    pending = deque()
    try:
        while True:
            _stop(stop)
            while len(pending) < 2 * workers:
                job = next(jobs, None)
                if job is None:
                    break
                pending.append(pool.submit(fn, job))
            if not pending:
                break
            yield pending.popleft().result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


class _MetadataCache:
    """Best-effort cache. The live, authorized root is always the trust anchor.

    Only store original Seafile filesystem objects and block lengths. Never
    cache HTTP responses, credentials, repository tokens or local files.
    """
    def __init__(self, directory, account, repo):
        self.db = None
        if directory is None:
            return
        try:
            folder = Path(directory)
            folder.mkdir(parents=True, exist_ok=True)
            key = hashlib.sha256((account + "/" + _repo_id(repo.id)).encode()).hexdigest()
            path = folder / f"fs-v1-{key}.sqlite3"
            if path.is_symlink() or (path.exists() and not path.is_file()):
                return
            self.db = sqlite3.connect(path, timeout=0.3)
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS objects "
                            "(id TEXT PRIMARY KEY, payload BLOB NOT NULL) WITHOUT ROWID")
        except (OSError, sqlite3.Error):
            self.close()

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def get(self, keys):
        if self.db is None or not keys:
            return {}
        try:
            slots = ",".join("?" for _ in keys)
            return dict(self.db.execute(
                f"SELECT id, payload FROM objects WHERE id IN ({slots})", list(keys)))
        except sqlite3.Error:
            self.close()
            return {}

    def put(self, rows):
        if self.db is not None and rows:
            try:
                with self.db:
                    self.db.executemany("INSERT OR REPLACE INTO objects VALUES (?,?)", rows)
            except sqlite3.Error:
                self.close()

    def reused(self, ids, missing, stop):
        if self.db is None:
            missing.extend(ids)
            return
        for start in range(0, len(ids), 256):
            _stop(stop)
            wanted = ids[start:start + 256]
            rows = self.get(wanted)
            found = {}
            for oid in wanted:
                raw = rows.get(oid)
                # Recompute the ID against the current parent's reference, not
                # against an identifier chosen by the local cache.
                if isinstance(raw, bytes) and hashlib.sha1(raw).hexdigest() == oid:
                    found[oid] = _data(raw)
                else:
                    missing.append(oid)
            if found:
                yield found

    def maps(self, ids, blocks, sizes, stop):
        # Unlike pack-fs objects, block lengths have no server-side object ID.
        # Bind a checksum to the file ID and verify count/size on every use.
        # File content is still checked against EACH verified block ID.
        found = {}
        for start in range(0, len(ids), 256):
            _stop(stop)
            wanted = ids[start:start + 256]
            rows = self.get(["m" + oid for oid in wanted])
            for oid in wanted:
                data = rows.get("m" + oid)
                if not isinstance(data, bytes) or len(data) <= 32:
                    continue
                raw = data[32:]
                if hashlib.sha256(oid.encode() + raw).digest() != data[:32]:
                    continue
                try:
                    values = _data(raw)
                except (Problem, RecursionError):
                    continue
                if _valid_lengths(values, blocks[oid], sizes[oid]):
                    found[oid] = values
        return found

    def save_maps(self, rows):
        payloads = []
        for oid, lengths in rows:
            raw = json.dumps(lengths, separators=(",", ":")).encode()
            payloads.append(("m" + oid, hashlib.sha256(oid.encode() + raw).digest() + raw))
        self.put(payloads)


def _valid_lengths(lengths, blocks, size):
    return (isinstance(lengths, list) and len(lengths) == len(blocks)
            and all(type(n) is int and n > 0 for n in lengths) and sum(lengths) == size)


class Cloud:
    def __init__(self):
        self._username, self._token = _account()
        self.account = hashlib.sha256((BASE + "\n" + self._username).encode()).hexdigest()
        self._tls = local()
        self._auth_lock = Lock()
        self._check_lock = Lock()
        self._last_check = 0.0
        self._tokens = {}
        account = self._api("/account/info/")
        if not isinstance(account, dict) or not account.get("email"):
            raise LoginRequired(LOGIN)
        if self._username not in (account.get("email"), account.get("login_id"), account.get("contact_email")):
            raise LoginRequired(ACCOUNT_CHANGE)
        self.label = str(account.get("name") or account.get("login_id") or self._username)

    def check_account(self):
        with self._check_lock:
            if _account() != (self._username, self._token):
                raise LoginRequired(ACCOUNT_CHANGE)
            self._last_check = time.monotonic()

    def _session(self):
        if not hasattr(self._tls, "session"):
            self._tls.session = requests.Session()
            self._tls.session.auth = _keep_headers
        return self._tls.session

    def _request(self, path, *, token=None, stop=None, payload=None):
        """Read via GET or a pack-fs POST. No redirects, no URLs with credentials."""
        url = _endpoint(path, token is not None)
        if token is not None and (not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token)):
            raise Problem(NO_READ)
        headers = {"Authorization": "Token " + (token or self._token)}
        if token:
            headers["Seafile-Repo-Token"] = token
        method = "GET" if payload is None else "POST"
        for attempt in range(4):
            _stop(stop)
            if time.monotonic() - self._last_check > 2:
                self.check_account()
            delay = min(6, 0.65 * 2**attempt)
            try:
                with self._session().request(method, url, headers=headers, json=payload, verify=True,
                                             timeout=(8, 45), allow_redirects=False, stream=True) as r:
                    status = r.status_code
                    if status == 200:
                        parts = []
                        for chunk in r.iter_content(256 * 1024):
                            _stop(stop)
                            parts.append(chunk)
                        return b"".join(parts)
                    if 300 <= status < 400 or status in (401, 440):
                        raise LoginRequired("科大云盘登录已过期。请在官方客户端重新登录后刷新。")
                    if status == 403:
                        raise Problem(NO_READ)
                    if status in (404, 410):
                        raise Problem("文件或资料库已变更，或当前账号无权读取，请刷新后重试。")
                    if status == 429:
                        after = r.headers.get("Retry-After", "")
                        if after.isdigit():
                            delay = min(15, max(delay, int(after)))
                        msg = "云盘请求过于频繁，请稍后重试。"
                    elif status >= 500 or status in (408, 423):
                        msg = f"云盘服务器暂时不可用（HTTP {status}），请稍后重试。"
                    else:
                        raise Problem(f"云盘拒绝读取请求（HTTP {status}），请检查下载权限和登录状态。")
            except requests.exceptions.SSLError:
                raise Problem("无法验证科大云盘证书，请检查网络和系统时间。") from None
            except requests.RequestException:
                msg = "无法连接科大云盘，请检查网络后重试。"
            if attempt < 3:
                if stop is not None:
                    stop.wait(delay)
                else:
                    time.sleep(delay)
        raise Problem(msg)

    def _api(self, path, stop=None):
        return _data(self._request("/api2" + path, stop=stop))

    def repos(self) -> list[Repo]:
        self.check_account()
        rows = self._api("/repos/")
        if not isinstance(rows, list):
            raise Problem(BAD_DATA)
        result = {}
        for row in rows:
            try:
                rid = _repo_id(row["id"])
                result[rid] = Repo(rid, str(row["name"]), int(row.get("size") or 0),
                                   bool(row.get("encrypted")), int(row.get("mtime") or 0))
            except (KeyError, TypeError, ValueError):
                raise Problem(BAD_DATA) from None
        return list(result.values())

    def listdir(self, repo: Repo, path: str = "") -> list[Entry]:
        self.check_account()
        if repo.encrypted:
            raise Problem(ENCRYPTED)
        _parts(path)
        data = self._api(f"/repos/{_repo_id(repo.id)}/dir/?" + urlencode({"p": "/" + path}))
        if not isinstance(data, list):
            raise Problem(BAD_DATA)
        result = []
        try:
            for item in data:
                name = _component(item["name"])
                if item["type"] not in ("dir", "file"):
                    raise Problem(BAD_DATA)
                result.append(Entry(f"{path}/{name}" if path else name, item["type"] == "dir",
                                    int(item.get("size") or 0), int(item.get("mtime") or 0),
                                    _oid(item["id"])))
        except (KeyError, TypeError, ValueError):
            raise Problem(BAD_DATA) from None
        return sorted(result, key=lambda x: (not x.is_dir, x.path.casefold()))

    def _info(self, repo, stop=None):
        if repo.encrypted:
            raise Problem(ENCRYPTED)
        info = self._api(f"/repos/{_repo_id(repo.id)}/", stop)
        if not isinstance(info, dict) or info.get("id") != repo.id:
            raise Problem(BAD_DATA)
        _restricted(info)
        return info

    def head(self, repo: Repo) -> str:
        self.check_account()
        return _oid(self._info(repo).get("head_commit_id"))

    def _library(self, repo, stop, *, fresh=False):
        token = self._tokens.get(repo.id)
        if token and not fresh:
            return token
        with self._auth_lock:
            if fresh or repo.id not in self._tokens:
                info = self._api(f"/repos/{_repo_id(repo.id)}/download-info/", stop)
                if not isinstance(info, dict) or info.get("repo_id") != repo.id or not info.get("token"):
                    raise Problem(NO_READ)
                _restricted(info)
                self._tokens[repo.id] = info["token"]
            return self._tokens[repo.id]

    def _read(self, repo, suffix, stop, payload=None):
        token = self._library(repo, stop)
        return self._request(f"/seafhttp/repo/{_repo_id(repo.id)}/" + suffix,
                             token=token, stop=stop, payload=payload)

    def block(self, repo: Repo, bid: str, stop: Event) -> bytes:
        for _ in range(2):
            buf = self._read(repo, "block/" + _oid(bid), stop)
            if hashlib.sha1(buf).hexdigest() == bid:
                return buf
        raise Problem("下载的数据块与云端校验值不同，请重试。")

    def _pack(self, repo, ids, stop, records=None):
        """Server can return a prefix of a pack. Validate each compressed object individually."""
        remaining = set(ids)
        out = {}
        while remaining:
            buf = self._read(repo, "pack-fs/", stop, sorted(remaining))
            if not buf:
                raise Problem("云盘缺少部分文件的目录信息，请刷新后重试。")
            pos = 0
            try:
                while pos < len(buf):
                    raw_id, length = struct.unpack_from(">40sI", buf, pos)
                    ident = raw_id.decode("ascii")
                    pos += 44
                    if ident not in remaining or not length or pos + length > len(buf):
                        raise Problem(BAD_DATA)
                    raw = zlib.decompress(buf[pos:pos + length])
                    pos += length
                    if hashlib.sha1(raw).hexdigest() != ident:
                        raise Problem("云盘文件清单校验未通过，请重新获取。")
                    out[ident] = _data(raw)
                    if records is not None:
                        records.append((ident, raw))
                    remaining.remove(ident)
            except (zlib.error, struct.error, UnicodeError):
                raise Problem(BAD_DATA) from None
        return out

    def _groups(self, repo, ids, stop, cache):
        missing = []
        yield from cache.reused(list(ids), missing, stop)
        if not missing:
            return

        def fetch(batch):
            # Worker threads only return bytes. SQLite stays on the caller's thread.
            rows = []
            return self._pack(repo, batch, stop, rows), rows

        jobs = (missing[i:i + 100] for i in range(0, len(missing), 100))
        groups = _parallel(fetch, jobs, stop) if len(missing) > 100 else map(fetch, jobs)
        pending = []
        for group, records in groups:
            pending.extend(records)
            if len(pending) >= 2000:
                cache.put(pending)
                pending.clear()
            yield group
        cache.put(pending)

    def snapshot(self, repo: Repo, paths: list[str], stop: Event, progress: Progress = noop,
                 *, cache_dir: Path | None = None) -> Snapshot:
        _stop(stop)
        self.check_account()
        tree = _trie(paths)
        info = self._info(repo, stop)
        version = _oid(info.get("head_commit_id"))
        root = _oid(info.get("root"))
        self._library(repo, stop, fresh=True)
        with closing(_MetadataCache(cache_dir, self.account, repo)) as cache:
            return self._snapshot(repo, tree, stop, progress, info, version, root, cache)

    def _snapshot(self, repo, tree, stop, progress, info, version, root, cache):
        expected = int(info.get("file_count") or 0) if tree is None else 0
        dirs = {"": int(info.get("mtime") or 0)}
        files, sizes, blocks, maps = {}, {}, {}, {}
        todo = [("", root, tree)]
        known = {ZERO: []}
        last_report = 0

        def update(label, done, total, force=False):
            nonlocal last_report
            now = time.monotonic()
            if force or now - last_report > 0.16:
                progress(label, done, total, 0, 0, 0)
                last_report = now

        try:
            update("正在读取云端目录", 0, expected, True)
            while todo:
                needed = {oid for _, oid, _ in todo if oid not in known}
                for group in self._groups(repo, needed, stop, cache):
                    for oid, rec in group.items():
                        known[oid] = rec["dirents"]
                    update("正在读取云端目录", len(files), expected)
                nxt = []
                for parent, oid, selection in todo:
                    _stop(stop)
                    unseen = set(selection) if selection is not None else set()
                    for item in known[oid]:
                        name = _component(item["name"])
                        if selection is not None and name not in selection:
                            continue
                        unseen.discard(name)
                        child = selection[name] if selection is not None else None
                        path = (parent + "/" if parent else "") + name
                        if path in dirs or path in files:
                            raise Problem("云盘清单包含重复路径，请刷新重试。")
                        obj = _oid(item["id"])
                        mtime = int(item["mtime"])
                        if stat.S_ISDIR(item["mode"]):
                            dirs[path] = mtime
                            nxt.append((path, obj, child))
                        elif stat.S_ISREG(item["mode"]) and child is None:
                            size = int(item["size"])
                            if size < 0 or size != sizes.setdefault(obj, size):
                                raise Problem(BAD_DATA)
                            files[path] = Entry(path, False, size, mtime, obj)
                        else:
                            raise Problem("所选内容已变更或文件类型不受支持，请重新选择。")
                    if unseen:
                        raise Problem("所选的文件或文件夹已移动或删除，请刷新后重新选择。")
                todo = nxt
                update("正在读取云端目录", len(files), expected)
            known.clear()
            if tree is None and (
                (info.get("file_count") is not None and len(files) != expected)
                or (info.get("size") is not None and sum(f.size for f in files.values()) != int(info["size"]))
            ):
                raise Problem("目录清单与资料库统计不符。云端可能正在更新，请稍后刷新再试。")
            if ZERO in sizes:
                if sizes[ZERO]:
                    raise Problem(BAD_DATA)
                blocks[ZERO] = []
            update("正在读取文件校验值", len(blocks), len(sizes), True)
            for group in self._groups(repo, sizes.keys() - blocks.keys(), stop, cache):
                for oid, rec in group.items():
                    ids = rec["block_ids"]
                    if not isinstance(ids, list) or int(rec["size"]) != sizes[oid] or bool(ids) != bool(sizes[oid]):
                        raise Problem(BAD_DATA)
                    blocks[oid] = [_oid(b) for b in ids]
                update("正在读取文件校验值", len(blocks), len(sizes))

            def read_map(oid):
                lengths = _data(self._read(repo, "block-map/" + oid, stop))
                if not _valid_lengths(lengths, blocks[oid], sizes[oid]):
                    raise Problem("云盘分块信息校验失败，请重试。")
                return oid, lengths

            multi = [oid for oid, bids in blocks.items() if len(bids) > 1]
            if multi:
                maps = cache.maps(multi, blocks, sizes, stop)
                remaining = [oid for oid in multi if oid not in maps]
                update("正在读取大文件分块", len(maps), len(multi), True)
                if remaining:
                    for oid, lengths in _parallel(read_map, remaining, stop):
                        maps[oid] = lengths
                        update("正在读取大文件分块", len(maps), len(multi))
                    cache.save_maps((oid, maps[oid]) for oid in remaining)
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            raise Problem(BAD_DATA) from None
        _stop(stop)
        self.check_account()
        update("云端清单已就绪", len(files), len(files), True)
        return Snapshot(repo, version, dirs, files, blocks, maps)
