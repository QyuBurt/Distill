"""Attract mode's window and its place in the main window, built off-screen. Skipped when PySide6 isn't installed."""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import PySide6  # noqa: F401
    HAVE_QT = not os.environ.get("DISTILL_SKIP_UI_TESTS")
except ImportError:  # pragma: no cover
    HAVE_QT = False

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from tests import helpers  # noqa: E402,F401
from tests.helpers import IsolatedSoundtrackFiles  # noqa: E402
from distill import attract as at  # noqa: E402
from distill import attractmath as am  # noqa: E402


class FakeProvider:
    def __init__(self, scenes=None, art=None):
        self.scenes = scenes if scenes is not None else [am.Scene("platform", "Sega Saturn"), am.Scene("game", "Sega Saturn", "a"),
                                                         am.Scene("today", "Sega Saturn", "b", "On this day · 1998")]
        self.art, self.shown_ids, self.loops = art, [], 0

    def build_loop(self, last):
        self.loops += 1
        return list(self.scenes)

    def facts(self, gid):
        f = at.Facts(gid, f"Game {gid}", "Sega Saturn", year="1996", genre="RPG", overview="A long story. " * 30, rating=4, play_seconds=7200)
        if self.art:
            f.cover, f.backdrop, f.shots = self.art / "c.png", self.art / "b.png", [self.art / "s.png"] * 3
        return f

    def platform(self, system):
        return {"system": system, "games": 3, "hours": 2, "newest": 1998, "year": 1994, "maker": "Sega", "blurb": "A box."}

    def shown(self, gid):
        self.shown_ids.append(gid)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtGui import QImage
        td = tempfile.TemporaryDirectory(prefix="distill_attract_ui_")
        self.addCleanup(td.cleanup)
        self.art = Path(td.name)
        for name, size in (("c.png", (300, 400)), ("b.png", (800, 450)), ("s.png", (320, 200))):
            im = QImage(*size, QImage.Format.Format_RGB32)
            im.fill(0x335577)
            im.save(str(self.art / name))
        self.t = [100.0]
        self.pad = [(0, 0)]
        self.battery = [False]

    def make(self, provider=None, **kw):
        from distill.ui.attract import AttractOptions, AttractWindow
        w = AttractWindow(provider or FakeProvider(art=self.art), kw.pop("options", AttractOptions()), power=lambda: self.battery[0],
                          pad=lambda: self.pad[0], clock=lambda: self.t[0])
        self.addCleanup(w._pool.shutdown, wait=True, cancel_futures=True)
        self.addCleanup(w.finish)
        self.done = []
        w.finished.connect(lambda *a: self.done.append(a))
        w.resize(1280, 720)
        return w

    def run_for(self, w, seconds):
        end = self.t[0] + seconds
        while self.t[0] < end and not w._done:
            self.t[0] += 0.25
            w._tick()
            self.app.processEvents()

    def key(self, w, key):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        QTest.keyClick(w, key)

    def test_nothing_to_show_does_not_start(self):
        w = self.make(FakeProvider([]))
        self.assertFalse(w.begin())

    def test_paints_every_kind_of_scene_and_moves_on(self):
        w = self.make()
        self.assertTrue(w.begin())
        seen = []
        for _ in range(30):
            self.app.processEvents()
        for _ in range(3):
            self.run_for(w, am.SCENE_S + 0.5)
            pix = w.grab()
            self.assertFalse(pix.isNull())
            seen.append(w._show.current().kind)
        self.assertEqual(seen, ["game", "today", "platform"])  # three scenes, then a new round starts over
        self.assertEqual(w.provider.loops, 2)
        self.assertEqual(w.provider.shown_ids[:2], ["a", "b"])
        w.finish("exit")

    def test_enter_opens_and_p_plays_the_shown_game(self):
        from PySide6.QtCore import Qt
        w = self.make()
        w.begin()
        self.run_for(w, am.SCENE_S + 0.5)  # now on game a
        self.key(w, Qt.Key.Key_Return)
        self.assertEqual(self.done, [("open", "a", "Sega Saturn")])
        w2 = self.make()
        w2.begin()
        self.run_for(w2, am.SCENE_S + 0.5)
        self.key(w2, Qt.Key.Key_P)
        self.assertEqual(self.done, [("play", "a", "Sega Saturn")])

    def test_p_does_nothing_on_a_platform_scene_and_other_keys_leave(self):
        from PySide6.QtCore import Qt
        w = self.make()
        w.begin()
        self.key(w, Qt.Key.Key_P)
        self.assertEqual(self.done, [])
        self.key(w, Qt.Key.Key_Space)
        self.assertEqual(self.done, [("exit", "", "Sega Saturn")])

    def test_it_ends_once(self):
        from PySide6.QtCore import Qt
        w = self.make()
        w.begin()
        w.finish("exit")
        w.finish("open")
        self.key(w, Qt.Key.Key_Return)
        self.assertEqual(len(self.done), 1)

    def test_pad_skips_opens_and_leaves(self):
        w = self.make()
        w.begin()
        self.run_for(w, 1)
        self.pad[0] = (am.XI_RIGHT, 0)
        w._poll_pad()
        self.assertEqual(w._show.index, 1)
        self.pad[0] = (0, 0)
        w._poll_pad()
        self.pad[0] = (am.XI_LEFT, 0)
        w._poll_pad()
        self.assertEqual(w._show.index, 0)
        self.pad[0] = (0, 0)
        w._poll_pad()
        self.pad[0] = (am.XI_B, 0)
        w._poll_pad()
        self.assertEqual(self.done[0][0], "exit")

    def test_a_button_already_held_is_not_a_press(self):
        self.pad[0] = (am.XI_A, 0)
        w = self.make()
        w.begin()
        w._poll_pad()
        self.assertEqual(self.done, [])
        w.finish("exit")

    def test_mouse_jitter_is_ignored_and_a_real_move_leaves(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        w = self.make()
        w.begin()
        ax, ay = w._anchor

        def move(dx, dy):
            e = QMouseEvent(QEvent.Type.MouseMove, QPointF(5, 5), QPointF(ax + dx, ay + dy), Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            w.mouseMoveEvent(e)

        move(300, 300)  # inside the first second: ignored
        self.assertEqual(self.done, [])
        self.t[0] += 2
        move(3, 3)
        self.assertEqual(self.done, [])
        move(40, 0)
        self.assertEqual(len(self.done), 1)

    def test_battery_drops_to_30_fps(self):
        w = self.make()
        w._display_hz = lambda: 60.0
        w.begin()
        self.assertAlmostEqual(w._pacer.period, 1 / 60)
        self.battery[0] = True
        self.run_for(w, 6)
        self.assertAlmostEqual(w._pacer.period, 1 / 30)
        self.battery[0] = False
        self.run_for(w, 6)
        self.assertAlmostEqual(w._pacer.period, 1 / 60)
        w.finish("exit")

    def test_frames_follow_the_displays_refresh_rate(self):
        for hz in (59.94, 75.0, 144.0):
            w = self.make()
            w._display_hz = lambda hz=hz: hz
            w.begin()
            self.assertAlmostEqual(w._pacer.period, 1.0 / hz, msg=hz)
            w.finish("exit")

    def test_the_timer_is_re_aimed_after_every_frame(self):
        w = self.make()
        w._display_hz = lambda: 60.0
        w.begin()
        self.assertTrue(w._timer.isSingleShot())
        self.assertTrue(w._timer.isActive())
        w._timer.stop()
        w._on_timer()  # one frame: it draws and aims the next
        self.assertTrue(w._timer.isActive())
        self.assertLessEqual(w._timer.interval(), 34)  # (never more than two periods: the first frame's aim was one ahead already)
        w.finish("exit")

    def test_the_poster_does_not_move_once_it_is_in_place(self):
        """The cover used to bob up and down by a few pixels. Find its top edge (the first row of the cover's exact colour above its middle)
        at several moments well after it came in: it must be on the same row every time."""
        w = self.make()
        w._display_hz = lambda: 60.0
        w.begin()
        self.run_for(w, am.SCENE_S + 4.5)  # (on the first game's scene, past its fade and its staggered entrance)
        self.assertIsNotNone(w._cur.lay["cover"])
        edges = []
        for _ in range(7):
            self.run_for(w, 0.75)
            img = w.grab().toImage()
            x, y, cw, ch = w._cur.lay["cover"]
            col = int(x + cw / 2)
            top = next((row for row in range(max(0, int(y) - 24), int(y + ch / 2)) if (img.pixel(col, row) & 0xFFFFFF) == 0x335577), None)
            self.assertIsNotNone(top)
            edges.append(top)
        self.assertEqual(len(set(edges)), 1, edges)
        w.finish("exit")

    def test_there_is_no_progress_bar_unless_settings_turns_it_on(self):
        from distill.ui.attract import AttractOptions
        with mock.patch("distill.ui.attract.wavybar.paint") as paint:
            w = self.make()
            w._display_hz = lambda: 60.0
            w.begin()
            self.run_for(w, 3.0)
            w.grab()
            w.finish("exit")
            self.assertFalse(paint.called)
            w = self.make(options=AttractOptions(show_progress=True))
            w._display_hz = lambda: 60.0
            w.begin()
            self.run_for(w, 3.0)
            w.grab()
            w.finish("exit")
            self.assertTrue(paint.called)

    def test_the_progress_bar_is_the_wavy_one_and_grows_along_the_scene(self):
        from PySide6.QtGui import QImage
        from distill.ui.attract import AttractOptions
        w = self.make(options=AttractOptions(show_progress=True))
        w._display_hz = lambda: 60.0
        w.begin()
        self.run_for(w, 1.0)

        def played_pixels():
            img = w.grab().toImage()
            y0 = int(w.height() * 0.955)
            return sum(1 for yy in range(y0, w.height()) for xx in range(0, w.width(), 2)
                       if (img.pixelColor(xx, yy).blue() > 150 and img.pixelColor(xx, yy).red() < 150))  # the brand gradient is blue to violet

        early = played_pixels()
        self.run_for(w, am.SCENE_S * 0.6)
        self.assertGreater(played_pixels(), early)  # the played part is longer
        w.finish("exit")
        self.assertIsInstance(w.grab().toImage(), QImage)

    def _first_game(self, w):
        w.begin()
        self.run_for(w, am.SCENE_S + 4.5)
        return w._cur

    def test_a_long_description_scrolls_slowly_and_fades_where_more_lies_beyond(self):
        w = self.make()
        w._display_hz = lambda: 60.0
        v = self._first_game(w)
        body, tall, th = w._desc(v)
        self.assertTrue(body)
        self.assertIsNotNone(tall)  # (the fake game's description is taller than its four lines)
        _x, _y, _bw, bh = v.lay["text"]
        self.assertGreater(th, bh)
        v.started = 100.0
        early = w._desc_frame(v, v.started + v.text_delay + 0.5)
        self.assertIsNotNone(early)
        self.assertEqual(v.desc_at, 0)  # held still at first
        self.assertEqual((early[0].width(), early[0].height()), (tall.width(), math.ceil(bh * tall.devicePixelRatio())))
        self.assertEqual(early[1].y(), v.lay["text"][1])
        w._desc_frame(v, v.started + v.text_delay + 8.0)
        self.assertGreater(v.desc_at, 0)  # moved on
        w._desc_frame(v, v.started + v.text_delay + 40.0)
        end_at = v.desc_at
        w._desc_frame(v, v.started + v.text_delay + 80.0)
        self.assertEqual(v.desc_at, end_at)  # and stops on the last line
        self.assertLessEqual(end_at, tall.height())
        w.finish("exit")

    def test_the_description_is_painted_while_it_scrolls(self):
        w = self.make()
        w._display_hz = lambda: 60.0
        w.begin()
        self.run_for(w, am.SCENE_S + 3.0)
        a = w.grab().toImage()
        self.run_for(w, 6.0)
        self.assertGreater(w._cur.desc_at, 0)
        b = w.grab().toImage()
        x, y, bw, bh = w._cur.lay["text"]
        box = (int(x), int(y), int(bw), int(bh))
        diff = sum(1 for yy in range(box[1], box[1] + box[3], 2) for xx in range(box[0], box[0] + box[2], 2) if a.pixel(xx, yy) != b.pixel(xx, yy))
        self.assertGreater(diff, 0)
        w.finish("exit")

    def test_a_short_description_stands_still_and_reduce_motion_never_scrolls(self):
        from distill.ui.attract import AttractOptions

        class Short(FakeProvider):
            def facts(self, gid):
                f = super().facts(gid)
                f.overview = "A short one."
                return f

        w = self.make(Short(art=self.art))
        v = self._first_game(w)
        self.assertIsNone(w._desc(v)[1])
        self.assertIsNone(w._desc_frame(v, 500.0))
        w.finish("exit")
        w = self.make(options=AttractOptions(reduce_motion=True))
        v = self._first_game(w)
        self.assertTrue(w._desc(v)[0])
        self.assertIsNone(w._desc(v)[1])
        w.finish("exit")

    def test_the_hud_text_is_drawn_at_fractions_of_a_pixel(self):
        """The clock wanders by fractions of a pixel, so it must be drawn from an image at the exact position, not as text (Qt would snap
        text to whole pixels and the clock would jump)."""
        w = self.make()
        w._display_hz = lambda: 60.0
        w.begin()
        self.run_for(w, 3.0)
        w.grab()
        self.assertTrue(w._text_cache)  # the clock and the hints are cached images
        w.finish("exit")
        self.assertFalse(w._text_cache)

    def test_reduce_motion_and_clock_options_paint(self):
        from distill.ui.attract import AttractOptions
        w = self.make(options=AttractOptions(reduce_motion=True, show_clock=False, clock24=True))
        w.begin()
        self.run_for(w, 3)
        self.assertFalse(w.grab().isNull())
        w.finish("exit")

    def test_keep_awake_is_set_and_cleared(self):
        from distill.ui.attract import AttractOptions
        with mock.patch("distill.winpower.keep_awake") as ka:
            w = self.make(options=AttractOptions(keep_awake=True))
            w.begin()
            w.finish("exit")
        self.assertEqual([c.args[0] for c in ka.call_args_list], [True, False])

    def test_art_is_released_as_the_show_moves_on(self):
        w = self.make(FakeProvider([am.Scene("game", "x", str(i)) for i in range(8)], art=self.art))
        w.begin()
        for _ in range(7):
            self.run_for(w, am.SCENE_S + 0.2)
            self.assertLessEqual(len(w._views), 3)
        w.finish("exit")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class MainWindow(IsolatedSoundtrackFiles):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_window(self):
        import distill.tools as tools
        from distill.ui.main_window import DistillWindow
        quit_patch = mock.patch("distill.app._hard_exit")  # closing the window ends the process; the test only needs it closed
        quit_patch.start()
        self.addCleanup(quit_patch.stop)
        with mock.patch.object(tools.ToolManager, "run", lambda self: None, create=True), mock.patch("threading.Thread.start", lambda self: None):
            win = DistillWindow()
        self.addCleanup(win.close)
        return win

    def test_settings_card_and_defaults(self):
        win = self.make_window()
        cfg = win._attract_cfg()
        self.assertFalse(cfg["on"])  # off until the player turns it on
        self.assertEqual(cfg["minutes"], 5)
        self.assertTrue(cfg["clock"] and cfg["today"] and cfg["recent"] and cfg["video"])
        self.assertFalse(cfg["resonance"] or cfg["awake"] or cfg["favourites"])
        self.assertFalse(cfg["progress"])  # the bar along the bottom is off until Settings turns it on
        self.assertFalse(win._attract_options(cfg).show_progress)
        self.assertEqual(cfg["hidden"], "")

    def test_never_starts_by_itself_when_off_or_blocked(self):
        win = self.make_window()
        enabled, minutes, blocks = win._attract_idle_config()
        self.assertFalse(enabled)
        win.attract_on.setChecked(True)
        win._gm_procs = [mock.Mock(poll=lambda: None)]  # a game is running
        self.assertTrue(win._attract_blocks().game_running)
        self.assertTrue(win._attract_blocks().blocked())
        win._gm_procs = [mock.Mock(poll=lambda: 0)]  # it has closed
        self.assertFalse(win._attract_blocks().game_running)
        win._gm_installs = {"g": 0.3}
        self.assertTrue(win._attract_blocks().download_active)

    def test_an_empty_library_says_so_and_starts_nothing(self):
        win = self.make_window()
        with mock.patch.object(win, "_toast") as toast:
            win._attract_start(manual=True)
        self.assertIsNone(win._attract_win)
        toast.assert_called_once()
        self.assertFalse(win._attract_watch._paused)

    def test_a_running_game_stops_a_manual_start(self):
        win = self.make_window()
        win._gm_procs = [mock.Mock(poll=lambda: None)]
        with mock.patch.object(win, "_toast") as toast:
            win._attract_start(manual=True)
        self.assertIsNone(win._attract_win)
        self.assertIn("running", toast.call_args.args[0])

    def test_enter_and_p_carry_out_on_the_games_page(self):
        win = self.make_window()
        win._attract_provider = None
        with mock.patch.object(win, "_show_page") as page, mock.patch.object(win, "_gm_show_detail") as detail, mock.patch.object(win, "_gm_play") as play, \
                mock.patch("PySide6.QtCore.QTimer.singleShot", lambda ms, fn: fn()):
            win._attract_done("open", "g1", "SNES")
            page.assert_called_with("games")
            detail.assert_called_with("g1")
            play.assert_not_called()
            win._attract_done("play", "g1", "SNES")
            play.assert_called_once()

    def test_closing_takes_the_idle_watcher_off_the_application(self):
        win = self.make_window()
        self.assertTrue(win._attract_watch._timer.isActive())
        win._attract_stop()
        self.assertFalse(win._attract_watch._timer.isActive())
        win._attract_stop()  # twice is fine

    def test_leaving_does_nothing_but_come_back(self):
        win = self.make_window()
        with mock.patch.object(win, "_show_page") as page:
            win._attract_done("exit", "g1", "SNES")
        page.assert_not_called()


if __name__ == "__main__":
    unittest.main()
