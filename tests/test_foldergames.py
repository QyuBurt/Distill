"""Folder games (foldergames.py) and games named by their code (gamecodes.py), and how the library scan lists them."""
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from distill import foldergames as fg
from distill import gamecodes as gc
from distill import organize


def sfo(**kv) -> bytes:
    """A param.sfo with these text values."""
    keys, data, entries = b"", b"", []
    for k, v in sorted(kv.items()):
        raw = str(v).encode() + b"\0"
        entries.append((len(keys), 0x0204, len(raw), len(raw), len(data)))
        keys += k.encode() + b"\0"
        data += raw
    key_table = 20 + 16 * len(entries)
    head = struct.pack("<4sIIII", b"\0PSF", 0x101, key_table, key_table + len(keys), len(entries))
    return head + b"".join(struct.pack("<HHIII", *e) for e in entries) + keys + data


class Tree:
    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def put(self, rel: str, data: bytes = b"x") -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def scan(self):
        findings, _ = organize.find_library(self.root, True, {}, threading.Event())
        return {e.name: e for f in findings for e in f.data}


class CodeTests(unittest.TestCase):
    def test_split_tags(self):
        self.assertEqual(gc.split_tags("Halo 3 (USA) [4D5307E6]"), ("Halo 3", ["USA", "4D5307E6"]))
        self.assertEqual(gc.split_tags("Plain"), ("Plain", []))

    def test_codes(self):
        self.assertEqual(gc.game_code("ps3", "BLES-00932"), "BLES00932")
        self.assertIsNone(gc.game_code("ps3", "Halo"))
        self.assertEqual(gc.game_code("xbox360", "4d5307e6"), "4D5307E6")
        self.assertIsNone(gc.game_code("xbox360", "Halo 3"))
        self.assertIsNone(gc.game_code("wii", "RSBE01"))

    def test_the_shipped_list_names_codes(self):
        self.assertEqual(gc.name_by_code("ps3", "BLES00932", []), ("Demon's Souls", ["Europe", "BLES00932"]))
        self.assertEqual(gc.name_by_code("xbox360", "4D5307E6 - Halo 3", []), ("Halo 3", ["4D5307E6"]))
        self.assertEqual(gc.name_by_code("xbox360", "Halo 3", ["4D5307E6"])[0], "Halo 3")  # (a name stays)
        self.assertEqual(gc.name_by_code("xbox360", "DEADBEEF", []), ("DEADBEEF", []))  # (an Xbox code the list lacks is not guessed)
        self.assertEqual(gc.name_by_code("psp", "ZZZZ00000 - My Game", []), ("My Game", ["ZZZZ00000"]))  # (a Sony code is a code by shape)

    def test_own_list_and_missing_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.json"
            p.write_text(json.dumps({"psp": {"ULES00001": ["Test Game", ["Europe"]], "BAD": ["", []]}, "wii": {"X": ["Y", []]}}), encoding="utf-8")
            with mock.patch.object(gc, "PATH", p):
                gc.reset()
                self.addCleanup(gc.reset)
                self.assertEqual(gc.code_name("psp", "ULES00001"), ("Test Game", ["Europe"]))
                self.assertIsNone(gc.code_name("psp", "BAD"))
                self.assertIsNone(gc.code_name("wii", "X"))
            with mock.patch.object(gc, "PATH", Path(tmp) / "none.json"):
                gc.reset()
                self.assertIsNone(gc.code_name("psp", "ULES00001"))
                self.assertEqual(gc.name_by_code("psp", "Foo", []), ("Foo", []))


class ScanTests(unittest.TestCase):
    def test_xbox_360_folder(self):
        t = Tree(self)
        t.put("Halo Wars (USA)/default.xex", b"x" * 10)
        t.put("Halo Wars (USA)/Media/a.bik", b"y" * 100)
        got = t.scan()
        e = got["Halo Wars"]
        self.assertEqual((e.system, e.kind, e.region, e.size), ("Xbox 360", "FOLDER", "USA", 110))
        self.assertTrue(e.path.endswith("default.xex"))
        self.assertEqual(len(got), 1)  # (what is inside is not a game of its own)

    def test_original_xbox_folder(self):
        t = Tree(self)
        t.put("Games/Jet Set Radio Future/default.xbe")
        self.assertEqual(t.scan()["Jet Set Radio Future"].system, "Xbox")

    def test_games_on_demand_package_is_named_from_its_title_id(self):
        t = Tree(self)
        t.put(f"Xbox 360/4D5307E6/00007000/{'A' * 40}", b"z" * 50)
        t.put(f"Xbox 360/4D5307E6/00007000/{'A' * 40}.data/Data0000", b"z" * 50)
        got = t.scan()
        self.assertEqual(list(got), ["Halo 3"])
        self.assertEqual(got["Halo 3"].system, "Xbox 360")

    def test_psp_folder(self):
        t = Tree(self)
        t.put("PSP/ULES01234/PSP_GAME/PARAM.SFO", sfo(TITLE="Lumines", DISC_ID="ULES01234"))
        t.put("PSP/ULES01234/PSP_GAME/SYSDIR/EBOOT.BIN", b"e")
        got = t.scan()
        self.assertEqual(len(got), 1)
        e = next(iter(got.values()))
        self.assertEqual((e.system, e.kind, e.region), ("PSP", "FOLDER", "Europe"))
        self.assertTrue(e.path.endswith("EBOOT.BIN"))

    def test_vita_folder_is_not_a_ps4_one(self):
        t = Tree(self)
        t.put("vita/PCSB00001/sce_sys/param.sfo", sfo(TITLE="Gravity Rush", TITLE_ID="PCSB00001"))
        t.put("vita/PCSB00001/eboot.bin")
        t.put("ps4/CUSA00001/sce_sys/param.sfo", sfo(TITLE="Other", TITLE_ID="CUSA00001"))
        t.put("ps4/CUSA00001/eboot.bin")
        systems = {e.system for e in t.scan().values()}
        self.assertIn("PlayStation Vita", systems)
        self.assertNotIn("PlayStation Vita", {e.system for e in t.scan().values() if "CUSA" in e.path})

    def test_wii_u_folder(self):
        t = Tree(self)
        t.put("Wii U/Mario Kart 8 (Europe)/code/app.xml")
        t.put("Wii U/Mario Kart 8 (Europe)/code/Turbo.rpx")
        t.put("Wii U/Mario Kart 8 (Europe)/content/a.bin")
        e = t.scan()["Mario Kart 8"]
        self.assertEqual((e.system, e.region), ("Wii U", "Europe"))
        self.assertTrue(e.path.endswith(".rpx"))

    def test_disc_folders_take_the_name_above(self):
        t = Tree(self)
        t.put("Games/Gamma/Disc 1/default.xex")
        t.put("Games/Gamma/Disc 2/default.xex")
        got = t.scan()
        self.assertEqual(list(got), ["Gamma"])

    def test_pc_installer_only_where_the_folders_say_pc(self):
        t = Tree(self)
        t.put("PC/Alpha Quest/Setup/setup.exe")
        t.put("PC/Alpha Quest/Data/a.dat")
        t.put("Other/Beta/setup.exe")
        t.put("PC/setup.exe")
        got = t.scan()
        self.assertEqual({n: e.system for n, e in got.items() if e.kind == "FOLDER"}, {"Alpha Quest": "PC"})

    def test_collection_and_plain_files_are_untouched(self):
        t = Tree(self)
        t.put("Games/Mario (USA).sfc", b"r" * 100)
        got = t.scan()
        self.assertEqual({e.kind for e in got.values()}, {"SFC"})

    def test_a_folder_with_a_marker_that_holds_two_games_is_a_collection(self):
        t = Tree(self)
        t.put("Pack/default.xex")
        t.put("Pack/Alpha/default.xex")
        t.put("Pack/Beta/default.xex")
        self.assertEqual(sorted(t.scan()), ["Alpha", "Beta"])

    def test_one_game_inside_a_game_is_part_of_it(self):
        t = Tree(self)
        t.put("Pack/default.xex")
        t.put("Pack/Extras/Alpha/default.xex")
        self.assertEqual(list(t.scan()), ["Pack"])

    def test_a_game_named_by_its_code(self):
        t = Tree(self)
        t.put("Xbox 360/4D5307E6 - Halo 3/default.xex")
        self.assertIn("Halo 3", t.scan())


if __name__ == "__main__":
    unittest.main()
