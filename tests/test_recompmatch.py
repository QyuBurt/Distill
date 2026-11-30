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


if __name__ == "__main__":
    unittest.main()
