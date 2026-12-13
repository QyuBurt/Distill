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

    def test_a_widget_shown_before_it_has_a_parent_is_not_lost_for_good(self):
        """Rows make their title label with no parent, show it, and add it to their layout a line later. The stray guard hides a window that
        shows itself while start-up runs, and it used to hide that label for good: every row title and description on the Settings pages
        was gone. Once it has a parent the label is shown again; one that never gets a parent stays hidden."""
        from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
        from distill.ui import boot_splash
        splash = boot_splash.BootSplash.start()
        try:
            row = QWidget()
            splash.allow(row)  # (the page the row belongs to is the main window's: not a stray)
            lay = QVBoxLayout(row)
            title, stray = QLabel("Save to"), QLabel("never parented")
            title.setVisible(True)  # (what SettingRow does)
            stray.setVisible(True)
            QApplication.processEvents()
            self.assertFalse(title.isVisible())  # a top-level window while it has no parent: kept off the screen
            lay.addWidget(title)
            row.show()
            QApplication.processEvents()
            self.assertTrue(title.isVisible())  # a part of the row now, and it shows with it
            self.assertFalse(stray.isVisible())  # a real stray stays hidden
            row.close()
        finally:
            splash._stop_guard()
            boot_splash._current = None
            splash.close()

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
