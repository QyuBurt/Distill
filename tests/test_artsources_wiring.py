"""The extra art sources as Games uses them: a cover found after LaunchBox and SteamGridDB come up empty (and the rules around it), the cover
picker's list, and screenshots / candidates in gamemedia. The sources themselves are in test_artsources.py; here they are replaced."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import artsources as A
from distill import gamemedia as mm
from distill import games as gm
from distill import recomps as rc

PNG = b"\x89PNG" + b"0" * 2000


def game(**kw):
    return gm.Game("g1", kw.pop("title", "Sonic The Hedgehog"), kw.pop("system", "Mega Drive"), kw.pop("path", "C:/roms/Sonic The Hedgehog (USA).md"),
                   region=kw.pop("region", "USA"), **kw)


class CoverCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.art = Path(self.tmp.name)
        self.asked = []
        self.fetched = []
        self.pairs = [("libretro", "https://thumbnails.libretro.com/a.png")]
        self.state_busy = False

        def cover_urls(q, state=None):
            self.asked.append(q)
            if state is not None:
                state.tried.append("libretro")
                state.busy = self.state_busy
            yield from self.pairs

        def image(url):
            self.fetched.append(url)
            return PNG

        for p in (mock.patch.object(rc, "art_dir", lambda: self.art), mock.patch.object(rc, "fetch_cover", lambda *a, **k: None),
                  mock.patch.object(rc, "_image", image), mock.patch.object(A, "cover_urls", cover_urls)):
            p.start()
            self.addCleanup(p.stop)


class FallbackCoverTests(CoverCase):
    def test_found_after_the_others_and_kept_with_its_source(self):
        got = gm.fetch_cover(game())
        self.assertEqual(got, self.art / "g1.png")
        self.assertEqual((self.art / "g1.src").read_text(), "libretro")
        q = self.asked[0]
        self.assertEqual((q.title, q.system, q.region, q.stem), ("Sonic The Hedgehog", "Mega Drive", "USA", "Sonic The Hedgehog (USA)"))

    def test_a_server_game_gives_no_file_name(self):
        gm.fetch_cover(game(source="romm"))
        self.assertEqual(self.asked[0].stem, "")

    def test_nothing_found_is_remembered_for_this_name_only(self):
        self.pairs = []
        self.assertIsNone(gm.fetch_cover(game()))
        self.assertEqual(len(self.asked), 1)
        self.assertIsNone(gm.fetch_cover(game()))  # not asked again
        self.assertEqual(len(self.asked), 1)
        self.assertIsNone(gm.fetch_cover(game(), retry=True))  # unless the player says look again
        self.assertEqual(len(self.asked), 2)
        gm.fetch_cover(game(title="Another Name"))  # a new name is worth a new look
        self.assertEqual(len(self.asked), 3)

    def test_a_busy_site_is_not_taken_for_nothing(self):
        self.pairs, self.state_busy = [], True
        gm.fetch_cover(game())
        self.assertFalse((self.art / "g1.fbmiss").exists())
        gm.fetch_cover(game())
        self.assertEqual(len(self.asked), 2)  # asked again straight away

    def test_a_picture_that_is_not_one_is_skipped(self):
        self.pairs = [("libretro", "https://x/bad.png"), ("gametdb", "https://x/good.png")]
        with mock.patch.object(rc, "_image", lambda url: None if "bad" in url else PNG):
            gm.fetch_cover(game())
        self.assertEqual((self.art / "g1.src").read_text(), "gametdb")

    def test_never_over_a_cover_the_player_chose_or_removed(self):
        for src in (rc.REMOVED_SRC, rc.CUSTOM_SRC):
            (self.art / "g1.src").write_text(src)
            self.assertIsNone(gm.fetch_cover(game())) if src == rc.REMOVED_SRC else gm.fetch_cover(game())
        self.assertEqual(self.asked, [])

    def test_launchbox_still_comes_first(self):
        with mock.patch.object(rc, "fetch_cover", lambda *a, **k: self.art / "lb.jpg"):
            self.assertEqual(gm.fetch_cover(game()), self.art / "lb.jpg")
        self.assertEqual(self.asked, [])

    def test_the_picker_gets_the_extra_covers_for_a_launchbox_platform_name(self):
        self.pairs = [("libretro", "https://x/1.png"), ("igdb", "https://x/2.png"), ("igdb", "https://x/1.png")]
        self.assertEqual(gm.fallback_cover_urls("Sonic", "Sega Genesis"), ["https://x/1.png", "https://x/2.png"])  # no duplicates
        self.assertEqual(self.asked[0].system, gm.LB_TO_SYSTEM.get("Sega Genesis", "Sega Genesis"))


class DetailsTests(unittest.TestCase):
    def setUp(self):
        import urllib.error  # noqa: PLC0415
        self.down = mock.patch.object(rc, "_get", mock.Mock(side_effect=urllib.error.URLError("down")))
        self.down.start()
        self.addCleanup(self.down.stop)

    def test_description_from_the_extra_sources_when_launchbox_has_none(self):
        facts = A.Facts(summary="A fast platformer.", developer="Sonic Team", publisher="Sega", genres="Platform", year="1991")
        with mock.patch.object(A, "info", lambda q, state=None: facts):
            got = gm.launchbox_details(game())
        self.assertEqual((got.overview, got.developers, got.publishers, got.genres, got.released),
                         ("A fast platformer.", "Sonic Team", "Sega", "Platform", "1991"))

    def test_nothing_anywhere_is_still_empty(self):
        with mock.patch.object(A, "info", lambda q, state=None: None):
            self.assertTrue(gm.launchbox_details(game()).empty())
        with mock.patch.object(A, "info", mock.Mock(side_effect=ValueError("odd"))):
            self.assertTrue(gm.launchbox_details(game()).empty())  # a source that breaks never takes the page down


class MediaCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.busy = False
        self.pairs = [("libretro", "https://x/snap.png"), ("igdb", "https://x/s1.jpg")]
        self.systems = []

        def shot_urls(q, state=None, limit=8, only=None):
            self.systems.append(q.system)
            if state is not None:
                state.busy = self.busy
            yield from self.pairs[:limit]

        def download(url, dest):
            dest.write_bytes(b"\xff\xd8" + b"0" * 50)
            return True

        for p in (mock.patch.object(mm, "MEDIA_DIR", Path(self.tmp.name)), mock.patch.object(mm, "launchbox_images", lambda i: {"screenshots": [], "fanart": []}),
                  mock.patch.object(mm, "lb_game_id", lambda t, s: ""), mock.patch.object(mm, "_download", download),
                  mock.patch.object(A, "shot_urls", shot_urls)):
            p.start()
            self.addCleanup(p.stop)


class ScreenshotTests(MediaCase):
    def test_used_when_launchbox_has_none(self):
        got = mm.fetch_screenshots("g1", "Sonic", "Sega Genesis")
        self.assertEqual(len(got), 2)
        self.assertEqual(self.systems, [gm.LB_TO_SYSTEM.get("Sega Genesis", "Sega Genesis")])

    def test_nothing_found_is_remembered_unless_a_site_was_busy(self):
        self.pairs = []
        self.busy = True
        mm.fetch_screenshots("g1", "Sonic", "Sega Genesis")
        self.assertFalse((Path(self.tmp.name) / "shot_g1.miss").exists())
        self.busy = False
        mm.fetch_screenshots("g1", "Sonic", "Sega Genesis")
        self.assertTrue((Path(self.tmp.name) / "shot_g1.miss").exists())

    def test_candidates_are_labelled_with_the_source(self):
        with mock.patch.object(mm.rc, "sgdb_games", lambda *a, **k: []):
            found = mm.art_candidates("shots", "Sonic", "Sega Genesis")
        self.assertEqual(found, [("https://x/snap.png", "libretro thumbnails"), ("https://x/s1.jpg", "IGDB")])
        self.assertEqual(mm.art_candidates("disc", "Sonic", "Sega Genesis"), [])  # only screenshots come from the extra sources


if __name__ == "__main__":
    unittest.main()
