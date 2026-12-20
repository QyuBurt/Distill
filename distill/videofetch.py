"""A game's video snap, fetched by itself the way its disc and screenshots are. No Qt.

Only EmuMovies video snaps are fetched this way (a login saved in Settings > API Keys); trailers from YouTube or Steam are large and are
only ever fetched when the player asks, from the game's Edit window. The quality (SQ, HQ or HD) is the player's choice in Settings > Games;
when a game has none in that quality the closest one is used.

A game that already has a video is left alone, so a file the player chose is never swapped. A game EmuMovies has nothing for is not asked
again for a week, and a game whose video the player removed is not asked about at all. A server that can't be reached is not remembered as
"none": the next time the game is opened it is tried again.
"""
from __future__ import annotations

import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import emumovies, trailer
from . import gamemedia as mm

QUALITIES = ("SQ", "HQ", "HD")  # smallest first
DEFAULT_QUALITY = "SQ"
_chosen = [DEFAULT_QUALITY]


def normalise(value) -> str:
    """A saved or typed quality as one of QUALITIES (anything else, or nothing yet, is the default)."""
    text = str(value or "").strip().upper()
    return text if text in QUALITIES else DEFAULT_QUALITY


def set_quality(value) -> None:
    _chosen[0] = normalise(value)


def quality() -> str:
    return _chosen[0]


def order_for(want: str) -> list[str]:
    """The qualities to try, the wanted one first, then the nearest (a tie goes to the smaller file)."""
    i = QUALITIES.index(normalise(want))
    return sorted(QUALITIES, key=lambda q: (abs(QUALITIES.index(q) - i), QUALITIES.index(q)))


def pick(hits: list[emumovies.Hit], want: str) -> emumovies.Hit | None:
    by_tier = {h.tier: h for h in hits}
    for tier in order_for(want):
        if tier in by_tier:
            return by_tier[tier]
    return None


def lacks(game_id: str, retry: bool = False) -> bool:
    """Is a video worth looking for: a login is saved, the game has none, the player didn't take it away, and it wasn't missed this week?"""
    if not emumovies.credentials() or mm.cached_video(game_id) is not None or mm.video_off(game_id):
        return False
    return retry or not mm.recently_missed(game_id, "video")


def fetch(game_id: str, title: str, system: str, region: str = "", stem: str = "", want: str | None = None, retry: bool = False,
          stop: Callable[[], bool] = lambda: False, progress: Callable[[float | None, str], None] = lambda f, t: None) -> Path | None:
    """Look for the game's video on EmuMovies and keep it for the game. The kept file, or None (none there, or it could not be fetched)."""
    if not lacks(game_id, retry):
        return mm.cached_video(game_id)
    try:
        hits = emumovies.find(title, system, region, stem)
    except OSError:
        return None  # EmuMovies could not be reached: nothing is remembered, so it is tried again next time
    chosen = pick(hits, want or quality())
    if chosen is None:
        mm.note_video_miss(game_id)
        return None
    folder = trailer.make_temp()
    try:
        path = trailer.download(chosen.url, folder, progress, stop)
        if stop() or mm.cached_video(game_id) is not None:  # (left for another game, or the player added one meanwhile)
            return mm.cached_video(game_id)
        return mm.set_video(game_id, path)
    except (trailer.TrailerError, OSError):
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---- a whole platform's set at once (the Fetch pictures wizard) -------------------------------------------------------
@dataclass(slots=True)
class VideoItem:
    key: str  # what the game's video is kept under
    name: str
    system: str
    region: str = ""
    stem: str = ""  # the game's own file name without its extension (EmuMovies files are named the No-Intro way)
    job: Any = None  # whatever the caller wants handed back


def _has_video(key: str) -> bool:
    """Does the game have a video file now? A few stats, not a read of the whole media folder (this is asked once per download)."""
    return any((mm._dir() / f"video_{key}{ext}").is_file() for ext in mm.VIDEO_SUFFIXES)


def fetch_set(items: list[VideoItem], want: str, retry: bool, stop: Callable[[], bool], on_result: Callable[[VideoItem, str], None], *,
              on_begin: Callable[[VideoItem], None] = lambda item: None, on_phase: Callable[[str], None] = lambda text: None,
              on_skip: Callable[[VideoItem], None] = lambda item: None, wait: Callable[[], None] | None = None, workers: int = 2,
              creds: tuple[str, str] | None = None, connect=None, download=None) -> None:
    """Video snaps for many games, a platform at a time: the platform's folders on EmuMovies are read ONCE (one connection, listings kept)
    and every game of the platform is matched against them, then the matched videos are downloaded a few at a time. A fetch game by game
    signed in and listed a folder of thousands of files again for each game, which is what made a big library crawl.
    `on_result(item, outcome)` is told 'found', 'missed' (EmuMovies has no video for it: not asked again for a week) or 'error' (it
    could not be reached or fetched: asked again next time). `on_begin` is called as a download starts, `on_skip` for a game that turned out
    to have a video already. Returns when done or `stop()`; a server that cannot be reached marks that platform's games 'error' and the
    next platform is tried."""
    creds = creds or emumovies.credentials()
    by_system: dict[str, list[VideoItem]] = {}
    for item in items:
        by_system.setdefault(item.system, []).append(item)
    for system in sorted(by_system, key=str.casefold):
        group = by_system[system]
        if stop():
            return
        if not creds:
            for item in group:
                on_result(item, "error")
            continue
        on_phase(f"Reading the EmuMovies list for {system or 'games without a platform'}...")
        matched: list[tuple[VideoItem, emumovies.Hit]] = []
        try:
            with emumovies.Session(creds, connect) as session:
                for item in group:
                    if stop():
                        return
                    try:
                        hits = emumovies.find(item.name, item.system, item.region, item.stem, creds, session)
                    except OSError:
                        on_result(item, "error")
                        continue
                    chosen = pick(hits, want)
                    if chosen is None:
                        mm.note_video_miss(item.key)
                        on_result(item, "missed")
                    else:
                        matched.append((item, chosen))
        except OSError:  # (could not sign in: the platform's games are tried again next time)
            for item in group:
                if not any(item is m[0] for m in matched):
                    on_result(item, "error")
            continue
        on_phase("")
        lock = threading.Lock()

        def one(pair: tuple[VideoItem, emumovies.Hit]) -> None:
            item, hit = pair
            if wait is not None:
                wait()
            if stop():
                return
            if _has_video(item.key):  # (a video turned up meanwhile: the player's own, or from the grid)
                on_skip(item)
                return
            on_begin(item)
            folder = trailer.make_temp()
            try:
                path = (download or trailer.download)(hit.url, folder, lambda f, t: None, stop)
                if stop():
                    on_result(item, "error")
                    return
                with lock:  # (set_video clears the old file and copies in the new: one game at a time)
                    kept = mm.set_video(item.key, path)
                on_result(item, "found" if kept is not None else "error")
            except (trailer.TrailerError, OSError):
                on_result(item, "error")
            finally:
                shutil.rmtree(folder, ignore_errors=True)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(one, matched))
