"""Distill Resonance, second half: the queue panel, the artist page, search's top result and songs, Home made from your
listening, Explore, the unified Library and gapless playback. Methods only (a mixin of DistillWindow, like soundtrack_page);
the state lives on the window. The rules behind them are in ytartists.py, homefeed.py, libraryview.py and gapless.py, where
they are tested without Qt.

Names: `_rs_` is shared helpers, `_ap_` the artist page, `_ex_` Explore, `_lib_` the Library, `_gp_` gapless playback."""
from __future__ import annotations

import collections
import dataclasses
import threading
import time
import urllib.parse
from pathlib import Path

from PySide6.QtCore import QPropertyAnimation, QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    AUDIO_OK = True
except ImportError:  # pragma: no cover - depends on the install
    AUDIO_OK = False

from .. import autoplay, gapless, homefeed, libraryview, musicbrainz, ytartists, ytmusic
from .. import soundtracks as st
from ..downloads import LinkError, http_open
from ..mediaqueue import QueueItem
from ..models import plural
from .albumview import AlbumGrid, AlbumTile, EmptyState, HomeStrip, IconButton
from .songrow import MoodStrip, SongRow, TopCard
from .theme import T
from .widgets import SegmentedStrip, accent_button, hint, symbolize
from . import icons, motion

QUEUE_W = 380  # the slide-out queue panel's width
SONGS_FIRST = 5  # songs shown in a list before 'Show more'
SOURCE_TTL = 14 * 86400  # how long 'a source has this album' (or 'none does') is remembered
FOLLOW_CHECK_GAP = 6 * 3600
HOME_FEED_TTL = 3 * 3600
PREFETCH_KHI_MAX = 120 * 1024 * 1024  # a khinsider track bigger than this is streamed, not fetched ahead


def _seconds(detail: str) -> int:
    """The length in a song's detail line ('Song  ·  Djo  ·  3:20'), in seconds; 0 when there is none."""
    for bit in reversed([b.strip() for b in detail.split("\u00b7")]):
        m, _, s = bit.partition(":")
        if m.isdigit() and s.isdigit() and len(s) == 2:
            return int(m) * 60 + int(s)
    return 0


class ArtistBanner(QWidget):
    """The wide picture across the top of an artist's page, darkened toward the bottom, with their name and numbers over it."""
    HEIGHT = 240

    def __init__(self) -> None:
        super().__init__()
        self._pix: QPixmap | None = None
        self.setFixedHeight(self.HEIGHT)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 0, 28, 20)
        lay.setSpacing(2)
        lay.addStretch(1)
        self.name, self.stats = QLabel(""), QLabel("")
        self.name.setStyleSheet("color: #ffffff; font-size: 30pt; font-weight: 800; background: transparent;")
        self.stats.setStyleSheet("color: rgba(255, 255, 255, 215); font-size: 10pt; background: transparent;")
        lay.addWidget(self.name)
        lay.addWidget(self.stats)

    def set_pixmap(self, pix: QPixmap | None) -> None:
        self._pix = pix
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, 16, 16)
        p.setClipPath(path)
        p.fillPath(path, T.input)
        if self._pix is not None and not self._pix.isNull():
            scaled = self._pix.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(0, 0, scaled, (scaled.width() - self.width()) // 2, (scaled.height() - self.height()) // 4,
                         self.width(), self.height())
        shade = QLinearGradient(0, rect.height() * 0.3, 0, rect.height())
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        shade.setColorAt(1.0, QColor(0, 0, 0, 205))
        p.fillRect(rect, shade)


class ResonanceMixin:
    # ===================================================================================================
    # the queue: a panel that slides out from the right edge instead of a tab
    # ===================================================================================================
    def _build_queue_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("queuePanel")
        panel.setMinimumWidth(0)
        panel.setMaximumWidth(0)
        T.bind_css(panel, lambda: f"QFrame#queuePanel {{ border-left: 1px solid {T.card_border.name()}; }}")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(14, 12, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        title = QLabel("Queue")
        T.bind_css(title, lambda: f"color: {T.title.name()}; font-size: 13pt; font-weight: 700;")
        head.addWidget(title)
        head.addStretch(1)
        close = IconButton("close", "Close the queue", 28, 15)
        close.clicked.connect(lambda: self._queue_toggle(False))
        head.addWidget(close)
        lay.addLayout(head)
        body = self._build_queue_tab()  # the same shuffle / repeat / clear bar and list as before, now in the panel
        body.setMinimumWidth(QUEUE_W - 16)  # (the panel narrows while it slides; its content does not squeeze)
        lay.addWidget(body, 1)
        self._q_open = False
        self._q_anim = QPropertyAnimation(panel, b"maximumWidth", self)
        self._q_anim.setDuration(200)
        return panel

    def _queue_toggle(self, on: bool | None = None) -> None:
        on = (not self._q_open) if on is None else bool(on)
        self._q_open = on
        anim = self._q_anim
        anim.stop()
        anim.setStartValue(self.q_panel.maximumWidth())
        anim.setEndValue(QUEUE_W if on else 0)
        anim.setDuration(200 if motion.on() else 1)
        anim.start()
        self._queue_style_toggle()
        if on:
            self._queue_refresh()

    def _queue_style_toggle(self) -> None:
        if hasattr(self, "q_toggle"):
            self.q_toggle.set_icon("list", "accent" if self._q_open else "soft")
            self.q_toggle.setToolTip("Close the queue (Ctrl+Shift+Q)" if self._q_open else "Show the queue (Ctrl+Shift+Q)")

    # ===================================================================================================
    # songs: playing, queueing and their menu (a song is an album of one track, played through yt-dlp)
    # ===================================================================================================
    @staticmethod
    def _rs_song_item(album: st.Album) -> QueueItem:
        return QueueItem(album.title, album.title, ytmusic.PREFIX + album.ident.removeprefix(ytmusic.SONG), album.art or "",
                         album.provider, album.ident, 0, album.detail, _seconds(album.detail))

    def _rs_play_songs(self, songs: list[st.Album], start: int = 0) -> None:
        """Play a song and carry on with the ones listed after it (the way a music app plays from a list of songs)."""
        songs = [s for s in songs if s.ident.startswith(ytmusic.SONG)]
        if not songs or not 0 <= start < len(songs):
            return
        cur = self.pq.current()
        if cur is not None and cur.ident == songs[start].ident and self._st_player is not None:
            self._st_toggle_pause()
            return
        self.pq.set([self._rs_song_item(s) for s in songs], start)
        self._st_play_index(self.pq.current_index)

    def _rs_items_from_files(self, album: st.Album, files: list) -> list[QueueItem]:
        out = []
        for i, f in enumerate(files):
            title = st.tidy_title(st._rest(f.name).rpartition("/")[2].rpartition(".")[0])[1]
            out.append(QueueItem(title, album.title, f.url, album.art or "", album.provider, album.ident, i, album.detail,
                                 int(getattr(f, "seconds", 0) or 0)))
        return out

    def _rs_enqueue_items(self, items: list[QueueItem], play_next: bool) -> None:
        if not items:
            return
        if self._st_index < 0:
            self.pq.set(items, 0)
            self._st_play_index(self.pq.current_index)
            return
        (self.pq.insert_next if play_next else self.pq.append)(items)
        self._queue_changed()
        self.st_status.setText(f"{'Playing next' if play_next else 'Added to the queue'}: {plural(len(items), 'track')}.")
        self._toast(f"{'Playing next' if play_next else 'Added to the queue'}: {plural(len(items), 'track')}.", "ok", 2500)

    def _rs_enqueue(self, album: st.Album, play_next: bool) -> None:
        """Play next / Add to queue for anything shown as a tile: a song at once, an album once its tracks are listed."""
        if album.ident.startswith(ytmusic.SONG):
            self._rs_enqueue_items([self._rs_song_item(album)], play_next)
            return
        self._toast(f"Looking up {album.title}...", "info", 2000)
        threading.Thread(target=self._rs_enqueue_worker, args=(album, play_next, self.st_quality.currentData()), daemon=True).start()

    def _rs_play_album(self, album: st.Album) -> None:
        """The play button on an album's tile: start it where you are, without opening it, so browsing carries on. Pressing it
        again while that album is the one playing pauses and resumes it, as a song's does."""
        if album.ident.startswith(ytmusic.SONG):
            self._rs_play_songs([album], 0)
            return
        cur = self.pq.current()
        if cur is not None and cur.ident == album.ident and self._st_player is not None:
            self._st_toggle_pause()
            return
        self._toast(f"Playing {album.title}...", "info", 2000)
        threading.Thread(target=self._rs_enqueue_worker, args=(album, "play", self.st_quality.currentData()), daemon=True).start()

    def _rs_enqueue_worker(self, album: st.Album, play_next: bool | str, prefer: str) -> None:  # worker thread
        try:
            files, error = self._st_files(album.title, album, prefer), ""
        except Exception as exc:
            files, error = [], str(exc)
        self.ui_q.put(("ar_enqueue", 0, (album, files, play_next), error))

    # ---- autoplay: when the queue ends, carry on with songs YouTube Music thinks go with the last one -----------------------
    def _ra_set(self, on: bool) -> None:
        """The infinity button in the player (or the same switch from anywhere else)."""
        self._ra_on = bool(on)
        self._st_prefs_update({"autoplay": self._ra_on})
        self._st_sync_player_controls()
        if self._ra_on:
            self._ra_tried.clear()  # a seed that found nothing earlier may find something now
            self._ra_maybe_extend()
        self._toast("Autoplay is on: when the queue ends, related songs from YouTube Music play next." if self._ra_on
                    else "Autoplay is off: playback stops when the queue ends.", "info", 3500)
        if self._st_index >= 0:
            self.now_playing.set_can_skip(self.pq.can_step(-1), self._st_can_forward())

    def _ra_maybe_extend(self, waiting: bool = False) -> bool:
        """While the last track of the queue plays, ask for what comes after it (so it is ready, and its audio fetched, long
        before this one ends). True when a radio is on its way. Nothing is asked for twice from the same song."""
        if self._ra_busy:
            return True
        seed = autoplay.wanted_seed(self.pq, self._ra_on)
        if not seed or seed in self._ra_tried:
            return False
        self._ra_busy, self._ra_waiting = True, waiting
        self._ra_tried.add(seed)
        threading.Thread(target=self._ra_worker, args=(seed,), daemon=True).start()
        return True

    def _ra_continue(self) -> bool:
        """The queue ran out. True when autoplay has taken over (the next song starts when the radio arrives), False when
        playback should stop as it always did."""
        if not self._ra_maybe_extend(waiting=True):
            return False
        self._ra_waiting = True
        self.st_status.setText("Autoplay: finding songs like this one...")
        return True

    def _ra_worker(self, seed: str) -> None:  # worker thread
        try:
            if self._ra_provider is None:
                self._ra_provider = ytartists.ArtistProvider()
            songs, error = self._ra_provider.related(seed), ""
        except Exception as exc:
            songs, error = [], str(exc)
        self.ui_q.put(("ar_autoplay", 0, (seed, songs), error))

    def _ra_arrived(self, seed: str, songs: list, error: str) -> None:
        """The radio came back: queue its new songs after the last track and, if that already ended, start the first."""
        waiting, self._ra_busy, self._ra_waiting = self._ra_waiting, False, False
        if self.pq.upcoming() or (self._st_index < 0 and not waiting):
            return  # the person added songs, or stopped the player, while it was coming: leave the queue as they made it
        fresh = autoplay.fresh_songs(songs, autoplay.seen_ids(self.pq.items))
        if not fresh:
            if waiting:
                self._st_stop()
                self._toast("Autoplay found no related songs" + (f": {error}" if error else "."), "warn", 4000)
            return
        self.pq.append([self._rs_song_item(s) for s in fresh])
        self._queue_changed()
        if waiting and self.pq.step(1):
            self._st_play_index(self.pq.current_index)

    def _rs_song_menu(self, album: st.Album, anchor) -> None:
        menu = QMenu(self)
        if AUDIO_OK:
            menu.addAction("Play next").triggered.connect(lambda: self._rs_enqueue(album, True))
            menu.addAction("Add to queue").triggered.connect(lambda: self._rs_enqueue(album, False))
        store = self.media_store
        kept = store.in_library(album)
        menu.addAction("Remove from your library" if kept else "Add to your library").triggered.connect(lambda: self._rs_toggle_kept(album))
        sub = menu.addMenu("Add to playlist")
        for pid, name, _n in store.playlists():
            sub.addAction(name).triggered.connect(lambda _c=False, pid=pid: self._rs_add_to_playlist(album, pid))
        if sub.actions():
            sub.addSeparator()
        sub.addAction("New playlist...").triggered.connect(lambda: self._rs_add_to_new_playlist(album))
        liked = 0 in store.favourite_positions(album)
        menu.addAction("Unlike" if liked else "Like").triggered.connect(lambda: self._rs_like(album, not liked))
        who = ytartists.song_artist(album)
        if who:
            menu.addSeparator()
            menu.addAction(f"Go to {who}").triggered.connect(lambda: self._rs_open_artist_named(who))
        pos = anchor.mapToGlobal(anchor.rect().bottomLeft()) if hasattr(anchor, "mapToGlobal") else anchor
        menu.exec(pos)
        menu.deleteLater()

    def _rs_toggle_kept(self, album: st.Album) -> None:
        if self.media_store.in_library(album):
            self.media_store.remove_from_library(album)
        else:
            self.media_store.add_to_library(album)
        self._lib_refresh()
        self._media_refresh_budgets()

    def _rs_like(self, album: st.Album, on: bool) -> None:
        self.media_store.set_favourite(album, 0, on)
        self._pl_reload_picker(keep=True)
        self._st_sync_player_controls()

    def _rs_add_to_playlist(self, album: st.Album, pid: int) -> None:
        self.media_store.add_to_playlist(pid, album, [0])
        self._pl_reload_picker(keep=True)
        self._toast(f"Added to {self.media_store.playlist_name(pid)}.", "ok", 2500)

    def _rs_add_to_new_playlist(self, album: st.Album) -> None:
        if name := self._pl_ask_name("New Playlist", "Name:", album.title):
            self._rs_add_to_playlist(album, self.media_store.create_playlist(name))

    def _rs_fill_songs(self, box: QVBoxLayout, rows: list, songs: list[st.Album], limit: int | None = None) -> None:
        """A list of SongRows in `box`; `rows` is the page's own list of them (kept to find a row when its cover arrives)."""
        for w in rows:
            w.hide()  # (a visible widget made parentless flashes up as a window)
            w.setParent(None)
            w.deleteLater()
        rows.clear()
        for i, album in enumerate(songs[:limit] if limit else songs):
            self._st_want_art(album.art)
            who = ytartists.song_artist(album)
            length = next((b.strip() for b in album.detail.split("\u00b7") if ":" in b and b.strip().replace(":", "").isdigit()), "")
            row = SongRow(album.title, who, length, album.art, self._st_art_cache.get(album.art))
            row.play.connect(lambda i=i, s=songs: self._rs_play_songs(s, i))
            row.moreClicked.connect(lambda w, a=album: self._rs_song_menu(a, w))
            row.menuRequested.connect(lambda pos, a=album: self._rs_song_menu(a, pos))
            box.addWidget(row)
            rows.append(row)

    # ===================================================================================================
    # search: the top result and a Songs list above the artists and albums
    # ===================================================================================================
    def _rs_build_search_extras(self, results: QVBoxLayout) -> None:
        """Widgets at the top of the Search tab's results (the page adds them before the artists)."""
        self.st_top_box = QVBoxLayout()
        self.st_top_box.setContentsMargins(0, 0, 0, 0)
        self.st_top_label = QLabel("Top result")
        self.st_songs_label = QLabel("Songs")
        for label in (self.st_top_label, self.st_songs_label):
            label.setVisible(False)
            T.bind_css(label, lambda: f"color: {T.title.name()}; font-weight: 600; font-size: 11pt; padding: 8px 0 6px 0;")
        self.st_songs_col = QVBoxLayout()
        self.st_songs_col.setSpacing(0)
        self.st_songs_more = QPushButton("Show more songs")
        self.st_songs_more.setFlat(True)
        self.st_songs_more.setVisible(False)
        self.st_songs_more.clicked.connect(self._rs_show_more_songs)
        self._st_songs: list[st.Album] = []
        self._st_song_rows: list[SongRow] = []
        self._st_top_card: TopCard | None = None
        top_host = QWidget()
        top_host.setLayout(self.st_top_box)
        songs_host = QWidget()
        songs_host.setLayout(self.st_songs_col)
        self._st_top_host, self._st_songs_host = top_host, songs_host
        for w in (self.st_top_label, top_host, self.st_songs_label, songs_host):
            results.addWidget(w)
        results.addWidget(self.st_songs_more, 0, Qt.AlignmentFlag.AlignLeft)
        top_host.setVisible(False)
        songs_host.setVisible(False)

    def _rs_clear_search_extras(self) -> None:
        if self._st_top_card is not None:
            self._st_top_card.hide()  # (a visible widget made parentless flashes up as a window)
            self._st_top_card.setParent(None)
            self._st_top_card.deleteLater()
            self._st_top_card = None
        self._st_songs = []
        for w in self._st_song_rows:
            w.hide()  # (a visible widget made parentless flashes up as a window)
            w.setParent(None)
            w.deleteLater()
        self._st_song_rows = []
        self._rs_sync_search_extras()

    def _rs_sync_search_extras(self) -> None:
        """The top result and the songs show with the list of results, not while one album is open."""
        listing = self._st_detail is None
        top, songs = self._st_top_card is not None and listing, bool(self._st_songs) and listing
        self.st_top_label.setVisible(top)
        self._st_top_host.setVisible(top)
        self.st_songs_label.setVisible(songs)
        self._st_songs_host.setVisible(songs)
        self.st_songs_more.setVisible(songs and len(self._st_song_rows) < len(self._st_songs))

    def _rs_on_top(self, top, error: str) -> None:
        if self._st_top_card is not None:
            self._st_top_card.hide()  # (a visible widget made parentless flashes up as a window)
            self._st_top_card.setParent(None)
            self._st_top_card.deleteLater()
            self._st_top_card = None
        if top is None:
            self._rs_sync_search_extras()
            return
        if top.kind == "artist":
            a = top.artist
            card = TopCard(a.name, "Artist", a.subtitle, a.art, round_cover=True, can_play=False)
            card.opened.connect(lambda a=a: self._st_open_artist(a))
            art = a.art
        elif top.kind == "song":
            album = top.album
            card = TopCard(album.title, "Song", ytartists.song_artist(album), album.art, can_play=AUDIO_OK)
            card.opened.connect(lambda al=album: self._rs_play_songs([al], 0))
            card.played.connect(lambda al=album: self._rs_play_songs([al], 0))
            art = album.art
            self._gp_warm_url(ytmusic.PREFIX + album.ident.removeprefix(ytmusic.SONG))  # the top song starts at once when pressed
        else:
            album = top.album
            card = TopCard(album.title, "Album", album.detail, album.art, can_play=AUDIO_OK)
            card.opened.connect(lambda al=album: self._st_open_album(al))
            card.played.connect(lambda al=album: self._rs_play_album(al))
            art = album.art
        self._st_want_art(art)
        card.set_cover(self._st_art_cache.get(art))
        self._st_top_card = card
        self.st_top_box.addWidget(card)
        self.st_empty.setVisible(False)
        self._rs_sync_search_extras()

    def _rs_on_songs(self, songs: list, error: str) -> None:
        self._st_songs = list(songs or [])
        self._rs_fill_songs(self.st_songs_col, self._st_song_rows, self._st_songs, SONGS_FIRST)
        if self._st_songs:
            self.st_empty.setVisible(False)
        self._rs_sync_search_extras()

    def _rs_show_more_songs(self) -> None:
        self._rs_fill_songs(self.st_songs_col, self._st_song_rows, self._st_songs)
        self._rs_sync_search_extras()

    # ===================================================================================================
    # the artist page
    # ===================================================================================================
    def _build_artist_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        self.ap_back = QPushButton("Back")
        self.ap_back.setFlat(True)
        self.ap_back.setCursor(Qt.CursorShape.PointingHandCursor)
        T.bind(self.ap_back, lambda: self.ap_back.setIcon(icons.icon("chevron-left", T.fg2, 16)))
        self.ap_back.clicked.connect(self._ap_back)
        head.addWidget(self.ap_back)
        head.addStretch(1)
        lay.addLayout(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 8, 12)
        col.setSpacing(6)
        self.ap_banner = ArtistBanner()
        col.addWidget(self.ap_banner)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.ap_play = accent_button("Play")
        self.ap_play.clicked.connect(lambda: self._ap_play(False))
        self.ap_shuffle = QPushButton("Shuffle")
        symbolize(self.ap_shuffle, "shuffle", "Shuffle this artist's top songs")
        self.ap_shuffle.clicked.connect(lambda: self._ap_play(True))
        self.ap_follow = QPushButton("Follow")
        self.ap_follow.clicked.connect(self._ap_toggle_follow)
        for b in (self.ap_play, self.ap_shuffle, self.ap_follow):
            actions.addWidget(b)
        actions.addStretch(1)
        col.addLayout(actions)
        self.ap_status = hint("", live=True)
        col.addWidget(self.ap_status)
        self.ap_about = QLabel("")
        self.ap_about.setWordWrap(True)
        self.ap_about.setVisible(False)
        T.bind_css(self.ap_about, lambda: f"color: {T.fg2.name()};")
        self.ap_more = QPushButton("More")
        self.ap_more.setFlat(True)
        self.ap_more.setVisible(False)
        self.ap_more.clicked.connect(self._ap_toggle_about)
        col.addWidget(self.ap_about)
        col.addWidget(self.ap_more, 0, Qt.AlignmentFlag.AlignLeft)
        self.ap_songs_label = QLabel("Top songs")
        T.bind_css(self.ap_songs_label, lambda: f"color: {T.title.name()}; font-size: 13pt; font-weight: 700; padding-top: 8px;")
        col.addWidget(self.ap_songs_label)
        self.ap_songs_col = QVBoxLayout()
        self.ap_songs_col.setSpacing(0)
        col.addLayout(self.ap_songs_col)
        self._ap_rows: list[SongRow] = []
        self.ap_albums = HomeStrip("Albums", can_play=AUDIO_OK)
        self.ap_singles = HomeStrip("Singles & EPs", can_play=AUDIO_OK)
        self.ap_similar = HomeStrip("Fans also like", can_play=False)
        for key, strip in (("ap_albums", self.ap_albums), ("ap_singles", self.ap_singles)):
            strip.opened.connect(lambda album: self._st_open_album(album))
            strip.played.connect(lambda album: self._rs_play_album(album))
            strip.moreClicked.connect(lambda w, album: self._lib_menu(w, album, []))
            self._home_strips[key] = strip
            col.addWidget(strip)
        self.ap_similar.opened.connect(lambda album: self._st_open_artist(ytartists.as_artist(album)))
        self._home_strips["ap_similar"] = self.ap_similar
        col.addWidget(self.ap_similar)
        col.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self._art_todo: collections.deque = collections.deque()  # (album, artist names to try): covers still to look up
        self._art_lock = threading.Lock()
        self._art_running = False
        self._ap_token = 0
        AlbumTile.artist_opener = self._rs_open_artist_named  # an artist's name under an album, anywhere, opens their page
        self._ap_artist: ytartists.Artist | None = None
        self._ap_page: ytartists.ArtistPage | None = None
        self._ap_return = "Search"
        self._ap_retried: set[str] = set()
        self._ap_art = ""
        self._ap_about_full = ""
        self._ap_about_open = False
        return page

    def _st_open_artist(self, artist) -> None:
        """An artist's tile (or name) was clicked: their page opens, with top songs, albums, singles and similar artists."""
        if isinstance(artist, st.Album):
            artist = ytartists.as_artist(artist)
        if self.media_stack.currentIndex() == 0:
            self._ap_return = self.media_tabs.tabText(self.media_tabs.currentIndex()) or "Search"
        self._ap_token += 1
        self._ap_artist, self._ap_page = artist, None
        self._ap_art = artist.art
        self.ap_banner.name.setText(artist.name)
        self.ap_banner.stats.setText(artist.subtitle)
        self.ap_banner.set_pixmap(self._st_art_cache.get(artist.art) if artist.art else None)
        if artist.art:
            self._st_want_art(artist.art)
        self.ap_status.setText("")
        self.ap_about.setVisible(False)
        self.ap_more.setVisible(False)
        self._rs_fill_songs(self.ap_songs_col, self._ap_rows, [])
        self.ap_songs_label.setVisible(False)
        for strip in (self.ap_albums, self.ap_singles):
            strip.setVisible(True)
            strip.set_loading(6)
        self.ap_similar.setVisible(False)
        self.ap_play.setEnabled(False)
        self.ap_shuffle.setEnabled(False)
        self._ap_sync_follow()
        self._media_show_tab("Artist")
        threading.Thread(target=ytartists.fetch, args=(self.ui_q.put, self._ap_token, "page", artist.ident),
                         kwargs={"store": self.media_store, "bypass": False}, daemon=True).start()

    def _rs_open_artist_named(self, name: str) -> None:
        """An artist known only by name (from an album's detail line): find them, then open the page."""
        self._ap_token += 1
        token = self._ap_token
        self._toast(f"Looking for {name}...", "info", 2000)
        threading.Thread(target=self._rs_resolve_worker, args=(token, name), daemon=True).start()

    def _rs_resolve_artist(self, name: str):
        """The artist a name means (the first artist YouTube Music finds for it, if it is about that name), remembered."""
        found = ytartists.remembered(self.media_store, f"yt:resolve:{name.casefold()}", 30 * 86400,
                                     lambda: ytartists.ArtistProvider().search(name, 3), ytartists._dump_artists,
                                     ytartists._load_artists)
        return next((a for a in found or () if st.match_score(name, a.name) >= 0.8), None)

    def _rs_resolve_worker(self, token: int, name: str) -> None:  # worker thread
        try:
            artist, error = self._rs_resolve_artist(name), ""
        except Exception as exc:
            artist, error = None, str(exc)
        self.ui_q.put(("ar_resolve", token, artist, error or ("" if artist else f"No artist called {name} found.")))

    def _ap_on_page(self, page, error: str) -> None:
        if self._ap_artist is None:
            return
        if error or page is None:
            self.ap_status.setText(f"Couldn't load {self._ap_artist.name}: {error}")
            for strip in (self.ap_albums, self.ap_singles):
                strip.set_message("")
                strip.setVisible(False)
            return
        self._ap_page = page
        artist = self._ap_artist = ytartists.Artist(page.ident or self._ap_artist.ident, page.name or self._ap_artist.name,
                                                    page.art or self._ap_artist.art, page.subscribers or self._ap_artist.subtitle)
        self.ap_banner.name.setText(artist.name)
        self.ap_banner.stats.setText("  \u00b7  ".join(x for x in (page.subscribers, page.views) if x))
        if page.art:
            self._ap_art = page.art
            self._st_want_art(page.art)
            self.ap_banner.set_pixmap(self._st_art_cache.get(page.art))
        self._ap_about_full, self._ap_about_open = page.description, False
        self._ap_show_about()
        self._rs_fill_songs(self.ap_songs_col, self._ap_rows, page.songs, 10)
        self.ap_songs_label.setVisible(bool(page.songs))
        self.ap_play.setEnabled(bool(page.songs) and AUDIO_OK)
        self.ap_shuffle.setEnabled(bool(page.songs) and AUDIO_OK)
        for strip, albums, empty in ((self.ap_albums, page.albums, "No albums."), (self.ap_singles, page.singles, "No singles or EPs.")):
            if albums:
                strip.setVisible(True)
                strip.set_albums(albums, subtitle=lambda a: a.detail)
                self._home_art(albums)
            else:
                strip.setVisible(False)
        if page.similar:
            self.ap_similar.setVisible(True)
            records = [ytartists.artist_album(a) for a in page.similar]
            self.ap_similar.set_albums(records, subtitle=lambda a: a.detail.partition("\u00b7")[2].strip(), round_cover=True)
            self._home_art(records)
        else:
            self.ap_similar.setVisible(False)
        self.ap_status.setText("  \u00b7  ".join(page.notes))
        if not page.albums and not page.singles and artist.ident not in self._ap_retried:
            self._ap_retried.add(artist.ident)  # an id that gives an empty page: try the artist the search finds under that name
            threading.Thread(target=self._ap_retry_worker, args=(self._ap_token, artist.name), daemon=True).start()
        self._art_hunt(page.albums + page.singles, [artist.name])  # covers YouTube Music left out
        if page.songs:
            self._gp_warm_url(ytmusic.PREFIX + page.songs[0].ident.removeprefix(ytmusic.SONG))
        record = ytartists.artist_album(artist)
        if self.media_store.is_following(record):  # looked at: whatever is listed now is no longer new
            self.media_store.follow_artist(record)
            listed = page.albums + page.singles
            ytmusic.mark_seen(self.media_store, record, listed)
            known = {a.ident for a in listed}
            self._home_albums["new"] = [a for a in self._home_albums.get("new", []) if a.ident not in known]
            self._home_new_refresh()

    def _ap_retry_worker(self, token: int, name: str) -> None:  # worker thread
        try:
            artist = self._rs_resolve_artist(name)
        except Exception:
            artist = None
        self.ui_q.put(("ar_retry", token, artist, ""))

    def _ap_show_about(self) -> None:
        text = self._ap_about_full
        long = len(text) > 260
        self.ap_about.setText(text if self._ap_about_open or not long else text[:257].rstrip() + "...")
        self.ap_about.setVisible(bool(text))
        self.ap_more.setVisible(long)
        self.ap_more.setText("Less" if self._ap_about_open else "More")

    def _ap_toggle_about(self) -> None:
        self._ap_about_open = not self._ap_about_open
        self._ap_show_about()

    def _ap_play(self, shuffle: bool) -> None:
        page = self._ap_page
        if page is None or not page.songs:
            return
        self.pq.set_shuffle(shuffle)
        self._rs_play_songs(page.songs, 0)

    def _ap_sync_follow(self) -> None:
        a = self._ap_artist
        following = a is not None and self.media_store.is_following(ytartists.artist_album(a))
        self.ap_follow.setText("Following" if following else "Follow")
        self.ap_follow.setToolTip("Stop following this artist" if following else "Follow this artist")

    def _ap_toggle_follow(self) -> None:
        a = self._ap_artist
        if a is None:
            return
        record = ytartists.artist_album(a)
        if self.media_store.is_following(record):
            self.media_store.unfollow_artist(record)
            self.ap_status.setText(f"Unfollowed {a.name}.")
        else:
            self.media_store.follow_artist(record)
            if self._ap_page is not None:  # what exists now is not new
                ytmusic.mark_seen(self.media_store, record, self._ap_page.albums + self._ap_page.singles)
            self.ap_status.setText(f"Following {a.name}.")
        self._ap_sync_follow()
        self._home_following_refresh()

    def _ap_back(self) -> None:
        self._ap_token += 1  # an answer still on its way is dropped
        self._media_show_tab(self._ap_return or "Search")

    # ---- covers YouTube did not give ----------------------------------------------------------------
    def _art_hunt(self, albums: list, names=()) -> None:
        """Queue these albums, those with no cover, for a MusicBrainz lookup. One worker does them all, a lookup a second; each
        cover found is shown wherever the album is (a tile, the open album, the player's disc). Safe from any thread."""
        with self._art_lock:
            queued = {id(a) for a, _ in self._art_todo}
            for album in albums:
                if album.art or album.ident.startswith(ytmusic.SONG) or id(album) in queued:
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
                self.ui_q.put(("ar_art", 0, album, ""))
            if asked:
                time.sleep(musicbrainz.PAUSE)

    def _art_arrived(self, album) -> None:
        """A cover was found for this album: give it to its tiles, the open album and the playing track."""
        self._st_want_art(album.art)
        for strip in self._home_strips.values():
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

    # ===================================================================================================
    # Home: made from what you play and who you follow
    # ===================================================================================================
    def _build_home_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(6)
        bar = QHBoxLayout()
        self.home_status = hint("")
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda _c=False: self._home_load(force=True))
        symbolize(refresh, "refresh", "Refresh: look for new music from the artists you play and follow")
        bar.addWidget(self.home_status, 1)
        bar.addWidget(refresh)
        lay.addLayout(bar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(4)
        self._home_strips: dict[str, HomeStrip] = {}
        self.home_welcome = EmptyState("music", "Your music shows up here.\nPlay something, or look around in Explore.")
        col.addWidget(self.home_welcome)
        for key, title in (("recent", "Recently played"), ("more", "More from artists you've played"),
                           ("new", "New from artists you follow"), ("following", "Artists you follow")):
            strip = HomeStrip(title, can_play=AUDIO_OK and key != "following")
            if key == "following":
                strip.opened.connect(lambda album: self._st_open_artist(album))
            else:
                strip.opened.connect(lambda album: self._st_open_album(album))
                strip.played.connect(lambda album: self._rs_play_album(album))
                strip.moreClicked.connect(lambda w, album: self._lib_menu(w, album, []))
            strip.setVisible(False)
            col.addWidget(strip)
            self._home_strips[key] = strip
        col.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self._home_albums: dict[str, list[st.Album]] = {}
        self._home_loaded = False  # filled the first time the player page is opened, not at launch
        self._home_token = 0
        self._home_checked_at = 0.0
        return tab

    def _st_page_shown(self) -> None:
        """The player page has just been opened: fill Explore (the tab it opens on), and draw a queue that changed while it was away."""
        if not self._ex_loaded and self.media_tabs.tabText(self.media_tabs.currentIndex()) == "Explore":
            self._ex_load()
        if self._q_stale and self._queue_visible():
            self._queue_refresh()

    def _lib_recent_refresh(self) -> None:
        """A play was logged (or the history cleared): Home's recent row follows."""
        if getattr(self, "_home_loaded", False):
            self._home_recent_refresh()

    def _home_recent_refresh(self) -> None:
        recent = self.media_store.recent_albums(30)
        self._home_albums["recent"] = recent
        strip = self._home_strips["recent"]
        if recent:
            strip.setVisible(True)
            strip.set_albums(recent, subtitle=lambda a: a.detail)
            self._home_art(recent)
        else:
            strip.setVisible(False)
        self._home_sync_welcome()

    def _home_following_refresh(self) -> None:
        artists = self.media_store.followed_artists()
        strip = self._home_strips["following"]
        strip.setVisible(bool(artists))
        if artists:
            strip.set_albums(artists, subtitle=lambda a: a.detail.partition("\u00b7")[2].strip(), round_cover=True)
            self._home_art(artists)
        self._home_sync_welcome()

    def _home_new_refresh(self) -> None:
        """New releases shown are the ones not yet seen: opening an artist (or following one) marks theirs as seen."""
        shown = [a for a in self._home_albums.get("new", [])]
        strip = self._home_strips["new"]
        strip.setVisible(bool(shown))
        if shown:
            strip.set_albums(shown, subtitle=lambda a: a.detail)
            self._home_art(shown)

    def _home_sync_welcome(self) -> None:
        self.home_welcome.setVisible(all(self._home_strips[k].isHidden() for k in ("recent", "more", "new", "following")))

    def _home_load(self, force: bool = False) -> None:
        self._home_loaded = True
        self._home_recent_refresh()
        self._home_following_refresh()
        self._home_token += 1
        token = self._home_token
        threading.Thread(target=self._home_feed_worker, args=(token, force), daemon=True).start()

    def _home_feed_worker(self, token: int, force: bool) -> None:  # worker thread
        store = self.media_store
        provider = ytartists.ArtistProvider()

        def releases_of(ident: str) -> list[st.Album]:
            def ask():
                d = provider.releases(ident)
                return homefeed.newest_first(d.albums + d.singles)
            return ytartists.remembered(store, f"yt:rel:{ident}", ytartists.PAGE_TTL, ask, st._albums_to_json, st._albums_from_json, force) or []
        try:
            plays = store.recent_plays(200)
            played = {(a.provider, a.ident) for a in plays}
            by_artist: dict[str, list[st.Album]] = {}
            for name, _n in homefeed.top_artists(plays, 5):
                try:
                    artist = self._rs_resolve_artist(name)
                    if artist is not None:
                        by_artist[name] = releases_of(artist.ident)
                except LinkError:
                    continue
                time.sleep(0.3)
            more = homefeed.more_from(by_artist, played)
            self.ui_q.put(("ar_home_more", token, more, ""))
        except Exception as exc:
            self.ui_q.put(("ar_home_more", token, [], f"{type(exc).__name__}: {exc}"))
        followed = store.followed_artists()
        if not followed:
            self.ui_q.put(("ar_home_new", token, [], ""))
            return
        try:
            new = ytmusic.check_new(store, followed, releases_of, pause=0.4, should_stop=lambda: token != self._home_token)
            self.ui_q.put(("ar_home_new", token, new, ""))
        except Exception as exc:
            self.ui_q.put(("ar_home_new", token, [], f"{type(exc).__name__}: {exc}"))

    def _home_on_more(self, albums: list, error: str) -> None:
        self._home_albums["more"] = albums
        strip = self._home_strips["more"]
        strip.setVisible(bool(albums))
        if albums:
            strip.set_albums(albums, subtitle=lambda a: a.detail)
            self._home_art(albums)
        self._home_sync_welcome()

    def _home_on_new(self, albums: list, error: str) -> None:
        self._home_albums["new"] = albums
        self._home_new_refresh()
        self._home_sync_welcome()

    # ===================================================================================================
    # Explore: YouTube Music's charts and moods, and KHInsider's lists as one more shelf
    # ===================================================================================================
    def _build_explore_tab(self) -> QWidget:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 12, 0, 0)
        outer.setSpacing(0)
        self.ex_stack = QStackedWidget()
        outer.addWidget(self.ex_stack, 1)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        bar = QHBoxLayout()
        self.ex_status = hint("")
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda _c=False: self._ex_load(force=True))
        symbolize(refresh, "refresh", "Refresh: fetch the charts and lists again (they are kept for a few hours)")
        bar.addWidget(self.ex_status, 1)
        bar.addWidget(refresh)
        lay.addLayout(bar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(4)

        def heading(text: str) -> QLabel:
            label = QLabel(text)
            T.bind_css(label, lambda: f"color: {T.fg3.name()}; font-weight: 700; font-size: 9pt; padding: 12px 0 0 0;")
            col.addWidget(label)
            return label
        heading("YOUTUBE MUSIC")
        self.ex_artists = HomeStrip("Top artists", can_play=False)
        self.ex_artists.opened.connect(lambda album: self._st_open_artist(album))
        self.ex_genres = HomeStrip("Genre playlists", can_play=AUDIO_OK)
        self.ex_moods = QWidget()  # one carousel of large coloured cards for each kind: moods & moments, genres...
        self.ex_moods_col = QVBoxLayout(self.ex_moods)
        self.ex_moods_col.setContentsMargins(0, 0, 0, 0)
        self.ex_moods_col.setSpacing(0)
        self._ex_mood_strips: list[MoodStrip] = []
        self.ex_mood_strip = HomeStrip("", can_play=AUDIO_OK)
        for strip in (self.ex_genres, self.ex_mood_strip):
            strip.opened.connect(lambda album: self._st_open_album(album))
            strip.played.connect(lambda album: self._rs_play_album(album))
            strip.moreClicked.connect(lambda w, album: self._lib_menu(w, album, []))
        for key, strip in (("ex_artists", self.ex_artists), ("ex_genres", self.ex_genres),
                           ("ex_mood", self.ex_mood_strip)):  # so a cover that arrives later finds these tiles too
            self._home_strips[key] = strip
        for w in (self.ex_artists, self.ex_genres, self.ex_moods, self.ex_mood_strip):
            col.addWidget(w)
        self.ex_mood_strip.setVisible(False)
        heading("GAME SOUNDTRACKS  \u00b7  KHINSIDER")
        from .soundtrack_page import HOME_ROWS
        for key, title in HOME_ROWS:
            strip = HomeStrip(title, can_see_all=True, can_play=AUDIO_OK)
            strip.opened.connect(lambda album: self._st_open_album(album))
            strip.played.connect(lambda album: self._rs_play_album(album))
            strip.moreClicked.connect(lambda w, album: self._lib_menu(w, album, []))
            strip.seeAll.connect(lambda k=key: self._home_see_all(k))
            col.addWidget(strip)
            self._home_strips[key] = strip
        browse = QPushButton("Browse KHInsider by platform, year or letter...")
        browse.clicked.connect(self._ex_open_browse)
        col.addWidget(browse, 0, Qt.AlignmentFlag.AlignLeft)
        col.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self.ex_stack.addWidget(page)
        browse_page = QWidget()
        bl = QVBoxLayout(browse_page)
        bl.setContentsMargins(0, 0, 0, 0)
        back = QPushButton("Explore")
        back.setFlat(True)
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        T.bind(back, lambda: back.setIcon(icons.icon("chevron-left", T.fg2, 16)))
        back.clicked.connect(lambda: self.ex_stack.setCurrentIndex(0))
        bl.addWidget(back, 0, Qt.AlignmentFlag.AlignLeft)
        bl.addWidget(self._build_browse_tab(), 1)
        self.ex_stack.addWidget(browse_page)
        self._ex_song_list: list[st.Album] = []
        self._ex_loaded = False
        self._ex_token = 0
        self._ex_art_token = 0
        return tab

    def _ex_play_song(self, album) -> None:
        songs = self._ex_song_list
        at = next((i for i, s in enumerate(songs) if s.ident == album.ident), -1)
        if at >= 0:
            self._rs_play_songs(songs, at)

    def _ex_open_browse(self) -> None:
        self.ex_stack.setCurrentIndex(1)
        if not self._br_consoles:
            self._br_load_consoles()

    def _ex_load(self, force: bool = False) -> None:
        self._ex_loaded = True
        self._ex_token += 1
        token = self._ex_token
        self.ex_status.setText("Loading...")
        for strip in (self.ex_genres,):
            strip.set_loading(8)
        self.ex_artists.set_loading(8, round_cover=True)
        for key in ("new", "top40", "newly", "recent6", "alltime"):
            if key in self._home_strips:
                self._home_strips[key].set_loading(8)
        for kind in ("charts", "moods"):
            threading.Thread(target=ytartists.fetch, args=(self.ui_q.put, token, kind),
                             kwargs={"store": self.media_store, "bypass": force}, daemon=True).start()
        threading.Thread(target=self._home_worker, args=(force,), daemon=True).start()

    def _home_worker(self, force: bool) -> None:  # worker thread: KHInsider's lists (kept for a few hours)
        from .soundtrack_page import HOME_ROWS, HOME_TILES, HOME_TTL
        provider = st.KHInsiderProvider()
        for key, _title in HOME_ROWS:
            cache_key = f"home:{key}"
            albums, error = None, ""
            if not force and (cached := self.media_store.web_get(cache_key, HOME_TTL)):
                albums = st._albums_from_json(cached)
            if not albums:
                try:
                    if key == "new":
                        albums, _pages = provider.latest(1)
                    else:
                        albums, _pages = provider.ranked({"recent6": "recent"}.get(key, key))
                    albums = albums[:HOME_TILES * 4]
                    if albums:
                        self.media_store.web_put(cache_key, st._albums_to_json(albums))
                except LinkError as exc:
                    albums, error = [], str(exc)
                except Exception as exc:
                    albums, error = [], f"{type(exc).__name__}: {exc}"
                time.sleep(0.4)
            self.ui_q.put(("st_home", key, albums, error))
        self.ui_q.put(("st_home", "", [], ""))

    def _ex_on_charts(self, charts, error: str) -> None:
        self.ex_status.setText("" if not error else f"YouTube Music: {error}")
        if charts is None:
            for strip in (self.ex_artists, self.ex_genres):
                strip.set_message(error or "Nothing here.")
            return
        records = [ytartists.artist_album(a) for a in charts.artists[:30]]
        if records:
            self.ex_artists.set_albums(records, subtitle=lambda a: a.detail.partition("\u00b7")[2].strip(), round_cover=True)
            self._home_art(records)
            self._ex_art_token += 1
            threading.Thread(target=self._ex_artist_worker, args=(self._ex_art_token, records[:24]), daemon=True).start()
        else:
            self.ex_artists.set_message("No artist chart is offered for this region.")
        self.ex_genres.setVisible(bool(charts.lists))
        if charts.lists:
            self.ex_genres.set_albums(charts.lists, subtitle=lambda a: a.detail)
            self._home_art(charts.lists)

    def _ex_artist_worker(self, token: int, records: list) -> None:  # worker thread
        """The artists chart often comes without pictures, or with an id that opens an empty page. Each artist is found again by
        name (the way the Search tab finds them; remembered for a month) and takes the picture and id of that."""
        for record in records:
            if token != self._ex_art_token:
                return
            try:
                artist = self._rs_resolve_artist(record.title)
            except Exception:
                artist = None
            if artist is not None:
                self.ui_q.put(("ar_artist_fix", 0, (record, artist), ""))
            time.sleep(0.15)

    def _ex_fix_artist(self, record, artist) -> None:
        record.ident = artist.ident
        if artist.art:
            record.art = artist.art
        for tile in self.ex_artists.tiles():
            if getattr(tile, "album", None) is record:
                tile.art = record.art
                self._st_want_art(record.art)
                if (pix := self._st_art_cache.get(record.art)) is not None:
                    tile.set_cover(pix)

    def _ex_on_moods(self, moods, error: str) -> None:
        for strip in self._ex_mood_strips:
            strip.hide()  # (a visible widget made parentless flashes up as a window)
            strip.setParent(None)
            strip.deleteLater()
        self._ex_mood_strips = []
        for section, picks in moods or []:
            strip = MoodStrip(section)
            strip.set_moods(picks[:40])
            strip.picked.connect(self._ex_pick_mood)
            self.ex_moods_col.addWidget(strip)
            self._ex_mood_strips.append(strip)
        self.ex_moods.setVisible(bool(self._ex_mood_strips))

    def _ex_pick_mood(self, name: str, params: str) -> None:
        for strip in self._ex_mood_strips:
            strip.select(params)
        self.ex_mood_strip.title.setText(name)
        self.ex_mood_strip.setVisible(True)
        self.ex_mood_strip.set_loading(8)
        self._ex_token += 1
        threading.Thread(target=ytartists.fetch, args=(self.ui_q.put, self._ex_token, "mood_playlists", params),
                         kwargs={"store": self.media_store}, daemon=True).start()

    def _ex_on_mood_playlists(self, albums, error: str) -> None:
        if albums:
            self.ex_mood_strip.set_albums(albums, subtitle=lambda a: a.detail)
            self._home_art(albums)
        else:
            self.ex_mood_strip.set_message(error or "Nothing found for that one.")

    # ===================================================================================================
    # events from worker threads that are not about the search in progress
    # ===================================================================================================
    def _rs_on_event(self, kind: str, token: int, result, error: str) -> bool:
        """Handle the answers that carry their own token. True when `kind` was one of them."""
        if kind == "ar_page":
            if token == self._ap_token:
                self._ap_on_page(result, error)
        elif kind == "ar_resolve":
            if token == self._ap_token:
                if result is not None:
                    self._st_open_artist(result)
                else:
                    self._toast(error or "Artist not found.", "warn", 3000)
        elif kind in ("ar_home_more", "ar_home_new"):
            if token == self._home_token:
                (self._home_on_more if kind == "ar_home_more" else self._home_on_new)(result or [], error)
        elif kind in ("ar_charts", "ar_moods"):
            (self._ex_on_charts if kind == "ar_charts" else self._ex_on_moods)(result, error)
        elif kind == "ar_mood_playlists":
            self._ex_on_mood_playlists(result, error)
        elif kind == "ar_autoplay":
            self._ra_arrived(*result, error)
        elif kind == "ar_import":
            if token == self._yti_token:
                self._yti_on_event(result, error)
        elif kind == "ar_enqueue":
            album, files, play_next = result
            if files and play_next == "play":  # the play button on a tile: this album replaces the queue and starts
                self.pq.set(self._rs_items_from_files(album, files), 0)
                self._st_play_index(self.pq.current_index)
            elif files:
                self._rs_enqueue_items(self._rs_items_from_files(album, files), play_next)
            else:
                self._toast(f"Couldn't list {album.title}" + (f": {error}" if error else "."), "warn", 3500)
        elif kind == "ar_artist_fix":
            self._ex_fix_artist(*result)
        elif kind == "ar_retry":
            if token == self._ap_token and self._ap_artist is not None:
                if result is not None and result.ident != self._ap_artist.ident:
                    self._st_open_artist(result)  # the same artist as the search finds them: that page is the one that loads
                else:
                    self.ap_status.setText(f"No albums or singles are listed for {self._ap_artist.name}.")
        elif kind == "ar_art":
            self._art_arrived(result)
        elif kind == "ar_source":
            self._lib_on_source(result[0], result[1])
        elif kind == "ar_songs":
            if token == self._st_token:
                self._rs_on_songs(result or [], error)
        elif kind == "ar_top":
            if token == self._st_token:
                self._rs_on_top(result, error)
        else:
            return False
        return True

    def _st_on_artist_event(self, ev: tuple) -> None:
        kind, token, result, error = ev
        if self._rs_on_event(kind, token, result, error):
            return
        if token != self._st_token:  # a newer search has taken over
            return
        if kind == "ar_artists":
            self._st_on_artists(result or [], error)
        elif kind == "ar_albums":
            self._st_on_yt_albums(result or [], error)

    # ===================================================================================================
    # the Library: Albums, Artists, Songs and Playlists in one page
    # ===================================================================================================
    def _build_library_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._lib_filter = "albums"
        self._lib_buttons: dict[str, QPushButton] = {}
        group = QButtonGroup(tab)
        group.setExclusive(True)
        strip = SegmentedStrip()
        for key, label in libraryview.FILTERS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == "albums")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            T.bind_css(b, self._filter_css)  # the current filter is lit
            group.addButton(b)
            b.clicked.connect(lambda _c=False, k=key: self._lib_set_filter(k))
            self._lib_buttons[key] = b
            strip.add(b)
        strip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)  # as wide as its buttons, never stretched
        bar.addWidget(strip)
        from PySide6.QtWidgets import QComboBox, QLineEdit
        from .perf import debounce_text
        from .soundtrack_page import LIBRARY_SORTS
        self.lib_filter = QLineEdit()
        self.lib_filter.setPlaceholderText("Filter your library...")
        self.lib_filter.setClearButtonEnabled(True)
        self._search_field(self.lib_filter, 36)
        debounce_text(self.lib_filter, self._lib_refresh, 200)
        self.lib_sort = QComboBox()
        for label, key in LIBRARY_SORTS:
            self.lib_sort.addItem(label, key)
        self.lib_sort.setCurrentIndex(max(self.lib_sort.findData("title"), 0))  # alphabetical unless the person picks another order
        self.lib_sort.currentIndexChanged.connect(lambda *_: self._lib_refresh())
        self.lib_platform = QComboBox()
        self.lib_platform.addItem("All platforms", "")
        self.lib_platform.currentIndexChanged.connect(lambda *_: self._lib_refresh(keep_platforms=True))
        self.lib_rescan = QPushButton("Scan library")
        self.lib_rescan.clicked.connect(lambda _c=False: self._st_scan_local())
        symbolize(self.lib_rescan, "refresh", "Scan library: look again for soundtracks saved on this computer")
        self.lib_gap = QWidget()  # takes the room of the search box on the Playlists filter, so the buttons stay left
        self.lib_gap.setVisible(False)
        bar.addWidget(self.lib_filter, 1)
        bar.addWidget(self.lib_gap, 1)
        bar.addWidget(self.lib_sort)
        bar.addWidget(self.lib_platform)
        bar.addWidget(self.lib_rescan)
        lay.addLayout(bar)
        self.lib_stack = QStackedWidget()
        lay.addWidget(self.lib_stack, 1)
        # albums
        self.lib_scroll = QScrollArea()
        self.lib_scroll.setWidgetResizable(True)
        self.lib_scroll.setFrameShape(QFrame.Shape.NoFrame)
        shelf = QWidget()
        sl = QVBoxLayout(shelf)
        sl.setContentsMargins(0, 4, 8, 0)
        sl.setSpacing(0)
        self.lib_grid = AlbumGrid()
        self.lib_empty = EmptyState("music", "Your library is empty.\nPress the star on an album to keep it here: it streams "
                                             "from the source and takes almost no disk space.")
        sl.addWidget(self.lib_grid)
        sl.addWidget(self.lib_empty)
        sl.addStretch(1)
        self.lib_scroll.setWidget(shelf)
        self.lib_stack.addWidget(self.lib_scroll)
        # artists
        art_scroll = QScrollArea()
        art_scroll.setWidgetResizable(True)
        art_scroll.setFrameShape(QFrame.Shape.NoFrame)
        art_body = QWidget()
        al = QVBoxLayout(art_body)
        al.setContentsMargins(0, 4, 8, 0)
        self.lib_artists = AlbumGrid()
        self.lib_artists_empty = EmptyState("music", "No artists yet.\nFollow an artist, or keep an album or song, and they appear here.")
        al.addWidget(self.lib_artists)
        al.addWidget(self.lib_artists_empty)
        al.addStretch(1)
        art_scroll.setWidget(art_body)
        self.lib_stack.addWidget(art_scroll)
        # songs
        song_scroll = QScrollArea()
        song_scroll.setWidgetResizable(True)
        song_scroll.setFrameShape(QFrame.Shape.NoFrame)
        song_body = QWidget()
        self.lib_songs_col = QVBoxLayout(song_body)
        self.lib_songs_col.setContentsMargins(0, 4, 8, 0)
        self.lib_songs_col.setSpacing(0)
        self.lib_songs_empty = EmptyState("heart", "No songs yet.\nPress the heart on a track, or choose Add to your library on a song.")
        self.lib_songs_col.addWidget(self.lib_songs_empty)
        self.lib_songs_col.addStretch(1)
        song_scroll.setWidget(song_body)
        self.lib_stack.addWidget(song_scroll)
        self._lib_song_rows: list[SongRow] = []
        # playlists: the lists and favourites, as they were on their own tab
        self.lib_stack.addWidget(self._build_playlists_tab())
        self._lib_widgets: list[tuple[str, AlbumTile]] = []  # (cover address, tile) of the Albums filter
        self._lib_tiles: dict[str, tuple[AlbumTile, libraryview.AlbumItem]] = {}
        self._lib_source_asked: set[str] = set()
        self._lib_artist_tiles: list[tuple[str, AlbumTile]] = []
        self._lib_autosave = ""
        self._lib_refresh()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(1500, self._st_scan_local)  # once the window is up: find what is already saved
        return tab

    @staticmethod
    def _filter_css() -> str:
        # (one weight for both states: the strip is sized for the unlit buttons, and bolder text in a lit one was clipped)
        return (f"QPushButton {{ padding: 6px 18px; font-weight: 600; }} "
                f"QPushButton:checked {{ background: {T.select.name()}; color: {T.accent_text.name()}; "
                f"border: 1px solid {T.accent_text.name()}; }}")

    def _lib_set_filter(self, key: str) -> None:
        self._lib_filter = key
        for k, b in self._lib_buttons.items():
            b.setChecked(k == key)
        self.lib_stack.setCurrentIndex([k for k, _ in libraryview.FILTERS].index(key))
        for w in (self.lib_sort, self.lib_platform):
            w.setVisible(key == "albums")
        self.lib_filter.setVisible(key != "playlists")
        self.lib_gap.setVisible(key == "playlists")
        self.lib_rescan.setVisible(key != "playlists")
        if key == "playlists":
            self._pl_reload_picker()
        else:
            self._lib_refresh()

    def _lib_refresh(self, keep_platforms: bool = False) -> None:
        if not hasattr(self, "lib_stack"):
            return
        if self._lib_filter == "albums":
            self._lib_refresh_albums(keep_platforms)
        elif self._lib_filter == "artists":
            self._lib_refresh_artists()
        elif self._lib_filter == "songs":
            self._lib_refresh_songs()

    def _lib_refresh_albums(self, keep_platforms: bool = False) -> None:
        store = self.media_store
        if not keep_platforms:  # the platform list follows what the library holds
            current = self.lib_platform.currentData() or ""
            self.lib_platform.blockSignals(True)
            self.lib_platform.clear()
            self.lib_platform.addItem("All platforms", "")
            for name in store.library_platforms():
                self.lib_platform.addItem(name, name)
            self.lib_platform.setCurrentIndex(max(self.lib_platform.findData(current), 0))
            self.lib_platform.blockSignals(False)
        entries = store.library(self.lib_sort.currentData() or "added", text=self.lib_filter.text(),
                                platform=self.lib_platform.currentData() or "")
        items = libraryview.album_items(entries)
        old = getattr(self, "_lib_existing", {})
        self._lib_existing = {}
        self._lib_widgets, self._lib_tiles = [], {}
        everything = bool(items) or bool(store.library())
        self.lib_empty.setVisible(not items)
        self.lib_empty.setText("Nothing matches that filter." if everything and not items else
                               "Your library is empty.\nPress the star on an album to keep it here: it streams from the "
                               "source and takes almost no disk space.")
        from ..models import plural as _plural
        asked: list[libraryview.AlbumItem] = []
        for item in items:
            e = item.entry
            # Include the remote menu targets in the snapshot. Reconnect actions only
            # when the entry changes, even if a sort moves every tile.
            signature = dataclasses.astuple(item)
            before, tile = old.get(e.id, (None, None))
            changed = before != signature
            if changed:
                facts = [x for x in (e.platform, str(e.year) if e.year else "", _plural(e.track_count, "song") if e.track_count else "") if x]
                album = e.album()
                tile = AlbumTile(e.title, "  \u00b7  ".join(facts), item.badge, e.art, AUDIO_OK, artist=homefeed.artist_of(album))
                tile.setToolTip(e.title + (f"\nPlayed {_plural(e.play_count, 'time')}" if e.play_count else ""))
                tile.set_meta(item.badge, lit=item.saved)
                tile.opened.connect(lambda a=album: self._st_open_album(a))
                tile.played.connect(lambda a=album: self._rs_play_album(a))
                tile.moreClicked.connect(lambda w, a=album, rs=[x.album() for x in item.remotes]: self._lib_menu(w, a, rs))
                if item.downloadable:
                    tile.downloadClicked.connect(lambda it=item: self._lib_download(it))
            self._lib_existing[e.id] = (signature, tile)
            if item.downloadable:
                key = libraryview.release_key(e)
                self._lib_tiles[key] = (tile, item)
                known = store.web_get(f"dlsrc:{key}", SOURCE_TTL)
                if isinstance(known, dict):
                    self._lib_apply_source(tile, known.get("name", ""))
                else:
                    self._lib_apply_source(tile, "")
                    asked.append(item)
            self._lib_widgets.append((e.art, tile))
            if e.art:
                self._st_want_art(e.art)
                if changed:
                    tile.set_cover(self._st_art_cache.get(e.art))
        self.lib_grid.replace_tiles([tile for _, tile in self._lib_widgets])
        self._lib_ask_sources(asked)

    def _lib_apply_source(self, tile: AlbumTile, name: str) -> None:
        tile.set_downloadable(bool(name), f"Download from {name}" if name else "")

    def _lib_ask_sources(self, items: list) -> None:
        todo = [i for i in items if libraryview.release_key(i.entry) not in self._lib_source_asked]
        for i in todo:
            self._lib_source_asked.add(libraryview.release_key(i.entry))
        if todo:
            threading.Thread(target=self._lib_source_worker, args=([(libraryview.release_key(i.entry), i.entry.title) for i in todo],),
                             daemon=True).start()

    def _lib_source_worker(self, jobs: list) -> None:  # worker thread: one at a time, kind to the sites
        for key, title in jobs:
            try:
                found = st.find_download_source(title)
            except Exception:
                found = None
            name = self._provider_label(found.provider) if found else ""
            self.media_store.web_put(f"dlsrc:{key}", {"name": name})
            self.ui_q.put(("ar_source", 0, (key, name), ""))
            time.sleep(0.5)

    @staticmethod
    def _provider_label(provider: str) -> str:
        return {"khinsider": "KHInsider", "archive.org": "archive.org"}.get(provider, provider)

    def _lib_on_source(self, key: str, name: str) -> None:
        hit = self._lib_tiles.get(key)
        if hit is not None:
            self._lib_apply_source(hit[0], name)
        for r in self._st_rows:  # an album open on the Search tab
            if r.album.provider in ("ytmusic", "youtube") and libraryview.release_key_of(r.album.title) == key:
                self._rs_detail_source(r, name)

    def _lib_download(self, item) -> None:
        """Download on a streamed tile: open the album and save it (the saving path finds the files on KHInsider or archive.org)."""
        self._lib_autosave = item.remotes[0].ident
        self._st_open_album(item.remotes[0].album())

    def _rs_detail_source(self, r, name: str) -> None:
        if r.view is None:
            return
        r.view.save_btn.setEnabled(bool(name) and bool(r.files))
        r.view.save_btn.setToolTip(f"Save this album (from {name})" if name else "No download source has this album (KHInsider, archive.org)")

    def _rs_after_tracks(self, r, album: st.Album, files: list) -> None:
        """An album's tracks arrived: save it if a Download button asked for that, and look for a source for a streamed one."""
        if self._lib_autosave and self._lib_autosave == album.ident and files:
            self._lib_autosave = ""
            self._st_save([(r, list(files))])
        if album.provider in ("ytmusic", "youtube") and not album.ident.startswith(ytmusic.SONG) and files:
            key = libraryview.release_key_of(album.title)
            known = self.media_store.web_get(f"dlsrc:{key}", SOURCE_TTL)
            if isinstance(known, dict):
                self._rs_detail_source(r, known.get("name", ""))
            elif key not in self._lib_source_asked:
                self._lib_source_asked.add(key)
                threading.Thread(target=self._lib_source_worker, args=([(key, album.title)],), daemon=True).start()

    def _lib_refresh_artists(self) -> None:
        store = self.media_store
        text = self.lib_filter.text()
        items = [a for a in libraryview.artist_items(store.library(), store.followed_artists()) if libraryview.matches(a.name, text)]
        self.lib_artists.clear()
        self._lib_artist_tiles = []
        self.lib_artists_empty.setVisible(not items)
        for item in items:
            art = item.record.art if item.record else ""
            # just the picture and the name under it, centred: being here already says they are followed or kept
            tile = AlbumTile(item.name, "", "", art, can_play=False, can_more=False, round_cover=True, center=True)
            tile.opened.connect(lambda it=item: self._lib_open_artist(it))
            self.lib_artists.add_tile(tile, flow=False)
            self._lib_artist_tiles.append((art, tile))
            if art:
                self._st_want_art(art)
                tile.set_cover(self._st_art_cache.get(art))
        self.lib_artists.reflow()

    def _lib_open_artist(self, item) -> None:
        if item.record is not None:
            self._st_open_artist(ytartists.as_artist(item.record))
        else:
            self._rs_open_artist_named(item.name)

    def _lib_refresh_songs(self) -> None:
        store = self.media_store
        text = self.lib_filter.text()
        kept = [e.album() for e in libraryview.song_items(store.library()) if libraryview.matches(e.title, text)]
        liked = [(a, p) for a, p in store.favourites() if libraryview.matches(a.title, text)]
        for a, _p in liked:
            self._pl_load([a])
        for w in self._lib_song_rows:
            w.hide()  # (a visible widget made parentless flashes up as a window)
            w.setParent(None)
            w.deleteLater()
        self._lib_song_rows = []
        self._lib_song_entries: list = []  # what each row plays: ("song", album) or ("track", album, position)
        self.lib_songs_empty.setVisible(not kept and not liked)

        def add(row: SongRow, entry: tuple) -> None:
            self.lib_songs_col.insertWidget(len(self._lib_song_rows), row)
            self._lib_song_rows.append(row)
            self._lib_song_entries.append(entry)
        # one list, A to Z by song title: songs kept on their own and liked tracks together (a liked track's title is
        # "Track 3" until its album's list arrives, and the list is drawn again then)
        merged = [(libraryview.sort_key(a.title), ("song", a)) for a in kept]
        merged += [(libraryview.sort_key(self._pl_track(a, p)[0]), ("track", a, p)) for a, p in liked]
        for _key, entry in sorted(merged, key=lambda m: m[0]):
            album = entry[1]
            self._st_want_art(album.art)
            k = len(self._lib_song_rows)
            if entry[0] == "song":
                row = SongRow(album.title, ytartists.song_artist(album), "", album.art, self._st_art_cache.get(album.art))
                row.play.connect(lambda k=k: self._lib_play_songs(k))
                row.moreClicked.connect(lambda w, a=album: self._rs_song_menu(a, w))
                row.menuRequested.connect(lambda pos, a=album: self._rs_song_menu(a, pos))
            else:
                title, f = self._pl_track(album, entry[2])
                row = SongRow(title, album.title if f else f"{album.title}  (loading...)", "", album.art, self._st_art_cache.get(album.art))
                row.play.connect(lambda k=k: self._lib_play_songs(k))
            add(row, entry)

    def _lib_play_songs(self, start: int) -> None:
        items, first = [], 0
        for k, entry in enumerate(self._lib_song_entries):
            if entry[0] == "song":
                item = self._rs_song_item(entry[1])
            else:
                _kind, album, pos = entry
                title, f = self._pl_track(album, pos)
                if f is None:
                    continue
                item = QueueItem(title, album.title, f.url, album.art or "", album.provider, album.ident, pos, album.detail,
                                 int(f.seconds or 0))
            if k == start:
                first = len(items)
            items.append(item)
        if not items:
            self.st_status.setText("Those tracks are still loading.")
            return
        self.pq.set(items, first)
        self._st_play_index(self.pq.current_index)

    # ===================================================================================================
    # gapless playback: two players, the idle one holds the next track
    # ===================================================================================================
    def _gp(self) -> gapless.Gapless:
        if not hasattr(self, "_gp_state"):
            self._gp_state = gapless.Gapless()
            self._st_player_b = None
            self._st_output_b = None
            self._st_handoff_token = -1  # the play whose end was already handed to the idle player
        return self._gp_state

    def _gp_make_player(self):
        """A player and its output with the signals wired so that only the playing one drives the sidebar player."""
        player = QMediaPlayer(self)
        output = QAudioOutput(self)
        output.setVolume(self._st_output_level())
        player.setAudioOutput(output)
        player.mediaStatusChanged.connect(lambda s, p=player: self._st_media_status(s, p))
        player.errorOccurred.connect(lambda e, m, p=player: self._st_player_error(e, m, p))
        player.playbackStateChanged.connect(lambda state, p=player: self._st_state_changed(state, p))
        player.positionChanged.connect(lambda ms, p=player: self._st_on_position(ms, p))
        player.durationChanged.connect(lambda ms, p=player: self.now_playing.set_duration(ms) if p is self._st_player else None)
        return player, output

    def _st_state_changed(self, state, player) -> None:
        if player is not self._st_player:
            return  # the idle player pausing with the next track loaded says nothing about what is playing
        self.now_playing.set_playing(state == QMediaPlayer.PlaybackState.PlayingState)
        self._st_sync_icons()

    def _st_on_position(self, ms: int, player) -> None:
        if player is not self._st_player:
            return
        self.now_playing.set_position(ms)
        self._st_position_tick(ms)
        if (self._st_handoff_token != self._st_stream_token and self.pq.peek_next() >= 0
                and gapless.handoff_due(ms, int(player.duration() or 0))):
            nxt = self.pq.peek_next()
            pre = self._gp().preload
            if pre is not None and pre.ready and pre.index == nxt:  # the next track is loaded and waiting: start it now
                self._st_handoff_token = self._st_stream_token
                self._st_step(1, auto=True)

    def _gp_warm_url(self, url: str) -> None:
        """Get one track ready ahead of being asked for (the top song of a search, an artist's first song)."""
        gp = self._gp()
        if url in gp.warm or url in gp.warming:
            return
        gp.warming.add(url)
        threading.Thread(target=self._gp_warm_worker, args=(url, self.st_quality.currentData()), daemon=True).start()

    def _st_prefetch_next(self) -> None:
        """While this track plays: get the next few ready (a YouTube track downloaded, a khinsider page read), then hand
        the very next one to the idle player so it can start the moment this one ends."""
        gp = self._gp()
        prefer = self.st_quality.currentData()
        for _idx, url in gp.to_warm(self.pq):
            threading.Thread(target=self._gp_warm_worker, args=(url, prefer), daemon=True).start()
        self._gp_try_preload()
        self._ra_maybe_extend()  # the last track of the queue is playing: autoplay asks for what follows

    def _gp_warm_worker(self, url: str, prefer: str) -> None:  # worker thread
        source, local, error = "", False, ""
        try:
            if st.is_local_path(url):
                source, local = url, True
            else:
                key = f"{prefer}|{url}"
                if (cached := self.media_store.cache_path(key)) is not None:
                    source, local = str(cached), True
                else:
                    direct = st.resolve_url(url, prefer)  # a YouTube track is downloaded here: the file comes back
                    local = not direct.startswith(("http://", "https://"))
                    source = direct
                    if not local and self.media_store.audio_cache_limit() > 0:
                        source, local = self._gp_fetch_to_cache(key, direct) or (direct, False)
        except Exception as exc:  # only a head start: playing it later reports any problem
            error = str(exc)
        self.ui_q.put(("st_warm", url, source, local, error))

    def _gp_fetch_to_cache(self, key: str, url: str):
        """A khinsider track fetched whole into the audio cache, so the idle player opens a local file."""
        try:
            with http_open(url, timeout=30) as resp:
                data = resp.read(PREFETCH_KHI_MAX + 1)
            if len(data) > PREFETCH_KHI_MAX:
                return None
            ext = Path(urllib.parse.urlsplit(url).path).suffix or ".mp3"
            path = self.media_store.cache_put(key, data, ext)
            return (str(path), True) if path is not None else None
        except Exception:
            return None

    def _st_on_warm(self, url: str, source: str, local: bool, error: str) -> None:
        gp = self._gp()
        if source:
            gp.warmed(url, source, local)
        else:
            gp.failed(url)
        self._gp_try_preload()

    def _gp_try_preload(self) -> None:
        if not AUDIO_OK or self._st_index < 0:
            return
        gp = self._gp()
        want = gp.want_preload(self.pq)
        if want is None:
            return
        idx, url, source, local = want
        if self._st_player_b is None:
            self._st_player_b, self._st_output_b = self._gp_make_player()
        gp.loading(idx, url, source, local)
        player = self._st_player_b
        player.setSource(QUrl.fromLocalFile(source) if local else QUrl(source))
        player.pause()  # loads and buffers, and waits

    def _gp_swap_in(self, pre) -> bool:
        """Start the track the idle player holds and make it the playing one. False when it cannot be used."""
        new, old = self._st_player_b, self._st_player
        if new is None or old is None:
            return False
        self._st_player, self._st_player_b = new, old
        self._st_output, self._st_output_b = self._st_output_b, self._st_output
        self._st_output.setVolume(self._st_output_level())
        new.play()
        old.stop()
        old.setSource(QUrl())  # let go of the file
        self._st_cache_key = "" if self.pq.current() and self.pq.current().source == "ytmusic" else f"{self.st_quality.currentData()}|{pre.url}"
        np = self.now_playing
        np.set_duration(int(new.duration() or 0) or self.pq.current().seconds * 1000)
        np.set_position(0)
        np.set_playing(True)
        self._st_prefetch_next()
        return True

    def _gp_stop(self) -> None:
        gp = self._gp()
        gp.invalidate()
        if self._st_player_b is not None:
            self._st_player_b.stop()
            self._st_player_b.setSource(QUrl())
