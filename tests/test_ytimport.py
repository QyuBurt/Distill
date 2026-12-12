import tempfile
import unittest
from pathlib import Path
from unittest import mock

from distill import ytartists, ytimport
from distill.mediastore import MediaStore
from distill.soundtracks import Album

HEADER = "Video ID,Song Title,Album Title,Artist Name 1,Artist Name 2,Artist Name 3\n"


def write(folder: Path, body: str) -> Path:
    path = folder / "music_library_songs.csv"
    path.write_text("\ufeff" + HEADER + body, encoding="utf-8")
    return path


class FakeClient:
    """Just enough of ytmusicapi: two songs know their album, the rest do not."""

    def __init__(self):
        self.calls = []

    def get_watch_playlist(self, videoId, limit=1):
        self.calls.append(("watch", videoId))
        known = {"v1": ("MPREb_cur", "Currents", "UCtame", "Tame Impala"), "v2": ("MPREb_cur", "Currents", "UCtame", "Tame Impala"),
                 "vwrong": ("MPREb_hits", "Greatest Hits", "UCtame", "Tame Impala")}
        if videoId not in known:
            return {"tracks": [{"videoId": videoId, "artists": [{"name": "x", "id": None}]}]}
        browse, album, aid, aname = known[videoId]
        return {"tracks": [{"videoId": videoId, "album": {"name": album, "id": browse}, "artists": [{"name": aname, "id": aid}]}]}

    def get_album(self, browse):
        self.calls.append(("album", browse))
        title = {"MPREb_cur": "Currents", "MPREb_hits": "Greatest Hits"}[browse]
        return {"title": title, "type": "Album", "year": "2015", "audioPlaylistId": "OLAK_" + browse,
                "artists": [{"name": "Tame Impala", "id": "UCtame"}], "thumbnails": [{"url": "https://example.invalid/a.jpg"}]}


class FakeProvider:
    def __init__(self):
        self._client = FakeClient()
        self.album_queries, self.artist_queries = [], []

    def _get_client(self):
        return self._client

    def search_albums(self, query, limit=20):
        self.album_queries.append(query)
        if "frozen geometry" in query.lower():
            return [Album("ytmusic", "OLAK_fg", "Frozen Geometry", "Casino Versus Japan  \u00b7  Album  \u00b7  2005", art="x"),
                    Album("ytmusic", "OLAK_other", "Frozen Geometry Remixes", "Someone Else  \u00b7  EP")]
        if "mystery" in query.lower():
            return [Album("ytmusic", "OLAK_near", "Mystery Machine", "Other Band  \u00b7  Album")]
        return []

    def search(self, name, limit=3):
        self.artist_queries.append(name)
        if name == "Tame Impala":
            return [ytartists.Artist("UCother", "Tame Impala Tribute"), ytartists.Artist("UCtame", "Tame Impala", "https://example.invalid/t.jpg")]
        if name == "Casino Versus Japan":
            return [ytartists.Artist("UCcvj", "Casino Versus Japan")]
        if name == "Solo Person":
            return [ytartists.Artist("UCsolo", "Totally Different Name")]
        return []


class TestReading(unittest.TestCase):
    def test_reads_songs_trims_ids_and_keeps_all_artists(self):
        with tempfile.TemporaryDirectory() as td:
            path = write(Path(td), " v1,Let It Happen,Currents,Tame Impala,Kevin Parker,\n,No id,,Solo Person,,\n")
            songs = ytimport.read_songs(path)
        self.assertEqual(songs[0].video, "v1")
        self.assertEqual(songs[0].artists, ("Tame Impala", "Kevin Parker"))
        self.assertEqual((songs[1].album, songs[1].artists), ("", ("Solo Person",)))

    def test_rejects_other_files(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "other.csv"
            path.write_text("a,b\n1,2\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ytimport.read_songs(path)

    def test_plan_groups_by_album_and_main_artist(self):
        songs = [ytimport.Song("v1", "a", "Currents", ("Tame Impala", "Kevin Parker")),
                 ytimport.Song("v2", "b", "currents ", ("tame impala",)),
                 ytimport.Song("v3", "c", "Greatest Hits", ("Queen",)),
                 ytimport.Song("v4", "d", "Greatest Hits", ("ABBA",)),  # same title, other artist: another album
                 ytimport.Song("v5", "e", "", ("Solo Person",)),
                 ytimport.Song("v6", "f", "Mix", ("Various Artists",))]
        plan = ytimport.build_plan(songs)
        self.assertEqual([(a.title, a.songs) for a in plan.albums], [("Currents", 2), ("Greatest Hits", 1), ("Greatest Hits", 1), ("Mix", 1)])
        self.assertEqual([a.name for a in plan.artists], ["Tame Impala", "Queen", "ABBA", "Solo Person"])  # not 'Various Artists'
        self.assertEqual(plan.songs, 6)


class TestProgress(unittest.TestCase):
    def test_fraction_text_and_time_left(self):
        now = [0.0]
        prog = ytimport.ImportProgress(clock=lambda: now[0])
        self.assertEqual(prog.fraction, 0.0)
        prog.update(2, 100, "Tame Impala - Currents")
        now[0] = 10.0
        self.assertIsNone(prog.eta())  # two lookups say nothing about the rest
        prog.update(10, 100, "Tame Impala - Currents")
        self.assertEqual(prog.fraction, 0.1)
        self.assertAlmostEqual(prog.eta(), 90.0)  # 1 s each, 90 to go
        self.assertEqual(prog.detail(), "Importing from YouTube Music  |  10 / 100  |  Tame Impala - Currents  |  ~2m left")
        prog.update(100, 100, "Done")
        self.assertIsNone(prog.eta())
        self.assertEqual(prog.detail(), "Importing from YouTube Music  |  100 / 100")


class TestImport(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.store = MediaStore(Path(td.name) / "media.db")
        self.addCleanup(self.store.close)
        self.provider = FakeProvider()

    def run_plan(self, songs, **kw):
        return ytimport.run_import(ytimport.build_plan(songs), self.store, self.provider, pause=0, **kw)

    def test_album_found_by_video_adds_album_and_artist_with_no_search(self):
        report = self.run_plan([ytimport.Song("v1", "a", "Currents", ("Tame Impala",)), ytimport.Song("v2", "b", "Currents", ("Tame Impala",))])
        self.assertEqual((report.albums_added, report.artists_added), (1, 1))
        self.assertEqual(self.provider.album_queries, [])
        self.assertEqual(self.provider.artist_queries, ["Tame Impala"])  # asked only for a picture: the album's page named the artist
        followed = self.store.followed_artists()
        self.assertEqual([(a.ident, a.art) for a in followed], [("UCtame", "https://example.invalid/t.jpg")])  # the page's artist, with a picture
        self.assertTrue(self.store.in_library(Album("ytmusic", "OLAK_MPREb_cur", "Currents")))

    def test_falls_back_to_search_and_resolves_artist_by_search(self):
        report = self.run_plan([ytimport.Song("vx", "a", "Frozen Geometry", ("Casino Versus Japan",))])
        self.assertEqual((report.albums_added, report.artists_added), (1, 1))
        self.assertTrue(self.store.in_library(Album("ytmusic", "OLAK_fg", "Frozen Geometry")))  # not the Remixes EP
        self.assertEqual([a.ident for a in self.store.followed_artists()], ["UCcvj"])

    def test_video_of_another_release_is_not_trusted(self):
        report = self.run_plan([ytimport.Song("vwrong", "a", "Currents", ("Tame Impala",))])
        self.assertEqual(report.albums_added, 0)  # the video says 'Greatest Hits', the export says 'Currents'
        self.assertEqual(len(report.unmatched_albums), 1)

    def test_unmatched_album_and_artist_are_reported_not_guessed(self):
        report = self.run_plan([ytimport.Song("vq", "a", "Mystery Machine", ("Mystery Band",)),
                                ytimport.Song("", "b", "", ("Solo Person",))])
        self.assertEqual(report.albums_added, 0)
        want, near = report.unmatched_albums[0]
        self.assertEqual((want.title, near.title), ("Mystery Machine", "Mystery Machine"))  # right title, wrong artist
        self.assertEqual(report.unmatched_artists, ["Mystery Band", "Solo Person"])  # 'Totally Different Name' is refused
        self.assertEqual(self.store.followed_artists(), [])

    def test_songs_without_album_still_follow_their_artist(self):
        report = self.run_plan([ytimport.Song("", "b", "", ("Casino Versus Japan",))])
        self.assertEqual((report.albums_added, report.artists_added), (0, 1))

    def test_running_twice_adds_nothing_and_asks_nothing_again(self):
        songs = [ytimport.Song("v1", "a", "Currents", ("Tame Impala",)), ytimport.Song("vx", "a", "Frozen Geometry", ("Casino Versus Japan",))]
        self.run_plan(songs)
        calls = len(self.provider._client.calls) + len(self.provider.album_queries) + len(self.provider.artist_queries)
        report = self.run_plan(songs)
        self.assertEqual((report.albums_added, report.artists_added, report.albums_had, report.artists_had), (0, 0, 2, 2))
        self.assertEqual(calls, len(self.provider._client.calls) + len(self.provider.album_queries) + len(self.provider.artist_queries))

    def test_stop_and_progress(self):
        seen = []
        stop = iter([False, True])
        report = self.run_plan([ytimport.Song("v1", "a", "Currents", ("Tame Impala",)), ytimport.Song("vx", "a", "Frozen Geometry", ("Casino Versus Japan",))],
                               progress=lambda d, t, text: seen.append((d, t)), should_stop=lambda: next(stop))
        self.assertTrue(report.stopped)
        self.assertEqual(report.albums_added, 1)
        self.assertEqual(seen[0], (0, 4))

    def test_gives_up_when_every_lookup_fails(self):
        self.provider._client.get_watch_playlist = mock.Mock(side_effect=OSError("offline"))
        self.provider.search_albums = mock.Mock(side_effect=OSError("offline"))
        songs = [ytimport.Song(f"v{i}", "a", f"Album {i}", (f"Band {i}",)) for i in range(10)]
        report = self.run_plan(songs)
        self.assertIn("offline", report.error)
        self.assertLess(len(report.unmatched_albums), 10)

    def test_unmatched_csv(self):
        report = self.run_plan([ytimport.Song("vq", "a", "Mystery Machine", ("Mystery Band",))])
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "u.csv"
            ytimport.write_unmatched(out, report)
            text = out.read_text(encoding="utf-8-sig")
        self.assertIn("Mystery Machine", text)
        self.assertIn("Other Band", text)


if __name__ == "__main__":
    unittest.main()
