"""Attract mode's rules: when it starts, what it shows, the wash's motion, keys and pad buttons, the battery."""
import math
import random
import unittest
from datetime import date, datetime

from tests import helpers  # noqa: F401  (puts the project on the path)
from distill import attractmath as am

TODAY = date(2026, 12, 15)
NOW = 1_800_000_000.0


def cand(i, system="Sega Saturn", **kw):
    kw.setdefault("has_cover", True)
    return am.Cand(id=i, system=system, title=f"Game {i}", **kw)


class Starting(unittest.TestCase):
    def test_waits_for_the_idle_time(self):
        self.assertFalse(am.should_start(299, 5, am.Blocks()))
        self.assertTrue(am.should_start(300, 5, am.Blocks()))

    def test_off_means_never(self):
        self.assertFalse(am.should_start(9999, 5, am.Blocks(), enabled=False))
        self.assertFalse(am.should_start(9999, 0, am.Blocks()))

    def test_each_block_stops_it(self):
        for name in ("game_running", "run_active", "download_active", "modal_open", "splash_up", "foreign_fullscreen"):
            self.assertFalse(am.should_start(9999, 5, am.Blocks(**{name: True})), name)

    def test_resonance_blocks_unless_allowed(self):
        self.assertFalse(am.should_start(9999, 5, am.Blocks(resonance_playing=True)))
        self.assertTrue(am.should_start(9999, 5, am.Blocks(resonance_playing=True, allow_resonance=True)))


class Waking(unittest.TestCase):
    def test_first_second_is_ignored(self):
        self.assertFalse(am.moved_past_jitter((0, 0), (200, 200), 0.5))

    def test_small_nudges_are_ignored(self):
        self.assertFalse(am.moved_past_jitter((10, 10), (14, 14), 5.0))  # about 5.7 px

    def test_a_real_move_wakes(self):
        self.assertTrue(am.moved_past_jitter((10, 10), (30, 10), 5.0))

    def test_keys(self):
        self.assertEqual(am.action_for_key("Return"), am.OPEN)
        self.assertEqual(am.action_for_key("Enter"), am.OPEN)
        self.assertEqual(am.action_for_key("P"), am.PLAY)
        self.assertEqual(am.action_for_key("p"), am.PLAY)
        self.assertEqual(am.action_for_key("Escape"), am.EXIT)
        self.assertEqual(am.action_for_key("Space"), am.EXIT)

    def test_pad_buttons(self):
        self.assertEqual(am.pad_actions(0, am.XI_A), [am.OPEN])
        self.assertEqual(am.pad_actions(0, am.XI_START), [am.PLAY])
        self.assertEqual(am.pad_actions(0, am.XI_LEFT), [am.PREV])
        self.assertEqual(am.pad_actions(0, am.XI_RIGHT), [am.NEXT])
        self.assertEqual(am.pad_actions(0, am.XI_B), [am.EXIT])
        self.assertEqual(am.pad_actions(0, 0x4000), [am.EXIT])  # X

    def test_a_held_button_acts_once(self):
        self.assertEqual(am.pad_actions(am.XI_A, am.XI_A), [])

    def test_stick_skips_on_the_push_not_the_hold(self):
        self.assertEqual(am.pad_actions(0, 0, 0, 30000), [am.NEXT])
        self.assertEqual(am.pad_actions(0, 0, 0, -30000), [am.PREV])
        self.assertEqual(am.pad_actions(0, 0, 30000, 30000), [])
        self.assertEqual(am.pad_actions(0, 0, 0, 5000), [])

    def test_pad_activity_resets_idle(self):
        self.assertTrue(am.pad_active(0, am.XI_A))
        self.assertFalse(am.pad_active(am.XI_A, am.XI_A))
        self.assertTrue(am.pad_active(0, 0, 0, 25000))


class Battery(unittest.TestCase):
    def test_frame_rates(self):
        self.assertEqual(am.frame_ms(False), 17)  # 60 fps: only the guess when the display's rate is unknown
        self.assertEqual(am.frame_ms(True), 33)  # 30 fps

    def test_one_frame_per_display_refresh(self):
        for hz in (60, 59.94, 75, 120, 144, 165):
            self.assertAlmostEqual(am.frame_period(hz, False), 1.0 / hz)
        self.assertAlmostEqual(am.frame_period(1000, False), 1.0 / am.FPS_MAX)  # (never past the highest rate it draws at)

    def test_battery_holds_30_fps_but_never_above_the_display(self):
        self.assertAlmostEqual(am.frame_period(144, True), 1.0 / 30)
        self.assertAlmostEqual(am.frame_period(24, True), 1.0 / 24)

    def test_an_unreadable_refresh_rate_is_read_as_60(self):
        for bad in (0, -5, None, "x", float("nan"), 5000):
            self.assertAlmostEqual(am.frame_period(bad, False), 1.0 / 60, msg=repr(bad))

    def test_the_pacer_keeps_the_displays_pace_over_time(self):
        """A whole-millisecond wait cannot (16 ms is 62.5 fps): aiming each frame at an absolute time makes the rate exact."""
        for hz in (60.0, 59.94, 144.0, 75.0):
            pacer, t, frames = am.FramePacer(1.0 / hz), 50.0, 0
            start = t
            while t - start < 20.0:
                t += pacer.delay_ms(t) / 1000.0
                frames += 1
            self.assertAlmostEqual(frames / (t - start), hz, delta=hz * 0.002, msg=hz)

    def test_the_pacer_does_not_race_to_catch_up_after_a_stall(self):
        pacer = am.FramePacer(1.0 / 60)
        pacer.delay_ms(10.0)
        pacer.delay_ms(10.0167)
        self.assertEqual(pacer.delay_ms(15.0), 17)  # five seconds late: one ordinary frame from now, not 300 in a row
        self.assertGreaterEqual(pacer.delay_ms(15.0), 0)

    def test_video_only_when_plugged_in_and_wanted(self):
        self.assertTrue(am.video_allowed(True, False))
        self.assertFalse(am.video_allowed(True, True))
        self.assertFalse(am.video_allowed(False, False))


class Dates(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(am.parse_date("1996-07-05"), date(1996, 7, 5))
        self.assertEqual(am.parse_date("July 5, 1996"), date(1996, 7, 5))
        self.assertEqual(am.parse_date("Jul 5th, 1996"), date(1996, 7, 5))
        self.assertEqual(am.parse_date("5 July 1996"), date(1996, 7, 5))

    def test_a_year_alone_has_no_day(self):
        self.assertIsNone(am.parse_date("1996"))
        self.assertIsNone(am.parse_date(""))
        self.assertIsNone(am.parse_date("Smarch 5, 1996"))
        self.assertIsNone(am.parse_date("1996-02-31"))

    def test_on_this_day(self):
        self.assertEqual(am.on_this_day("December 15, 1998", TODAY), 1998)
        self.assertEqual(am.on_this_day("1998-12-15", TODAY), 1998)
        self.assertIsNone(am.on_this_day("December 16, 1998", TODAY))
        self.assertIsNone(am.on_this_day("1998", TODAY))
        self.assertIsNone(am.on_this_day("December 15, 2030", TODAY))  # not yet out

    def test_recent(self):
        self.assertTrue(am.is_recent(NOW - 86400, NOW))
        self.assertFalse(am.is_recent(NOW - 31 * 86400, NOW))
        self.assertFalse(am.is_recent(0, NOW))
        self.assertFalse(am.is_recent(NOW + 10, NOW))

    def test_clock(self):
        self.assertEqual(am.clock_text(datetime(2026, 1, 1, 0, 5), False), "12:05 AM")
        self.assertEqual(am.clock_text(datetime(2026, 1, 1, 13, 5), False), "1:05 PM")
        self.assertEqual(am.clock_text(datetime(2026, 1, 1, 13, 5), True), "13:05")


class Eligibility(unittest.TestCase):
    def test_needs_art(self):
        self.assertFalse(am.eligible(cand("a", has_cover=False)))
        self.assertTrue(am.eligible(cand("a", has_cover=False, has_backdrop=True)))

    def test_hidden_by_tag_or_platform(self):
        self.assertFalse(am.eligible(cand("a", tags="co-op|Hide")))
        self.assertFalse(am.eligible(cand("a"), hidden_systems={"sega saturn"}))
        self.assertTrue(am.eligible(cand("a", tags="co-op")))

    def test_missing_and_scope(self):
        self.assertFalse(am.eligible(cand("a", missing=True)))
        self.assertFalse(am.eligible(cand("a"), scope_system="SNES"))
        self.assertTrue(am.eligible(cand("a"), scope_system="sega saturn"))
        self.assertFalse(am.eligible(cand("a"), favorites_only=True))
        self.assertTrue(am.eligible(cand("a", favorite=True), favorites_only=True))


class Loop(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(7)
        self.library = [cand(f"s{i}", "Sega Saturn") for i in range(8)] + [cand(f"n{i}", "SNES") for i in range(8)] \
            + [cand(f"p{i}", "PS1") for i in range(8)]

    def loop(self, cands=None, **kw):
        return am.build_loop(cands if cands is not None else self.library, NOW, TODAY, self.rng, **kw)

    def test_empty_library_shows_nothing(self):
        self.assertEqual(self.loop([]), [])
        self.assertEqual(self.loop([cand("a", has_cover=False)]), [])

    def test_shape(self):
        scenes = self.loop()
        self.assertEqual(scenes[0].kind, "platform")
        self.assertEqual(sum(s.kind == "platform" for s in scenes), 2)
        self.assertEqual(sum(s.kind == "game" for s in scenes), 8)

    def test_games_follow_their_own_platform_and_never_repeat(self):
        scenes = self.loop()
        ids = [s.game_id for s in scenes if s.game_id]
        self.assertEqual(len(ids), len(set(ids)))
        for s in scenes:
            if s.game_id:
                self.assertTrue(s.game_id[0] == {"Sega Saturn": "s", "SNES": "n", "PS1": "p"}[s.system])

    def test_per_platform_cap(self):
        scenes = self.loop(per_platform=2)
        self.assertEqual(sum(s.kind == "game" for s in scenes), 4)

    def test_a_small_platform_gives_what_it_has(self):
        scenes = self.loop([cand("a"), cand("b")])
        self.assertEqual([s.kind for s in scenes], ["platform", "game", "game"])

    def test_recently_shown_games_are_passed_over(self):
        shown = tuple(c.id for c in self.library[:20])
        for _ in range(20):
            ids = {s.game_id for s in self.loop(recent_ids=shown, platforms=3) if s.game_id}
            self.assertTrue(ids <= {c.id for c in self.library[20:]})

    def test_all_recently_shown_still_shows_something(self):
        scenes = self.loop(recent_ids=tuple(c.id for c in self.library))
        self.assertTrue(scenes)

    def test_hidden_never_shown(self):
        lib = self.library + [cand("x", tags="hide"), cand("y", "Hidden Box")]
        for _ in range(30):
            ids = {s.game_id for s in self.loop(lib, hidden_systems={"Hidden Box"}, platforms=5) if s.game_id}
            self.assertFalse(ids & {"x", "y"})

    def test_on_this_day_is_slipped_in_once(self):
        lib = self.library + [cand("d", "N64", released="December 15, 1998")]
        scenes = self.loop(lib)
        today = [s for s in scenes if s.kind == "today"]
        self.assertEqual(len(today), 1)
        self.assertEqual(today[0].game_id, "d")
        self.assertEqual(today[0].note, "On this day · 1998")

    def test_recently_added_is_slipped_in_once(self):
        lib = self.library + [cand("r", "N64", added=NOW - 3 * 86400)]
        scenes = self.loop(lib)
        recent = [s for s in scenes if s.kind == "recent"]
        self.assertEqual([s.game_id for s in recent], ["r"])
        self.assertEqual(recent[0].note, "Recently added")

    def test_extras_can_be_turned_off(self):
        lib = self.library + [cand("d", released="December 15, 1998"), cand("r", added=NOW - 86400)]
        kinds = {s.kind for s in self.loop(lib, show_today=False, show_recent=False)}
        self.assertFalse(kinds & {"today", "recent"})

    def test_the_last_platform_is_not_first_again_when_there_is_a_choice(self):
        for _ in range(30):
            self.assertNotEqual(self.loop(last_system="SNES")[0].system, "SNES")

    def test_favourites_come_up_more(self):
        lib = [cand(f"g{i}", favorite=(i == 0)) for i in range(10)]
        hits = sum(am.pick_weighted(lib, 1, NOW, random.Random(s))[0].id == "g0" for s in range(400))
        self.assertGreater(hits, 400 / 10 * 1.6)

    def test_stats(self):
        lib = [cand("a", year="1996", play_seconds=7200), cand("b", year="1998", play_seconds=3600), cand("c", "SNES", year="2001")]
        self.assertEqual(am.platform_stats(lib, "Sega Saturn"), {"games": 2, "hours": 3, "newest": 1998})
        self.assertEqual(am.platform_stats([], "x")["newest"], 0)


class Timing(unittest.TestCase):
    def test_scene_length(self):
        g = am.Scene("game", "x", "a")
        self.assertEqual(am.scene_seconds(g, False, True), am.SCENE_S)
        self.assertEqual(am.scene_seconds(g, True, False, 60), am.SCENE_S)  # video is off
        self.assertEqual(am.scene_seconds(g, True, True, 5), am.SCENE_S)  # a short clip still gets a whole scene
        self.assertEqual(am.scene_seconds(g, True, True, 15), 15)
        self.assertEqual(am.scene_seconds(g, True, True, 90), am.VIDEO_MAX_S)
        self.assertEqual(am.scene_seconds(am.Scene("platform", "x"), True, True, 60), am.SCENE_S)

    def test_nothing_is_still_for_over_twenty_seconds(self):
        self.assertLessEqual(am.VIDEO_MAX_S, am.STATIC_LIMIT_S)
        self.assertLessEqual(am.SCENE_S, am.STATIC_LIMIT_S)
        self.assertAlmostEqual(am.SCENE_S, 8.5 * 1.5)  # half as long again as the first build

    def test_fades_are_not_flashes(self):
        self.assertGreaterEqual(am.MIN_FADE_S, 0.9)
        self.assertGreaterEqual(am.SCENE_FADE_S, am.MIN_FADE_S)

    def test_art_window(self):
        self.assertEqual(am.keep_indices(0, 10), {9, 0, 1})
        self.assertEqual(am.keep_indices(5, 10), {4, 5, 6})
        self.assertEqual(am.keep_indices(0, 1), {0})
        self.assertEqual(am.keep_indices(0, 0), set())

    def test_show_steps_round(self):
        show = am.Show([am.Scene("platform", "a"), am.Scene("game", "a", "1"), am.Scene("game", "a", "2")])
        show.step(-1)
        self.assertEqual(show.current().game_id, "2")
        show.step(1)
        self.assertEqual(show.current().kind, "platform")
        self.assertIsNone(am.Show().current())


class Motion(unittest.TestCase):
    def test_reveal_is_staggered_and_eased(self):
        self.assertEqual(am.reveal(0, 0), 0.0)
        self.assertEqual(am.reveal(0.5, 2), 0.0)  # element 2 starts at 0.6 s
        self.assertAlmostEqual(am.reveal(0.6 + am.REVEAL_S, 2), 1.0)
        self.assertGreater(am.reveal(0.45, 0), 0.5)  # eased out: past halfway before halfway through
        self.assertEqual(am.reveal(0, 5, reduce=True), 1.0)

    def test_blobs_stay_near_the_screen_and_move_slowly(self):
        for i in range(3):
            prev = am.blob_state(0, i)
            for step in range(1, 600):
                t = step * 0.25
                x, y, k = am.blob_state(t, i)
                self.assertTrue(-0.4 < x < 1.4 and -0.5 < y < 1.5 and 0.7 < k < 1.3)
                self.assertLess(math.hypot(x - prev[0], y - prev[1]) / 0.25, 0.05)  # under 5% of the screen a second
                prev = (x, y, k)

    def test_blobs_hold_still_when_motion_is_reduced(self):
        self.assertEqual(am.blob_state(0, 1, True), am.blob_state(100, 1, True))
        self.assertEqual(am.hue_shift(10, True), 0.0)

    def test_hue_breathes_within_bounds(self):
        self.assertTrue(all(abs(am.hue_shift(t * 0.5)) <= 18.0 + 1e-9 for t in range(200)))

    def test_drift_moves_and_stays_small(self):
        for t in range(0, 600, 7):
            dx, dy = am.drift_offset(t)
            self.assertTrue(0 <= dx <= 16 and 0 <= dy <= 16)
        self.assertNotEqual(am.drift_offset(0), am.drift_offset(40))
        self.assertNotEqual(am.drift_offset(0, True), am.drift_offset(61, True))

    def test_drift_is_smooth_not_stepped(self):
        """Whole-pixel results moved the clock in one-pixel jumps. Now it is fractions of a pixel, and slow."""
        prev = am.drift_offset(0)
        fractional = False
        for i in range(1, 6000):
            cur = am.drift_offset(i * 0.05)
            self.assertLessEqual(max(abs(cur[0] - prev[0]), abs(cur[1] - prev[1])), 0.05 * 0.7 + 1e-9)  # at most 0.7 px a second
            fractional = fractional or cur[0] != round(cur[0])
            prev = cur
        self.assertTrue(fractional)

    def test_reduced_motion_glides_once_a_minute_and_otherwise_holds_still(self):
        self.assertEqual(am.drift_offset(1, True), am.drift_offset(59, True))  # holds still between moves
        self.assertEqual(am.drift_offset(60 + am.DRIFT_GLIDE_S + 1, True), am.drift_offset(119, True))
        self.assertNotEqual(am.drift_offset(61, True), am.drift_offset(119, True))  # it moves in the first seconds of the minute ...
        prev = am.drift_offset(60.0, True)
        for i in range(1, 400):  # ... and the move eases: no step of more than half a pixel in a tenth of a second
            cur = am.drift_offset(60.0 + i * 0.05, True)
            self.assertLessEqual(max(abs(cur[0] - prev[0]), abs(cur[1] - prev[1])), 0.5)
            prev = cur

    def test_smootherstep_has_no_sudden_start_or_stop(self):
        self.assertEqual((am.smootherstep(0), am.smootherstep(1), am.smootherstep(-3), am.smootherstep(9)), (0.0, 1.0, 0.0, 1.0))
        self.assertLess(am.smootherstep(0.05), 0.01)
        self.assertGreater(am.smootherstep(0.95), 0.99)


class Colour(unittest.TestCase):
    def test_hsv(self):
        self.assertEqual(am.hsv_rgb(0, 1, 1), (255, 0, 0))
        self.assertEqual(am.hsv_rgb(120, 1, 1), (0, 255, 0))
        self.assertEqual(am.hsv_rgb(240, 1, 1), (0, 0, 255))
        self.assertEqual(am.hsv_rgb(0, 0, 0.5), (128, 128, 128))
        self.assertEqual(am.hsv_rgb(360, 1, 1), (255, 0, 0))

    def test_wash_is_dark_enough_for_white_text(self):
        from distill.ui import postermath as pm
        for title in ("Doom", "Panzer Dragoon Saga", "NiGHTS into Dreams...", "A", "1oom"):
            for r, g, b in am.wash_colours(pm.style_for(title).stops):
                self.assertLess(0.2126 * r + 0.7152 * g + 0.0722 * b, 80, title)

    def test_same_title_same_colours(self):
        from distill.ui import postermath as pm
        self.assertEqual(am.wash_colours(pm.style_for("Doom").stops), am.wash_colours(pm.style_for("doom").stops))
        self.assertNotEqual(am.wash_colours(pm.style_for("Doom").stops), am.wash_colours(pm.style_for("Quake").stops))


if __name__ == "__main__":
    unittest.main()


class Layout(unittest.TestCase):
    SIZES = ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3440, 1440), (3840, 2160), (1080, 1920))

    def rects(self, lay):
        out = [lay[k] for k in ("cover", "eyebrow", "title", "chips", "text", "logo") if lay.get(k)]
        return out + list(lay["shots"]) + list(lay["stats"])

    def test_everything_is_on_the_screen(self):
        for w, h in self.SIZES:
            for kind, cover, shots in (("game", True, 3), ("game", False, 0), ("game", True, 0), ("platform", False, 0)):
                lay = am.layout(w, h, kind, cover, shots)
                for x, y, rw, rh in self.rects(lay):
                    self.assertTrue(x >= 0 and y >= 0 and x + rw <= w + 0.5 and y + rh <= h + 0.5, (w, h, kind, (x, y, rw, rh)))

    def test_text_rows_do_not_overlap(self):
        for w, h in self.SIZES:
            lay = am.layout(w, h, "game", True, 3)
            rows = [lay[k] for k in ("eyebrow", "title", "chips", "text")] + [lay["shots"][0]]
            for a, b in zip(rows, rows[1:]):
                self.assertLessEqual(a[1] + a[3], b[1] + 0.01)

    def test_the_text_sits_beside_the_cover(self):
        lay = am.layout(1920, 1080, "game", True, 0)
        cx, _cy, cw, _ch = lay["cover"]
        self.assertGreater(lay["x"], cx + cw)

    def test_it_scales_with_the_screen(self):
        a, b = am.layout(1920, 1080, "game", True, 3), am.layout(3840, 2160, "game", True, 3)
        self.assertAlmostEqual(b["title_px"] / a["title_px"], 2.0, places=1)
        self.assertAlmostEqual(b["cover"][2] / a["cover"][2], 2.0, places=1)

    def test_three_shots_at_most(self):
        self.assertEqual(len(am.layout(1920, 1080, "game", True, 8)["shots"]), 3)

    def test_platform_scene_has_three_stats_and_a_logo(self):
        lay = am.layout(1920, 1080, "platform")
        self.assertEqual(len(lay["stats"]), 3)
        self.assertIsNotNone(lay["logo"])


class DescriptionScroll(unittest.TestCase):
    LINE = 30.0

    def test_a_description_that_fits_never_moves(self):
        for t in (0, 5, 12):
            self.assertEqual(am.scroll_offset(100, 120, am.SCENE_S, t, self.LINE), 0.0)

    def test_it_holds_first_so_the_opening_lines_can_be_read(self):
        self.assertEqual(am.scroll_offset(400, 120, am.SCENE_S, am.DESC_HOLD_S, self.LINE), 0.0)
        self.assertGreater(am.scroll_offset(400, 120, am.SCENE_S, am.DESC_HOLD_S + 1.0, self.LINE), 0.0)

    def test_it_only_ever_moves_forward_and_stops_on_the_last_line(self):
        over = 400 - 120
        offs = [am.scroll_offset(400, 120, am.SCENE_S, t / 4, self.LINE) for t in range(0, 4 * 13)]
        self.assertEqual(offs, sorted(offs))
        self.assertLessEqual(max(offs), over)

    def test_it_is_slow_never_faster_than_about_a_line_a_second(self):
        a = am.scroll_offset(2000, 120, am.SCENE_S, am.DESC_HOLD_S + 1.0, self.LINE)
        self.assertLessEqual(a, 1.1 * self.LINE + 1e-6)

    def test_a_modest_overflow_is_fully_shown_before_the_scene_ends(self):
        over = 3 * self.LINE
        end = am.scroll_offset(120 + over, 120, am.SCENE_S, am.SCENE_S - am.DESC_TAIL_S, self.LINE)
        self.assertAlmostEqual(end, over, places=3)

