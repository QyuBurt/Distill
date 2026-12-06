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


CHANNELS = {"entries": [
    {"id": "UCaaa", "title": "Djo - Topic", "channel_follower_count": 1200, "thumbnails": [{"url": "//yt3.example/a.jpg", "width": 1, "height": 1}]},
    {"id": "UCbbb", "title": "Djo", "channel_follower_count": 50},
    {"id": "UCaaa", "title": "dup"}, {"id": "notchannel", "title": "x"}]}
RELEASES = {"entries": [
    {"id": "OLAK5a", "title": "Album - DECIDE", "url": "https://www.youtube.com/playlist?list=OLAK5a", "playlist_count": 13},
    {"id": "OLAK5b", "title": "Potion - Single", "url": "https://www.youtube.com/playlist?list=OLAK5b"},
    {"id": "OLAK5c", "title": "Twenty Twenty", "url": "https://www.youtube.com/playlist?list=OLAK5c", "playlist_count": 5},
    {"id": "OLAK5d", "title": "Little Songs (EP)", "url": "https://www.youtube.com/playlist?list=OLAK5d"},
    {"id": "vid", "title": "not a playlist"}]}


VIDEOS = {"entries": [
    {"id": "aaaaaaaaaaa", "title": "Runner live in studio", "channel": "Some Fan", "channel_id": "UCfan", "duration": 200},
    {"id": "bbbbbbbbbbb", "title": "Runner", "channel": "Djo - Topic", "channel_id": "UCtopic", "duration": 259,
     "thumbnails": [{"url": "t.jpg", "width": 1, "height": 1}]},
    {"id": "ccccccccccc", "title": "Gloom", "channel": "Other - Topic", "channel_id": "UCother", "duration": 121},
    {"id": "short", "title": "not an id"}, {"id": "bbbbbbbbbbb", "title": "dup"}]}


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        yt._VIDEO_MEMO.clear()
        p = mock.patch("distill.ytmusic.ytdlp.find_exe", return_value=Path("yt-dlp"))
        p.start()
        self.addCleanup(p.stop)
        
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
        urls = [c[-1] for c in run.calls]
        self.assertEqual(len(urls), 2)
        self.assertTrue(all("sp=" + yt.PLAYLISTS_ONLY in u for u in urls))
        self.assertTrue(any("search_query=Chrono+Trigger&" in u for u in urls))
        self.assertTrue(any("Chrono+Trigger+soundtrack" in u for u in urls))
        tracks = yt.YouTubeProvider(fake(json.dumps(LIST))).tracks(albums[0])
        self.assertEqual(len(tracks), 2)
        self.assertEqual(albums[0].cache["tracks"], tracks)

    def test_search_keeps_unrelated_titles_and_merges(self):
        data = {"entries": [{"id": "PLx", "title": "Vibe Your Reality (EP)", "url": "https://www.youtube.com/playlist?list=PLx"},
                            {"id": "PLy", "title": "Totally Different Name", "url": "https://www.youtube.com/playlist?list=PLy"}]}
        albums = yt.YouTubeProvider(fake(json.dumps(data))).search("Vibe Your Reality")
        self.assertEqual([a.ident for a in albums], ["PLx", "PLy"])
        self.assertTrue(all(a.score > 0 for a in albums))

    def test_one_failed_query_is_fine_both_failing_is_not(self):
        n = []

        def run(cmd, **kw):
            n.append(1)
            if len(n) == 1:
                return subprocess.CompletedProcess(cmd, 1, "", "ERROR: boom")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(SEARCH), "")
        self.assertEqual(len(yt.YouTubeProvider(run).search("x")), 1)
        with self.assertRaises(st.LinkError):
            yt.YouTubeProvider(fake("", 1, "ERROR: boom")).search("x")

    def test_parse_artists(self):
        artists = yt.parse_artists(CHANNELS)
        self.assertEqual([(a.provider, a.ident, a.title) for a in artists], [(yt.ARTIST, "UCaaa", "Djo")])  # the plain "Djo" channel adds nothing
        self.assertTrue(artists[0].detail.startswith("Artist"))
        self.assertEqual(artists[0].art, "https://yt3.example/a.jpg")

    def test_release_kinds_and_split(self):
        self.assertEqual(yt.release_kind("Album - DECIDE"), ("DECIDE", "Album"))
        self.assertEqual(yt.release_kind("Potion - Single"), ("Potion", "Single"))
        self.assertEqual(yt.release_kind("Little Songs (EP)"), ("Little Songs", "EP"))
        self.assertEqual(yt.release_kind("X", 2), ("X", "Single"))
        self.assertEqual(yt.release_kind("X", 5), ("X", "EP"))
        self.assertEqual(yt.release_kind("X", 12), ("X", "Album"))
        self.assertEqual(yt.release_kind("X"), ("X", "Album"))
        albums = yt.parse_releases(RELEASES)
        self.assertEqual([a.ident for a in albums], ["OLAK5a", "OLAK5b", "OLAK5c", "OLAK5d"])
        full, small = yt.split_releases(albums)
        self.assertEqual([a.title for a in full], ["DECIDE"])
        self.assertEqual([a.title for a in small], ["Potion", "Twenty Twenty", "Little Songs"])

    def test_releases_falls_back_to_playlists_tab(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[-1])
            if cmd[-1].endswith("/releases"):
                return subprocess.CompletedProcess(cmd, 1, "", "ERROR: no tab")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(RELEASES), "")
        self.assertEqual(len(yt.YouTubeProvider(run).releases("UCaaa")), 4)
        self.assertTrue(calls[0].endswith("/releases") and calls[1].endswith("/playlists"))

    def test_releases_falls_back_to_the_home_page_of_a_topic_channel(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[-1])
            if cmd[-1].endswith("/releases") or cmd[-1].endswith("/playlists"):
                return subprocess.CompletedProcess(cmd, 1, "", "ERROR: This channel does not have a playlists tab")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(RELEASES), "")
        self.assertEqual(len(yt.YouTubeProvider(run).releases("UCtopic")), 4)
        self.assertEqual(calls[-1], "https://www.youtube.com/channel/UCtopic")

    def test_releases_error_names_every_tab(self):
        with self.assertRaises(st.LinkError) as cm:
            yt.YouTubeProvider(fake("", 1, "ERROR: nope")).releases("UC1")
        self.assertTrue(all(w in str(cm.exception) for w in ("releases:", "playlists:", "home:")))

    def test_topic_channels_are_listed_first(self):
        data = {"entries": [{"id": "UC1", "title": "Owane"}, {"id": "UC2", "title": "Owane - Topic"}]}
        self.assertEqual([a.ident for a in yt.parse_artists(data)], ["UC2"])  # the plain channel of the same name is dropped
        data["entries"].append({"id": "UC3", "title": "Someone Else"})
        self.assertEqual([a.ident for a in yt.parse_artists(data)], ["UC2", "UC3"])

    def test_artist_search_uses_channel_filter(self):
        run = fake(json.dumps(CHANNELS))
        self.assertEqual(len(yt.YouTubeProvider(run).artists("Djo")), 1)
        self.assertIn("sp=" + yt.CHANNELS_ONLY, run.calls[0][-1])

    def test_official_albums_rank_above_playlists(self):
        data = {"entries": [
            {"id": "PLuser", "title": "Djo DECIDE playlist", "url": "https://www.youtube.com/playlist?list=PLuser", "uploader": "Fan"},
            {"id": "OLAK5uy_x", "title": "DECIDE", "url": "https://www.youtube.com/playlist?list=OLAK5uy_x",
             "uploader": "Djo - Topic", "playlist_count": 13}]}
        albums = yt.parse_search(data, "Djo")
        self.assertEqual([a.ident for a in albums], ["OLAK5uy_x", "PLuser"])
        self.assertGreater(albums[0].score, albums[1].score)
        self.assertEqual(albums[0].detail, "Album \u00b7 Djo \u00b7 13 tracks")

    def test_search_puts_official_first_across_both_queries(self):
        n = []

        def run(cmd, **kw):
            n.append(1)
            entry = ({"id": "PLuser", "title": "Djo", "url": "https://www.youtube.com/playlist?list=PLuser"} if "soundtrack" not in cmd[-1]
                     else {"id": "OLAK5uy_x", "title": "Djo", "url": "https://www.youtube.com/playlist?list=OLAK5uy_x"})
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"entries": [entry]}), "")
        self.assertEqual([a.ident for a in yt.YouTubeProvider(run).search("Djo")], ["OLAK5uy_x", "PLuser"])

    def test_check_new_only_reports_releases_after_the_first_look(self):
        import tempfile
        from distill.mediastore import MediaStore
        artist = st.Album(yt.ARTIST, "UC1", "Djo", "", 1.0)
        first = [st.Album("youtube", "OLAK1", "DECIDE", "Album", 1.0)]
        later = first + [st.Album("youtube", "OLAK2", "New One", "Single", 1.0)]
        with tempfile.TemporaryDirectory() as d:
            store = MediaStore(Path(d) / "m.db")
            self.addCleanup(store.close)
            now = {"v": first}
            nap = lambda _s: None
            self.assertEqual(yt.check_new(store, [artist], lambda _c: now["v"], 0, nap), [])  # baseline
            store.web_put("artist_rel:UC1", [])  # the cached list is stale: fetch again
            now["v"] = later
            self.assertEqual([a.ident for a in yt.check_new(store, [artist], lambda _c: now["v"], 0, nap)], ["OLAK2"])
            yt.mark_seen(store, artist, later)
            store.web_put("artist_rel:UC1", [])
            self.assertEqual(yt.check_new(store, [artist], lambda _c: now["v"], 0, nap), [])

    def test_check_new_skips_an_artist_that_fails(self):
        import tempfile
        from distill.mediastore import MediaStore

        def boom(_c):
            raise st.LinkError("nope")
        with tempfile.TemporaryDirectory() as d:
            store = MediaStore(Path(d) / "m.db")
            self.addCleanup(store.close)
            self.assertEqual(yt.check_new(store, [st.Album(yt.ARTIST, "UC1", "X", "", 1.0)], boom, 0, lambda _s: None), [])

    def test_parse_songs_puts_topic_uploads_first(self):
        songs = yt.parse_songs(VIDEOS)
        self.assertEqual([a.ident for a in songs], ["v:bbbbbbbbbbb", "v:ccccccccccc", "v:aaaaaaaaaaa"])
        self.assertEqual(songs[0].detail, "Song \u00b7 Djo \u00b7 4:19")
        self.assertEqual(songs[0].art, "t.jpg")
        self.assertTrue(all(yt.is_song(a.ident) for a in songs))

    def test_artists_from_videos_need_a_topic_channel_and_a_matching_name(self):
        found = yt.artists_from_videos(VIDEOS, "Djo")
        self.assertEqual([(a.ident, a.title) for a in found], [("UCtopic", "Djo")])
        self.assertEqual(yt.artists_from_videos(VIDEOS, "Zzz"), [])

    def test_artist_search_adds_artists_with_songs_but_no_playlists(self):
        def run(cmd, **kw):
            url = cmd[-1]
            data = {"entries": []} if "sp=" + yt.CHANNELS_ONLY in url else VIDEOS  # the channel search finds nobody
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")
        found = yt.YouTubeProvider(run).artists("Djo")
        self.assertEqual([a.title for a in found], ["Djo"])

    def test_artist_search_survives_one_half_failing(self):
        def run(cmd, **kw):
            if "sp=" + yt.VIDEOS_ONLY in cmd[-1]:
                return subprocess.CompletedProcess(cmd, 1, "", "ERROR: boom")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(CHANNELS), "")
        self.assertEqual(len(yt.YouTubeProvider(run).artists("Djo")), 1)

    def test_songs_search_and_a_song_is_a_one_track_album(self):
        run = fake(json.dumps(VIDEOS))
        songs = yt.YouTubeProvider(run).songs("Djo Runner")
        self.assertIn("sp=" + yt.VIDEOS_ONLY, run.calls[0][-1])
        tracks = yt.YouTubeProvider(run).tracks(songs[0])
        self.assertEqual([(t.url, t.title) for t in tracks], [("ytstream:bbbbbbbbbbb", "Runner")])

    def test_video_search_is_asked_once_for_songs_and_artists(self):
        run = fake(json.dumps(VIDEOS))
        provider = yt.YouTubeProvider(run)
        provider.songs("Djo")
        provider.songs("Djo")
        self.assertEqual(len(run.calls), 1)

    def test_artist_page_with_no_playlists_shows_songs_from_the_videos_tab(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[-1])
            if cmd[-1].endswith("/videos"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps(VIDEOS), "")
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: no such tab")
        page = yt.YouTubeProvider(run).artist_page("UCtopic")
        full, small, songs = yt.split_all(page)
        self.assertEqual((full, small), ([], []))
        self.assertEqual(len(songs), 3)
        self.assertTrue(calls[-1].endswith("/videos"))

    def test_artist_page_gives_releases_and_songs_together(self):
        mixed = {"entries": RELEASES["entries"][:1] + VIDEOS["entries"][1:2]}
        page = yt.YouTubeProvider(fake(json.dumps(mixed))).artist_page("UC1")
        full, small, songs = yt.split_all(page)
        self.assertEqual(([a.title for a in full], len(small), len(songs)), (["DECIDE"], 0, 1))

    def test_artist_page_of_a_tabless_topic_channel_falls_back_to_search_and_uploads(self):
        found = {"entries": [
            {"id": "OLAK5x", "title": "Minecraft - Volume Alpha", "url": "https://www.youtube.com/playlist?list=OLAK5x",
             "channel_id": "UCtopic", "uploader": "Daniel Rosenfeld - Topic", "playlist_count": 24},
            {"id": "OLAK5y", "title": "Somebody else's album", "url": "https://www.youtube.com/playlist?list=OLAK5y",
             "channel_id": "UCother", "uploader": "Other - Topic", "playlist_count": 10}]}
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[-1])
            url = cmd[-1]
            if "/results?" in url and "sp=" + yt.PLAYLISTS_ONLY in url:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(found), "")
            if "list=UUtopic" in url:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(VIDEOS), "")
            if url.endswith("/channel/UCtopic"):  # the home page answers, with nothing in it
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"entries": []}), "")
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: This channel does not have a tab")
        page = yt.YouTubeProvider(run).artist_page("UCtopic", "Daniel Rosenfeld")
        full, small, songs = yt.split_all(page)
        self.assertEqual([a.title for a in full], ["Minecraft - Volume Alpha"])
        self.assertEqual(len(songs), 3)

    def test_only_channel_matches_by_id_or_by_uploader_name(self):
        data = {"entries": [{"id": "PL1", "channel_id": "UCa"}, {"id": "PL2", "channel_id": "UCb"},
                            {"id": "PL3", "uploader": "Djo - Topic"}, {"id": "PL4", "uploader": "Nope"}]}
        self.assertEqual([e["id"] for e in yt.only_channel(data, "UCa", "Djo")["entries"]], ["PL1", "PL3"])

    def test_artist_page_uses_the_artists_own_channel_when_the_topic_channel_has_no_tabs(self):
        chans = {"entries": [{"id": "UCtopic", "title": "Daniel Rosenfeld - Topic"}, {"id": "UCown", "title": "C418"}]}
        calls = []

        def run(cmd, **kw):
            url = cmd[-1]
            calls.append(url)
            if "sp=" + yt.CHANNELS_ONLY in url:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(chans), "")
            if url.endswith("/channel/UCown/releases"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps(RELEASES), "")
            if url.endswith("/channel/UCown/videos") or "list=UU" in url:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(VIDEOS), "")
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: This channel does not have a tab")
        page = yt.YouTubeProvider(run).artist_page("UCtopic", "Daniel Rosenfeld", "C418")
        full, small, songs = yt.split_all(page)
        self.assertEqual(len(full) + len(small), 4)
        self.assertTrue(any("/channel/UCown/releases" in c for c in calls))

    def test_artist_page_tries_the_handle_of_what_was_typed_and_rejects_someone_elses(self):
        def run_for(owner):
            def run(cmd, **kw):
                url = cmd[-1]
                if url.endswith("/@C418/releases"):
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(dict(RELEASES, channel=owner)), "")
                if "sp=" + yt.CHANNELS_ONLY in url:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"entries": []}), "")
                return subprocess.CompletedProcess(cmd, 1, "", "ERROR: This channel does not have a tab")
            return run
        page = yt.YouTubeProvider(run_for("C418")).artist_page("UCtopic", "Daniel Rosenfeld", "C418")
        self.assertEqual(len(yt.split_all(page)[0]) + len(yt.split_all(page)[1]), 4)
        with self.assertRaises(st.LinkError):  # @C418 belongs to somebody else here: nothing is taken from it
            yt.YouTubeProvider(run_for("Some Gamer")).artist_page("UCtopic", "Daniel Rosenfeld", "C418")

    def test_artist_page_error_when_nothing_loads(self):
        with self.assertRaises(st.LinkError):
            yt.YouTubeProvider(fake("", 1, "ERROR: nope")).artist_page("UC1")

    def test_search_cached_remembers_and_shift_bypasses(self):
        import tempfile
        from distill.mediastore import MediaStore
        with tempfile.TemporaryDirectory() as d:
            store = MediaStore(Path(d) / "m.db")
            self.addCleanup(store.close)
            n = []

            def fetch():
                n.append(1)
                return [st.Album("youtube", f"OLAK{len(n)}", "A", "Album", 1.0)]
            self.assertEqual(yt.search_cached(store, "k", fetch)[0].ident, "OLAK1")
            self.assertEqual(yt.search_cached(store, "k", fetch)[0].ident, "OLAK1")  # remembered
            self.assertEqual(yt.search_cached(store, "k", fetch, bypass=True)[0].ident, "OLAK2")  # Shift: asked again
            self.assertEqual(yt.search_cached(store, "k", fetch)[0].ident, "OLAK2")  # ...and remembered anew
            self.assertEqual(yt.search_cached(store, "empty", lambda: []), [])
            self.assertEqual(len(n), 2)

    def test_empty_playlist_is_an_error(self):
        album = st.Album("youtube", "PLx", "T")
        with self.assertRaises(st.LinkError):
            yt.YouTubeProvider(fake(json.dumps({"entries": []}))).tracks(album)

    def test_ytdlp_failure_message(self):
        with self.assertRaises(st.LinkError) as cm:
            yt.YouTubeProvider(fake("", 1, "ERROR: Video unavailable")).search("x")
        self.assertIn("Video unavailable", str(cm.exception))

    def test_fetch_downloads_once_and_reuses(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch("distill.ytmusic.ytdlp.ffmpeg_found", return_value=True):
            calls = []

            def run(cmd, **kw):
                calls.append(cmd)
                Path(cmd[cmd.index("-o") + 1].replace("%(ext)s", "mp3")).write_bytes(b"x" * 2048)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            path = yt.fetch("ytstream:v1", run, Path(d))
            self.assertTrue(path.endswith("v1.mp3"))
            self.assertEqual(yt.fetch("ytstream:v1", run, Path(d)), path)
            self.assertEqual(len(calls), 1)
            self.assertIn("--no-playlist", calls[0])
            self.assertIn("mp3", calls[0])

    def test_fetch_ignores_a_raw_m4a_when_converting(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch("distill.ytmusic.ytdlp.ffmpeg_found", return_value=True):
            (Path(d) / "v1.m4a").write_bytes(b"x" * 2048)

            def run(cmd, **kw):
                Path(cmd[cmd.index("-o") + 1].replace("%(ext)s", "mp3")).write_bytes(b"x" * 2048)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            self.assertTrue(yt.fetch("ytstream:v1", run, Path(d)).endswith("v1.mp3"))

    def test_fetch_leaves_no_work_folder_and_shares_one_download(self):
        import tempfile
        import threading
        with tempfile.TemporaryDirectory() as d, mock.patch("distill.ytmusic.ytdlp.ffmpeg_found", return_value=True):
            calls = []

            def run(cmd, **kw):
                calls.append(cmd)
                Path(cmd[cmd.index("-o") + 1].replace("%(ext)s", "mp3")).write_bytes(b"x" * 2048)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            out = []
            threads = [threading.Thread(target=lambda: out.append(yt.fetch("ytstream:v7", run, Path(d)))) for _ in range(3)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(set(out)), 1)
            self.assertEqual([p.name for p in Path(d).iterdir()], ["v7.mp3"])

    def test_fetch_without_a_saved_file_is_an_error(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, self.assertRaises(st.LinkError):
            yt.fetch("ytstream:v1", fake(""), Path(d))

    def test_fetch_trims_old_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch.object(yt, "CACHE_KEEP", 2):
            for n in range(4):
                (Path(d) / f"old{n}.m4a").write_bytes(b"x")
            yt._trim(Path(d))
            self.assertEqual(len(list(Path(d).iterdir())), 2)

    def test_resolve_url_routes_youtube(self):
        with mock.patch("distill.ytmusic.fetch", return_value="https://a/b.m4a") as m:
            self.assertEqual(st.resolve_url("ytstream:v9"), "https://a/b.m4a")
        m.assert_called_once()

    def test_youtube_track_is_not_a_local_path(self):
        self.assertFalse(st.is_local_path("ytstream:abc"))
        self.assertTrue(st.is_local_path(r"C:\\music\\a.mp3"))

    def test_search_providers_needs_ytdlp(self):
        self.assertEqual(st.search_providers(), st.DEFAULT_PROVIDERS)  # YouTube's own playlist search is no longer a source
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
