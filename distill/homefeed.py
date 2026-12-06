"""What Home shows from your listening: the artists you play, more from them, and new releases from the ones you follow.
Plain functions over albums and play history: no Qt, no network, so every rule is tested.

An album's artist is read from its detail line, which is how every source here writes it:
  YouTube Music release   'Djo  ·  Album  ·  2019'        (artist first)
  a song                  'Song  ·  Djo  ·  3:20'
  a YouTube playlist      'Album  ·  12 tracks'           (no artist: nothing to read)
  khinsider / archive.org 'Switch  ·  2019'               (a platform, not an artist: left out)
"""
from __future__ import annotations

import re
from collections import Counter

from .soundtracks import Album

SEP = "\u00b7"
_KINDS = {"album", "single", "ep", "song", "playlist", "artist", "video"}
_TIME = re.compile(r"\d+:\d\d")
_YEAR = re.compile(r"(?:19|20)\d\d")
_COUNT = re.compile(r"\d[\d,]*\s+(?:tracks?|songs?|subscribers?)", re.IGNORECASE)
ARTIST_SOURCES = ("ytmusic", "youtube")  # only these name an artist in their detail line


def artist_of(album: Album) -> str:
    """The artist an album's detail line names, or ''."""
    if album.provider not in ARTIST_SOURCES:
        return ""
    bits = [b.strip() for b in re.split(rf"\s*{SEP}\s*", album.detail) if b.strip()]
    if not bits:
        return ""
    if bits[0].casefold() == "song":  # 'Song · Artist · 3:20'
        return bits[1] if len(bits) > 1 and not _TIME.fullmatch(bits[1]) else ""
    first = bits[0]
    if first.casefold() in _KINDS or _TIME.fullmatch(first) or _YEAR.fullmatch(first) or _COUNT.fullmatch(first):
        return ""
    return first


def subtitle_of(album_title: str, source: str, ident: str, detail: str) -> str:
    """The line under a track's title in the player and the queue: its album, or for a song (an album of one track) its artist."""
    if ident.startswith("v:"):
        return artist_of(Album(source, ident, album_title, detail)) or album_title
    return album_title


def top_artists(plays: list[Album], limit: int = 6) -> list[tuple[str, int]]:
    """(artist, plays) from the albums of the play history (one entry per play, newest first), most played first. Artists
    are compared without case; the spelling of the newest play is kept. Ties go to whoever was played most recently."""
    counts: Counter[str] = Counter()
    spelling: dict[str, str] = {}
    order: dict[str, int] = {}
    for i, album in enumerate(plays):
        name = artist_of(album)
        if not name:
            continue
        key = name.casefold()
        counts[key] += 1
        spelling.setdefault(key, name)
        order.setdefault(key, i)
    ranked = sorted(counts, key=lambda k: (-counts[k], order[k]))
    return [(spelling[k], counts[k]) for k in ranked[:limit]]


def interleave(groups: list[list[Album]], limit: int, skip: set[tuple[str, str]] | None = None) -> list[Album]:
    """One row from several lists, taking in turn from each so no artist fills it. Anything in `skip` (provider, ident)
    and duplicates are left out."""
    seen = set(skip or ())
    out: list[Album] = []
    queues = [list(g) for g in groups]
    while queues and len(out) < limit:
        for q in list(queues):
            while q:
                album = q.pop(0)
                key = (album.provider, album.ident)
                if key not in seen:
                    seen.add(key)
                    out.append(album)
                    break
            if not q:
                queues.remove(q)
            if len(out) >= limit:
                break
    return out


def more_from(artist_releases: dict[str, list[Album]], played: set[tuple[str, str]], per_artist: int = 4, limit: int = 20) -> list[Album]:
    """Releases of the artists you play that you have not played: up to `per_artist` of each (their newest first, which is
    the order the source lists them), mixed one by one into a single row."""
    groups = [[a for a in releases if (a.provider, a.ident) not in played][:per_artist] for releases in artist_releases.values()]
    return interleave([g for g in groups if g], limit)


def newest_first(albums: list[Album]) -> list[Album]:
    """Releases by the year in their detail line, newest first; the source's own order within a year (and for those with no year)."""
    def year(a: Album) -> int:
        m = _YEAR.search(a.detail)
        return int(m.group()) if m else 0
    return sorted(albums, key=lambda a: -year(a))
