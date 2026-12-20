import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import gamemedia as gm


class MediaIndexTests(unittest.TestCase):
    def test_one_pass_finds_backdrops_and_videos(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("back_g1.jpg", "back_g2.miss", "video_g1.MP4", "video_g3.txt", "shot_g1_01.jpg"):
                (Path(d) / n).write_bytes(b"x")
            with mock.patch.object(gm, "MEDIA_DIR", Path(d)):
                backs, videos = gm.media_index()
        self.assertEqual(backs, {"g1"})
        self.assertEqual(set(videos), {"g1"})


if __name__ == "__main__":
    unittest.main()
