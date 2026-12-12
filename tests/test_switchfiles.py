"""A Switch game's update and DLC are files of the game, not other versions of it: switchfiles.py tells them apart by title id, and the
library (games.group_versions / visible_versions / switch_choices) shows and starts only the game's own file. Names here are the ones from a
real library that listed four 'versions' of Mario Kart 8 Deluxe."""
from __future__ import annotations

import unittest

from tests import helpers  # noqa: F401

from distill import games as gm
from distill import switchfiles as sw

MK_BASE = "0100152000022000"
MK_UPD = "0100152000022800"
MK_DLC = "0100152000023001"
MK_NAMES = [
    f"Mario Kart 8 Deluxe [{MK_UPD}] [v1245184].nsp",
    f"Mario Kart 8 Deluxe [{MK_UPD}] [v1376256].nsp",
    f"Mario Kart 8 Deluxe [Wave 1] [{MK_DLC}] [v65536].nsp",
    "Mario Kart 8 Deluxe [v0].nsp",
]


def game(gid, name, system="Switch", title=None, **kw):
    return gm.Game(id=gid, title=title or name.split(" [")[0], system=system, path="/games/" + name, kind=name.rsplit(".", 1)[-1].upper(), **kw)


class TitleIdTests(unittest.TestCase):
    def test_a_game_its_update_and_its_dlc(self):
        self.assertEqual(sw.title_kind(MK_BASE), sw.BASE)
        self.assertEqual(sw.title_kind(MK_UPD), sw.UPDATE)
        self.assertEqual(sw.title_kind(MK_DLC), sw.DLC)

    def test_another_game(self):
        self.assertEqual([sw.title_kind(t) for t in ("01007EF00011E000", "01007EF00011E800", "01007EF00011F001", "01007EF00011F002")],
                         [sw.BASE, sw.UPDATE, sw.DLC, sw.DLC])

    def test_anything_else_is_unknown(self):
        for bad in ("", "123", "0100152000022ABC", "ZZ00152000022000", "0100152000022000F"):
            self.assertEqual(sw.title_kind(bad), sw.UNKNOWN, bad)

    def test_case_does_not_matter(self):
        self.assertEqual(sw.title_kind(MK_UPD.lower()), sw.UPDATE)

    def test_every_file_of_a_game_points_at_the_game(self):
        for tid in (MK_BASE, MK_UPD, MK_DLC, "0100152000023002", "01007EF00011F001"):
            self.assertEqual(sw.base_title_id(tid), sw.base_title_id(sw.base_title_id(tid)))
        self.assertEqual({sw.base_title_id(t) for t in (MK_BASE, MK_UPD, MK_DLC)}, {MK_BASE})
        self.assertEqual(sw.base_title_id("01007EF00011F001"), "01007EF00011E000")
        self.assertEqual(sw.base_title_id("nonsense"), "NONSENSE")


class ClassifyTests(unittest.TestCase):
    def test_the_four_files_of_the_screenshot(self):
        got = [(f.kind, f.certain) for f in map(sw.classify, MK_NAMES)]
        self.assertEqual(got, [(sw.UPDATE, True), (sw.UPDATE, True), (sw.DLC, True), (sw.BASE, True)])

    def test_the_title_id_wins_over_everything_else(self):
        f = sw.classify(f"Game [UPDATE] [{MK_BASE}][v0].nsp")
        self.assertEqual((f.kind, f.base_id), (sw.BASE, MK_BASE))

    def test_tags_in_round_brackets_work_too(self):
        f = sw.classify(f"Game ({MK_UPD}) (v131072).nsp")
        self.assertEqual((f.kind, f.title_id, f.version, f.base_id), (sw.UPDATE, MK_UPD, "131072", MK_BASE))

    def test_a_hash_is_not_a_title_id(self):
        self.assertEqual(sw.classify("Game [a1b2c3d4e5f60718].nsp").title_id, "")

    def test_the_names_own_words(self):
        for name, kind in (("Game [DLC].nsp", sw.DLC), ("Game (Update v1.2).nsp", sw.UPDATE), ("Game [UPD].nsp", sw.UPDATE),
                           ("Game [Base].nsp", sw.BASE), ("Game [Base + Update + DLC].nsp", sw.BASE), ("Game [Patch 2].nsp", sw.UPDATE)):
            f = sw.classify(name)
            self.assertEqual((f.kind, f.certain), (kind, True), name)

    def test_a_game_that_merely_has_update_in_its_title_is_still_a_game(self):
        self.assertEqual(sw.classify("Update Simulator 2000.nsp").kind, sw.BASE)

    def test_without_a_title_id_the_version_and_file_type_are_guesses(self):
        self.assertEqual((sw.classify("Game [v0].nsp").kind, sw.classify("Game [v0].nsp").certain), (sw.BASE, True))
        up = sw.classify("Game [v131072].nsp")
        self.assertEqual((up.kind, up.certain), (sw.UPDATE, False))
        for name in ("Game.nsp", "Game.xci", "Game [v131072].xci", "Game.nsz"):
            f = sw.classify(name)
            self.assertEqual((f.kind, f.certain), (sw.BASE if not name.endswith("[v131072].nsp") else sw.UPDATE, False), name)

    def test_a_cartridge_image_is_a_game_even_with_a_version(self):
        self.assertEqual(sw.classify("Game [v196608].xci").kind, sw.BASE)


class PlayableTests(unittest.TestCase):
    def pick(self, names):
        return sw.playable(names, lambda n: n)

    def test_only_the_game_of_the_screenshot_is_left(self):
        self.assertEqual(self.pick(MK_NAMES), ["Mario Kart 8 Deluxe [v0].nsp"])

    def test_two_dumps_of_the_game_are_both_kept(self):
        names = [f"G [{MK_BASE}][v0].nsp", f"G [{MK_BASE}][v0].xci", f"G [{MK_UPD}][v65536].nsp"]
        self.assertEqual(self.pick(names), names[:2])

    def test_updates_and_dlc_alone_are_all_kept(self):
        names = [f"G [{MK_UPD}][v65536].nsp", f"G [{MK_DLC}][v0].nsp"]
        self.assertEqual(self.pick(names), names)

    def test_an_update_the_name_proves_goes_even_beside_a_game_that_only_looks_like_one(self):
        names = ["G.nsp", f"G [{MK_UPD}][v65536].nsp"]
        self.assertEqual(self.pick(names), ["G.nsp"])

    def test_a_guessed_update_is_not_trusted_beside_a_guessed_game(self):
        names = ["G.nsp", "G [v65536].nsp"]
        self.assertEqual(self.pick(names), names)  # it could be a newer dump of the game: nothing is hidden on a guess alone

    def test_a_guessed_update_goes_beside_a_game_marked_v0(self):
        self.assertEqual(self.pick(["G [v0].nsp", "G [v65536].nsp"]), ["G [v0].nsp"])

    def test_order_is_kept(self):
        names = [f"B [{MK_BASE}][v0].xci", f"A [{MK_BASE}][v0].nsp"]
        self.assertEqual(self.pick(names), names)

    def test_nothing_is_nothing(self):
        self.assertEqual(self.pick([]), [])


class LibraryTests(unittest.TestCase):
    def mk(self, **kw):
        return [game(f"g{i}", n, **kw) for i, n in enumerate(MK_NAMES)]

    def test_one_poster_for_the_game_and_it_is_the_game_file(self):
        games = self.mk()
        [(shown, versions)] = gm.group_versions(games)
        self.assertEqual(shown.id, "g3")  # the v0 file, not the first one found
        self.assertEqual(len(versions), 4)  # an action on the poster still reaches every file

    def test_only_the_games_own_file_is_listed_as_a_version(self):
        [(_shown, versions)] = gm.group_versions(self.mk())
        self.assertEqual([g.id for g in gm.visible_versions(versions)], ["g3"])

    def test_a_favourite_update_does_not_take_the_poster(self):
        games = self.mk()
        games[0] = game("g0", MK_NAMES[0], favorite=True, last_played=999)
        [(shown, _v)] = gm.group_versions(games)
        self.assertEqual(shown.id, "g3")

    def test_dlc_with_a_name_of_its_own_joins_the_game_by_title_id(self):
        games = [game("base", f"Mario Kart 8 Deluxe [{MK_BASE}][v0].nsp"),
                 game("dlc", f"Booster Course Pass [{MK_DLC}][v0].nsp", title="Booster Course Pass"),
                 game("upd", f"Mario Kart 8 Deluxe [{MK_UPD}][v1376256].nsp")]
        grouped = gm.group_versions(games)
        self.assertEqual([(s.id, sorted(v.id for v in vs)) for s, vs in grouped], [("base", ["base", "dlc", "upd"])])

    def test_dlc_without_its_game_in_the_library_stays_visible(self):
        games = [game("dlc", f"Booster Course Pass [{MK_DLC}][v0].nsp", title="Booster Course Pass"), game("other", "Zelda [v0].nsp")]
        self.assertEqual(sorted(s.id for s, _ in gm.group_versions(games)), ["dlc", "other"])

    def test_dlc_of_another_game_is_not_folded_into_this_one(self):
        other_base, other_dlc = "01007EF00011E000", "01007EF00011F001"
        games = [game("mk", f"Mario Kart 8 Deluxe [{MK_BASE}][v0].nsp"), game("z", f"Zelda DLC [{other_dlc}][v0].nsp", title="Zelda DLC"),
                 game("zb", f"Zelda [{other_base}][v0].nsp", title="Zelda")]
        grouped = {s.id: sorted(v.id for v in vs) for s, vs in gm.group_versions(games)}
        self.assertEqual(grouped, {"mk": ["mk"], "zb": ["z", "zb"]})

    def test_other_platforms_are_untouched(self):
        games = [game(f"s{i}", n, system="SNES", title="Game") for i, n in enumerate(("Game (USA).sfc", "Game (Europe).sfc", "Game (Japan) [v1].sfc"))]
        [(_s, versions)] = gm.group_versions(games)
        self.assertEqual(len(gm.visible_versions(versions)), 3)

    def test_switch_2_is_treated_the_same(self):
        [(shown, versions)] = gm.group_versions(self.mk(system="Switch 2"))
        self.assertEqual((shown.id, [g.id for g in gm.visible_versions(versions)]), ("g3", ["g3"]))

    def test_a_game_with_no_recognisable_game_file_keeps_everything(self):
        games = [game("a", "Odd Game.nsp", title="Odd Game"), game("b", "Odd Game [v65536].nsp", title="Odd Game")]
        [(_s, versions)] = gm.group_versions(games)
        self.assertEqual(len(gm.visible_versions(versions)), 2)

    def test_visible_versions_of_nothing(self):
        self.assertEqual(gm.visible_versions([]), [])


class PickerTests(unittest.TestCase):
    def test_each_game_is_listed_once(self):
        games = [game(f"m{i}", n) for i, n in enumerate(MK_NAMES)]
        pz = "0100A1B2C3D4E000"
        games += [game("p0", f"Pokemon Legends Z-A [{pz}][v0].nsp", title="Pokemon Legends Z-A"),
                  game("p1", f"Pokemon Legends Z-A [{pz[:-3]}800][v65536].nsp", title="Pokemon Legends Z-A"),
                  game("p2", f"Pokemon Legends Z-A Mega Dimension [{pz[:-4]}F001][v0].nsp", title="Pokemon Legends Z-A Mega Dimension")]
        got = gm.switch_choices(games)
        self.assertEqual([(g.id, label) for g, label in got], [("m3", "Mario Kart 8 Deluxe"), ("p0", "Pokemon Legends Z-A")])

    def test_a_game_in_two_formats_is_listed_for_each_with_the_format(self):
        games = [game("a", f"Game [{MK_BASE}][v0].nsp", title="Game"), game("b", f"Game [{MK_BASE}][v0].xci", title="Game"),
                 game("u", f"Game [{MK_UPD}][v65536].nsp", title="Game")]
        self.assertEqual([(g.id, label) for g, label in gm.switch_choices(games)], [("a", "Game (NSP)"), ("b", "Game (XCI)")])

    def test_other_platforms_are_not_offered(self):
        self.assertEqual(gm.switch_choices([game("x", "Game.sfc", system="SNES")]), [])

    def test_sorted_by_name(self):
        games = [game("z", "Zelda [v0].nsp", title="Zelda"), game("a", "Animal Crossing [v0].nsp", title="Animal Crossing")]
        self.assertEqual([label for _g, label in gm.switch_choices(games)], ["Animal Crossing", "Zelda"])


if __name__ == "__main__":
    unittest.main()
