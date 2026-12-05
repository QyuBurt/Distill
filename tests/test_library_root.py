"""Where the library lives: a folder that already holds games.db is kept to, even when the app folder is briefly not writable."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import recomps as rc


class LibraryRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app, self.local = Path(tmp.name) / "app", Path(tmp.name) / "local"
        self.app.mkdir()
        self.local.mkdir()
        for patch in (mock.patch.object(rc, "ROOT", None), mock.patch.object(rc, "APP_DIR", self.app),
                      mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.local)})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_new_install_uses_the_app_folder(self):
        self.assertEqual(rc.root(), self.app / "recomps")

    def test_the_folder_with_the_library_wins_over_the_app_folder(self):
        (self.local / rc.APP_NAME / "recomps").mkdir(parents=True)
        (self.local / rc.APP_NAME / "recomps" / "games.db").write_bytes(b"x")
        self.assertEqual(rc.root(), self.local / rc.APP_NAME / "recomps")


if __name__ == "__main__":
    unittest.main()
