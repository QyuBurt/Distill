"""Where the library lives: a folder that already holds it is kept to, even when the data folder is briefly not writable.

The first start after an update is when this matters: a virus scanner is still going through the new files and can hold the data folder,
or the little test file written there, for a moment. That used to send the program to %LOCALAPPDATA%, where it opened a fresh, empty
games.db, so every library folder and RomM server seemed forgotten."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import layout
from distill import recomps as rc


class LibraryRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app, self.local = Path(tmp.name) / "app", Path(tmp.name) / "local"
        self.app.mkdir()
        self.local.mkdir()
        self.data = self.app / "data" / "recomps"
        self.fallback = self.local / rc.APP_NAME / "recomps"
        for patch in (mock.patch.object(rc, "ROOT", None), mock.patch.object(rc, "RECOMPS_DIR", self.data),
                      mock.patch.object(layout, "PROBE_WAIT", 0.001), mock.patch.object(layout, "PORTABLE", False), mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.local)})):
            patch.start()
            self.addCleanup(patch.stop)

    def _library(self, folder: Path, name: str = "games.db") -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x")

    def test_a_new_install_uses_the_data_folder(self):
        self.assertEqual(rc.root(), self.data)

    def test_the_folder_with_the_library_wins_over_the_data_folder(self):
        self._library(self.fallback)
        self.assertEqual(rc.root(), self.fallback)

    def test_a_test_file_the_scanner_holds_does_not_move_the_library(self):
        self._library(self.data)
        real = os.unlink

        def busy(path, *a, **k):
            if ".write_test" in os.path.basename(path):
                raise PermissionError(32, "being used by another process")
            return real(path, *a, **k)

        with mock.patch("os.unlink", busy):
            self.assertEqual(rc.root(), self.data)
        self.assertFalse((self.fallback / "games.db").exists())

    def test_a_data_folder_busy_for_a_moment_is_waited_for(self):
        self._library(self.data)
        real, calls = tempfile.mkstemp, []

        def blocked_twice(*a, **k):
            calls.append(1)
            if len(calls) <= 2:
                raise PermissionError(13, "Access is denied")
            return real(*a, **k)

        with mock.patch("tempfile.mkstemp", blocked_twice):
            self.assertEqual(rc.root(), self.data)

    def test_a_library_that_cannot_be_written_to_is_still_never_swapped_for_an_empty_one(self):
        self._library(self.data)
        with mock.patch("tempfile.mkstemp", side_effect=PermissionError(13, "Access is denied")):
            self.assertEqual(rc.root(), self.data)
        self.assertFalse(self.fallback.exists())

    def test_the_games_library_beats_a_folder_with_only_installs(self):
        self._library(self.data, "state.json")
        self._library(self.fallback, "games.db")
        self.assertEqual(rc.root(), self.fallback)

    def test_no_test_files_are_left_behind(self):
        self._library(self.data)
        rc.root()
        self.assertEqual(sorted(p.name for p in self.data.iterdir()), ["games.db"])


if __name__ == "__main__":
    unittest.main()
