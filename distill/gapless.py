"""Getting the next track ready while this one plays, so the gap between them is the length of a swap and not the length
of a lookup. Plain objects, no Qt and no audio: the window owns two players and does what this module decides.

Two things happen ahead of time:

* WARMING: the next few tracks of the queue are turned into something a player can open straight away (a local file, or
  a direct address). A YouTube track is a download, a khinsider track is a page to read; both are slow, so they run in
  the background while the current track plays.
* PRELOADING: the very next track is handed to the idle player, which loads it and waits. When the playing track ends
  (or is skipped) the idle player starts and the two swap places.
"""
from __future__ import annotations

from dataclasses import dataclass

WARM_DEPTH = 2  # tracks ahead that are looked up while one plays
HANDOFF_LEAD_MS = 160  # the idle player starts this long before the playing one ends, when the length is known
MIN_TRACK_MS = 2000  # a track shorter than this is not handed over early (its length is probably not known yet)


def handoff_due(position_ms: int, duration_ms: int, lead_ms: int = HANDOFF_LEAD_MS) -> bool:
    """Is the playing track close enough to its end for the next one to start? False while the length is unknown."""
    return duration_ms >= MIN_TRACK_MS and 0 < position_ms >= duration_ms - lead_ms


def warm_targets(queue, depth: int = WARM_DEPTH) -> list[int]:
    """Item indexes of the next `depth` tracks in play order (the queue's `order`), without repeats and not the playing one.
    With repeat-one that is the playing track itself, because it is the next to play."""
    from .mediaqueue import REPEAT_ALL, REPEAT_ONE
    if queue.pos < 0 or not queue.order:
        return []
    if queue.repeat == REPEAT_ONE:
        return [queue.current_index]
    out: list[int] = []
    pos = queue.pos
    for _ in range(depth):
        pos += 1
        if pos >= len(queue.order):
            if queue.repeat != REPEAT_ALL:
                break
            pos = 0
        idx = queue.order[pos]
        if idx == queue.current_index or idx in out:
            break
        out.append(idx)
    return out


@dataclass
class Preload:
    index: int  # the queue item it is for
    url: str  # the item's own address (what the queue holds), to tell a stale preload from a fresh one
    source: str  # what the player opens: a local file or a direct address
    local: bool
    ready: bool = False  # the idle player has loaded it


class Gapless:
    """The bookkeeping: which tracks are being warmed, what the idle player holds, and whether it may be used now."""

    def __init__(self) -> None:
        self.warming: set[str] = set()
        self.warm: dict[str, tuple[str, bool]] = {}  # item address -> (what the player opens, is it a local file)
        self.preload: Preload | None = None
        self.generation = 0  # raised whenever what was prepared may no longer be what plays next

    # ---- warming ---------------------------------------------------------------------------
    def to_warm(self, queue, depth: int = WARM_DEPTH) -> list[tuple[int, str]]:
        """(index, address) of the next tracks that are not warm and not being warmed; marks them as being warmed."""
        out = []
        for idx in warm_targets(queue, depth):
            url = queue.items[idx].url
            if url in self.warm or url in self.warming:
                continue
            self.warming.add(url)
            out.append((idx, url))
        return out

    def warmed(self, url: str, source: str, local: bool) -> None:
        self.warming.discard(url)
        if source:
            self.warm[url] = (source, local)
            while len(self.warm) > 16:  # a long queue does not keep every address for ever
                self.warm.pop(next(iter(self.warm)))

    def failed(self, url: str) -> None:
        self.warming.discard(url)

    def source_for(self, url: str) -> tuple[str, bool] | None:
        return self.warm.get(url)

    # ---- the idle player -------------------------------------------------------------------
    def want_preload(self, queue) -> tuple[int, str, str, bool] | None:
        """(index, address, source, local) of the next track when it is warm and the idle player does not hold it yet."""
        nxt = queue.peek_next()
        if nxt < 0:
            return None
        url = queue.items[nxt].url
        warm = self.warm.get(url)
        if warm is None:
            return None
        if self.preload is not None and (self.preload.index, self.preload.url) == (nxt, url):
            return None
        return nxt, url, warm[0], warm[1]

    def loading(self, index: int, url: str, source: str, local: bool) -> Preload:
        self.preload = Preload(index, url, source, local)
        return self.preload

    def loaded(self) -> None:
        if self.preload is not None:
            self.preload.ready = True

    def take(self, queue, index: int) -> Preload | None:
        """The preload for item `index`, if the idle player holds it, loaded, and it is still the same track. The preload is
        consumed: after a swap the old player is the idle one."""
        pre = self.preload
        if pre is None or not pre.ready or pre.index != index or not 0 <= index < len(queue.items):
            return None
        if queue.items[index].url != pre.url:
            return None
        self.preload = None
        return pre

    def invalidate(self) -> None:
        """The queue changed or playback stopped: what the idle player holds may not be next any more."""
        self.preload = None
        self.generation += 1

    def clear(self) -> None:
        self.invalidate()
        self.warming.clear()
        self.warm.clear()
