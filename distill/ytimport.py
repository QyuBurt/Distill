"""Import a YouTube Music library export (Google Takeout's "music library songs" CSV) into the Media library.

The export lists songs, not albums or artists, so each song's album and main artist are worked out and then added:
every album goes into the library and every main artist is followed. Songs are never saved on their own.

Nothing here imports Qt. The network is only reached through the provider passed in (ytartists.ArtistProvider), and
every answer is remembered in the media store, so running an import again (or after a stop) is quick.

Album matching, most reliable first:
  1. By video: YouTube Music says which album a song's video belongs to, and that album's own page gives its playlist.
  2. By search: "artist album" is searched and a result is taken only when its title and artist both match well.
An album that neither finds is left out and listed in the report, never guessed."""
from __future__ import annotations

import csv
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import ytartists
from .soundtracks import Album, _albums_from_json, _albums_to_json, match_score

PROVIDER = "ytmusic"  # the Album.provider of a YouTube Music album (see ytartists.parse_albums)
TITLE_OK = 0.8  # a searched album's title must match this well...
VIDEO_TITLE_OK = 0.5  # ...a video's own album is trusted more, so only a sanity check
ARTIST_OK = 0.8  # an artist's name must match this well
TTL = 30 * 86400  # how long answers are remembered
GIVE_UP_AFTER = 6  # this many failed lookups in a row (offline, blocked) stops the import
VARIOUS = frozenset({"various artists", "various", "va"})

Progress = Callable[[int, int, str], None]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


# ---- reading the export ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Song:
    video: str
    title: str
    album: str
    artists: tuple[str, ...]


def read_songs(path: Path | str) -> list[Song]:
    """The songs in an export. ValueError when the file is not a YouTube Music library export."""
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        raise ValueError("That file is empty.")
    head = [h.strip().casefold() for h in rows[0]]
    if "album title" not in head or "song title" not in head:
        raise ValueError("That doesn't look like a YouTube Music library export (no 'Song Title' and 'Album Title' columns).")
    col = head.index
    artist_cols = [i for i, h in enumerate(head) if h.startswith("artist name")]
    video = col("video id") if "video id" in head else -1
    songs = []
    for row in rows[1:]:
        def cell(i: int) -> str:
            return row[i].strip() if 0 <= i < len(row) else ""
        artists = tuple(a for a in (cell(i) for i in artist_cols) if a)
        if not artists and not cell(col("album title")):
            continue
        songs.append(Song(cell(video), cell(col("song title")), cell(col("album title")), artists))
    return songs


# ---- what the songs add up to -----------------------------------------------------------------------
@dataclass
class WantedAlbum:
    title: str
    artist: str  # the first artist listed (the rest are features and credits)
    videos: list[str] = field(default_factory=list)
    songs: int = 0


@dataclass
class WantedArtist:
    name: str
    songs: int = 0


@dataclass
class Plan:
    albums: list[WantedAlbum]
    artists: list[WantedArtist]
    songs: int


def build_plan(songs: list[Song]) -> Plan:
    albums: dict[tuple[str, str], WantedAlbum] = {}
    artists: dict[str, WantedArtist] = {}
    for s in songs:
        who = s.artists[0] if s.artists else ""
        if who and _norm(who) not in VARIOUS:
            artists.setdefault(_norm(who), WantedArtist(who)).songs += 1
        if not s.album:
            continue
        w = albums.setdefault((_norm(s.album), _norm(who)), WantedAlbum(s.album, who))
        w.songs += 1
        if s.video and s.video not in w.videos:
            w.videos.append(s.video)
    return Plan(list(albums.values()), list(artists.values()), len(songs))


# ---- resolving ---------------------------------------------------------------------------------------
@dataclass
class Report:
    albums_added: int = 0
    albums_had: int = 0
    artists_added: int = 0
    artists_had: int = 0
    unmatched_albums: list[tuple[WantedAlbum, Album | None]] = field(default_factory=list)  # (wanted, closest result)
    unmatched_artists: list[str] = field(default_factory=list)
    stopped: bool = False
    error: str = ""


class ImportProgress:
    """How far an import has got, for the bar along the bottom of the window: a fraction, a time estimate and a line of text."""
    MIN_DONE_FOR_ETA = 5  # the first few lookups say nothing about the rest
    MIN_SECONDS_FOR_ETA = 4.0

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self.started = clock()
        self.done, self.total, self.text = 0, 0, ""

    def update(self, done: int, total: int, text: str) -> None:
        self.done, self.total, self.text = done, total, text

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0

    def eta(self) -> float | None:
        elapsed = self._clock() - self.started
        if self.done < self.MIN_DONE_FOR_ETA or elapsed < self.MIN_SECONDS_FOR_ETA or self.done >= self.total:
            return None
        return elapsed / self.done * (self.total - self.done)

    def detail(self) -> str:
        """'Importing  |  12 / 1,182  |  Tame Impala - Currents  |  ~8m left'"""
        from .artprogress import fmt_eta
        bits = ["Importing from YouTube Music", f"{self.done:,} / {self.total:,}"]
        if self.text and self.text != "Done":
            bits.append(self.text)
        if (eta := self.eta()) is not None:
            bits.append(f"{fmt_eta(eta)} left")
        return "  |  ".join(bits)


def _artist_dump(a: ytartists.Artist | None):
    return {"id": a.ident, "name": a.name, "art": a.art} if a else None


class Resolver:
    def __init__(self, provider, store, pause: float = 0.3, sleep: Callable[[float], None] = time.sleep):
        self.provider, self.store, self.pause, self._sleep = provider, store, pause, sleep
        self._artists: dict[str, ytartists.Artist | None] = {}

    def _remember(self, key: str, compute, dump, load):
        return ytartists.remembered(self.store, key, TTL, compute, dump, load)

    def _wait(self) -> None:
        if self.pause:
            self._sleep(self.pause)

    # -- by video
    def _by_video(self, video: str, want: WantedAlbum) -> tuple[Album | None, list[ytartists.Artist]]:
        def ask():
            client = self.provider._get_client()
            tracks = (client.get_watch_playlist(videoId=video, limit=1) or {}).get("tracks") or []
            track = tracks[0] if tracks else {}
            browse = (track.get("album") or {}).get("id")
            if not browse:
                return {"album": None, "artists": []}  # remembered too: a song with no album is not asked about again
            self._wait()
            page = client.get_album(browse) or {}
            ident = page.get("audioPlaylistId")
            if not (isinstance(ident, str) and ident and page.get("title")):
                return {"album": None, "artists": []}
            by = [a for a in (page.get("artists") or []) + (track.get("artists") or []) if isinstance(a, dict) and a.get("id") and a.get("name")]
            names = ", ".join(a["name"] for a in page.get("artists") or [] if isinstance(a, dict) and a.get("name"))
            detail = "  \u00b7  ".join(str(bit) for bit in (names, page.get("type") or "Album", page.get("year")) if bit)
            return {"album": {"ident": ident, "title": page["title"], "detail": detail, "art": ytartists._art(page)},
                    "artists": [{"id": a["id"], "name": a["name"]} for a in by]}
        found = self._remember(f"yt:imp:video:{video}", ask, lambda d: d, lambda d: d if isinstance(d, dict) and "album" in d else None)
        if not found or not found["album"]:
            return None, []
        a = found["album"]
        album = Album(PROVIDER, a["ident"], a["title"], a.get("detail", ""), 1.0, a.get("art", ""))
        if match_score(want.title, album.title) < VIDEO_TITLE_OK:
            return None, []  # the video belongs to some other release (a compilation, a re-issue)
        return album, [ytartists.Artist(x["id"], x["name"]) for x in found["artists"]]

    # -- by search
    def _by_search(self, want: WantedAlbum) -> tuple[Album | None, Album | None]:
        """(the album, or None; the closest result that was not good enough, or None)"""
        query = f"{want.artist} {want.title}".strip() if _norm(want.artist) not in VARIOUS else want.title
        found = self._remember(f"yt:imp:album:{_norm(query)}", lambda: self.provider.search_albums(query, 10),
                               _albums_to_json, _albums_from_json) or []
        best, best_score = None, 0.0
        for cand in found:
            title = match_score(want.title, cand.title)
            by = cand.detail.split("\u00b7")[0]
            artist_fits = not want.artist or _norm(want.artist) in VARIOUS or match_score(want.artist, by) >= 0.5 \
                or _norm(want.artist) in _norm(by)
            score = title if artist_fits else title * 0.5
            if score > best_score:
                best, best_score = cand, score
        if best is not None and best_score >= TITLE_OK:
            return best, None
        return None, best

    def album(self, want: WantedAlbum) -> tuple[Album | None, Album | None, list[ytartists.Artist]]:
        """(album or None, the closest rejected result or None, artists the album's own page named)"""
        for video in want.videos[:2]:
            album, artists = self._by_video(video, want)
            if album is not None:
                return album, None, artists
            self._wait()
        album, near = self._by_search(want)
        return album, near, []

    # -- artists
    def artist(self, name: str, hints: list[ytartists.Artist] = ()) -> ytartists.Artist | None:
        """The artist a name means. An album's own page can name them (the exact artist), and a search adds their picture."""
        key = _norm(name)
        if key in self._artists:
            return self._artists[key]
        found = self._remember(f"yt:resolve:{key}", lambda: self.provider.search(name, 3), ytartists._dump_artists,
                               ytartists._load_artists) or []
        hint = next((h for h in hints if match_score(name, h.name) >= ARTIST_OK), None)
        if hint is not None:
            same = next((a for a in found if a.ident == hint.ident), None)
            hit = same or hint
        else:
            hit = next((a for a in found if match_score(name, a.name) >= ARTIST_OK), None)
        self._artists[key] = hit
        return hit


def run_import(plan: Plan, store, provider, progress: Progress | None = None, should_stop: Callable[[], bool] = lambda: False,
               pause: float = 0.3, sleep: Callable[[float], None] = time.sleep) -> Report:
    """Add the plan's albums to the library and follow its artists. Nothing already there is changed."""
    report, res = Report(), Resolver(provider, store, pause, sleep)
    total = len(plan.albums) + len(plan.artists)
    done, fails = 0, 0
    hints: dict[str, list[ytartists.Artist]] = {}

    def tick(text: str) -> None:
        if progress:
            progress(done, total, text)

    for want in plan.albums:
        if should_stop():
            report.stopped = True
            return report
        tick(f"{want.artist} \u2013 {want.title}" if want.artist else want.title)
        try:
            album, near, artists = res.album(want)
            fails = 0
        except Exception as exc:  # one bad answer must not end an import of thousands
            fails += 1
            done += 1
            report.unmatched_albums.append((want, None))
            if fails >= GIVE_UP_AFTER:
                report.error = f"Stopped after {fails} lookups in a row failed: {exc}"
                return report
            continue
        done += 1
        if album is None:
            report.unmatched_albums.append((want, near))
        else:
            hints.setdefault(_norm(want.artist), []).extend(artists)
            if store.in_library(album):
                report.albums_had += 1
            else:
                store.add_to_library(album)
                report.albums_added += 1
        res._wait()
    fails = 0
    for who in plan.artists:
        if should_stop():
            report.stopped = True
            return report
        tick(who.name)
        try:
            artist = res.artist(who.name, hints.get(_norm(who.name), []))
            fails = 0
        except Exception as exc:
            fails += 1
            done += 1
            report.unmatched_artists.append(who.name)
            if fails >= GIVE_UP_AFTER:
                report.error = f"Stopped after {fails} lookups in a row failed: {exc}"
                return report
            continue
        done += 1
        if artist is None:
            report.unmatched_artists.append(who.name)
            continue
        record = ytartists.artist_album(artist)
        if store.is_following(record):
            report.artists_had += 1
        else:
            store.follow_artist(record)
            report.artists_added += 1
        res._wait()
    tick("Done")
    return report


def write_unmatched(path: Path | str, report: Report) -> None:
    """The albums and artists that were not found, as a spreadsheet to look through."""
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(["Kind", "Name", "Artist", "Songs in your export", "Closest result"])
        for want, near in report.unmatched_albums:
            out.writerow(["Album", want.title, want.artist, want.songs, f"{near.title} ({near.detail})" if near else ""])
        for name in report.unmatched_artists:
            out.writerow(["Artist", name, "", "", ""])
