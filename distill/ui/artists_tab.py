"""The Discover tab of the Media page: the answers to the page's search bar (artists, albums and game soundtracks at once),
each artist's own page (albums, EPs and singles, with a Follow button), and followed artists with their new releases.

An artist is shown as a tile (an Album whose provider is `ytmusic.ARTIST`); releases are ordinary YouTube albums, so
opening, playing and saving them works as everywhere else on the page."""
from __future__ import annotations

import collections
import threading
import time

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import musicbrainz, soundtracks as st, ytmusic
from ..downloads import LinkError
from . import icons
from .albumview import HomeStrip
from .theme import T
from .widgets import hint

try:
    from PySide6.QtMultimedia import QMediaPlayer  # noqa: F401
    AUDIO_OK = True
except ImportError:  # pragma: no cover
    AUDIO_OK = False

# (key, title) of every row. Results rows appear after a search; "albums"/"small" are the artist's own page.
ROWS = (("albums", "Albums"), ("small", "Singles & EPs"), ("songs", "Songs"), ("new", "New releases"), ("found", "Artists"),
        ("r_songs", "Songs"), ("r_albums", "Albums"), ("r_small", "Singles & EPs"), ("r_lists", "Playlists"),
        ("r_games", "Game soundtracks"), ("following", "Following"))
ARTIST_ROWS = ("albums", "small", "songs")
RESULT_ROWS = ("found", "r_songs", "r_albums", "r_small", "r_lists", "r_games")
SONG_ROWS = ("songs", "r_songs")  # a song is an album of one track: opening it plays it
SEARCH_ROWS = ("found", "r_songs", "r_albums", "r_games")  # what is asked; r_albums answers three rows


def _soundtrack_albums(text: str) -> list:
    """Game soundtracks for a search: khinsider and archive.org, best match first. One of them failing is fine."""
    found, errors = [], []
    for provider in (st.KHInsiderProvider(), st.ArchiveOrgProvider()):
        try:
            found += provider.search(text)
        except LinkError as exc:
            errors.append(exc)
    if not found and errors:
        raise errors[0]
    return sorted(found, key=lambda a: -a.score)[:12]


class ArtistsMixin:
    def _build_artists_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(8)
        self._ar_search_token = 0  # a newer search drops the answers of an older one
        self._ar_open_token = 0  # ... and so does opening another artist
        self._ar_pending = 0  # searches still out
        self._ar_check_token = 0
        self._art_todo: collections.deque = collections.deque()  # (album, artist names to try): covers still to look up
        self._art_lock = threading.Lock()
        self._art_running = False
        self._ar_checked_at = 0.0  # when followed artists were last looked at for new releases
        self._ar_artist = None  # the artist whose page is showing (None: the search page)
        self._ar_searched = False
        self._ar_new_seen: list = []
        self._ar_lists: dict[str, list] = {"albums": [], "small": [], "songs": []}
        self.ar_status = hint("", live=True)
        lay.addWidget(self.ar_status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(4)
        # the artist being looked at: a way back, the name, and a Follow button
        self.ar_head = QWidget()
        head = QHBoxLayout(self.ar_head)
        head.setContentsMargins(0, 8, 0, 0)
        self.ar_back = QPushButton("Back")
        self.ar_back.setIconSize(QSize(16, 16))
        T.bind(self.ar_back, lambda: self.ar_back.setIcon(icons.icon("chevron-left", T.fg, 16)))
        self.ar_back.clicked.connect(self._ar_back)
        self.ar_name = QLabel("")
        T.bind_css(self.ar_name, lambda: f"color: {T.title.name()}; font-size: 17pt; font-weight: 700;")
        self.ar_follow = QPushButton("Follow")
        self.ar_follow.clicked.connect(self._ar_toggle_follow)
        head.addWidget(self.ar_back)
        head.addWidget(self.ar_name)
        head.addStretch(1)
        head.addWidget(self.ar_follow)
        col.addWidget(self.ar_head)
        self._ar_strips: dict[str, HomeStrip] = {}
        for key, title in ROWS:
            strip = HomeStrip(title, can_see_all=False, can_play=AUDIO_OK)
            if key in ("found", "following"):  # artist tiles: open the artist
                strip.opened.connect(self._ar_open)
                strip.played.connect(self._ar_open)
            elif key in SONG_ROWS:
                strip.opened.connect(lambda album: self._st_open_album(album, play=True))
                strip.played.connect(lambda album: self._st_open_album(album, play=True))
                strip.moreClicked.connect(lambda w, album: self._lib_menu(w, album, []))
            else:  # albums: open on the Search tab like any other
                strip.opened.connect(lambda album: self._st_open_album(album))
                strip.played.connect(lambda album: self._st_open_album(album, play=True))
                strip.moreClicked.connect(lambda w, album: self._lib_menu(w, album, []))
            col.addWidget(strip)
            self._ar_strips[key] = strip
        col.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self._ar_layout()
        return tab

    def _ar_layout(self) -> None:
        """Show the rows that belong to the page being looked at: an artist's own, or the search page's."""
        artist_page = self._ar_artist is not None
        self.ar_head.setVisible(artist_page)
        for key, strip in self._ar_strips.items():
            if key in ARTIST_ROWS:
                strip.setVisible(artist_page)
            elif artist_page:
                strip.setVisible(False)
            elif key in RESULT_ROWS:
                strip.setVisible(self._ar_searched)
            elif key == "new":
                strip.setVisible(bool(self._ar_new_seen))
            else:
                strip.setVisible(True)

    # ---- following ---------------------------------------------------------------------------
    def _ar_load_following(self) -> None:
        artists = self.media_store.followed_artists()
        strip = self._ar_strips["following"]
        if artists:
            strip.set_albums(artists, subtitle=lambda a: a.detail)
            self._home_art(artists)
        else:
            strip.set_message("Not following anyone yet. Open an artist and press Follow.")
        if artists and time.time() - self._ar_checked_at > ytmusic.CHECK_TTL / 2 and ytmusic.available():
            self._ar_checked_at = time.time()
            self._ar_check_token += 1
            threading.Thread(target=self._ar_check_worker, args=(self._ar_check_token, artists), daemon=True).start()

    def _ar_check_worker(self, token: int, artists: list) -> None:  # worker thread
        """Look for releases of followed artists that were not there before (a few at a time, kind to YouTube)."""
        try:
            provider = ytmusic.YouTubeProvider()
            new = ytmusic.check_new(self.media_store, artists, provider.releases,
                                    should_stop=lambda: token != self._ar_check_token)
        except Exception:  # only a courtesy: never bother the person with it
            return
        self.ui_q.put(("ar_msg", "new", token, new, ""))

    def _ar_toggle_follow(self) -> None:
        artist = self._ar_artist
        if artist is None:
            return
        if self.media_store.is_following(artist):
            self.media_store.unfollow_artist(artist)
            self.ar_status.setText(f"Unfollowed {artist.title}.")
        else:
            self.media_store.follow_artist(artist)
            self.ar_status.setText(f"Following {artist.title}.")
        self._ar_sync_follow()
        self._ar_load_following()

    def _ar_sync_follow(self) -> None:
        artist = self._ar_artist
        self.ar_follow.setText("Unfollow" if artist is not None and self.media_store.is_following(artist) else "Follow")

    # ---- searching: artists, albums and game soundtracks side by side ---------------------------
    def _ar_search(self) -> None:
        text = self.st_search.text().strip()
        if not text:
            self.ar_status.setText("Type something to search for first.")
            return
        self._ar_artist = None  # a search always shows the search page
        self._ar_open_token += 1
        self._ar_search_token += 1
        token = self._ar_search_token
        self._ar_searched = True
        self._media_show_tab("Discover")  # the answers appear there, whichever tab the search was typed on
        yt_ok = ytmusic.available()
        jobs = [("found", lambda: ytmusic.YouTubeProvider().artists(text), yt_ok),
                ("r_songs", lambda: ytmusic.YouTubeProvider().songs(text), yt_ok),
                ("r_albums", lambda: ytmusic.YouTubeProvider().search(text), yt_ok),
                ("r_games", lambda: _soundtrack_albums(text), True)]
        jobs = [(k, fn) for k, fn, ok in jobs if ok]
        bypass = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)  # Shift: ignore what was remembered
        asked = {k for k, _ in jobs}
        for key in RESULT_ROWS:
            self._ar_strips[key].set_message("Searching..." if key in asked or (key in ("r_small", "r_lists") and "r_albums" in asked)
                                             else "Needs yt-dlp (Settings > Tools > Download Tools).")
        self._ar_pending = len(jobs)
        self.st_search_btn.setEnabled(False)
        self.ar_status.setText(f"Searching for {text}...")
        self._ar_layout()
        for key, fn in jobs:
            threading.Thread(target=self._ar_search_worker, args=(token, key, fn, text, bypass), daemon=True).start()

    def _ar_search_worker(self, token: int, key: str, fn, text: str, bypass: bool) -> None:  # worker thread
        try:
            found, error = ytmusic.search_cached(self.media_store, f"ar:{key}:{text.casefold()}", fn, bypass), ""
        except LinkError as exc:
            found, error = [], str(exc)
        except Exception as exc:
            found, error = [], f"{type(exc).__name__}: {exc}"
        self.ui_q.put(("ar_msg", key, token, found, error))

    # ---- an artist's page --------------------------------------------------------------------
    def _ar_open(self, artist) -> None:
        self._ar_open_token += 1
        token = self._ar_open_token
        with self._art_lock:
            self._art_todo.clear()
        self._ar_artist = artist
        self._ar_lists = {"albums": [], "small": [], "songs": []}
        self.ar_name.setText(artist.title)
        self._ar_sync_follow()
        for key in ARTIST_ROWS:
            self._ar_strips[key].set_message("Loading...")
        self.ar_status.setText(f"Loading {artist.title}...")
        self._ar_layout()
        threading.Thread(target=self._ar_releases_worker, args=(token, artist, self.st_search.text()), daemon=True).start()

    def _ar_back(self) -> None:
        self._ar_artist = None
        self._ar_open_token += 1  # an answer still on its way is dropped
        self.ar_status.setText("")
        self._ar_layout()

    def _ar_releases_worker(self, token: int, artist, hint: str = "") -> None:  # worker thread
        try:
            found, error = ytmusic.YouTubeProvider().artist_page(artist.ident, artist.title, hint), ""
        except LinkError as exc:
            found, error = [], str(exc)
        except Exception as exc:
            found, error = [], f"{type(exc).__name__}: {exc}"
        self.ui_q.put(("ar_msg", "releases", token, found, error))
        if found:  # covers YouTube did not give: MusicBrainz, by the name typed and the name shown
            self._art_hunt(found, [hint, artist.title])

    # ---- covers YouTube did not give ------------------------------------------------------------
    def _art_hunt(self, albums: list, names=()) -> None:
        """Queue these albums, those with no cover, for a MusicBrainz lookup. One worker does them all, a lookup a second;
        each cover found is shown wherever the album is (a tile, the open album, the player's disc). Safe from any thread."""
        with self._art_lock:
            queued = {id(a) for a, _ in self._art_todo}
            for album in albums:
                if album.art or ytmusic.is_song(album.ident) or id(album) in queued:
                    continue
                who = [*musicbrainz.artists_in(album.detail), *names]
                self._art_todo.append((album, tuple(dict.fromkeys(n.removesuffix(" - Topic").strip() for n in who if n and n.strip()))))
            if self._art_todo and not self._art_running:
                self._art_running = True
                threading.Thread(target=self._art_worker, daemon=True).start()

    def _art_worker(self) -> None:  # worker thread
        while True:
            with self._art_lock:
                if not self._art_todo:
                    self._art_running = False
                    return
                album, names = self._art_todo.popleft()
            if album.art:
                continue
            try:
                url, asked = musicbrainz.cover_url(self.media_store, list(names), album.title)
            except Exception:
                continue
            if url:
                album.art = url
                self.ui_q.put(("ar_msg", "art_any", 0, [album], ""))
            if asked:
                time.sleep(musicbrainz.PAUSE)

    def _art_arrived(self, album) -> None:
        """A cover was found for this album: give it to its tiles, the open album and the playing track."""
        self._st_want_art(album.art)
        for strip in [*self._ar_strips.values(), *getattr(self, "_home_strips", {}).values()]:
            for tile in strip.tiles():
                if getattr(tile, "album", None) is album:
                    tile.art = album.art
                    if (pix := self._st_art_cache.get(album.art)) is not None:
                        tile.set_cover(pix)
        for row in self._st_rows:
            if row.album is album:
                self._st_row_cover(row)
        pq = self.pq
        for i, item in enumerate(pq.items):  # tracks queued from this album, and the disc if one is playing
            if not item.art and (item.source, item.ident) == (album.provider, album.ident):
                pq.items[i] = item._replace(art=album.art)
                if i == pq.current_index:
                    self._st_show_art(album.art)

    # ---- answers -----------------------------------------------------------------------------
    def _ar_on_msg(self, kind: str, token: int, albums: list, error: str) -> None:
        if kind == "art_any":  # a cover turned up (MusicBrainz) for an album shown somewhere
            for album in albums:
                self._art_arrived(album)
            return
        if kind == "new":
            if token == self._ar_check_token:
                self._ar_show_new(albums)
            return
        if kind in ("releases", "art"):
            if token == self._ar_open_token and self._ar_artist is not None:
                self._ar_on_releases(kind, albums, error)
            return
        if token != self._ar_search_token:
            return  # an answer to an earlier search
        self._ar_pending = max(0, self._ar_pending - 1)
        if not self._ar_pending:
            self.st_search_btn.setEnabled(True)
            self.ar_status.setText("")
        if kind == "r_albums":  # one search, three rows: albums, singles and EPs, and playlists people made
            official = [a for a in albums if ytmusic.is_official(a.ident)]
            full, small = ytmusic.split_releases(official)
            lists = [a for a in albums if not ytmusic.is_official(a.ident)]
            for key, group in (("r_albums", full), ("r_small", small), ("r_lists", lists)):
                self._ar_fill(self._ar_strips[key], group, error)
            self._art_hunt(full + small, [self.st_search.text()])
            return
        strip = self._ar_strips.get(kind)
        if strip is None:
            return
        if albums:
            strip.set_albums(albums, subtitle=lambda a: a.detail)
            self._home_art(albums)
        else:
            strip.set_message(error or "Nothing found.")

    def _ar_on_releases(self, kind: str, albums: list, error: str) -> None:
        if kind == "art":  # a cover turned up for one: draw the rows again with it
            lists = self._ar_lists
            for album in albums:
                for group in lists.values():
                    for i, old in enumerate(group):
                        if old.ident == album.ident:
                            group[i] = album
            self._ar_draw_releases()
            return
        artist = self._ar_artist
        if artist is not None and albums and self.media_store.is_following(artist):
            ytmusic.mark_seen(self.media_store, artist, albums)  # looked at: no longer new
            known = {a.ident for a in albums}
            self._ar_show_new([a for a in self._ar_new_seen if a.ident not in known])
        full, small, songs = ytmusic.split_all(albums)
        self._ar_lists = {"albums": full, "small": small, "songs": songs}
        self._ar_draw_releases(error if error and not albums else "")
        self.ar_status.setText(error if error and not albums else "")

    def _ar_fill(self, strip, group: list, error: str = "") -> None:
        if group:
            strip.set_albums(group, subtitle=lambda a: a.detail)
            self._home_art(group)
        else:
            strip.set_message(error or "Nothing here.")

    def _ar_draw_releases(self, error: str = "") -> None:
        empty = not any(self._ar_lists.values())
        for key, group in self._ar_lists.items():
            strip = self._ar_strips[key]
            self._ar_fill(strip, group, error)
            strip.setVisible(bool(group) or (empty and key == "albums"))  # a row with nothing in it is left out

    def _ar_show_new(self, albums: list) -> None:
        self._ar_new_seen = list(albums)
        strip = self._ar_strips["new"]
        if albums:
            strip.set_albums(albums, subtitle=lambda a: a.detail)
            self._home_art(albums)
        self._ar_layout()
