"""Offline end-to-end tests. All data stays within the test's temporary folder."""
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import engine
from models import Cancelled, Entry, LoginRequired, Problem, Repo, Snapshot


def sha(data):
    return hashlib.sha1(data).hexdigest()


class Fake:
    account = "test-a"

    def __init__(self, files, folders=()):
        self.blobs = {}
        self.calls = []
        self.head_id = "current"
        self.snap = Snapshot(Repo("demo", "示例"), self.head_id,
                             {key: 1700000000 for key in folders}, {}, {}, {})
        for name, data in files.items():
            oid = sha(data)
            self.snap.files[name] = Entry(name, False, len(data), 1700000000, oid)
            parts = [data[n:n+5] for n in range(0, len(data), 5)]
            self.snap.blocks[oid] = [sha(b) for b in parts]
            if len(parts) > 1:
                self.snap.maps[oid] = list(map(len, parts))
            self.blobs.update({sha(b): b for b in parts})

    def check_account(self):
        pass

    def head(self, repo):
        return self.head_id

    def block(self, repo, bid, stop):
        self.calls.append(bid)
        return self.blobs[bid]


class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "资料库"
        self.stop = threading.Event()

    def _preview(self, fake):
        plan = engine.preview(fake.snap, str(self.root), self.stop)
        plan.account = fake.account
        return plan

    def _run(self, plan, fake):
        return engine.execute(plan, fake, self.stop)

    def test_missing_empty_duplicate_and_repeat(self):
        fake = Fake({"实验/a": b"hello--multi", "实验/b": b"hello--multi",
                     "零字节": b""}, ["空目录", "实验"])
        plan = self._preview(fake)
        self.assertFalse(self.root.exists())
        self.assertEqual(len(plan.missing), 3)
        result = self._run(plan, fake)
        self.assertFalse(result.failed)
        self.assertEqual(result.verified, 3)
        self.assertEqual(len(fake.calls), 3)
        self.assertTrue((self.root / "空目录").is_dir())
        self.assertEqual((self.root / "实验/b").read_bytes(), b"hello--multi")
        self.assertEqual((self.root / "零字节").stat().st_size, 0)
        self.assertEqual(int((self.root / "实验/a").stat().st_mtime), 1700000000)
        repeated = self._preview(fake)
        self.assertEqual(len(repeated.same), 3)
        self.assertEqual(self._run(repeated, fake).received, 0)
        (self.root / "实验/b").unlink()
        self.assertEqual(self._run(self._preview(fake), fake).received, 0)
        self.assertEqual((self.root / "实验/b").read_bytes(), b"hello--multi")

    def test_actions(self):
        self.root.mkdir()
        for key in ("保留", "另存", "覆盖", "本地独有"):
            (self.root / key).write_bytes(b"old")
        fake = Fake({"保留": b"new", "另存": b"new value", "覆盖": b"new", "新增": b"+", "空": b""})
        plan = self._preview(fake)
        self.assertEqual(len(plan.conflicts), 3)
        self.assertEqual(plan.conflicts["覆盖"].size, 3)
        plan.actions.update({"另存": "copy", "覆盖": "overwrite"})
        result = self._run(plan, fake)
        self.assertEqual((result.written, result.skipped), (4, 1))
        self.assertFalse(result.failed)
        self.assertEqual((self.root / "覆盖").read_bytes(), b"new")
        self.assertEqual((self.root / result.copies["另存"]).read_bytes(), b"new value")
        for key in ("保留", "另存", "本地独有"):
            self.assertEqual((self.root / key).read_bytes(), b"old")
        plan = self._preview(fake)
        plan.actions["另存"] = "copy"
        result2 = self._run(plan, fake)
        self.assertNotEqual(result.copies["另存"], result2.copies["另存"])

    def test_change_after_preview(self):
        fake = Fake({"已有": b"abc", "缺失": b"new"})
        self.root.mkdir()
        file = self.root / "已有"
        file.write_bytes(b"123")
        original = file.stat()
        plan = self._preview(fake)
        file.write_bytes(b"456")
        os.utime(file, ns=(original.st_atime_ns, original.st_mtime_ns))
        (self.root / "缺失").write_bytes(b"just created")
        plan.actions["已有"] = "overwrite"
        result = self._run(plan, fake)
        self.assertEqual(set(result.failed), {"已有", "缺失"})
        self.assertEqual(file.read_bytes(), b"456")
        self.assertEqual((self.root / "缺失").read_bytes(), b"just created")
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_interrupt_and_resume(self):
        self.root.mkdir()
        (self.root / "done").write_bytes(b"hello")
        fake = Fake({"done": b"hello", "file": b"123456789"})
        plan = self._preview(fake)
        def interrupted(repo, bid, stop):
            stop.set()
            return fake.blobs[bid]
        with mock.patch.object(fake, "block", interrupted):
            result = self._run(plan, fake)
        self.assertTrue(result.cancelled)
        self.assertFalse((self.root / "file").exists())
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertRaises(Cancelled, self._preview, fake)
        self.stop.clear()
        result = self._run(self._preview(fake), fake)
        self.assertEqual((result.same, result.verified), (1, 1))
        self.assertEqual(result.received, len(b"123456789"))

    def test_corrupt_data_keeps_original(self):
        self.root.mkdir()
        (self.root / "x").write_bytes(b"old")
        fake = Fake({"x": b"new"})
        plan = self._preview(fake)
        plan.actions["x"] = "overwrite"
        fake.blobs[sha(b"new")] = b"bad"
        result = self._run(plan, fake)
        self.assertIn("x", result.failed)
        self.assertEqual((self.root / "x").read_bytes(), b"old")
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_authorization_and_head(self):
        fake = Fake({"x": b"ok"})
        plan = self._preview(fake)
        fake.account = "b"
        with self.assertRaises(LoginRequired):
            self._run(plan, fake)
        fake.account = plan.account
        fake.head_id = "new head"
        with self.assertRaises(Problem):
            self._run(plan, fake)
        self.assertFalse(self.root.exists())
        fake.head_id = plan.snapshot.head
        with mock.patch.object(fake, "block", side_effect=LoginRequired("expired")):
            with self.assertRaises(LoginRequired):
                self._run(plan, fake)
        self.assertFalse((self.root / "x").exists())

    def test_unsafe_names(self):
        unsafe = ["../outside", "c:/temp/x", r"x\..\z", "x/CON", "aux.txt", "trailing.",
                  "folder /file", "name:stream", "report", "REPORT", "v/x", "V/y",
                  "same", "same/child", "a/../../outside"]
        fake = Fake(dict.fromkeys(unsafe + ["正常"], b"x"))
        plan = self._preview(fake)
        self.assertEqual(plan.missing, ["正常"])
        result = self._run(plan, fake)
        self.assertTrue(set(unsafe) <= set(result.failed))
        self.assertEqual(result.written, 1)
        self.assertFalse((self.base / "outside").exists())

    def test_empty_directories_only(self):
        fake = Fake({}, ["空目录/子目录"])
        result = self._run(self._preview(fake), fake)
        self.assertFalse(result.failed)
        self.assertTrue((self.root / "空目录/子目录").is_dir())

    def test_space_failure(self):
        fake = Fake({"x": b"new"})
        with mock.patch.object(engine.shutil, "disk_usage", return_value=mock.Mock(free=0)):
            with self.assertRaises(Problem):
                self._run(self._preview(fake), fake)
        self.assertFalse(self.root.exists())

    def test_directory_link(self):
        self.root.mkdir()
        target = self.base / "elsewhere"
        target.mkdir()
        fake = Fake({"link/file": b"test", "normal": b"ok"})
        plan = self._preview(fake)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(self.root / "link"))
        else:
            (self.root / "link").symlink_to(target, target_is_directory=True)
        result = self._run(plan, fake)
        self.assertIn("link/file", result.failed)
        self.assertTrue((self.root / "normal").is_file())
        self.assertFalse((target / "file").exists())
        self.assertIn("link/file", self._preview(fake).errors)

    def test_long_names(self):
        name = "/".join(["中文与英文-A" * 8] * 5 + ["a.txt"])
        fake = Fake({name: b"long path"})
        result = self._run(self._preview(fake), fake)
        self.assertFalse(result.failed)
        self.assertEqual(self._preview(fake).same, [name])
        # Windows tempfile cleanup needs the extended path prefix here.
        file = self.root / name
        os.unlink(engine._nt(str(file)))
        for parent in file.parents:
            if parent == self.root:
                break
            os.rmdir(engine._nt(str(parent)))


if __name__ == "__main__":
    unittest.main()
