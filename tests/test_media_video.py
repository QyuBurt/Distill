"""The Media tab's Video row: choose a file, remove it, find a trailer (none, one, several), and what Save does with it. Skipped without PySide6."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import PySide6  # noqa: F401
    HAVE_QT = not os.environ.get("DISTILL_SKIP_UI_TESTS")
except ImportError:  # pragma: no cover
    HAVE_QT = False

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from tests import helpers  # noqa: E402,F401
from distill import gamemedia as mm  # noqa: E402
from distill import trailer  # noqa: E402


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class VideoRow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="distill_media_video_")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        p = mock.patch.object(mm, "MEDIA_DIR", self.root / "media")
        p.start()
        self.addCleanup(p.stop)
        (self.root / "media").mkdir()
        self.plan = mm.MediaPlan()
        from distill.ui.games_edit_tabs import MediaTab
        self.tab = MediaTab("g1", lambda: ("NiGHTS into Dreams", "Sega Saturn", "Sega Saturn"), "", {"find": lambda: None, "file": lambda: None, "remove": lambda: None}, self.plan)
        self.addCleanup(self.tab.closing)
        self.tab.show()
        self.clip = self.root / "clip.mp4"
        self.clip.write_bytes(b"v" * 2000)

    def wait_for(self, cond, seconds=3.0):
        from PySide6.QtTest import QTest
        for _ in range(int(seconds * 50)):
            if cond():
                return True
            QTest.qWait(20)
        return cond()

    def text(self):
        return self.tab.video_row.field.text()

    def test_starts_with_none(self):
        self.assertEqual(self.text(), "No video yet")
        self.assertFalse(self.tab.video_row.none_btn.isEnabled())

    def test_choose_a_file(self):
        with mock.patch("distill.ui.games_edit_tabs.QFileDialog.getOpenFileName", return_value=(str(self.clip), "")):
            self.tab.choose_video()
        self.assertEqual(self.plan.video, ("set", str(self.clip)))
        self.assertIn("clip.mp4: saved on Save", self.text())
        self.assertTrue(self.tab.video_row.none_btn.isEnabled())
        self.assertIsNone(mm.cached_video("g1"))  # nothing on disk before Save

    def test_a_file_that_is_not_a_video_is_refused(self):
        bad = self.root / "notes.txt"
        bad.write_text("x")
        with mock.patch("distill.ui.games_edit_tabs.QFileDialog.getOpenFileName", return_value=(str(bad), "")):
            self.tab.choose_video()
        self.assertIsNone(self.plan.video)
        self.assertIn("couldn't be used", self.tab.fetch_note.text())

    def test_cancelling_the_dialog_changes_nothing(self):
        with mock.patch("distill.ui.games_edit_tabs.QFileDialog.getOpenFileName", return_value=("", "")):
            self.tab.choose_video()
        self.assertIsNone(self.plan.video)

    def test_save_keeps_a_copy_and_remove_clears_it(self):
        self.plan.video = ("set", str(self.clip))
        self.assertEqual(mm.apply_plan("g1", self.plan), [])
        self.assertEqual(mm.cached_video("g1").name, "video_g1.mp4")
        self.assertTrue(self.clip.exists())  # the player's own file is left alone
        plan2 = mm.MediaPlan()
        from distill.ui.games_edit_tabs import MediaTab
        tab2 = MediaTab("g1", lambda: ("x", "y", "z"), "", {"find": lambda: None, "file": lambda: None, "remove": lambda: None}, plan2)
        self.addCleanup(tab2.closing)
        self.assertIn("video_g1.mp4", tab2.video_row.field.text())
        tab2.clear_video()
        self.assertEqual(plan2.video, ("clear", ""))
        self.assertIn("Removed on Save", tab2.video_row.field.text())
        mm.apply_plan("g1", plan2)
        self.assertIsNone(mm.cached_video("g1"))

    def test_remove_with_nothing_kept_stages_nothing(self):
        self.tab.clear_video()
        self.assertIsNone(self.plan.video)

    def test_an_empty_plan_means_empty(self):
        self.assertTrue(mm.MediaPlan().empty())
        self.assertFalse(mm.MediaPlan(video=("clear", "")).empty())

    def test_no_trailer_found(self):
        with mock.patch.object(trailer, "find", return_value=[]):
            self.tab.find_video()
            self.assertTrue(self.wait_for(lambda: not self.tab._video_busy))
        self.assertIn("No video snap or trailer was found", self.tab.fetch_note.text())
        self.assertIsNone(self.plan.video)

    def fake_download(self, url, folder, progress=None, stop=None, **kw):
        progress(0.5, "Downloading the trailer... 1 MB")
        out = folder / "trailer.mp4"
        out.write_bytes(b"t" * 30_000)
        return out

    def test_one_trailer_is_fetched_and_saved_with_the_rest(self):
        with mock.patch.object(trailer, "find", return_value=["https://www.youtube.com/watch?v=abc"]), \
                mock.patch.object(trailer, "download", side_effect=self.fake_download):
            self.tab.find_video()
            self.assertTrue(self.wait_for(lambda: self.plan.video is not None))
        op, src = self.plan.video
        self.assertEqual(op, "set")
        self.assertTrue(trailer.is_temp(src))
        self.assertIn("Video (YouTube): saved on Save", self.text())
        self.assertFalse(self.tab._video_busy)
        self.assertEqual(mm.apply_plan("g1", self.plan), [])
        self.assertEqual(mm.cached_video("g1").read_bytes(), b"t" * 30_000)
        self.assertFalse(Path(src).parent.exists())  # the download's temporary folder is gone

    def test_several_trailers_are_offered_and_the_one_picked_is_fetched(self):
        urls = ["https://www.youtube.com/watch?v=a", "https://cdn.akamai.steamstatic.com/x/movie_max.mp4"]
        shown = []

        class FakeMenu:
            def __init__(self, parent=None):
                self.actions = []

            def addAction(self, text, fn):
                self.actions.append((text, fn))

            def exec(self, pos):
                shown.extend(t for t, _f in self.actions)
                self.actions[1][1]()  # the player picks the second

        with mock.patch.object(trailer, "find", return_value=urls), mock.patch("distill.ui.games_edit_tabs.QMenu", FakeMenu), \
                mock.patch.object(trailer, "download", side_effect=self.fake_download):
            self.tab.find_video()
            self.assertTrue(self.wait_for(lambda: self.plan.video is not None))
        self.assertEqual(shown, ["Trailer 1 (YouTube)", "Trailer 2 (Steam)"])
        self.assertIn("Video (Steam)", self.text())

    def test_a_video_snap_is_always_offered_as_a_choice_even_when_alone(self):
        url = "https://files2.emumovies.com/Official/Video%20Snaps%20(HD)/Sega%20Genesis/Sonic.mp4"
        shown = []

        class FakeMenu:
            def __init__(self, parent=None):
                self.actions = []

            def addAction(self, text, fn):
                self.actions.append((text, fn))

            def exec(self, pos):
                shown.extend(t for t, _f in self.actions)
                self.actions[0][1]()

        with mock.patch.object(trailer, "find", return_value=[url]), mock.patch("distill.ui.games_edit_tabs.QMenu", FakeMenu), \
                mock.patch.object(trailer, "download", side_effect=self.fake_download):
            self.tab.find_video()
            self.assertTrue(self.wait_for(lambda: self.plan.video is not None))
        self.assertEqual(shown, ["EmuMovies HD"])

    def test_a_failed_download_says_why_and_leaves_nothing_behind(self):
        made = []

        def boom(url, folder, *a, **k):
            made.append(folder)
            raise trailer.TrailerError("The trailer couldn't be fetched (Video unavailable).")

        with mock.patch.object(trailer, "find", return_value=["https://youtu.be/abc"]), mock.patch.object(trailer, "download", side_effect=boom):
            self.tab.find_video()
            self.assertTrue(self.wait_for(lambda: bool(made) and not self.tab._video_busy))
        self.assertIn("Video unavailable", self.tab.fetch_note.text())
        self.assertIsNone(self.plan.video)
        self.assertFalse(made[0].exists())

    def test_a_replaced_trailer_discards_the_one_before(self):
        folder = trailer.make_temp()
        first = folder / "trailer.mp4"
        first.write_bytes(b"x" * 20_000)
        self.tab._stage_video(("set", str(first)), "Video (YouTube)")
        with mock.patch("distill.ui.games_edit_tabs.QFileDialog.getOpenFileName", return_value=(str(self.clip), "")):
            self.tab.choose_video()
        self.assertFalse(folder.exists())
        self.assertEqual(self.plan.video, ("set", str(self.clip)))


if __name__ == "__main__":
    unittest.main()
