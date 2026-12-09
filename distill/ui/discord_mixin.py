"""The Discord part of the Media page: "Listening to Distill" on the person's profile, and Listen along (a friend's Join starts the same track at
the same moment). On by default, switched off in Settings > General; the pure parts live in distill/discordrpc.py. Mixed into SoundtrackMixin, which supplies the queue,
the player and the prefs."""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from .. import discordrpc as dc
from .. import homefeed
from .. import soundtracks as st
from ..constants import APP_DIR, DISCORD_APP_ID
from ..mediaqueue import QueueItem

TICK_MS = 1000
JUMP_MS = 3000  # a position this far from where playing would have put it is a seek: tell Discord


class DiscordMixin:
    def _dc_setup(self) -> None:
        """Get ready: the switch itself is in Settings > General (self.discord_check); this looks at it every second."""
        self._dc_presence = dc.Presence()
        self._dc_party = dc.new_party_id()
        self._dc_last: tuple | None = None
        self._dc_sent_at = 0.0
        self._dc_sent_pos = 0
        self._dc_join: dc.Join | None = None
        self._dc_on = False
        self._dc_timer = QTimer(self)
        self._dc_timer.setInterval(TICK_MS)
        self._dc_timer.timeout.connect(self._dc_tick)
        self._dc_timer.start()

    def _dc_enabled(self) -> bool:
        box = getattr(self, "discord_check", None)
        return bool(box is not None and box.isChecked())

    def _dc_switch(self, on: bool) -> None:
        self._dc_on = on
        self._dc_last = None
        if on:
            self._dc_presence.start(DISCORD_APP_ID)
            dc.register_launch(DISCORD_APP_ID, dc.launch_command(APP_DIR))  # so a Join can start Distill when it is closed
        else:
            self._dc_presence.clear()
            self._dc_presence.stop()

    def _dc_tick(self) -> None:
        on = self._dc_enabled()
        if on != self._dc_on:
            self._dc_switch(on)
        if label := getattr(self, "discord_status", None):
            label.setText(self._dc_presence.status if on else "")
        if not on:
            return
        for secret in self._dc_presence.take_joins():
            self._dc_listen_along(secret)
        item = self.pq.current()
        if item is None or self._st_player is None:
            if self._dc_last is not None:
                self._dc_last = None
                self._dc_presence.clear()
            return
        playing = self._st_is_playing()
        pos = int(self._st_player.position())
        key = (item.url, item.title, playing, self._st_stream_token)
        expected = self._dc_sent_pos + (int((time.monotonic() - self._dc_sent_at) * 1000) if playing else 0)
        if key == self._dc_last and abs(pos - expected) < JUMP_MS:
            return
        self._dc_last, self._dc_sent_at, self._dc_sent_pos = key, time.monotonic(), pos
        album = st.Album(item.source, item.ident, item.album, item.detail)
        artist = homefeed.artist_of(album)
        duration = int(self._st_player.duration() or 0) or item.seconds * 1000
        secret = dc.encode_join(item.url, item.title, artist, pos, playing)
        self._dc_presence.set(dc.build_activity(item.title, artist, item.album, item.art or "", pos, duration, playing, secret, self._dc_party))

    # ---- a friend pressed Join -----------------------------------------------------------------------------------------------------------
    def _dc_listen_along(self, secret: str) -> None:
        j = dc.decode_join(secret)
        if j is None:
            return
        source = "ytmusic" if j.kind == "y" else "khinsider"
        ident = ("v:" + j.ref) if j.kind == "y" else ""
        item = QueueItem(j.title or "Shared track", j.artist, j.url, "", source, ident, 0)
        self._dc_join = j  # the player moves to the right moment when the audio is loaded (the wait for it is counted in)
        self.pq.set([item], 0)
        self._st_play_index(self.pq.current_index)
        self._toast(f"Listening along: {j.title or 'a shared track'}" + (f" by {j.artist}" if j.artist else "") + ".", "ok", 6000)

    def _dc_apply_join_position(self) -> None:
        """Called when a track has loaded: if it was started by a Join, go to where the friend is now (once)."""
        j, self._dc_join = self._dc_join, None
        if j is not None and self._st_player is not None:
            self._st_player.setPosition(j.position())
