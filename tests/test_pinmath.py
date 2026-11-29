import unittest

from distill.ui import pinmath as pm


class PinMathTests(unittest.TestCase):
    def test_a_motion_starts_and_ends_on_the_settled_looks(self):
        self.assertEqual(pm.pose(0.0, True), pm.Pose(pm.TILT, 0.0, 1.0, 0.0, 0.0))  # pinning starts as the un-pinned look...
        self.assertEqual(pm.pose(1.0, True), pm.settled(True))  # ...and ends as the pinned one
        self.assertEqual(pm.pose(0.0, False), pm.settled(True))  # pulling out starts pinned...
        self.assertEqual(pm.pose(1.0, False), pm.settled(False))  # ...and ends un-pinned
        self.assertEqual(pm.pose(0.0, True), pm.settled(False))

    def test_nothing_jumps_where_one_part_of_the_motion_hands_over_to_the_next(self):
        for m in (pm.PICK, pm.LAND):
            before, after = pm.pose(m - 1e-9, True), pm.pose(m + 1e-9, True)
            for a, b in zip((before.tilt, before.lift, before.scale, before.fill), (after.tilt, after.lift, after.scale, after.fill)):
                self.assertAlmostEqual(a, b, places=4)

    def test_pinning_picks_up_then_falls_upright_then_presses_in(self):
        steps = [i / 200 for i in range(201)]
        poses = [pm.pose(m, True) for m in steps]
        self.assertAlmostEqual(max(p.lift for p in poses), pm.RISE, places=3)  # held up as high as RISE, no higher
        self.assertTrue(all(p.lift <= pm.RISE + 1e-9 for p in poses))
        peak = steps[[p.lift for p in poses].index(max(p.lift for p in poses))]
        self.assertTrue(pm.PICK - 0.01 <= peak <= pm.PICK + 0.02)  # (the top is where the falling starts)
        falling = [pm.pose(m, True) for m in steps if pm.PICK <= m <= pm.LAND]
        self.assertTrue(all(a.tilt >= b.tilt - 1e-9 for a, b in zip(falling, falling[1:])))  # it only ever turns towards upright
        self.assertTrue(all(a.lift >= b.lift - 1e-9 for a, b in zip(falling, falling[1:])))  # and only ever falls
        self.assertEqual(pm.pose(pm.LAND, True).tilt, 0.0)  # upright by the time it lands
        pressed = [pm.pose(m, True) for m in steps if m > pm.LAND]
        self.assertTrue(min(p.lift for p in pressed) < 0)  # it is pressed in a little...
        self.assertTrue(min(p.scale for p in pressed) < 1.0)  # ...and squashed
        self.assertTrue(all(p.lift >= -2.0 and p.scale > 0.85 for p in pressed))  # but only a little

    def test_the_head_fills_only_after_it_has_landed_and_the_ripple_only_then_too(self):
        for m in (i / 100 for i in range(0, 59)):
            p = pm.pose(m, True)
            self.assertEqual((p.fill, p.ring), (0.0, 0.0), m)
        fills = [pm.pose(m, True).fill for m in (i / 100 for i in range(58, 101))]
        self.assertTrue(all(a <= b + 1e-9 for a, b in zip(fills, fills[1:])))
        self.assertEqual(fills[-1], 1.0)
        rings = [pm.pose(m, True).ring for m in (i / 100 for i in range(59, 100))]
        self.assertTrue(all(0.0 < r < 1.0 for r in rings))
        self.assertTrue(all(a < b for a, b in zip(rings, rings[1:])))  # the ripple only ever spreads
        self.assertEqual(pm.pose(1.0, True).ring, 0.0)  # gone at the end

    def test_pulling_out_lifts_tips_over_and_empties_without_a_ripple(self):
        poses = [pm.pose(i / 100, False) for i in range(101)]
        self.assertTrue(all(a.tilt <= b.tilt + 1e-9 for a, b in zip(poses, poses[1:])))  # only tips further over
        self.assertTrue(all(a.fill >= b.fill - 1e-9 for a, b in zip(poses, poses[1:])))  # only empties
        self.assertTrue(all(p.ring == 0.0 and p.lift >= 0.0 for p in poses))
        self.assertGreater(max(p.lift for p in poses), 3.0)  # it does come up out of the card
        self.assertLess(max(p.lift for p in poses), pm.RISE)

    def test_progress_runs_from_nothing_to_over_and_is_never_out_of_range(self):
        self.assertEqual(pm.progress(0, True), 0.0)
        self.assertAlmostEqual(pm.progress(pm.PIN_MS / 2, True), 0.5)
        self.assertAlmostEqual(pm.progress(pm.UNPIN_MS / 4, False), 0.25)
        self.assertIsNone(pm.progress(pm.PIN_MS, True))
        self.assertIsNone(pm.progress(pm.UNPIN_MS * 3, False))
        self.assertEqual(pm.progress(-50, True), 0.0)  # (a clock that stepped back)
        self.assertLess(pm.UNPIN_MS, pm.PIN_MS)  # taking it out is quicker than putting it in
        for landing in (True, False):  # out-of-range input is held to the ends
            self.assertEqual(pm.pose(-1, landing), pm.pose(0, landing))
            self.assertEqual(pm.pose(2, landing), pm.pose(1, landing))

    def test_a_small_pin_makes_the_same_motion_with_less_rise(self):
        full = pm.pose(0.15, True)  # held up, grown, still lying over
        small = pm.damped(full, 0.45)
        self.assertEqual((small.tilt, small.fill, small.ring), (full.tilt, full.fill, full.ring))  # it still turns, fills and ripples exactly the same
        self.assertAlmostEqual(small.lift, full.lift * 0.45)
        self.assertAlmostEqual(small.scale - 1.0, (full.scale - 1.0) * 0.45)
        for m in (i / 20 for i in range(21)):  # at its highest a 26 px pin's head must stay inside the button (centre 13, head 8 up, collar scaled)
            for landing in (True, False):
                p = pm.damped(pm.pose(m, landing), 0.45)
                self.assertGreaterEqual(13 - p.lift - 8.0 * p.scale, -0.5, (m, landing))
        self.assertEqual(pm.damped(pm.settled(True), 0.45), pm.settled(True))  # at rest nothing changes
        self.assertEqual(pm.damped(full, 1.0), full)
        self.assertEqual(pm.damped(full, 0.0).lift, 0.0)


if __name__ == "__main__":
    unittest.main()
