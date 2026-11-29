"""The generated poster for a project with no picture: one look for each title, from its letters (no Qt needed)."""
from __future__ import annotations

import unittest

from tests import helpers  # noqa: F401  (puts the project on sys.path)

from distill.ui import postermath as pm

TITLES = ("1oom", "3D Movie Maker", "Doom", "Doom II", "Quake", "Heretic", "Hexen", "Descent", "Dark Forces", "Tyrian", "Cave Story", "OpenTTD",
          "Master of Orion", "Ocarina of Time", "Majora's Mask", "Starship", "Banjo-Kazooie", "Sonic Unleashed", "Gothic 2", "Sim City 2000")


class PosterMathTests(unittest.TestCase):
    def test_the_same_title_always_gives_the_same_poster(self):
        for t in TITLES:
            self.assertEqual(pm.style_for(t), pm.style_for(t))

    def test_case_spacing_and_punctuation_do_not_change_it(self):
        self.assertEqual(pm.letters("Majora's Mask!"), "majorasmask")
        self.assertEqual(pm.style_for("3D Movie Maker"), pm.style_for("3d  movie-maker"))

    def test_different_titles_give_different_posters(self):
        looks = {pm.style_for(t) for t in TITLES}
        self.assertEqual(len(looks), len(TITLES))
        self.assertGreater(len({int(pm.style_for(t).stops[0][1] // 45) for t in TITLES}), 5)  # and they start all around the colour wheel
        self.assertGreater(len({round(pm.style_for(t).angle / 10) for t in TITLES}), 3)  # and run at different angles

    def test_a_small_change_in_the_title_is_a_big_change_in_the_poster(self):
        self.assertNotEqual(pm.style_for("Doom").stops[0][1], pm.style_for("Doom II").stops[0][1])

    def test_every_poster_is_in_range_and_dark_enough_for_white_type(self):
        for t in TITLES + ("", "?", "日本語のタイトル"):
            st = pm.style_for(t)
            self.assertEqual([pos for pos, *_ in st.stops], [0.0, 0.55, 1.0])
            for _pos, hue, sat, val in st.stops:
                self.assertTrue(0.0 <= hue < 360.0 and 0.45 <= sat <= 0.9 and 0.3 <= val <= 0.75, (t, hue, sat, val))
            self.assertTrue(60.0 <= st.angle <= 120.0)

    def test_the_spectrum_runs_across_a_good_part_of_the_wheel(self):
        for t in TITLES:
            hues = [h for _p, h, _s, _v in pm.style_for(t).stops]
            span = min((hues[2] - hues[0]) % 360.0, (hues[0] - hues[2]) % 360.0)
            self.assertGreaterEqual(span, 54.0, t)

    def test_initials_for_a_small_poster(self):
        self.assertEqual(pm.initials("3D Movie Maker"), "3M")
        self.assertEqual(pm.initials("1oom"), "1")
        self.assertEqual(pm.initials("The Legend of Zelda"), "LZ")
        self.assertEqual(pm.initials("!!!"), "!")
        self.assertEqual(pm.initials(""), "?")


if __name__ == "__main__":
    unittest.main()
