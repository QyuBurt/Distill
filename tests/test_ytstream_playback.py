import unittest
from unittest import mock

from distill import soundtracks as st
from distill.mediaqueue import PlayQueue, QueueItem


class YouTubePlaybackTests(unittest.TestCase):
    def test_is_local_path(self):
        for url, expected in (
            ("ytstream:abc", False),
            ("ytstream:v1", False),
            ("ytstream:dQw4w9WgXcQ", False),
            ("ytstream:a-b_c", False),
            ("ytstream:theme.mp3", True),
            ("ytstream:my song", True),
            ("ytstream:music/Soundtracks/Album/01.mp3", True),
            (r"ytstream:music\a.mp3", True),
            ("ytstream:", True),
            ("YTSTREAM:abc", True),
            ("https://x/y.m4a", False),
            ("http://x", False),
            ("HTTPS://x/y.m4a", False),
            (r"C:\music\a.mp3", True),
            ("/home/u/a.mp3", True),
            ("", False),
        ):
            with self.subTest(url=url):
                self.assertIs(st.is_local_path(url), expected)

    def test_youtube_playback_starts_stream_worker(self):
        from distill.ui import soundtrack_page

        url = "ytstream:abc"
        queue = PlayQueue()
        queue.set([QueueItem("Track", "Album", url, "", "youtube", "PLabc", 0)])
        window = mock.Mock(pq=queue, _st_queue=queue.items, _st_stream_token=0)
        window.st_quality.currentData.return_value = "best"
        window.media_store.cache_path.return_value = None
        window._gp.return_value.take.return_value = None  # nothing was got ready ahead: the track is looked up and streamed

        with mock.patch.object(soundtrack_page.motion, "slide"), mock.patch.object(soundtrack_page.threading, "Thread") as thread:
            soundtrack_page.SoundtrackMixin._st_play_index(window, queue.current_index)

        window._st_start_stream.assert_not_called()
        thread.assert_called_once_with(target=window._st_stream_worker, args=(1, 0, url, "best"), daemon=True)
        thread.return_value.start.assert_called_once_with()
