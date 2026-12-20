import tempfile
import unittest
from pathlib import Path

from distill import platformlogos as pl

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20


def stem(system, dark=True, names=(), custom=None):
    path = pl.find_logo(system, dark, names, custom=custom)
    return path.stem if path else None


class BundledLookupTests(unittest.TestCase):
    """The names a library really holds (RomM's, Distill's own short ones) find the bundled logo that is there for them."""

    def setUp(self):
        self.empty = Path(tempfile.mkdtemp())  # no custom logos

    def test_names_that_used_to_miss(self):
        wanted = {
            "Wii U": "nintendo-wii-u", "Pokémon mini": "nintendo-pok-u00e9mon-mini", "PV-1000": "casio-pv-1000",
            "Satellaview": "nintendo-satellaview", "SG-1000": "sega-sg-1000", "Sufami Turbo": "nintendo-sufami-turbo",
            "Super A'Can": "funtech-super-acan", "Vectrex": "gce-vectrex", "Videopac+ G7400": "phillips-videopac",
            "Watara/QuickShot Supervision": "watara-supervision", "PlayStation Vita": "sony-ps-vita",
        }
        for system, file in wanted.items():
            for dark in (True, False):
                self.assertEqual(stem(system, dark, custom=self.empty), file, (system, dark))

    def test_names_that_always_worked_still_do(self):
        self.assertEqual(stem("Xbox 360", custom=self.empty), "microsoft-xbox-360")
        self.assertEqual(stem("SNES", names=("Super Nintendo Entertainment System",), custom=self.empty), "super-nintendo-entertainment-system")
        self.assertEqual(stem("PC", names=("Windows",), custom=self.empty), "windows")
        self.assertEqual(stem("Sega Saturn", custom=self.empty), "sega-saturn")

    def test_an_ambiguous_end_is_not_guessed(self):
        self.assertIsNone(stem("Lynx", custom=self.empty))  # Atari's and Camputers'
        self.assertIsNone(stem("Classics", custom=self.empty))
        self.assertIsNone(stem("2", custom=self.empty))
        self.assertIsNone(stem("Not A Platform", custom=self.empty))
        self.assertIsNone(stem("", custom=self.empty))

    def test_a_logo_only_one_theme_has_is_used_on_the_other(self):
        self.assertEqual(stem("Amiga", dark=True, custom=self.empty), "amiga")  # the light set has no 'amiga.png'
        self.assertIsNotNone(stem("Amiga", dark=False, custom=self.empty))

    def test_key_handles_accents_and_symbols(self):
        self.assertEqual(pl.key("Pokémon mini"), pl.key("pokemon-MINI"))
        self.assertEqual(pl.key("Videopac+ G7400"), "videopacplusg7400")


class CustomLogoTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_a_logo_for_a_platform_with_none(self):
        self.assertIsNone(stem("Switch 2", custom=self.dir))
        pl.save_custom("Switch 2", PNG, folder=self.dir)
        self.assertTrue(pl.has_custom("Switch 2", self.dir))
        self.assertEqual(pl.find_logo("Switch 2", True, custom=self.dir), pl.custom_path("Switch 2", folder=self.dir))
        self.assertEqual(pl.find_logo("Switch 2", False, custom=self.dir), pl.custom_path("Switch 2", folder=self.dir))

    def test_a_custom_logo_beats_the_bundled_one(self):
        self.assertEqual(stem("Wii U", custom=self.dir), "nintendo-wii-u")
        pl.save_custom("Wii U", PNG, folder=self.dir)
        self.assertEqual(pl.find_logo("Wii U", True, custom=self.dir).parent, self.dir)

    def test_a_logo_for_one_theme(self):
        pl.save_custom("Wii U", PNG, "on-dark", folder=self.dir)
        self.assertEqual(pl.find_logo("Wii U", True, custom=self.dir), pl.custom_path("Wii U", "on-dark", self.dir))
        self.assertEqual(stem("Wii U", dark=False, custom=self.dir), "nintendo-wii-u")  # the other theme keeps the bundled one

    def test_a_theme_only_logo_is_the_last_resort_for_the_other_theme(self):
        pl.save_custom("Switch 2", PNG, "on-light", folder=self.dir)
        self.assertEqual(pl.find_logo("Switch 2", True, custom=self.dir), pl.custom_path("Switch 2", "on-light", self.dir))

    def test_a_theme_logo_beats_the_both_themes_one(self):
        pl.save_custom("Switch 2", PNG, folder=self.dir)
        pl.save_custom("Switch 2", PNG, "on-dark", folder=self.dir)
        self.assertEqual(pl.find_logo("Switch 2", True, custom=self.dir), pl.custom_path("Switch 2", "on-dark", self.dir))
        self.assertEqual(pl.find_logo("Switch 2", False, custom=self.dir), pl.custom_path("Switch 2", folder=self.dir))

    def test_removing_brings_the_bundled_logo_back(self):
        pl.save_custom("Wii U", PNG, folder=self.dir)
        pl.save_custom("Wii U", PNG, "on-dark", folder=self.dir)
        self.assertEqual(pl.remove_custom("Wii U", self.dir), 2)
        self.assertFalse(pl.has_custom("Wii U", self.dir))
        self.assertEqual(stem("Wii U", custom=self.dir), "nintendo-wii-u")
        self.assertEqual(pl.remove_custom("Wii U", self.dir), 0)

    def test_names_that_differ_only_in_symbols_keep_their_own_files(self):
        self.assertNotEqual(pl.custom_stem("A+"), pl.custom_stem("A"))
        self.assertEqual(pl.custom_stem(" Switch 2 "), pl.custom_stem("switch 2"))
        self.assertTrue(pl.custom_stem("日本").startswith("platform-"))

    def test_an_unknown_theme_is_refused(self):
        with self.assertRaises(ValueError):
            pl.custom_path("Wii U", "sepia", self.dir)


def picture(w, h, bg, fill, box):
    """Format_ARGB32 bytes (blue, green, red, alpha): a plain background with one filled rectangle (x0, y0, x1, y1)."""
    px = bytearray()
    for y in range(h):
        for x in range(w):
            r, g, b = fill if box[0] <= x < box[2] and box[1] <= y < box[3] else bg
            px += bytes((b, g, r, 255))
    return px


def alpha(px, w, x, y):
    return px[(y * w + x) * 4 + 3]


class BackgroundTests(unittest.TestCase):
    def test_a_plain_background_goes_and_the_logo_stays(self):
        px = picture(40, 20, (255, 255, 255), (200, 30, 30), (10, 5, 30, 15))
        self.assertTrue(pl.remove_background(px, 40, 20, 160))
        self.assertEqual(alpha(px, 40, 1, 1), 0)
        self.assertEqual(alpha(px, 40, 38, 18), 0)
        self.assertEqual(alpha(px, 40, 20, 10), 255)

    def test_jpeg_noise_in_the_background_does_not_matter(self):
        px = picture(40, 20, (255, 255, 255), (0, 0, 0), (10, 5, 30, 15))
        for i in range(0, len(px), 4 * 3):  # a little off-white here and there
            px[i:i + 3] = bytes((245, 248, 250))
        self.assertTrue(pl.remove_background(px, 40, 20, 160))
        self.assertEqual(alpha(px, 40, 0, 0), 0)
        self.assertEqual(alpha(px, 40, 20, 10), 255)

    def test_a_dark_background_goes_too(self):
        px = picture(40, 20, (10, 10, 12), (255, 255, 255), (10, 5, 30, 15))
        self.assertTrue(pl.remove_background(px, 40, 20, 160))
        self.assertEqual(alpha(px, 40, 2, 2), 0)
        self.assertEqual(alpha(px, 40, 20, 10), 255)

    def test_the_same_colour_inside_the_logo_stays(self):
        px = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
        for y in range(8, 12):  # a white hole in the middle (the 'O' of a logo)
            for x in range(18, 22):
                o = (y * 40 + x) * 4
                px[o:o + 3] = b"\xff\xff\xff"
        pl.remove_background(px, 40, 20, 160)
        self.assertEqual(alpha(px, 40, 19, 9), 255)

    def test_a_logo_that_is_already_cut_out_is_left_alone(self):
        px = picture(40, 20, (255, 255, 255), (200, 30, 30), (10, 5, 30, 15))
        for i in range(3, len(px), 4):
            if px[i - 1] > 250:  # the white: already transparent
                px[i] = 0
        before = bytes(px)
        self.assertFalse(pl.remove_background(px, 40, 20, 160))
        self.assertEqual(bytes(px), before)

    def test_a_picture_with_no_plain_edge_is_left_alone(self):
        px = bytearray()
        for y in range(20):
            for x in range(40):
                px += bytes(((x * 6) % 256, (y * 12) % 256, (x * y) % 256, 255))
        before = bytes(px)
        self.assertFalse(pl.remove_background(px, 40, 20, 160))
        self.assertEqual(bytes(px), before)

    def test_a_tiny_or_short_buffer_is_refused(self):
        self.assertFalse(pl.remove_background(bytearray(16), 2, 2, 8))
        self.assertFalse(pl.remove_background(bytearray(10), 40, 20, 160))


class EditorToolTests(unittest.TestCase):
    def test_minus_click_removes_that_colour_everywhere_including_inside(self):
        px = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
        for y in range(8, 12):  # a white hole in the middle
            for x in range(18, 22):
                o = (y * 40 + x) * 4
                px[o:o + 3] = b"\xff\xff\xff"
        self.assertTrue(pl.remove_colour(px, 40, 20, 160, 0, 0))
        self.assertEqual(alpha(px, 40, 1, 1), 0)
        self.assertEqual(alpha(px, 40, 19, 9), 0)  # the hole went too
        self.assertEqual(alpha(px, 40, 10, 5), 255)  # the logo itself stays

    def test_minus_click_can_stay_in_one_area(self):
        px = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
        for y in range(8, 12):
            for x in range(18, 22):
                o = (y * 40 + x) * 4
                px[o:o + 3] = b"\xff\xff\xff"
        self.assertTrue(pl.remove_colour(px, 40, 20, 160, 0, 0, connected=True))
        self.assertEqual(alpha(px, 40, 1, 1), 0)
        self.assertEqual(alpha(px, 40, 19, 9), 255)  # not joined to the outside

    def test_a_looser_tolerance_takes_in_more_shades(self):
        def grey(tol):
            px = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
            o = (10 * 40 + 20) * 4
            px[o:o + 3] = b"\x50\x50\x50"  # a dark grey speck in the black
            pl.remove_colour(px, 40, 20, 160, 10, 10, tol)
            return alpha(px, 40, 20, 10), alpha(px, 40, 10, 10)
        self.assertEqual(grey(10), (255, 0))  # black goes, the grey speck is too far from it
        self.assertEqual(grey(90)[0], 0)  # now the grey goes too

    def test_clicking_something_already_transparent_or_outside_does_nothing(self):
        px = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
        pl.remove_colour(px, 40, 20, 160, 0, 0)
        self.assertFalse(pl.remove_colour(px, 40, 20, 160, 0, 0))
        self.assertFalse(pl.remove_colour(px, 40, 20, 160, -1, 5))
        self.assertFalse(pl.remove_colour(px, 40, 20, 160, 99, 5))

    def test_brush_erases_and_restores(self):
        original = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
        px = bytearray(original)
        self.assertTrue(pl.paint_circle(px, original, 40, 20, 160, 20, 10, 3, restore=False))
        self.assertEqual(alpha(px, 40, 20, 10), 0)
        self.assertEqual(alpha(px, 40, 20, 14), 255)  # outside the brush
        self.assertTrue(pl.paint_circle(px, original, 40, 20, 160, 20, 10, 2, restore=True))
        self.assertEqual(alpha(px, 40, 20, 10), 255)
        self.assertEqual(alpha(px, 40, 22, 10), 255)
        self.assertEqual(alpha(px, 40, 23, 10), 0)  # outside the smaller restoring brush
        self.assertFalse(pl.paint_circle(px, original, 40, 20, 160, 20, 10, 2, restore=True))  # nothing left to put back

    def test_brush_at_the_edge_does_not_run_off_the_picture(self):
        original = picture(40, 20, (255, 255, 255), (0, 0, 0), (5, 2, 35, 18))
        px = bytearray(original)
        pl.paint_circle(px, original, 40, 20, 160, 0, 0, 6, restore=False)
        pl.paint_circle(px, original, 40, 20, 160, 39, 19, 6, restore=False)
        self.assertEqual(len(px), len(original))


class OriginalTests(unittest.TestCase):
    def test_the_original_is_kept_beside_the_logo_and_goes_with_it(self):
        folder = Path(tempfile.mkdtemp())
        pl.save_custom("Switch 2", PNG, folder=folder, original=PNG + b"o")
        self.assertEqual(pl.original_path("Switch 2", folder=folder).read_bytes(), PNG + b"o")
        self.assertEqual(list(pl.custom_logos("Switch 2", folder)), [""])  # the original is not mistaken for a logo
        self.assertEqual(pl.remove_custom("Switch 2", folder), 1)
        self.assertEqual(list(folder.iterdir()), [])


def badge():
    """A red badge on white with a white hole and a white 'letter' in it: (pixels, width, height)."""
    w, h = 40, 20
    px = picture(w, h, (255, 255, 255), (200, 30, 30), (5, 2, 35, 18))
    for y in range(8, 12):
        for x in range(18, 22):
            o = (y * w + x) * 4
            px[o:o + 3] = b"\xff\xff\xff"
    return px, w, h


class MagicBrushTests(unittest.TestCase):
    def test_painting_the_background_takes_that_colour_away_everywhere(self):
        px, w, h = badge()
        plane = pl.magic_alpha(px, w, h, w * 4, pl.disc(1, 1, 1, w, h), [])
        self.assertEqual((plane[0], plane[9 * w + 19], plane[10 * w + 10]), (0, 0, 255))  # outside, the hole, the badge

    def test_painting_the_logo_too_settles_colours_by_which_is_nearer(self):
        px, w, h = badge()
        plane = pl.magic_alpha(px, w, h, w * 4, pl.disc(1, 1, 1, w, h), pl.disc(8, 5, 1, w, h))
        self.assertEqual((plane[0], plane[9 * w + 19], plane[10 * w + 10]), (0, 0, 255))

    def test_a_colour_painted_in_both_goes_only_where_it_joins_the_background(self):
        px, w, h = badge()
        plane = pl.magic_alpha(px, w, h, w * 4, pl.disc(1, 1, 1, w, h), pl.disc(8, 5, 1, w, h) + pl.disc(19, 9, 1, w, h))
        self.assertEqual(plane[0], 0)  # the white outside
        self.assertEqual(plane[9 * w + 19], 255)  # the white letter stays

    def test_only_the_touching_area_keeps_an_enclosed_hole(self):
        px, w, h = badge()
        plane = pl.magic_alpha(px, w, h, w * 4, pl.disc(1, 1, 1, w, h), pl.disc(8, 5, 1, w, h), connected=True)
        self.assertEqual((plane[0], plane[9 * w + 19]), (0, 255))

    def test_nothing_painted_over_as_background_changes_nothing(self):
        px, w, h = badge()
        self.assertEqual(set(pl.magic_alpha(px, w, h, w * 4, [], pl.disc(8, 5, 1, w, h))), {255})

    def test_a_looser_tolerance_takes_in_shades_next_to_the_background(self):
        px, w, h = badge()
        for x in range(0, 40):  # the top row is a pale grey, not white
            px[x * 4:x * 4 + 3] = b"\xe8\xe8\xe8"
        tight = pl.magic_alpha(px, w, h, w * 4, pl.disc(20, 19, 0, w, h) + pl.disc(1, 10, 1, w, h), [], tolerance=6)
        loose = pl.magic_alpha(px, w, h, w * 4, pl.disc(20, 19, 0, w, h) + pl.disc(1, 10, 1, w, h), [], tolerance=60)
        self.assertGreater(tight[5], 0)
        self.assertEqual(loose[5], 0)

    def test_the_brush_never_makes_a_pixel_more_solid_than_it_was(self):
        px, w, h = badge()
        base = bytearray(px)
        base[3] = 0  # the first pixel was already gone
        out = bytearray(px)
        pl.apply_alpha(out, base, bytearray(b"\xff" * (w * h)), w, h, w * 4)
        self.assertEqual(out[3], 0)
        self.assertEqual(out[7], 255)

    def test_disc_stays_inside_the_picture(self):
        points = pl.disc(0, 0, 3, 10, 10)
        self.assertTrue(all(0 <= x < 10 and 0 <= y < 10 for x, y in points))
        self.assertIn((0, 0), points)


class ContentBoxTests(unittest.TestCase):
    def test_the_box_is_the_logo_without_its_empty_margins(self):
        px = picture(40, 20, (255, 255, 255), (0, 0, 0), (10, 5, 30, 15))
        pl.remove_colour(px, 40, 20, 160, 0, 0)
        self.assertEqual(pl.content_box(px, 40, 20, 160), (10, 5, 30, 15))

    def test_nothing_left_gives_no_box(self):
        px = picture(40, 20, (255, 255, 255), (255, 255, 255), (0, 0, 0, 0))
        pl.remove_colour(px, 40, 20, 160, 0, 0)
        self.assertIsNone(pl.content_box(px, 40, 20, 160))


class CleanEdgesTests(unittest.TestCase):
    """clean_edges: a pale outline around a logo goes, the rim is soft, and nothing of the old background's colour is left on it."""

    @staticmethod
    def disc(size=80, red=(20, 20, 200)):
        stride = size * 4
        px = bytearray(stride * size)
        c = size / 2
        for y in range(size):
            for x in range(size):
                r = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
                o = y * stride + x * 4
                if r < 26:
                    px[o:o + 4] = bytes([*red, 255])
                elif r < 29:
                    px[o:o + 4] = bytes([235, 235, 250, 255])  # the pale outline
                elif r < 31:
                    px[o:o + 4] = bytes([240, 240, 250, int(255 * (31 - r) / 2)])
        return px, size, stride

    def at(self, px, stride, size, radius):
        o = (size // 2) * stride + (size // 2 + radius) * 4
        return tuple(px[o:o + 4])

    def test_the_pale_outline_is_trimmed_and_the_rim_keeps_the_logos_colour(self):
        px, size, stride = self.disc()
        self.assertTrue(pl.clean_edges(px, size, size, stride, trim=2, feather=1))
        for radius in (-27, 25, 26, 27):
            b, g, r, a = self.at(px, stride, size, radius)
            if a:
                self.assertEqual((b, g, r), (20, 20, 200), radius)  # whatever is still there is the logo's red, not the pale outline
        self.assertEqual(self.at(px, stride, size, 29)[3], 0)
        self.assertEqual(self.at(px, stride, size, 10), (20, 20, 200, 255))

    def test_nothing_to_do_changes_nothing(self):
        px, size, stride = self.disc()
        before = bytes(px)
        self.assertFalse(pl.clean_edges(px, size, size, stride, trim=0, feather=0))
        self.assertEqual(bytes(px), before)

    def test_it_never_adds_picture_that_was_not_there(self):
        px, size, stride = self.disc()
        before = bytes(px)
        pl.clean_edges(px, size, size, stride, trim=1, feather=3)
        self.assertTrue(all(px[i] <= before[i] for i in range(3, len(px), 4)))

    def test_a_blank_or_tiny_picture_is_left_alone(self):
        self.assertFalse(pl.clean_edges(bytearray(16 * 16 * 4), 16, 16, 64, 1, 1))
        self.assertFalse(pl.clean_edges(bytearray(8 * 2 * 4), 2, 2, 8, 1, 1))


class VectorizeTests(unittest.TestCase):
    """vectorize_svg hands the PNG to vtracer; with no vtracer the app says so instead of failing."""

    def test_the_png_goes_to_vtracer_and_its_svg_comes_back(self):
        import sys
        import types
        seen = {}
        fake = types.ModuleType("vtracer")

        def convert(data, **options):
            seen["data"], seen["options"] = data, options
            return "<svg/>"
        fake.convert_raw_image_to_svg = convert
        old = sys.modules.get("vtracer")
        sys.modules["vtracer"] = fake
        try:
            self.assertTrue(pl.vectorizer_available())
            self.assertEqual(pl.vectorize_svg(PNG), "<svg/>")
        finally:
            if old is None:
                del sys.modules["vtracer"]
            else:
                sys.modules["vtracer"] = old
        self.assertEqual(seen["data"], PNG)
        self.assertEqual(seen["options"]["img_format"], "png")
        self.assertEqual(seen["options"]["mode"], "spline")

    @unittest.skipUnless(pl.vectorizer_available(), "optional vtracer is not installed")
    def test_installed_vectorizer_traces_a_bundled_logo(self):
        from xml.etree import ElementTree
        png = (pl.constants.ASSETS_DIR / "icons" / "distill-bright-128.png").read_bytes()
        root = ElementTree.fromstring(pl.vectorize_svg(png))
        self.assertTrue(root.tag.endswith("svg"))
        self.assertTrue(any(node.tag.endswith("path") for node in root.iter()))

    def test_without_vtracer_it_is_reported_not_raised_by_the_check(self):
        import sys
        old = sys.modules.get("vtracer")
        sys.modules["vtracer"] = None  # makes `import vtracer` raise ImportError
        try:
            self.assertFalse(pl.vectorizer_available())
            with self.assertRaises(ImportError):
                pl.vectorize_svg(PNG)
        finally:
            if old is None:
                del sys.modules["vtracer"]
            else:
                sys.modules["vtracer"] = old


class SvgLogoTests(unittest.TestCase):
    """A logo saved with its traced vector: the app draws the vector, the PNG stays to edit again from."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_the_vector_is_the_logo_to_draw_and_the_png_is_kept(self):
        pl.save_custom("Switch 2", PNG, folder=self.dir, svg="<svg/>")
        self.assertEqual(pl.custom_logos("Switch 2", self.dir), {"": pl.svg_path("Switch 2", folder=self.dir)})
        self.assertEqual(pl.find_logo("Switch 2", True, custom=self.dir), pl.svg_path("Switch 2", folder=self.dir))
        self.assertTrue(pl.custom_path("Switch 2", folder=self.dir).is_file())
        self.assertEqual(pl.svg_path("Switch 2", "on-dark", self.dir).name, pl.custom_path("Switch 2", "on-dark", self.dir).stem + ".svg")

    def test_saving_again_without_a_vector_does_not_leave_the_old_one_showing(self):
        pl.save_custom("Switch 2", PNG, folder=self.dir, svg="<svg/>")
        pl.save_custom("Switch 2", PNG, folder=self.dir)
        self.assertEqual(pl.custom_logos("Switch 2", self.dir), {"": pl.custom_path("Switch 2", folder=self.dir)})
        self.assertFalse(pl.svg_path("Switch 2", folder=self.dir).exists())

    def test_taking_a_logo_away_takes_the_vector_too(self):
        pl.save_custom("Switch 2", PNG, folder=self.dir, original=PNG, svg="<svg/>")
        pl.save_custom("Switch 2", PNG, "on-dark", folder=self.dir, svg="<svg/>")
        self.assertEqual(pl.remove_custom("Switch 2", self.dir), 2)
        self.assertEqual(list(self.dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
