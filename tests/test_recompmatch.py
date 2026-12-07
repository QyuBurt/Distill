"""Suggested games for a recomp, and the matches the player confirmed (recompmatch.py). No Qt."""
import threading
import unittest
from types import SimpleNamespace

from distill import recompmatch as rm
from distill import recomps as rc


def game(gid, name, system="Xbox 360", installed=True):
    return SimpleNamespace(id=gid, name=name, system=system, path=f"/g/{name}.iso", installed=installed, source="")


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.r = SimpleNamespace(game="Sonic Unleashed", system="Xbox 360", repo="x/none", name="P")
        self.games = [game("1", "Sonic Unleashed (USA)"), game("2", "Sonic Unleashed", "PlayStation 3"), game("3", "Halo 3"),
                      game("4", "Sonic Unleash")]

    def test_suggest_same_console_and_close_names(self):
        got = [g.id for g in rm.suggest(self.r, self.games)]
        self.assertIn("1", got)
        self.assertNotIn("2", got)  # another console
        self.assertNotIn("3", got)

    def test_dismissed_not_offered(self):
        self.assertNotIn("1", [g.id for g in rm.suggest(self.r, self.games, {"1"})])

    def test_store_and_apply(self):
        store = SimpleNamespace(data={}, _lock=threading.RLock(), save=lambda: None)
        rm.confirm(store, "p", "4")
        rm.dismiss(store, "p", "1")
        self.assertEqual(rm.confirmed(store), {"p": "4"})
        self.assertEqual(rm.dismissed(store, "p"), {"1"})
        found = {"p": rc.RomMatch("mismatch", "/old")}
        out = rm.apply_confirmed(found, rm.confirmed(store), self.games)
        self.assertEqual((out["p"].status, out["p"].game_id), ("likely", "4"))
        self.assertEqual(found["p"].status, "mismatch")  # the input is left alone
        self.assertEqual(rm.apply_confirmed(found, {"p": "gone"}, self.games)["p"].status, "mismatch")
        rm.forget(store, "p")
        self.assertEqual((rm.confirmed(store), rm.dismissed(store, "p")), ({}, set()))




class MarkTests(unittest.TestCase):
    """"Mark as correct": the player's word that the game on this PC is the right one."""

    def setUp(self):
        self.store = SimpleNamespace(data={}, _lock=threading.RLock(), save=lambda: None)

    def test_marks_a_guess_and_a_mismatch(self):
        found = {"a": rc.RomMatch("likely", "/g/a.iso"), "b": rc.RomMatch("mismatch", "/g/b.iso"), "c": rc.RomMatch("verified", "/g/c.iso")}
        rm.mark_ok(self.store, "a", "/g/a.iso")
        rm.mark_ok(self.store, "b", "/g/b.iso")
        out = rm.apply_marks(found, rm.marks(self.store))
        self.assertTrue(out["a"].confirmed and out["b"].confirmed)
        self.assertEqual(out["b"].status, "mismatch")  # (what the check found is kept; the mark sits on top)
        self.assertFalse(found["a"].confirmed)  # (the original is not changed)

    def test_a_mark_belongs_to_its_file(self):
        rm.mark_ok(self.store, "a", "/g/old.iso")
        out = rm.apply_marks({"a": rc.RomMatch("likely", "/g/new.iso")}, rm.marks(self.store))
        self.assertFalse(out["a"].confirmed)

    def test_marks_leave_remote_and_missing_matches_alone(self):
        rm.mark_ok(self.store, "a", "")
        rm.mark_ok(self.store, "gone", "")
        out = rm.apply_marks({"a": rc.RomMatch("likely", "/g/a", "", "g", True)}, rm.marks(self.store))
        self.assertFalse(out["a"].confirmed)
        self.assertNotIn("gone", out)

    def test_unmark_and_forget(self):
        rm.mark_ok(self.store, "a", "/x")
        rm.unmark_ok(self.store, "a")
        self.assertEqual(rm.marks(self.store), {})
        rm.mark_ok(self.store, "a", "/x")
        rm.forget(self.store, "a")  # Change game > clear also takes the mark away
        self.assertEqual(rm.marks(self.store), {})

    def test_choosing_a_game_counts_as_confirming_it(self):
        out = rm.apply_confirmed({}, {"p": "1"}, [game("1", "Halo 3")])
        self.assertTrue(out["p"].confirmed)

    def test_the_flag_is_saved_with_the_match(self):
        raw = {"p": {"status": "likely", "path": "/a", "confirmed": True}, "q": {"status": "likely", "path": "/b"}}
        store = SimpleNamespace(data={"owned": raw}, _lock=threading.RLock())
        got = rc.Store.owned(store)
        self.assertTrue(got["p"].confirmed)
        self.assertFalse(got["q"].confirmed)


if __name__ == "__main__":
    unittest.main()
