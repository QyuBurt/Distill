"""The game page's video snap: the fade and remembered-choice rules (no Qt), and the tile itself (skipped without PySide6)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import PySide6  # noqa: F401
    HAVE_QT = not os.environ.get("DISTILL_SKIP_UI_TESTS")
except ImportError:  # pragma: no cover
    HAVE_QT = False

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from tests import helpers  # noqa: E402,F401
from distill import videosnap as vs  # noqa: E402


class Rules(unittest.TestCase):
    def test_muted_until_the_player_says_otherwise(self):
        self.assertFalse(vs.sound_wanted(None))
        self.assertFalse(vs.sound_wanted(""))
        self.assertFalse(vs.sound_wanted("0"))
        self.assertTrue(vs.sound_wanted(vs.sound_value(True)))
        self.assertFalse(vs.sound_wanted(vs.sound_value(False)))

    def test_fade_runs_from_start_to_end_smoothly(self):
        self.assertEqual(vs.level_at(0, 700, 0.0, 1.0), 0.0)
        self.assertEqual(vs.level_at(700, 700, 0.0, 1.0), 1.0)
        self.assertAlmostEqual(vs.level_at(350, 700, 0.0, 1.0), 0.5)
        self.assertEqual(vs.level_at(999, 700, 0.0, 1.0), 1.0)  # past the end stays at the end
        self.assertEqual(vs.level_at(0, 400, 1.0, 0.0), 1.0)
        self.assertEqual(vs.level_at(400, 400, 1.0, 0.0), 0.0)
        self.assertEqual(vs.level_at(5, 0, 0.3, 0.8), 0.8)  # no length: already over
        steps = [vs.level_at(t, 700, 0.0, 1.0) for t in range(0, 701, 50)]
        self.assertEqual(steps, sorted(steps))

    def test_volume_is_squared_and_clamped(self):
        self.assertEqual(vs.volume_of(1.0), 1.0)
        self.assertAlmostEqual(vs.volume_of(0.5), 0.25)
        self.assertEqual(vs.volume_of(-1), 0.0)
        self.assertEqual(vs.volume_of(2), 1.0)

    def test_part_of_a_sweep_takes_part_of_the_time(self):
        self.assertEqual(vs.fade_ms(1.0, 0.0, 400), 400)
        self.assertEqual(vs.fade_ms(0.5, 0.0, 400), 200)
        self.assertEqual(vs.fade_ms(0.0, 0.0, 400), 0)

    def test_same_video_means_same_file_and_time(self):
        self.assertTrue(vs.same_video(("a.mp4", 1), ("a.mp4", 1)))
        self.assertFalse(vs.same_video(("a.mp4", 1), ("a.mp4", 2)))
        self.assertFalse(vs.same_video(None, None))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed (or DISTILL_SKIP_UI_TESTS is set)")
class Tile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make(self, sound):
        from distill.ui.video_snap import VideoSnapTile
        t = VideoSnapTile(Path("missing.mp4"), ("missing.mp4", 1), sound, 236, 133)
        self.addCleanup(t.deleteLater)
        return t

    def test_starts_muted_unless_sound_was_chosen(self):
        t = self.make(False)
        self.assertFalse(t.sound())
        self.assertTrue(t._audio.isMuted())
        t.start()
        self.assertTrue(t._audio.isMuted())

    def test_unmute_fades_in_and_is_reported_once(self):
        t = self.make(False)
        seen = []
        t.soundChanged.connect(seen.append)
        t.set_sound(True)
        t.set_sound(True)
        self.assertEqual(seen, [True])
        self.assertFalse(t._audio.isMuted())
        self.assertEqual(t._level, 0.0)  # starts silent, rises
        t._fade.setCurrentTime(t._fade.duration())
        self.assertEqual(t._level, 1.0)
        t.set_sound(False)
        t._fade.setCurrentTime(t._fade.duration())
        self.assertTrue(t._audio.isMuted())
        self.assertEqual(seen, [True, False])

    def test_chosen_sound_starts_silent_and_rises(self):
        t = self.make(True)
        t.start()
        self.assertEqual(t._level, 0.0)
        self.assertTrue(t._fade.state() == t._fade.State.Running)

    def test_release_hands_the_sound_on_to_fade_out(self):
        from distill.ui import video_snap as vsn
        t = self.make(True)
        t.start()
        t._fade.stop()
        t._set_level(1.0)
        player = t._player
        t.release()
        t.release()  # twice is harmless
        self.assertEqual(len(vsn._retiring), 1)
        r = next(iter(vsn._retiring))
        self.assertIs(player.parent(), self.app)
        r._anim.setCurrentTime(r._anim.duration() // 2)
        self.assertLess(player.audioOutput().volume(), 1.0)
        self.assertGreater(player.audioOutput().volume(), 0.0)
        r._anim.setCurrentTime(r._anim.duration())
        self.assertEqual(len(vsn._retiring), 0)

    def test_a_muted_tile_lets_go_at_once(self):
        from distill.ui import video_snap as vsn
        t = self.make(False)
        t.start()
        t.release()
        self.assertEqual(len(vsn._retiring), 0)

    def test_pause_button_and_signals(self):
        from PySide6.QtCore import QPointF
        t = self.make(False)
        t.start()
        seen, sounds, expands = [], [], []
        t.pauseChanged.connect(seen.append)
        t.soundOn.connect(lambda: sounds.append(1))
        t.expandRequested.connect(lambda: expands.append(1))
        t.toggle_pause()
        t.toggle_pause()
        self.assertEqual(seen, [True, False])
        self.assertFalse(t.paused())
        t.set_sound(True)
        self.assertEqual(sounds, [1])  # turning the sound on says so (the page fades the soundtrack out)
        t.set_sound(False)
        self.assertEqual(sounds, [1])
        self.assertEqual(t._button_at(t._play_rect().center()), "play")
        self.assertEqual(t._button_at(t._button_rect().center()), "sound")
        self.assertEqual(t._button_at(QPointF(118, 60)), "")

    def test_a_tile_that_starts_with_sound_says_so(self):
        t = self.make(True)
        sounds = []
        t.soundOn.connect(lambda: sounds.append(1))
        t.start()
        t.start()
        self.assertEqual(sounds, [1])

    def test_a_muted_tile_never_says_its_sound_is_on(self):
        t = self.make(False)
        sounds = []
        t.soundOn.connect(lambda: sounds.append(1))
        t.start()
        self.assertEqual(sounds, [])

    def test_big_view_takes_the_player_and_gives_it_back(self):
        from distill.ui.video_snap import VideoPreview
        t = self.make(False)
        t.start()
        dlg = VideoPreview(None, "Game", t)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.play_btn.toolTip(), "Pause")
        t.toggle_pause()
        self.assertEqual(dlg.play_btn.toolTip(), "Play")  # the big view follows the tile's state
        dlg.sound_btn.click()
        self.assertTrue(t.sound())
        dlg.accept()
        self.assertTrue(t.paused())

    def test_soundtrack_player_fades_out_then_stays_paused(self):
        from PySide6.QtCore import QObject
        from PySide6.QtMultimedia import QMediaPlayer
        from distill.ui import soundtrack_page as sp
        if not sp.AUDIO_OK:
            self.skipTest("no audio in this build")

        class Player:
            paused = 0

            def playbackState(self):
                return QMediaPlayer.PlaybackState.PlayingState

            def pause(self):
                self.paused += 1

        class Output:
            def __init__(self):
                self.volumes = []

            def setVolume(self, v):
                self.volumes.append(v)

        class Host(QObject):
            _st_fade_out_and_pause = sp.SoundtrackMixin._st_fade_out_and_pause

            def __init__(self):
                super().__init__()
                self._st_player, self._st_output, self._st_output_b = Player(), Output(), None
                self.icons = 0

            def _st_is_playing(self):
                return True

            def _st_output_level(self):
                return 0.6

            def _st_sync_icons(self):
                self.icons += 1

        h = Host()
        self.addCleanup(h.deleteLater)
        self.assertTrue(h._st_fade_out_and_pause())
        self.assertFalse(h._st_fade_out_and_pause())  # already on its way out
        anim = h._st_duck
        anim.setCurrentTime(anim.duration() // 2)
        self.assertTrue(0.0 < h._st_output.volumes[-1] < 0.6)
        anim.setCurrentTime(anim.duration())
        self.assertEqual(h._st_player.paused, 1)  # paused, not left playing
        self.assertEqual(h._st_output.volumes[-1], 0.6)  # and put back, so Play is at the usual volume
        self.assertIsNone(h._st_duck)

    def test_nothing_playing_means_nothing_to_fade(self):
        from PySide6.QtCore import QObject
        from distill.ui import soundtrack_page as sp
        if not sp.AUDIO_OK:
            self.skipTest("no audio in this build")

        class Host(QObject):
            _st_fade_out_and_pause = sp.SoundtrackMixin._st_fade_out_and_pause

            def _st_is_playing(self):
                return False

        h = Host()
        self.addCleanup(h.deleteLater)
        self.assertFalse(h._st_fade_out_and_pause())

    def test_refilling_the_row_keeps_a_tile_that_is_already_in_it(self):
        from PySide6.QtWidgets import QLabel
        from distill.ui.games_widgets import HStrip
        strip = HStrip(133)
        self.addCleanup(strip.deleteLater)
        keep, other = QLabel("video"), QLabel("shot")
        strip.set_tiles([keep, other])
        strip.set_tiles([keep, QLabel("another")])
        from shiboken6 import isValid
        self.assertTrue(isValid(keep))
        self.assertIs(strip._lay.itemAt(0).widget(), keep)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_plays_a_real_clip_and_paints_a_frame(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        clip = Path(td.name) / "snap.mp4"
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=15:duration=2",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-pix_fmt", "yuv420p", "-shortest", str(clip)])
        if r.returncode:
            self.skipTest("ffmpeg could not make a clip")
        from PySide6.QtCore import QEventLoop, QTimer
        from distill.ui.video_snap import VideoSnapTile
        t = VideoSnapTile(clip, (str(clip), 1), False, 236, 133)
        self.addCleanup(t.deleteLater)
        # On Windows the decoder holds the temporary MP4 open until detached.
        from PySide6.QtCore import QUrl
        self.addCleanup(t.player().setSource, QUrl())
        self.addCleanup(t.release)
        t.show()
        t.start()
        loop = QEventLoop()
        QTimer.singleShot(2500, loop.quit)
        loop.exec()
        if t._failed:
            self.skipTest("this machine has no working multimedia backend")
        self.assertIsNotNone(t._frame)
        self.assertFalse(t.grab().isNull())


if __name__ == "__main__":
    unittest.main()
