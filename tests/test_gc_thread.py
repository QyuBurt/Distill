"""Garbage collection is run from the GUI thread only (a worker thread freeing Qt objects crashed Windows builds)."""
from __future__ import annotations

import gc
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
class GcOnGuiThreadTests(unittest.TestCase):
    def test_automatic_collection_is_off_and_a_timer_does_it(self):
        from PySide6.QtWidgets import QApplication
        from distill import app as app_mod
        QApplication.instance() or QApplication([])
        was = gc.isenabled()
        timer = app_mod.collect_garbage_on_gui_thread()
        try:
            self.assertFalse(gc.isenabled())
            self.assertTrue(timer.isActive())
            self.assertEqual(timer.interval(), 1000)
        finally:
            timer.stop()
            if was:
                gc.enable()


if __name__ == "__main__":
    unittest.main()
