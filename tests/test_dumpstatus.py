"""DAT folder, dump status (good / incomplete / doesn't match / not in the DAT), and the store that keeps it. Real files, real hashes, no network."""
import hashlib
import tempfile
import threading
import unittest
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

from distill import datlibrary as dl
from distill import dumpstatus as ds
from distill import games as gm

STOP = threading.Event()


def rom_xml(name, data, rom_name=None):
    return (f'<rom name="{rom_name or name}" size="{len(data)}" crc="{zlib.crc32(data) & 0xFFFFFFFF:08x}" md5="{hashlib.md5(data).hexdigest()}" '
            f'sha1="{hashlib.sha1(data).hexdigest()}"/>')


def dat_xml(header, games):
    """games: [(game name, [(rom name, data)])]"""
    body = "".join(f'<game name="{g}">' + "".join(rom_xml(g, d, n) for n, d in roms) + "</game>" for g, roms in games)
    return f'<?xml version="1.0"?><datafile><header><name>{header}</name></header>{body}</datafile>'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "dats").mkdir()
        (self.root / "roms").mkdir()
        dl.forget()
        self.addCleanup(dl.forget)

    def dat(self, header, games, name=None):
        p = self.root / "dats" / (name or header.split(" (")[0].replace(" ", "_") + ".dat")
        p.write_text(dat_xml(header, games), encoding="utf-8")
        return p

    def rom(self, name, data):
        p = self.root / "roms" / name
        p.write_bytes(data)
        return p

    def loaded(self, header, games):
        self.dat(header, games)
        return [dl.load(f) for f in dl.scan(self.root / "dats") if f.name == header]

    def check(self, path, system, dats):
        return ds.check_game(path, system, dats, STOP)


class DatLibraryTests(Base):
    def test_dat_system(self):
        cases = {"Nintendo - Game Boy Advance (20240101-123456)": "Game Boy Advance", "Sony - PlayStation 2 - Datfile (3000) (2024-01-01 00-00-00)": "PlayStation 2",
                 "Nintendo - Nintendo Entertainment System (Headered)": "NES", "Sega - Mega Drive - Genesis (20240101)": "Mega Drive",
                 "Nintendo - Nintendo 3DS (Decrypted) (20240101)": "Nintendo 3DS", "Sony - PlayStation - BIOS Images": "", "Some Other - Thing": "", "": ""}
        for name, want in cases.items():
            self.assertEqual(dl.dat_system(name), want, name)

    def test_scan_reads_names_and_depth_and_signature(self):
        self.dat("Nintendo - Game Boy Advance (2024)", [("G", [("g.gba", b"x")])])
        (self.root / "dats" / "sub" / "deep" / "deeper").mkdir(parents=True)
        (self.root / "dats" / "sub" / "deep" / "deeper" / "far.dat").write_text(dat_xml("Sega - Dreamcast", []))  # too deep
        (self.root / "dats" / "notes.txt").write_text("x")
        (self.root / "dats" / "cmp.dat").write_text('clrmamepro (\n name "Sony - PlayStation"\n)\ngame (\n name "A"\n rom ( name a.bin size 1 crc 00000000 )\n)\n')
        files = dl.scan(self.root / "dats")
        self.assertEqual(sorted(f.system for f in files), ["Game Boy Advance", "PlayStation"])
        self.assertEqual(dl.scan(None), [])
        self.assertEqual(dl.scan(self.root / "nowhere"), [])
        sig = dl.signature(files)
        (self.root / "dats" / "cmp.dat").write_text('clrmamepro (\n name "Sony - PlayStation"\n)\n# changed\n')
        self.assertNotEqual(dl.signature(dl.scan(self.root / "dats")), sig)
        self.assertEqual(len(dl.for_system(files, "PlayStation")), 1)

    def test_load_is_kept_until_the_file_changes(self):
        p = self.dat("Nintendo - Game Boy (1)", [("A", [("a.gb", b"1")])])
        f = dl.scan(self.root / "dats")[0]
        self.assertIs(dl.load(f), dl.load(f))
        p.write_text(dat_xml("Nintendo - Game Boy (1)", [("A", [("a.gb", b"1")]), ("B", [("b.gb", b"22")])]))
        f2 = dl.scan(self.root / "dats")[0]
        self.assertEqual(len(dl.load(f2).dat.games), 2)


class SingleFileTests(Base):
    def test_good_bad_unknown_and_canonical_name(self):
        data = b"A" * 3000
        dats = self.loaded("Nintendo - Game Boy Advance (1)", [("Mario (USA)", [("Mario (USA).gba", data)])])
        r = self.check(self.rom("mario.gba", data), "Game Boy Advance", dats)
        self.assertEqual((r.status, r.dat_game, r.canonical), (ds.GOOD, "Mario (USA)", "Mario (USA).gba"))
        r = self.check(self.rom("Mario (USA).gba", data + b"hack"), "Game Boy Advance", dats)
        self.assertEqual((r.status, r.canonical), (ds.BAD, ""))  # named like the game, not the dump
        self.assertEqual(self.check(self.rom("Homebrew.gba", b"zzz"), "Game Boy Advance", dats).status, ds.UNKNOWN)

    def test_zip_with_one_file_is_hashed_inside_and_named_after_the_game(self):
        data = b"B" * 2000
        dats = self.loaded("Nintendo - Game Boy (1)", [("Tetris (World)", [("Tetris (World).gb", data)])])
        z = self.root / "roms" / "t.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("whatever.gb", data)
        r = self.check(z, "Game Boy", dats)
        self.assertEqual((r.status, r.canonical), (ds.GOOD, "Tetris (World).zip"))
        z2 = self.root / "roms" / "two.zip"
        with zipfile.ZipFile(z2, "w") as zf:
            zf.writestr("a", b"1")
            zf.writestr("b", b"2")
        self.assertIsNone(self.check(z2, "Game Boy", dats))  # more than one file inside: not asked

    def test_nothing_to_say_without_a_dat_or_for_converted_formats(self):
        data = b"C" * 100
        dats = self.loaded("Sony - PlayStation (1)", [("G", [("g.bin", data)])])
        self.assertIsNone(self.check(self.rom("g.chd", data), "PlayStation", dats))
        self.assertIsNone(self.check(self.rom("g.rvz", data), "PlayStation", dats))
        self.assertIsNone(self.check(self.rom("g.gba", data), "Game Boy Advance", []))

    def test_unreadable_is_none(self):
        dats = self.loaded("Nintendo - Game Boy (1)", [("A", [("a.gb", b"1")])])
        self.assertIsNone(self.check(self.root / "roms" / "missing.gb", "Game Boy", dats))

    def test_nes_header_is_left_out_both_ways(self):
        payload = b"P" * 4096
        dats = self.loaded("Nintendo - Nintendo Entertainment System (1)", [("Zelda (USA)", [("Zelda (USA).nes", payload)])])
        headered = b"NES\x1a" + b"\x00" * 12 + payload
        r = self.check(self.rom("z.nes", headered), "NES", dats)
        self.assertEqual((r.status, r.dat_game), (ds.GOOD, "Zelda (USA)"))
        self.assertEqual(self.check(self.rom("z2.nes", payload), "NES", dats).status, ds.GOOD)

    def test_snes_copier_header(self):
        payload = b"S" * 2048  # a whole number of KB
        dats = self.loaded("Nintendo - Super Nintendo Entertainment System (1)", [("Mario World (USA)", [("Mario World (USA).sfc", payload)])])
        self.assertEqual(self.check(self.rom("a.smc", b"\x00" * 512 + payload), "SNES", dats).status, ds.GOOD)
        self.assertEqual(self.check(self.rom("b.sfc", payload), "SNES", dats).status, ds.GOOD)
        self.assertEqual(self.check(self.rom("c.sfc", b"\x00" * 512 + payload + b"x"), "SNES", dats).status, ds.UNKNOWN)

    def test_n64_byte_orders(self):
        z64 = b"\x80\x37\x12\x40" + bytes(range(252))
        v64 = bytearray(z64)
        v64[0::2], v64[1::2] = z64[1::2], z64[0::2]
        n64 = b"".join(z64[i:i + 4][::-1] for i in range(0, len(z64), 4))
        dats = self.loaded("Nintendo - Nintendo 64 (1)", [("Game (USA)", [("Game (USA).z64", z64)])])
        for name, data in (("a.z64", z64), ("b.v64", bytes(v64)), ("c.n64", n64)):
            self.assertEqual(self.check(self.rom(name, data), "Nintendo 64", dats).status, ds.GOOD, name)

    def test_a_game_of_several_files_needs_them_all(self):
        a, b = b"1" * 500, b"2" * 600
        dats = self.loaded("Sony - PlayStation (1)", [("Two Disc", [("Two Disc (Track 1).bin", a), ("Two Disc (Track 2).bin", b)])])
        one = self.rom("Two Disc (Track 1).bin", a)
        r = self.check(one, "PlayStation", dats)
        self.assertEqual(r.status, ds.INCOMPLETE)
        self.assertIn("1 of its 2", r.note)
        self.rom("Two Disc (Track 2).bin", b)
        r = self.check(one, "PlayStation", dats)
        self.assertEqual((r.status, r.canonical), (ds.GOOD, ""))  # (no single file name to rename it to)


class SheetTests(Base):
    def setUp(self):
        super().setUp()
        self.t1, self.t2 = b"T1" * 300, b"T2" * 400
        self.dats = self.loaded("Sony - PlayStation (1)", [("Disc (USA)", [("Disc (USA) (Track 1).bin", self.t1), ("Disc (USA) (Track 2).bin", self.t2),
                                                                           ("Disc (USA).cue", b"whatever the dat's cue was")])])

    def cue(self, *files, name="Disc (USA).cue"):
        return self.rom(name, "".join(f'FILE "{f}" BINARY\n  TRACK {i:02d} MODE2/2352\n    INDEX 01 00:00:00\n' for i, f in enumerate(files, 1)).encode())

    def test_all_tracks_good(self):
        self.rom("a1.bin", self.t1)
        self.rom("a2.bin", self.t2)
        r = self.check(self.cue("a1.bin", "a2.bin"), "PlayStation", self.dats)
        self.assertEqual((r.status, r.dat_game), (ds.GOOD, "Disc (USA)"))  # (the cue's own hash is never asked)

    def test_missing_track_is_incomplete_and_altered_track_is_bad(self):
        self.rom("a1.bin", self.t1)
        r = self.check(self.cue("a1.bin", "a2.bin"), "PlayStation", self.dats)
        self.assertEqual(r.status, ds.INCOMPLETE)
        self.rom("a2.bin", b"altered")
        r = self.check(self.cue("a1.bin", "a2.bin"), "PlayStation", self.dats)
        self.assertEqual(r.status, ds.BAD)
        self.assertIn("1 of its 2", r.note)

    def test_a_merged_image_cannot_be_vouched_for(self):
        self.rom("merged.bin", self.t1 + self.t2)
        self.assertIsNone(self.check(self.cue("merged.bin"), "PlayStation", self.dats))

    def test_a_sheet_of_nothing_the_dat_knows(self):
        self.rom("x.bin", b"unrelated")
        self.assertEqual(self.check(self.cue("x.bin", name="Other.cue"), "PlayStation", self.dats).status, ds.UNKNOWN)

    def test_gdi_tracks(self):
        gdi = self.rom("disc.gdi", b'3\n1 0 4 2352 "track 01.bin" 0\n2 450 0 2352 track02.raw 0\n3 45000 4 2352 "track 03.bin" 0\n')
        self.assertEqual([p.name for p in ds.sheet_files(gdi)], ["track 01.bin", "track02.raw", "track 03.bin"])


class LibraryTests(Base):
    def setUp(self):
        super().setUp()
        self.store = gm.GameStore(self.root / "games.db")
        self.data = b"G" * 1500
        self.dat("Nintendo - Game Boy Advance (1)", [("Mario (USA)", [("Mario (USA).gba", self.data)])])
        self.dat("Sony - PlayStation 2 (1)", [("PS2 Game", [("PS2 Game.iso", b"p")])])

    def add(self, name, data, system="Game Boy Advance"):
        p = self.rom(name, data)
        self.store.sync([SimpleNamespace(name=name, system=system, kind=p.suffix[1:].upper(), region="USA", size=len(data), modified=1.0, folder="", path=str(p))],
                        str(self.root / "roms"))
        return self.store.get(gm.game_id(str(p)))

    def run_check(self, games, **kw):
        saved = []
        out = ds.check_library(self.store, games, self.root / "dats", STOP, saved=saved.append, **kw)
        return out, saved

    def test_checked_once_kept_and_only_redone_when_something_changed(self):
        good, hack = self.add("mario.gba", self.data), self.add("hack.gba", b"hacked")
        out, saved = self.run_check([good, hack])
        self.assertEqual((out.checked, out.counts[ds.GOOD], out.counts[ds.UNKNOWN]), (2, 1, 1))
        self.assertEqual(sorted(saved[0]), sorted([good.id, hack.id]))
        kept = self.store.dump_statuses([good.id])[good.id]
        self.assertEqual((kept[0], kept[1], kept[2], kept[3]), (ds.GOOD, "Nintendo - Game Boy Advance (1)", "Mario (USA)", "Mario (USA).gba"))
        out, _ = self.run_check([good, hack])
        self.assertEqual((out.checked, out.skipped), (0, 2))
        out, _ = self.run_check([good, hack], force=True)
        self.assertEqual(out.checked, 2)
        Path(good.path).write_bytes(b"changed now")  # the file changed
        out, _ = self.run_check([good, hack])
        self.assertEqual((out.checked, out.skipped), (1, 1))
        self.assertEqual(self.store.dump_statuses([good.id])[good.id][0], ds.UNKNOWN)

    def test_a_new_dat_makes_old_answers_stale(self):
        g = self.add("mario.gba", self.data)
        self.run_check([g])
        self.dat("Nintendo - Game Boy Advance (2)", [("Mario (USA)", [("Mario (USA).gba", self.data)])], name="another.dat")
        out, _ = self.run_check([g])
        self.assertEqual(out.checked, 1)

    def test_no_dat_and_uncheckable_are_counted_not_flagged(self):
        a = self.add("x.sfc", b"1", "SNES")
        b = self.add("y.chd", b"2", "PlayStation 2")
        out, _ = self.run_check([a, b])
        self.assertEqual((out.no_dat, out.uncheckable, out.checked), (1, 1, 0))
        self.assertEqual(self.store.dump_statuses([b.id])[b.id][0], "")  # looked at, nothing to say: not hashed again
        self.assertNotIn(a.id, self.store.dump_statuses([a.id]))

    def test_stop_and_remote_games(self):
        g = self.add("mario.gba", self.data)
        stop = threading.Event()
        stop.set()
        out = ds.check_library(self.store, [g], self.root / "dats", stop)
        self.assertTrue(out.stopped)
        self.assertEqual(self.store.dump_statuses(), {})
        remote = SimpleNamespace(id="r", path="x", remote=True, system="Game Boy Advance")
        self.assertEqual(ds.check_library(self.store, [remote], self.root / "dats", STOP).checked, 0)

    def test_summary_text(self):
        s = ds.Summary()
        s.counts[ds.GOOD], s.counts[ds.BAD], s.skipped = 3, 1, 2
        self.assertEqual(s.text(), "2 already checked, 3 good, 1 don't match.")
        s.no_dat = 4
        self.assertTrue(s.text().endswith("4 games have no DAT for their console."))


class RekeyTests(Base):
    def setUp(self):
        super().setUp()
        self.store = gm.GameStore(self.root / "games.db")

    def add(self, name):
        p = self.root / "roms" / name
        p.write_bytes(b"x" * 10)
        self.store.sync([SimpleNamespace(name=name, system="SNES", kind="SFC", region="USA", size=10, modified=1.0, folder="", path=str(p))], str(self.root / "roms"))
        return self.store.get(gm.game_id(str(p)))

    def test_a_renamed_game_keeps_what_the_player_did(self):
        g = self.add("mario.sfc")
        self.store.set_favorite(g.id, True)
        self.store.record_play(g.id, 100.0)
        cid = self.store.create_collection("Best")
        self.store.add_to_collection(cid, [g.id])
        self.store.set_setting(f"profile:{g.id}", "{}")
        self.store.set_dump_statuses([(g.id, ds.GOOD, "d", "Super Mario World (USA)", "x.sfc", "sig", "")])
        new = self.root / "roms" / "Super Mario World (USA).sfc"
        (self.root / "roms" / "mario.sfc").rename(new)
        new_id = self.store.rekey(g.id, str(new))
        self.assertNotEqual(new_id, g.id)
        self.assertIsNone(self.store.get(g.id))
        moved = self.store.get(new_id)
        self.assertEqual((moved.path, moved.title, moved.favorite, moved.play_count), (str(new), "Super Mario World", True, 1))
        self.assertEqual(self.store.setting(f"profile:{new_id}"), "{}")
        self.assertEqual(self.store.setting(f"profile:{g.id}"), "")
        self.assertEqual(self.store.dump_statuses([new_id])[new_id][0], ds.GOOD)
        self.assertEqual([c for c in self.store.collections() if c[0] == cid][0][2], 1)  # still in the collection (its count)
        with self.store._db() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT gid FROM collection_games WHERE cid = ?", (cid,))], [new_id])
        # and a scan of the renamed file finds the same game, not a second one
        self.assertEqual(self.store.sync([SimpleNamespace(name=new.name, system="SNES", kind="SFC", region="USA", size=10, modified=1.0, folder="", path=str(new))],
                                         str(self.root / "roms")), (0, 0))
        self.assertEqual(len(self.store.games()), 1)

    def test_refuses_when_unknown_or_already_there(self):
        a, b = self.add("a.sfc"), self.add("b.sfc")
        with self.assertRaises(gm.GameError):
            self.store.rekey("nope", str(self.root / "roms" / "z.sfc"))
        with self.assertRaises(gm.GameError):
            self.store.rekey(a.id, b.path)
        self.assertEqual(self.store.rekey(a.id, a.path), a.id)


if __name__ == "__main__":
    unittest.main()


class DescribeTests(unittest.TestCase):
    def test_sentences_and_levels(self):
        row = lambda status, note="": (status, "No-Intro GBA", "Mario (USA)", "", "sig", note, 0)  # noqa: E731
        self.assertEqual(ds.describe(row(ds.GOOD)), ("Good dump: it is Mario (USA) in No-Intro GBA.", "ok"))
        text, level = ds.describe(row(ds.INCOMPLETE, "1 of its 2 files are missing"))
        self.assertEqual(level, "warn")
        self.assertIn("1 of its 2 files are missing", text)
        text, level = ds.describe(row(ds.BAD, "A hack, perhaps."))
        self.assertEqual((level, text.startswith("Doesn't match Mario (USA) in No-Intro GBA.")), ("bad", True))
        self.assertEqual(ds.describe(row(ds.UNKNOWN))[1], "")
        self.assertEqual(ds.describe(row("")), ("", ""))
        self.assertEqual(ds.describe(None), ("", ""))
