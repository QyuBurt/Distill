"""A game's EmuMovies video fetched by itself: the quality choice and its fallbacks, when a game is looked up and when it is left alone,
what is remembered (none this week, the player took it away), and a fetched file kept for the game. No Qt, no network."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from distill import emumovies as em
from distill import gamemedia as mm
from distill import trailer
from distill import videofetch as vf

CREDS = ("someone", "secret")


def hit(tier: str) -> em.Hit:
    return em.Hit(tier, "Official", f"/Official/Video Snaps ({tier})/Sega Dreamcast (Video Snaps)({tier})/Rayman 2 - The Great Escape (USA).mp4", 1)


class Quality(unittest.TestCase):
    def tearDown(self):
        vf.set_quality(None)

    def test_sq_unless_chosen(self):
        self.assertEqual(vf.quality(), "SQ")
        for junk in (None, "", "ultra", 5):
            vf.set_quality(junk)
            self.assertEqual(vf.quality(), "SQ")
        vf.set_quality("hd")
        self.assertEqual(vf.quality(), "HD")

    def test_the_nearest_quality_is_used_when_the_wanted_one_is_missing(self):
        self.assertEqual(vf.order_for("SQ"), ["SQ", "HQ", "HD"])
        self.assertEqual(vf.order_for("HQ"), ["HQ", "SQ", "HD"])  # a tie goes to the smaller file
        self.assertEqual(vf.order_for("HD"), ["HD", "HQ", "SQ"])
        both = [hit("HD"), hit("HQ")]
        self.assertEqual(vf.pick(both, "SQ").tier, "HQ")
        self.assertEqual(vf.pick([hit("SQ")], "HD").tier, "SQ")
        self.assertEqual(vf.pick([hit("HD"), hit("HQ"), hit("SQ")], "HQ").tier, "HQ")
        self.assertIsNone(vf.pick([], "SQ"))


class Fetching(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="distill_videofetch_")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        (self.root / "media").mkdir()
        for p in (mock.patch.object(mm, "MEDIA_DIR", self.root / "media"), mock.patch.object(em, "credentials", lambda: CREDS)):
            p.start()
            self.addCleanup(p.stop)
        self.downloaded: list[str] = []

        def fake_download(url, dest_dir, progress=None, stop=None, **_k):
            self.downloaded.append(url)
            out = Path(dest_dir) / "trailer.mp4"
            out.write_bytes(b"v" * 20_000)
            return out

        p = mock.patch.object(trailer, "download", fake_download)
        p.start()
        self.addCleanup(p.stop)

    def find(self, *tiers):
        return mock.patch.object(em, "find", lambda *a, **k: [hit(t) for t in tiers])

    def test_the_wanted_quality_is_downloaded_and_kept(self):
        with self.find("HD", "HQ", "SQ"):
            path = vf.fetch("g1", "Rayman 2: The Great Escape", "Sega Dreamcast", want="HQ")
        self.assertEqual(path, mm.cached_video("g1"))
        self.assertIn("(HQ)", self.downloaded[0])
        self.assertFalse(vf.lacks("g1"))

    def test_sq_is_the_default(self):
        with self.find("HD", "HQ", "SQ"):
            vf.fetch("g1", "Rayman 2", "Sega Dreamcast")
        self.assertIn("Video%20Snaps%20(SQ)", self.downloaded[0])

    def test_no_login_means_no_looking(self):
        with mock.patch.object(em, "credentials", lambda: None), self.find("SQ") as _:
            self.assertFalse(vf.lacks("g1"))
            self.assertIsNone(vf.fetch("g1", "Rayman 2", "Sega Dreamcast"))
        self.assertEqual(self.downloaded, [])

    def test_a_video_the_game_has_is_never_replaced(self):
        clip = self.root / "mine.mp4"
        clip.write_bytes(b"m" * 5000)
        mm.set_video("g1", clip)
        with self.find("SQ"):
            self.assertFalse(vf.lacks("g1", retry=True))
            self.assertEqual(vf.fetch("g1", "Rayman 2", "Sega Dreamcast"), mm.cached_video("g1"))
        self.assertEqual(self.downloaded, [])
        self.assertEqual(mm.cached_video("g1").read_bytes(), b"m" * 5000)

    def test_none_on_emumovies_is_remembered_for_a_week_unless_asked_again(self):
        with self.find():
            self.assertIsNone(vf.fetch("g1", "Unknown Game", "Sega Dreamcast"))
        self.assertTrue(mm.recently_missed("g1", "video"))
        self.assertFalse(vf.lacks("g1"))
        self.assertTrue(vf.lacks("g1", retry=True))

    def test_a_server_that_cannot_be_reached_is_not_remembered_as_none(self):
        def down(*_a, **_k):
            raise OSError("no route")
        with mock.patch.object(em, "find", down):
            self.assertIsNone(vf.fetch("g1", "Rayman 2", "Sega Dreamcast"))
        self.assertFalse(mm.recently_missed("g1", "video"))
        self.assertTrue(vf.lacks("g1"))

    def test_a_failed_download_leaves_nothing_and_is_tried_again(self):
        def broken(*_a, **_k):
            raise trailer.TrailerError("EmuMovies couldn't send it")
        with self.find("SQ"), mock.patch.object(trailer, "download", broken):
            self.assertIsNone(vf.fetch("g1", "Rayman 2", "Sega Dreamcast"))
        self.assertIsNone(mm.cached_video("g1"))
        self.assertTrue(vf.lacks("g1"))

    def test_a_video_the_player_removed_is_not_fetched_again_until_one_is_chosen(self):
        clip = self.root / "mine.mp4"
        clip.write_bytes(b"m" * 5000)
        mm.set_video("g1", clip)
        plan = mm.MediaPlan()
        plan.video = ("clear", "")
        mm.apply_plan("g1", plan)
        self.assertIsNone(mm.cached_video("g1"))
        self.assertTrue(mm.video_off("g1"))
        self.assertFalse(vf.lacks("g1", retry=True))
        mm.set_video("g1", clip)  # choosing one again turns it back on
        self.assertFalse(mm.video_off("g1"))
        mm.clear_video("g1")
        self.assertTrue(vf.lacks("g1"))

    def test_the_markers_are_not_taken_for_videos(self):
        mm.note_video_miss("g1")
        mm.turn_video_off("g2")
        self.assertIsNone(mm.cached_video("g1"))
        self.assertIsNone(mm.cached_video("g2"))
        self.assertEqual(mm.media_index()[1], {})


if __name__ == "__main__":
    unittest.main()
