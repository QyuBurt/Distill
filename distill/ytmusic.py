"""YouTube as a soundtrack source, through yt-dlp: search and streaming only. Saving a YouTube album is done from
khinsider / archive.org instead (see soundtracks.download_fallback), which have the real files.

Search asks YouTube for playlists named like the game plus "soundtrack"; an album's tracks are the playlist's videos;
a track's address is `ytstream:<video id>`; `fetch` downloads its audio to a local file just before playing."""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Callable

from . import ytdlp
from .constants import SUBPROCESS_FLAGS
from .layout import MUSIC_DIR
from .soundtracks import Album, LinkError, Track, match_score, search_name

NAME = "youtube"
PREFIX = "ytstream:"
WATCH = "https://www.youtube.com/watch?v="
PLAYLISTS_ONLY = "EgIQAw%3D%3D"  # YouTube's own "Playlist" search filter
CHANNELS_ONLY = "EgIQAg%3D%3D"  # ... and its "Channel" filter
VIDEOS_ONLY = "EgIQAQ%3D%3D"  # ... and its "Video" filter (songs are videos on YouTube)
SONG = "v:"  # the start of the ident of a single song shown like an album of one track
MAX_SONGS = 12
SEARCH_TTL = 3 * 86400  # a search is remembered this long (Shift ignores that)
ARTIST = "youtube-artist"  # the Album.provider of an artist shown as a tile; its ident is the channel id
SINGLE_MAX, EP_MAX = 3, 7  # tracks: up to this many make a single / an EP, when the title does not say
MAX_ALBUMS = 8
FORMAT = "bestaudio[ext=m4a]/bestaudio"  # AAC first: Qt plays it everywhere, Opus/WebM not always

Runner = Callable[..., "subprocess.CompletedProcess"]


def is_stream(url: str) -> bool:
    return url.startswith(PREFIX)


def available() -> bool:
    return ytdlp.find_exe() is not None


def _run(args: list[str], run: Runner = subprocess.run, timeout: int = 90) -> str:
    exe = ytdlp.find_exe()
    if not exe:
        raise LinkError("YouTube needs yt-dlp (Settings > Tools > Download Tools)")
    try:
        done = run([str(exe), "--no-warnings", *args], capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, creationflags=SUBPROCESS_FLAGS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LinkError(f"yt-dlp: {exc}") from None
    if done.returncode != 0:
        lines = [ln for ln in (done.stderr or "").splitlines() if ln.strip()]
        raise LinkError("yt-dlp: " + (next((ln for ln in lines if ln.startswith("ERROR")), lines[-1] if lines else "failed")
                                      .removeprefix("ERROR: ")))
    return done.stdout


def _json(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        raise LinkError("yt-dlp returned something unreadable") from None
    return data if isinstance(data, dict) else {}


def _https(url: str) -> str:
    return "https:" + url if url.startswith("//") else url


def _thumb(d: dict) -> str:
    if isinstance(d.get("thumbnail"), str):
        return _https(d["thumbnail"])
    thumbs = [t for t in d.get("thumbnails") or [] if isinstance(t, dict) and t.get("url")]
    return _https(max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))["url"]) if thumbs else ""


OFFICIAL_BONUS = 0.3  # an album YouTube made from a release outranks a playlist somebody put together


def is_official(ident: str) -> bool:
    """YouTube's own album playlists (made from a release, on an artist's "Topic" channel) have ids starting OLAK5uy_."""
    return ident.startswith("OLAK")


def parse_search(data: dict, game: str) -> list[Album]:
    """Albums from yt-dlp's flat JSON of a YouTube playlist search. Official releases come first and score higher than
    playlists people made, which are kept only below them."""
    albums, seen = [], set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        url = str(e.get("url") or e.get("webpage_url") or "")
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        ident = (qs.get("list") or [""])[0] or (str(e["id"]) if str(e.get("id", "")).startswith(("PL", "OLAK", "UU")) else "")
        title = str(e.get("title") or "").strip()
        if not ident or not title or ident in seen:
            continue
        seen.add(ident)
        count = e.get("playlist_count")
        count = count if isinstance(count, int) and count else None
        official = is_official(ident)
        who = str(e.get("uploader") or e.get("channel") or "").removesuffix(" - Topic")
        clean, kind = release_kind(title, count) if official else (title, "")
        detail = " \u00b7 ".join(x for x in (kind if official else "", who, f"{count} tracks" if count else "") if x)
        score = max(match_score(game, clean), match_score(game, f"{who} {clean}") if who else 0.0, 0.1)  # the artist counts too; YouTube judged it a hit
        albums.append(Album(NAME, ident, clean, detail, min(1.0, score + OFFICIAL_BONUS) if official else score,
                            _thumb(e), count))
    albums.sort(key=lambda a: not is_official(a.ident))  # stable: YouTube's own order within each group
    return albums[:MAX_ALBUMS]


def parse_tracks(data: dict) -> list[Track]:
    """Tracks from yt-dlp's flat JSON of one playlist. Private / deleted videos are skipped."""
    tracks = []
    for i, e in enumerate(data.get("entries") or [], 1):
        if not isinstance(e, dict) or not e.get("id"):
            continue
        title = str(e.get("title") or "")
        if title in ("[Private video]", "[Deleted video]"):
            continue
        seconds = e.get("duration")
        tracks.append(Track(PREFIX + str(e["id"]), ".m4a", title or f"Track {i}", i, None, None, "", False, None,
                            int(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else None))
    return tracks


_KIND_PREFIX = re.compile(r"^\s*(album|single|ep)\s*[-:\u2013]\s*", re.IGNORECASE)
_KIND_SUFFIX = re.compile(r"(?:\s*[-\u2013]\s*|\s*[(\[])(ep|single)\)?\]?\s*$", re.IGNORECASE)


def release_kind(title: str, count: int | None = None) -> tuple[str, str]:
    """(clean title, "Album" | "EP" | "Single"): from a "Single - X" prefix or "X - EP" suffix, else from the track count."""
    if m := _KIND_PREFIX.match(title):
        return title[m.end():].strip() or title, m[1].upper() if m[1].lower() == "ep" else m[1].capitalize()
    if m := _KIND_SUFFIX.search(title):
        return title[:m.start()].strip() or title, m[1].upper() if m[1].lower() == "ep" else m[1].capitalize()
    if count:
        return title, "Single" if count <= SINGLE_MAX else "EP" if count <= EP_MAX else "Album"
    return title, "Album"


def parse_artists(data: dict) -> list[Album]:
    """Artists from yt-dlp's flat JSON of a YouTube channel search. An auto-made "X - Topic" channel is shown as X."""
    out, seen = [], set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        ident = str(e.get("channel_id") or e.get("id") or "")
        name = str(e.get("channel") or e.get("title") or e.get("uploader") or "").strip()
        if not ident.startswith("UC") or not name or ident in seen:
            continue
        seen.add(ident)
        topic = name.endswith(" - Topic")
        subs = e.get("channel_follower_count")
        detail = " \u00b7 ".join(x for x in ("Artist" if topic else "Channel",
                                              f"{subs:,} subscribers" if isinstance(subs, int) and subs else "") if x)
        out.append(Album(ARTIST, ident, name.removesuffix(" - Topic"), detail, 1.0, _thumb(e)))
    return rank_artists(out)


def rank_artists(artists: list[Album]) -> list[Album]:
    """Topic channels hold the cleanest albums: they come first. A plain channel with a Topic channel's name adds nothing."""
    seen, unique = set(), []
    for a in artists:
        if a.ident not in seen:
            seen.add(a.ident)
            unique.append(a)
    topics = [a for a in unique if a.detail.startswith("Artist")]
    names = {a.title.casefold() for a in topics}
    return topics + [a for a in unique if not a.detail.startswith("Artist") and a.title.casefold() not in names]


def parse_releases(data: dict) -> list[Album]:
    """An artist's releases from the flat JSON of a channel's Releases (or Playlists) tab: albums, EPs and singles."""
    out, seen = [], set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        url = str(e.get("url") or e.get("webpage_url") or "")
        ident = (urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("list") or [""])[0] or str(e.get("id") or "")
        title = str(e.get("title") or "").strip()
        if not ident.startswith(("PL", "OLAK", "RD", "UU", "FL")) or not title or ident in seen:
            continue
        seen.add(ident)
        count = e.get("playlist_count") if isinstance(e.get("playlist_count"), int) and e.get("playlist_count") else None
        clean, kind = release_kind(title, count)
        out.append(Album(NAME, ident, clean, kind + (f" \u00b7 {count} tracks" if count else ""), 1.0, _thumb(e), count))
    return out


def only_channel(data: dict, channel: str, name: str = "") -> dict:
    """The entries of a flat search result that belong to one channel: by channel id when the entry carries one, else by
    an uploader that is `name` (or `name - Topic`). Used when a channel page itself lists nothing."""
    keep = []
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        cid = str(e.get("channel_id") or e.get("uploader_id") or "")
        who = _who(e).removesuffix(" - Topic").casefold()
        if (cid.startswith("UC") and cid == channel) or (not cid.startswith("UC") and name and who == name.casefold()):
            keep.append(e)
    return {"entries": keep}


_VIDEO_ID = re.compile(r"[\w-]{11}")


def is_song(ident: str) -> bool:
    return ident.startswith(SONG)


def _who(e: dict) -> str:
    return str(e.get("channel") or e.get("uploader") or "").strip()


def _mmss(seconds) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}" if isinstance(seconds, (int, float)) and seconds > 0 else ""


def parse_songs(data: dict, limit: int = MAX_SONGS) -> list[Album]:
    """Songs from yt-dlp's flat JSON of a video search or a channel's videos: each is shown as an album of one track.
    The auto-made "Artist - Topic" uploads (the studio recordings) come before everything else."""
    topic, other, seen = [], [], set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        vid, title = str(e.get("id") or ""), str(e.get("title") or "").strip()
        if not _VIDEO_ID.fullmatch(vid) or not title or vid in seen or title in ("[Private video]", "[Deleted video]"):
            continue
        seen.add(vid)
        who = _who(e)
        official = who.endswith(" - Topic")
        detail = " \u00b7 ".join(x for x in ("Song", who.removesuffix(" - Topic"), _mmss(e.get("duration"))) if x)
        (topic if official else other).append(Album(NAME, SONG + vid, title, detail, 1.0 if official else 0.5, _thumb(e), 1))
    return (topic + other)[:limit]


def artists_from_videos(data: dict, query: str) -> list[Album]:
    """Artists that a video search shows through their Topic uploads: the ones with songs but no album playlists, which a
    channel search can miss. Only those whose name resembles the search."""
    out = []
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        who, cid = _who(e), str(e.get("channel_id") or "")
        name = who.removesuffix(" - Topic")
        if who.endswith(" - Topic") and cid.startswith("UC") and name and match_score(query, name) >= 0.5:
            out.append(Album(ARTIST, cid, name, "Artist", 1.0, ""))
    return out


def split_all(albums: list[Album]) -> tuple[list[Album], list[Album], list[Album]]:
    """(albums, singles and EPs, songs)."""
    full, small = split_releases([a for a in albums if not is_song(a.ident)])
    return full, small, [a for a in albums if is_song(a.ident)]


_VIDEO_MEMO: dict[str, tuple[float, dict]] = {}


def _video_search(query: str, run: Runner = subprocess.run) -> dict:
    """The flat JSON of a video search; asked once when songs and artists both want it."""
    key = query.casefold()
    with _video_lock("search:" + key):
        hit = _VIDEO_MEMO.get(key)
        if hit and time.time() - hit[0] < 120:
            return hit[1]
        q = urllib.parse.quote_plus(query)
        data = _json(_run(["--flat-playlist", "-J", "--playlist-end", "30", "--",
                           f"https://www.youtube.com/results?search_query={q}&sp={VIDEOS_ONLY}"], run))
        _VIDEO_MEMO[key] = (time.time(), data)
        return data


def search_cached(store, key: str, fetch: Callable[[], list[Album]], bypass: bool = False,
                  now: Callable[[], float] = time.time) -> list[Album]:
    """`fetch()`, remembered for a few days; `bypass` (Shift) ignores what was remembered and replaces it."""
    from .soundtracks import _albums_from_json, _albums_to_json
    if not bypass:
        kept = store.web_get(key, SEARCH_TTL)
        albums = _albums_from_json(kept) if isinstance(kept, list) else []
        if albums:
            return albums
    albums = fetch()
    if albums:
        store.web_put(key, _albums_to_json(albums))
    return albums


def split_releases(albums: list[Album]) -> tuple[list[Album], list[Album]]:
    """(albums, singles and EPs)."""
    full = [a for a in albums if a.detail.startswith("Album")]
    return full, [a for a in albums if not a.detail.startswith("Album")]


# ---- new releases from followed artists ---------------------------------------------------------------------
CHECK_TTL = 6 * 3600  # an artist's releases are fetched again after this long
_FOREVER = 10 ** 10


def mark_seen(store, artist: Album, releases: list[Album]) -> None:
    """Everything listed now counts as seen: only releases that appear later are 'new'."""
    store.web_put(f"artist_seen:{artist.ident}", [a.ident for a in releases])


def check_new(store, artists: list[Album], fetch: Callable[[str], list[Album]], pause: float = 1.0,
              sleep: Callable[[float], None] = time.sleep, should_stop: Callable[[], bool] | None = None) -> list[Album]:
    """Releases of followed artists that were not there when the artist was last looked at. The first look at an artist
    only records what exists (nothing is new then). Fetches are spaced out and kept for CHECK_TTL; an artist that
    cannot be fetched is skipped."""
    from .soundtracks import _albums_from_json, _albums_to_json  # deferred: soundtracks is imported first
    new: list[Album] = []
    for artist in artists:
        if should_stop and should_stop():
            break
        cached = store.web_get(f"artist_rel:{artist.ident}", CHECK_TTL)
        releases = _albums_from_json(cached) if cached else []
        if not releases:
            try:
                releases = fetch(artist.ident)
            except LinkError:
                continue
            if releases:
                store.web_put(f"artist_rel:{artist.ident}", _albums_to_json(releases))
            sleep(pause)
        seen = store.web_get(f"artist_seen:{artist.ident}", _FOREVER)
        if seen is None:
            mark_seen(store, artist, releases)
            continue
        known = set(seen)
        new += [a for a in releases if a.ident not in known]
    return new


class YouTubeProvider:
    name = NAME

    def __init__(self, run: Runner = subprocess.run):
        self._run = run

    def search(self, game: str) -> list[Album]:
        """Playlists (albums, releases, soundtracks) for the name as typed, and for it with "soundtrack" added: the
        first finds an artist's or album's own releases, the second a game's. Run side by side; one failing is fine."""
        text = search_name(game)
        queries = [text, f"{text} soundtrack"]
        found: list[list[Album]] = [[] for _ in queries]
        errors: list[LinkError] = []

        def one(i: int) -> None:
            q = urllib.parse.quote_plus(queries[i])
            try:
                out = _run(["--flat-playlist", "-J", "--playlist-end", str(MAX_ALBUMS * 2), "--",
                            f"https://www.youtube.com/results?search_query={q}&sp={PLAYLISTS_ONLY}"], self._run)
                found[i] = parse_search(_json(out), game)
            except LinkError as exc:
                errors.append(exc)
        threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(len(queries))]
        [t.start() for t in threads]
        [t.join() for t in threads]
        albums, seen = [], set()
        for group in found:
            for a in group:
                if a.ident not in seen:
                    seen.add(a.ident)
                    albums.append(a)
        if not albums and errors:
            raise errors[0]
        albums.sort(key=lambda a: not is_official(a.ident))  # official releases above people's playlists, across both searches
        return albums

    def artists(self, query: str) -> list[Album]:
        """Artists: a channel search, plus the Topic channels behind a video search (an artist with songs but no albums)."""
        text = search_name(query)
        found: dict[str, list[Album]] = {"channels": [], "videos": []}

        def channels() -> None:
            q = urllib.parse.quote_plus(text)
            found["channels"] = parse_artists(_json(_run(["--flat-playlist", "-J", "--playlist-end", "12", "--",
                                                          f"https://www.youtube.com/results?search_query={q}&sp={CHANNELS_ONLY}"],
                                                         self._run)))

        def videos() -> None:
            found["videos"] = artists_from_videos(_video_search(text, self._run), text)
        errors: list[LinkError] = []

        def guarded(fn) -> None:
            try:
                fn()
            except LinkError as exc:
                errors.append(exc)
        threads = [threading.Thread(target=guarded, args=(fn,), daemon=True) for fn in (channels, videos)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        out = rank_artists(found["channels"] + found["videos"])
        if not out and errors:
            raise errors[0]
        return out

    def songs(self, query: str) -> list[Album]:
        return parse_songs(_video_search(search_name(query), self._run))

    def _channel_page(self, base: str, problems: list[str], expect: str = "") -> tuple[list[Album], list[Album]]:
        """(releases, songs) read from one channel's own tabs: Releases, Playlists, home, then Videos for songs. `base`
        is the channel's address (/channel/UC... or /@handle). With `expect`, a channel that is plainly someone else
        (its name is not that) gives nothing: a guessed @handle can belong to anybody."""
        releases: list[Album] = []
        songs: list[Album] = []
        for tab in ("releases", "playlists", ""):
            where = base + (f"/{tab}" if tab else "")
            try:
                data = _json(_run(["--flat-playlist", "-J", "--", where], self._run, 120))
            except LinkError as exc:
                problems.append(f"{tab or 'home'}: {str(exc).removeprefix('yt-dlp: ')}")
                continue
            owner = str(data.get("channel") or data.get("uploader") or "").removesuffix(" - Topic").strip()
            if expect and owner and match_score(expect, owner) < 0.9:
                return [], []
            releases = releases or parse_releases(data)
            songs = songs or parse_songs(data)
            if releases:
                break
        if not songs:
            try:
                songs = parse_songs(_json(_run(["--flat-playlist", "-J", "--playlist-end", "30", "--",
                                                f"{base}/videos"], self._run, 120)))
            except LinkError as exc:
                problems.append(f"videos: {str(exc).removeprefix('yt-dlp: ')}")
        return releases, songs

    def sibling_channels(self, channel: str, name: str, hint: str, limit: int = 3) -> list[tuple[str, str]]:
        """Other channels of the same artist. YouTube shows an artist as one card, but behind it are two channels: the
        auto-made "Daniel Rosenfeld - Topic" (often with no tabs yt-dlp can read) and the artist's own channel (@C418,
        with Releases and Playlists). The @handle of what was typed ("C418" -> @C418) is tried first; then channels
        are searched for what was typed or the name, keeping plain channels (not Topic) whose name is that text.
        Gives (address, expected name) pairs."""
        found: list[str] = []
        handle = re.sub(r"[^A-Za-z0-9._-]", "", hint)
        out: list[tuple[str, str]] = [(f"https://www.youtube.com/@{handle}", hint.strip())] if len(handle) >= 2 else []
        for text in dict.fromkeys(t for t in (hint.strip(), name.strip()) if t):
            q = urllib.parse.quote_plus(search_name(text))
            try:
                data = _json(_run(["--flat-playlist", "-J", "--playlist-end", "12", "--",
                                   f"https://www.youtube.com/results?search_query={q}&sp={CHANNELS_ONLY}"], self._run))
            except LinkError:
                continue
            for a in parse_artists(data):
                if (a.ident != channel and a.ident not in found and a.detail.startswith("Channel")
                        and match_score(text, a.title) >= 0.9):
                    found.append(a.ident)
                    out.append((f"https://www.youtube.com/channel/{a.ident}", text))
        return out[:limit]

    def artist_page(self, channel: str, name: str = "", hint: str = "") -> list[Album]:
        """An artist's albums, EPs and singles plus songs (split them with split_all). The channel's own tabs are read
        first. Some auto-made Topic channels have none yt-dlp can read (no Releases, Playlists or Videos tab): then
        the artist's own channel is looked for (`sibling_channels`), then the albums are found by searching YouTube
        for the artist's playlists and keeping those of this channel, and the songs by its uploads playlist."""
        problems: list[str] = []
        releases, songs = self._channel_page(f"https://www.youtube.com/channel/{channel}", problems)
        if not releases and (name or hint):
            for other, expect in self.sibling_channels(channel, name, hint):
                more, more_songs = self._channel_page(other, [], expect)
                releases = releases or more
                songs = songs or more_songs
                if releases:
                    break
        if not releases and name:
            releases = self._releases_by_search(channel, name, problems)
        if not songs:
            songs = self._songs_by_uploads(channel, name, problems)
        if releases or songs:
            return releases + songs
        if problems:
            raise LinkError("; ".join(problems))
        return []

    def _releases_by_search(self, channel: str, name: str, problems: list[str]) -> list[Album]:
        """Playlists of one channel found through YouTube's playlist search (two wordings, side by side)."""
        found: list[list[Album]] = [[], []]

        def one(i: int, text: str) -> None:
            q = urllib.parse.quote_plus(text)
            try:
                data = _json(_run(["--flat-playlist", "-J", "--playlist-end", "30", "--",
                                   f"https://www.youtube.com/results?search_query={q}&sp={PLAYLISTS_ONLY}"], self._run, 120))
                found[i] = parse_releases(only_channel(data, channel, name))
            except LinkError as exc:
                problems.append(f"search: {str(exc).removeprefix('yt-dlp: ')}")
        texts = [name, f"{name} album"]
        threads = [threading.Thread(target=one, args=(i, t), daemon=True) for i, t in enumerate(texts)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        out, seen = [], set()
        for group in found:
            for a in group:
                if a.ident not in seen:
                    seen.add(a.ident)
                    out.append(a)
        return out

    def _songs_by_uploads(self, channel: str, name: str, problems: list[str]) -> list[Album]:
        """Songs of one channel: its uploads playlist (UC... -> UU...), else a video search narrowed to the channel."""
        if channel.startswith("UC"):
            try:
                songs = parse_songs(_json(_run(["--flat-playlist", "-J", "--playlist-end", "30", "--",
                                                f"https://www.youtube.com/playlist?list=UU{channel[2:]}"], self._run, 120)))
                if songs:
                    return songs
            except LinkError as exc:
                problems.append(f"uploads: {str(exc).removeprefix('yt-dlp: ')}")
        if name:
            try:
                return parse_songs(only_channel(_video_search(name, self._run), channel, name))
            except LinkError as exc:
                problems.append(f"song search: {str(exc).removeprefix('yt-dlp: ')}")
        return []

    def releases(self, channel: str, name: str = "") -> list[Album]:
        """An artist's albums, EPs and singles. A channel keeps them on its Releases tab, or among its Playlists; an
        auto-made "Topic" channel has neither and shows them on its home page (Albums and Singles), so that is tried
        last. When none gives anything the answer says what each said."""
        problems: list[str] = []
        for tab in ("releases", "playlists", ""):
            where = f"https://www.youtube.com/channel/{channel}" + (f"/{tab}" if tab else "")
            try:
                found = parse_releases(_json(_run(["--flat-playlist", "-J", "--", where], self._run, 120)))
            except LinkError as exc:
                problems.append(f"{tab or 'home'}: {str(exc).removeprefix('yt-dlp: ')}")
                continue
            if found:
                return found
            problems.append(f"{tab or 'home'}: no albums")
        if name:
            found = self._releases_by_search(channel, name, problems)
            if found:
                return found
        if all(p.endswith("no albums") for p in problems):
            return []
        raise LinkError("; ".join(problems))

    def tracks(self, album: Album, prefer: str = "best") -> list[Track]:
        if is_song(album.ident):  # a single song: an album of one track
            return [Track(PREFIX + album.ident.removeprefix(SONG), ".m4a", album.title, 1)]
        if "tracks" in album.cache:
            return album.cache["tracks"]
        data = _json(_run(["--flat-playlist", "-J", "--", f"https://www.youtube.com/playlist?list={album.ident}"],
                          self._run, 120))
        tracks = parse_tracks(data)
        if not tracks:
            raise LinkError(f"{album.title}: no audio files found in it")
        if not album.art:
            album.art = _thumb(data)
        album.cache["tracks"] = tracks
        return tracks


CACHE_DIR = MUSIC_DIR / "youtube_audio"
CACHE_KEEP = 40  # files kept: the newest
_LOCK = threading.Lock()
_PARTIAL = (".part", ".ytdl", ".temp", ".tmp")


def _existing(folder: Path, video: str, only: str = "") -> Path | None:
    try:
        found = [p for p in folder.glob(glob.escape(video) + ".*")
                 if p.suffix.lower() not in _PARTIAL and p.is_file() and (not only or p.suffix.lower() == only)]
    except OSError:
        return None
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def _trim(folder: Path) -> None:
    try:
        files = sorted((p for p in folder.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[CACHE_KEEP:]:
            p.unlink(missing_ok=True)
    except OSError:
        pass


_VIDEO_LOCKS: dict[str, threading.Lock] = {}


def _video_lock(video: str) -> threading.Lock:
    with _LOCK:
        return _VIDEO_LOCKS.setdefault(video, threading.Lock())


def fetch(url: str, run: Runner = subprocess.run, folder: Path | None = None) -> str:
    """Download one `ytstream:` track's audio (a few MB) and return the local file. Playing a file is far more
    reliable than streaming YouTube's own address: the player needs no special headers, range requests or
    container support, and the next track can be fetched while this one plays. The download happens in a work
    folder and the finished file is moved into place, so a half-written file is never handed to the player; two
    requests for the same track (a click and the prefetch) share one download."""
    video = url.removeprefix(PREFIX)
    folder = folder or CACHE_DIR
    # YouTube's audio is fragmented (DASH) m4a or WebM/Opus, which the player often cannot open ("Could not open
    # file"). With ffmpeg it is converted to MP3, which every player opens; without it the raw file is tried.
    convert = ytdlp.ffmpeg_found()
    only = ".mp3" if convert else ""  # a raw m4a/webm saved by an earlier build is not reused when converting
    with _video_lock(video):
        if hit := _existing(folder, video, only):
            hit.touch()
            return str(hit)
        work = folder / ".work" / video
        try:
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise LinkError(f"YouTube: {exc}") from None
        try:
            extra = ["-x", "--audio-format", "mp3", "--audio-quality", "2"] if convert else []
            _run(["-f", FORMAT, "--no-playlist", "-o", str(work / (video + ".%(ext)s")), *extra, "--", WATCH + video],
                 run, 300)
            made = _existing(work, video, only)
            if made is None or made.stat().st_size < 1024:
                raise LinkError("YouTube: no audio file was saved for that track")
            final = folder / made.name
            os.replace(made, final)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            try:
                work.parent.rmdir()  # only when no other download is using it
            except OSError:
                pass
        _trim(folder)
        return str(final)
