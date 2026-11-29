"""The bounce: springs, squash and stretch, the swaying seaweed chain, the squid's Verlet arms and the popup particles. No Qt."""
from __future__ import annotations

import math
import random
import unittest

from distill.easter_eggs.aquarium.motion import Particles, Spring1D, Spring2D, Squash, SwayChain, VerletChain


def run(obj, seconds: float, dt: float = 1 / 60, **kw) -> None:
    for _ in range(int(seconds / dt)):
        obj.step(dt, **kw)


class SpringTests(unittest.TestCase):
    def test_a_spring_settles_on_its_target(self):
        s = Spring1D(0.0, 10.0)
        run(s, 3.0)
        self.assertAlmostEqual(s.x, 10.0, places=2)
        self.assertTrue(s.settled(0.01))

    def test_the_default_spring_overshoots_so_it_bounces(self):
        s = Spring1D(0.0, 1.0)
        peak = 0.0
        for _ in range(120):
            s.step(1 / 60)
            peak = max(peak, s.x)
        self.assertGreater(peak, 1.05)
        self.assertLess(peak, 1.6)

    def test_a_critically_damped_spring_does_not_overshoot(self):
        s = Spring1D(0.0, 1.0, stiffness=100.0, damping=20.0)
        peak = max((s.step(1 / 60) for _ in range(200)), default=0)
        self.assertLessEqual(peak, 1.0 + 1e-6)

    def test_it_is_stable_for_any_frame_time_and_the_same_at_30_and_60_fps(self):
        for dt in (1 / 240, 1 / 60, 1 / 30, 0.05, 0.5, 2.0):
            s = Spring1D(0.0, 5.0, 400.0, 6.0)
            run(s, 6.0, dt)
            self.assertTrue(math.isfinite(s.x) and abs(s.x - 5.0) < 0.2, (dt, s.x))
        a, b = Spring1D(0.0, 1.0), Spring1D(0.0, 1.0)
        run(a, 0.5, 1 / 60)
        run(b, 0.5, 1 / 30)
        self.assertAlmostEqual(a.x, b.x, delta=0.03)

    def test_a_kick_sends_it_away_and_it_comes_back(self):
        s = Spring1D(0.0, 0.0)
        s.kick(30.0)
        s.step(0.1)
        self.assertGreater(s.x, 0.5)
        run(s, 3.0)
        self.assertAlmostEqual(s.x, 0.0, places=2)

    def test_two_d_follows_its_target_and_snap_cancels_motion(self):
        s = Spring2D(0, 0)
        s.set_target(50, -20)
        run(s, 3.0)
        self.assertAlmostEqual(s.pos[0], 50, places=1)
        self.assertAlmostEqual(s.pos[1], -20, places=1)
        s.sx.snap(3.0)
        self.assertEqual((s.sx.x, s.sx.v, s.sx.target), (3.0, 0.0, 3.0))

    def test_zero_or_negative_time_changes_nothing(self):
        s = Spring1D(1.0, 2.0)
        s.step(0)
        s.step(-1)
        self.assertEqual((s.x, s.v), (1.0, 0.0))


class SquashTests(unittest.TestCase):
    def test_a_poke_stretches_one_way_and_squashes_the_other_then_settles_at_one(self):
        q = Squash()
        q.poke(0.6)
        sx, sy = [], []
        for _ in range(12):
            q.step(1 / 60)
            sx.append(q.scale[0])
            sy.append(q.scale[1])
        self.assertGreater(max(sy), 1.05)  # stretched tall...
        self.assertLess(min(sx), 0.95)  # ...and thin
        run(q, 3.0)
        self.assertAlmostEqual(q.scale[0], 1.0, places=2)
        self.assertAlmostEqual(q.scale[1], 1.0, places=2)

    def test_a_horizontal_poke_does_the_opposite(self):
        q = Squash()
        q.poke(0.6, horizontal=True)
        q.step(0.06)
        self.assertGreater(q.scale[0], 1.0)
        self.assertLess(q.scale[1], 1.0)

    def test_a_new_one_pops_into_being_with_an_overshoot(self):
        q = Squash(start=0.1)
        self.assertEqual(q.scale, (0.1, 0.1))
        peak = 0.0
        for _ in range(60):
            q.step(1 / 60)
            peak = max(peak, q.scale[0])
        self.assertGreater(peak, 1.02)
        run(q, 3.0)
        self.assertTrue(q.settled())


class SwayChainTests(unittest.TestCase):
    def test_it_stands_still_in_still_water(self):
        c = SwayChain(8)
        run(c, 2.0)
        self.assertTrue(all(o == 0.0 for o in c.off))

    def test_a_current_bends_it_more_the_higher_the_node(self):
        c = SwayChain(8)
        run(c, 3.0, current=30.0)
        self.assertTrue(all(b >= a for a, b in zip(c.off, c.off[1:])))
        self.assertGreater(c.off[-1], 0.5)

    def test_a_kick_makes_it_recoil_and_ring_then_settle(self):
        c = SwayChain(8)
        c.kick(120.0)
        peaks = []
        for _ in range(180):
            c.step(1 / 60)
            peaks.append(c.off[-1])
        self.assertGreater(max(peaks), 2.0)
        self.assertLess(min(peaks), -0.1)  # it swings back past upright: a bounce, not a creep
        run(c, 8.0)
        self.assertTrue(c.settled())

    def test_the_root_is_planted_and_never_moves(self):
        c = SwayChain(8)
        c.kick(300.0)
        run(c, 3.0, current=500.0, pushes=[900.0] * 8)
        self.assertEqual(c.off[0], 0.0)

    def test_a_push_on_one_node_moves_it(self):
        c = SwayChain(6)
        c.step(0.1, pushes=[0, 0, 400.0, 0, 0, 0])
        self.assertGreater(c.off[2], 0.5)

    def test_it_never_blows_up(self):
        c = SwayChain(9)
        for dt in (0.05, 1 / 60, 0.2):
            c.kick(500.0)
            run(c, 3.0, dt, current=20.0)
        self.assertTrue(all(math.isfinite(o) and abs(o) < 500 for o in c.off))


class VerletTests(unittest.TestCase):
    def test_the_links_keep_their_length_while_it_swings(self):
        arm = VerletChain((100, 100), 9, 30.0, (1, 0))
        for i in range(300):
            arm.step(1 / 60, (100, 100), wobble=(300 * math.sin(i / 20), 0))
        self.assertLess(arm.link_error(), 1.5)

    def test_the_anchor_never_moves(self):
        arm = VerletChain((50, 80), 6, 25.0)
        for _ in range(100):
            arm.step(1 / 60, (50, 80), target=(300, 300))
        self.assertEqual(tuple(arm.pts[0]), (50, 80))

    def test_the_tip_reaches_a_target_within_its_length_and_no_further(self):
        arm = VerletChain((0, 0), 9, 40.0, (1, 0))
        near, far = (200, -60), (900, -300)
        for _ in range(240):
            arm.step(1 / 60, (0, 0), target=near, pull=10.0)
        self.assertLess(math.hypot(arm.tip[0] - near[0], arm.tip[1] - near[1]), 12)
        for _ in range(240):
            arm.step(1 / 60, (0, 0), target=far, pull=10.0)
        self.assertLessEqual(math.hypot(*arm.tip), arm.reach + 2.0)  # taut, pointing at it, but cannot get there
        self.assertGreater(math.hypot(*arm.tip), arm.reach * 0.9)

    def test_without_a_target_it_hangs_down_and_it_is_stable_for_big_steps(self):
        arm = VerletChain((0, 0), 8, 30.0, (1, 0))
        for _ in range(400):
            arm.step(0.05, (0, 0), gravity=400.0)
        self.assertGreater(arm.tip[1], arm.reach * 0.6)
        self.assertTrue(all(math.isfinite(c) for p in arm.pts for c in p))
        self.assertLess(arm.link_error(), 2.0)

    def test_a_moving_anchor_drags_the_arm_along(self):
        arm = VerletChain((0, 0), 6, 20.0, (1, 0))
        for i in range(120):
            arm.step(1 / 60, (i * 2.0, 0))
        self.assertGreater(arm.tip[0], 100)


class ParticleTests(unittest.TestCase):
    def test_a_popup_pops_in_past_full_size_drifts_up_and_goes(self):
        ps = Particles(random.Random(1))
        p = ps.spawn("pearl", 100, 200, "+3")
        peak = 0.0
        for _ in range(60):
            ps.step(1 / 60)
            peak = max(peak, p.scale)
        self.assertGreater(peak, 1.05)
        self.assertLess(p.y, 200)
        for _ in range(120):
            ps.step(1 / 60)
        self.assertEqual(ps.items, [])

    def test_a_burst_scatters_and_the_number_is_capped(self):
        ps = Particles(random.Random(2), limit=10)
        ps.burst("bubble", 50, 50, n=6)
        self.assertEqual(len({round(p.x, 3) for p in ps.items}), 6)
        for _ in range(40):
            ps.spawn("heart", 0, 0)
        self.assertEqual(len(ps.items), 10)

    def test_it_fades_only_towards_the_end(self):
        ps = Particles(random.Random(3))
        p = ps.spawn("heart", 0, 0, life=2.0)
        p.age = 0.5
        self.assertEqual(p.alpha, 1.0)
        p.age = 1.9
        self.assertLess(p.alpha, 0.5)


if __name__ == "__main__":
    unittest.main()
