"""Offline regression tests for one-way sync. No access to any live account."""

import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import engine
from models import LoginRequired, Problem, Repo
from sync_core import sync_once, _exclusive, _STATE
from test_engine import Fake


class Cloud(Fake):
    def __init__(self, version, files, dirs=()):
        super().__init__(files, dirs)
        self.snap.head = self.head_id = version
        self.head_calls = self.snapshot_calls = 0

    def head(self, repo):
        self.head_calls += 1
        return super().head(repo)

    def snapshot(self, repo, paths, stop, progress, *, cache_dir):
        self.snapshot_calls += 1
        assert paths == [""]
        assert cache_dir.is_dir()
        return self.snap


class SyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "试验库"
        self.state = self.base / "同步状态"
        self.stop = Event()

    def sync(self, c, force=False, **kw):
        return sync_once(c, kw.get("repo", c.snap.repo), str(kw.get("root", self.root)),
                         kw.get("state", self.state), self.stop, force=force)

    def test_first_and_fast(self):
        c = Cloud("A", {"x": b"one", "same": b"test", "local": b"cloud"}, ["empty"])
        self.root.mkdir()
        (self.root / "same").write_bytes(b"test")
        (self.root / "local").write_bytes(b"local")
        (self.root / "user").write_bytes(b"keep")
        r = self.sync(c)
        self.assertEqual(r.total, 3)
        self.assertEqual(r.written, 1)
        self.assertEqual(set(r.conflicts), {"local"})
        self.assertEqual((self.root / "local").read_bytes(), b"local")
        self.assertTrue((self.root / "empty").is_dir())
        c.calls.clear()
        c.head_calls = c.snapshot_calls = 0
        with patch("sync_core.engine.preview", side_effect=AssertionError):
            retry = self.sync(c)
        self.assertTrue(retry.unchanged)
        self.assertEqual(retry.conflicts, r.conflicts)
        self.assertEqual((c.head_calls, c.snapshot_calls, len(c.calls)), (1, 0, 0))
        (self.root / "local").write_bytes(b"cloud")
        r = self.sync(c, force=True)
        self.assertFalse(r.conflicts)
        self.assertEqual(r.written, 0)
        c2 = Cloud("B", {"local": b"cloud-next"})
        self.assertEqual(self.sync(c2).written, 1)
        self.assertEqual((self.root / "local").read_bytes(), b"cloud-next")
        self.assertEqual((self.root / "user").read_bytes(), b"keep")

    def test_incremental_and_delete(self):
        c = Cloud("A", {"new": b"abc", "file": b"hello-multi", "remove": b"x",
                        "zero": b"", "unchanged": b"old"}, ["empty"])
        self.sync(c)
        (self.root / "unchanged").write_bytes(b"edited")
        c2 = Cloud("B", {"new": b"xyz", "file": b"more-multiblock-data",
                         "zero": b"not-empty", "add": b"value", "unchanged": b"old"},
                   ["empty", "new-empty", "sub/empty"])
        with patch("sync_core.engine.preview", wraps=engine.preview) as inspect:
            r = self.sync(c2)
            reduced = inspect.call_args.args[0]
        self.assertEqual(set(reduced.files), {"new", "file", "zero", "add"})
        self.assertNotIn("empty", reduced.dirs)
        self.assertEqual((r.total, r.written), (5, 4))
        self.assertFalse(r.errors or r.conflicts)
        self.assertEqual((self.root / "unchanged").read_bytes(), b"edited")
        self.assertEqual((self.root / "remove").read_bytes(), b"x")
        self.assertTrue((self.root / "new-empty").is_dir())
        self.assertTrue((self.root / "sub/empty").is_dir())
        c3 = Cloud("C", {"remove": b"reappeared", "unchanged": b"edited-remote"})
        r = self.sync(c3)
        self.assertEqual(set(r.conflicts), {"remove", "unchanged"})
        self.assertEqual((self.root / "remove").read_bytes(), b"x")
        self.assertEqual((self.root / "unchanged").read_bytes(), b"edited")

    def test_only_new_empty_directory(self):
        self.sync(Cloud("A", {}, ["empty"]))
        result = self.sync(Cloud("B", {}, ["empty", "another"]))
        self.assertFalse(result.errors)
        self.assertEqual(result.written, 0)
        self.assertTrue((self.root / "another").is_dir())

    def test_change_after_preview(self):
        self.sync(Cloud("A", {"a": b"old"}))
        c = Cloud("B", {"a": b"new"})
        path = self.root / "a"
        original = path.stat()
        original_block = c.block
        def inject(*args):
            path.write_bytes(b"usr")
            os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
            return original_block(*args)
        c.block = inject
        result = self.sync(c)
        self.assertIn("a", result.errors)
        self.assertEqual(path.read_bytes(), b"usr")
        result = self.sync(c)
        self.assertIn("a", result.conflicts)
        self.assertNotIn("a", result.errors)

    def test_race_during_baseline_approval(self):
        self.sync(Cloud("A", {"file": b"old"}))
        file = self.root / "file"
        file.write_bytes(b"usr")
        original = file.stat()
        previous = engine._local
        def race(path, snap, entry, stop):
            if not snap.head:
                file.write_bytes(b"old")
                os.utime(file, ns=(original.st_atime_ns, original.st_mtime_ns))
                val = previous(path, snap, entry, stop)
                file.write_bytes(b"usr")
                os.utime(file, ns=(original.st_atime_ns, original.st_mtime_ns))
                return val
            return previous(path, snap, entry, stop)
        with patch("sync_core.engine._local", race):
            r = self.sync(Cloud("B", {"file": b"new"}))
        self.assertIn("file", r.conflicts)
        self.assertEqual(file.read_bytes(), b"usr")

    def test_failed_download_retries_unchanged_head(self):
        self.sync(Cloud("A", {"x": b"old", "unmodified": b"same"}))
        c = Cloud("B", {"x": b"new", "unmodified": b"same"})
        with patch.object(c, "block", side_effect=Problem("断网")):
            failed = self.sync(c)
        self.assertIn("x", failed.errors)
        self.assertEqual((self.root / "x").read_bytes(), b"old")
        with patch("sync_core.engine.preview", wraps=engine.preview) as inspect:
            retry = self.sync(c)
            self.assertEqual(list(inspect.call_args.args[0].files), ["x"])
        self.assertFalse(retry.unchanged or retry.errors)
        self.assertEqual(retry.written, 1)
        self.assertEqual((self.root / "x").read_bytes(), b"new")

    def test_cancelled_task_keeps_last_state(self):
        self.sync(Cloud("A", {"x": b"old"}))
        old_state = (self.state / _STATE).read_bytes()
        c = Cloud("B", {"x": b"new"})
        def cancel(repo, bid, stop):
            stop.set()
            return c.blobs[bid]
        with patch.object(c, "block", cancel):
            self.assertTrue(self.sync(c).cancelled)
        self.assertEqual((self.state / _STATE).read_bytes(), old_state)
        self.assertEqual((self.root / "x").read_bytes(), b"old")
        self.stop.clear()
        self.assertEqual(self.sync(c).written, 1)

    def test_remote_changed_midway(self):
        c = Cloud("A", {"x": b"start"})
        def advance(repo, bid, stop):
            c.head_id = "B"
            return c.blobs[bid]
        c.block = advance
        r = self.sync(c)
        self.assertTrue(r.changed)
        self.assertEqual(r.head, "A")
        c2 = Cloud("B", {"x": b"finish"})
        self.assertEqual(self.sync(c2).written, 1)
        self.assertEqual((self.root / "x").read_bytes(), b"finish")

    def test_preserves_account_scope_and_disk_identity(self):
        c = Cloud("A", {"x": b"safe"})
        self.sync(c)
        with self.assertRaises(Problem):
            self.sync(c, root=self.base / "other")
        with self.assertRaises(Problem):
            self.sync(c, repo=Repo("other", "同名"))
        with self.assertRaises(Problem):
            self.sync(c, state=self.root / "bad")
        c.account = "someone-else"
        with self.assertRaises(Problem):
            self.sync(c)
        c.account = "test-a"
        self.root.rename(self.base / "original")
        self.root.mkdir()
        with self.assertRaises(Problem):
            self.sync(c, force=True)
        self.assertFalse((self.root / "x").exists())

    def test_account_switch_during_overwrite(self):
        self.sync(Cloud("A", {"x": b"safe"}))
        c = Cloud("B", {"x": b"change"})
        def switch(repo, bid, stop):
            c.account = "someone-else"
            return c.blobs[bid]
        c.block = switch
        with self.assertRaises(LoginRequired):
            self.sync(c)
        self.assertEqual((self.root / "x").read_bytes(), b"safe")

    def test_corrupt_state_refuses_writes(self):
        self.sync(Cloud("A", {"x": b"original"}))
        path = self.state / _STATE
        original = path.read_bytes()
        for damaged in [b"", b"bad", original[:-2], b"x" * 32 + original[32:]]:
            path.write_bytes(damaged)
            with self.assertRaises(Problem):
                self.sync(Cloud("B", {"x": b"replace"}))
            self.assertEqual((self.root / "x").read_bytes(), b"original")

    def test_locked_task_and_junction(self):
        c = Cloud("A", {"x": b"safe"})
        self.state.mkdir()
        with _exclusive(str(self.state)):
            with self.assertRaises(Problem):
                self.sync(c)
        other = self.base / "other"
        other.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(other), str(self.root))
        else:
            self.root.symlink_to(other, target_is_directory=True)
        with self.assertRaises(Problem):
            self.sync(c)
        self.assertFalse((other / "x").exists())

    def test_new_case_collision_with_unchanged_file(self):
        self.sync(Cloud("A", {"Test": b"old"}))
        result = self.sync(Cloud("B", {"Test": b"old", "test": b"new"}))
        self.assertIn("test", result.errors)
        self.assertEqual((self.root / "Test").read_bytes(), b"old")


if __name__ == "__main__":
    unittest.main()
