import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from distill import soundtracks as st
from distill import ytmusic as yt

SEARCH = {"entries": [
    {"id": "PLabc", "title": "Chrono Trigger Original Soundtrack", "url": "https://www.youtube.com/playlist?list=PLabc",
     "uploader": "Someone", "playlist_count": 60, "thumbnails": [{"url": "a.jpg", "width": 10, "height": 10}, {"url": "b.jpg", "width": 20, "height": 20}]},
    {"id": "PLabc", "title": "Duplicate", "url": "https://www.youtube.com/playlist?list=PLabc"},
    {"id": "vid1", "title": "A single video", "url": "https://www.youtube.com/watch?v=vid1"},
    "junk"]}
LIST = {"entries": [{"id": "v1", "title": "Opening", "duration": 95.0}, {"id": "v2", "title": "[Private video]"},
                    {"id": "v3", "title": "Peaceful Days"}, {"title": "no id"}]}


def fake(out: str, code: int = 0, err: str = ""):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, code, out, err)
    run.calls = calls
    return run


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch("distill.ytmusic.ytdlp.find_exe", return_value=Path("yt-dlp"))
        p.start()
        self.addCleanup(p.stop)
        yt._STREAMS.clear()

    def test_parse_search_keeps_playlists_once(self):
        albums = yt.parse_search(SEARCH, "Chrono Trigger")
        self.assertEqual([a.ident for a in albums], ["PLabc"])
        self.assertEqual(albums[0].art, "b.jpg")
        self.assertEqual(albums[0].playable, 60)
        self.assertGreater(albums[0].score, 0.5)

    def test_parse_tracks_skips_private_and_idless(self):
        tracks = yt.parse_tracks(LIST)
        self.assertEqual([t.url for t in tracks], ["ytstream:v1", "ytstream:v3"])
        self.assertEqual(tracks[0].seconds, 95)

    def test_search_and_tracks_use_ytdlp(self):
        run = fake(json.dumps(SEARCH))
        albums = yt.YouTubeProvider(run).search("Chrono Trigger (USA)")
        self.assertEqual(len(albums), 1)
        self.assertIn("sp=" + yt.PLAYLISTS_ONLY, run.calls[0][-1])
        self.assertIn("Chrono+Trigger+soundtrack", run.calls[0][-1])
        tracks = yt.YouTubeProvider(fake(json.dumps(LIST))).tracks(albums[0])
        self.assertEqual(len(tracks), 2)
        self.assertEqual(albums[0].cache["tracks"], tracks)

    def test_empty_playlist_is_an_error(self):
        album = st.Album("youtube", "PLx", "T")
        with self.assertRaises(st.LinkError):
            yt.YouTubeProvider(fake(json.dumps({"entries": []}))).tracks(album)

    def test_ytdlp_failure_message(self):
        with self.assertRaises(st.LinkError) as cm:
            yt.YouTubeProvider(fake("", 1, "ERROR: Video unavailable")).search("x")
        self.assertIn("Video unavailable", str(cm.exception))

    def test_stream_url_is_cached(self):
        run = fake("https://audio.example/x.m4a\n")
        self.assertEqual(yt.stream_url("ytstream:v1", run), "https://audio.example/x.m4a")
        yt.stream_url("ytstream:v1", run)
        self.assertEqual(len(run.calls), 1)
        self.assertIn("--no-playlist", run.calls[0])

    def test_resolve_url_routes_youtube(self):
        with mock.patch("distill.ytmusic.stream_url", return_value="https://a/b.m4a") as m:
            self.assertEqual(st.resolve_url("ytstream:v9"), "https://a/b.m4a")
        m.assert_called_once()

    def test_search_providers_needs_ytdlp(self):
        self.assertEqual(st.search_providers()[0].name, "youtube")
        with mock.patch("distill.ytmusic.ytdlp.find_exe", return_value=None):
            self.assertEqual(st.search_providers(), st.DEFAULT_PROVIDERS)

    def test_download_fallback_filters_tracks(self):
        album = st.Album("khinsider", "slug", "Chrono Trigger", "", 1.0)
        tracks = [st.Track("u1", ".mp3", "Opening", 1), st.Track("u2", ".mp3", "Peaceful Days", 2)]
        with mock.patch.object(st.KHInsiderProvider, "search", return_value=[album]), \
                mock.patch.object(st.KHInsiderProvider, "tracks", return_value=tracks), \
                mock.patch.object(st.ArchiveOrgProvider, "search", return_value=[]):
            got, files = st.download_fallback("Chrono Trigger", "Chrono Trigger OST", only=["02 - Peaceful Days"])
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].name.endswith("Peaceful Days.mp3"))
            self.assertEqual(len(st.download_fallback("Chrono Trigger", "x")[1]), 2)
            self.assertIsNone(st.download_fallback("Chrono Trigger", "x", only=["Nothing"]))


if __name__ == "__main__":
    unittest.main()
