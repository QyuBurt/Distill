import json
import sys
import unittest
from contextlib import ExitStack
from unittest import mock

from distill import soundtracks as st
from distill import ytartists, ytmusic
from distill.downloads import RemoteFile
from distill.mediaqueue import QueueItem
from distill.mediastore import MediaStore
from tests import test_ui_smoke, test_ytmusic
from tests.helpers import IsolatedSoundtrackFiles, TempDirTest


ARTISTS = [
    {"artist": "Example", "browseId": "UCone", "subscribers": "10K subscribers",
     "thumbnails": [{"url": "https://example.invalid/small.jpg"}, {"url": "https://example.invalid/artist.jpg"}]},
    {"artist": "Example", "browseId": "UCtwo"},
    {"artist": "No artist ID"},
]


def release(number, kind="Album", **fields):
    return {"browseId": f"MPREb_{number}", "playlistId": f"OLAK5uy_{number}",
            "title": f"Release {number}", "type": kind, **fields}


def artist_client(album_count):
    client = mock.Mock(spec=["search", "get_artist", "get_artist_albums", "get_album"])
    client.search.return_value = ARTISTS
    client.get_artist.return_value = {
        "albums": {"browseId": "UCalbums", "params": "album-params", "results": [release("preview")]},
        "singles": {"browseId": "UCsingles", "params": "single-params",
                    "results": [{"browseId": "MPREb_preview", "title": "Preview", "type": "Single"}]},
    }
    client.get_artist_albums.side_effect = [
        [release(n, year="2000") for n in range(album_count)],
        [release("single", "Single"), release("ep", "EP")],
    ]
    return client


class TestArtistMetadata(TempDirTest):
    def test_parse_albums_keeps_playable_releases_with_artist_in_detail(self):
        rows = [{"playlistId": "OLAK1", "title": "Alpha", "type": "Album", "year": "2020", "artists": [{"name": "Djo"}], "thumbnails": []},
                {"playlistId": "OLAK1", "title": "Alpha again", "type": "Album"},
                {"playlistId": "PL2", "title": "A playlist", "type": "Album"},
                {"playlistId": "OLAK3", "title": "Beta", "type": "Playlist"}]
        out = ytartists.parse_albums(rows)
        self.assertEqual([(a.ident, a.title, a.detail, a.provider) for a in out], [("OLAK1", "Alpha", "Djo  \u00b7  Album  \u00b7  2020", "ytmusic")])

    def test_parse_artist_matches_keeps_duplicate_names_and_missing_art(self):
        self.assertEqual(ytartists.parse_artists(ARTISTS), [
            ytartists.Artist("UCone", "Example", "https://example.invalid/artist.jpg", "10K subscribers"),
            ytartists.Artist("UCtwo", "Example"),
        ])

    def test_parse_releases_uses_provider_type_year_and_identity(self):
        album = release(1, year=2003)
        single = release(2, "Single")
        ep = release(3, "EP", year="2020", thumbnails=[{"url": "ep.jpg"}])
        result = ytartists.parse_releases([
            album, single, ep, {**album, "browseId": "MPREb_duplicatePlaylist"},
            {**ep, "playlistId": "OLAK5uy_duplicateBrowse"}, {**release(4), "title": album["title"]},
            {**release(5), "type": None}, {**release(6), "playlistId": None},
            {**release(7), "playlistId": "MPREb_not_a_playlist"},
        ])
        self.assertEqual([(a.ident, a.title, a.detail) for a in result.albums], [
            ("OLAK5uy_1", "Release 1", "Album  ·  2003"),
            ("OLAK5uy_4", "Release 1", "Album"),
        ])
        self.assertEqual([(a.ident, a.detail, a.art) for a in result.singles], [
            ("OLAK5uy_2", "Single", ""), ("OLAK5uy_3", "EP  ·  2020", "ep.jpg"),
        ])
        self.assertEqual(result.skipped, 3)
        self.assertTrue(all(a.provider == "ytmusic" and not a.cache for a in result.albums + result.singles))

    def test_provider_uses_bounded_lists_when_available(self):
        client = artist_client(15)
        provider = ytartists.ArtistProvider(client)
        self.assertEqual(len(provider.search("Example")), 2)
        client.search.assert_called_once_with("Example", filter="artists", limit=30)
        result = provider.releases("UCone")
        client.get_artist.assert_called_once_with("UCone")
        self.assertEqual(client.get_artist_albums.call_args_list, [
            mock.call("UCalbums", "album-params", limit=ytartists.RELEASES_PER_SECTION), mock.call("UCsingles", "single-params", limit=ytartists.RELEASES_PER_SECTION),
        ])
        client.get_album.assert_not_called()
        self.assertEqual(len(result.albums), 15)
        self.assertEqual(result.limits, {})
        self.assertEqual([album.ident for album in result.singles], ["OLAK5uy_single", "OLAK5uy_ep"])

    def test_full_albums_list_recovers_missing_playlist_id_from_matching_preview(self):
        client = artist_client(0)
        client.get_artist.return_value["albums"]["results"] = [
            {"title": "Preview album", "browseId": "MPREb_preview", "audioPlaylistId": "OLAK5uy_preview", "year": "2020"},
        ]
        matching = release("preview", playlistId=None)
        extra = release("extra")
        full = [matching, extra]
        cap = ytartists.RELEASES_PER_SECTION
        capped = full + [release("missing", playlistId=None)] + [extra] * (cap - 3) + [release("past-bound")]
        for album_rows, skipped, limits in ((full, 0, {}), (capped, 1, {"albums": cap})):
            with self.subTest(limits=limits):
                client.get_artist_albums.side_effect = [album_rows, [release("single", "Single")]]
                result = ytartists.ArtistProvider(client).releases("UCone")
                self.assertEqual([(a.ident, a.detail) for a in result.albums],
                                 [("OLAK5uy_preview", "Album  ·  2020"), ("OLAK5uy_extra", "Album")])
                self.assertEqual([a.ident for a in result.singles], ["OLAK5uy_single"])
                self.assertEqual(result.skipped, skipped)
                self.assertEqual(result.limits, limits)
                self.assertFalse(result.failed_sections)

    def test_full_albums_failure_keeps_year_only_previews_and_singles(self):
        client = artist_client(1)
        client.get_artist.return_value["albums"]["results"] = [
            {"title": "Preview album", "browseId": "MPREb_preview", "audioPlaylistId": "OLAK5uy_preview", "year": "2020"},
        ]
        client.get_artist_albums.side_effect = [TypeError("carousel-only response"), [release("single", "Single")]]
        result = ytartists.ArtistProvider(client).releases("UCone")
        self.assertEqual([(a.ident, a.detail) for a in result.albums], [("OLAK5uy_preview", "Album  ·  2020")])
        self.assertEqual([a.ident for a in result.singles], ["OLAK5uy_single"])
        self.assertEqual(result.failed_sections, {"albums"})
        self.assertEqual(result.skipped, 0)

    def test_provider_can_use_playable_preview_when_no_full_list_is_offered(self):
        client = mock.Mock(spec=["get_artist", "get_artist_albums", "get_album"])
        # ytmusicapi 1.12.4 parse_album output for a year-only subtitle.
        preview = {
            "title": "Preview release", "artists": [], "browseId": "MPREb_preview",
            "audioPlaylistId": "OLAK5uy_preview", "year": "2020", "isExplicit": False,
            "thumbnails": [{"url": "https://example.invalid/preview.jpg", "width": 120, "height": 120}],
        }
        client.get_artist.return_value = {
            "albums": {"results": [preview]},
        }
        result = ytartists.ArtistProvider(client).releases("UCone")
        self.assertEqual([(a.ident, a.title, a.detail, a.art) for a in result.albums],
                         [("OLAK5uy_preview", "Preview release", "Album  ·  2020", "https://example.invalid/preview.jpg")])
        self.assertFalse(result.singles)
        client.get_artist_albums.assert_not_called()
        client.get_album.assert_not_called()
        self.assertEqual(result.skipped, 0)

    def test_provider_skips_previews_without_playlist_ids(self):
        client = mock.Mock(spec=["get_artist", "get_artist_albums", "get_album"])
        client.get_artist.return_value = {
            "albums": {"results": [{"browseId": "MPREb_album", "title": "Preview", "year": "2020"}]},
            "singles": {"results": [
                {"browseId": "MPREb_single_preview", "title": "Preview", "type": "Single"},
                release("single", "Single"),
            ]},
        }
        result = ytartists.ArtistProvider(client).releases("UCone")
        client.get_album.assert_not_called()
        client.get_artist_albums.assert_not_called()
        self.assertFalse(result.albums)
        self.assertEqual([album.ident for album in result.singles], ["OLAK5uy_single"])
        self.assertEqual(result.skipped, 2)

    def test_provider_keeps_all_playable_previews(self):
        client = mock.Mock(spec=["get_artist", "get_album"])
        client.get_artist.return_value = {"albums": {"results": [release(i) for i in range(14)]}}
        result = ytartists.ArtistProvider(client).releases("UCone")
        client.get_album.assert_not_called()
        self.assertEqual([album.ident for album in result.albums], [f"OLAK5uy_{i}" for i in range(14)])
        self.assertEqual(result.skipped, 0)

    def test_missing_ytmusicapi_is_a_link_error(self):
        with mock.patch.dict(sys.modules, {"ytmusicapi": None}), self.assertRaisesRegex(
            st.LinkError, r"Artist search needs ytmusicapi \(pip install ytmusicapi\)"
        ):
            ytartists.ArtistProvider().search("Example")

    def test_provider_errors_are_link_errors(self):
        for method, failed_call in (("search", "search"), ("releases", "get_artist")):
            with self.subTest(method=method):
                client = mock.Mock()
                getattr(client, failed_call).side_effect = OSError("network unavailable")
                with self.assertRaisesRegex(st.LinkError, "YouTube Music.*network unavailable"):
                    getattr(ytartists.ArtistProvider(client), method)("Example")

    def test_files_for_routes_artist_library_release_to_youtube(self):
        album = ytartists.parse_releases([release(1)]).albums[0]
        store = MediaStore(self.tmp / "media.db")
        self.addCleanup(store.close)
        store.add_to_library(album)
        reopened = store.library()[0].album()
        run = test_ytmusic.fake(json.dumps(test_ytmusic.LIST))
        provider = ytmusic.YouTubeProvider(run)
        with mock.patch.object(ytmusic.ytdlp, "find_exe", return_value="yt-dlp"), \
                mock.patch.object(ytmusic, "YouTubeProvider", return_value=provider):
            files = st.files_for(reopened.title, reopened)
        self.assertEqual(run.calls[0][-1], "https://www.youtube.com/playlist?list=OLAK5uy_1")
        self.assertEqual([f.url for f in files], ["ytstream:v1", "ytstream:v3"])

    def test_shared_olak_id_survives_history_and_backup_as_two_providers(self):
        artist = ytartists.parse_releases([release(1)]).albums[0]
        soundtrack = st.Album("youtube", artist.ident, "Same playlist", "Uploader · 2 tracks")
        store = MediaStore(self.tmp / "media.db")
        self.addCleanup(store.close)
        restored = MediaStore(self.tmp / "restored.db")
        self.addCleanup(restored.close)
        for album in (soundtrack, artist):
            store.add_to_library(album)
            store.set_favourite(album, 0, True)
            store.record_play(album, 0)
        counts = restored.import_data(json.loads(json.dumps(store.export_data())))
        self.assertEqual((counts["library"], counts["favourites"], counts["history"]), (2, 2, 2))
        expected = {(a.provider, a.ident, a.title, a.detail) for a in (soundtrack, artist)}
        for db in (store, restored):
            self.assertEqual({(a.provider, a.ident, a.title, a.detail) for a in db.recent_albums()}, expected)
            self.assertEqual({(e.source, e.ident, e.title, e.detail) for e in db.library()}, expected)


@unittest.skipUnless(test_ui_smoke.HAVE_QT, "Window tests are disabled or Qt is unavailable")
class TestArtistPanel(IsolatedSoundtrackFiles):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        from PySide6.QtCore import QTimer

        from distill.ui.main_window import DistillWindow

        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(mock.patch.object(DistillWindow, "_st_want_art"))
        patches.enter_context(mock.patch.object(DistillWindow, "_st_scan_local"))
        patches.enter_context(mock.patch.object(DistillWindow, "_pl_load"))
        with mock.patch.object(QTimer, "singleShot"):
            self.win = test_ui_smoke.WindowSmokeTests.make_window(self)
        self.addCleanup(self._close_window)
        self.panel = self.win.artist_panel
        self.win._media_show_tab("Artists")
        self.workers = []
        patches.enter_context(mock.patch("threading.Thread.start", lambda worker: self.workers.append(worker)))

    def _close_window(self):
        from PySide6.QtCore import QCoreApplication, QEvent, QTimer

        self.win.hide()
        for timer in self.win.findChildren(QTimer):
            timer.stop()
        self.win._st_art_pool.shutdown(wait=True, cancel_futures=True)
        self.win.media_store.close()
        # The production closeEvent terminates the process.
        formats = self.win.dl_formats
        formats.table.viewport().removeEventFilter(formats)
        self.win.deleteLater()
        QCoreApplication.sendPostedEvents(self.win, QEvent.Type.DeferredDelete)

    def _finish(self, index=0):
        self.workers.pop(index).run()
        self.win._poll_events()

    def _search(self, query="Example"):
        self.panel.search_field.setText(query)
        self.panel.search_field.returnPressed.emit()

    def _open(self, item):
        self.panel.results.setCurrentItem(item)
        self.panel.open_btn.click()

    def test_artist_search_loads_tracks_and_streams_only_on_explicit_play(self):
        from distill.ui.soundtrack_page import AUDIO_OK

        win, panel = self.win, self.panel
        client = artist_client(2)
        with (
            mock.patch.object(ytartists, "ArtistProvider", return_value=ytartists.ArtistProvider(client)),
            mock.patch.object(ytmusic, "_run", return_value=json.dumps(test_ytmusic.LIST)) as ytdlp,
            mock.patch.object(win, "_st_player_get", return_value=mock.Mock()) as player_get,
            mock.patch.object(win, "_st_prefetch_next"),
            mock.patch.object(st, "resolve_url", return_value="https://example.invalid/audio") as resolve,
            mock.patch.object(win.media_store, "cache_path") as cache_path,
        ):
            self._search(" Example ")
            self._finish()
            client.search.assert_called_once_with("Example", filter="artists", limit=30)
            matches = [panel.results.topLevelItem(i) for i in range(panel.results.topLevelItemCount())]
            self.assertEqual([(m.text(0), m.text(1)) for m in matches],
                             [("Example", "10K subscribers"), ("Example", "")])
            panel.results.itemActivated.emit(matches[1], 0)
            self._finish()
            client.get_artist.assert_called_once_with("UCtwo")
            client.get_album.assert_not_called()
            albums, singles = (panel.results.topLevelItem(i) for i in range(2))
            self.assertEqual((albums.text(0), singles.text(0)), ("Albums", "Singles & EPs"))
            self.assertEqual(albums.child(0).text(1), "Album  ·  2000")
            self.assertEqual([singles.child(i).text(1) for i in range(2)], ["Single", "EP"])
            ytdlp.assert_not_called()

            self._open(albums.child(0))
            self.assertFalse(panel.view.play_btn.isEnabled())
            self._finish()
            self.assertEqual([track.title for track in panel.view._infos], ["Opening", "Peaceful Days"])
            self.assertEqual(ytdlp.call_args.args[0][-1], "https://www.youtube.com/playlist?list=OLAK5uy_0")
            player_get.assert_not_called()
            self.assertEqual(win.pq.items, [])
            if AUDIO_OK:
                win.media_store.set_audio_cache_limit_mb(1)
                panel.view.play_btn.click()
                self.assertEqual([(item.title, item.source, item.ident) for item in win.pq.items],
                                 [("Opening", "ytmusic", "OLAK5uy_0"), ("Peaceful Days", "ytmusic", "OLAK5uy_0")])
                self.assertEqual(self.workers[0]._target, win._st_stream_worker)
                self._finish()
                resolve.assert_called_once_with("ytstream:v1", win.st_quality.currentData())
                player_get.return_value.play.assert_called_once_with()
                self.assertEqual(player_get.return_value.setSource.call_args.args[0].toString(), "https://example.invalid/audio")
                cache_path.assert_not_called()
                self.assertFalse(self.workers)
            panel.back_btn.click()
            self.assertEqual(panel.results.topLevelItem(0).text(0), "Albums")
            panel.back_btn.click()
            self.assertEqual(panel.results.topLevelItemCount(), 2)

    def test_cap_disclosure_uses_source_section_bounds_even_if_all_its_releases_are_skipped(self):
        cap = ytartists.RELEASES_PER_SECTION
        client = artist_client(cap)
        client.get_artist_albums.side_effect = [
            [release(i, playlistId=None) for i in range(cap)] + [release("past-bound")],
            [release("ep", "EP", year=2021)],
        ]
        with mock.patch.object(ytartists, "ArtistProvider", return_value=ytartists.ArtistProvider(client)):
            self._search()
            self._finish()
            self._open(self.panel.results.topLevelItem(0))
            self._finish()
        self.assertEqual(self.panel.results.topLevelItemCount(), 1)
        self.assertEqual(self.panel.results.topLevelItem(0).text(0), "Singles & EPs")
        self.assertIn(f"Albums: showing first {cap}", self.panel.status.text())
        self.assertIn(f"{cap} releases skipped (missing playback info)", self.panel.status.text())
        self.assertNotIn("Singles & EPs: showing first", self.panel.status.text())

    def test_failed_singles_list_shows_previews_and_albums_with_disclosure(self):
        client = artist_client(1)
        client.get_artist.return_value["singles"]["results"] = [release("preview-ep", "EP", year=2021)]
        client.get_artist_albums.side_effect = [[release(1)], OSError("network unavailable")]
        with mock.patch.object(ytartists, "ArtistProvider", return_value=ytartists.ArtistProvider(client)):
            self._search()
            self._finish()
            self._open(self.panel.results.topLevelItem(0))
            self._finish()
        albums, singles = (self.panel.results.topLevelItem(i) for i in range(2))
        self.assertEqual(albums.child(0).text(0), "Release 1")
        self.assertEqual(singles.child(0).text(0), "Release preview-ep")
        self.assertIn("Couldn't load the full Singles & EPs list", self.panel.status.text())
        self.assertNotIn("Couldn't load the full Albums list", self.panel.status.text())

    def test_stale_artist_and_discography_results_are_ignored(self):
        panel = self.panel
        client = artist_client(1)
        client.search.side_effect = [ARTISTS, [{"artist": "Stale", "browseId": "UCstale"}]]
        with mock.patch.object(ytartists, "ArtistProvider", return_value=ytartists.ArtistProvider(client)):
            self._search("Stale")
            self._search()
            self._finish(1)
            self._finish()
            self.assertEqual(panel.results.topLevelItem(0).text(0), "Example")
            self._open(panel.results.topLevelItem(0))
            panel.back_btn.click()
            self._finish()
            self.assertEqual(panel.results.topLevelItem(0).text(0), "Example")
            self.assertEqual(panel.status.text(), "Choose an artist.")

    def test_a_stale_track_reply_cannot_replace_the_open_release_or_start_playback(self):
        win, panel = self.win, self.panel
        albums = ytartists.parse_releases([release(1), release(2)]).albums
        newest = [RemoteFile("New track.m4a", "ytstream:v2", None)]
        stale = [RemoteFile("Stale track.m4a", "ytstream:v1", None)]
        original = QueueItem("Current", "Other album", "ytstream:v3", "", "youtube", "PLother", 0)
        win.pq.set([original], 0)
        with (
            mock.patch.object(ytartists, "files_for", side_effect=[newest, stale]),
            mock.patch.object(win, "_st_play_index") as play,
            mock.patch.object(win, "_st_toggle_pause") as pause,
        ):
            panel.open_release(albums[0])
            panel.back_btn.click()
            panel.open_release(albums[1])
            self._finish(1)
            self._finish()
        self.assertIs(panel.row.album, albums[1])
        self.assertEqual(panel.row.files, newest)
        self.assertEqual(panel.view._infos[0].title, "New track")
        self.assertEqual(win.pq.items, [original])
        play.assert_not_called()
        pause.assert_not_called()

    def test_library_reopen_keeps_search_state_and_hides_its_save_controls(self):
        win, panel = self.win, self.panel
        win._show_page("sound")
        win._media_show_tab("Search")
        row = win._st_add_album(st.Album("youtube", "PLsearch", "Soundtrack"))
        track = RemoteFile("Opening.m4a", "ytstream:v1", None)
        win._st_on_tracks(0, row.album, [track], "")
        row.view.set_all_checked(True)
        win._st_pending[4] = ([(row, [track])], True, False)
        pending = win._st_pending.copy()
        token, search_status = win._st_token, win.st_status.text()
        album = ytartists.parse_releases([release(1)]).albums[0]
        win.media_store.add_to_library(album)
        with mock.patch.object(win.media_store, "recent_albums", return_value=[album, row.album]):
            win._home_recent_refresh()
        self.assertEqual([tile.title.text() for tile in win._home_strips["recent"].tiles()], ["Release 1", "Soundtrack"])
        with (
            mock.patch.object(ytartists, "files_for", return_value=[track]),
            mock.patch.object(win, "_st_play_index") as play,
            mock.patch.object(win, "_st_save") as save,
        ):
            win._st_open_album(win.media_store.library()[0].album(), play=True)
            self._finish()
            self.assertIs(win.media_tabs.currentWidget(), panel)
            self.assertTrue(win.st_save_controls.isHidden())
            self.assertFalse(win.st_save_selected.isEnabled())
            win._show_page("dl")
            win._show_page("sound")
            self.assertTrue(win.st_save_controls.isHidden())
            win.st_save_selected.click()
            win._start_processing()
            save.assert_not_called()
            play.assert_not_called()
        self.assertEqual(win._st_rows, [row])
        self.assertEqual(win._st_token, token)
        self.assertEqual(win._st_pending, pending)
        self.assertEqual(win.st_status.text(), search_status)
        self.assertTrue(panel.view.save_btn.isHidden())
        line = panel.view._lines[0]
        line._hover = True
        line._show_hover()
        self.assertTrue(line.savebtn.isHidden())
        self.assertTrue(line.check.isHidden())
        win._media_show_tab("Search")
        self.assertFalse(win.st_save_controls.isHidden())
        self.assertTrue(win.st_save_selected.isEnabled())
        self.assertEqual(row.view.checked_indices(), [0])

    def test_save_guards_refuse_artist_and_foreign_ytstream_jobs(self):
        from distill.ui.soundtrack_page import ARTIST_STREAM_ONLY, SoundRow

        win = self.win
        album = ytartists.parse_releases([release(1)]).albums[0]
        row = SoundRow(album, album.title)
        track = RemoteFile("Opening.m4a", "ytstream:v1", None)
        direct = RemoteFile("Opening.m4a", "https://example.invalid/audio", None)
        soundtrack = st.Album("youtube", album.ident, "Game soundtrack")
        other = st.Album("link", "example", "Other source")
        with (
            mock.patch.object(win, "_toast") as toast,
            mock.patch.object(st, "resolve_files") as resolve,
            mock.patch.object(st, "download_fallback", return_value=None) as fallback,
        ):
            song = st.Album("youtube", "v:aaaaaaaaaaa", "A song", "Song  \u00b7  Djo  \u00b7  3:20")
            win._st_save([(SoundRow(song, song.title), [track])])
            self.assertEqual(toast.call_args_list, [mock.call("A single song is streamed only. Save its album instead.", "info", 5000)])
            self.assertFalse(self.workers)
            self.assertFalse(win._st_pending)
            # a release is saved from a source that has it (khinsider, archive.org); a foreign source's ytstream job is refused
            win._st_resolve_worker(1, [(0, other.title, other, [track], True)], "best")
            self.assertEqual(win.ui_q.get_nowait(), ("st_resolved", 1, [(0, [], ARTIST_STREAM_ONLY)]))
            resolve.assert_not_called()
            fallback.assert_not_called()
            win._st_resolve_worker(2, [(0, soundtrack.title, soundtrack, [track], True)], "best")
            fallback.assert_called_once_with(soundtrack.title, soundtrack.title, "best", None)
            fallback.reset_mock()
            win._st_resolve_worker(3, [(0, album.title, album, [direct], True)], "best")
            fallback.assert_called_once_with(album.title, album.title, "best", None)

    def test_normal_album_save_button_is_shown_only_after_parenting(self):
        from distill.ui import albumview

        unparented_shows = []

        class ObservedButton(albumview.IconButton):
            def showEvent(self, event):
                if self.parentWidget() is None:
                    unparented_shows.append(self.accessibleName())
                super().showEvent(event)

        with mock.patch.object(albumview, "IconButton", ObservedButton):
            for can_save in (True, False):
                with self.subTest(can_save=can_save):
                    view = albumview.AlbumView(can_play=False, can_save=can_save)
                    try:
                        view.show()
                        self.assertFalse(view.save_btn.isWindow())
                        self.assertEqual(view.save_btn.isVisible(), can_save)
                    finally:
                        view.close()
                        view.deleteLater()
        self.assertEqual(unparented_shows, [])
