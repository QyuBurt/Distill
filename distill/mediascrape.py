"""Fetching media for many games at once: the engine behind the Games page's "Fetch media" wizard.

`build_jobs` works out, for the games asked about, what each still lacks (leaving alone what the player turned off, and what was looked for
in the last week without luck unless `retry`); `scrape` then fetches it a few games at a time, reporting after every item which one is being
fetched and how many are done, pausing and stopping promptly when asked. Nothing here knows about windows, so it is tested on its own.

A game's wants are drawn from ALL_KINDS: its LaunchBox details (which also links it to its LaunchBox entry, so the pictures below are the
right ones), then cover, background, disc or cartridge, screenshots, and last the EmuMovies video, which is fetched as a set: one lane
reads each platform's list on the server once and downloads from it (videofetch.fetch_set) while the picture workers carry on.

Big libraries: `build_jobs` asks the media folder what it holds ONCE (MediaIndex) instead of globbing it for every game and kind. The old
way was games x files directory reads, which froze the window for minutes with a few thousand games, and the wizard runs it off the UI
thread besides (fetchjob.scan).
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Iterable

from . import mediareplace
from . import emumovies
from . import emusets
from . import gamemedia as mm
from . import games as gm
from . import lbdump
from . import videofetch as vf

KINDS = ("cover", "back", "disc", "logo", "shots")  # the pictures ('disc' stands for whichever of disc or cartridge the game's platform has)
DETAILS, VIDEO, MANUAL = "details", "video", "manual"
ALL_KINDS = (DETAILS, *KINDS, VIDEO, MANUAL)  # in the order a game's wants are fetched: its LaunchBox entry first, as the pictures come from it
LABELS = {"details": "details", "cover": "cover", "back": "background", "disc": "disc or cartridge", "logo": "logo", "shots": "screenshots", "video": "video", "manual": "manual"}
WORKERS = 2  # games fetched at once: gentle on the sites asked
PAUSE = 0.12  # seconds a worker waits between pictures
LOCAL_WORKERS = 6  # ...with the local LaunchBox database the lookups cost nothing and only the picture servers are asked (they are paced by lbthrottle)
LOCAL_PAUSE = 0.02
VIDEO_WORKERS = 2  # EmuMovies videos downloaded at once (an account may only be signed in a few times at once)


@dataclass(slots=True)
class CoverHooks:
    """What belongs to the Games page: covers (kept per game and drawn in its grid), the game's details (saved with the library) and the
    file a video is matched by. The page says which games need what, and fetches it. Only `needs` and `fetch` are required; a run
    without the others just has no details or no EmuMovies names to match by."""
    needs: Callable[[str, bool], bool]  # (game id, look again?) -> does the game lack a cover that is worth looking for
    fetch: Callable[[str, bool], bool]  # (game id, look again?) -> a cover was found
    details_needs: Callable[[str, bool], bool] | None = None  # does the game lack its LaunchBox link or details
    details_fetch: Callable[[str, bool], bool] | None = None  # (game id, look again?) -> the game now has what LaunchBox knows
    video_meta: Callable[[str], tuple[str, str]] | None = None  # game id -> (its region, its own file's name without the extension)
    cover_store: Callable[[str, bytes], bool] | None = None  # (game id, a picture) -> kept as the game's cover (never over one the player chose or removed)


@dataclass(slots=True)
class Job:
    key: str  # what the game's pictures are kept under (versions of one game share it)
    name: str
    system: str
    platform: str  # LaunchBox's name for the platform ('' when it has none)
    wants: list[str]  # the ALL_KINDS this game still lacks
    gid: str = ""  # the game's own id (what its cover is kept under)

    def label(self, kind: str) -> str:
        if kind == "disc":
            return {"disc": "disc", "cart": "cartridge"}.get(mm.media_kind(self.system), LABELS["disc"])
        return LABELS[kind]


@dataclass(slots=True)
class Tally:
    found: Counter = field(default_factory=Counter)  # kind -> pictures found
    missed: Counter = field(default_factory=Counter)  # kind -> games it wasn't found for
    errors: int = 0
    games: int = 0  # games finished
    pictures: int = 0  # pictures tried, found or not
    items: list = field(default_factory=list)  # (job, kind) for every picture found, for the results gallery

    def total_found(self) -> int:
        return sum(self.found.values())


@dataclass(slots=True)
class Progress:
    games_done: int
    games_total: int
    name: str  # the game being fetched for
    kind: str  # the picture being fetched ('' when between pictures)
    label: str  # that picture in words ('background')
    pictures_done: int
    pictures_total: int
    found: int  # pictures found so far
    missed: int  # pictures there was nothing online for
    errors: int


# ---- what the media folder holds -------------------------------------------------------------------------------------
_SHOT = re.compile(r"^shot_(.+)_(\d\d)(?:_t)?\.jpg$")


class MediaIndex:
    """The media folder as it is now, read in ONE pass: which ids have which pictures, the player's "none please" markers, and the notes that
    something was looked for in vain. Asking it costs a set lookup (and one small file read for a game that has a note), where asking the
    folder per game cost a directory read each."""

    def __init__(self, names: set[str], shots: set[str], videos: set[str], base):
        self.names, self.shots, self.videos, self.base = names, shots, videos, base
        self.video_ok = False  # an EmuMovies login is saved

    @classmethod
    def scan(cls, cancelled: Callable[[], bool] = lambda: False) -> "MediaIndex":
        names: set[str] = set()
        shots: set[str] = set()
        videos: set[str] = set()
        base = mm._dir()
        try:
            with os.scandir(base) as it:
                for e in it:
                    if cancelled():
                        break
                    n = e.name
                    names.add(n)
                    if n.startswith("shot_") and (m := _SHOT.match(n)) and int(m.group(2)) < mm.CUSTOM_SHOT_FROM:
                        shots.add(m.group(1))  # (the ones the player added are numbered from 50 and do not count as found)
                    elif n.startswith("video_"):
                        stem, dot, ext = n[6:].rpartition(".")
                        if dot and ("." + ext.lower()) in mm.VIDEO_SUFFIXES:
                            videos.add(stem)
        except OSError:
            pass
        return cls(names, shots, videos, base)

    def missed(self, stem: str, key: str) -> bool:
        name = f"{stem}_{key}.miss"
        return name in self.names and mm._missed(self.base / name)


def lacks(key: str, system: str, kind: str, retry: bool, gid: str = "", covers: CoverHooks | None = None, index: MediaIndex | None = None,
          replace: bool = False) -> bool:
    """Does the game still lack this kind of picture (and is it worth looking)? With an `index` the media folder is not touched."""
    if replace and kind in mediareplace.KINDS:
        return mediareplace.allowed(key, system, kind, gid)
    if kind == DETAILS:
        return covers is not None and covers.details_needs is not None and bool(gid) and covers.details_needs(gid, retry)
    if kind == "cover":
        return covers is not None and bool(gid) and covers.needs(gid, retry)
    if kind == MANUAL:  # (a manual is kept under the game's own id, and is only offered by EmuMovies)
        if index is not None:
            return index.video_ok and bool(gid) and f"manual_{gid}.pdf" not in index.names and (retry or not index.missed("manual", gid))
        return emumovies.credentials() is not None and bool(gid) and mm.cached_manual(gid) is None and (retry or not mm.recently_missed(gid, "manual"))
    if kind == VIDEO:
        if index is not None:
            return index.video_ok and key not in index.videos and f"video_{key}.off" not in index.names and (retry or not index.missed("video", key))
        return vf.lacks(key, retry)
    if kind == "shots":
        if index is not None:
            if f"shot_{key}.off" in index.names or key in index.shots:
                return False
            return retry or not index.missed("shot", key)
        if mm._art_marker(key, "shot", "off").is_file():
            return False
        if [p for p in mm.cached_screenshots(key) if not mm._is_custom_shot(p)]:
            return False
        return retry or not mm.recently_missed(key, "shot")
    stem = mm.media_kind(system) if kind == "disc" else kind
    if not stem:  # a platform with neither disc nor cartridge
        return False
    if index is not None:
        if f"{stem}_{key}.off" in index.names or f"{stem}_{key}.{mm.ART_EXT[stem]}" in index.names:
            return False
        return retry or not index.missed(stem, key)
    return mm.art_state(key, stem) == "none" and (retry or not mm.recently_missed(key, stem))


def build_jobs(entries: Iterable[tuple], kinds: Iterable[str], retry: bool = False, covers: CoverHooks | None = None,
               index: MediaIndex | None = None, cancelled: Callable[[], bool] = lambda: False, replace: bool = False) -> list[Job]:
    """`entries` are (picture key, name, platform[, game id]) for the games asked about; the game id is needed for covers and details. One job
    for each game that lacks something of `kinds` (versions of a game share their pictures, so they make one job). The media folder is read
    once (pass an `index` to share one read between calls). Stops early, with what it has, when `cancelled`."""
    wanted = [k for k in ALL_KINDS if k in set(kinds)]
    if index is None and any(k in ("back", "disc", "logo", "shots", VIDEO, MANUAL) for k in wanted):
        index = MediaIndex.scan(cancelled)
    if index is not None and (VIDEO in wanted or MANUAL in wanted):
        index.video_ok = emumovies.credentials() is not None
    jobs: list[Job] = []
    seen: set[str] = set()
    for n, (key, name, system, *rest) in enumerate(entries):
        if n % 256 == 0 and cancelled():
            break
        if key in seen:
            continue
        seen.add(key)
        gid = rest[0] if rest else ""
        wants = [k for k in wanted if lacks(key, system, k, retry, gid, covers, index, replace)]
        if wants:
            jobs.append(Job(key, name, system, gm.LB_PLATFORM_NAMES.get(system, "" if system in ("", gm.UNKNOWN) else system), wants, gid))
    return jobs


def count_by_system(jobs: Iterable[Job]) -> dict[str, Counter]:
    """{platform: Counter(kind -> items wanted, 'games' -> games)} for the wizard's table of what is missing."""
    out: dict[str, Counter] = {}
    for job in jobs:
        c = out.setdefault(job.system, Counter())
        c["games"] += 1
        c.update(job.wants)
    return out


def select(jobs: Iterable[Job], systems: set[str] | None = None, kinds: Iterable[str] | None = None, only: set[str] | None = None) -> list[Job]:
    """The jobs for the platforms and kinds the player ticked (None = all), and for just the games in `only` (their keys) when given. A job
    left with nothing to fetch is dropped. The jobs themselves are not changed, so the ticks can be changed back and forth."""
    want = set(kinds) if kinds is not None else None
    out: list[Job] = []
    for job in jobs:
        if systems is not None and job.system not in systems:
            continue
        if only is not None and job.key not in only:
            continue
        wants = [k for k in job.wants if want is None or k in want]
        if wants:
            out.append(job if wants == job.wants else Job(job.key, job.name, job.system, job.platform, wants, job.gid))
    return out


def fetch_one(job: Job, kind: str, sgdb_key: str, retry: bool) -> bool:
    """Fetch one kind of picture for a game; True when it is there now."""
    if kind == "back":
        return mm.fetch_backdrop(job.key, job.name, job.platform, sgdb_key, retry=retry) is not None
    if kind == "logo":
        return mm.fetch_logo(job.key, job.name, job.platform, sgdb_key, retry=retry) is not None
    if kind == "disc":
        stem = mm.media_kind(job.system)
        return bool(stem) and mm.fetch_media_art(job.key, stem, job.name, job.platform, retry=retry) is not None
    got = mm.fetch_screenshots(job.key, job.name, job.platform, retry=retry)
    return any(not mm._is_custom_shot(p) for p in got)


def scrape(jobs: list[Job], sgdb_key: str, retry: bool, on_progress: Callable[[Progress], None], cancelled: Callable[[], bool],
           workers: int | None = None, pause: float | None = None, covers: CoverHooks | None = None, tracker=None,
           wait: Callable[[], None] | None = None, quality: str | None = None, use_sets: bool = False, keep_sets: bool = False, replace: bool = False) -> Tally:
    """Fetch what the jobs ask for. Blocks until done or cancelled; `on_progress` is called (from worker threads) before each item and after
    each game. An item that can't be fetched is counted and the rest carry on. `tracker` (artprogress.JobProgress) is told of every item as it
    begins and ends, for a window that reads it by itself; `wait` is called before each item and returns when the run may go on (it is how
    a pause holds the workers); `quality` is the EmuMovies video quality (SQ, HQ or HD) for this run. `use_sets`: covers and discs or cartridges are taken
    first from EmuMovies' art sets (one zip a platform, matched against the games: much faster than a look-up per game; `keep_sets` keeps the zips
    for games added later), and what the sets lack is looked for game by game as usual."""
    local = lbdump.available()
    workers = workers if workers is not None else LOCAL_WORKERS if local else WORKERS
    pause = pause if pause is not None else LOCAL_PAUSE if local else PAUSE
    tally = Tally()
    lock = threading.Lock()
    total_pictures = sum(len(j.wants) for j in jobs)

    def report(name: str, kind: str, label: str) -> None:
        with lock:
            snap = Progress(tally.games, len(jobs), name, kind, label, tally.pictures, total_pictures, tally.total_found(),
                            sum(tally.missed.values()), tally.errors)
        try:
            on_progress(snap)
        except Exception:  # a listener that fails must not stop the fetching
            pass

    def count(kind: str, ok: bool | None) -> None:
        with lock:
            tally.pictures += 1
            if ok is None:
                tally.errors += 1
            elif ok:
                tally.found[kind] += 1
            else:
                tally.missed[kind] += 1

    def note(token, kind: str, ok: bool | None) -> None:
        if tracker is not None and token is not None:
            tracker.finish(token, kind, "error" if ok is None else "found" if ok else "missed")

    def begin(name: str, kind: str, system: str = ""):
        return tracker.begin(name, kind, system) if tracker is not None else None

    def work(job: Job) -> None:
        for kind in job.wants:
            if kind in (VIDEO, MANUAL):  # (the EmuMovies lane's: it reads each platform's list once)
                continue
            if wait is not None:
                wait()
            if cancelled():
                return
            report(job.name, kind, job.label(kind))
            token = begin(job.name, kind, job.system)
            try:
                if kind == DETAILS:
                    ok = bool(covers.details_fetch(job.gid, retry)) if covers is not None and covers.details_fetch is not None else None
                else:
                    def get() -> bool | None:
                        if kind == "cover":
                            return covers.fetch(job.gid, retry or replace) if covers is not None else None
                        return fetch_one(job, kind, sgdb_key, retry or replace)

                    ok = mediareplace.replacing(job.key, job.system, kind, job.gid, get) if replace else get()
                    if ok:
                        with lock:
                            tally.items.append((job, kind))
            except Exception:  # a game that can't be fetched for must not stop the others
                ok = None
            count(kind, ok)
            note(token, kind, ok)
            time.sleep(pause)
        with lock:
            tally.games += 1
        report(job.name, "", "")

    def video_lane() -> None:
        """EmuMovies: the videos, then the manuals, a platform at a time (one lane, so the account is not signed in many times at once)."""
        def meta(job: Job) -> tuple[str, str]:
            return covers.video_meta(job.gid) if covers is not None and covers.video_meta is not None and job.gid else ("", "")

        items = []
        for job in (j for j in jobs if VIDEO in j.wants):
            region, stem = meta(job)
            items.append(vf.VideoItem(job.key, job.name, job.system, region, stem, job))
        tokens: dict[tuple[str, str], int] = {}

        def on_begin(item) -> None:
            kind = VIDEO if isinstance(item, vf.VideoItem) else MANUAL
            tokens[(kind, item.key)] = begin(item.name, kind, item.system)
            report(item.name, kind, LABELS[kind])

        def on_result(kind: str):
            def inner(item, outcome: str) -> None:
                ok = None if outcome == "error" else outcome == "found"
                count(kind, ok)
                note(tokens.pop((kind, item.key), None), kind, ok)
            return inner

        def on_skip(item: vf.VideoItem) -> None:  # (it turned out not to need one after all: the item still leaves the count)
            count(VIDEO, False)

        phase = tracker.set_phase if tracker is not None else (lambda t: None)
        try:
            if items:
                vf.fetch_set(items, quality or vf.quality(), retry, cancelled, on_result(VIDEO), on_begin=on_begin, on_phase=phase, wait=wait,
                             workers=VIDEO_WORKERS, on_skip=on_skip)
        except Exception:  # EmuMovies being unreachable must not stop the pictures
            for item in items:
                if (VIDEO, item.key) in tokens:
                    count(VIDEO, None)
                    note(tokens.pop((VIDEO, item.key)), VIDEO, None)
        manuals = []
        for job in (j for j in jobs if MANUAL in j.wants):
            region, stem = meta(job)
            manuals.append(emusets.SetItem("manual", job.key, job.gid, job.name, job.system, region, stem, job))
        try:
            if manuals and not cancelled():
                emusets.fetch_manuals(manuals, cancelled, on_result(MANUAL), on_begin=on_begin, on_phase=phase, wait=wait, workers=VIDEO_WORKERS)
        except Exception:  # noqa: BLE001
            for item in manuals:
                if (MANUAL, item.key) in tokens:
                    count(MANUAL, None)
                    note(tokens.pop((MANUAL, item.key)), MANUAL, None)
        finally:
            if tracker is not None:
                tracker.set_phase("")

    def art_sets_phase() -> None:
        """Covers, logos and discs or cartridges from the EmuMovies sets, before the per-game work: what a set gives is done, and leaves the games' wants."""
        items = []
        for job in jobs:
            region, stem = covers.video_meta(job.gid) if covers is not None and covers.video_meta is not None and job.gid else ("", "")
            if "cover" in job.wants and covers is not None and covers.cover_store is not None and job.gid:
                items.append(emusets.SetItem("cover", job.key, job.gid, job.name, job.system, region, stem, job))
            if "logo" in job.wants:
                items.append(emusets.SetItem("logo", job.key, job.gid, job.name, job.system, region, stem, job))
            if "disc" in job.wants and (media := mm.media_kind(job.system)):
                items.append(emusets.SetItem(media, job.key, job.gid, job.name, job.system, region, stem, job))
        if not items:
            return

        def store(item: emusets.SetItem, data: bytes) -> bool:
            if item.kind == "cover":
                return bool(covers.cover_store(item.gid, data))
            return emusets.store_art(item.key, item.kind, data)

        def found(item: emusets.SetItem) -> None:
            kind = item.kind if item.kind in ("cover", "logo") else "disc"
            if kind in item.job.wants:
                item.job.wants.remove(kind)  # (the pool has not started: nothing else is reading it)
            count(kind, True)
            with lock:
                tally.items.append((item.job, kind))
            note(begin(item.name, kind, item.system), kind, True)
            report(item.name, kind, item.job.label(kind))

        try:
            emusets.fetch_art_sets(items, keep_sets, cancelled, store, found, on_phase=(tracker.set_phase if tracker is not None else (lambda t: None)), wait=wait,
                                   on_transfer=(tracker.set_note if tracker is not None else (lambda system, kind, text: None)))
        except Exception:  # noqa: BLE001 - the sets failing leaves the games to the usual look-up
            pass
        finally:
            if tracker is not None:
                tracker.set_phase("")

    if use_sets and not replace:  # (a set never overwrites, so replacing goes game by game)
        art_sets_phase()
    lane = threading.Thread(target=video_lane, daemon=True) if any(VIDEO in j.wants or MANUAL in j.wants for j in jobs) else None
    if lane is not None:
        lane.start()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(work, jobs))
    if lane is not None:
        lane.join()
    return tally


def summary(tally: Tally, cancelled: bool) -> str:
    """The result in words, for the window to show when it is over."""
    parts = [f"{n:,} {LABELS[k]}" for k in ALL_KINDS if (n := tally.found[k])]
    found = "found " + ", ".join(parts) if parts else "found nothing new"
    gone = sum(tally.missed.values())
    out = ("Stopped: " if cancelled else "Done: ") + found
    if gone:
        out += f". Nothing online for {gone:,} picture{'s' if gone != 1 else ''}"
    if tally.errors:
        out += f". {tally.errors:,} couldn't be fetched (check the connection and try again)"
    return out + "."
