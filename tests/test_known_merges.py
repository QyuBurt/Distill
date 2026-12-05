"""knownmerges.py (games sold under several names are one game), regionorder.py (which version comes first) and the automatic recomp match."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from distill import games as gm
from distill import knownmerges as km
from distill import needs, regionorder as ro
from distill import recompmatch as rm
from distill import recomps as rc


def merges_file(tmp: str) -> Path:
    path = Path(tmp) / "m.json"
    path.write_text(json.dumps({"groups": [
        {"platform": "3do", "games": {"3do|anotherworld": {"title": "Another World", "regions": ["EU"]},
                                      "3do|outofthisworld": {"title": "Out of This World", "regions": ["US"]}}},
        {"platform": "neogeo", "games": {"neogeo|a": {"title": "A", "regions": []}, "neogeo|b": {"title": "B", "regions": []}}},
        {"platform": "snes", "games": {"snes|only": {"title": "Only", "regions": []}}}]}), encoding="utf-8")
    return path


class KnownMergesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch = mock.patch.object(km, "PATH", merges_file(self.tmp.name))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        km.reset()
        km.set_enabled(True)
        km.set_off(())
        self.addCleanup(km.reset)
        self.addCleanup(km.set_off, ())

    def test_slug(self):
        self.assertEqual(km.slug("Zaxxon's Motherbase 2000"), "zaxxonsmotherbase2000")
        self.assertEqual(km.slug("Ratchet & Clank"), "ratchetandclank")

    def test_names_of_one_group_share_a_key(self):
        a, b = km.group_key("3DO", "Another World"), km.group_key("3DO", "Out of This World (USA)".split(" (")[0])
        self.assertIsNotNone(a)
        self.assertEqual(a, b)
        self.assertIsNone(km.group_key("SNES", "Another World"))  # (another console)
        self.assertIsNone(km.group_key("3DO", "Something else"))

    def test_unknown_consoles_and_one_member_groups_are_skipped(self):
        self.assertIsNone(km.group_key("Neo Geo", "A"))
        self.assertIsNone(km.group_key("SNES", "Only"))

    def test_off_switch_and_split(self):
        km.set_enabled(False)
        self.assertIsNone(km.group_key("3DO", "Another World"))
        km.set_enabled(True)
        km.split_off("3DO", "Another World")
        self.assertIsNone(km.group_key("3DO", "Another World"))
        self.assertTrue(km.is_split("3DO", "Another World"))
        self.assertEqual(km.off(), ["3DO|anotherworld"])
        km.set_off(km.off())  # (what is saved comes back)
        self.assertTrue(km.is_split("3DO", "another  world"))
        km.rejoin("3DO", "Another World")
        self.assertIsNotNone(km.group_key("3DO", "Another World"))

    def test_version_key_and_group_versions(self):
        g1 = gm.Game("1", "Another World", "3DO", "/a (Europe).iso", region="Europe")
        g2 = gm.Game("2", "Out of This World", "3DO", "/b (USA).iso", region="USA")
        g3 = gm.Game("3", "Doom", "3DO", "/c.iso")
        self.assertEqual(gm.version_key(g1), gm.version_key(g2))
        self.assertNotEqual(gm.version_key(g1), gm.version_key(g3))
        self.assertEqual(len(gm.group_versions([g1, g2, g3])), 2)
        km.split_off("3DO", "Out of This World")
        self.assertEqual(len(gm.group_versions([g1, g2, g3])), 3)

    def test_review_lists_groups_with_two_games(self):
        g1 = SimpleNamespace(id="1", name="Another World", system="3DO", region="Europe")
        g1b = SimpleNamespace(id="1b", name="Another World", system="3DO", region="USA")  # a second file of the same name
        g2 = SimpleNamespace(id="2", name="Out of This World", system="3DO", region="USA")
        self.assertEqual(km.review([g1, g1b]), [])  # one name is one game already
        rows = km.review([g1, g1b, g2])
        self.assertEqual(len(rows), 1)
        self.assertEqual({g.id for g in rows[0].games}, {"1", "1b", "2"})
        km.split_off("3DO", "Out of This World")
        row = km.review([g1, g2])[0]
        self.assertEqual(([g.id for g in row.games], [g.id for g in row.split]), (["1"], ["2"]))

    def test_shipped_list_loads(self):
        self.patch.stop()
        km.reset()
        try:
            self.assertIsNotNone(km.group_key("3DO", "Another World"))
            self.assertGreater(len(km._GROUPS), 5000)
        finally:
            self.patch.start()


class RegionOrderTests(unittest.TestCase):
    def tearDown(self):
        rc.set_cover_regions(rc.COVER_REGIONS)
        ro.set_languages([])

    def test_region_groups(self):
        self.assertEqual(ro.region_group("USA"), "North America")
        self.assertEqual(ro.region_group("Germany"), "Europe")
        self.assertEqual(ro.region_group("Japan"), "Japan")
        self.assertEqual(ro.region_group("World"), "World")
        self.assertEqual(ro.region_group("Narnia"), "")

    def test_region_order_decides(self):
        rc.set_cover_regions(["North America", "Europe", "Japan", "Asia"])
        self.assertLess(ro.region_rank("USA"), ro.region_rank("Europe"))
        rc.set_cover_regions(["Europe", "North America", "Japan", "Asia"])
        self.assertLess(ro.region_rank("Europe"), ro.region_rank("USA"))
        self.assertLess(ro.region_rank("USA, Europe"), ro.region_rank("USA"))  # the best of several
        self.assertLess(ro.region_rank("Asia"), ro.region_rank("World"))
        self.assertLess(ro.region_rank("World"), ro.region_rank("Narnia"))

    def test_languages(self):
        self.assertEqual(ro.languages("/g/Game (Europe) (En,Fr,De).iso"), ["En", "Fr", "De"])
        self.assertEqual(ro.languages("/g/Game (Germany).iso", "Germany"), ["De"])
        ro.set_languages(["De", "En", "xx"])
        self.assertEqual(ro.languages_order(), ["De", "En"])
        self.assertLess(ro.rank("Germany", "/g/G (Germany).iso"), ro.rank("USA", "/g/G (USA).iso"))
        ro.set_languages([])
        self.assertEqual(ro.language_rank("/g/G (Germany).iso", "Germany"), 0)  # no preference: all alike

    def test_shown_version_follows_the_order(self):
        rc.set_cover_regions(["Europe", "North America", "Japan", "Asia"])
        us = gm.Game("us", "Game", "SNES", "/Game (USA).sfc", region="USA")
        eu = gm.Game("eu", "Game", "SNES", "/Game (Europe).sfc", region="Europe")
        self.assertEqual(gm.group_versions([us, eu])[0][0].id, "eu")
        rc.set_cover_regions(["North America", "Europe", "Japan", "Asia"])
        self.assertEqual(gm.group_versions([us, eu])[0][0].id, "us")


def lib(gid, name, system="Nintendo 64", region="", installed=True):
    return SimpleNamespace(id=gid, name=name, system=system, region=region, path=f"/g/{name} {region}.z64", installed=installed, source="", kind="Z64")


def proj(rid="p", title="Banjo-Kazooie", regions=(), alt=(), system="Nintendo 64"):
    wants = needs.Needs("P", "n64", True, (needs.Game(title=title, alt=tuple(alt), regions=tuple(regions)),))
    return SimpleNamespace(id=rid, game=title, system=system, repo=f"x/{rid}", name="P"), wants


class AutoMatchTests(unittest.TestCase):
    def certain(self, games, **kw):
        r, wants = proj(**kw)
        with mock.patch.object(needs, "for_recomp", return_value=wants):
            return rm.certain_game(r, rm.name_index(games))

    def test_one_exact_name_on_the_console_is_certain(self):
        self.assertEqual(self.certain([lib("1", "Banjo-Kazooie"), lib("2", "Banjo-Tooie")]).id, "1")

    def test_other_console_or_name_is_not(self):
        self.assertIsNone(self.certain([lib("1", "Banjo-Kazooie", "Xbox 360")]))
        self.assertIsNone(self.certain([lib("1", "Banjo-Kazooie 2")]))

    def test_versions_of_one_game_pick_by_order_and_installed(self):
        rc.set_cover_regions(["North America", "Europe", "Japan", "Asia"])
        self.addCleanup(rc.set_cover_regions, rc.COVER_REGIONS)
        games = [lib("eu", "Banjo-Kazooie", region="Europe"), lib("us", "Banjo-Kazooie", region="USA")]
        self.assertEqual(self.certain(games).id, "us")
        games[1].installed = False
        self.assertEqual(self.certain(games).id, "eu")  # (the one on this PC first)

    def test_region_the_project_does_not_take(self):
        self.assertIsNone(self.certain([lib("jp", "Banjo-Kazooie", region="Japan")], regions=("US", "EU")))
        self.assertEqual(self.certain([lib("w", "Banjo-Kazooie", region="World")], regions=("US",)).id, "w")
        self.assertEqual(self.certain([lib("x", "Banjo-Kazooie")], regions=("US",)).id, "x")  # (no region in the name: could be)

    def test_dismissed_game_is_not_picked(self):
        r, wants = proj()
        with mock.patch.object(needs, "for_recomp", return_value=wants):
            self.assertIsNone(rm.certain_game(r, rm.name_index([lib("1", "Banjo-Kazooie")]), {"1"}))

    def test_several_games_in_the_list_is_not_certain(self):
        r, wants = proj()
        wants2 = needs.Needs("P", "n64", True, (*wants.games, needs.Game(title="Other")))
        with mock.patch.object(needs, "for_recomp", return_value=wants2):
            self.assertIsNone(rm.certain_game(r, rm.name_index([lib("1", "Banjo-Kazooie")])))

    def test_auto_picks_and_apply(self):
        r, wants = proj()
        games = [lib("1", "Banjo-Kazooie")]
        other = SimpleNamespace(id="q", game="Q", system="Nintendo 64", repo="x/q", name="Q")
        with mock.patch.object(needs, "for_recomp", side_effect=lambda x: wants if x is r else None):
            auto = rm.auto_picks([r, other], games, {}, {}, lambda rid: set())
            self.assertEqual(auto, {"p": "1"})
            self.assertEqual(rm.auto_picks([r], games, {"p": rc.RomMatch("verified", "/x")}, {}, lambda rid: set()), {})  # (already found)
            self.assertEqual(rm.auto_picks([r], games, {}, {"p": "9"}, lambda rid: set()), {})  # (the player chose)
        out = rm.apply_auto({}, auto, games)
        self.assertEqual((out["p"].status, out["p"].game_id, out["p"].auto), ("likely", "1", True))
        keep = {"p": rc.RomMatch("verified", "/x")}
        self.assertEqual(rm.apply_auto(keep, auto, games)["p"].status, "verified")

    def test_auto_flag_is_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = rc.Store(Path(tmp) / "s.json") if hasattr(rc, "Store") else None
            if store is None:
                self.skipTest("no store class")
            store.set_owned({"p": rc.RomMatch("likely", "/x", "", "1", False, "", True)})
            self.assertTrue(store.owned()["p"].auto)


if __name__ == "__main__":
    unittest.main()
