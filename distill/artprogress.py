"""What the Games page is fetching in the background (covers, and the LaunchBox match that gives a game its details), counted so the bar
along the bottom of the window can say what is being grabbed and how long it will take. Nothing here imports Qt.

A game is one unit of work: it is `add`ed when its fetch is queued, `begin`s when a worker takes it (and says whether it is looking the
game up or fetching its cover), and `finish`es when the worker is done with it, found or not. The counts belong to a batch: the
first game queued after everything has settled starts a new one, so "12 / 340" always means this stretch of work.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

MIN_DONE_FOR_ETA = 3  # no estimate from fewer finished games than this: the first few say nothing about the rest
MIN_SECONDS_FOR_ETA = 4.0
SHOWN_NAMES = 2  # game names spelt out on the bar; any more are counted


@dataclass(frozen=True)
class Snapshot:
    running: bool
    total: int = 0
    done: int = 0
    covers: int = 0  # covers found in this batch
    matched: int = 0  # games linked to their LaunchBox entry in this batch
    active: tuple[tuple[str, str], ...] = ()  # (game, "info" | "cover") being worked on right now
    waiting: int = 0
    eta: float | None = None  # seconds, None while it cannot tell yet

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0


def fmt_eta(seconds: float) -> str:
    """'~40s', '~3m', '~1h 5m'."""
    s = max(1, round(seconds))
    if s < 90:
        return f"~{s}s" if s >= 10 else "~10s"
    m = round(s / 60)
    if m < 60:
        return f"~{m}m"
    h, m = divmod(m, 60)
    return f"~{h}h {m}m" if m else f"~{h}h"


STAGE_WORDS = {"info": "details", "cover": "cover"}


def detail_line(snap: Snapshot, note: str = "") -> str:
    """\"Getting covers and details  |  12 / 340  |  Sonic (cover), Zelda (details) +3  |  ~3m left\" for the bar."""
    bits = ["Getting covers and details", f"{snap.done} / {snap.total}"]
    if snap.active:
        names = [f"{name} ({STAGE_WORDS.get(stage, stage)})" for name, stage in snap.active[:SHOWN_NAMES]]
        more = len(snap.active) - SHOWN_NAMES
        bits.append(", ".join(names) + (f" +{more}" if more > 0 else ""))
    if note:
        bits.append(note)
    elif snap.eta is not None:
        bits.append(f"{fmt_eta(snap.eta)} left")
    return "  |  ".join(bits)


def tooltip(snap: Snapshot, note: str = "") -> str:
    """The whole picture for the bar's tooltip: every game being worked on, and what has been found so far."""
    lines = [f"{snap.done} of {snap.total} games done  ({snap.covers} covers found, {snap.matched} matched on LaunchBox)"]
    if snap.waiting:
        lines.append(f"{snap.waiting} waiting")
    lines += [f"Now: {name} ({STAGE_WORDS.get(stage, stage)})" for name, stage in snap.active[:12]]
    if snap.eta is not None:
        lines.append(f"About {fmt_eta(snap.eta).lstrip('~')} to go")
    if note:
        lines.append(note)
    lines.append("Click to go to the Games page")
    return "\n".join(lines)


class ArtProgress:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._open: dict[str, str] = {}  # game id -> its name, for every game queued or being worked on
        self._active: dict[str, str] = {}  # game id -> "info" | "cover", for the ones a worker has taken
        self._names: dict[str, str] = {}
        self._total = self._done = self._covers = self._matched = 0
        self._started = 0.0

    def add(self, gid: str, name: str) -> None:
        """A game's fetch was queued (asking twice about one game while it is still open changes nothing)."""
        with self._lock:
            if gid in self._open:
                return
            if not self._open:  # everything had settled: this is a new batch
                self._reset()
                self._started = self._clock()
            self._open[gid] = name
            self._total += 1

    def begin(self, gid: str, stage: str) -> None:
        with self._lock:
            if gid in self._open:
                self._active[gid] = stage

    def covers_found(self, gid: str) -> None:
        with self._lock:
            if gid in self._open:
                self._covers += 1

    def matched(self, gid: str) -> None:
        with self._lock:
            if gid in self._open:
                self._matched += 1

    def finish(self, gid: str) -> None:
        with self._lock:
            if self._open.pop(gid, None) is not None:
                self._active.pop(gid, None)
                self._done += 1

    def drop(self, gids) -> None:
        """Games whose fetch was taken off the queue before it began: they were never part of the work."""
        with self._lock:
            for gid in gids:
                if self._open.pop(gid, None) is not None:
                    self._active.pop(gid, None)
                    self._total -= 1

    def running(self) -> bool:
        with self._lock:
            return bool(self._open)

    def snapshot(self) -> Snapshot:
        with self._lock:
            if not self._open:
                return Snapshot(False, self._total, self._done, self._covers, self._matched)
            elapsed = self._clock() - self._started
            left = self._total - self._done
            eta = None
            if self._done >= MIN_DONE_FOR_ETA and elapsed >= MIN_SECONDS_FOR_ETA:
                eta = elapsed / self._done * left
            active = tuple((self._open[g], st) for g, st in self._active.items() if g in self._open)
            return Snapshot(True, self._total, self._done, self._covers, self._matched, active, max(0, left - len(active)), eta)


# ---- the Fetch media wizard's job ------------------------------------------------------------------------------------
# One unit of work here is a picture (or the details, or the video) for a game, not a whole game: a wizard run says "340 / 5,120" about
# what the player ticked, so the bar moves smoothly even when each game wants five things.
KIND_WORDS = {"details": "details", "cover": "cover", "back": "background", "disc": "disc", "cart": "cartridge", "logo": "logo", "shots": "screenshots", "video": "video", "manual": "manual"}


@dataclass
class BucketSnapshot:
    """One kind of thing for one platform: how far it is, and what is being fetched for it right now."""
    total: int = 0
    done: int = 0
    found: int = 0
    missed: int = 0
    errors: int = 0
    active: tuple[str, ...] = ()  # the games being fetched for it right now
    note: str = ""  # a transfer in words ("Downloading: 120 of 275 MB") for a set or file that is coming down


class _Bucket:
    __slots__ = ("total", "done", "found", "missed", "errors", "active", "note")

    def __init__(self, total: int = 0):
        self.total, self.done, self.found, self.missed, self.errors, self.note = total, 0, 0, 0, 0, ""
        self.active: dict[int, str] = {}


@dataclass
class JobSnapshot:
    running: bool
    total: int = 0  # (game, kind) items in the run
    done: int = 0
    games: int = 0  # games in the run
    found: dict = field(default_factory=dict)  # kind -> items found
    missed: int = 0  # items there was nothing online for
    errors: int = 0
    active: tuple[tuple[str, str], ...] = ()  # (game, kind) being fetched right now
    phase: str = ""  # a sentence about work that is not one item ("Reading the EmuMovies list for PlayStation...")
    paused: bool = False
    stopping: bool = False
    eta: float | None = None
    rows: dict = field(default_factory=dict)  # platform -> {kind -> BucketSnapshot}: the drop-down of what is going on where

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0

    @property
    def total_found(self) -> int:
        return sum(self.found.values())


class JobProgress:
    """What a wizard run is doing, counted so the bar along the bottom and the wizard's own last page can both say it. Worker threads call
    begin / finish; the window reads snapshot() a few times a second (nothing is pushed to it, so a run of thousands cannot flood the
    event loop). Time spent paused is not counted into the estimate."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._running = False
        self._reset(0, 0)

    def _reset(self, total: int, games: int, plan: dict | None = None) -> None:
        self._total, self._games = total, games
        self._buckets: dict[tuple[str, str], _Bucket] = {k: _Bucket(n) for k, n in (plan or {}).items()}
        self._token_at: dict[int, tuple[str, str]] = {}
        self._done = self._missed = self._errors = 0
        self._found: dict[str, int] = {}
        self._active: dict[int, tuple[str, str]] = {}
        self._next = 0
        self._phase = ""
        self._paused = self._stopping = False
        self._started = self._clock()
        self._paused_at: float | None = None
        self._paused_for = 0.0

    def start(self, total: int, games: int, plan: dict | None = None) -> None:
        """`plan`: {(platform, kind): items} for the run, so every platform and kind is listed from the start (with what is yet to do)."""
        with self._lock:
            self._reset(total, games, plan)
            self._running = True

    def end(self) -> None:
        with self._lock:
            self._running = False
            self._active.clear()
            self._phase = ""
            self._stopping = False

    def running(self) -> bool:
        with self._lock:
            return self._running

    def _bucket(self, system: str, kind: str) -> _Bucket:
        key = (system, kind)
        if key not in self._buckets:
            self._buckets[key] = _Bucket()
        return self._buckets[key]

    def begin(self, name: str, kind: str, system: str = "") -> int:
        with self._lock:
            self._next += 1
            self._active[self._next] = (name, kind)
            self._token_at[self._next] = (system, kind)
            self._bucket(system, kind).active[self._next] = name
            return self._next

    def finish(self, token: int, kind: str, outcome: str) -> None:
        """`outcome`: 'found', 'missed' (nothing online) or 'error'."""
        with self._lock:
            self._active.pop(token, None)
            at = self._token_at.pop(token, None)
            if at is not None:
                b = self._bucket(*at)
                b.active.pop(token, None)
                b.done += 1
                b.found += outcome == "found"
                b.errors += outcome == "error"
                b.missed += outcome not in ("found", "error")
            self._done += 1
            if outcome == "found":
                self._found[kind] = self._found.get(kind, 0) + 1
            elif outcome == "error":
                self._errors += 1
            else:
                self._missed += 1

    def set_phase(self, text: str) -> None:
        with self._lock:
            self._phase = text

    def set_note(self, system: str, kind: str, text: str) -> None:
        """A line for one platform's kind while a big file is coming down ('' when it is over)."""
        with self._lock:
            self._bucket(system, kind).note = text

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            if paused and self._paused_at is None:
                self._paused_at = self._clock()
            elif not paused and self._paused_at is not None:
                self._paused_for += self._clock() - self._paused_at
                self._paused_at = None
            self._paused = paused

    def set_stopping(self) -> None:
        with self._lock:
            self._stopping = True

    def snapshot(self) -> JobSnapshot:
        with self._lock:
            now = self._clock()
            paused_for = self._paused_for + (now - self._paused_at if self._paused_at is not None else 0.0)
            elapsed = now - self._started - paused_for
            eta = None
            if self._running and self._done >= MIN_DONE_FOR_ETA and elapsed >= MIN_SECONDS_FOR_ETA and self._total > self._done:
                eta = elapsed / self._done * (self._total - self._done)
            rows: dict[str, dict[str, BucketSnapshot]] = {}
            for (system, kind), b in self._buckets.items():
                rows.setdefault(system, {})[kind] = BucketSnapshot(b.total, b.done, b.found, b.missed, b.errors, tuple(b.active.values())[:3], b.note)
            return JobSnapshot(self._running, self._total, self._done, self._games, dict(self._found), self._missed, self._errors,
                               tuple(self._active.values()), self._phase, self._paused, self._stopping, eta, rows)


def job_line(snap: JobSnapshot, note: str = "") -> str:
    """\"Fetching media  |  340 / 5,120  |  Sonic (cover), Zelda (video) +2  |  ~12m left\" for the bar."""
    bits = ["Fetching media", f"{snap.done:,} / {snap.total:,}"]
    if snap.paused:
        bits.append("Paused")
    elif snap.stopping:
        bits.append("Stopping...")
    elif snap.active:
        names = [f"{name} ({KIND_WORDS.get(kind, kind)})" for name, kind in snap.active[:SHOWN_NAMES]]
        more = len(snap.active) - SHOWN_NAMES
        bits.append(", ".join(names) + (f" +{more}" if more > 0 else ""))
    elif snap.phase:
        bits.append(snap.phase)
    if note and not snap.paused:
        bits.append(note)
    elif snap.eta is not None and not snap.paused and not snap.stopping:
        bits.append(f"{fmt_eta(snap.eta)} left")
    return "  |  ".join(bits)


def found_words(found: dict) -> str:
    """'120 covers, 80 videos' (what has been found so far, in the order a run fetches it)."""
    order = ("details", "cover", "back", "disc", "cart", "logo", "shots", "video", "manual")
    plural = {"details": "games with details", "cover": "covers", "back": "backgrounds", "disc": "discs", "cart": "cartridges", "logo": "logos", "shots": "games with screenshots", "video": "videos", "manual": "manuals"}
    return ", ".join(f"{found[k]:,} {plural.get(k, k)}" for k in order if found.get(k))


def job_tooltip(snap: JobSnapshot, note: str = "") -> str:
    lines = [f"{snap.done:,} of {snap.total:,} items done, for {snap.games:,} games"]
    if snap.found:
        lines.append("Found: " + found_words(snap.found))
    if snap.missed:
        lines.append(f"Nothing online for {snap.missed:,}")
    if snap.errors:
        lines.append(f"{snap.errors:,} couldn't be fetched")
    if snap.phase:
        lines.append(snap.phase)
    lines += [f"Now: {name} ({KIND_WORDS.get(kind, kind)})" for name, kind in snap.active[:12]]
    if snap.paused:
        lines.append("Paused: open the window to resume it")
    elif snap.eta is not None:
        lines.append(f"About {fmt_eta(snap.eta).lstrip('~')} to go")
    if note:
        lines.append(note)
    lines.append("Click to open the Fetch window (pause or stop it there)")
    return "\n".join(lines)
