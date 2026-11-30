"""Renaming files to the DAT's name (gamerename.py): what is proposed, that the game keeps everything, that saves and pictures follow, that a
failure leaves things as they were, and Undo. Real files and a real store."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from distill import dumpstatus as ds
from distill import gamerename as gr
from distill import games as gm


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.roms = self.root / "roms"
        self.art, self.media, self.backups = self.root / "art", self.root / "media", self.root / "backups"
        for d in (self.roms, self.art, self.media, self.backups):
            d.mkdir()
        self.store = gm.GameStore(self.root / "games.db")
        self.entries = []
        p = mock.patch.object(gr, "JOURNAL", self.root / "journal.json")
        p.start()
        self.addCleanup(p.stop)

    def folder(self, gid):
        return self.backups / gid

    def add(self, name, canonical="", status=ds.GOOD, dat_game="Some Game (USA)", data=b"x" * 20):
        p = self.roms / name
        p.write_bytes(data)
        self.entries.append(SimpleNamespace(name=name, system="SNES", kind="SFC", region="USA", size=len(data), modified=1.0, folder="", path=str(p)))
        self.store.sync(self.entries, str(self.roms))  # (a scan lists every file in the folder)
        g = self.store.get(gm.game_id(str(p)))
        self.store.set_dump_statuses([(g.id, status, "dat", dat_game, canonical, "datsig|" + ds.file_signature(p), "")])
        return g

    def plan(self):
        return gr.plan_exact(self.store.games(), self.store.dump_statuses())

    def apply(self, proposals, **kw):
        return gr.apply(proposals, self.store, art_dir=self.art, media_dir=self.media, backup_folder=self.folder, **kw)

    def undo(self, **kw):
        return gr.undo_last(self.store, art_dir=self.art, media_dir=self.media, backup_folder=self.folder, **kw)


class PlanTests(Base):
    def test_only_good_dumps_under_another_name(self):
        a = self.add("mario.sfc", "Super Mario World (USA).sfc")
        self.add("already.sfc", "already.sfc")  # named right
        self.add("hack.sfc", "", status=ds.BAD)
        self.add("two.sfc", "", status=ds.GOOD)  # (several-file game: no single name)
        planned = self.plan()
        self.assertEqual([(p.game_id, p.new_name) for p in planned.proposals], [(a.id, "Super Mario World (USA).sfc")])

    def test_illegal_characters_and_taken_names_and_duplicates(self):
        self.add("a.sfc", "Game: The Sequel?.sfc")
        self.add("b.sfc", "Taken.sfc")
        (self.roms / "Taken.sfc").write_bytes(b"other")
        self.add("c.sfc", "Same Dump.sfc")
        self.add("d.sfc", "Same Dump.sfc")
        planned = self.plan()
        self.assertEqual([p.new_name for p in planned.proposals], ["Game_ The Sequel_.sfc"])
        reasons = " ".join(r for _t, r in planned.skipped)
        self.assertIn("Taken.sfc is already there", reasons)
        self.assertIn("2 files are the same dump", reasons)

    def test_a_file_that_changed_since_it_was_checked_is_left_alone(self):
        g = self.add("mario.sfc", "Mario.sfc")
        Path(g.path).write_bytes(b"changed and longer now")
        planned = self.plan()
        self.assertEqual(planned.proposals, [])
        self.assertIn("changed since", planned.skipped[0][1])

    def test_safe_name(self):
        self.assertEqual(gr.safe_name('a<b>:"c"/d\\e|f?g*. '), "a_b___c__d_e_f_g_")


class ApplyTests(Base):
    def test_the_game_keeps_everything_and_its_files_follow(self):
        g = self.add("mario.sfc", "Super Mario World (USA).sfc")
        self.store.set_favorite(g.id, True)
        self.store.record_play(g.id, 100.0)
        (self.roms / "mario.srm").write_bytes(b"save")  # beside the game
        (self.roms / "mario.ips").write_bytes(b"patch")
        (self.roms / "mario (hack).srm").write_bytes(b"not this game's")
        elsewhere = self.root / "saves" / "mario.state1"
        elsewhere.parent.mkdir()
        elsewhere.write_bytes(b"state")
        (self.art / f"{g.id}.png").write_bytes(b"cover")
        (self.art / f"{g.id}.src").write_text("launchbox")
        (self.media / f"back_{g.id}.jpg").write_bytes(b"b")
        (self.media / f"shot_{g.id}_01.jpg").write_bytes(b"s")
        (self.media / f"manual_{g.id}.pdf").write_bytes(b"m")
        self.folder(g.id).mkdir()
        (self.folder(g.id) / "backup.zip").write_bytes(b"z")
        media = mock.Mock()
        with mock.patch("distill.recomps.invalidate_art_index") as stale:
            out = self.apply(self.plan().proposals, saves_for=lambda p: [elsewhere], media=media)
        stale.assert_called()  # (the poster index would otherwise show the old id for a moment)
        self.assertEqual((out.count, out.failed), (1, []))
        new_path = self.roms / "Super Mario World (USA).sfc"
        new_id = gm.game_id(str(new_path))
        self.assertTrue(new_path.exists() and not (self.roms / "mario.sfc").exists())
        moved = self.store.get(new_id)
        self.assertEqual((moved.favorite, moved.play_count, moved.title), (True, 1, "Super Mario World"))
        self.assertEqual(sorted(p.name for p in self.roms.iterdir()),
                         sorted(["Super Mario World (USA).sfc", "Super Mario World (USA).srm", "Super Mario World (USA).ips", "mario (hack).srm"]))
        self.assertTrue((self.root / "saves" / "Super Mario World (USA).state1").exists())
        self.assertEqual(sorted(p.name for p in self.art.iterdir()), sorted([f"{new_id}.png", f"{new_id}.src"]))
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), sorted([f"back_{new_id}.jpg", f"shot_{new_id}_01.jpg", f"manual_{new_id}.pdf"]))
        self.assertTrue((self.folder(new_id) / "backup.zip").exists())
        media.rekey_game.assert_called_once_with(g.id, new_id)
        self.assertEqual(self.store.dump_statuses([new_id])[new_id][0], ds.GOOD)

    def test_a_name_taken_after_the_plan_leaves_the_game_alone(self):
        g = self.add("mario.sfc", "Mario World.sfc")
        props = self.plan().proposals
        (self.roms / "Mario World.sfc").write_bytes(b"appeared since")
        out = self.apply(props)
        self.assertEqual(out.count, 0)
        self.assertIn("already there", out.failed[0][1])
        self.assertTrue((self.roms / "mario.sfc").exists())
        self.assertIsNotNone(self.store.get(g.id))

    def test_a_store_failure_puts_every_file_back(self):
        g = self.add("mario.sfc", "Mario World.sfc")
        (self.roms / "mario.srm").write_bytes(b"save")
        props = self.plan().proposals
        with mock.patch.object(self.store, "rekey", side_effect=gm.GameError("gone")):
            out = self.apply(props)
        self.assertEqual((out.count, out.failed[0][1]), (0, "gone"))
        self.assertEqual(sorted(p.name for p in self.roms.iterdir()), ["mario.sfc", "mario.srm"])
        self.assertIsNotNone(self.store.get(g.id))

    def test_a_save_whose_new_name_is_taken_keeps_its_old_name_and_says_so(self):
        self.add("mario.sfc", "Mario World.sfc")
        (self.roms / "mario.srm").write_bytes(b"save")
        (self.roms / "Mario World.srm").write_bytes(b"someone else's")
        out = self.apply(self.plan().proposals)
        self.assertEqual(out.count, 1)
        self.assertIn("mario.srm", out.side_skipped[0])
        self.assertEqual((self.roms / "mario.srm").read_bytes(), b"save")

    def test_stop_between_games(self):
        self.add("a.sfc", "A Game.sfc")
        self.add("b.sfc", "B Game.sfc")
        stop = threading.Event()
        stop.set()
        self.assertEqual(self.apply(self.plan().proposals, stop=stop).count, 0)


class UndoTests(Base):
    def test_undo_puts_everything_back(self):
        g = self.add("mario.sfc", "Super Mario World (USA).sfc")
        self.store.set_favorite(g.id, True)
        (self.roms / "mario.srm").write_bytes(b"save")
        (self.art / f"{g.id}.png").write_bytes(b"cover")
        self.apply(self.plan().proposals)
        self.assertEqual(gr.undo_count(), 1)
        out = self.undo()
        self.assertEqual((out.count, out.failed), (1, []))
        self.assertEqual(sorted(p.name for p in self.roms.iterdir()), ["mario.sfc", "mario.srm"])
        back = self.store.get(g.id)
        self.assertEqual((back.path, back.favorite), (str(self.roms / "mario.sfc"), True))
        self.assertTrue((self.art / f"{g.id}.png").exists())
        self.assertEqual(gr.undo_count(), 0)
        self.assertEqual(self.undo().count, 0)  # nothing more to undo

    def test_undo_is_newest_batch_first_and_keeps_only_a_few(self):
        for i in range(gr.MAX_BATCHES + 2):
            self.add(f"g{i}.sfc", f"Game {i}.sfc")
            self.apply(self.plan().proposals)
        self.assertEqual(len(gr._journal()), gr.MAX_BATCHES)
        self.assertEqual(self.undo().count, 1)
        self.assertTrue((self.roms / f"g{gr.MAX_BATCHES + 1}.sfc").exists())

    def test_undo_when_the_file_is_gone_or_the_old_name_is_taken(self):
        a = self.add("a.sfc", "A Game.sfc")
        b = self.add("b.sfc", "B Game.sfc")
        self.apply(self.plan().proposals)
        (self.roms / "A Game.sfc").unlink()
        (self.roms / "b.sfc").write_bytes(b"new file with the old name")
        out = self.undo()
        self.assertEqual(out.count, 0)
        self.assertEqual(len(out.failed), 2)
        self.assertTrue((self.roms / "B Game.sfc").exists())  # left as it is, not overwritten
        self.assertEqual((self.roms / "b.sfc").read_bytes(), b"new file with the old name")
        self.assertIsNotNone(self.store.get(gm.game_id(str(self.roms / "B Game.sfc"))))
        del a, b

    def test_a_broken_journal_is_nothing_to_undo(self):
        gr.JOURNAL.write_text("not json")
        self.assertEqual(gr.undo_count(), 0)
        self.assertEqual(self.undo().count, 0)


if __name__ == "__main__":
    unittest.main()
