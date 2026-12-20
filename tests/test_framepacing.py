"""PacedTimer: the timer every frame-by-frame animation runs on. It must keep the screen's exact pace (a whole-millisecond QTimer cannot:
16 ms is 62.5 fps), start and stop like a QTimer, and follow the screen it is told about. Skipped without PySide6."""
from __future__ import annotations

import os
import sys
import time
import unittest

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "needs PySide6")
class PacedTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from distill.ui import motion
        self.motion = motion
        self.addCleanup(setattr, motion.PacedTimer, "hz_override", None)

    def run_for(self, seconds: float, hz: float, hint: int):
        self.motion.PacedTimer.hz_override = hz
        owner = QWidget()
        timer = self.motion.frame_timer(owner)
        stamps: list[float] = []
        timer.timeout.connect(lambda: stamps.append(time.perf_counter()))
        timer.start(hint)
        loop = QEventLoop()
        QTimer.singleShot(int(seconds * 1000), loop.quit)
        loop.exec()
        timer.stop()
        owner.deleteLater()
        return stamps

    def test_the_rate_is_the_screens_not_a_millisecond_guess(self):
        for hz in (60.0, 144.0):
            stamps = self.run_for(2.0, hz, self.motion.framemath.refresh_interval_ms(hz))
            rate = (len(stamps) - 1) / (stamps[-1] - stamps[0])
            self.assertAlmostEqual(rate, hz, delta=hz * 0.03, msg=f"{hz} Hz drawn at {rate:.1f} fps")

    def test_a_soft_wish_is_a_whole_number_of_refreshes(self):
        stamps = self.run_for(2.0, 60.0, 25)  # wants ~40 fps: every 2nd refresh, 30 fps
        rate = (len(stamps) - 1) / (stamps[-1] - stamps[0])
        self.assertAlmostEqual(rate, 30.0, delta=1.5, msg=rate)

    def test_it_behaves_like_a_qtimer(self):
        self.motion.PacedTimer.hz_override = 60.0
        owner = QWidget()
        timer = self.motion.frame_timer(owner)
        self.assertFalse(timer.isActive())
        timer.start(16)
        self.assertTrue(timer.isActive())
        self.assertEqual(timer.interval(), 16)
        timer.stop()
        self.assertFalse(timer.isActive())
        got: list[int] = []
        timer.timeout.connect(lambda: got.append(1))
        timer.setSingleShot(True)
        timer.start(16)
        loop = QEventLoop()
        QTimer.singleShot(150, loop.quit)
        loop.exec()
        self.assertEqual(len(got), 1)  # a single-shot frame timer fires once
        self.assertFalse(timer.isActive())

    def test_stopping_inside_a_frame_stops_it(self):
        self.motion.PacedTimer.hz_override = 144.0
        owner = QWidget()
        timer = self.motion.frame_timer(owner)
        got: list[int] = []

        def tick():
            got.append(1)
            if len(got) == 3:
                timer.stop()

        timer.timeout.connect(tick)
        timer.start(6)
        loop = QEventLoop()
        QTimer.singleShot(200, loop.quit)
        loop.exec()
        self.assertEqual(len(got), 3)

    def test_changing_the_interval_while_running_retunes_it(self):
        self.motion.PacedTimer.hz_override = 60.0
        owner = QWidget()
        timer = self.motion.frame_timer(owner)
        stamps: list[float] = []
        timer.timeout.connect(lambda: stamps.append(time.perf_counter()))
        timer.start(16)
        QTimer.singleShot(300, lambda: timer.setInterval(100))
        loop = QEventLoop()
        QTimer.singleShot(1300, loop.quit)
        loop.exec()
        timer.stop()
        late = [b - a for a, b in zip(stamps, stamps[1:]) if a > stamps[0] + 0.5]
        self.assertTrue(late and all(0.08 < d < 0.13 for d in late), late[:5])  # 6 refreshes: 100 ms


if __name__ == "__main__":
    unittest.main()
