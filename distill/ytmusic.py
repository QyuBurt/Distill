"""YouTube as a soundtrack source, through yt-dlp: search and streaming only. Saving a YouTube album is done from
khinsider / archive.org instead (see soundtracks.download_fallback), which have the real files.

Search asks YouTube for playlists named like the game plus "soundtrack"; an album's tracks are the playlist's videos;
a track's address is `ytstream:<video id>`, turned into a direct audio address by `stream_url` just before playing."""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.parse
from typing import Callable

from . import ytdlp
from .constants import SUBPROCESS_FLAGS
from .soundtracks import Album, LinkError, Track, match_score, search_name

NAME = "youtube"
PREFIX = "ytstream:"
WATCH = "https://www.youtube.com/watch?v="
PLAYLISTS_ONLY = "EgIQAw%3D%3D"  # YouTube's own "Playlist" search filter
STREAM_TTL = 3600  # a resolved audio address expires after a few hours: kept for one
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


def _thumb(d: dict) -> str:
    if isinstance(d.get("thumbnail"), str):
        return d["thumbnail"]
    thumbs = [t for t in d.get("thumbnails") or [] if isinstance(t, dict) and t.get("url")]
    return max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))["url"] if thumbs else ""


def parse_search(data: dict, game: str) -> list[Album]:
    """Albums from yt-dlp's flat JSON of a YouTube playlist search."""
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
        detail = " \u00b7 ".join(x for x in (str(e.get("uploader") or e.get("channel") or ""),
                                              f"{count} tracks" if isinstance(count, int) and count else "") if x)
        albums.append(Album(NAME, ident, title, detail, max(match_score(game, title), 0.0), _thumb(e),
                            count if isinstance(count, int) and count else None))
        if len(albums) >= MAX_ALBUMS:
            break
    return albums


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


class YouTubeProvider:
    name = NAME

    def __init__(self, run: Runner = subprocess.run):
        self._run = run

    def search(self, game: str) -> list[Album]:
        query = urllib.parse.quote_plus(f"{search_name(game)} soundtrack")
        text = _run(["--flat-playlist", "-J", "--playlist-end", str(MAX_ALBUMS * 2), "--",
                     f"https://www.youtube.com/results?search_query={query}&sp={PLAYLISTS_ONLY}"], self._run)
        return parse_search(_json(text), game)

    def tracks(self, album: Album, prefer: str = "best") -> list[Track]:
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


_STREAMS: dict[str, tuple[float, str]] = {}
_LOCK = threading.Lock()


def stream_url(url: str, run: Runner = subprocess.run) -> str:
    """The direct audio address behind a `ytstream:` track address."""
    video = url.removeprefix(PREFIX)
    with _LOCK:
        hit = _STREAMS.get(video)
        if hit and time.time() - hit[0] < STREAM_TTL:
            return hit[1]
    out = _run(["-g", "-f", FORMAT, "--no-playlist", "--", WATCH + video], run, 60).strip().splitlines()
    if not out:
        raise LinkError("YouTube: no audio found for that track")
    with _LOCK:
        _STREAMS[video] = (time.time(), out[0])
    return out[0]
