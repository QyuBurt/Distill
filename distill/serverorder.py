"""Games that sit on several servers: which server first, which never share a file, how many connections each may have. No Qt.

A link source keeps every address a file was linked at (the same file name on two servers is one file with two servers). This module only
holds the player's rules and puts the addresses in order; linksource.py and splitfetch.py do the fetching.

    configure(order, split, skip, conns)   Settings > Games > Servers (server order, split downloads, never-split servers, connections)
    host_of(url) / parse_hosts(text)       'host:port' in lower case
    ranked(urls, prefer)                   the addresses best server first: the one picked for the game, then the player's order, then as listed
    hosts(urls)                            the distinct servers, in that order
"""
from __future__ import annotations

import re
import threading
import urllib.parse
from typing import Iterable

DEFAULT_CONNS = 2  # connections to one server for one file while splitting (a server often limits more than that)
MAX_CONNS = 8

_order: list[str] = []
_split = False
_skip: set[str] = set()
_conns: dict[str, int] = {}
_lock = threading.Lock()


def host_of(url: str) -> str:
    """'host' or 'host:port' of an address, lower case, without any login in front."""
    try:
        return urllib.parse.urlsplit(url.strip()).netloc.rpartition("@")[2].lower()
    except ValueError:
        return ""


def parse_hosts(text) -> list[str]:
    """Servers from a line the player typed ('a.example, b.example:8080' or one per line; an address pasted whole is cut to its server)."""
    items = re.split(r"[,;\s]+", text) if isinstance(text, str) else [str(x) for x in (text or ())]
    out: list[str] = []
    for item in items:
        item = item.strip().lower()
        if "://" in item:
            item = host_of(item)
        item = item.strip("/ ")
        if item and item not in out:
            out.append(item)
    return out


def configure(order=None, split=None, skip=None, conns=None) -> None:
    global _split
    with _lock:
        if order is not None:
            _order[:] = parse_hosts(order)
        if split is not None:
            _split = bool(split)
        if skip is not None:
            _skip.clear()
            _skip.update(parse_hosts(skip))
        if conns is not None:
            _conns.clear()
            for host, n in (conns.items() if isinstance(conns, dict) else ()):
                try:
                    _conns[str(host).lower()] = max(1, min(MAX_CONNS, int(n)))
                except (TypeError, ValueError):
                    pass


def order() -> list[str]:
    return list(_order)


def split_enabled() -> bool:
    return _split


def never_split(host: str) -> bool:
    return host.lower() in _skip


def conns_for(host: str) -> int:
    return _conns.get(host.lower(), DEFAULT_CONNS)


def _place(host: str) -> int:
    """Where a server stands in the player's order (a name without a port stands for any port)."""
    for i, wanted in enumerate(_order):
        if wanted == host or (":" not in wanted and wanted == host.partition(":")[0]):
            return i
    return len(_order)


def ranked(urls: Iterable[str], prefer: str = "") -> list[str]:
    """The addresses best server first (an address once; the order they were listed in breaks ties)."""
    prefer = (prefer or "").lower().strip()
    seen: list[str] = []
    for u in urls:
        if u.strip() and u.strip() not in seen:
            seen.append(u.strip())
    return [u for _i, u in sorted(enumerate(seen), key=lambda iu: (0 if prefer and host_of(iu[1]) == prefer else 1, _place(host_of(iu[1])), iu[0]))]


def hosts(urls: Iterable[str], prefer: str = "") -> list[str]:
    out: list[str] = []
    for u in ranked(urls, prefer):
        h = host_of(u)
        if h and h not in out:
            out.append(h)
    return out
