"""Use only synthetic settings. Never connect to the network or read a real profile."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

import app
import watch
from models import Repo


class PublicAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = app.setup()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.config = self.base / 'state'
        self.config.mkdir()
        setting = patch.object(app,'HOME',self.config)
        setting.start()
        self.addCleanup(setting.stop)

    def test_first_open_is_empty(self):
        settings = app.Settings("fictional")
        self.assertEqual(settings.roots,{})
        self.assertEqual(settings.pending,{})
        self.assertEqual(settings.last,'')
        self.assertEqual(watch.Store(self.config,'fictional').active(), [])
        with patch.object(app,'Cloud',side_effect=AssertionError):
            window=app.Window(autostart=False,tray=False)
            self.assertFalse(window.auto.current)
            self.assertEqual(window.libs.count(),0)
            window.auto.end()
            window.close()
            window.deleteLater()

    def test_decline_is_not_consent(self):
        def choose(role):
            def pick():
                box=QApplication.activeModalWidget()
                for b in box.buttons():
                    if box.buttonRole(b)==role:
                        b.click()
                        return
                box.reject()
            QTimer.singleShot(50,pick)
            return app.confirm_connection()
        with patch.object(app,'Cloud',side_effect=AssertionError):
            self.assertFalse(choose(QMessageBox.RejectRole))
            self.assertEqual(list(self.config.iterdir()),[])
            self.assertTrue(choose(QMessageBox.AcceptRole))
            self.assertTrue(app.confirm_connection())

    def test_downloads_subfolder_is_allowed_but_install_tree_is_not(self):
        folder=self.base/'Downloads'
        fake=folder/'Example.exe'
        runtime=folder/'_internal'
        store=watch.Store(self.config,'fictional')
        repo=Repo('sample','示例资料')
        def save(root):
            store.set(repo,dict(enabled=True,minutes=5,root=str(root)))
        with patch.object(watch.sys,'executable',str(fake)), patch.object(watch.sys,'_MEIPASS',str(runtime),create=True):
            save(folder/'Data'/'Example')
            self.assertEqual(store.active(),['sample'])
            for dest in (folder,runtime,runtime/'lib',self.config,self.config/'data'):
                with self.assertRaises(watch.Problem):
                    save(dest)


if __name__=='__main__':
    unittest.main()
