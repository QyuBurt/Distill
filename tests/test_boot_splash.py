"""The start-up logo: fills as the window is built, finishes, and goes; strays are kept hidden while it is up."""
from __future__ import annotations

import os
import sys
import unittest

try:
    import PySide6  # noqa: F401
    HAVE_QT = not os.environ.get("DISTILL_SKIP_UI_TESTS")
except ImportError:  # pragma: no cover
    HAVE_QT = False

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class BootSplashTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_advance_without_a_splash_does_nothing(self):
        from distill.ui import boot_splash
        boot_splash._current = None
        boot_splash.advance(0.5)

    def test_fills_then_goes(self):
        from PySide6.QtCore import QEventLoop, QTimer
        from PySide6.QtWidgets import QWidget
        from distill.ui import boot_splash, motion
        motion.Motion.reduce = True  # instant: no waiting on animations
        try:
            splash = boot_splash.BootSplash.start()
            self.assertTrue(splash.isVisible())
            boot_splash.advance(0.5)
            self.assertAlmostEqual(splash.logo.fraction(), 0.5)
            window = QWidget()
            splash.allow(window)
            splash.finish(window)
            QTimer.singleShot(50, self.app.quit)
            QEventLoop().processEvents()
            self.assertIsNone(boot_splash._current)
            self.assertTrue(window.isVisible())
            window.close()
        finally:
            motion.Motion.reduce = False

    def test_stray_windows_are_hidden_while_it_is_up(self):
        from PySide6.QtWidgets import QWidget
        from distill.ui import boot_splash
        splash = boot_splash.BootSplash.start()
        try:
            stray = QWidget()
            stray.show()
            self.assertFalse(stray.isVisible())
        finally:
            splash._gone()


if __name__ == "__main__":
    unittest.main()
