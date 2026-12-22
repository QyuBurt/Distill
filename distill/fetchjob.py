"""A run of the Fetch media wizard, kept apart from the window so it outlives it. Nothing here imports Qt.

The wizard chooses; this does. `scan` works out what the chosen games lack (off the UI thread: with thousands of games it is the part
that used to freeze the window), and `FetchJob` runs the fetching on its own threads, with a Pause / Resume / Stop that the workers honour
between items, and progress (artprogress.JobProgress) that the bar along the bottom and the wizard's last page both read by themselves.
Closing the wizard does not stop the job: the bar says where it is, and the wizard can be opened again to pause or stop it.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable

from . import artprogress
from . import mediascrape as ms


class Control:
    """Pause and stop for the workers. `wait()` blocks while paused and returns as soon as the run may go on or has been stopped."""

    def __init__(self) -> None:
        self.cancel = threading.Event()
        self._go = threading.Event()
        self._go.set()

    def pause(self) -> None:
        self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def stop(self) -> None:
        self.cancel.set()
        self._go.set()  # (a paused worker must wake up to see it)

    @property
    def paused(self) -> bool:
        return not self._go.is_set() and not self.cancel.is_set()

    def wait(self) -> None:
        while not self._go.is_set() and not self.cancel.is_set():
            self._go.wait(0.2)

    def cancelled(self) -> bool:
        return self.cancel.is_set()


@dataclass
class ScanResult:
    jobs: list[ms.Job] = field(default_factory=list)  # every game that lacks anything of ALL_KINDS (the wizard picks from these)
    by_system: dict = field(default_factory=dict)  # platform -> Counter(kind -> items wanted, 'games' -> games)
    cancelled: bool = False


def scan(entries: list[tuple], retry: bool, hooks: ms.CoverHooks | None, cancelled: Callable[[], bool] = lambda: False, replace: bool = False) -> ScanResult:
    """What every game in `entries` lacks, of every kind, in one pass (ticking and unticking kinds and platforms afterwards is just
    ms.select over the answer). Meant for a worker thread."""
    jobs = ms.build_jobs(entries, ms.ALL_KINDS, retry, hooks, cancelled=cancelled, replace=replace)
    return ScanResult(jobs, ms.count_by_system(jobs), cancelled())


class FetchJob:
    """The run itself. `start()` returns at once; `on_done(tally, stopped)` is called from the job's thread when it is over."""

    def __init__(self, jobs: list[ms.Job], sgdb_key: str, retry: bool, hooks: ms.CoverHooks | None, *, quality: str | None = None,
                 use_sets: bool = False, keep_sets: bool = False, replace: bool = False, on_done: Callable[[ms.Tally, bool], None] | None = None):
        self.jobs, self.sgdb_key, self.retry, self.hooks, self.quality, self.on_done = list(jobs), sgdb_key, retry, hooks, quality, on_done
        self.use_sets, self.keep_sets, self.replace = use_sets, keep_sets, replace
        self.progress = artprogress.JobProgress()
        self.control = Control()
        self.tally: ms.Tally | None = None
        self.stopped = False
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self.tally is None

    def start(self) -> None:
        if self._thread is not None:
            return
        plan: dict[tuple[str, str], int] = {}
        for job in self.jobs:
            for kind in job.wants:
                plan[(job.system, kind)] = plan.get((job.system, kind), 0) + 1
        self.progress.start(sum(plan.values()), len(self.jobs), plan)
        self._thread = threading.Thread(target=self._run, daemon=True, name="fetch-pictures")
        self._thread.start()

    def _run(self) -> None:
        tally = ms.Tally()
        try:
            tally = ms.scrape(self.jobs, self.sgdb_key, self.retry, lambda p: None, self.control.cancelled, covers=self.hooks,
                              tracker=self.progress, wait=self.control.wait, quality=self.quality,
                              use_sets=self.use_sets, keep_sets=self.keep_sets, replace=self.replace)
        except Exception:  # noqa: BLE001 - a run that fails ends, and says so, instead of leaving the bar up for ever
            tally.errors += 1
        self.stopped = self.control.cancelled()
        self.tally = tally
        self.progress.end()
        if self.on_done is not None:
            try:
                self.on_done(tally, self.stopped)
            except Exception:  # noqa: BLE001
                pass

    # ---- the player's buttons ------------------------------------------------------------------------------------
    def pause(self) -> None:
        self.control.pause()
        self.progress.set_paused(True)

    def resume(self) -> None:
        self.control.resume()
        self.progress.set_paused(False)

    def stop(self) -> None:
        self.progress.set_paused(False)
        self.progress.set_stopping()
        self.control.stop()
