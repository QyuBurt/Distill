import math
import unittest

from distill.ui import fanmath as fm

CARD = (0.0, 0.0, 176.0, 250.0)
PIVOT = (88.0, 250.0)  # the bottom middle of the poster


class FanMathTests(unittest.TestCase):
    def test_the_cards_alternate_sides_and_go_one_level_further_back_every_second_card(self):
        poses = fm.layout(4, 0.0)
        self.assertEqual([p.side for p in poses], [1, -1, 1, -1])
        self.assertEqual([abs(round(p.angle / fm.REST_ANGLE, 6)) for p in poses], [1, 1, 2, 2])  # (two on each level)
        self.assertEqual([p.z for p in poses], [3, 3, 2, 2])  # further back = drawn earlier
        self.assertTrue(poses[2].scale < poses[0].scale and poses[2].shade > poses[0].shade)  # and smaller and darker
        self.assertEqual(len(fm.layout(9, 0.0)), fm.MAX_CARDS)  # (never more than are shown)
        self.assertEqual(fm.layout(0, 1.0), [])
        self.assertEqual(len(fm.layout(1, 1.0)), 1)

    def test_the_hand_opens_wider_as_openness_goes_up(self):
        for i in range(4):
            last = None
            for o in (0.0, 0.25, 0.5, 0.75, 1.0):
                p = fm.layout(4, o)[i]
                if last is not None:
                    self.assertGreater(abs(p.angle), abs(last.angle))
                    self.assertGreater(abs(p.dx), abs(last.dx))
                    self.assertLess(p.dy, last.dy)  # (and rises further above the poster)
                last = p
        shut, wide = fm.layout(4, 0.0)[0], fm.layout(4, 1.0)[0]
        self.assertAlmostEqual(shut.angle, fm.REST_ANGLE)
        self.assertAlmostEqual(wide.angle, fm.OPEN_ANGLE)
        self.assertEqual(fm.layout(4, -3), fm.layout(4, 0))  # out-of-range is held to the ends
        self.assertEqual(fm.layout(4, 7), fm.layout(4, 1))

    def test_the_card_in_focus_comes_out_from_the_rest_and_the_rest_step_back(self):
        calm, picked = fm.layout(4, 1.0), fm.layout(4, 1.0, focus=[0.0, 1.0, 0.0, 0.0])
        self.assertEqual(picked[1].z, 99)  # in front of the others in the hand
        self.assertGreater(abs(picked[1].angle), abs(calm[1].angle))
        self.assertAlmostEqual(abs(picked[1].dx) - abs(calm[1].dx), fm.FOCUS_OUT)  # eased out, away from the stack...
        self.assertAlmostEqual(calm[1].dy - picked[1].dy, fm.FOCUS_RISE)  # ...and up
        self.assertGreater(picked[1].scale, calm[1].scale)
        self.assertLess(picked[1].shade, calm[1].shade)  # lit up
        self.assertEqual(picked[1].side, calm[1].side)
        for i in (0, 2, 3):
            self.assertEqual((picked[i].angle, picked[i].dx, picked[i].dy), (calm[i].angle, calm[i].dx, calm[i].dy))  # the others do not move...
            self.assertGreater(picked[i].shade, calm[i].shade)  # ...they only darken a little

    def test_focus_eases_in_with_no_jump(self):
        steps = [fm.layout(4, 1.0, focus=[f / 10, 0, 0, 0])[0] for f in range(11)]
        self.assertEqual(steps[0], fm.layout(4, 1.0)[0])  # amount 0 is no focus at all
        for a, b in zip(steps, steps[1:]):
            self.assertGreaterEqual(abs(b.dx), abs(a.dx))
            self.assertGreaterEqual(abs(b.angle), abs(a.angle))
        self.assertEqual(fm.layout(4, 1.0, focus=[0, 0, 0, 0]), fm.layout(4, 1.0))  # (no card in focus: nothing eased out)
        self.assertEqual(fm.layout(4, 1.0, focus=[]), fm.layout(4, 1.0))
        self.assertEqual(fm.layout(4, 1.0, focus=[1.0])[0], fm.layout(4, 1.0, focus=[1.0, 0, 0, 0])[0])  # (a short list means the rest are not)

    def test_flicking_from_one_card_to_the_next_eases_the_old_back_as_the_new_comes_forward(self):
        for t in range(11):
            f = t / 10
            poses = fm.layout(4, 1.0, focus=[1 - f, f, 0, 0])
            calm = fm.layout(4, 1.0)
            self.assertAlmostEqual(abs(poses[0].dx) - abs(calm[0].dx), fm.FOCUS_OUT * (1 - f))  # the one being left goes back...
            self.assertAlmostEqual(abs(poses[1].dx) - abs(calm[1].dx), fm.FOCUS_OUT * f)  # ...as the new one comes out: no jump, no two at once
            if f > 0.5:
                self.assertGreater(poses[1].z, poses[0].z)  # whichever is further out is the one in front
            elif f < 0.5:
                self.assertGreater(poses[0].z, poses[1].z)
        self.assertEqual(fm.layout(4, 1.0, focus=[0, 1, 0, 0])[1].z, 99)

    def test_corners_follow_the_same_order_a_painter_applies(self):
        flat = fm.CardPose(0.0, 0.0, 0.0, 1.0, 0.0, 0, 1)
        self.assertEqual(fm.corners(CARD, PIVOT, flat), [(0.0, 0.0), (176.0, 0.0), (176.0, 250.0), (0.0, 250.0)])
        lifted = fm.CardPose(0.0, 5.0, -7.0, 1.0, 0.0, 0, 1)
        self.assertEqual(fm.corners(CARD, PIVOT, lifted)[0], (5.0, -7.0))
        right = fm.corners(CARD, PIVOT, fm.CardPose(10.0, 0.0, 0.0, 1.0, 0.0, 0, 1))
        self.assertGreater(right[1][0], 176.0)  # leaning right: the top-right corner goes out past the poster's edge...
        self.assertAlmostEqual(right[2][0], 176.0 - (176.0 - 88.0) * (1 - math.cos(math.radians(10))), places=3)  # ...the pivot end barely moves
        self.assertAlmostEqual(right[2][1] - 250.0, (176.0 - 88.0) * math.sin(math.radians(10)), places=3)
        small = fm.corners(CARD, PIVOT, fm.CardPose(0.0, 0.0, 0.0, 0.5, 0.0, 0, 1))
        self.assertEqual(small[2], (132.0, 250.0))  # (scaled about the pivot: the bottom stays put)

    def test_a_point_is_on_a_card_only_inside_its_turned_outline(self):
        quad = fm.corners(CARD, PIVOT, fm.CardPose(20.0, 0.0, 0.0, 1.0, 0.0, 0, 1))
        self.assertTrue(fm.contains((88.0, 130.0), quad))
        self.assertFalse(fm.contains((-40.0, 10.0), quad))
        self.assertTrue(fm.contains((quad[1][0] - 2, quad[1][1] + 5), quad))  # just inside the top-right corner, which has swung out right
        self.assertFalse(fm.contains((175.0, 1.0), quad))  # the flat card's corner is now empty: the card has turned away from it

    def test_hit_gives_the_card_in_front_wherever_cards_overlap(self):
        for openness, focus in ((0.0, None), (1.0, None), (1.0, [0, 1, 0, 0]), (0.6, [0, 0, 0.5, 0]), (1.0, [0.4, 0, 0, 0.6])):
            poses = fm.layout(4, openness, focus)
            rects = [CARD] * 4
            overlapping = 0
            for gx in range(-90, 280, 7):
                for gy in range(-60, 330, 7):
                    inside = [i for i in range(4) if fm.contains((float(gx), float(gy)), fm.corners(CARD, PIVOT, poses[i]))]
                    got = fm.hit((float(gx), float(gy)), rects, PIVOT, poses)
                    if not inside:
                        self.assertIsNone(got, (gx, gy))
                        continue
                    overlapping += len(inside) > 1
                    self.assertEqual(got, max(inside, key=lambda i: (poses[i].z, -i)), (openness, focus, gx, gy))  # the one in front; the nearer on a tie
            self.assertGreater(overlapping, 100)  # (the grid really did cover places where cards overlap)
        self.assertIsNone(fm.hit((88.0, 400.0), [CARD] * 4, PIVOT, fm.layout(4, 1.0)))  # well below everything
        focused = fm.layout(4, 1.0, focus=[0, 0, 1.0, 0])
        spot = fm.corners(CARD, PIVOT, focused[2])[1]
        self.assertEqual(fm.hit((spot[0] - 3, spot[1] + 6), [CARD] * 4, PIVOT, focused), 2)  # the focused card's far corner is its own

    def test_how_far_the_hand_reaches(self):
        left, top, right, bottom = fm.bounds([CARD] * 4, PIVOT, fm.layout(4, 0.0))
        self.assertLess(left, 0.0)
        self.assertLessEqual(-left, 16.0)  # at rest it shows only a little...
        self.assertLessEqual(right - 176.0, 16.0)
        self.assertLessEqual(-top, 14.0)
        wide = fm.bounds([CARD] * 4, PIVOT, fm.layout(4, 1.0))
        self.assertLessEqual(-wide[0], 60.0)  # ...and wide open it still stays near the poster
        self.assertLessEqual(wide[2] - 176.0, 60.0)
        self.assertGreater(-wide[0], -left)
        focus = fm.bounds([CARD] * 4, PIVOT, fm.layout(4, 1.0, focus=[1.0, 0, 0, 0]))
        self.assertGreater(focus[2], wide[2])  # a focused card comes out further still
        self.assertEqual(fm.bounds([], PIVOT, []), (0.0, 0.0, 0.0, 0.0))

    def test_approach_is_smooth_and_independent_of_the_frame_rate(self):
        self.assertAlmostEqual(fm.approach(0.0, 1.0, 0.0, 0.1), 0.0)
        one = fm.approach(0.0, 1.0, 0.1, 0.1)
        self.assertAlmostEqual(one, 1 - math.exp(-1))
        halves = fm.approach(fm.approach(0.0, 1.0, 0.05, 0.1), 1.0, 0.05, 0.1)
        self.assertAlmostEqual(one, halves)  # two half-steps are one whole step: 30 or 144 frames a second look the same
        self.assertEqual(fm.approach(0.3, 1.0, 0.1, 0.0), 1.0)  # no easing: straight there
        v = 0.0
        for _ in range(200):
            nxt = fm.approach(v, 1.0, 1 / 60, 0.1)
            self.assertGreaterEqual(nxt, v)
            self.assertLessEqual(nxt, 1.0)  # never overshoots
            v = nxt
        self.assertTrue(fm.settled(v, 1.0))
        self.assertFalse(fm.settled(0.5, 1.0))


if __name__ == "__main__":
    unittest.main()
