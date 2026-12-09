"""Autoplay: when the queue runs out, carry on with songs YouTube Music says are related to the last one.

The rules live here, with no Qt and no network, so they are tested without a player: whether the queue is at its end,
which track to seed the radio from, and which of the songs that come back are new. The ytmusicapi call itself is
`ytartists.ArtistProvider.related`; the player (ui/soundtrack_page.py, ui/resonance.py) puts the two together.
"""
from __future__ import annotations

import re

from .mediaqueue import PlayQueue, QueueItem, REPEAT_OFF
from .soundtracks import Album
from .ytmusic import PREFIX, SONG

MAX_NEW = 20  # songs added by one radio fetch (it is fetched again from the last of them when those run out)
_VIDEO_ID = re.compile(r"[\w-]{11}")
YOUTUBE_SOURCES = frozenset({"youtube", "ytmusic"})  # QueueItem.source of a streamed song / of a YouTube Music release


def video_id(url: str) -> str:
    """The video id inside a `ytstream:` address, or '' for anything else (a khinsider page, a file on disk)."""
    if not url.startswith(PREFIX):
        return ""
    vid = url[len(PREFIX):]
    return vid if _VIDEO_ID.fullmatch(vid) else ""


def seed_of(item: QueueItem | None) -> str:
    """The video id a radio can start from, or '' when the track is not from YouTube."""
    if item is None or item.source not in YOUTUBE_SOURCES:
        return ""
    return video_id(item.url)


def seen_ids(items: list[QueueItem]) -> set[str]:
    """Every video already in the queue, played or waiting: autoplay never adds one of them again."""
    return {vid for item in items if (vid := video_id(item.url))}


def wanted_seed(pq: PlayQueue, enabled: bool) -> str:
    """The video to ask for related songs about, when the playing track is the last one and nothing would follow it.
    '' when autoplay is off, nothing plays, something is still to come, repeat would loop the queue anyway, or the
    last track is not from YouTube (a khinsider track has no related songs to ask for)."""
    if not enabled or pq.pos < 0 or pq.repeat != REPEAT_OFF or pq.upcoming():
        return ""
    return seed_of(pq.current())


def can_continue(pq: PlayQueue, enabled: bool) -> bool:
    """Whether 'next' has somewhere to go once the queue's own tracks are used up (the skip button stays lit)."""
    return bool(wanted_seed(pq, enabled))


def fresh_songs(songs: list[Album], seen: set[str], limit: int = MAX_NEW) -> list[Album]:
    """The songs of a radio that are not in the queue yet, in the order YouTube gave them."""
    out, taken = [], set(seen)
    for album in songs:
        vid = album.ident.removeprefix(SONG) if album.ident.startswith(SONG) else ""
        if not vid or vid in taken:
            continue
        taken.add(vid)
        out.append(album)
        if len(out) >= limit:
            break
    return out
