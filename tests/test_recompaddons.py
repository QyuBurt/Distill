"""Update / DLC copy (recompaddons.py): recognising them, matching them to a game, versions, where they go, and the rules that nothing of the
player's is touched and nothing is replaced without agreement. No Qt, no tools."""
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from distill import recompaddons as ra
from distill.recompcopy import CopyError

BASE = "0100152000022000"  # (a Switch base title id: update ...800, DLC with the 13th digit one up)


class RecognisingTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(ra.classify("Halo 3 Title Update 4"), "update")
        self.assertEqual(ra.classify("Halo 3 TU4"), "update")
        self.assertEqual(ra.classify("Game (Patch v1.2).zip"), "update")
        self.assertEqual(ra.classify("Game DLC Pack"), "dlc")
        self.assertEqual(ra.classify("Game Update DLC"), "dlc")  # DLC wins when both words show
        self.assertEqual(ra.classify("anything.pkg", "Updates"), "update")  # the folder says it
        self.assertEqual(ra.classify("anything.pkg", "DLC"), "dlc")
        self.assertEqual(ra.classify("Updated Edition.iso"), "")  # 'Updated' is not 'Update'
        self.assertEqual(ra.classify("Halo 3 (USA).iso"), "")

    def test_version(self):
        self.assertEqual(ra.version_of("Game Update v1.3.nsp"), "1.3")
        self.assertEqual(ra.version_of("Game (Update 1.28).zip"), "1.28")
        self.assertEqual(ra.version_of("Game TU4"), "4")
        self.assertEqual(ra.version_of("Game.iso"), "")

    def test_meets(self):
        up = lambda n: ra.Addon(Path(n), "update", ra.version_of(n))  # noqa: E731
        self.assertTrue(ra.meets(up("G Update v1.3"), ["1.3"]))
        self.assertTrue(ra.meets(up("G Update v1.10"), ["1.3"]))  # 1.10 is past 1.3
        self.assertFalse(ra.meets(up("G Update v1.2"), ["1.3"]))
        self.assertTrue(ra.meets(up("G TU5"), ["TU4"]))
        self.assertIsNone(ra.meets(up("G Update"), ["1.3"]))  # no version to compare
        self.assertIsNone(ra.meets(up("G Update v1.2"), []))
        self.assertIsNone(ra.meets(up("G [v131072] Update"), ["1.3"]))  # a Switch-style number is not comparable
        self.assertIsNone(ra.meets(ra.Addon(Path("G DLC v1"), "dlc", "1"), ["1"]))

    def test_switch_title_ids(self):
        self.assertEqual(ra._id_kind("0100152000022800", BASE), "update")
        self.assertEqual(ra._id_kind("0100152000023001", BASE), "dlc")
        self.assertEqual(ra._id_kind(BASE, BASE), "")
        self.assertEqual(ra._id_kind("0100AAAA00022800", BASE), "")


class FindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def touch(self, rel, data=b"x" * 10):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def test_finds_beside_the_game_and_in_update_folders(self):
        game = self.touch("lib/Civilization Revolution.iso")
        self.touch("lib/Civilization Revolution Update v1.3.zip")
        self.touch("lib/Civilization Revolution Update v1.2.zip")
        self.touch("lib/Other Game Update v9.zip")  # not this game's
        self.touch("lib/Civilization Revolution.nfo")  # junk
        self.touch("lib/Updates/Civilization Revolution v1.5.zip")  # the folder says update
        self.touch("lib/DLC/Civilization Revolution Map Pack.zip")
        rows = ra.find(game, ["Civilization Revolution"])
        self.assertEqual([a.version for a in rows if a.kind == "update"], ["1.5", "1.3", "1.2"])  # newest first
        self.assertEqual([a.kind for a in rows], ["update", "update", "update", "dlc"])  # updates before DLC
        self.assertNotIn("Other Game Update v9.zip", [a.name for a in rows])
        self.assertNotIn(game, [a.path for a in rows])

    def test_library_paths_and_title_ids(self):
        game = self.touch("a/Mario Kart.nsp")
        upd = self.touch("b/Something [0100152000022800][v65536].nsp")  # no title words, no 'update' word: the id says it
        dlc = self.touch("b/Something Else [0100152000023001].nsp")
        self.touch("b/Unrelated [0100999900022800].nsp")
        rows = ra.find(game, ["Mario Kart 8 Deluxe"], [BASE], library=[upd, dlc])
        self.assertEqual({(a.path.name, a.kind) for a in rows}, {(upd.name, "update"), (dlc.name, "dlc")})

    def test_a_folder_can_be_an_addon_and_is_found_once(self):
        game = self.touch("lib/Game.iso")
        d = self.root / "lib" / "Game Update v2"
        (d / "sub").mkdir(parents=True)
        (d / "sub" / "a.bin").write_bytes(b"12345")
        rows = ra.find(game, ["Game"], library=[d])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].is_dir)
        self.assertEqual(rows[0].size, 5)

    def test_no_game_file_still_searches_the_library(self):
        upd = self.touch("x/Game Update.zip")
        self.assertEqual(len(ra.find(None, ["Game"], library=[upd])), 1)


class PlaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rc = self.root / "recomp"
        (self.rc / "game" / "Media").mkdir(parents=True)
        (self.rc / "game" / "default.xex").write_bytes(b"base")
        (self.rc / "game" / "Media" / "a.bin").write_bytes(b"old")
        self.own = self.root / "own"
        self.own.mkdir()

    def addon(self, name, kind="update", is_dir=False):
        return ra.Addon(self.own / name, kind, ra.version_of(name), 0, is_dir)

    def test_game_root_and_drop_folder(self):
        self.assertEqual(ra.game_root(self.rc), self.rc / "game")
        held = [("game/default.xex", 4)]
        self.assertEqual(ra.drop_folder(self.rc, held, "merge"), self.rc / "game")
        self.assertEqual(ra.drop_folder(self.rc, held, "beside"), self.rc)  # beside an extracted game = in the folder holding it
        self.assertIsNone(ra.drop_folder(self.rc, [], "merge"))  # no game there yet
        flat = self.root / "flat"
        flat.mkdir()
        (flat / "sub").mkdir()
        (flat / "sub" / "g.iso").write_bytes(b"x" * 50)
        self.assertEqual(ra.drop_folder(flat, [("sub/g.iso", 50)], "beside"), flat / "sub")  # beside a disc image = next to it
        self.assertIsNone(ra.game_root(flat))

    def test_beside_file_never_replaces_and_never_touches_the_original(self):
        src = self.own / "G Update v1.3.zip"
        src.write_bytes(b"zipdata")
        a = ra.Addon(src, "update", "1.3")
        made = ra.run(ra.plan(a, "beside", self.rc / "game"))
        self.assertEqual(made.read_bytes(), b"zipdata")
        self.assertEqual(src.read_bytes(), b"zipdata")
        self.assertEqual([p.name for p in (self.rc / "game").iterdir() if p.name.startswith(".")], [])  # the work folder is gone
        with self.assertRaisesRegex(CopyError, "already there"):  # a second time: not replaced, even when asked to
            ra.run(ra.plan(a, "beside", self.rc / "game"), overwrite=True)

    def test_beside_folder_arrives_whole(self):
        d = self.own / "G Update v2"
        (d / "inner").mkdir(parents=True)
        (d / "inner" / "x.bin").write_bytes(b"x")
        (d / "empty").mkdir()
        made = ra.run(ra.plan(ra.Addon(d, "update", "2", 1, True), "beside", self.rc))
        self.assertEqual(made, self.rc / "G Update v2")
        self.assertEqual((made / "inner" / "x.bin").read_bytes(), b"x")
        self.assertTrue((made / "empty").is_dir())

    def test_merge_asks_before_replacing_and_replaces_only_in_the_copy(self):
        d = self.own / "G Update v2"
        (d / "Media").mkdir(parents=True)
        (d / "Media" / "a.bin").write_bytes(b"new")
        (d / "Media" / "b.bin").write_bytes(b"added")
        p = ra.plan(ra.Addon(d, "update", "2", 8, True), "merge", self.rc / "game")
        self.assertEqual(ra.conflicts(p), [str(Path("Media") / "a.bin")])
        with self.assertRaisesRegex(CopyError, "already there"):
            ra.run(p)  # not agreed: nothing changes
        self.assertEqual((self.rc / "game" / "Media" / "a.bin").read_bytes(), b"old")
        self.assertFalse((self.rc / "game" / "Media" / "b.bin").exists())
        ra.run(p, overwrite=True)
        self.assertEqual((self.rc / "game" / "Media" / "a.bin").read_bytes(), b"new")
        self.assertEqual((self.rc / "game" / "Media" / "b.bin").read_bytes(), b"added")
        self.assertEqual((d / "Media" / "a.bin").read_bytes(), b"new")  # (the player's own folder is only read)
        self.assertFalse(any(p.name.startswith(".distill") for p in (self.rc / "game").iterdir()))

    def test_merge_zip_and_zip_slip(self):
        z = self.own / "G Update v3.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("default.xexp", b"patch")
            zf.writestr("Media/new.bin", b"n")
        p = ra.plan(ra.Addon(z, "update", "3"), "merge", self.rc / "game")
        self.assertEqual(p.how, "unzip")
        ra.run(p)
        self.assertEqual((self.rc / "game" / "default.xexp").read_bytes(), b"patch")
        self.assertEqual((self.rc / "game" / "Media" / "new.bin").read_bytes(), b"n")
        bad = self.own / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../escaped.txt", b"no")
        with self.assertRaisesRegex(CopyError, "outside"):
            ra.run(ra.plan(ra.Addon(bad, "update", ""), "merge", self.rc / "game"))
        self.assertFalse((self.rc / "escaped.txt").exists())
        self.assertFalse(any(p.name.startswith(".distill") for p in (self.rc / "game").iterdir()))

    def test_merge_a_single_file_and_a_bad_zip(self):
        f = self.own / "G Update.xexp"
        f.write_bytes(b"p")
        ra.run(ra.plan(ra.Addon(f, "update", ""), "merge", self.rc / "game"))
        self.assertEqual((self.rc / "game" / "G Update.xexp").read_bytes(), b"p")
        junk = self.own / "junk.zip"
        junk.write_bytes(b"not a zip")
        with self.assertRaisesRegex(CopyError, "zip"):
            ra.run(ra.plan(ra.Addon(junk, "update", ""), "merge", self.rc / "game"))

    def test_merge_needs_a_game_folder(self):
        f = self.own / "U.zip"
        f.write_bytes(b"x")
        with self.assertRaisesRegex(CopyError, "folder of extracted files"):
            ra.plan(ra.Addon(f, "update", ""), "merge", self.rc / "nowhere")
        with self.assertRaisesRegex(CopyError, "not there"):
            ra.plan(ra.Addon(self.own / "gone.zip", "update", ""), "beside", self.rc)

    def test_stop_leaves_nothing_behind(self):
        f = self.own / "big Update.bin"
        f.write_bytes(b"x" * 100)
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(CopyError, "Stopped"):
            ra.run(ra.plan(ra.Addon(f, "update", ""), "beside", self.rc), stop)
        self.assertEqual(sorted(p.name for p in self.rc.iterdir()), ["game"])


if __name__ == "__main__":
    unittest.main()
