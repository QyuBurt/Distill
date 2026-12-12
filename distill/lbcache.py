"""A disk cache of the LaunchBox Games Database pages Distill has read.

Without it every restart, and every part of the app that wants the same game (matching, details, the art lookups, the covers dialog),
asked LaunchBox for the same page again. Now a page is fetched once and kept: search results for a few days, a game's own pages for two
weeks. Pages are stored compressed, and the folder is kept under MAX_TOTAL by deleting the oldest.

Also: when LaunchBox is refusing to answer, a page that is older than its time but still on disk is better than none, so `get` can be
asked for those too (`stale_ok`). And `single_flight` makes two workers that want the same page wait for one request instead of
making two.

Only pages that look real are kept (see MIN_BYTES). Nothing here touches the network.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
import zlib
from collections.abc import Iterator
from pathlib import Path

from .layout import CACHE_DIR as APP_CACHE_DIR

CACHE_DIR = APP_CACHE_DIR / "launchbox"
ENABLED = True  # tests that mean to see every request switch it off
SEARCH_TTL = 3 * 86400  # search results: a new game can appear, so these are looked at again sooner
PAGE_TTL = 14 * 86400  # a game's details and images pages
MIN_BYTES = 500  # anything shorter is an error or a stub, not a page worth keeping
MAX_TOTAL = 250 * 1024 * 1024  # the most the folder may hold (compressed)
PRUNE_EVERY = 40  # writes between two checks of the folder's size

_writes = 0
_writes_lock = threading.Lock()


def _path(url: str) -> Path:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return CACHE_DIR / digest[:2] / f"{digest}.z"


def ttl_for(url: str) -> float:
    return SEARCH_TTL if "/games/results/" in url else PAGE_TTL


def get(url: str, *, stale_ok: bool = False) -> bytes | None:
    """The page as it was read, or None when it is not kept (or is older than its time, unless `stale_ok`)."""
    if not ENABLED:
        return None
    path = _path(url)
    try:
        if not stale_ok and time.time() - path.stat().st_mtime >= ttl_for(url):
            return None
        return zlib.decompress(path.read_bytes())
    except (OSError, zlib.error):
        return None


def put(url: str, data: bytes) -> None:
    """Keep a page. Best effort: a folder that can't be written to just means no cache."""
    global _writes
    if not ENABLED or len(data) < MIN_BYTES:
        return
    path = _path(url)
    part = path.with_name(f"{path.name}.{threading.get_ident()}.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(zlib.compress(data, 6))
        os.replace(part, path)
    except OSError:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        return
    with _writes_lock:
        _writes += 1
        due = _writes % PRUNE_EVERY == 0
    if due:
        prune()


def prune(limit: int | None = None) -> int:
    """Delete the oldest pages until the folder is under 80% of `limit` (MAX_TOTAL), and any half-written leftovers. Returns bytes freed."""
    limit = MAX_TOTAL if limit is None else limit
    files: list[tuple[float, int, Path]] = []
    total, freed, now = 0, 0, time.time()
    try:
        for path in CACHE_DIR.rglob("*"):
            try:
                st = path.stat()
            except OSError:
                continue
            if not path.is_file():
                continue
            if path.name.endswith(".part"):
                if now - st.st_mtime > 3600:
                    with contextlib.suppress(OSError):
                        path.unlink()
                continue
            files.append((st.st_mtime, st.st_size, path))
            total += st.st_size
    except OSError:
        return 0
    if total <= limit:
        return 0
    for _mtime, size, path in sorted(files, key=lambda f: f[0]):
        if total <= limit * 0.8:
            break
        try:
            path.unlink()
        except OSError:
            continue
        total -= size
        freed += size
    return freed


def clear() -> int:
    """Forget every kept page. Returns how many files went."""
    count = 0
    for path in list(CACHE_DIR.rglob("*.z")) if CACHE_DIR.is_dir() else []:
        with contextlib.suppress(OSError):
            path.unlink()
            count += 1
    return count


_flights: dict[str, list] = {}  # url -> [lock, how many are waiting for or holding it]
_flights_guard = threading.Lock()


@contextlib.contextmanager
def single_flight(url: str) -> Iterator[None]:
    """Only one thread at a time fetches `url`. The others wait, then find the page in the cache the first one filled."""
    with _flights_guard:
        entry = _flights.setdefault(url, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _flights_guard:
            entry[1] -= 1
            if entry[1] <= 0 and _flights.get(url) is entry:
                del _flights[url]
