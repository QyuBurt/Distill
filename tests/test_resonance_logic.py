"""The parts of the Resonance rework that need no Qt: ytmusicapi songs / top result / artist page / charts / moods,
what Home is made from, the unified Library, and the remembered answers."""
import unittest
from unittest import mock

from distill import homefeed, libraryview, ytartists
from distill import soundtracks as st
from distill.mediastore import LibraryEntry, MediaStore
from tests.helpers import TempDirTest


def entry(source, ident, title, detail="", n=0):
    return LibraryEntry(n, source, ident, title, detail, "", 0, "", 0, 0.0, 0.0, 0, False)


SONG_ROWS = [
    {"videoId": "aaaaaaaaaaa", "title": "Chicago Style", "artists": [{"name": "Djo"}], "duration": "3:20",
     "thumbnails": [{"url": "https://lh3.googleusercontent.com/x=w60-h60-l90-rj"}, {"url": "https://lh3.googleusercontent.com/x=w120-h120-l90-rj"}]},
    {"videoId": "aaaaaaaaaaa", "title": "Duplicate", "artists": []},
    {"title": "No id"},
    {"videoId": "bbbbbbbbbbb", "title": "Gone", "isAvailable": False},
    {"videoId": "ccccccccccc", "title": "End Of Beginning", "artists": [{"name": "Djo"}, {"name": "Guest"}], "duration_seconds": 159},
]


class TestSongs(unittest.TestCase):
    def test_songs_become_albums_of_one_track(self):
        out = ytartists.parse_songs(SONG_ROWS)
        self.assertEqual([(a.provider, a.ident, a.title, a.detail) for a in out], [
            ("youtube", "v:aaaaaaaaaaa", "Chicago Style", "Song  \u00b7  Djo  \u00b7  3:20"),
            ("youtube", "v:ccccccccccc", "End Of Beginning", "Song  \u00b7  Djo, Guest  \u00b7  2:39")])
        self.assertTrue(all(a.playable == 1 for a in out))

    def test_a_songs_tiny_cover_is_asked_for_bigger(self):
        self.assertEqual(ytartists.parse_songs(SONG_ROWS)[0].art, "https://lh3.googleusercontent.com/x=w544-h544-l90-rj")
        self.assertEqual(ytartists.sharper("https://example.invalid/a.jpg"), "https://example.invalid/a.jpg")
        self.assertEqual(ytartists.sharper("https://i.ytimg.com/vi/x/hq.jpg?sqp=w120-h120"), "https://i.ytimg.com/vi/x/hq.jpg?sqp=w120-h120")

    def test_an_artists_square_picture_is_asked_for_bigger_too(self):
        self.assertEqual(ytartists.sharper("https://yt3.ggpht.com/abc=s88-c-k-c0x00ffffff-no-rj"),
                         "https://yt3.ggpht.com/abc=s544-c-k-c0x00ffffff-no-rj")

    def test_limit(self):
        rows = [{"videoId": f"{i:011d}", "title": f"s{i}"} for i in range(30)]
        self.assertEqual(len(ytartists.parse_songs(rows, 5)), 5)

    def test_song_artist_and_subtitle(self):
        song = ytartists.parse_songs(SONG_ROWS)[0]
        self.assertEqual(ytartists.song_artist(song), "Djo")
        self.assertEqual(ytartists.song_artist(st.Album("youtube", "PL1", "x", "Album")), "")
        self.assertEqual(homefeed.subtitle_of(song.title, song.provider, song.ident, song.detail), "Djo")
        self.assertEqual(homefeed.subtitle_of("Alpha", "khinsider", "u", "Switch"), "Alpha")

    def test_provider_asks_for_the_songs_filter(self):
        client = mock.Mock()
        client.search.return_value = SONG_ROWS
        out = ytartists.ArtistProvider(client).search_songs("djo", 8)
        client.search.assert_called_once_with("djo", filter="songs", limit=8)
        self.assertEqual(len(out), 2)


class TestTopResult(unittest.TestCase):
    def rows(self, **top):
        return [{"category": "Songs", "resultType": "song", "videoId": "zzzzzzzzzzz", "title": "Not top"},
                {"category": "Top result", **top}]

    def test_an_artist(self):
        top = ytartists.parse_top_result(self.rows(resultType="artist", artist="Djo", browseId="UC1", thumbnails=[{"url": "a.jpg"}]))
        self.assertEqual((top.kind, top.artist.ident, top.artist.name), ("artist", "UC1", "Djo"))

    def test_a_song_or_a_video(self):
        for kind in ("song", "video"):
            top = ytartists.parse_top_result(self.rows(resultType=kind, videoId="aaaaaaaaaaa", title="T", artists=[{"name": "A"}]))
            self.assertEqual((top.kind, top.album.ident), ("song", "v:aaaaaaaaaaa"))

    def test_an_album(self):
        top = ytartists.parse_top_result(self.rows(resultType="album", playlistId="OLAK5uy_x", title="Alpha", type="Album",
                                                   artists=[{"name": "Djo"}], year="2022"))
        self.assertEqual((top.kind, top.album.ident, top.album.provider), ("album", "OLAK5uy_x", "ytmusic"))

    def test_nothing_usable(self):
        self.assertIsNone(ytartists.parse_top_result(self.rows(resultType="playlist", title="List", browseId="VLPL1")))
        self.assertIsNone(ytartists.parse_top_result([{"category": "Songs", "resultType": "song"}]))
        self.assertIsNone(ytartists.parse_top_result([]))


class TestArtistPage(unittest.TestCase):
    DATA = {"name": "Djo", "description": " Joe Keery's band. ", "subscribers": "1.2M", "views": "40M views",
            "thumbnails": [{"url": "s.jpg"}, {"url": "banner.jpg"}],
            "songs": {"results": SONG_ROWS},
            "related": {"results": [{"browseId": "UC2", "title": "Other", "subscribers": "10K", "thumbnails": [{"url": "o.jpg"}]},
                                    {"title": "no id"}]},
            "albums": {"results": [{"title": "Decide", "audioPlaylistId": "OLAK5uy_d", "browseId": "MPREb_d", "year": "2022"}]},
            "singles": {"results": []}}

    def test_one_call_gives_every_shelf(self):
        client = mock.Mock()
        client.get_artist.return_value = self.DATA
        page = ytartists.ArtistProvider(client).artist_page("UC1")
        client.get_artist.assert_called_once_with("UC1")
        self.assertEqual((page.name, page.description, page.subscribers, page.art), ("Djo", "Joe Keery's band.", "1.2M", "banner.jpg"))
        self.assertEqual([s.title for s in page.songs], ["Chicago Style", "End Of Beginning"])
        self.assertEqual([a.ident for a in page.albums], ["OLAK5uy_d"])
        self.assertEqual([(a.ident, a.name, a.subtitle) for a in page.similar], [("UC2", "Other", "10K")])

    def test_a_failed_album_list_is_noted_and_the_rest_still_shows(self):
        data = {**self.DATA, "albums": {"browseId": "B", "params": "P", "results": self.DATA["albums"]["results"]}}
        client = mock.Mock()
        client.get_artist.return_value = data
        client.get_artist_albums.side_effect = RuntimeError("boom")
        page = ytartists.ArtistProvider(client).artist_page("UC1")
        self.assertEqual([a.ident for a in page.albums], ["OLAK5uy_d"])
        self.assertIn("Couldn't load the full album list", page.notes)

    def test_an_error_is_a_link_error(self):
        client = mock.Mock()
        client.get_artist.side_effect = RuntimeError("down")
        with self.assertRaises(ytartists.LinkError):
            ytartists.ArtistProvider(client).artist_page("UC1")

    def test_artist_records_round_trip(self):
        artist = ytartists.Artist("UC1", "Djo", "a.jpg", "1.2M")
        album = ytartists.artist_album(artist)
        self.assertEqual((album.provider, album.ident, album.title), ("youtube-artist", "UC1", "Djo"))
        self.assertEqual(ytartists.as_artist(album), artist)


class TestExplore(unittest.TestCase):
    def test_charts_read_whatever_sections_exist(self):
        data = {"videos": {"items": [{"videoId": "aaaaaaaaaaa", "title": "Hit", "thumbnails": []}]},
                "artists": {"items": [{"browseId": "UC1", "title": "Star", "subscribers": "1M", "thumbnails": [{"url": "s.jpg"}]},
                                      {"title": "no id"}]},
                "genres": [{"title": "Pop", "playlistId": "PLpop"}]}
        charts = ytartists.parse_charts(data)
        self.assertEqual([a.ident for a in charts.songs], ["v:aaaaaaaaaaa"])
        self.assertEqual([a.name for a in charts.artists], ["Star"])
        self.assertEqual([(a.provider, a.ident) for a in charts.lists], [("youtube", "PLpop")])
        empty = ytartists.parse_charts({})
        self.assertEqual((empty.songs, empty.artists, empty.lists), ([], [], []))
        self.assertEqual(ytartists.parse_charts(None).songs, [])

    def test_moods(self):
        data = {"Moods & moments": [{"title": "Chill", "params": "p1"}, {"title": "", "params": "p"}], "Genres": [], "Bad": None}
        self.assertEqual(ytartists.parse_moods(data), [("Moods & moments", [("Chill", "p1")])])

    def test_mood_playlists_drop_albums_and_channels(self):
        rows = [{"title": "Calm", "playlistId": "RDCLAK5uy_x"}, {"title": "VL one", "browseId": "VLPL9"},
                {"title": "album", "browseId": "MPREb_1"}, {"title": "chan", "browseId": "UC1"}, {"title": "", "playlistId": "PL1"}]
        self.assertEqual([a.ident for a in ytartists.parse_playlists(rows)], ["RDCLAK5uy_x", "PL9"])


class TestRemembered(TempDirTest):
    def setUp(self):
        super().setUp()
        self.store = MediaStore(self.tmp / "m.db")
        self.addCleanup(self.store.close)

    def test_the_second_ask_comes_from_the_store(self):
        calls = []
        compute = lambda: calls.append(1) or [st.Album("youtube", "v:1", "S", "Song", 1.0)]  # noqa: E731
        for _ in range(2):
            out = ytartists.remembered(self.store, "k", 60, compute, st._albums_to_json, st._albums_from_json)
        self.assertEqual((len(calls), out[0].ident), (1, "v:1"))

    def test_bypass_asks_again_and_replaces(self):
        n = []
        compute = lambda: [st.Album("youtube", f"v:{len(n.append(1) or n)}", "S", "Song", 1.0)]  # noqa: E731
        ytartists.remembered(self.store, "k", 60, compute, st._albums_to_json, st._albums_from_json)
        again = ytartists.remembered(self.store, "k", 60, compute, st._albums_to_json, st._albums_from_json, bypass=True)
        self.assertEqual(again[0].ident, "v:2")
        kept = ytartists.remembered(self.store, "k", 60, compute, st._albums_to_json, st._albums_from_json)
        self.assertEqual(kept[0].ident, "v:2")

    def test_an_empty_answer_is_not_kept(self):
        calls = []
        for _ in range(2):
            ytartists.remembered(self.store, "k", 60, lambda: calls.append(1) or [], st._albums_to_json, st._albums_from_json)
        self.assertEqual(len(calls), 2)

    def test_a_damaged_entry_is_asked_for_again(self):
        self.store.web_put("k", [{"nonsense": True}])
        out = ytartists.remembered(self.store, "k", 60, lambda: [st.Album("youtube", "v:9", "S", "Song", 1.0)], st._albums_to_json,
                                   st._albums_from_json)
        self.assertEqual(out[0].ident, "v:9")

    def test_fetch_posts_cached_artist_page(self):
        page = ytartists.ArtistPage("UC1", "Djo", songs=[st.Album("youtube", "v:1", "S", "Song", 1.0)])
        posted = []
        with mock.patch.object(ytartists.ArtistProvider, "artist_page", return_value=page) as ask:
            ytartists.fetch(posted.append, 1, "page", "UC1", store=self.store)
            ytartists.fetch(posted.append, 2, "page", "UC1", store=self.store)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual([p[0] for p in posted], ["ar_page", "ar_page"])
        self.assertEqual(posted[1][2].songs[0].ident, "v:1")

    def test_fetch_reports_an_error_as_text(self):
        posted = []
        with mock.patch.object(ytartists.ArtistProvider, "search_songs", side_effect=ytartists.LinkError("offline")):
            ytartists.fetch(posted.append, 3, "songs", "djo", store=self.store)
        self.assertEqual(posted[0][:3], ("ar_songs", 3, None))
        self.assertIn("offline", posted[0][3])

    def test_top_result_none_is_remembered_as_none(self):
        posted = []
        with mock.patch.object(ytartists.ArtistProvider, "top_result", return_value=None) as ask:
            for token in (1, 2):
                ytartists.fetch(posted.append, token, "top", "zzz", store=self.store)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual([p[2] for p in posted], [None, None])


class TestHomeFeed(unittest.TestCase):
    def play(self, detail, source="ytmusic", ident="x"):
        return st.Album(source, ident, "T", detail)

    def test_artist_of_each_kind_of_detail(self):
        self.assertEqual(homefeed.artist_of(self.play("Djo  \u00b7  Album  \u00b7  2019")), "Djo")
        self.assertEqual(homefeed.artist_of(self.play("Song  \u00b7  Djo  \u00b7  3:20", "youtube", "v:1")), "Djo")
        for none in ("Song  \u00b7  3:20", "Album  \u00b7  12 tracks", "2019", "EP", ""):
            self.assertEqual(homefeed.artist_of(self.play(none, "youtube")), "", none)
        self.assertEqual(homefeed.artist_of(self.play("Switch  \u00b7  2019", "khinsider")), "")

    def test_top_artists_by_plays_then_recency(self):
        plays = [self.play("Beta  \u00b7  Album"), self.play("Alpha  \u00b7  Album"), self.play("alpha  \u00b7  Single"),
                 self.play("Gamma  \u00b7  EP"), self.play("Switch", "khinsider")]
        self.assertEqual(homefeed.top_artists(plays, 3), [("Alpha", 2), ("Beta", 1), ("Gamma", 1)])

    def test_interleave_takes_turns_and_skips_known(self):
        a = [st.Album("ytmusic", f"a{i}", f"A{i}", "") for i in range(3)]
        b = [st.Album("ytmusic", f"b{i}", f"B{i}", "") for i in range(2)]
        out = homefeed.interleave([a, b], 4, skip={("ytmusic", "a1")})
        self.assertEqual([x.ident for x in out], ["a0", "b0", "a2", "b1"])

    def test_more_from_leaves_out_what_was_played_and_caps_each_artist(self):
        mk = lambda who, n: [st.Album("ytmusic", f"{who}{i}", f"{who}{i}", "") for i in range(n)]  # noqa: E731
        out = homefeed.more_from({"A": mk("a", 9), "B": mk("b", 1)}, {("ytmusic", "a0")}, per_artist=2, limit=10)
        self.assertEqual([x.ident for x in out], ["a1", "b0", "a2"])

    def test_newest_first_is_stable(self):
        mk = lambda i, d: st.Album("ytmusic", i, i, d)  # noqa: E731
        out = homefeed.newest_first([mk("a", "Album  \u00b7  2019"), mk("b", "Single"), mk("c", "Album  \u00b7  2022"), mk("d", "EP")])
        self.assertEqual([x.ident for x in out], ["c", "a", "b", "d"])


class TestRecentPlays(TempDirTest):
    def test_one_entry_per_play_newest_first(self):
        store = MediaStore(self.tmp / "m.db")
        self.addCleanup(store.close)
        a, b = st.Album("ytmusic", "A", "Alpha", "Djo  \u00b7  Album"), st.Album("ytmusic", "B", "Beta", "Other  \u00b7  Album")
        for album, when in ((a, 1.0), (b, 2.0), (a, 3.0)):
            store.record_play(album, 0, when)
        self.assertEqual([x.ident for x in store.recent_plays()], ["A", "B", "A"])
        self.assertEqual([x.ident for x in store.recent_albums()], ["A", "B"])


class TestLibraryView(unittest.TestCase):
    def test_a_saved_copy_and_a_streamed_one_are_one_tile(self):
        entries = [entry("ytmusic", "OLAK1", "Celeste Original Soundtrack", "Lena Raine  \u00b7  Album  \u00b7  2018", 1),
                   entry(st.LOCAL_SOURCE, "/m/celeste", "Celeste", "", 2),
                   entry("khinsider", "k", "Other Game", "Switch  \u00b7  2020", 3)]
        items = libraryview.album_items(entries)
        self.assertEqual([(i.entry.title, i.badge, i.downloadable) for i in items],
                         [("Celeste", "Saved + streaming", False), ("Other Game", "Streaming", True)])
        self.assertEqual(items[0].remotes[0].ident, "OLAK1")

    def test_two_streamed_copies_of_one_release_are_one_tile(self):
        entries = [entry("ytmusic", "OLAK1", "Decide", "Djo  \u00b7  Album", 1), entry("youtube", "PL1", "Decide", "Album", 2)]
        items = libraryview.album_items(entries)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(items[0].remotes), 2)

    def test_songs_are_not_albums(self):
        entries = [entry("youtube", "v:aaaaaaaaaaa", "Chicago Style", "Song  \u00b7  Djo  \u00b7  3:20", 1),
                   entry("ytmusic", "OLAK1", "Decide", "Djo  \u00b7  Album", 2)]
        self.assertEqual([i.entry.title for i in libraryview.album_items(entries)], ["Decide"])
        self.assertEqual([e.title for e in libraryview.song_items(entries)], ["Chicago Style"])

    def test_artists_are_alphabetical_followed_or_not(self):
        entries = [entry("ytmusic", "O1", "A", "Djo  \u00b7  Album", 1), entry("ytmusic", "O2", "B", "Djo  \u00b7  Album", 2),
                   entry("youtube", "v:aaaaaaaaaaa", "S", "Song  \u00b7  Lena Raine  \u00b7  3:00", 3),
                   entry("ytmusic", "O3", "C", "Followed  \u00b7  Album", 4), entry("khinsider", "k", "G", "Switch", 5)]
        followed = [st.Album("youtube-artist", "UC9", "Followed", "Artist", 1.0)]
        out = libraryview.artist_items(entries, followed)
        self.assertEqual([(a.name, a.followed, a.albums) for a in out], [("Djo", False, 2), ("Followed", True, 1), ("Lena Raine", False, 1)])

    def test_alphabetical_order_ignores_case_and_a_leading_the(self):
        followed = [st.Album("youtube-artist", f"UC{i}", name, "Artist", 1.0) for i, name in enumerate(["zebra", "The O'Jays", "Aligns", "bbno$", "Tame Impala"])]
        self.assertEqual([a.name for a in libraryview.artist_items([], followed)], ["Aligns", "bbno$", "The O'Jays", "Tame Impala", "zebra"])

    def test_songs_are_alphabetical(self):
        entries = [entry("youtube", "v:aaaaaaaaaaa", "Zed", "Song", 1), entry("youtube", "v:bbbbbbbbbbb", "apple", "Song", 2)]
        self.assertEqual([e.title for e in libraryview.song_items(entries)], ["apple", "Zed"])


if __name__ == "__main__":
    unittest.main()
