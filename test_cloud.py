"""Offline checks for cloud.py. No account, client or network access required."""
import hashlib
import json
import struct
import unittest
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import zlib
from threading import Event
from unittest.mock import Mock, patch

import cloud
from models import Cancelled, LoginRequired, Problem, Repo


def packed(payload):
    raw = json.dumps(payload).encode()
    oid, buf = hashlib.sha1(raw).hexdigest(), zlib.compress(raw)
    return oid, struct.pack(">40sI", oid.encode(), len(buf)) + buf


class TestClientData(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        fake_home = patch.object(Path, "home", return_value=self.home)
        fake_home.start()
        self.addCleanup(fake_home.stop)
        self.config = self.home / "ustc_ccnet" / "seafile.ini"
        self.config.parent.mkdir()
        self.data = self.home / "示例目录"
        self.data.mkdir()
        self.config.write_text(str(self.data), encoding="utf-8-sig")
        self.db = self.data / "accounts.db"

    def populate(self, *rows):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE Accounts (url, username, token, AutomaticLogin, lastVisited)")
            db.executemany("INSERT INTO Accounts VALUES (?,?,?,?,?)", rows)

    def test_missing_client_and_disabled_login(self):
        with self.assertRaises(LoginRequired):
            cloud._account()
        self.assertFalse(self.db.exists())
        self.populate(("https://example.invalid", "Example", "dummy", 1, 7),
                      (cloud.BASE, "Old", "outdated", 1, 1),
                      (cloud.BASE, "Demo", "dummy", "0", 2))
        with self.assertRaises(LoginRequired):
            cloud._account()

    def test_account_is_local_read_only_and_filtered_by_server(self):
        self.populate((cloud.BASE + "/", "Demo", "sample", 1, 1),
                      ("https://example.invalid", "Another", "another", 1, 2))
        original = sqlite3.connect
        queries = []

        def connect(location, **kwargs):
            self.assertEqual(location, self.db.as_uri() + "?mode=ro")
            self.assertTrue(kwargs["uri"])
            con = original(location, **kwargs)
            con.set_trace_callback(queries.append)
            return con

        with patch.object(cloud.sqlite3, "connect", side_effect=connect):
            self.assertEqual(cloud._account(), ("Demo", "sample"))
        self.assertIn("PRAGMA query_only=ON", queries)
        self.assertIn("PRAGMA trusted_schema=OFF", queries)

    def test_nonlocal_and_relative_paths_are_not_probed(self):
        candidates = ["not-an-absolute-path", r"\\example.invalid\share", "//example.invalid/share",
                      r"\\?\UNC\example.invalid\share", r"\\.\device", r"\??\device",
                      str(self.data / ".." / "elsewhere")]
        with patch.object(Path, "lstat", side_effect=AssertionError("unexpected filesystem access")):
            for candidate in candidates:
                with self.subTest(candidate=candidate), self.assertRaises(LoginRequired):
                    cloud._client_file(Path(candidate) / "accounts.db")
            with patch.object(cloud, "_local_volume", return_value=False), self.assertRaises(LoginRequired):
                cloud._client_file(self.db)

    def test_bad_config_does_not_open_database(self):
        self.config.write_text("relative", encoding="utf-8")
        with patch.object(cloud.sqlite3, "connect") as connect, self.assertRaises(LoginRequired):
            cloud._account()
        connect.assert_not_called()

    def test_reparse_point_in_ancestry_is_rejected(self):
        original = Path.lstat
        def substitute(item):
            if item == self.data:
                return Mock(st_mode=0, st_file_attributes=cloud.stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(item)
        with patch.object(Path, "lstat", substitute), self.assertRaises(LoginRequired):
            cloud._account()


class TestConnection(unittest.TestCase):
    def setUp(self):
        self.account = patch.object(cloud, "_account", return_value=("test", "unused"))
        read = self.account.start()
        self.addCleanup(self.account.stop)
        with patch.object(cloud.Cloud, "_api", return_value={"email": "test"}):
            self.c = cloud.Cloud()
        self.account_read = read
        self.r = Repo("10000000-0000-4000-9000-000000000001", "试用")
        self.stop = Event()

    def test_switch(self):
        self.account_read.return_value = "other", "unused"
        with self.assertRaises(LoginRequired):
            self.c.check_account()

    def test_headers_only_reach_fixed_endpoints(self):
        response = Mock(status_code=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [b"ok"]
        request = Mock(return_value=response)
        self.c._session = Mock(return_value=Mock(request=request))
        cases = [("/api2/repos/?p=%2Fdemo", None),
                 (f"/seafhttp/repo/{self.r.id}/pack-fs/", "library")]
        for path, token in cases:
            with self.subTest(path=path):
                self.assertEqual(self.c._request(path, token=token), b"ok")
                args, kwargs = request.call_args
                self.assertEqual(args[1], "https://pan.ustc.edu.cn/seafile" + path)
                self.assertIs(kwargs["verify"], True)
                self.assertIs(kwargs["allow_redirects"], False)
                self.assertEqual(kwargs["headers"]["Authorization"], "Token " + (token or "unused"))
                self.assertEqual(kwargs["headers"].get("Seafile-Repo-Token"), token)

    def test_rejects_other_hosts_and_misplaced_auth_before_send(self):
        self.c._session = Mock()
        for path, token in [("https://example.invalid/test", None),
                            ("//example.invalid/test", None),
                            ("/api2/../other", None), ("/api2/%2e%2e/other", None),
                            ("/api2/repos/", "library"), ("/seafhttp/repo/demo/", None)]:
            with self.subTest(path=path), self.assertRaises(Problem):
                self.c._request(path, token=token)
        for base in ("http://pan.ustc.edu.cn/seafile", "https://example.invalid/seafile"):
            with patch.object(cloud, "BASE", base), self.assertRaises(Problem):
                self.c._request("/api2/repos/")
        self.c._session.assert_not_called()

    def test_redirects_rejected_without_retry_or_secondary_request(self):
        for status in (300, 301, 302, 303, 304, 307, 308, 399):
            response = Mock(status_code=status, headers={"Location": "https://example.invalid/"})
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            session = Mock()
            session.request.return_value = response
            self.c._session = Mock(return_value=session)
            with self.subTest(status=status), self.assertRaises(LoginRequired):
                self.c._request("/api2/repos/")
            session.request.assert_called_once()
            self.assertFalse(session.request.call_args.kwargs["allow_redirects"])

    def test_system_proxy_supported_without_implicit_credentials(self):
        session = self.c._session()
        self.assertTrue(session.trust_env)
        req = cloud.requests.Request("GET", cloud.BASE + "/api2/repos/",
                                     headers={"Authorization": "Token sample"})
        with patch("requests.sessions.get_netrc_auth") as implicit_auth:
            prepared = session.prepare_request(req)
        implicit_auth.assert_not_called()
        self.assertEqual(prepared.headers["Authorization"], "Token sample")

    def test_expiry(self):
        response = Mock(status_code=401)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        self.c._session = Mock()
        self.c._session().request.return_value = response
        with self.assertRaises(LoginRequired):
            self.c.repos()

    def test_cancellation_and_encryption(self):
        self.stop.set()
        with self.assertRaises(Cancelled):
            self.c.snapshot(self.r, [""], self.stop)
        with self.assertRaises(Problem):
            self.c.listdir(Repo(self.r.id, self.r.name, encrypted=True))

    def test_bad_remote_path(self):
        for f in ("a/../b", "/foo", "a//b", "a\\b", ".", "a/\0x"):
            with self.subTest(f=f), self.assertRaises(Problem):
                cloud._trie([f])

    def test_pack_response(self):
        a, first = packed({"size": 7})
        b, second = packed({"size": 8})
        self.c._read = Mock(side_effect=[first, second])
        got = self.c._pack(self.r, [a, b], self.stop)
        self.assertEqual({a: {"size": 7}, b: {"size": 8}}, got)
        self.c._read = Mock(return_value=first[:-1])
        with self.assertRaises(Problem):
            self.c._pack(self.r, [a], self.stop)
        self.c._read = Mock(return_value=b.encode() + first[40:])
        with self.assertRaises(Problem):
            self.c._pack(self.r, [b], self.stop)

    def test_routes(self):
        self.assertEqual(cloud._trie(["a/b", "x/y", "a", "x/y", "a/p"]), {"a": None, "x": {"y": None}})
        self.assertIsNone(cloud._trie(["a/b", "", "a"]))
        self.c._api = Mock(return_value=[{"name": "f", "type": "file", "id": cloud.ZERO}])
        self.assertEqual(self.c.listdir(self.r, "文件 夹")[0].path, "文件 夹/f")

    def test_empty_and_nested(self):
        oid, blob = packed({"dirents": [
            {"id": cloud.ZERO, "name": "empty", "mode": 16877, "mtime": 1},
            {"id": "1" * 40, "name": "exclude", "mode": 16877, "mtime": 1},
            {"id": cloud.ZERO, "name": "blank", "mode": 33188, "mtime": 1, "size": 0}
        ]})
        self.c._library = Mock()
        self.c._read = Mock(return_value=blob)
        self.c._info = Mock(return_value={"root": oid, "head_commit_id": "e" * 40})
        s = self.c.snapshot(self.r, ["empty", "blank"], self.stop)
        self.assertEqual(s.dirs, {"": 0, "empty": 1})
        self.assertEqual(s.files["blank"].size, 0)
        self.assertEqual(s.blocks, {cloud.ZERO: []})
        self.c._read.assert_called_once()
        with self.assertRaises(Problem):
            self.c.snapshot(self.r, ["missing"], self.stop)

    def test_head_has_no_snapshot_or_library_request(self):
        self.c._api = Mock(return_value={"id": self.r.id, "head_commit_id": "d" * 40})
        self.assertEqual(self.c.head(self.r), "d" * 40)
        self.c._api.assert_called_once_with("/repos/" + self.r.id + "/", None)

    def _fake_fs(self):
        self.objects = {}
        self.reads = []

        def store(rec):
            ident, packed_bytes = packed(rec)
            self.objects[ident] = packed_bytes
            return ident

        def remote(_repo, suffix, _stop, payload=None):
            if suffix == "pack-fs/":
                self.reads.extend(payload)
                return b"".join(self.objects[ident] for ident in payload)
            self.reads.append(suffix)
            self.assertEqual(suffix, "block-map/" + self.large)
            return b"[2,3]"

        self.large = store({"size": 5, "block_ids": ["1" * 40, "2" * 40]})
        self.large_row = {"id": self.large, "name": "large", "mode": 33188,
                          "mtime": 1, "size": 5}
        self.d = store({"dirents": [self.large_row]})
        self.child = {"id": self.d, "name": "nested", "mode": 16877, "mtime": 1}
        self.root = store({"dirents": [self.child]})
        self.live = {"root": self.root, "head_commit_id": "d" * 40,
                     "token": "should-never-be-persisted"}
        self.c._info = Mock(return_value=self.live)
        self.c._library = Mock(return_value="also-only-in-memory")
        self.c._read = remote
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "cache"
        self.first = self.c.snapshot(self.r, [""], self.stop, cache_dir=self.folder)
        self.assertCountEqual(self.reads, [self.root, self.d, self.large, "block-map/" + self.large])
        self.reads.clear()
        self.dbfile, = self.folder.glob("*.sqlite3")
        return store

    def _cached(self):
        return self.c.snapshot(self.r, [""], self.stop, cache_dir=self.folder)

    def test_cache_rechecks_root_and_fetches_only_changes(self):
        store = self._fake_fs()
        self.assertEqual(self.first, self._cached())
        self.assertEqual(self.reads, [])
        self.assertEqual(self.c._info.call_count, 2)
        self.assertEqual(self.c._library.call_count, 2)
        for marker in (b"should-never-be-persisted", b"also-only-in-memory", b"unused"):
            self.assertNotIn(marker, self.dbfile.read_bytes())
        extra = store({"size": 1, "block_ids": ["4" * 40]})
        root2 = store({"dirents": [self.child, {"id": extra, "mode": 33188, "name": "新",
                                                "size": 1, "mtime": 2}]})
        self.live.update(root=root2, head_commit_id="a" * 40)
        updated = self._cached()
        self.assertEqual(updated.head, "a" * 40)
        self.assertEqual(set(updated.files), {"nested/large", "新"})
        self.assertEqual(updated.maps, {self.large: [2, 3]})
        self.assertCountEqual(self.reads, [root2, extra])

    def test_cache_revalidates_each_record_and_map(self):
        self._fake_fs()
        with closing(sqlite3.connect(self.dbfile)) as db, db:
            db.execute("UPDATE objects SET payload=? WHERE id=?", (b'{"dirents":[]}', self.d))
            db.execute("UPDATE objects SET payload=? WHERE id=?", (b"invalid", self.large))
            db.execute("UPDATE objects SET payload=? WHERE id=?",
                       (b"0" * 32 + b"[3,2]", "m" + self.large))
        self.assertEqual(self.first, self._cached())
        self.assertCountEqual(self.reads, [self.d, self.large, "block-map/" + self.large])
        self.reads.clear()
        self.assertEqual(self.first, self._cached())
        self.assertEqual(self.reads, [])

    def test_cache_does_not_cross_accounts_or_replace_access_checks(self):
        self._fake_fs()
        self.c._library.side_effect = Problem("denied")
        with self.assertRaises(Problem):
            self._cached()
        self.c._library.side_effect = None
        self.c.account = "different-account"
        self.assertEqual(self.first, self._cached())
        self.assertEqual(len(self.reads), 4)
        self.reads.clear()
        self.assertEqual(self.first, self.c.snapshot(self.r, [""], self.stop))
        self.assertEqual(len(self.reads), 4)

    def test_wholly_unreadable_cache_falls_back_to_server(self):
        self._fake_fs()
        self.dbfile.write_bytes(b"damaged")
        self.assertEqual(self.first, self._cached())
        self.assertEqual(len(self.reads), 4)

    def test_block_checksum(self):
        self.c._read = Mock(return_value=b"bad")
        with self.assertRaises(Problem):
            self.c.block(self.r, hashlib.sha1(b"good").hexdigest(), self.stop)


if __name__ == "__main__":
    unittest.main()
