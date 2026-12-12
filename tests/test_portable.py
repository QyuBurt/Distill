"""The packaged builds are portable: everything stays in data/ beside the exe, and nothing goes to %LOCALAPPDATA%.

Also: a tool that is already there is never downloaded again because data/ was busy for a moment, and what an older version left under
%LOCALAPPDATA%\\Distill is brought home on the next start, with the paths saved to it rewritten."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import layout, tools
from distill import recomps as rc


class Base(unittest.TestCase):
    portable = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app, self.local = Path(tmp.name) / "app", Path(tmp.name) / "local"
        self.data = self.app / layout.DATA_NAME
        self.app.mkdir()
        self.local.mkdir()
        for patch in (mock.patch.object(layout, "PORTABLE", self.portable), mock.patch.object(layout, "PROBE_WAIT", 0.001),
                      mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.local)}), mock.patch.object(rc, "ROOT", None),
                      mock.patch.object(rc, "RECOMPS_DIR", self.data / "recomps"), mock.patch.object(tools, "TOOLS_DIR", self.data / "tools")):
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, path: Path, text: str = "x") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class Portable(Base):
    def test_no_per_user_folders_at_all(self):
        self.assertEqual(layout.fallback_bases("recomps"), [])
        self.assertEqual(layout.stray_bases(), [(self.local / "Distill" / "tools", "tools"), (self.local / "Distill" / "recomps", "recomps")])

    def test_library_stays_in_data_even_when_data_cannot_be_written(self):
        with mock.patch("tempfile.mkstemp", side_effect=PermissionError(13, "Access is denied")):
            self.assertEqual(rc.root(), self.data / "recomps")
        self.assertFalse((self.local / "Distill").exists())

    def test_tools_stay_in_data(self):
        with mock.patch("tempfile.mkstemp", side_effect=PermissionError(13, "Access is denied")):
            self.assertEqual(tools.ChdmanManager._pick_root(), self.data / "tools" / "chdman")
        self.assertFalse((self.local / "Distill").exists())


class SourceCheckout(Base):
    portable = False

    def test_a_tool_that_is_there_is_kept_while_data_is_busy(self):
        self.put(self.data / "tools" / "chdman" / "chdman.exe")
        real = os.unlink

        def busy(path, *a, **k):
            if ".write_test" in os.path.basename(path):
                raise PermissionError(32, "being used by another process")
            return real(path, *a, **k)

        with mock.patch("os.unlink", busy):
            self.assertEqual(tools.ChdmanManager._pick_root(), self.data / "tools" / "chdman")
        with mock.patch("tempfile.mkstemp", side_effect=PermissionError(13, "Access is denied")):
            self.assertEqual(tools.ChdmanManager._pick_root(), self.data / "tools" / "chdman")
        self.assertFalse((self.local / "Distill").exists())

    def test_a_tool_kept_per_user_is_found_there(self):
        self.put(self.local / "Distill" / "tools" / "chdman" / "chdman.exe")
        self.assertEqual(tools.ChdmanManager._pick_root(), self.local / "Distill" / "tools" / "chdman")

    def test_a_source_checkout_leaves_strays_alone(self):
        self.put(self.local / "Distill" / "tools" / "chdman" / "chdman.exe")
        layout.migrate(self.app)
        self.assertTrue((self.local / "Distill" / "tools" / "chdman" / "chdman.exe").exists())


class BringingStraysHome(Base):
    def _db(self, path: Path, rows: list[tuple[str, str]], settings: dict | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE games (id TEXT PRIMARY KEY, path TEXT, folder TEXT, root TEXT)")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.executemany("INSERT INTO games VALUES (?, ?, '', '')", rows)
        con.executemany("INSERT INTO settings VALUES (?, ?)", list((settings or {}).items()))
        con.commit()
        con.close()

    def migrate(self):
        return layout.migrate(self.app, strays=layout.stray_bases())

    def test_tools_move_home_and_their_saved_paths_follow(self):
        stray = self.put(self.local / "Distill" / "tools" / "chdman" / "chdman.exe")
        self.put(self.data / "config" / "distill_settings.json", json.dumps({"chdman": str(stray)}))
        self.migrate()
        home = self.data / "tools" / "chdman" / "chdman.exe"
        self.assertTrue(home.is_file())
        saved = json.loads((self.data / "config" / "distill_settings.json").read_text(encoding="utf-8"))["chdman"]
        self.assertEqual(Path(saved), home)
        self.assertFalse((self.local / "Distill").exists())

    def test_a_tool_data_already_has_is_not_replaced(self):
        self.put(self.data / "tools" / "chdman" / "chdman.exe", "new")
        self.put(self.local / "Distill" / "tools" / "chdman" / "chdman.exe", "old")
        self.migrate()
        self.assertEqual((self.data / "tools" / "chdman" / "chdman.exe").read_text(), "new")
        self.assertTrue((self.local / "Distill" / "tools" / "chdman" / "chdman.exe").exists())  # left, and said so in the log

    def test_a_library_only_in_appdata_comes_home_with_its_paths(self):
        stray = self.local / "Distill" / "recomps"
        game = self.put(stray / "My RomM" / "Game.chd")
        self._db(stray / "games.db", [("g1", str(game))], {"sources": '[{"id": "romm", "kind": "romm"}]'})
        self.migrate()
        db = self.data / "recomps" / "games.db"
        con = sqlite3.connect(str(db))
        self.assertEqual(Path(con.execute("SELECT path FROM games").fetchone()[0]), self.data / "recomps" / "My RomM" / "Game.chd")
        self.assertEqual(con.execute("SELECT value FROM settings WHERE key = 'sources'").fetchone()[0], '[{"id": "romm", "kind": "romm"}]')
        con.close()
        self.assertFalse(stray.exists())

    def test_the_library_in_data_wins_and_the_empty_copy_keeps_its_side_files(self):
        self._db(self.data / "recomps" / "games.db", [("real", "x")])
        stray = self.local / "Distill" / "recomps"
        self._db(stray / "games.db", [])
        self.put(stray / "games.db-wal")
        self.put(stray / "emulators" / "ryujinx" / "Ryujinx.exe")
        self.migrate()
        self.assertFalse((self.data / "recomps" / "games.db-wal").exists())  # another database's log must never join this one
        self.assertTrue((stray / "games.db").exists())
        self.assertTrue((self.data / "recomps" / "emulators" / "ryujinx" / "Ryujinx.exe").is_file())
        con = sqlite3.connect(str(self.data / "recomps" / "games.db"))
        self.assertEqual(con.execute("SELECT id FROM games").fetchall(), [("real",)])
        con.close()

    def test_nothing_to_bring_home_does_nothing(self):
        self.assertFalse(self.migrate().moved)


if __name__ == "__main__":
    unittest.main()
