"""Which pages are kept to a centred column of a respectable width (no Qt needed)."""
from __future__ import annotations

import unittest

from distill.ui.nav import CENTERED_PAGES, NAV_GROUPS, PAGE_COLUMN_WIDTH


class Fill(unittest.TestCase):
    def test_the_scrolling_list_pages_fill_the_window(self):
        from distill.ui.nav import FILL_PAGES

        for key in ("games", "dl", "sound"):
            self.assertIn(key, FILL_PAGES)
        self.assertNotIn("convert", FILL_PAGES)  # (the hub is a form: as tall as its cards)


class Centered(unittest.TestCase):
    def test_every_tool_and_files_and_torrents_are_centred(self):
        groups = dict(NAV_GROUPS)
        for key, _title in (*groups["TOOLS"], *groups["DOWNLOADS"]):
            self.assertIn(key, CENTERED_PAGES)
        for key in ("chd", "cso", "dl", "convert"):
            self.assertIn(key, CENTERED_PAGES)

    def test_every_organise_page_is_centred_too(self):
        organise = dict(NAV_GROUPS)["ORGANISE LIBRARY"]
        self.assertTrue(organise)
        for key, _title in organise:
            self.assertIn(key, CENTERED_PAGES)

    def test_settings_use_the_same_column_as_the_tools(self):
        try:
            from distill.ui.widgets import SETTINGS_WIDTH
        except ImportError:  # (no Qt here: the pure-Python tests of this file still run)
            self.skipTest("PySide6 is not installed")
        self.assertEqual(SETTINGS_WIDTH, PAGE_COLUMN_WIDTH)

    def test_the_list_and_grid_pages_use_the_whole_width(self):
        for key in ("games", "recomps", "emus", "sound"):
            self.assertNotIn(key, CENTERED_PAGES)

    def test_the_column_is_wide_enough_for_two_columns_of_cards(self):
        self.assertGreaterEqual(PAGE_COLUMN_WIDTH, 1100)


if __name__ == "__main__":
    unittest.main()
