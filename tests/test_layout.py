"""The data/ folder: the move out of the older flat layout, the paths rewritten after it, and a guard against new loose files."""
import ast
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import layout

PKG = Path(layout.__file__).parent
# What a module may still build from APP_DIR: the program's own files, not data.
PROGRAM_FILES = {"Distill.pyw", "distill.ico", "_internal"}


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class MigrationTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.app = Path(td.name)
        self.data = self.app / "data"

    def test_a_fresh_folder_gets_only_the_data_folder_and_nothing_to_report(self):
        report = layout.migrate(self.app)
        self.assertFalse(report.did_anything)
        self.assertEqual(sorted(p.name for p in self.app.iterdir()), ["data"])

    def test_loose_files_go_to_the_folder_that_fits_them(self):
        for name in ("distill_settings.json", "distill_rules.json", "rename_journal.json", "distill_undo_batch.json",
                     "distill_crash.txt", "theme_timing.txt", "ps3_names.json", "lb_meta.db", "lb_meta.db-wal",
                     "distill_media.db", "distill_soundtracks.json", "distill_something_new.json"):
            write(self.app / name)
        layout.migrate(self.app)
        where = {p.name: p.parent.name for p in self.data.rglob("*") if p.is_file()}
        self.assertEqual(where["distill_settings.json"], "config")
        self.assertEqual(where["distill_undo_batch.json"], "config")
        self.assertEqual(where["distill_something_new.json"], "config")  # a file a later version adds is a setting
        self.assertEqual(where["distill_crash.txt"], "logs")
        self.assertEqual(where["ps3_names.json"], "cache")
        self.assertEqual(where["lb_meta.db-wal"], "cache")  # a database keeps its side files
        self.assertEqual(where["distill_media.db"], "music")
        self.assertEqual(where["distill_soundtracks.json"], "music")
        self.assertEqual([p.name for p in self.app.iterdir()], ["data"])  # nothing left loose

    def test_folders_keep_their_contents(self):
        write(self.app / "tools" / "chdman" / "a" / "chdman.exe", "exe")
        write(self.app / "distill_torrents" / "t.json", "{}")
        write(self.app / "icon_cache" / "i.png", "png")
        write(self.app / "Watch" / "drop.txt")
        layout.migrate(self.app)
        self.assertEqual((self.data / "tools" / "chdman" / "a" / "chdman.exe").read_text(), "exe")
        self.assertTrue((self.data / "torrents" / "t.json").is_file())
        self.assertTrue((self.data / "cache" / "icons" / "i.png").is_file())
        self.assertTrue((self.data / "Watch" / "drop.txt").is_file())
        self.assertEqual([p.name for p in self.app.iterdir()], ["data"])

    def test_running_it_again_changes_nothing(self):
        write(self.app / "distill_settings.json", "{}")
        write(self.app / "recomps" / "state.json", "{}")
        layout.migrate(self.app)
        snapshot = sorted(str(p) for p in self.data.rglob("*"))
        report = layout.migrate(self.app)
        self.assertFalse(report.moved)
        self.assertEqual(sorted(str(p) for p in self.data.rglob("*")), snapshot)

    def test_nothing_is_overwritten_when_both_places_exist(self):
        write(self.app / "distill_settings.json", "old")
        write(self.data / "config" / "distill_settings.json", "new")
        write(self.app / "tools" / "a.txt", "old")
        write(self.data / "tools" / "b.txt", "new")
        report = layout.migrate(self.app)
        self.assertEqual((self.data / "config" / "distill_settings.json").read_text(), "new")
        self.assertTrue((self.app / "distill_settings.json").exists())
        self.assertTrue((self.app / "tools" / "a.txt").exists())
        self.assertIn("tools", report.left)

    def test_a_folder_that_cannot_be_moved_stays_and_is_reported(self):
        write(self.app / "recomps" / "games.db", "db")
        real_rename = layout.os.rename

        def blocked(src, dst):
            if Path(src).name == "recomps":
                raise PermissionError("in use")
            return real_rename(src, dst)

        with mock.patch.object(layout.os, "rename", blocked), mock.patch.object(layout.time, "sleep"):
            report = layout.migrate(self.app)
        self.assertEqual(report.deferred, ["recomps"])
        self.assertEqual((self.app / "recomps" / "games.db").read_text(), "db")  # untouched
        self.assertFalse((self.data / "recomps").exists())
        layout.migrate(self.app)  # the next start finishes the job
        self.assertEqual((self.data / "recomps" / "games.db").read_text(), "db")

    def test_a_locked_small_file_is_copied_instead(self):
        write(self.app / "distill_settings.json", "{}")
        real_rename = layout.os.rename

        def blocked(src, dst):
            if Path(src).suffix == ".json":
                raise PermissionError("scanner")
            return real_rename(src, dst)

        with mock.patch.object(layout.os, "rename", blocked), mock.patch.object(layout.time, "sleep"):
            report = layout.migrate(self.app)
        self.assertEqual(len(report.copied), 1)
        self.assertTrue((self.data / "config" / "distill_settings.json").is_file())

    def test_the_move_is_written_to_a_log(self):
        write(self.app / "distill_settings.json", "{}")
        layout.migrate(self.app)
        self.assertIn("distill_settings.json", (self.data / "logs" / "migration.log").read_text(encoding="utf-8"))


class RewriteTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.app = Path(td.name)
        self.data = self.app / "data"

    def test_an_install_folder_in_state_json_follows_the_move(self):
        old = str(self.app / "recomps" / "games" / "zelda")
        write(self.app / "recomps" / "state.json", json.dumps(
            {"installed": {"zelda": {"folder": old, "name": "Z"}}, "owned": {"a": {"path": "D:/roms/z.z64"}}}))
        layout.migrate(self.app)
        doc = json.loads((self.data / "recomps" / "state.json").read_text())
        self.assertEqual(doc["installed"]["zelda"]["folder"], str(self.data / "recomps" / "games" / "zelda"))
        self.assertEqual(doc["owned"]["a"]["path"], "D:/roms/z.z64")  # somebody else's folder is left alone
        self.assertFalse((self.data / ".layout-pending.json").exists())  # finished, so nothing is left to retry

    def test_windows_style_paths_keep_their_slashes_and_ignore_case(self):
        rules = layout._compile([("C:\\Apps\\Distill\\tools", "C:\\Apps\\Distill\\data\\tools", "tools", "tools")])
        text = layout.remap_text("C:\\Apps\\Distill\\tools\\chdman\\chdman.exe", rules)
        self.assertEqual(text, "C:\\Apps\\Distill\\data\\tools\\chdman\\chdman.exe")
        self.assertEqual(layout.remap_text("c:/apps/distill/TOOLS/x.exe", rules), "C:/Apps/Distill/data/tools/x.exe")
        self.assertEqual(layout.remap_text("C:\\Apps\\Distill\\toolsmith\\x", rules), "C:\\Apps\\Distill\\toolsmith\\x")
        self.assertEqual(layout.remap_text('"C:\\Apps\\Distill\\tools\\a.exe" -x', rules), '"C:\\Apps\\Distill\\data\\tools\\a.exe" -x')

    def test_relative_paths_saved_by_older_versions_are_updated(self):
        write(self.app / "tools" / "x" / "t.exe")
        write(self.app / "distill_settings.json", json.dumps({"chdman": "./tools/x/t.exe", "other": "./toolsmith/y"}))
        layout.migrate(self.app)
        doc = json.loads((self.data / "config" / "distill_settings.json").read_text())
        self.assertEqual(doc["chdman"], "./data/tools/x/t.exe")
        self.assertEqual(doc["other"], "./toolsmith/y")

    def test_a_changed_file_is_backed_up_first(self):
        write(self.app / "tools" / "t.exe")
        original = json.dumps({"p": "./tools/t.exe"})
        write(self.app / "distill_settings.json", original)
        layout.migrate(self.app)
        backups = list((self.data / "logs" / "migration-backup").iterdir())
        self.assertEqual([b.read_text() for b in backups], [original])

    def test_unreadable_json_is_left_alone(self):
        write(self.app / "tools" / "t.exe")
        write(self.app / "distill_keys.json", "\x00sealed-not-json")
        layout.migrate(self.app)
        self.assertEqual((self.data / "config" / "distill_keys.json").read_text(), "\x00sealed-not-json")

    def test_the_games_database_follows_the_move(self):
        db = self.app / "recomps" / "games.db"
        db.parent.mkdir()
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE games (path TEXT, folder TEXT, root TEXT, title TEXT)")
        con.execute("CREATE TABLE settings (key TEXT, value TEXT)")
        inside = str(self.app / "recomps" / "Source" / "game.iso")
        con.execute("INSERT INTO games VALUES (?, ?, ?, ?)", (inside, None, str(self.app / "recomps"), str(self.app / "recomps")))
        con.execute("INSERT INTO games VALUES (?, ?, ?, ?)", ("D:/roms/a.iso", "D:/roms", "D:/roms", "keep"))
        con.execute("INSERT INTO settings VALUES ('exe', ?)", ("./recomps/launch.exe",))
        con.commit()
        con.close()
        layout.migrate(self.app)
        con = sqlite3.connect(self.data / "recomps" / "games.db")
        rows = con.execute("SELECT path, root, title FROM games ORDER BY rowid").fetchall()
        self.assertEqual(rows[0][0], str(self.data / "recomps" / "Source" / "game.iso"))
        self.assertEqual(rows[0][1], str(self.data / "recomps"))
        self.assertEqual(rows[0][2], str(self.app / "recomps"))  # only the path columns are touched, not a title
        self.assertEqual(rows[1], ("D:/roms/a.iso", "D:/roms", "keep"))
        self.assertEqual(con.execute("SELECT value FROM settings").fetchone()[0], "./data/recomps/launch.exe")
        con.close()

    def test_a_damaged_database_is_reported_once_not_retried_forever(self):
        write(self.app / "tools" / "t.exe")
        write(self.app / "distill_media.db", "this is not a database")
        report = layout.migrate(self.app)
        self.assertTrue(any("distill_media.db" in e for e in report.errors))
        self.assertFalse((self.data / ".layout-pending.json").exists())
        self.assertFalse(layout.migrate(self.app).did_anything)  # the next start is silent

    def test_a_locked_database_is_retried_at_the_next_start(self):
        db = self.app / "recomps" / "games.db"
        db.parent.mkdir()
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE games (path TEXT, folder TEXT, root TEXT)")
        con.execute("INSERT INTO games VALUES (?, NULL, NULL)", (str(self.app / "recomps" / "a.iso"),))
        con.commit()
        con.close()
        busy = sqlite3.OperationalError("database is locked")
        with mock.patch.object(layout.sqlite3, "connect", side_effect=busy):
            layout.migrate(self.app)
        self.assertTrue((self.data / ".layout-pending.json").exists())
        layout.migrate(self.app)
        con = sqlite3.connect(self.data / "recomps" / "games.db")
        self.assertEqual(con.execute("SELECT path FROM games").fetchone()[0], str(self.data / "recomps" / "a.iso"))
        con.close()
        self.assertFalse((self.data / ".layout-pending.json").exists())

    def test_a_run_that_stopped_before_updating_paths_finishes_next_time(self):
        write(self.app / "tools" / "t.exe")
        write(self.app / "distill_settings.json", json.dumps({"p": str(self.app / "tools" / "t.exe")}))
        with mock.patch.object(layout, "_rewrite_references", side_effect=RuntimeError("stopped")):
            layout.migrate(self.app)
        self.assertTrue((self.data / "tools" / "t.exe").exists())
        self.assertTrue((self.data / ".layout-pending.json").exists())
        layout.migrate(self.app)
        doc = json.loads((self.data / "config" / "distill_settings.json").read_text())
        self.assertEqual(doc["p"], str(self.data / "tools" / "t.exe"))
        self.assertFalse((self.data / ".layout-pending.json").exists())


class HelperTests(unittest.TestCase):
    def test_modernise_only_touches_the_old_relative_form(self):
        self.assertEqual(layout.modernise("./tools/x/y.exe"), "./data/tools/x/y.exe")
        self.assertEqual(layout.modernise(".\\tools\\x\\y.exe"), ".\\data\\tools\\x\\y.exe")
        self.assertEqual(layout.modernise("./icon_cache/a"), "./data/cache/icons/a")
        self.assertEqual(layout.modernise("./toolsmith/a"), "./toolsmith/a")
        self.assertEqual(layout.modernise("C:/tools/a"), "C:/tools/a")

    def test_every_destination_is_under_data(self):
        for name in ("CONFIG_DIR", "CACHE_DIR", "LOGS_DIR", "MUSIC_DIR", "TOOLS_DIR", "RECOMPS_DIR", "GAME_MEDIA_DIR",
                     "SAVE_BACKUPS_DIR", "TORRENTS_DIR", "KEYS_DIR", "WATCH_DIR"):
            getattr(layout, name).relative_to(layout.DATA_DIR)  # raises if it is not under data/

    def test_the_move_tables_have_no_duplicates_and_do_not_leave_data(self):
        olds = [o for o, _ in layout.FOLDER_MOVES + layout.FILE_MOVES]
        self.assertEqual(len(olds), len(set(olds)))
        for _, new in layout.FOLDER_MOVES + layout.FILE_MOVES:
            self.assertFalse(new.startswith(("/", "..")) or ".." in new.split("/"), new)

    def test_the_standard_folders_are_made(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            with mock.patch.multiple(layout, DATA_DIR=base / "data", CONFIG_DIR=base / "data" / "config", CACHE_DIR=base / "data" / "cache",
                                     LOGS_DIR=base / "data" / "logs", MUSIC_DIR=base / "data" / "music"):
                layout.ensure_dirs()
            self.assertEqual(sorted(p.name for p in (base / "data").iterdir()), ["cache", "config", "logs", "music"])


class NoStaleWordsTests(unittest.TestCase):
    """Words a person reads that name a place things no longer are."""

    PHRASES = ("next to this app", "plain text next to", "tools folder next to", "distill_keys.json, next to")

    def test_no_message_points_at_the_old_locations(self):
        offenders = []
        for path in sorted(PKG.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for phrase in self.PHRASES:
                if phrase in text:
                    offenders.append(f"{path.relative_to(PKG)}: {phrase!r}")
        self.assertEqual(offenders, [])


class NoLooseFilesTests(unittest.TestCase):
    """The point of the data folder is a tidy program folder: a module that starts writing beside the exe again fails here."""

    def test_no_module_builds_a_data_path_from_the_program_folder(self):
        offenders = []
        for path in sorted(PKG.rglob("*.py")):
            if path.name in ("constants.py", "layout.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.left, ast.Name) \
                        and node.left.id == "APP_DIR":
                    right = node.right
                    if isinstance(right, ast.Constant) and right.value in PROGRAM_FILES:
                        continue
                    if path.name in ("switchconv.py", "system.py"):  # (only READ: keys/ where an older version looked, and ./relative paths)
                        continue
                    offenders.append(f"{path.relative_to(PKG)}:{node.lineno}")
        self.assertEqual(offenders, [], "write under a folder from distill.layout, not beside the program")


if __name__ == "__main__":
    unittest.main()
