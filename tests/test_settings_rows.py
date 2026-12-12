"""The building blocks of the Resonance settings page: sections, rows, symbol buttons, the usage meter and the choice strip."""
from __future__ import annotations

import os
import sys
import unittest

try:
    import PySide6  # noqa: F401
    HAVE_QT = not os.environ.get("DISTILL_SKIP_UI_TESTS")  # set by build_exe.bat and CI where window tests can't run reliably
except ImportError:  # pragma: no cover
    HAVE_QT = False

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests import helpers  # noqa: E402,F401  (keeps every file the app writes out of the real folder)

if HAVE_QT:
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton

    from distill.ui.widgets import StageSwitch, ToolRow

    from distill.ui.settings_rows import (QuietStatus, SettingRow, SettingsSection, UsageMeter, gap, icon_button,
                                          info_mark, lead, set_symbol)

    APP = QApplication.instance() or QApplication([])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class UsageMeterTests(unittest.TestCase):
    def test_it_shows_the_fraction_used_and_never_leaves_the_track(self):
        meter = UsageMeter()
        meter.set_usage(25, 100)
        self.assertAlmostEqual(meter.ratio(), 0.25)
        meter.set_usage(500, 100)
        self.assertEqual(meter.ratio(), 1.0)  # over the allowance still draws a full bar, not a longer one
        meter.set_usage(-5, 100)
        self.assertEqual(meter.ratio(), 0.0)

    def test_no_allowance_means_an_empty_track(self):
        meter = UsageMeter()
        meter.set_usage(40, 0)
        self.assertEqual(meter.ratio(), 0.0)

    def test_it_paints_in_both_looks_without_error(self):
        from distill.ui.theme import T

        meter = UsageMeter()
        meter.resize(300, 5)
        self.addCleanup(T.set_dark, T.dark)  # put the look back whatever happens
        for dark in (True, False):
            T.set_dark(dark)
            for used in (0, 30, 95):
                meter.set_usage(used, 100)
                self.assertFalse(meter.grab().isNull())


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class StageSwitchLookTests(unittest.TestCase):
    def switch(self, n, **kw):
        sw = StageSwitch(**kw)
        for i in range(n):
            sw.addItem(f"Choice {i}", i)
        return sw

    def test_a_few_choices_are_a_segmented_pill_and_many_stay_a_slider(self):
        self.assertTrue(self.switch(2)._track.segmented())
        self.assertTrue(self.switch(4)._track.segmented())
        self.assertFalse(self.switch(5)._track.segmented())  # a scale (1, 2, 4, 8, 16 files at once) keeps its slider
        self.assertFalse(self.switch(3, compact=True)._track.segmented())
        self.assertFalse(StageSwitch()._track.segmented())  # nothing to choose between yet

    def test_both_looks_paint_in_both_themes_and_when_disabled(self):
        from distill.ui.theme import T

        self.addCleanup(T.set_dark, T.dark)
        for n in (1, 3, 5):
            sw = self.switch(n)
            sw.resize(sw.sizeHint())
            sw.show()
            for dark in (True, False):
                T.set_dark(dark)
                for enabled in (True, False):
                    sw.setEnabled(enabled)
                    self.assertFalse(sw.grab().isNull())
            sw.hide()

    def test_choosing_still_behaves_like_a_combo_box(self):
        sw = self.switch(3)
        seen = []
        sw.currentIndexChanged.connect(seen.append)
        sw.setCurrentIndex(2)
        self.assertEqual((sw.currentData(), sw.currentIndex(), seen), (2, 2, [2]))

    def test_a_segmented_pill_sits_at_the_left_under_its_label(self):
        from PySide6.QtCore import Qt

        sw = self.switch(3, describe="below")  # the stacked form the settings pages use
        self.assertTrue(sw._lay.itemAt(0).alignment() & Qt.AlignmentFlag.AlignLeft)
        long = self.switch(6, describe="below")  # a long scale stays centred
        self.assertTrue(long._lay.itemAt(0).alignment() & Qt.AlignmentFlag.AlignHCenter)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class ToolRowTests(unittest.TestCase):
    def test_it_is_one_line_with_symbols_and_the_path_folded_away(self):
        row = ToolRow("CHDMan", 150)
        self.assertTrue(row.path.isHidden())
        self.assertTrue(row.update_btn.isHidden() and row.chip.isHidden() and row.version.isHidden())
        for button in (row.update_btn, row.edit_btn, row.keys_btn, row.path.button):
            self.assertEqual(button.text(), "")
            self.assertTrue(button.toolTip())

    def test_the_path_is_one_click_away_and_still_the_edit_the_app_reads(self):
        row = ToolRow("CHDMan", 150)
        row.path.setText("C:/tools/chdman.exe")  # set from code while hidden, as the detection does
        self.assertEqual(row.path.text(), "C:/tools/chdman.exe")
        row.edit_btn.click()
        self.assertFalse(row.path.isHidden())
        row.edit_btn.click()
        self.assertTrue(row.path.isHidden())

    def test_version_and_update_follow_set_info(self):
        row = ToolRow("CHDMan", 150)
        row.set_info("0.265", False, "Already the newest.")
        self.assertEqual(row.version.text(), "0.265")
        self.assertFalse(row.update_btn.isHidden())
        self.assertFalse(row.update_btn.isEnabled())
        self.assertEqual(row.update_btn.toolTip(), "Already the newest.")
        row.set_info("0.265", True, "Update")
        self.assertTrue(row.update_btn.isEnabled())

    def test_the_github_key_button_asks_to_open_the_keys_page(self):
        row = ToolRow("CHDMan", 150)
        asked = []
        row.keysRequested.connect(lambda: asked.append(True))
        row.keys_btn.click()
        self.assertEqual(asked, [True])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class ButtonAndRowTests(unittest.TestCase):
    def test_an_icon_button_has_no_text_but_a_tooltip_and_a_name(self):
        button = icon_button("trash", "Remove every kept cover", label="Clear covers")
        self.assertEqual(button.text(), "")
        self.assertEqual(button.toolTip(), "Remove every kept cover")
        self.assertEqual(button.accessibleName(), "Clear covers")

    def test_without_a_label_the_name_is_the_tip_minus_trailing_dots(self):
        self.assertEqual(icon_button("download", "Import from YouTube Music...").accessibleName(), "Import from YouTube Music")

    def test_a_symbol_button_can_become_another_one(self):
        button = icon_button("download", "Import from YouTube Music...")
        set_symbol(button, "stop", "Stop the import", danger=True)
        self.assertEqual((button.text(), button.toolTip(), button.accessibleName()), ("", "Stop the import", "Stop the import"))
        set_symbol(button, "download", "Import from YouTube Music...")
        self.assertEqual(button.accessibleName(), "Import from YouTube Music")

    def test_a_row_places_its_parts_and_hides_what_it_was_not_given(self):
        control = QPushButton()
        row = SettingRow("Covers", "41 MB used", controls=(control, gap()))
        self.assertFalse(row.title.isHidden())
        self.assertEqual(row.text.text(), "41 MB used")
        self.assertIs(control.parentWidget(), row)
        bare = SettingRow(text="only words")
        self.assertTrue(bare.title.isHidden())

    def test_a_row_can_use_a_label_the_page_changes_later(self):
        mine = QLabel("")
        row = SettingRow("RomM support", text_label=mine)
        self.assertIs(row.text, mine)
        self.assertFalse(mine.isHidden())  # kept even while empty: the page fills it in as things happen

    def test_a_section_puts_a_hairline_between_rows_only(self):
        section = SettingsSection("Storage", "archive", note="A note.", tools=(icon_button("trash", "Remove"),))
        first, second = SettingRow("One"), SettingRow("Two")
        section.add(first)
        self.assertEqual(section.rows.count(), 1)
        section.add(second)
        self.assertEqual(section.rows.count(), 3)  # row, rule, row
        self.assertEqual(section.card.objectName(), "card")

    def test_a_quiet_status_takes_no_room_until_it_speaks(self):
        status = QuietStatus("")
        self.assertTrue(status.isHidden())
        status.setText("Importing 3 of 9 albums...")
        self.assertFalse(status.isHidden())
        self.assertEqual(status.text(), "Importing 3 of 9 albums...")
        status.setText("")
        self.assertTrue(status.isHidden())

    def test_the_small_helpers_make_what_they_say(self):
        self.assertEqual(lead(QLabel("chip"), 120).width(), 120)
        self.assertEqual(gap(40).width(), 40)
        self.assertEqual(info_mark("About this").toolTip(), "About this")


if __name__ == "__main__":
    unittest.main()
