"""One big file from every server that has it, at once. No Qt.

Each server gets its own connection(s) and takes the next block nobody has: a fast server does more of the file. The file is written in
place (preallocated) and the blocks that are done are kept beside it (`<part>.split`), so a stopped download carries on. Every block must
come back exactly as long as asked and as a 206 (a server that ignores Range is left out); the whole file must then be the size every
server said. A server that fails three blocks in a row is left out, its blocks go to the others.

    plan(urls, opener)    the servers that really have this file (same size, Range works), or None when splitting does not apply
    fetch(servers, size, part, opener, progress, stop)    fill `part`; raises SourceError when it can't be completed
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
from collections import Counter, deque
from pathlib import Path
from typing import Callable

from . import serverorder as so
from .sources import SourceError

BLOCK = 4 * 1024 * 1024
SPLIT_MIN = 32 * 1024 * 1024  # a smaller file is not worth the extra requests
FAILS = 3
_RANGE = re.compile(r"bytes\s+\d+-\d+/(\d+)")

Opener = Callable[..., object]  # opener(url, headers=None, method="GET", timeout=30) -> a response (status, headers, read)


def _size_of(url: str, opener: Opener) -> int | None:
    """The file's size, if this server answers a Range request properly (206 with Content-Range)."""
    try:
        with opener(url, {"Range": "bytes=0-0"}, "GET", 30) as resp:
            if getattr(resp, "status", 200) != 206:
                return None
            m = _RANGE.match(resp.headers.get("Content-Range") or "")
            resp.read(1)
            return int(m.group(1)) if m else None
    except (OSError, ValueError, urllib.error.URLError, SourceError):
        return None


def plan(urls: list[str], opener: Opener, min_size: int | None = None) -> tuple[int, list[tuple[str, str]]] | None:
    """(size, [(server, address)]) when at least two different servers have the file at the same size, else None. One address per server
    (the first listed), the servers the player said never to split left out. Servers that disagree about the size: the biggest group wins."""
    min_size = SPLIT_MIN if min_size is None else min_size
    by_host: dict[str, str] = {}
    for u in urls:
        h = so.host_of(u)
        if h and h not in by_host and not so.never_split(h):
            by_host[h] = u
    if len(by_host) < 2:
        return None
    sizes = {h: _size_of(u, opener) for h, u in by_host.items()}
    counts = Counter(s for s in sizes.values() if s)
    if not counts:
        return None
    size, n = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    if n < 2 or size < min_size:
        return None
    return size, [(h, by_host[h]) for h in by_host if sizes[h] == size]


def _sidecar(part: Path) -> Path:
    return part.with_name(part.name + ".split")


def _load_done(part: Path, size: int, blocks: int) -> set[int]:
    try:
        d = json.loads(_sidecar(part).read_text(encoding="utf-8"))
        if d.get("size") == size and d.get("block") == BLOCK and part.is_file() and part.stat().st_size == size:
            return {b for b in d.get("done", []) if isinstance(b, int) and 0 <= b < blocks}
    except (OSError, ValueError, AttributeError):
        pass
    return set()


def _save_done(part: Path, size: int, done: set[int]) -> None:
    try:
        _sidecar(part).write_text(json.dumps({"size": size, "block": BLOCK, "done": sorted(done)}), encoding="utf-8")
    except OSError:
        pass


def fetch(servers: list[tuple[str, str]], size: int, part: Path, opener: Opener, progress: Callable[[float], None], stop: threading.Event) -> None:
    blocks = -(-size // BLOCK)
    done = _load_done(part, size, blocks)
    try:
        part.parent.mkdir(parents=True, exist_ok=True)
        if not (part.is_file() and part.stat().st_size == size and done):
            done = set()
            with part.open("wb") as f:
                f.truncate(size)
        fh = part.open("r+b")
    except OSError as exc:
        raise SourceError(f"Couldn't save {part.name}: {exc.strerror or exc}") from exc
    todo = deque(b for b in range(blocks) if b not in done)
    lock = threading.Lock()
    state = {"inflight": 0, "bytes": sum(min(BLOCK, size - b * BLOCK) for b in done), "since_save": 0}
    dead: set[str] = set()
    fails: Counter = Counter()
    problems: list[str] = []
    progress(state["bytes"] / size)

    def take() -> int | None:
        with lock:
            if todo:
                state["inflight"] += 1
                return todo.popleft()
            return None

    def give_back(b: int) -> None:
        with lock:
            todo.appendleft(b)
            state["inflight"] -= 1

    def worker(host: str, url: str) -> None:
        while not stop.is_set() and host not in dead:
            b = take()
            if b is None:
                with lock:
                    if state["inflight"] == 0:  # nothing left and nobody holds a block that could come back
                        return
                time.sleep(0.05)
                continue
            start, end = b * BLOCK, min(size, (b + 1) * BLOCK) - 1
            try:
                with opener(url, {"Range": f"bytes={start}-{end}"}, "GET", 60) as resp:
                    if getattr(resp, "status", 206) != 206:
                        raise SourceError(f"{host} does not take ranges.")
                    data = bytearray()
                    while len(data) < end - start + 1:
                        chunk = resp.read(min(1 << 20, end - start + 1 - len(data)))
                        if not chunk:
                            break
                        if stop.is_set():
                            raise SourceError("Cancelled.")
                        data += chunk
                if len(data) != end - start + 1:
                    raise SourceError(f"{host} sent a short block.")
            except (OSError, ValueError, urllib.error.URLError, SourceError) as exc:
                give_back(b)
                if stop.is_set():
                    return
                with lock:
                    fails[host] += 1
                    if fails[host] >= FAILS:
                        dead.add(host)
                        problems.append(f"{host}: {exc}")
                continue
            with lock:
                fh.seek(start)
                fh.write(data)
                done.add(b)
                fails[host] = 0
                state["inflight"] -= 1
                state["bytes"] += len(data)
                state["since_save"] += 1
                save = state["since_save"] >= 8
                if save:
                    state["since_save"] = 0
                    fh.flush()
                    _save_done(part, size, done)
                frac = state["bytes"] / size
            progress(min(1.0, frac))

    threads = [threading.Thread(target=worker, args=(h, u), daemon=True, name=f"split-{h}-{n}")
               for h, u in servers for n in range(max(1, so.conns_for(h)))]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        with lock:
            fh.flush()
            fh.close()
            _save_done(part, size, done)
    if stop.is_set():
        raise SourceError("Cancelled.")
    if len(done) != blocks:
        raise SourceError("Couldn't finish the download from the servers that have it" + (f" ({'; '.join(problems)})." if problems else "."))
    try:
        _sidecar(part).unlink(missing_ok=True)
    except OSError:
        pass
