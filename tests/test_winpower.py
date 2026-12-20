"""The Windows calls give safe answers where they cannot run, and read their results right where they can (with a fake Windows)."""
import ctypes
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from distill import winpower as wp


class Elsewhere(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(wp, "_win", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def test_safe_defaults(self):
        self.assertFalse(wp.on_battery())
        self.assertFalse(wp.keep_awake(True))
        self.assertFalse(wp.foreign_fullscreen())
        self.assertEqual(wp.pad_state(), (0, 0))


class FakeWindows(unittest.TestCase):
    def fake(self, ac=None, notify=None, power_ok=1, awake=None):
        win = mock.Mock()

        def power(ref):
            if ac is not None:
                ref._obj.ACLineStatus = ac
            return power_ok

        def note(ref):
            ref._obj.value = notify
            return 0

        win.kernel32.GetSystemPowerStatus.side_effect = power
        win.shell32.SHQueryUserNotificationState.side_effect = note
        if awake is not None:
            win.kernel32.SetThreadExecutionState.side_effect = lambda f: awake.append(f)
        p = mock.patch.object(wp, "_win", return_value=win)
        p.start()
        self.addCleanup(p.stop)
        return win

    def test_battery(self):
        self.fake(ac=0)
        self.assertTrue(wp.on_battery())

    def test_plugged_in_or_unknown_is_not_battery(self):
        self.fake(ac=1)
        self.assertFalse(wp.on_battery())
        self.fake(ac=255)
        self.assertFalse(wp.on_battery())

    def test_a_failed_call_is_not_battery(self):
        self.fake(ac=0, power_ok=0)
        self.assertFalse(wp.on_battery())

    def test_busy_screen(self):
        for state, expect in ((1, False), (2, True), (3, True), (4, True), (5, False)):
            self.fake(notify=state)
            self.assertEqual(wp.foreign_fullscreen(), expect, state)

    def test_keep_awake_sets_and_clears(self):
        calls = []
        self.fake(awake=calls)
        self.assertTrue(wp.keep_awake(True))
        self.assertTrue(wp.keep_awake(False))
        self.assertEqual(calls[0], wp.ES_CONTINUOUS | wp.ES_SYSTEM_REQUIRED | wp.ES_DISPLAY_REQUIRED)
        self.assertEqual(calls[1], wp.ES_CONTINUOUS)

    def test_a_call_that_raises_is_safe(self):
        win = self.fake()
        win.kernel32.GetSystemPowerStatus.side_effect = OSError
        win.kernel32.SetThreadExecutionState.side_effect = OSError
        win.shell32.SHQueryUserNotificationState.side_effect = OSError
        self.assertFalse(wp.on_battery())
        self.assertFalse(wp.keep_awake(True))
        self.assertFalse(wp.foreign_fullscreen())

    def test_pad(self):
        self.fake()

        def get(index, ref):
            if index != 2:
                return 1167  # not connected
            ref._obj.buttons, ref._obj.lx = 0x1000, -12000
            return 0

        lib = mock.Mock()
        lib.XInputGetState.side_effect = get
        with mock.patch.object(wp, "_load_xinput", return_value=lib):
            self.assertEqual(wp.pad_state(), (0x1000, -12000))
        lib.XInputGetState.side_effect = lambda i, r: 1167
        with mock.patch.object(wp, "_load_xinput", return_value=lib):
            self.assertEqual(wp.pad_state(), (0, 0))
        with mock.patch.object(wp, "_load_xinput", return_value=None):
            self.assertEqual(wp.pad_state(), (0, 0))


if __name__ == "__main__":
    unittest.main()
