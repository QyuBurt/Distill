"""The frame-time fixes: attract mode's cached layers and lazy video frames, the facts split, the cover index snapshot, the shared show filter."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_attract_ui import HAVE_QT, FakeProvider, Window  # noqa: F401  (the same off-screen scaffolding)

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class AttractFrameCost(Window):
    def test_the_wash_is_redrawn_at_its_own_rate_not_every_frame(self):
        from PySide6.QtCore import QSize
        from distill.ui.attract import WASH_HZ, Wash
        wash, size = Wash("Some Game"), QSize(200, 120)
        a = wash.image(size, 10.0, False)
        self.assertIs(wash.image(size, 10.0 + 0.4 / WASH_HZ, False), a)  # inside the same step: the same picture
        self.assertEqual(wash.image(size, 10.0 + 1.5 / WASH_HZ, False).size(), size)  # (a later step is drawn into the same buffer)
        self.assertIs(wash.image(size, 10.0 + 1.5 / WASH_HZ, False), a)

    def test_a_trailer_frame_is_converted_once_and_only_when_painted(self):
        w = self.make()
        w.begin()
        calls = []

        class Frame:
            def isValid(self):
                return True

            def toImage(self):
                from PySide6.QtGui import QImage
                calls.append(1)
                return QImage(64, 36, QImage.Format.Format_RGB32)

        for _ in range(5):  # five pictures arrive between two paints
            w._on_frame(Frame())
        self.assertEqual(calls, [])
        w._take_frame()
        w._take_frame()
        self.assertEqual(len(calls), 1)
        self.assertEqual(w._frame.size().width(), 64)  # (not scaled up to the screen on arrival)

    def test_the_crop_keeps_the_pictures_proportions(self):
        from distill.ui.attract import AttractWindow
        wide = AttractWindow._crop_for(1920, 1080, 1000, 1000)  # a 16:9 picture on a square screen: the middle square
        self.assertAlmostEqual(wide.width(), 1080)
        self.assertAlmostEqual(wide.x(), 420)
        tall = AttractWindow._crop_for(1000, 1000, 1920, 1080)
        self.assertAlmostEqual(tall.height(), 1000 * 1080 / 1920)
        self.assertAlmostEqual(tall.y(), (1000 - tall.height()) / 2)

    def test_the_cover_and_shots_are_baked_once(self):
        w = self.make()
        w.begin()
        for _ in range(40):
            self.app.processEvents()
            w._tick()
        v = w._cur
        w.grab()
        n = len(v.baked)
        for _ in range(3):
            w.grab()
        self.assertEqual(len(v.baked), n)

    def test_the_next_scene_is_prepared_ahead_when_the_provider_can_split_its_facts(self):
        from distill.ui.attract import AttractWindow  # noqa: F401
        prov = FakeProvider(art=self.art)
        seen = []

        def split(gid):
            f = prov.facts(gid)
            seen.append(gid)
            return f, (lambda: None)

        prov.facts_split = split
        w = self.make(prov)
        w.begin()
        self.assertEqual(seen, ["a"])  # scene 1 (scene 0 is a platform): looked up ahead, on the first scene's turn
        w._view(1)
        self.assertEqual(w._views[1].facts.title, "Game a")


class FactsSplit(unittest.TestCase):
    def test_words_plus_files_equal_the_whole(self):
        from distill import attract as at
        game = SimpleNamespace(id="g1", name="N", system="S", year="1999", genre="", developer="", publisher="", rating=0, play_seconds=0, discs=0,
                               remote=False, installed=True)
        with mock.patch.object(at.gm, "cover_path", lambda g: None), mock.patch.object(at.media, "cached_backdrop", lambda k: None), \
                mock.patch.object(at.media, "cached_screenshots", lambda k: []), mock.patch.object(at.media, "cached_video", lambda k: None):
            whole = at.facts_for(game, None)
            words = at.facts_words(game, None)
            self.assertIsNone(words.cover)
            self.assertEqual(at.facts_files(words, game, "g1"), whole)

    def test_candidates_can_take_a_cover_checker(self):
        from distill import attract as at
        g = SimpleNamespace(id="x", system="S", name="X", year="", favorite=False, rating=0, added=0.0, play_seconds=0.0, tags="", discs=0)
        with mock.patch.object(at.media, "media_index", lambda: (set(), {})):
            got = at.candidates([g], {}, has_cover=lambda game: game.id == "x")
        self.assertTrue(got[0].has_cover)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class SharedShowFilter(unittest.TestCase):
    def test_dialog_fade_and_smooth_scroll_share_one_filter(self):
        from PySide6.QtWidgets import QApplication
        from distill.ui import motion
        app = QApplication.instance() or QApplication([])
        motion.install_dialog_fade(app)
        motion.install_smooth_scroll(app)
        self.assertIs(app._dialog_fade, app._scroll_everywhere)


class GcSchedule(unittest.TestCase):
    def test_a_full_collection_is_rare(self):
        from distill import app as app_mod
        self.assertGreaterEqual(app_mod.FULL_GC_TICKS, 120)


if __name__ == "__main__":
    unittest.main()
