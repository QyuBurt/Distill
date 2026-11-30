"""The Game card's wording and the slimmed warnings (recompcard.py), and the Match window's library search. No Qt."""
import unittest
from types import SimpleNamespace

from distill import needs, recompcard as cc
from distill import recompmatch as rm
from distill import recomps as rc


def game(gid, name, system="PlayStation 4", path=True):
    return SimpleNamespace(id=gid, name=name, system=system, path=f"/g/{name}.pkg" if path else "")


class PhaseTests(unittest.TestCase):
    def test_phases(self):
        self.assertEqual(cc.phase(None), cc.NONE)
        self.assertEqual(cc.phase(rc.RomMatch("verified", "/a")), cc.READY)
        self.assertEqual(cc.phase(rc.RomMatch("likely", "/a")), cc.LIKELY)
        self.assertEqual(cc.phase(rc.RomMatch("mismatch", "/a")), cc.MISMATCH)
        remote = rc.RomMatch("likely", "/a", "", "g1", True, "RomM")
        self.assertEqual(cc.phase(remote), cc.REMOTE)
        self.assertEqual(cc.phase(remote, downloading=True), cc.DOWNLOADING)
        self.assertIn("RomM", cc.status_text(cc.REMOTE, remote))

    def test_where(self):
        self.assertEqual(cc.where_text(rc.RomMatch("likely", "/x/y/Bloodborne.pkg")), "Bloodborne.pkg")
        self.assertEqual(cc.where_text(None), "")


class ChipTests(unittest.TestCase):
    def test_bloodborne_like(self):
        g = needs.Game("Bloodborne", kinds=("folder",), regions=("US", "EU"), serials=("CUSA-00900", "CUSA-00207", "CUSA-03173", "CUSA-03179"), dlc="optional")
        chips = dict(cc.need_chips(g))
        self.assertEqual(chips["Extracted folder"], "accent")
        self.assertIn("US / EU", chips)
        self.assertIn("CUSA-00900 +3", chips)
        self.assertEqual(chips["DLC optional"], "muted")

    def test_folder_kinds_say_it_once(self):
        g = needs.Game("X", kinds=("xex", "folder", "iso"))
        self.assertEqual(cc.need_chips(g)[0][0], "Extracted folder or ISO")

    def test_none(self):
        self.assertEqual(cc.need_chips(None), [])
        self.assertEqual(cc.need_tip(None), "")

    def test_needed_dlc_warns(self):
        self.assertIn(("DLC needed", "warn"), cc.need_chips(needs.Game("X", dlc="needed")))


class WarningTests(unittest.TestCase):
    def test_worst_first_dedup_limit_no_ok(self):
        items = [("info", "a"), ("ok", "fine"), ("warn", "b"), ("bad", "c"), ("warn", "B "), ("info", "d")]
        self.assertEqual(cc.warnings(items, 3), [("bad", "c"), ("warn", "b"), ("info", "a")])

    def test_empty(self):
        self.assertEqual(cc.warnings([]), [])
        self.assertEqual(cc.warnings([("warn", "  ")]), [])


class GoneTests(unittest.TestCase):
    def test_one_short_line_each(self):
        r = SimpleNamespace(archived=True)
        from unittest import mock
        with mock.patch.object(rc, "gone_state", return_value="takedown"):
            lines = cc.gone_lines(r)
        self.assertEqual([k for k, _t in lines], ["bad", "warn"])
        self.assertIn("may not be possible to download it again", lines[0][1])  # the sentence the page's tests look for
        with mock.patch.object(rc, "gone_state", return_value="delisted"):
            self.assertIn("No longer listed", cc.gone_lines(SimpleNamespace(archived=False))[0][1])
        with mock.patch.object(rc, "gone_state", return_value=""):
            self.assertEqual(cc.gone_lines(SimpleNamespace(archived=False)), [])


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.r = SimpleNamespace(game="Bloodborne", system="PlayStation 4")
        self.games = [game("1", "Bloodborne"), game("2", "Bloodborne The Old Hunters"), game("3", "Demon's Souls", "PlayStation 5"),
                      game("4", "Dark Souls", "PlayStation 3"), game("5", "Nobody", path=False)]

    def test_console_only_by_default(self):
        got = [g.id for g in rm.search(self.r, self.games, "souls")]
        self.assertEqual(got, [])
        self.assertEqual([g.id for g in rm.search(self.r, self.games, "souls", everywhere=True)], ["4", "3"])

    def test_query_words_and_prefix_first(self):
        self.assertEqual([g.id for g in rm.search(self.r, self.games, "blood")], ["1", "2"])
        self.assertEqual([g.id for g in rm.search(self.r, self.games, "old hunters")], ["2"])

    def test_empty_query_lists_console_alphabetically_and_skips_pathless(self):
        self.assertEqual([g.id for g in rm.search(self.r, self.games)], ["1", "2"])


if __name__ == "__main__":
    unittest.main()
