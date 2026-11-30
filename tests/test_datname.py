"""Naming files from their content (datname.py): header ids, GameTDB titles, and possible matches against a DAT. Real files; no network."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from distill import artsources
from distill import datlibrary as dl
from distill import datname as dn
from distill import dumpstatus as ds
from distill import games as gm
from distill import gamerename as gr
from tests.test_dumpstatus import dat_xml


def gc_header(code=b"GM8E01"):
    return code + b"\x00" * (0x1C - len(code)) + b"\xc2\x33\x9f\x3d" + b"\x00" * 64


def wii_header(code=b"RMCP01"):
    return code + b"\x00" * (0x18 - len(code)) + b"\x5d\x1c\x9e\xa3" + b"\x00" * 64


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "dats").mkdir()
        (self.root / "roms").mkdir()
        dl.forget()
        self.addCleanup(dl.forget)

    def file(self, name, data):
        p = self.root / "roms" / name
        p.write_bytes(data)
        return p

    def loaded(self, header, names):
        (self.root / "dats" / "x.dat").write_text(dat_xml(header, [(n, [(n + ".bin", b"d" + n.encode())]) for n in names]), encoding="utf-8")
        return [dl.load(f) for f in dl.scan(self.root / "dats")]


class HeaderTests(Base):
    def test_gamecube_wii_wbfs_and_ds(self):
        self.assertEqual(dn.read_code(self.file("a.iso", gc_header()), "GameCube"), "GM8E01")
        self.assertEqual(dn.read_code(self.file("b.iso", wii_header()), "Wii"), "RMCP01")
        self.assertEqual(dn.read_code(self.file("c.wbfs", b"WBFS" + b"\x00" * 0x1FC + wii_header(b"SB4E01")), "Wii"), "SB4E01")
        nds = b"\x00" * 0x0C + b"AMCE" + b"\x00" * 100
        self.assertEqual(dn.read_code(self.file("d.nds", nds), "Nintendo DS"), "AMCE")

    def test_anything_else_is_nothing(self):
        self.assertEqual(dn.read_code(self.file("e.iso", b"\x00" * 200), "GameCube"), "")  # no magic
        self.assertEqual(dn.read_code(self.file("f.iso", gc_header(b"gm8e01")), "GameCube"), "")  # not an id
        self.assertEqual(dn.read_code(self.file("g.sfc", gc_header()), "SNES"), "")
        self.assertEqual(dn.read_code(self.root / "roms" / "missing.iso", "GameCube"), "")
        self.assertEqual(dn.read_code(self.file("h.bin", b"\x00" * 0x0C + b"AMCE" + b"\x00" * 100), "Nintendo DS"), "")  # (only a .nds)

    def test_identify_adds_the_gametdb_title(self):
        p = self.file("a.iso", gc_header())
        with mock.patch.object(artsources, "gametdb_title", lambda system, code: "Metroid Prime" if code == "GM8E01" else ""):
            self.assertEqual(dn.identify(p, "GameCube"), dn.Ident("GM8E01", "Metroid Prime"))
        with mock.patch.object(artsources, "gametdb_title", side_effect=OSError("offline")):
            self.assertEqual(dn.identify(p, "GameCube"), dn.Ident("GM8E01", ""))  # the id alone is still something
        self.assertIsNone(dn.identify(self.file("z.iso", b"\x00" * 100), "GameCube"))


class PossibleTests(Base):
    def test_same_title_alike_title_and_numbers(self):
        dats = self.loaded("Sega - Mega Drive - Genesis (1)", ["Sonic The Hedgehog (USA)", "Sonic The Hedgehog (Europe)", "Mega Man 3 (USA)", "Streets of Rage 2 (USA)"])
        got = dn.possible_matches("Sonic The Hedgehog", dats, region="Europe")
        self.assertEqual([c.game for c in got], ["Sonic The Hedgehog (Europe)", "Sonic The Hedgehog (USA)"])  # the file's own region first
        self.assertEqual(got[0].score, 1.0)
        self.assertEqual(dn.possible_matches("Streets of Rage II", dats), [])  # a roman numeral is not the same number
        self.assertEqual([c.game for c in dn.possible_matches("Streets of Rage 2!", dats)], ["Streets of Rage 2 (USA)"])
        self.assertEqual(dn.possible_matches("Mega Man 4", dats), [])
        self.assertEqual(dn.possible_matches("", dats), [])
        self.assertEqual(len(dn.possible_matches("Sonic The Hedgehog", dats, limit=1)), 1)


class PlanTests(Base):
    def setUp(self):
        super().setUp()
        self.store = gm.GameStore(self.root / "games.db")
        self.dats_ready = self.loaded("Nintendo - GameCube (1)", ["Metroid Prime (USA)", "Super Smash Bros. Melee (USA)", "Pikmin (USA)"])
        self.entries = []

    def add(self, name, data, status=ds.UNKNOWN, system="GameCube"):
        p = self.file(name, data)
        self.entries.append(SimpleNamespace(name=name, system=system, kind="ISO", region="USA", size=len(data), modified=1.0, folder="", path=str(p)))
        self.store.sync(self.entries, str(self.root / "roms"))
        g = self.store.get(gm.game_id(str(p)))
        self.store.set_dump_statuses([(g.id, status, "", "", "", "sig", "")])
        return g

    def plan(self, **kw):
        return dn.plan_possible(self.store.games(), self.store.dump_statuses(), self.root / "dats", **kw)

    def test_by_header_title_then_by_file_name(self):
        by_header = self.add("disc1.iso", gc_header())
        by_name = self.add("Super Smash Bros Melee.iso", b"\x00" * 100)
        self.add("Nothing Alike.iso", b"\x00" * 100)
        self.add("Pikmin (USA).iso", b"\x00" * 100, status=ds.BAD)  # already named like the DAT: not offered
        self.add("Pikmin 2 (USA).gcm", b"\x00" * 100, status=ds.GOOD)  # an exact match: gamerename.plan_exact's business
        with mock.patch.object(artsources, "gametdb_title", lambda s, c: "Metroid Prime" if c == "GM8E01" else ""):
            planned = self.plan()
        got = {p.game_id: p for p in planned.proposals}
        self.assertEqual(set(got), {by_header.id, by_name.id})
        self.assertEqual(got[by_header.id].new_name, "Metroid Prime (USA).iso")  # (the file keeps its own extension)
        self.assertEqual(got[by_header.id].kind, gr.POSSIBLE)
        self.assertIn("GM8E01 (Metroid Prime)", got[by_header.id].note)
        self.assertEqual(got[by_name.id].new_name, "Super Smash Bros. Melee (USA).iso")
        self.assertIn("not a dump the DAT lists", got[by_name.id].note)

    def test_a_taken_name_is_skipped_and_a_console_without_a_dat_is_ignored(self):
        self.add("Metroid Prime.iso", b"\x00" * 100)
        (self.root / "roms" / "Metroid Prime (USA).iso").write_bytes(b"already here")
        self.add("x.sfc", b"1", system="SNES")
        planned = self.plan()
        self.assertEqual(planned.proposals, [])
        self.assertIn("already there", planned.skipped[0][1])


if __name__ == "__main__":
    unittest.main()
