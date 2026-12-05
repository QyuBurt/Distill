"""Throwing a disc: the speed read off the pointer, and the coast that follows."""
from __future__ import annotations

import unittest

from distill.ui import spinmath as sm


def swing(tracker: sm.SpinTracker, start: float, dps: float, secs: float, hz: float) -> float:
    """Turn the pointer at `dps` for `secs` seconds, reporting at `hz` events a second. Returns the time of the last event."""
    n, t = int(secs * hz), start
    for _ in range(n):
        t += 1.0 / hz
        tracker.add(t, dps / hz)
    return t


class SpinTrackerTests(unittest.TestCase):
    def test_a_steady_swing_reads_its_true_speed_whatever_the_mouse_reports_at(self):
        for hz in (60, 125, 500, 1000):
            tr = sm.SpinTracker()
            end = swing(tr, 0.0, 400.0, 0.5, hz)
            self.assertAlmostEqual(tr.speed(end), 400.0, delta=400.0 / (hz * sm.WINDOW_S) * 2 + 1, msg=hz)

    def test_either_direction(self):
        tr = sm.SpinTracker()
        end = swing(tr, 0.0, -300.0, 0.4, 120)
        self.assertLess(tr.speed(end), -280.0)

    def test_a_hand_held_still_before_letting_go_reads_as_stopped(self):
        tr = sm.SpinTracker()
        end = swing(tr, 0.0, 500.0, 0.4, 120)
        self.assertEqual(tr.speed(end + 0.2), 0.0)  # nothing in the window
        self.assertIsNone(sm.throw_speed(tr.speed(end + 0.2), 1000.0))

    def test_stopping_only_just_now_keeps_part_of_the_speed(self):
        tr = sm.SpinTracker()
        end = swing(tr, 0.0, 500.0, 0.4, 120)
        v = tr.speed(end + 0.05)
        self.assertTrue(100.0 < v < 450.0, v)

    def test_one_stray_event_is_not_a_throw(self):
        tr = sm.SpinTracker()
        tr.add(1.0, 90.0)
        self.assertEqual(tr.speed(1.01), 0.0)

    def test_old_samples_are_forgotten(self):
        tr = sm.SpinTracker()
        swing(tr, 0.0, 500.0, 2.0, 120)
        self.assertLessEqual(len(tr._turns), int(sm.KEEP_S * 120) + 2)
        tr.reset()
        self.assertEqual(tr.speed(5.0), 0.0)

    def test_throw_speed_is_clamped_and_slow_releases_are_put_down(self):
        self.assertEqual(sm.throw_speed(5000.0, 1080.0), 1080.0)
        self.assertEqual(sm.throw_speed(-5000.0, 1080.0), -1080.0)
        self.assertEqual(sm.throw_speed(300.0, 1080.0), 300.0)
        self.assertIsNone(sm.throw_speed(3.0, 1080.0))


class CoastTests(unittest.TestCase):
    def test_slows_steadily_and_never_overshoots_the_resting_speed(self):
        e, last = 800.0, 800.0
        for _ in range(2000):
            e = sm.coast(e, 1 / 60, 2.0, 40.0)
            self.assertLessEqual(e, last)
            self.assertGreaterEqual(e, 0.0)
            last = e
        self.assertEqual(e, 0.0)

    def test_negative_excess_comes_back_up_without_crossing(self):
        e = -600.0
        for _ in range(3000):
            e = sm.coast(e, 1 / 60, 2.0, 40.0)
            self.assertLessEqual(e, 0.0)
        self.assertEqual(e, 0.0)

    def test_it_holds_its_speed_better_than_the_old_quick_ease(self):
        # after one second a hard throw keeps well over half its speed (the old 1.1 s ease kept about 40%)
        self.assertGreater(sm.coast(800.0, 1.0, 2.0, 40.0), 800.0 * 0.5)

    def test_same_result_at_any_frame_rate(self):
        def run(fps: int) -> float:
            e = 700.0
            for _ in range(fps * 2):
                e = sm.coast(e, 1.0 / fps, 2.0, 40.0)
            return e

        self.assertAlmostEqual(run(30), run(144), delta=0.01)

    def test_a_stalled_or_zero_step_changes_nothing_odd(self):
        self.assertEqual(sm.coast(100.0, 0.0, 2.0, 40.0), 100.0)
        self.assertEqual(sm.coast(100.0, -1.0, 2.0, 40.0), 100.0)


if __name__ == "__main__":
    unittest.main()
