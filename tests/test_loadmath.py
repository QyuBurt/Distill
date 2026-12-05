"""loadmath: the arithmetic of the loading overlay (no Qt)."""
import math
import unittest

from distill.ui import loadmath as lm


class LoadMathTests(unittest.TestCase):
    def test_clamp(self):
        self.assertEqual((lm.clamp01(-1), lm.clamp01(0.4), lm.clamp01(7), lm.clamp01(float("nan")), lm.clamp01(None)), (0.0, 0.4, 1.0, 0.0, 0.0))

    def test_ease_moves_toward_the_goal_and_never_overshoots(self):
        shown = 0.0
        for _ in range(200):
            nxt = lm.ease(shown, 0.6, 1 / 60)
            self.assertTrue(shown <= nxt <= 0.6)
            shown = nxt
        self.assertEqual(shown, 0.6)
        self.assertEqual(lm.ease(0.3, 0.3, 0.1), 0.3)
        self.assertEqual(lm.ease(0.3, 0.9, 0.0), 0.3)  # no time, no movement

    def test_ease_is_the_same_at_any_frame_rate(self):
        a = 0.0
        for _ in range(30):
            a = lm.ease(a, 1.0, 1 / 30)
        b = 0.0
        for _ in range(120):
            b = lm.ease(b, 1.0, 1 / 120)
        self.assertAlmostEqual(a, b, places=6)

    def test_sweep(self):
        self.assertEqual((lm.sweep_degrees(0), lm.sweep_degrees(0.5), lm.sweep_degrees(2)), (0.0, 180.0, 360.0))

    def test_hop_goes_up_and_down_and_squashes_on_the_ground(self):
        lifts = [lm.hop(i * math.pi / 8)[0] for i in range(17)]
        self.assertAlmostEqual(max(lifts), 1.0)
        self.assertAlmostEqual(lifts[0], 0.0)
        self.assertAlmostEqual(lifts[8], 0.0, places=6)  # back on the ground after half a turn
        self.assertEqual(lm.hop(0.0), (0.0, 1.0))
        self.assertEqual(lm.hop(math.pi / 2)[1], 0.0)  # at the top: not squashed

    def test_wave_is_flat_when_empty_or_full(self):
        self.assertEqual((lm.wave_amplitude(0, 3), lm.wave_amplitude(1, 3)), (0.0, 0.0))
        self.assertEqual(lm.wave_amplitude(0.5, 3), 3.0)
        self.assertLessEqual(abs(lm.wave(0.37, 1.2, 3.0)), 3.0)

    def test_status_text(self):
        self.assertEqual(lm.status_text(0.42, False, "RomM"), "Downloading from RomM... 42%")
        self.assertEqual(lm.status_text(0.999, False), "Downloading... 99%")  # never reads 100% while still downloading
        self.assertEqual(lm.status_text(1.0, True, "RomM"), "Unpacking...")


if __name__ == "__main__":
    unittest.main()
