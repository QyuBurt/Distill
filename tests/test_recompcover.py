"""Where the recomp Game card gets its cover (recompcover.py, and the title lookup in games.py). No Qt, no network."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from distill import games as gm
from distill import recompcover as cv
from distill import recomps as rc


def recomp(game="Sonic Unleashed", system="Xbox 360"):
    return SimpleNamespace(id="p1", game=game, system=system, repo="x/none", name="P")


def lib(gid, name, system="Xbox 360"):
    return SimpleNamespace(id=gid, name=name, system=system, path=f"/g/{name}.iso")


class TitleTests(unittest.TestCase):
    def test_the_same_title_on_the_same_console_has_one_cover_name(self):
        a = gm.title_cover_id("Sonic Unleashed", "Xbox 360")
        self.assertEqual(a, gm.title_cover_id("sonic  unleashed!", "Xbox 360"))
        self.assertNotEqual(a, gm.title_cover_id("Sonic Unleashed", "PlayStation 3"))
        self.assertTrue(a.startswith("t-"))  # never mistaken for a library game's id ("g...")

    def test_lookup_names_the_console_the_way_the_library_does(self):
        self.assertEqual(gm.title_shim("Halo", "Xbox 360").system, "Microsoft Xbox 360")


class SameGameTests(unittest.TestCase):
    def setUp(self):
        self.r = recomp()
        self.games = [lib("1", "Sonic Unleashed (USA)"), lib("2", "Sonic Unleashed", "PlayStation 3"), lib("3", "Sonic Unleashed 2"),
                      lib("4", "Halo 3"), lib("5", "Unleashed, Sonic (Europe)")]

    def test_notes_are_taken_off_and_the_console_must_match(self):
        self.assertEqual([g.id for g in cv.same_game(self.r, self.games)], ["1"])

    def test_a_close_name_does_not_lend_its_poster(self):
        r = recomp("Metal Gear Solid", "PlayStation")
        got = cv.same_game(r, [lib("a", "Metal Gear Solid 2", "PlayStation"), lib("b", "Metal Gear Solid (USA) (Disc 1)", "PlayStation")])
        self.assertEqual([g.id for g in got], ["b"])

    def test_a_trailing_article_is_put_back(self):
        r = recomp("The Legend of Zelda: Ocarina of Time", "Nintendo 64")
        got = cv.same_game(r, [lib("z", "Legend of Zelda, The - Ocarina of Time (USA)", "Nintendo 64")])
        self.assertEqual([g.id for g in got], ["z"])

    def test_the_needs_list_other_names_count(self):
        want = SimpleNamespace(title="Sonic Unleashed", alt=["Sonic World Adventure"])
        got = cv.same_game(self.r, [lib("w", "Sonic World Adventure (Japan)")], want)
        self.assertEqual([g.id for g in got], ["w"])

    def test_from_library_takes_the_first_one_that_has_a_cover(self):
        games = [lib("1", "Sonic Unleashed (USA)"), lib("6", "Sonic Unleashed (Europe)")]
        covers = {"6": Path("/c/6.jpg")}
        self.assertEqual(cv.from_library(self.r, games, lambda g: covers.get(g.id)), Path("/c/6.jpg"))
        self.assertIsNone(cv.from_library(self.r, games, lambda g: None))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.r = recomp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(rc, "art_dir", lambda: Path(self.tmp.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.want = SimpleNamespace(title="Sonic Unleashed", alt=[])

    def test_a_matched_game_with_a_cover_uses_it(self):
        g = lib("1", "Sonic Unleashed (USA)")
        p = cv.plan(self.r, g, self.want, [g], lambda x: Path("/c/1.jpg"))
        self.assertEqual((p.path, p.ask), (Path("/c/1.jpg"), None))

    def test_a_matched_game_without_a_cover_is_looked_up_as_that_game(self):
        g = lib("1", "Sonic Unleashed (USA)")
        p = cv.plan(self.r, g, self.want, [g], lambda x: None)
        self.assertIsNone(p.path)
        self.assertEqual((p.ask.key, p.ask.game), ("1", g))

    def test_a_library_game_of_the_same_name_lends_its_poster_with_no_lookup(self):
        g = lib("1", "Sonic Unleashed (USA)")
        p = cv.plan(self.r, None, self.want, [g], lambda x: Path("/c/1.jpg"))
        self.assertEqual((p.path, p.ask), (Path("/c/1.jpg"), None))

    def test_otherwise_the_title_is_looked_up_once_under_its_own_name(self):
        p = cv.plan(self.r, None, self.want, [lib("4", "Halo 3")], lambda x: None)
        self.assertIsNone(p.path)
        self.assertEqual((p.ask.title, p.ask.system, p.ask.game), ("Sonic Unleashed", "Xbox 360", None))
        self.assertEqual(p.ask.key, gm.title_cover_id("Sonic Unleashed", "Xbox 360"))

    def test_a_cover_found_for_the_title_before_is_shown_without_asking_again(self):
        cached = Path(self.tmp.name) / f"{gm.title_cover_id('Sonic Unleashed', 'Xbox 360')}.jpg"
        cached.write_bytes(b"x")
        p = cv.plan(self.r, None, self.want, [], lambda x: None)
        self.assertEqual((p.path, p.ask), (cached, None))

    def test_no_title_no_lookup(self):
        p = cv.plan(recomp(game=""), None, None, [], lambda x: None)
        self.assertEqual((p.path, p.ask), (None, None))


class FetchTests(unittest.TestCase):
    def test_a_library_game_is_looked_up_as_itself_and_a_bare_title_by_title(self):
        g = lib("1", "Sonic Unleashed (USA)")
        with mock.patch.object(gm, "fetch_cover", return_value=Path("/c/1.jpg")) as a, mock.patch.object(gm, "fetch_title_cover", return_value=Path("/c/t.jpg")) as b:
            self.assertEqual(cv.fetch(cv.Ask("1", g.name, g.system, g), "key"), Path("/c/1.jpg"))
            a.assert_called_once_with(g, "key", False)
            self.assertEqual(cv.fetch(cv.Ask("t-1", "Halo 3", "Xbox 360"), "", True), Path("/c/t.jpg"))
            b.assert_called_once_with("Halo 3", "Xbox 360", "", True)

    def test_the_title_lookup_is_the_library_lookup(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rc, "art_dir", lambda: Path(tmp)), \
                mock.patch.object(rc, "fetch_cover", return_value=Path("/c/x.jpg")) as f:
            self.assertEqual(gm.fetch_title_cover("Halo 3", "Xbox 360", "k"), Path("/c/x.jpg"))
            target = f.call_args_list[0].args[0]
            self.assertEqual((target.game, target.system, target.id), ("Halo 3", "Microsoft Xbox 360", gm.title_cover_id("Halo 3", "Xbox 360")))

    def test_steamgriddb_is_tried_with_the_players_key_when_launchbox_has_nothing(self):
        calls = []

        def fake(target, token="", retry=False, sgdb_key=""):
            calls.append(sgdb_key)
            return None if not sgdb_key else Path("/c/sg.jpg")
        with mock.patch.object(rc, "fetch_cover", fake):
            self.assertEqual(gm.fetch_title_cover("Halo 3", "Xbox 360", "k"), Path("/c/sg.jpg"))
        self.assertEqual(calls, ["", "k"])


if __name__ == "__main__":
    unittest.main()
