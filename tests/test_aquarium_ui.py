"""The aquarium's window side, built off-screen. Skipped when PySide6 isn't installed (CI installs it)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import PySide6  # noqa: F401
    HAVE_QT = not os.environ.get("DISTILL_SKIP_UI_TESTS")
except ImportError:  # pragma: no cover
    HAVE_QT = False

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from tests import helpers  # noqa: E402,F401


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class AquariumWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QWidget

        from distill.easter_eggs.aquarium.controller import AquariumController

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "distill_aquarium.json"
        self.host = QWidget()
        self.host.resize(1000, 700)
        self.host.show()
        self.addCleanup(self.host.close)
        self.ctl = AquariumController(self.host, self.path)
        self.addCleanup(self.ctl.shutdown)

    def test_locked_until_the_secret_and_then_it_is_remembered(self):
        from distill.easter_eggs.aquarium import store

        self.assertFalse(self.ctl.overlay.isVisible())
        self.assertFalse(self.ctl.tank_btn.isVisible())
        self.assertFalse(self.ctl.timer.isActive())
        self.ctl.on_secret()
        self.assertTrue(self.ctl.overlay.isVisible())
        self.assertTrue(self.ctl.tank_btn.isVisible())
        self.assertTrue(self.ctl.timer.isActive())
        self.assertTrue(store.peek_unlocked(self.path))

    def test_the_water_takes_no_mouse_events_and_covers_the_window(self):
        from PySide6.QtCore import Qt

        self.ctl.on_secret()
        ov = self.ctl.overlay
        self.assertTrue(ov.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual((ov.width(), ov.height()), (self.host.width(), self.host.height()))
        self.assertEqual(self.ctl.tank.h, self.host.height())

    def test_empty_water_is_not_kept_unless_feed_mode_is_on(self):
        self.ctl.on_secret()
        self.ctl.tank.fish.clear()
        self.ctl.tank.stalks.clear()
        self.assertFalse(self.ctl._click(40, 40))
        self.ctl.set_feed(True)
        self.assertTrue(self.ctl._click(40, 40))
        self.assertEqual(len(self.ctl.tank.pellets), 1)
        self.ctl.set_feed(False)
        self.assertFalse(self.ctl._click(40, 40))

    def test_pressing_on_seaweed_keeps_the_press_and_starts_a_cut_drag(self):
        self.ctl.on_secret()
        t = self.ctl.tank
        s = t.stalks[0]
        s.length = 6.0
        x, y = t.stalk_points(s)[3]
        self.assertTrue(self.ctl._click(int(x), int(y)))
        self.assertEqual(self.ctl._drag, "cut")
        self.assertGreater(t.seaweed, 0)

    def test_feed_mode_switches_itself_off_after_a_while(self):
        from distill.easter_eggs.aquarium import catalog as C

        self.ctl.on_secret()
        self.ctl.set_feed(True)
        self.ctl._feed_idle = C.FEED_IDLE_S
        self.ctl._tick()
        self.assertFalse(self.ctl.feed)

    def test_the_cursor_over_the_squid_brings_him_up_and_a_click_on_a_crab_pops_it(self):
        self.ctl.on_secret()
        t = self.ctl.tank
        t.levels["crab"] = 1
        t.sync_crabs()
        cr = t.crabs[0]
        self.assertTrue(self.ctl._click(int(cr.x), int(t.floor_y - 12)))
        self.assertGreater(cr.hop.v, 0)

    def test_clicking_him_in_his_gap_opens_shop_with_a_picture_of_the_square_and_clicking_again_closes_it(self):
        self.ctl.on_secret()
        t = self.ctl.tank
        t.squid.peek_out(t.w, t.h, t.nogo)
        for _ in range(60):
            t.step(0.02)
        self.ctl._tick()
        self.assertIsNotNone(self.ctl.overlay.tile)  # the window was asked for a picture of the square
        self.assertFalse(self.ctl.overlay.tile.isNull())
        x, y, s = t.squid.rect
        self.assertTrue(self.ctl._click(int(x + s / 2), int(y + s - 8)))
        self.assertEqual(t.squid.state, "open")
        self.assertTrue(self.ctl._click(int(x + s / 2), int(y + s - 8)))
        self.assertEqual(t.squid.state, "closing")

    def test_the_square_in_place_is_just_the_window_so_a_click_on_it_is_not_kept(self):
        self.ctl.on_secret()
        t = self.ctl.tank
        t.squid.peek_out(t.w, t.h, t.nogo)
        for _ in range(60):
            t.step(0.02)
        x, y, s = t.squid.rect
        self.assertFalse(self.ctl._click(int(x + s / 2), int(y + 20)))

    def test_clicking_a_ware_buys_it_and_the_squid_says_so_and_without_money_it_does_not(self):
        self.ctl.on_secret()
        t = self.ctl.tank
        t.squid.peek_out(t.w, t.h, t.nogo)
        t.squid.open_shop(t.shop_keys(), t.w, t.h, t.nogo)
        for _ in range(300):
            t.step(0.02)
        ix, iy = t.squid.item_pos("pellet_stock")
        t.seaweed = 0
        self.assertTrue(self.ctl._click(int(ix), int(iy)))  # kept either way: it is on his ware
        self.assertEqual(t.levels["pellet_stock"], 0)
        self.assertIn("seaweed", t.last_message)
        t.seaweed = 500
        self.ctl._click(int(ix), int(iy))
        self.assertEqual(t.levels["pellet_stock"], 1)

    def test_the_sound_button_switches_effects_on_and_off_and_it_is_saved(self):
        from distill.easter_eggs.aquarium import store

        self.ctl.on_secret()
        self.assertFalse(self.ctl.sfx.enabled)
        self.ctl.sfx_btn.clicked.emit()
        self.assertTrue(self.ctl.sfx.enabled)
        self.assertTrue(store.load(self.path).sfx)

    def test_the_feed_count_shows_the_pellets_left_and_the_info_button_explains(self):
        from distill.easter_eggs.aquarium import catalog as C

        self.ctl.on_secret()
        self.ctl._tick()
        self.assertEqual(self.ctl.feed_ct.value, C.MAX_PELLETS)
        self.ctl.tank.drop_food(100, 100)
        self.ctl._tick()
        self.assertEqual(self.ctl.feed_ct.value, C.MAX_PELLETS - 1)
        self.ctl.info_btn.clicked.emit()
        self.assertIn("squid", self.ctl.overlay.toast.lower())

    def test_the_controls_corner_is_kept_clear_of_him(self):
        self.ctl.on_secret()
        self.assertEqual(len(self.ctl.tank.nogo), 1)
        x, y, w, h = self.ctl.tank.nogo[0]
        self.assertGreater(x + w, self.host.width() - 5)
        self.assertGreater(y + h, self.host.height() - 5)

    def test_hiding_stops_the_clock_and_saves_and_showing_resumes(self):
        from distill.easter_eggs.aquarium import store

        self.ctl.on_secret()
        self.ctl.set_shown(False)
        self.assertFalse(self.ctl.timer.isActive())
        self.assertFalse(self.ctl.overlay.isVisible())
        self.assertTrue(self.ctl.tank_btn.isVisible())  # the way back stays
        self.assertFalse(store.load(self.path).visible)
        self.ctl.on_secret()
        self.assertTrue(self.ctl.timer.isActive())

    def test_shutdown_saves_what_was_earned(self):
        from distill.easter_eggs.aquarium import store

        self.ctl.on_secret()
        self.ctl.tank.seaweed = 77.0
        self.ctl.shutdown()
        self.assertAlmostEqual(store.load(self.path).tank.seaweed, 77.0)


if __name__ == "__main__":
    unittest.main()
