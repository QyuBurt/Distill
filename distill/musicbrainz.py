"""Cover art for an album that YouTube gave none for: MusicBrainz finds the release by artist and title, the Cover Art
Archive holds its front cover. Lookups are slow on purpose (MusicBrainz allows one a second) and remembered, misses too."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from .constants import APP_NAME
from .soundtracks import LinkError, match_score

SEARCH = "https://musicbrainz.org/ws/2/release-group"
COVER = "https://coverartarchive.org/release-group/{}/front-500"
HIT_DAYS, MISS_DAYS = 90, 7
PAUSE = 1.1  # seconds between lookups that went to the network
MIN_SCORE, MIN_TITLE = 85, 0.8  # MusicBrainz's own score, and how well the title must match

Get = Callable[[str], str]


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/1.0 (cover art lookup)", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            return resp.read().decode("utf-8", "replace")
    except (OSError, ValueError) as exc:
        raise LinkError(f"MusicBrainz: {exc}") from None


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def pick_groups(data: dict, album: str) -> list[str]:
    """The ids of the release groups that are this album, best first (several can pass: a remaster, a deluxe edition)."""
    out = []
    for group in data.get("release-groups") or []:
        try:
            score = int(group.get("score", 0))
        except (TypeError, ValueError):
            continue
        if score >= MIN_SCORE and group.get("id") and match_score(album, str(group.get("title", ""))) >= MIN_TITLE:
            out.append(str(group["id"]))
    return out


def pick_group(data: dict, album: str) -> str:
    """The id of the release group that is this album, or "" when none is a good match."""
    return (pick_groups(data, album) or [""])[0]


_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")
_KINDS = ("album", "single", "ep", "song")


def title_variants(title: str) -> list[str]:
    """The title as given, then without (Remastered) / [Deluxe] style additions, which MusicBrainz keeps elsewhere."""
    plain = _BRACKETS.sub("", title).strip()
    return [title] + ([plain] if plain and plain.casefold() != title.casefold() else [])


def artists_in(detail: str) -> list[str]:
    """The artist named in an album's detail line ("Album \u00b7 C418 \u00b7 24 tracks"), if it names one."""
    out = []
    for part in (p.strip() for p in detail.split("\u00b7")):
        low = part.casefold()
        if part and low not in _KINDS and not low.endswith(("track", "tracks")) and not re.fullmatch(r"\d+:\d\d", part):
            out.append(part)
    return out


def _exists(url: str) -> bool:
    """Whether the Cover Art Archive really holds this picture: it answers 404 for a release group with no cover."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": f"{APP_NAME}/1.0 (cover art lookup)"})
    try:
        with urllib.request.urlopen(request, timeout=15):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 403, 410):
            return False
        raise LinkError(f"Cover Art Archive: {exc}") from None
    except (OSError, ValueError) as exc:
        raise LinkError(f"Cover Art Archive: {exc}") from None


def _names(artists) -> list[str]:
    names = [artists] if isinstance(artists, str) else list(artists)
    return list(dict.fromkeys(n.strip() for n in names if n and n.strip()))


MAX_TRIES = 4  # searches made for one album at most (artist names x title spellings)


def cover_for(artists, album: str, get: Get = _get, exists: Callable[[str], bool] | None = None,
              sleep: Callable[[float], None] = time.sleep) -> str:
    """The cover's address, or "" when MusicBrainz does not know the album or holds no picture of it. `artists` is one
    name or several to try (the one the page shows is not always the one MusicBrainz knows: YouTube lists
    C418 as "Daniel Rosenfeld"). Each group found is checked for a real picture before it is trusted."""
    check = exists if exists is not None else (_exists if get is _get else (lambda _u: True))
    tries = [(a, t) for a in _names(artists) for t in title_variants(album)][:MAX_TRIES]
    for n, (artist, title) in enumerate(tries):
        if n:
            sleep(PAUSE)  # MusicBrainz allows one request a second
        query = f"releasegroup:{_quote(title)} AND artist:{_quote(artist)}"
        url = SEARCH + "?" + urllib.parse.urlencode({"query": query, "fmt": "json", "limit": 5})
        try:
            data = json.loads(get(url))
        except ValueError:
            raise LinkError("MusicBrainz returned something unreadable") from None
        for group in pick_groups(data if isinstance(data, dict) else {}, title)[:3]:
            cover = COVER.format(group)
            if check(cover):
                return cover
    return ""


def cover_url(store, artists, album: str, get: Get = _get, now: Callable[[], float] = time.time,
              exists: Callable[[str], bool] | None = None, sleep: Callable[[float], None] = time.sleep) -> tuple[str, bool]:
    """(cover address or "", whether the network was asked). Remembered in the media store: a hit for months, a miss for a week."""
    names = _names(artists)
    key = f"mbcover:{'|'.join(n.casefold() for n in names)}|{album.casefold()}"
    kept = store.web_get(key, HIT_DAYS * 86400)
    if isinstance(kept, dict) and "url" in kept:
        if kept["url"] or now() - float(kept.get("t", 0)) < MISS_DAYS * 86400:
            return str(kept["url"]), False
    try:
        url = cover_for(names, album, get, exists, sleep)
    except LinkError:
        return "", True  # not remembered: try again another time
    store.web_put(key, {"url": url, "t": now()})
    return url, True
