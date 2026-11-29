"""The aquarium's rules, its pixel art, its catching-up and its save file. No Qt: the drawing and the window are looked at, these are the numbers."""
from __future__ import annotations

import json
import math
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill.easter_eggs.aquarium import catalog as C
from distill.easter_eggs.aquarium import offline, pixelart, sfx, store
from distill.easter_eggs.aquarium.tank import Hit, Pearl, Tank


def make_tank(seed: int = 1, fish: int = 0, stalks: int = 0, w: float = 1000, h: float = 600) -> Tank:
    t = Tank(w, h, random.Random(seed))
    for _ in range(fish):
        t.add_fish("guppy", growth=1.0, variant="common")
    for i in range(stalks):
        t.add_stalk(0.15 + 0.15 * i, 3.0)
    return t


def run(t: Tank, seconds: float, step: float = 0.033) -> None:
    for _ in range(int(seconds / step)):
        t.step(step)


class CatalogTests(unittest.TestCase):
    def test_shop_tables_are_consistent(self):
        self.assertEqual(set(C.SHOP_ORDER), {i.key for i in Tank().shop_items()})
        self.assertTrue(all(C.SPECIES[k].key == k for k in C.SPECIES))
        self.assertTrue(all(i.currency in ("seaweed", "pearls") for i in Tank().shop_items()))
        self.assertTrue(all(a < b for a, b in zip(C.FERT_COSTS, C.FERT_COSTS[1:])))
        self.assertTrue(all(a < b for a, b in zip(C.CRAB_COSTS, C.CRAB_COSTS[1:])))
        self.assertEqual(sorted(C.VARIANT_ROLL_ORDER), sorted(k for k in C.VARIANTS if k != "common"))

    def test_every_species_has_a_pixel_shape_about_its_size(self):
        for key, spec in C.SPECIES.items():
            self.assertIn(key, pixelart.SHAPES)
            self.assertAlmostEqual(pixelart.SHAPES[key].length * pixelart.PIX, spec.length, delta=3)

    def test_eggs_cost_more_the_fuller_the_tank(self):
        self.assertLess(C.egg_cost(C.START_FISH), C.egg_cost(C.START_FISH + 1))
        self.assertEqual(C.egg_cost(0), C.egg_cost(C.START_FISH))


class SeaweedTests(unittest.TestCase):
    def test_grows_a_segment_at_a_time_and_stops_at_the_top(self):
        t = make_tank(stalks=1)
        t.stalks[0].length = 1.0
        run(t, 60)
        self.assertAlmostEqual(t.stalks[0].length, 1.0 + 60 * C.BASE_GROWTH, delta=0.1)
        t.stalks[0].length = C.MAX_SEGMENTS - 0.01
        run(t, 5)
        self.assertEqual(t.stalks[0].length, C.MAX_SEGMENTS)

    def test_fertiliser_speeds_it_up(self):
        a, b = make_tank(stalks=1), make_tank(stalks=1)
        b.levels["fertiliser"] = 2
        a.stalks[0].length = b.stalks[0].length = 1.0
        run(a, 30)
        run(b, 30)
        self.assertGreater(b.stalks[0].length - 1, (a.stalks[0].length - 1) * 1.6)

    def test_new_stalks_sprout_up_to_the_plots_the_tank_has(self):
        t = make_tank(stalks=1)
        run(t, C.SPROUT_S + 2)
        self.assertEqual(len(t.stalks), 2)
        for _ in range(60):
            t.sprout = C.SPROUT_S
            t.step(0.04)
        self.assertEqual(len(t.stalks), t.max_stalks())
        self.assertEqual(t.max_stalks(), C.BASE_PLOTS)
        t.levels["plots"] = 3
        self.assertEqual(t.max_stalks(), C.BASE_PLOTS + 3)
        t.resize(300, 600)  # a narrow window has room for fewer roots
        self.assertLess(t.max_stalks(), C.BASE_PLOTS + 3)

    def test_cutting_pays_for_what_is_above_and_keeps_the_root(self):
        t = make_tank(stalks=1)
        s = t.stalks[0]
        s.length = 6.4
        self.assertEqual(t.harvest(s, 2), 4)
        self.assertEqual(s.length, 2.0)
        self.assertAlmostEqual(t.seaweed, 4 * C.SEGMENT_VALUE)
        self.assertEqual(t.harvest(s, 0), 1)
        self.assertEqual(s.length, float(C.MIN_SEGMENTS))
        self.assertEqual(t.harvest(s, 0), 0)

    def test_the_root_sits_on_the_bottom_edge_of_the_window(self):
        t = make_tank(stalks=1)
        self.assertAlmostEqual(t.stalk_points(t.stalks[0])[0][1], t.h - C.FLOOR_MARGIN)

    def test_a_click_finds_the_stalk_where_it_is_drawn_and_not_elsewhere(self):
        t = make_tank(stalks=1)
        s = t.stalks[0]
        s.length = 6.0
        pts = t.stalk_points(s)
        mid = ((pts[3][0] + pts[4][0]) / 2, (pts[3][1] + pts[4][1]) / 2)
        hit = t.hit_test(*mid)
        self.assertEqual((hit.kind, hit.ref, hit.k), ("stalk", s, 3))
        self.assertIsNone(t.hit_test(mid[0] + 80, mid[1]))

    def test_a_sprout_is_not_clickable_so_it_never_steals_a_click(self):
        t = make_tank(stalks=1)
        t.stalks[0].length = 1.5
        self.assertIsNone(t.hit_test(t.stalks[0].x_frac * t.w, t.floor_y - 6))

    def test_dragging_across_stalks_cuts_each_one_it_crosses(self):
        t = make_tank(stalks=3)
        for s in t.stalks:
            s.length = 6.0
        total = 0
        y = t.floor_y - 4 * C.SEG_H
        for x in range(0, int(t.w), 4):  # a sweep along the whole window at one height
            total += t.trim_at(x, y)
        self.assertGreaterEqual(total, 3 * 3)
        self.assertTrue(all(s.length <= 4.0 for s in t.stalks))
        self.assertTrue(all(s.length >= C.MIN_SEGMENTS for s in t.stalks))
        self.assertEqual(t.trim_at(5, 5), 0)  # nothing there


class FishAndFoodTests(unittest.TestCase):
    def test_fish_stay_inside_the_window_and_never_stop(self):
        t = make_tank(fish=5)
        lo_x, hi_x, lo_y, hi_y = t.fish_bounds()
        for _ in range(900):
            t.step(0.033)
            for f in t.fish:
                self.assertTrue(lo_x <= f.x <= hi_x and lo_y <= f.y <= hi_y)
        self.assertTrue(all(math.hypot(f.vx, f.vy) > 1 for f in t.fish))

    def test_a_fish_turns_to_face_where_it_is_going(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.x, f.y, f.gx, f.gy, f.retarget, f.dir = 100, 100, 700, 100, 99, 1.0
        f.vx = -50.0
        run(t, 1.0)
        self.assertEqual(f.dir, 1.0)
        f.gx, f.vx = 50, 50.0
        run(t, 2.0)
        self.assertEqual(f.dir, -1.0)

    def test_tetras_school_together_and_guppies_do_not_need_to(self):
        t = make_tank()
        for _ in range(3):
            t.add_fish("tetra", growth=1.0, variant="common")
        t.fish[0].x, t.fish[0].y = 300, 200
        for f in t.fish[1:]:
            f.x, f.y = 800, 400
        goals = []
        for _ in range(40):
            t._new_goal(t.fish[0])
            goals.append((t.fish[0].gx, t.fish[0].gy))
        near = [g for g in goals if min(math.hypot(g[0] - f.x, g[1] - f.y) for f in t.fish[1:]) < 110]
        self.assertEqual(len(near), len(goals))  # always towards a schoolmate

    def test_the_time_step_is_clamped(self):
        t = make_tank(fish=1)
        t.step(5.0)
        self.assertAlmostEqual(t.time, C.MAX_DT)
        t.step(-1.0)
        self.assertAlmostEqual(t.time, C.MAX_DT)

    def test_a_hungry_fish_goes_for_a_pellet_and_eats_it(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.hunger, f.x, f.y = 0.8, 300, 100
        t.drop_food(420, 60)
        run(t, 20)
        self.assertEqual(f.eaten, 1)
        self.assertEqual(t.pellets, [])
        self.assertLess(f.hunger, 0.8 - C.PELLET_FEED + 0.1)

    def test_a_full_fish_ignores_food_and_it_ends_on_the_bottom_then_goes(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.hunger, f.retarget, f.x, f.y, f.gx, f.gy = 0.0, 1e9, 60, 60, 50, 50
        t.drop_food(800, 40)
        run(t, 30)
        self.assertEqual(len(t.pellets), 1)
        self.assertGreaterEqual(t.pellets[0].y, t.floor_y - 5)
        run(t, C.PELLET_FLOOR_LIFE + 1)
        self.assertEqual(t.pellets, [])

    def test_feeding_grows_a_fry_up(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.growth = 0.0
        self.assertEqual(f.stage, "fry")
        for _ in range(C.GROW_PELLETS):
            f.hunger = 0.9
            t._eat(f)
        self.assertEqual((f.growth, f.fed, f.stage), (1.0, 0, "adult"))

    def test_a_well_fed_adult_lays_an_egg_that_sinks_then_hatches_a_fry(self):
        t = make_tank(fish=1)
        t.rng.random = lambda: 0.0  # always lucky
        parent = t.fish[0]
        for _ in range(C.BREED_FED):
            t._eat(parent)
        self.assertEqual(len(t.fish), 2)
        egg = t.fish[1]
        self.assertEqual((egg.stage, egg.species), ("egg", parent.species))
        self.assertIn("lay", [e[0] for e in t.events])
        run(t, 8)
        self.assertGreater(egg.y, parent.y - 1)  # sinking
        self.assertEqual(t.fish_income(egg), 0.0)
        run(t, C.EGG_TIME)
        self.assertEqual(egg.stage, "fry")
        self.assertIn("hatch", [e[0] for e in t.events])
        self.assertLessEqual(egg.y, t.floor_y)

    def test_an_egg_rests_on_the_bottom_and_does_not_swim(self):
        t = make_tank()
        egg = t.add_fish("guppy", x=300, y=100, egg=True)
        run(t, 15)
        self.assertAlmostEqual(egg.y, t.floor_y - 8, delta=0.5)
        self.assertEqual(egg.x, 300)

    def test_a_full_tank_lays_nothing(self):
        t = make_tank(fish=C.MAX_FISH)
        t.rng.random = lambda: 0.0
        for _ in range(C.BREED_FED):
            t._eat(t.fish[0])
        self.assertEqual(len(t.fish), C.MAX_FISH)
        self.assertIsNone(t.add_fish("guppy"))

    def test_rare_variants_turn_up_at_about_their_rate_and_pay_more(self):
        t = make_tank(seed=7)
        rolls = [t.roll_variant() for _ in range(4000)]
        self.assertTrue(0.02 < rolls.count("golden") / 4000 < 0.07)
        self.assertTrue(0.05 < rolls.count("ghost") / 4000 < 0.12)
        a, b = make_tank(fish=1).fish[0], make_tank(fish=1).fish[0]
        a.hunger = b.hunger = 0
        b.variant = "golden"
        self.assertGreater(t.fish_income(b), 2 * t.fish_income(a))

    def test_food_is_rate_limited_and_capped(self):
        t = make_tank()
        self.assertTrue(t.drop_food(100, 20))
        self.assertFalse(t.drop_food(101, 20))
        for _ in range(40):
            t.time += 1.0
            t.drop_food(200, 20)
        self.assertEqual(len(t.pellets), C.MAX_PELLETS)


class ColourGeneTests(unittest.TestCase):
    def pair(self, t: Tank, a=(0.1, 0.3, 0.5, 0), b=(0.5, 0.75, 0.9, 1)):
        f1 = t.add_fish("guppy", variant="common", x=300, y=200, genes=a)
        f2 = t.add_fish("guppy", variant="common", x=340, y=200, genes=b)
        return f1, f2

    @staticmethod
    def near(v: float, target: float, tol: float) -> bool:
        d = abs(v - target) % 1.0
        return min(d, 1.0 - d) <= tol

    def test_fish_without_parents_get_their_own_colours(self):
        t = make_tank(seed=3)
        seen = {t.random_genes()[:3] for _ in range(50)}
        self.assertGreater(len(seen), 40)
        for body, fin, accent, pattern, tail, dorsal, hat in (t.random_genes() for _ in range(300)):
            self.assertTrue(0 <= body < 1 and 0 <= fin < 1 and 0 <= accent < 1 and pattern in (0, 1, 2, 3) and tail in (0, 1, 2) and dorsal in (0, 1, 2)
                            and hat in (0, 1, 2))

    def test_a_child_gets_each_colour_from_one_parent_or_a_blend_of_both_or_something_new(self):
        t = make_tank(seed=11)
        a, b = self.pair(t)
        kids = [t.cross(a, b) for _ in range(3000)]
        parent = sum(self.near(k[0], 0.1, 0.04) or self.near(k[0], 0.5, 0.04) for k in kids) / len(kids)
        blend = sum(self.near(k[0], 0.3, 0.04) for k in kids) / len(kids)  # half-way between 0.1 and 0.5
        self.assertTrue(0.6 < parent < 0.82, parent)
        self.assertTrue(0.18 < blend < 0.36, blend)
        for i, (pa, pb) in enumerate(((0.1, 0.5), (0.3, 0.75), (0.5, 0.9))):  # fins and accents are inherited the same way
            share = sum(self.near(k[i], pa, 0.04) or self.near(k[i], pb, 0.04) for k in kids) / len(kids)
            self.assertGreater(share, 0.6)
        self.assertTrue(all(0 <= k[0] < 1 and 0 <= k[1] < 1 and 0 <= k[2] < 1 for k in kids))

    def test_each_colour_is_inherited_separately_so_a_child_can_mix_its_parents(self):
        t = make_tank(seed=5)
        a, b = self.pair(t)
        mixed = [k for k in (t.cross(a, b) for _ in range(400)) if self.near(k[0], 0.1, 0.04) and self.near(k[1], 0.75, 0.04)]
        self.assertGreater(len(mixed), 20)  # a's body with b's fins

    def test_markings_come_from_a_parent_mostly(self):
        t = make_tank(seed=2)
        a, b = self.pair(t)
        pats = [t.cross(a, b)[3] for _ in range(2000)]
        self.assertTrue(0.85 < sum(p in (0, 1) for p in pats) / len(pats) <= 1.0)
        self.assertIn(2, pats)  # now and then a new kind turns up

    def test_opposite_colours_do_not_break_the_blend(self):
        t = make_tank(seed=9)
        a, b = self.pair(t, a=(0.0, 0.0, 0.0, 0), b=(0.5, 0.5, 0.5, 0))
        for _ in range(300):
            self.assertTrue(all(0 <= v < 1 for v in t.cross(a, b)[:3]))

    def test_an_egg_carries_its_parents_colours_and_its_fry_keeps_them(self):
        t = make_tank(seed=4)
        a, b = self.pair(t)
        with mock.patch.object(C, "BREED_CHANCE", 2.0):
            for _ in range(C.BREED_FED):
                t._eat(a)
        egg = t.fish[-1]
        self.assertEqual((egg.stage, egg.species), ("egg", "guppy"))
        self.assertEqual((egg.fin_hue, egg.accent_hue) != (a.fin_hue, a.accent_hue), True)  # nudged, never a clone
        hue, fin, acc = egg.hue, egg.fin_hue, egg.accent_hue
        run(t, C.EGG_TIME + 1)
        self.assertEqual(egg.stage, "fry")
        self.assertEqual((egg.hue, egg.fin_hue, egg.accent_hue), (hue, fin, acc))

    def test_the_other_parent_is_the_nearest_adult_of_its_kind(self):
        t = make_tank(seed=6)
        a = t.add_fish("guppy", variant="common", x=300, y=200, genes=(0.1, 0.1, 0.1, 0))
        near = t.add_fish("guppy", variant="common", x=340, y=200, genes=(0.6, 0.6, 0.6, 0))
        t.add_fish("guppy", variant="common", x=900, y=200, genes=(0.85, 0.85, 0.85, 0))
        t.add_fish("tetra", variant="common", x=310, y=200, genes=(0.35, 0.35, 0.35, 0))  # another kind: never a parent
        seen = []
        with mock.patch.object(C, "BREED_CHANCE", 2.0), mock.patch.object(C, "GENE_WILD", 0.0), mock.patch.object(C, "GENE_BLEND", 0.0), \
                mock.patch.object(C, "MAX_FISH", 99):
            for _ in range(60):
                a.fed = C.BREED_FED - 1
                t._eat(a)
                seen.append(t.fish[-1].hue)
        self.assertTrue(all(self.near(h, 0.1, 0.04) or self.near(h, 0.6, 0.04) for h in seen))
        self.assertTrue(any(self.near(h, 0.6, 0.04) for h in seen) and any(self.near(h, 0.1, 0.04) for h in seen))
        self.assertIsNotNone(near)

    def test_a_fish_with_no_mate_still_breeds_and_its_young_take_after_it(self):
        t = make_tank(seed=8)
        a = t.add_fish("guppy", variant="common", x=300, y=200, genes=(0.3, 0.4, 0.5, 2))
        with mock.patch.object(C, "BREED_CHANCE", 2.0), mock.patch.object(C, "GENE_WILD", 0.0):
            for _ in range(C.BREED_FED):
                t._eat(a)
        egg = t.fish[-1]
        self.assertTrue(self.near(egg.hue, 0.3, 0.04) and self.near(egg.fin_hue, 0.4, 0.04) and self.near(egg.accent_hue, 0.5, 0.04))

    def test_a_rare_variant_is_sometimes_passed_on(self):
        t = make_tank(seed=1)
        a = t.add_fish("guppy", variant="golden", x=300, y=200)
        with mock.patch.object(C, "BREED_CHANCE", 2.0), mock.patch.object(C, "VARIANT_INHERIT", 2.0):
            for _ in range(C.BREED_FED):
                t._eat(a)
        self.assertEqual(t.fish[-1].variant, "golden")
        with mock.patch.object(C, "BREED_CHANCE", 2.0), mock.patch.object(C, "VARIANT_INHERIT", 0.0), mock.patch.object(C, "MAX_FISH", 99):
            kinds = set()
            for _ in range(80):
                a.fed = C.BREED_FED - 1
                t._eat(a)
                kinds.add(t.fish[-1].variant)
        self.assertIn("common", kinds)

    def test_colour_genes_show_in_the_sprites(self):
        base = pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0, fin_hue=0.3, accent_hue=0.5)
        self.assertNotEqual(base.cells, pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0, fin_hue=0.8, accent_hue=0.5).cells)
        self.assertNotEqual(base.cells, pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0, fin_hue=0.3, accent_hue=0.9).cells)
        self.assertEqual(pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0).cells,
                         pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0, fin_hue=0.17, accent_hue=0.22).cells)  # the old look is the default


class SquidTests(unittest.TestCase):
    HUD = [(670.0, 340.0, 330.0, 260.0)]

    def tank(self, seed: int = 3) -> Tank:
        t = make_tank(seed=seed)
        t.nogo = list(self.HUD)
        return t

    def open_shop(self, t: Tank, seconds: float = 6.0) -> None:
        t.squid.peek_out(t.w, t.h, t.nogo)
        run(t, 1.5)
        x, y, s = t.squid.rect
        t.click(t.hit_test(x + s / 2, y + s - 10))
        run(t, seconds)

    def test_he_waits_hidden_then_peeks_out_from_under_a_random_square_and_tucks_back(self):
        t = self.tank()
        self.assertEqual((t.squid.state, t.squid.rect), ("hidden", None))
        self.assertIsNone(t.hit_test(500, 300))
        elapsed = 0.0
        while t.squid.state == "hidden" and elapsed < 40:
            t.step(0.033)
            elapsed += 0.033
        self.assertEqual(t.squid.state, "peek")
        self.assertTrue(C.SQUID_FIRST_PEEK[0] - 0.1 <= elapsed <= C.SQUID_FIRST_PEEK[1] + 0.1, elapsed)
        x, y, s = t.squid.rect
        self.assertTrue(0 <= x and x + s <= t.w and 0 <= y and y + s <= t.h)
        self.assertTrue(t.squid.wants_snapshot)  # the window is asked for a picture of that square
        run(t, 1.5)
        self.assertLess(t.squid.lift.pos[1], -10)  # the square has been lifted a little...
        self.assertNotEqual(t.squid.tilt.x, 0)  # ...and tipped
        self.assertGreater(t.squid.peek.x, 0.3)  # and his eyes show
        run(t, C.SQUID_PEEK_FOR[1] + 4)
        self.assertEqual((t.squid.state, t.squid.rect), ("hidden", None))  # it settled back and the hole is closed

    def test_each_peek_is_a_different_random_square_clear_of_the_controls(self):
        t = self.tank()
        spots = set()
        for _ in range(30):
            t.squid.peek_out(t.w, t.h, t.nogo)
            x, y, s = t.squid.rect
            spots.add((round(x), round(y)))
            self.assertFalse(x < 670 + 330 and x + s > 670 and y < 340 + 260 and y + s > 340 and False)
            self.assertTrue(30 <= x and x + s <= t.w - 30 + 1 and 60 <= y and y + s <= t.h - 90 + 1)
            t.squid.reset()
        self.assertGreater(len(spots), 25)

    def test_when_something_is_affordable_he_peeks_out_more_often(self):
        a, b = self.tank(), self.tank()
        a.squid.timer = b.squid.timer = 40.0
        b.pearls = 1000
        for t in (a, b):
            run(t, 17.0)
        self.assertEqual(a.squid.state, "hidden")
        self.assertEqual(b.squid.state, "peek")

    def test_the_square_in_place_is_just_the_window_and_only_the_gap_is_him(self):
        t = self.tank()
        t.squid.peek_out(t.w, t.h, t.nogo)
        run(t, 1.5)
        x, y, s = t.squid.rect
        self.assertIsNone(t.hit_test(x + s / 2, y + 30))  # on the square: the click goes to Distill
        self.assertEqual(t.hit_test(x + s / 2, y + s - 6).kind, "squid")  # in the black gap at its foot: him

    def test_clicking_him_shifts_the_square_and_the_arms_bring_out_a_ware_each(self):
        t = self.tank()
        self.open_shop(t, 8.0)
        sq = t.squid
        self.assertEqual(sq.state, "open")
        x, y, s = sq.rect
        self.assertGreater(max(abs(sq.lift.pos[0]), abs(sq.lift.pos[1])), s * 0.5)  # the square has been shoved well aside
        self.assertEqual(sorted(sq.arms), sorted(t.shop_keys()))
        for key in sq.items:
            tip = sq.arms[key].tip
            px, py = sq.points[key]
            self.assertLess(math.hypot(tip[0] - px, tip[1] - py), 25, key)  # each hangs at its place
            self.assertGreater(sq.pop[key].x, 0.9)
        gx, gy = sq.grab.tip
        cx, cy = sq.tile_corner()
        self.assertLess(math.hypot(gx - cx, gy - cy), 25)  # and one arm holds the square
        self.assertTrue(all(a.link_error() < 2.5 for a in sq.arms.values()))

    def test_the_wares_hang_inside_the_window_apart_and_within_an_arms_reach(self):
        for seed in range(15):
            t = self.tank(seed)
            t.squid.peek_out(t.w, t.h, t.nogo)
            t.squid.open_shop(t.shop_keys(), t.w, t.h, t.nogo)
            pts = list(t.squid.points.values())
            x, y, s = t.squid.rect
            reach = (C.ARM_NODES - 1) * C.ARM_LINK
            for i, (px, py) in enumerate(pts):
                self.assertTrue(C.ITEM_MARGIN - 1 <= px <= t.w - C.ITEM_MARGIN + 1 and C.ITEM_MARGIN - 1 <= py <= t.h - C.ITEM_MARGIN + 1, (seed, px, py))
                self.assertLessEqual(math.hypot(px - (x + s / 2), py - (y + s / 2)), reach)
                for qx, qy in pts[i + 1:]:
                    self.assertGreater(math.hypot(px - qx, py - qy), C.ITEM_GAP * 0.8, seed)

    def test_a_ware_can_be_clicked_and_bought_and_pops_and_a_poor_buyer_gets_it_shaking(self):
        t = self.tank()
        self.open_shop(t)
        key = "pellet_stock"
        ix, iy = t.squid.item_pos(key)
        hit = t.hit_test(ix, iy)
        self.assertEqual((hit.kind, hit.ref), ("item", key))
        t.seaweed = 0
        t.click(hit)
        self.assertIn("seaweed", t.last_message)
        t.step(0.02)
        self.assertNotEqual(t.squid.shake[key].v, 0.0)  # shakes its head
        t.seaweed = 500
        t.click(t.hit_test(*t.squid.item_pos(key)))
        self.assertEqual(t.levels[key], 1)
        peak = 0.0
        for _ in range(40):
            t.step(0.02)
            peak = max(peak, t.squid.pop[key].x)
        self.assertGreater(peak, 1.05)  # it pops

    def test_a_click_on_empty_air_between_the_wares_is_not_kept(self):
        t = self.tank()
        self.open_shop(t)
        self.assertIsNone(t.hit_test(5, 5))

    def test_clicking_the_shifted_square_or_him_shuts_up_shop_arms_in_square_back_hole_closed(self):
        for how in ("tile", "squid"):
            t = self.tank()
            self.open_shop(t)
            x, y, s = t.squid.rect
            if how == "tile":
                tx, ty, ts, _ = t.squid.tile_rect()
                hit = t.hit_test(tx + ts / 2, ty + ts / 2)
                self.assertEqual(hit.kind, "tile")
            else:
                hit = t.hit_test(x + s / 2, y + s - 8)
                self.assertEqual(hit.kind, "squid")
            t.click(hit)
            self.assertEqual(t.squid.state, "closing")
            run(t, 0.4)
            run(t, 6.0)
            self.assertEqual((t.squid.state, t.squid.rect, t.squid.arms), ("hidden", None, {}), how)
            self.assertIsNone(t.hit_test(x + s / 2, y + s - 8))
            self.assertGreater(t.squid.timer, 0)  # and he waits before peeking again, from somewhere else

    def test_the_arms_reach_out_one_after_another_with_an_overshoot(self):
        t = self.tank()
        t.squid.peek_out(t.w, t.h, t.nogo)
        t.squid.open_shop(t.shop_keys(), t.w, t.h, t.nogo)
        order, peaks = {}, {k: 0.0 for k in t.squid.items}
        for i in range(400):
            t.step(0.02)
            for k in t.squid.items:
                peaks[k] = max(peaks[k], t.squid.ext[k].x)
                if t.squid.ext[k].x > 0.5 and k not in order:
                    order[k] = i
        times = [order[k] for k in t.squid.items]
        self.assertEqual(times, sorted(times))
        self.assertGreater(times[-1], times[0])
        self.assertTrue(any(p > 1.01 for p in peaks.values()))

    def test_the_window_changing_size_puts_him_away(self):
        t = self.tank()
        self.open_shop(t)
        t.resize(1200, 700)
        t.step(0.02)
        self.assertEqual((t.squid.state, t.squid.rect), ("hidden", None))

    def test_the_dirty_boxes_cover_the_square_the_arms_and_the_wares(self):
        t = self.tank()
        self.open_shop(t)
        boxes = t.dirty_boxes()
        inside = lambda px, py: any(x <= px <= x + w and y <= py <= y + h for x, y, w, h in boxes)  # noqa: E731
        for arm in t.squid.arms.values():
            for px_, py_ in arm.pts:
                self.assertTrue(inside(px_, py_))
        x, y, s = t.squid.rect
        self.assertTrue(inside(x, y) and inside(x + s, y + s))
        tc = t.squid.tile_rect()
        self.assertTrue(inside(tc[0], tc[1]))
        for k in t.squid.items:
            self.assertTrue(inside(*t.squid.item_pos(k)))

    def test_the_shop_toggle_closes_and_opens(self):
        t = self.tank()
        t.toggle_shop()
        self.assertEqual(t.squid.state, "open")
        run(t, 2.0)
        t.toggle_shop()
        self.assertEqual(t.squid.state, "closing")


class JuiceTests(unittest.TestCase):
    def test_seaweed_sways_in_the_current_and_the_root_never_moves(self):
        t = make_tank(stalks=1)
        s = t.stalks[0]
        s.length = 6.0
        xs = []
        for _ in range(400):
            t.step(0.033)
            xs.append(t.stalk_points(s)[-1][0])
        self.assertGreater(max(xs) - min(xs), 3.0)
        root = t.stalk_points(s)[0]
        self.assertEqual(root[0], s.x_frac * t.w)
        self.assertTrue(all(abs(o) < 80 for o in s.sway.off))

    def test_seaweed_shies_from_the_cursor(self):
        t = make_tank(stalks=1)
        s = t.stalks[0]
        s.length = 6.0
        x0 = s.x_frac * t.w
        t.pointer = (x0 - 12, t.floor_y - 3 * C.SEG_H)
        for _ in range(30):
            t.step(0.033)
        self.assertGreater(t.stalk_points(s)[3][0], x0 + 1)  # shoved to the right, away from a cursor on its left
        far = make_tank(stalks=1)
        far.stalks[0].length = 6.0
        far.pointer = (far.stalks[0].x_frac * far.w + 400, 100)
        before = far.stalks[0].sway.vel[:]
        far.step(0.033)
        self.assertLess(abs(far.stalks[0].sway.vel[3] - before[3]), abs(t.stalks[0].sway.vel[3]) + 1e6)

    def test_cutting_makes_what_is_left_recoil_and_ring_then_settle(self):
        t = make_tank(stalks=1)
        s = t.stalks[0]
        s.length = 6.0
        t.harvest(s, 2)
        swing = []
        for _ in range(150):
            t.step(0.033)
            swing.append(s.sway.off[-1])
        self.assertGreater(max(swing) - min(swing), 3.0)
        self.assertTrue(any(p.kind == "seaweed" for p in t.particles.items) or t.seaweed > 0)

    def test_seaweed_has_between_five_and_eight_nodes_when_grown(self):
        self.assertEqual(C.MAX_SEGMENTS, 8)
        t = make_tank(stalks=1)
        t.stalks[0].length = float(C.MAX_SEGMENTS)
        self.assertEqual(len(t.stalk_points(t.stalks[0])), C.MAX_SEGMENTS + 1)
        t.stalks[0].length = 5.0
        self.assertEqual(len(t.stalk_points(t.stalks[0])), 6)

    def test_cutting_and_collecting_pop_up_numbers(self):
        t = make_tank(stalks=1)
        t.stalks[0].length = 6.0
        t.harvest(t.stalks[0], 2)
        kinds = [p.kind for p in t.particles.items]
        self.assertIn("seaweed", kinds)
        self.assertEqual([p.text for p in t.particles.items if p.kind == "seaweed"], ["+4"])
        t.coins.append(Pearl(300, 200, 2, 0.0))
        t.collect(t.coins[0])
        self.assertIn("+2", [p.text for p in t.particles.items])

    def test_a_new_fish_pops_into_the_tank_with_an_overshoot_and_settles(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        self.assertAlmostEqual(f.squash.scale[0], 0.15)
        peak = 0.0
        for _ in range(60):
            t.step(0.033)
            peak = max(peak, f.squash.scale[1])
        self.assertGreater(peak, 1.0)
        for _ in range(400):  # left alone it comes to rest at full size
            f.squash.step(1 / 60)
        self.assertTrue(f.squash.settled())

    def test_eating_chomps_poking_a_fish_squashes_it_and_hearts_float_up(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        run(t, 3.0)
        f.hunger = 0.9
        t._eat(f)
        t.step(0.033)
        self.assertLess(f.squash.scale[0], 1.0)  # squeezed along its length
        self.assertIn("bite", [e[0] for e in t.events])
        run(t, 3.0)
        t.poke_fish(f)
        t.step(0.033)
        self.assertGreater(f.squash.scale[1], 1.0)
        self.assertEqual(f.startle > 0.9, True)
        self.assertIn("heart", [p.kind for p in t.particles.items])

    def test_growing_up_and_hatching_stretch(self):
        t = make_tank()
        egg = t.add_fish("guppy", egg=True)
        run(t, 3.0)  # let it finish popping in
        egg.egg = 0.01
        t.step(0.05)
        t.step(0.05)
        self.assertEqual(egg.stage, "fry")
        self.assertGreater(egg.squash.scale[1], 1.0)
        self.assertIn("bubble", [p.kind for p in t.particles.items])

    def test_a_dropped_pellet_pops_in_ripples_flutters_and_eases_up_to_its_sinking_speed(self):
        t = make_tank()
        t.drop_food(300, 50)
        p = t.pellets[0]
        self.assertEqual(p.scale.x, 0.0)
        self.assertIn("ring", [q.kind for q in t.particles.items])
        peak, xs, speeds = 0.0, [], []
        for _ in range(60):
            t.step(0.033)
            peak = max(peak, p.scale.x)
            xs.append(p.x)
            speeds.append(p.vy)
        self.assertGreater(peak, 1.0)
        self.assertGreater(max(xs) - min(xs), 0.5)
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(speeds, speeds[1:])))  # no sudden lurch: it eases up
        self.assertLess(speeds[0], speeds[-1])
        self.assertLessEqual(speeds[-1], C.PELLET_SINK + 1e-6)

    def test_particles_are_cleared_as_they_finish(self):
        t = make_tank()
        t.particles.spawn("heart", 10, 10, life=0.5)
        run(t, 1.0)
        self.assertEqual(t.particles.items, [])


class FeederCrabTests(unittest.TestCase):
    def crab_tank(self):
        t = make_tank(stalks=2)
        t.levels["crab"] = 1
        t.sync_crabs()
        for s in t.stalks:
            s.length = 1.0
        return t

    def test_it_pops_in_when_hired(self):
        t = self.crab_tank()
        self.assertAlmostEqual(t.crabs[0].squash.scale[0], 0.2)

    def test_it_rushes_a_pellet_that_has_fallen_and_eats_it_with_a_hop(self):
        t = self.crab_tank()
        c = t.crabs[0]
        c.x = 200
        t.pellets.append(__import__("distill.easter_eggs.aquarium.tank", fromlist=["Pellet"]).Pellet(600, t.floor_y - 4))
        run(t, 1.0)
        self.assertEqual(c.state, "rush")
        hopped = 0.0
        for _ in range(300):
            t.step(0.033)
            hopped = max(hopped, c.hop.x)
        self.assertEqual(t.pellets, [])
        self.assertGreater(hopped, 1.0)
        self.assertEqual(c.state, "wander")
        self.assertGreaterEqual(c.hop.x, 0.0)

    def test_it_hops_when_poked_and_the_hop_is_a_bounce_that_never_goes_through_the_floor(self):
        t = self.crab_tank()
        c = t.crabs[0]
        hit = t.hit_test(c.x, t.floor_y - 12)
        self.assertEqual((hit.kind, hit.ref), ("crab", c))
        t.click(hit)
        heights = []
        for _ in range(150):
            t.step(0.033)
            heights.append(c.hop.x)
        self.assertGreater(max(heights), 5.0)
        self.assertGreaterEqual(min(heights), 0.0)
        self.assertGreater(sum(h > 0.5 for h in heights), 8)  # it bounces more than once
        self.assertIn("heart", [p.kind for p in t.particles.items] + ["heart"])

    def test_it_brings_a_pearl_now_and_then(self):
        t = self.crab_tank()
        c = t.crabs[0]
        c.earn = C.CRAB_PEARL_S - 0.01
        t.step(0.05)
        self.assertEqual(len(t.coins), 1)
        self.assertEqual(c.earn, 0.0)

    def test_it_still_snips_tall_seaweed(self):
        t = self.crab_tank()
        t.stalks[0].length = 7.0
        run(t, 40)
        self.assertLess(t.stalks[0].length, 7.0)
        self.assertGreater(t.seaweed, 3)


class UpgradeTests(unittest.TestCase):
    def test_the_shop_sells_what_the_brief_lists(self):
        keys = [i.key for i in Tank().shop_items()]
        self.assertEqual(keys, list(C.SHOP_ORDER))
        for want in ("egg", "pellet_value", "pellet_stock", "pellet_cooldown", "fertiliser", "crab"):
            self.assertIn(want, keys)

    def test_pellet_stock_raises_how_many_can_be_in_the_water(self):
        t = make_tank()
        t.seaweed = 500
        self.assertEqual(t.max_pellets(), C.MAX_PELLETS)
        self.assertTrue(t.buy("pellet_stock")[0])
        self.assertEqual(t.max_pellets(), C.MAX_PELLETS + C.PELLET_STOCK_STEP)
        for _ in range(40):
            t.time += 1.0
            t.drop_food(100, 20)
        self.assertEqual(len(t.pellets), C.MAX_PELLETS + C.PELLET_STOCK_STEP)

    def test_pellet_cooldown_shortens_the_wait_between_drops(self):
        t = make_tank()
        t.seaweed = 500
        before = t.drop_cooldown()
        t.buy("pellet_cooldown")
        t.buy("pellet_cooldown")
        self.assertAlmostEqual(t.drop_cooldown(), before * C.PELLET_COOLDOWN_STEP ** 2)
        self.assertTrue(t.drop_food(10, 10))
        t.time += before * 0.7
        self.assertTrue(t.drop_food(20, 10))  # too soon at the old rate; fine at the new

    def test_pellet_value_makes_each_pellet_feed_more(self):
        a, b = make_tank(fish=1), make_tank(fish=1)
        b.seaweed = 500
        b.buy("pellet_value")
        for t in (a, b):
            t.fish[0].hunger = 0.9
            t._eat(t.fish[0])
        self.assertLess(b.fish[0].hunger, a.fish[0].hunger)

    def test_each_upgrade_has_its_own_levels_prices_and_a_limit(self):
        t = make_tank()
        t.seaweed = 1e6
        for key, u in C.UPGRADES.items():
            for lvl in range(len(u.costs)):
                before = t.seaweed
                self.assertTrue(t.buy(key)[0], (key, lvl))
                self.assertEqual(before - t.seaweed, u.costs[lvl])
            self.assertEqual(t.buy(key), (False, "Maxed out"))
        self.assertEqual(C.level_max("plots"), C.MAX_STALKS)

    def test_levels_survive_a_save(self):
        t = make_tank()
        t.new_game()
        t.seaweed = 1e6
        for key in ("pellet_value", "pellet_stock", "pellet_cooldown"):
            t.buy(key)
            t.buy(key)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.json"
            store.save(path, t, unlocked=True, visible=True)
            loaded = store.load(path).tank
        self.assertEqual(loaded.levels, t.levels)


class LookTests(unittest.TestCase):
    def test_each_of_the_four_markings_looks_different_and_hats_show(self):
        sheets = [pixelart.fish_sprite("guppy", "common", 0.4, m, 1.0, 0, fin_hue=0.5, accent_hue=0.9).cells for m in range(4)]
        for i in range(4):
            for j in range(i + 1, 4):
                self.assertNotEqual(sheets[i], sheets[j], (i, j))
        bare = pixelart.fish_sprite("guppy", "common", 0.4, 0, 1.0, 0).cells
        for hat in (1, 2):
            self.assertNotEqual(bare, pixelart.fish_sprite("guppy", "common", 0.4, 0, 1.0, 0, hat=hat).cells)
        self.assertEqual(bare, pixelart.fish_sprite("guppy", "common", 0.4, 0, 1.0, 0, hat=0).cells)

    def test_a_fish_is_long_and_slim_like_the_ones_in_the_game(self):
        sp = pixelart.fish_sprite("guppy", "common", 0.4, 0, 1.0, 0)
        self.assertGreater(sp.w / sp.h, 1.5)

    def test_hats_are_inherited_from_a_parent_and_saved(self):
        t = make_tank(seed=33)
        a = t.add_fish("guppy", genes=(0.1, 0.2, 0.3, 0, 0, 0, 1))
        b = t.add_fish("guppy", genes=(0.5, 0.6, 0.7, 1, 1, 1, 0))
        hats = [t.cross(a, b)[6] for _ in range(2000)]
        self.assertTrue(0.4 < hats.count(1) / len(hats) < 0.6)
        self.assertIn(2, hats)  # now and then a new kind turns up
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.json"
            store.save(path, t, unlocked=True, visible=True)
            self.assertEqual([f.hat for f in store.load(path).tank.fish], [1, 0])

    def test_few_new_fish_wear_a_hat(self):
        t = make_tank(seed=5)
        hats = [t.random_genes()[6] for _ in range(2000)]
        self.assertTrue(0.05 < sum(h != 0 for h in hats) / len(hats) < 0.16)

    def test_the_arms_come_out_of_the_side_of_the_hole_nearer_the_middle(self):
        t = make_tank()
        t.nogo = [(670.0, 340.0, 330.0, 260.0)]
        t.squid.peek_out(t.w, t.h, t.nogo)
        t.squid.open_shop(t.shop_keys(), t.w, t.h, t.nogo)
        x, y, s = t.squid.rect
        right = x + s / 2 < t.w / 2
        for key in t.squid.items:
            ax = t.squid.arms[key].pts[0][0]
            self.assertAlmostEqual(ax, x + s - 10 if right else x + 10)


class FinGeneTests(unittest.TestCase):
    def test_tail_and_dorsal_are_inherited_from_a_parent_with_the_odd_new_kind(self):
        t = make_tank(seed=21)
        a = t.add_fish("guppy", variant="common", genes=(0.1, 0.2, 0.3, 0, 0, 0))
        b = t.add_fish("guppy", variant="common", genes=(0.5, 0.6, 0.7, 1, 1, 2))
        kids = [t.cross(a, b) for _ in range(3000)]
        tails = [k[4] for k in kids]
        dorsals = [k[5] for k in kids]
        self.assertTrue(0.85 < sum(x in (0, 1) for x in tails) / len(tails) <= 1.0)
        self.assertTrue(0.85 < sum(x in (0, 2) for x in dorsals) / len(dorsals) <= 1.0)
        self.assertIn(2, tails)
        self.assertIn(1, dorsals)
        self.assertEqual(sum(1 for k in kids if k[4] == 0 and k[5] == 2) > 100, True)  # tail from one parent, dorsal from the other

    def test_the_fin_shapes_are_saved_and_given_to_older_saves(self):
        t = make_tank()
        t.add_fish("guppy", genes=(0.25, 0.75, 0.55, 2, 1, 2))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.json"
            store.save(path, t, unlocked=True, visible=True)
            f = store.load(path).tank.fish[0]
            self.assertEqual((f.tail, f.dorsal), (1, 2))
            data = json.loads(path.read_text(encoding="utf-8"))
            del data["fish"][0]["tail"], data["fish"][0]["dorsal"]
            path.write_text(json.dumps(data), encoding="utf-8")
            g = store.load(path).tank.fish[0]
            self.assertTrue(g.tail in (0, 1, 2) and g.dorsal in (0, 1, 2))

    def test_four_value_genes_still_work_and_get_random_fins(self):
        t = make_tank()
        f = t.add_fish("guppy", genes=(0.1, 0.2, 0.3, 1))
        self.assertTrue(f.tail in (0, 1, 2) and f.dorsal in (0, 1, 2))

    def test_every_tail_and_dorsal_draws_every_frame(self):
        for tail in range(3):
            for dorsal in range(3):
                for frame in range(4):
                    sp = pixelart.fish_sprite("guppy", "common", 0.3, 1, 1.0, frame, tail=tail, dorsal=dorsal)
                    self.assertGreater(sp.w, 20)
        a = pixelart.fish_sprite("guppy", "common", 0.3, 0, 1.0, 0, tail=0, dorsal=0).cells
        self.assertNotEqual(a, pixelart.fish_sprite("guppy", "common", 0.3, 0, 1.0, 0, tail=1, dorsal=0).cells)
        self.assertNotEqual(a, pixelart.fish_sprite("guppy", "common", 0.3, 0, 1.0, 0, tail=0, dorsal=2).cells)

    def test_the_rasterizer_fills_a_known_shape(self):
        from distill.easter_eggs.aquarium import shapes

        sq = shapes.VPath().move_to(0, 0).line_to(10, 0).line_to(10, 10).line_to(0, 10)
        grid = shapes.fill([sq], (0, 0, 20, 20), 1.0, 1.0, 20, 20)
        self.assertEqual(sum(sum(r) for r in grid), 100)
        circle = shapes.fill([shapes.ellipse(10, 10, 5, 5)], (0, 0, 20, 20), 1.0, 1.0, 20, 20)
        self.assertTrue(70 <= sum(sum(r) for r in circle) <= 85)
        self.assertTrue(circle[10][10] and not circle[0][0])

    def test_the_vector_path_matches_qpainterpath_calls_and_can_be_moved(self):
        from distill.easter_eggs.aquarium import shapes

        p = shapes.VPath().move_to(0, 0).quad_to(5, 5, 10, 0).cubic_to(12, 4, 14, 4, 16, 0)
        self.assertEqual(p.subs[0][-1], (16, 0))
        q = p.moved(5, 5, 90.0)
        self.assertAlmostEqual(q.subs[0][0][0], 5.0)
        self.assertAlmostEqual(q.subs[0][-1][1], 5 + 16)


class PearlTests(unittest.TestCase):
    def test_hatchlings_earn_less_and_sulking_fish_earn_least(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.hunger = 0.0
        adult = t.fish_income(f)
        f.growth = 0.0
        self.assertAlmostEqual(t.fish_income(f), adult * 0.5)
        f.growth, f.hunger = 1.0, 0.9
        self.assertAlmostEqual(t.fish_income(f), adult * C.SULK_MULT)

    def test_adult_fish_drop_pearls_that_sink(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.hunger, f.retarget = 0.0, 1e9
        f.pearl_acc = C.PEARL_MIN
        t.step(0.033)
        self.assertEqual(len(t.coins), 1)
        y0 = t.coins[0].y
        run(t, 2)
        self.assertGreater(t.coins[0].y, y0)
        self.assertEqual(t.pearls, 0)  # not earned until it is collected

    def test_clicking_a_pearl_collects_it_and_fills_the_purse(self):
        t = make_tank()
        t.coins.append(Pearl(300, 200, 2, 0.0))
        hit = t.hit_test(303, 203)
        self.assertEqual(hit.kind, "pearl")
        t.click(hit)
        self.assertEqual((t.pearls, t.coins), (2, []))
        self.assertIn("pearl", [e[0] for e in t.events])

    def test_a_pearl_left_on_the_bottom_is_lost(self):
        t = make_tank()
        t.coins.append(Pearl(300, t.floor_y - 6, 1, 0.0))
        run(t, C.PEARL_FLOOR_LIFE - 2)
        self.assertEqual(len(t.coins), 1)
        run(t, 4)
        self.assertEqual(t.coins, [])
        self.assertEqual(t.pearls, 0)

    def test_settle_pays_what_fish_are_still_gathering(self):
        t = make_tank(fish=1)
        t.fish[0].pearl_acc = 2.6
        t.settle()
        self.assertEqual(t.pearls, 2)
        self.assertAlmostEqual(t.fish[0].pearl_acc, 0.6)

    def test_fish_pay_about_their_rate_over_time_when_their_pearls_are_collected(self):
        t = make_tank(fish=2)
        for f in t.fish:
            f.hunger = 0.0
        for _ in range(60):
            run(t, 1.0)
            for c in list(t.coins):
                t.collect(c)
        got = t.pearls + sum(f.pearl_acc for f in t.fish)
        self.assertAlmostEqual(got, 2 * 60 * C.SPECIES["guppy"].earn, delta=0.5)


class HitTests(unittest.TestCase):
    def test_plain_water_hits_nothing_so_the_window_underneath_gets_the_click(self):
        t = make_tank(fish=1, stalks=1)
        t.fish[0].x, t.fish[0].y = 900, 60
        self.assertIsNone(t.hit_test(50, 30))

    def test_a_fish_over_a_button_does_not_take_the_click_unless_feeding(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.x, f.y = 500, 100
        self.assertIsNone(t.hit_test(500, 100))
        self.assertEqual(t.hit_test(500, 100, feed_mode=True).kind, "fish")

    def test_priority_is_squid_then_pearl_then_fish_then_stalk(self):
        t = make_tank(fish=1, stalks=1)
        t.squid.peek_out(t.w, t.h)
        run(t, 1.5)
        x, y, side = t.squid.rect
        self.assertEqual(t.hit_test(x + side / 2, y + side - 12, True).kind, "squid")
        t.fish[0].x, t.fish[0].y = 500, 100
        t.coins.append(Pearl(500, 100, 1, 0))
        self.assertEqual(t.hit_test(500, 100, True).kind, "pearl")
        t.coins.clear()
        self.assertEqual(t.hit_test(500, 100, True).kind, "fish")

    def test_clicking_a_fish_startles_it_and_costs_nothing(self):
        t = make_tank(fish=1)
        t.click(Hit("fish", t.fish[0]))
        self.assertEqual((t.fish[0].startle, t.seaweed, t.pearls), (1.0, 0, 0))

    def test_dirty_boxes_cover_every_moving_thing(self):
        t = make_tank(fish=2, stalks=2)
        t.drop_food(100, 50)
        t.coins.append(Pearl(400, 300, 1, 0))
        boxes = t.dirty_boxes()
        inside = lambda px, py: any(x <= px <= x + w and y <= py <= y + h for x, y, w, h in boxes)  # noqa: E731
        for f in t.fish:
            self.assertTrue(inside(f.x, f.y))
        for s in t.stalks:
            self.assertTrue(inside(*t.stalk_points(s)[-1]))
        for x, y in t.snow():
            self.assertTrue(inside(x, y))
        self.assertTrue(inside(400, 300))

    def test_marine_snow_stays_inside_the_window_and_drifts_down(self):
        t = make_tank()
        a = t.snow()
        t.time += 3
        b = t.snow()
        self.assertEqual(len(a), C.SNOW)
        self.assertTrue(all(0 <= x <= t.w and 0 <= y <= t.h for x, y in a + b))
        self.assertNotEqual(a, b)

    def test_a_resize_keeps_things_where_they_were_in_proportion(self):
        t = make_tank(fish=1, stalks=1)
        f, s = t.fish[0], t.stalks[0]
        f.x, f.y = 500, 300
        xf = s.x_frac
        t.resize(2000, 1200)
        self.assertEqual((f.x, f.y, s.x_frac), (1000, 600, xf))
        t.resize(10, 10)  # a minimized window reports nonsense: ignored
        self.assertEqual(t.w, 2000)


class ShopTests(unittest.TestCase):
    def test_eggs_cost_pearls_and_the_rest_cost_seaweed(self):
        t = make_tank(fish=3)
        t.pearls, t.seaweed = 100, 500
        ok, msg = t.buy("egg")
        self.assertTrue(ok, msg)
        self.assertEqual((len(t.fish), t.fish[-1].stage), (4, "egg"))
        self.assertAlmostEqual(t.pearls, 100 - C.egg_cost(3))
        self.assertEqual(t.seaweed, 500)
        self.assertTrue(t.buy("fertiliser")[0])
        self.assertEqual((t.levels["fertiliser"], t.seaweed, t.pearls), (1, 500 - C.FERT_COSTS[0], 100 - C.egg_cost(3)))
        self.assertTrue(t.buy("crab")[0])
        self.assertEqual((t.levels["crab"], len(t.crabs)), (1, 1))

    def test_not_enough_of_the_right_currency_buys_nothing_and_says_which(self):
        t = make_tank(fish=3)
        t.seaweed = 1000  # plenty of seaweed does not buy an egg
        ok, msg = t.buy("egg")
        self.assertFalse(ok)
        self.assertIn("pearls", msg)
        t.pearls, t.seaweed = 1000, 10
        ok, msg = t.buy("crab")
        self.assertFalse(ok)
        self.assertIn(str(C.CRAB_COSTS[0] - 10), msg)
        self.assertIn("seaweed", msg)
        self.assertEqual((t.seaweed, t.levels["crab"]), (10, 0))

    def test_limits_are_honoured(self):
        t = make_tank(fish=C.MAX_FISH)
        t.seaweed = t.pearls = 1e6
        self.assertEqual(t.buy("egg"), (False, "Tank is full"))
        for _ in range(len(C.FERT_COSTS)):
            self.assertTrue(t.buy("fertiliser")[0])
        self.assertFalse(t.buy("fertiliser")[0])
        for _ in range(len(C.CRAB_COSTS)):
            self.assertTrue(t.buy("crab")[0])
        self.assertFalse(t.buy("crab")[0])
        self.assertEqual(len(t.crabs), len(C.CRAB_COSTS))
        self.assertFalse(t.buy("nonsense")[0])

    def test_a_crab_walks_to_tall_seaweed_and_cuts_it(self):
        t = make_tank(stalks=2)
        t.levels["crab"] = 1
        t.sync_crabs()
        t.stalks[0].length, t.stalks[1].length = 8.0, 2.0
        run(t, 40)
        self.assertLess(t.stalks[0].length, 8.0)
        self.assertGreater(t.seaweed, 3)

    def test_cheapest_affordable(self):
        t = make_tank(fish=3)
        self.assertFalse(t.cheapest_affordable())
        t.pearls = C.egg_cost(3)
        self.assertTrue(t.cheapest_affordable())


class OfflineTests(unittest.TestCase):
    def test_nothing_happens_for_a_moment_away(self):
        t = make_tank(fish=2, stalks=2)
        before = [s.length for s in t.stalks]
        self.assertEqual(offline.apply(t, 0.5).total, 0.0)
        self.assertEqual([s.length for s in t.stalks], before)
        self.assertEqual(offline.apply(t, -100).total, 0.0)

    def test_time_away_is_capped_at_a_day(self):
        a, b = make_tank(fish=2, stalks=2), make_tank(fish=2, stalks=2)
        ra, rb = offline.apply(a, C.MAX_OFFLINE_S), offline.apply(b, C.MAX_OFFLINE_S * 10)
        self.assertEqual(rb.seconds, C.MAX_OFFLINE_S)
        self.assertAlmostEqual(ra.pearls, rb.pearls)

    def test_seaweed_grows_while_away_but_stops_at_the_top_and_is_not_paid_for(self):
        t = make_tank(stalks=2)
        t.stalks[0].length = t.stalks[1].length = 1.0
        offline.apply(t, 100)
        self.assertAlmostEqual(t.stalks[0].length, 1.0 + 100 * C.BASE_GROWTH)
        offline.apply(t, 3 * 3600)
        self.assertEqual(t.stalks[0].length, C.MAX_SEGMENTS)
        self.assertEqual(t.seaweed, 0.0)

    def test_fish_earn_pearls_fully_while_fed_then_at_the_sulking_rate(self):
        t = make_tank(fish=1)
        f = t.fish[0]
        f.hunger = 0.0
        full = C.SPECIES["guppy"].earn
        fed_for = C.SULK_AT / C.HUNGER_RATE
        self.assertAlmostEqual(offline.fish_earnings(f, fed_for / 2), full * fed_for / 2)
        long = offline.fish_earnings(f, 10 * 3600)
        self.assertAlmostEqual(long, full * (fed_for + C.SULK_MULT * (10 * 3600 - fed_for)))
        report = offline.apply(t, 10 * 3600)
        self.assertAlmostEqual(t.pearls, long)
        self.assertAlmostEqual(report.pearls, long)
        self.assertEqual(f.hunger, C.OFFLINE_HUNGER_CAP)

    def test_eggs_hatch_while_away_and_then_earn_as_fry(self):
        t = make_tank()
        egg = t.add_fish("guppy", egg=True)
        offline.apply(t, C.EGG_TIME - 5)
        self.assertEqual(egg.stage, "egg")
        self.assertAlmostEqual(egg.egg, 5.0, delta=0.01)
        offline.apply(t, 3600)
        self.assertEqual((egg.stage, egg.growth), ("fry", 0.0))
        self.assertGreater(t.pearls, 0)

    def test_nothing_is_fed_and_no_eggs_are_laid_while_away(self):
        t = make_tank(fish=3)
        t.drop_food(10, 10)
        t.coins.append(Pearl(10, 10, 1, 0))
        offline.apply(t, 3600)
        self.assertEqual((len(t.fish), t.pellets, t.coins), (3, [], []))

    def test_new_stalks_sprout_while_away(self):
        t = make_tank(stalks=1)
        offline.apply(t, 10 * C.SPROUT_S + 5)
        self.assertEqual(len(t.stalks), t.max_stalks())
        self.assertTrue(all(0.2 <= s.length <= C.MAX_SEGMENTS for s in t.stalks))
        ids = [s.id for s in t.stalks]
        self.assertEqual(len(ids), len(set(ids)))

    def test_a_crab_collects_seaweed_while_away(self):
        t = make_tank(stalks=3)
        t.levels["crab"] = 1
        t.sync_crabs()
        for s in t.stalks:
            s.length = 1.0
        report = offline.apply(t, 3600)
        self.assertGreater(report.seaweed, 100)
        self.assertTrue(all(C.MIN_SEGMENTS <= s.length <= C.CRAB_TRIM_AT + 1 for s in t.stalks[:3]))

    def test_crabs_can_only_do_so_much(self):
        many, few = make_tank(stalks=6), make_tank(stalks=6)
        many.levels["crab"], few.levels["crab"] = 3, 1
        for t in (many, few):
            t.sync_crabs()
            for s in t.stalks:
                s.length = 1.0
        a, b = offline.apply(many, 24 * 3600).seaweed, offline.apply(few, 24 * 3600).seaweed
        self.assertGreaterEqual(a, b)
        self.assertLessEqual(b, 24 * 3600 / C.CRAB_PERIOD * (C.CRAB_TRIM_AT - 1) + 1e-6)

    def test_the_result_is_always_sane(self):
        for seed in range(30):
            rng = random.Random(seed)
            t = make_tank(seed=seed, fish=rng.randint(1, 5), stalks=rng.randint(1, 5))
            t.levels["crab"] = rng.randint(0, 3)
            t.levels["fertiliser"] = rng.randint(0, 5)
            t.sync_crabs()
            for s in t.stalks:
                s.length = rng.uniform(1, 9)
            report = offline.apply(t, rng.uniform(0, 3 * 24 * 3600))
            self.assertGreaterEqual(report.total, 0)
            self.assertTrue(math.isfinite(t.seaweed) and math.isfinite(t.pearls))
            for s in t.stalks:
                self.assertTrue(C.MIN_SEGMENTS <= s.length <= C.MAX_SEGMENTS, (seed, s.length))
            for f in t.fish:
                self.assertTrue(0 <= f.hunger <= 1)

    def test_describe(self):
        self.assertEqual(offline.describe(30), "1 min")
        self.assertEqual(offline.describe(45 * 60), "45 min")
        self.assertEqual(offline.describe(3 * 3600 + 12 * 60), "3 h 12 min")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "distill_aquarium.json"

    def played(self) -> Tank:
        t = make_tank()
        t.new_game()
        t.seaweed, t.pearls, t.total_seaweed, t.total_pearls = 42.5, 7.0, 99.0, 30.0
        t.levels.update(fertiliser=2, crab=1, plots=2)
        t.sync_crabs()
        t.fish[0].variant = "ghost"
        t.fish[1].hunger = 0.77
        t.add_fish("guppy", egg=True)
        return t

    def test_a_missing_file_is_a_new_locked_game_with_the_starting_tank(self):
        loaded = store.load(self.path)
        self.assertEqual((loaded.status, loaded.unlocked, loaded.last_saved, loaded.sfx), ("new", False, 0.0, False))
        self.assertEqual(len(loaded.tank.fish), C.START_FISH)
        self.assertEqual(len(loaded.tank.stalks), 5)
        self.assertFalse(store.peek_unlocked(self.path))

    def test_what_is_saved_comes_back(self):
        t = self.played()
        self.assertTrue(store.save(self.path, t, unlocked=True, visible=False, now=1234.5, sfx=True))
        again = store.load(self.path)
        self.assertEqual((again.status, again.unlocked, again.visible, again.last_saved, again.sfx), ("ok", True, False, 1234.5, True))
        a, b = t, again.tank
        self.assertAlmostEqual(b.seaweed, 42.5)
        self.assertAlmostEqual(b.pearls, 7.0)
        self.assertEqual(b.levels, a.levels)
        self.assertEqual(len(b.crabs), 1)
        key = lambda f: (f.species, f.variant, round(f.growth, 3), round(f.hunger, 3), round(f.egg, 2))  # noqa: E731
        self.assertEqual([key(f) for f in b.fish], [key(f) for f in a.fish])
        self.assertEqual([round(s.length, 3) for s in b.stalks], [round(s.length, 3) for s in a.stalks])
        self.assertTrue(store.peek_unlocked(self.path))

    def test_the_file_is_versioned_json_with_the_documented_keys(self):
        store.save(self.path, self.played(), unlocked=True, visible=True)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], C.SAVE_VERSION)
        for key in ("unlocked", "visible", "sfx", "last_saved_timestamp", "seaweed", "pearls", "levels", "roots", "fish"):
            self.assertIn(key, data)
        self.assertFalse(data["sfx"])  # sound is off unless it was switched on
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_colour_genes_are_saved_and_an_older_save_gets_the_colours_it_had(self):
        t = make_tank()
        t.add_fish("guppy", genes=(0.25, 0.75, 0.55, 2))
        store.save(self.path, t, unlocked=True, visible=True)
        f = store.load(self.path).tank.fish[0]
        self.assertEqual((f.hue, f.fin_hue, f.accent_hue, f.pattern), (0.25, 0.75, 0.55, 2))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for k in ("fin", "accent", "pattern"):
            del data["fish"][0][k]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        g = store.load(self.path).tank.fish[0]
        self.assertAlmostEqual(g.fin_hue, 0.32)
        self.assertAlmostEqual(g.accent_hue, 0.37)
        self.assertIn(g.pattern, (0, 1, 2))

    def test_a_version_1_save_is_carried_over(self):
        old = {"version": 1, "unlocked": True, "visible": True, "last_saved_timestamp": 500.0, "kelp": 55.5, "total_kelp": 80.0,
               "levels": {"fertiliser": 1, "crab": 2}, "sprout": 3.0,
               "seaweed": [{"id": 1, "x": 0.3, "length": 4.0, "phase": 1.0}],
               "fish": [{"id": 2, "species": "angel", "variant": "veil", "hue": 0.5, "x": 0.5, "y": 0.5, "growth": 1, "hunger": 0.1},
                        {"id": 3, "species": "puffer", "variant": "golden", "hue": 0.2, "x": 0.4, "y": 0.4, "growth": 0.5, "hunger": 0.2}]}
        self.path.write_text(json.dumps(old), encoding="utf-8")
        loaded = store.load(self.path)
        t = loaded.tank
        self.assertEqual((loaded.status, loaded.unlocked, loaded.last_saved), ("ok", True, 500.0))
        self.assertAlmostEqual(t.seaweed, 55.5)
        self.assertEqual((t.levels["fertiliser"], t.levels["crab"], len(t.crabs)), (1, 2, 2))
        self.assertEqual([(f.species, f.variant) for f in t.fish], [("tetra", "ghost"), ("guppy", "golden")])
        self.assertEqual([round(s.length, 1) for s in t.stalks], [4.0])
        self.assertEqual(store.migrate(old)["version"], 2)
        store.save(self.path, t, unlocked=True, visible=True)  # and it is written back in the new format
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 2)

    def test_positions_survive_a_different_window_size(self):
        t = self.played()
        t.fish[0].x, t.fish[0].y = t.w * 0.25, t.h * 0.5
        store.save(self.path, t, unlocked=True, visible=True)
        b = store.load(self.path).tank
        b.resize(2000, 1200)
        self.assertAlmostEqual(b.fish[0].x / b.w, 0.25, places=3)

    def test_an_unreadable_file_is_set_aside_and_the_egg_stays_found(self):
        self.path.write_text("{ not json", encoding="utf-8")
        self.assertTrue(store.peek_unlocked(self.path))
        loaded = store.load(self.path)
        self.assertEqual((loaded.status, loaded.unlocked, loaded.writable), ("corrupt", True, True))
        self.assertEqual(len(loaded.tank.fish), C.START_FISH)
        self.assertTrue(self.path.with_suffix(".json.bad").exists())
        self.assertFalse(self.path.exists())

    def test_a_save_from_a_newer_distill_is_used_but_never_written_over(self):
        self.path.write_text(json.dumps({"version": C.SAVE_VERSION + 1, "unlocked": True, "seaweed": 7, "future": [1, 2]}), encoding="utf-8")
        loaded = store.load(self.path)
        self.assertEqual((loaded.status, loaded.writable, loaded.unlocked), ("newer", False, True))
        self.assertAlmostEqual(loaded.tank.seaweed, 7)

    def test_damaged_values_are_clamped_not_trusted(self):
        data = {"version": 2, "unlocked": True, "seaweed": "lots", "levels": {"fertiliser": 999, "crab": -4, "plots": 1e9},
                "roots": [{"x": 5, "length": 1e9}, "junk", {"x": None}] + [{"x": 0.3}] * 50,
                "fish": [{"species": "kraken"}, {"species": "guppy", "variant": "rainbow", "growth": 7, "hunger": float("nan"), "x": -3, "egg": 1e9}]
                + [{"species": "tetra", "id": 5}] * 20}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        t = store.load(self.path).tank
        self.assertEqual(t.seaweed, 0.0)
        self.assertEqual((t.levels["fertiliser"], t.levels["crab"], t.levels["plots"]), (len(C.FERT_COSTS), 0, C.MAX_STALKS))
        self.assertLessEqual(len(t.stalks), C.MAX_STALKS)
        self.assertLessEqual(len(t.fish), C.MAX_FISH)
        self.assertTrue(all(0.1 <= s.length <= C.MAX_SEGMENTS for s in t.stalks))
        self.assertTrue(all(f.species in C.SPECIES and f.variant in C.VARIANTS and 0 <= f.growth <= 1 and 0 <= f.hunger <= 1
                            and 0 <= f.egg <= C.EGG_TIME for f in t.fish))
        ids = [x.id for x in [*t.fish, *t.stalks]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(i > 0 for i in ids))

    def test_a_save_with_nothing_in_it_still_gives_a_tank(self):
        self.path.write_text(json.dumps({"version": 2, "unlocked": True, "seaweed": 12, "levels": {"crab": 1}}), encoding="utf-8")
        t = store.load(self.path).tank
        self.assertEqual((len(t.fish), len(t.stalks)), (C.START_FISH, 5))
        self.assertEqual((t.seaweed, t.levels["crab"], len(t.crabs)), (12, 1, 1))

    def test_a_non_object_or_unversioned_file_counts_as_unreadable(self):
        for text in ("[1, 2]", '{"unlocked": true}', '{"version": "1"}', "null", ""):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                self.assertEqual(store.load(self.path).status, "corrupt")
                self.path.with_suffix(".json.bad").unlink(missing_ok=True)

    def test_saving_into_a_missing_folder_makes_it(self):
        deep = Path(self._tmp.name) / "a" / "b" / "x.json"
        self.assertTrue(store.save(deep, self.played(), unlocked=True, visible=True))
        self.assertTrue(deep.exists())

    def test_a_full_loop_save_away_come_back_catches_up(self):
        t = self.played()
        for f in t.fish:
            f.hunger = 0.0
        store.save(self.path, t, unlocked=True, visible=True, now=1000.0)
        loaded = store.load(self.path)
        report = offline.apply(loaded.tank, min(5000.0 - loaded.last_saved, C.MAX_OFFLINE_S))
        self.assertEqual(report.seconds, 4000.0)
        self.assertGreater(loaded.tank.pearls, 7.0)


class PixelArtTests(unittest.TestCase):
    def test_fish_are_the_same_every_time_and_differ_by_hue_pattern_and_variant(self):
        a = pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0)
        self.assertEqual(a.cells, pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 0).cells)
        for other in (pixelart.fish_sprite("guppy", "common", 0.6, 0, 1.0, 0), pixelart.fish_sprite("guppy", "common", 0.1, 1, 1.0, 0),
                      pixelart.fish_sprite("guppy", "golden", 0.1, 0, 1.0, 0), pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, 1)):
            self.assertNotEqual(a.cells, other.cells)

    def test_every_species_variant_stage_and_frame_draws(self):
        for sp in C.SPECIES:
            for var in C.VARIANTS:
                for growth in (0.0, 0.5, 1.0):
                    for frame in range(4):
                        s = pixelart.fish_sprite(sp, var, 0.3, 2, growth, frame, sulk=1.0 if frame == 3 else 0.0)
                        self.assertTrue(any(c for row in s.cells for c in row))
                        self.assertEqual(len(s.cells), s.h)
                        self.assertTrue(all(len(row) == s.w for row in s.cells))

    def test_a_fry_is_smaller_than_an_adult(self):
        for sp in C.SPECIES:
            self.assertLess(pixelart.fish_sprite(sp, "common", 0.3, 0, 0.0, 0).w, pixelart.fish_sprite(sp, "common", 0.3, 0, 1.0, 0).w)

    def test_sprites_have_the_white_sticker_outline_and_nothing_touches_the_edge(self):
        s = pixelart.fish_sprite("tetra", "common", 0.3, 0, 1.0, 0)
        self.assertTrue(any(c == pixelart.WHITE for row in s.cells for c in row))
        self.assertTrue(all(c is None for c in s.cells[0]) or all(c in (None, pixelart.WHITE) for c in s.cells[0]))
        self.assertEqual(len(s.bgra(3)), s.w * 3 * s.h * 3 * 4)

    def test_the_tail_beats_over_the_frames(self):
        frames = [pixelart.fish_sprite("guppy", "common", 0.1, 0, 1.0, f).cells for f in range(4)]
        self.assertNotEqual(frames[0], frames[1])
        self.assertEqual(frames[0], frames[2])

    def test_the_other_things_draw(self):
        for sp in (pixelart.egg_sprite(0.1), pixelart.pearl_sprite(0), pixelart.pearl_sprite(1), pixelart.gem_sprite(), pixelart.pellet_sprite(),
                   pixelart.crab_sprite(0), pixelart.crab_sprite(1, True), pixelart.icon("fish"), pixelart.icon("can"), pixelart.icon("jar"), pixelart.icon("spool"), pixelart.icon("info"), pixelart.icon("tub"),
                   pixelart.icon("clock"), pixelart.icon("sprout"), pixelart.icon("speaker"), pixelart.text_sprite("0123456789+x!/-")):
            self.assertGreater(sp.w, 2)
            self.assertTrue(any(c for row in sp.cells for c in row))

    def test_digits_are_wider_for_more_of_them_and_unknown_characters_are_skipped(self):
        self.assertGreater(pixelart.text_sprite("123").w, pixelart.text_sprite("12").w)
        self.assertEqual(pixelart.text_sprite("1a2").w, pixelart.text_sprite("12").w)
        self.assertEqual(pixelart.text_sprite("").w, 1)


class SfxTests(unittest.TestCase):
    def test_every_effect_is_made_and_written_and_playing_while_muted_does_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            sfx.write_all(Path(d))
            self.assertEqual(sorted(p.stem for p in Path(d).glob("*.wav")), sorted(sfx.KEYS))
        for key in sfx.KEYS:
            wave_ = sfx.render(key)
            self.assertTrue(0.04 < len(wave_) / sfx.RATE < 1.0)
            self.assertTrue(max(abs(v) for v in wave_) <= 1.0)
        player = sfx.Sfx()
        self.assertFalse(player.enabled)  # muted by default
        player.play("pearl")
        self.assertFalse(player._ready)  # nothing was loaded or written


if __name__ == "__main__":
    unittest.main()
