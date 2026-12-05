"""Where the Games page gets games that are not on this computer yet. No Qt in here.

A *source* is one place that lists games and hands them over: today a RomM server, later a list of links or folder listings. The Games page
used to know about exactly one, RomM; it now asks this module for a list of sources and treats each one the same way: read what it has
(`fetch`), install one game (`download`), fetch a game's cover (`cover`), check that it works (`test`).

    Source        one source: an id, what kind it is, the name shown on the poster's chip, and its address
    all_sources() every source the player added (Games > Libraries > Add source)
    fetch / download / cover / test    do the work for whichever kind a source is

RomM used to be set up under Settings > API Keys. That server now lives here like any other source, and keeps the id "romm" for good: the
games already in a library were made from it (their ids, play time and favourites hang on that), so it is never renumbered (`bind` moves
the old Settings entry over once). Sources added later get an id like "src-1a2b3c"; their address is kept in the Games database (setting
"sources") and their sign-in in the sealed keys file under "src_<id>".

Every call that reads the network blocks, so the page runs them on its own worker threads.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

LEGACY_ID = "romm"  # the id of the RomM server that used to be set up under Settings > API Keys
SETTING = "sources"  # the Games database setting that holds the sources added here (a JSON list)
KINDS = {"romm": "RomM", "links": "Web links", "torrent": "Torrent"}  # kind -> the name the player sees; a new kind is added here and in `_backend`
DEFAULT_LABEL = "Remote"  # a game's chip when the source it came from has been taken away


class SourceError(Exception):
    """Something the player can act on, in words. (romm.RommError is one of these.)"""


@dataclass(slots=True)
class Source:
    id: str
    kind: str
    name: str
    url: str = ""

    @property
    def legacy(self) -> bool:
        return self.id == LEGACY_ID


# ---- where the list of sources is kept -----------------------------------------------------------------------------------
_get_setting: Callable[[str, str], str] | None = None
_set_setting: Callable[[str, str], None] | None = None


def bind(get: Callable[[str, str], str], put: Callable[[str, str], None]) -> None:
    """Say where the sources added by the player are kept (the Games database's settings). `GameStore` does this when it opens."""
    global _get_setting, _set_setting
    _get_setting, _set_setting = get, put
    try:
        _migrate_settings_romm()
    except Exception:  # noqa: BLE001 - an unreadable keys file must not stop the Games database opening
        pass


def _migrate_settings_romm() -> None:
    """Move the RomM server that was set up under Settings > API Keys into the list of sources (once): same id, so its games, play time and
    favourites stay. The old two keys are cleared afterwards, so a source taken off the list does not come back."""
    keys = _keys()
    url, token = keys.get("romm_url"), keys.get("romm")
    if not (url and token):
        return
    items = _extras()
    if not any(s.id == LEGACY_ID for s in items):
        _save_extras([Source(LEGACY_ID, "romm", KINDS["romm"], url.strip())] + items)
        keys.set(f"src_{LEGACY_ID}", token)
    keys.set("romm_url", "")
    keys.set("romm", "")


def _keys():
    from . import apikeys  # noqa: PLC0415 - kept out of the module's imports so tests of the pure parts need no key file
    return apikeys


def _extras() -> list[Source]:
    if _get_setting is None:
        return []
    try:
        raw = json.loads(_get_setting(SETTING, "") or "[]")
    except ValueError:
        return []
    out, seen = [], set()
    for d in raw if isinstance(raw, list) else []:
        if not isinstance(d, dict):
            continue
        sid, kind = str(d.get("id") or ""), str(d.get("kind") or "")
        if not sid or sid in seen or kind not in KINDS:
            continue
        seen.add(sid)
        out.append(Source(sid, kind, str(d.get("name") or KINDS[kind]).strip() or KINDS[kind], str(d.get("url") or "").strip()))
    return out


def _save_extras(items: list[Source]) -> None:
    if _set_setting is not None:
        _set_setting(SETTING, json.dumps([{"id": s.id, "kind": s.kind, "name": s.name, "url": s.url} for s in items]))


def all_sources() -> list[Source]:
    """Every source the player added."""
    return _extras()


def find(source_id: str) -> Source | None:
    return next((s for s in all_sources() if s.id == source_id), None)


def label(source_id: str) -> str:
    """What a game's chip says for its source: '' = this computer. A source that was taken away still has games in the library; they say
    what they were (RomM) or just 'Remote'."""
    if not source_id:
        return ""
    if (s := find(source_id)) is not None:
        return s.name
    return KINDS["romm"] if source_id == LEGACY_ID else DEFAULT_LABEL


def credential(source: Source) -> str:
    return _keys().get(f"src_{source.id}")


def configured(source: Source) -> bool:
    """Has everything it needs to be read (an address, and a sign-in where the kind needs one)."""
    if source.kind == "romm":
        from . import romm  # noqa: PLC0415
        return bool(romm.normalize_url(source.url) and credential(source))
    return bool(source.url)


def folder(source: Source, default_root: Path) -> Path:
    """Where this source's games are installed: the player's choice (Libraries window), else a folder of Distill's own named for it."""
    chosen = _get_setting(f"{source.id}_folder", "") if _get_setting else ""
    return Path(chosen) if chosen else default_root / safe_folder(source.name)


def folder_setting(source: Source) -> str:
    """The Games database setting that holds the player's chosen install folder (RomM's is 'romm_folder', as it always was)."""
    return f"{source.id}_folder"


def synced_setting(source: Source) -> str:
    return f"{source.id}_synced"


def safe_folder(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .") or "Games"


def root_key(source: Source) -> str:
    """What names the source in the library's `root` column, so a re-read replaces only that source's games. RomM keeps 'romm:<host:port>'
    as before (two RomM servers never share a game id); any other source is '<kind>:<id>'."""
    if source.kind == "romm" and source.legacy:
        from . import romm  # noqa: PLC0415
        return f"romm:{romm.server_key(source.url)}"
    return f"{source.kind}:{source.id}"


# ---- adding and taking away ------------------------------------------------------------------------------------------------
def add(kind: str, name: str, url: str, secret: str = "") -> Source:
    """Add a source (its sign-in, if it has one, goes in the sealed keys file). Raises SourceError for a kind nobody handles or an empty address."""
    if kind not in KINDS:
        raise SourceError(f"Distill doesn't know a source of kind '{kind}'.")
    if not (url or "").strip():
        raise SourceError("Give the source's address.")
    items = _extras()
    taken = {s.id for s in items}
    sid = next(i for i in (f"src-{secrets.token_hex(3)}" for _ in range(50)) if i not in taken)
    source = Source(sid, kind, (name or "").strip() or KINDS[kind], url.strip())
    _save_extras(items + [source])
    if secret:
        _keys().set(f"src_{sid}", secret)
    return source


def update(source_id: str, name: str | None = None, url: str | None = None, secret: str | None = None) -> bool:
    items = _extras()
    for s in items:
        if s.id == source_id:
            if name is not None:
                s.name = name.strip() or KINDS[s.kind]
            if url is not None:
                s.url = url.strip()
            _save_extras(items)
            if secret is not None:
                _keys().set(f"src_{s.id}", secret)
            return True
    return False


def remove(source_id: str) -> bool:
    """Take a source off the list and forget its sign-in. (The games it brought stay until the page removes them; see GameStore.forget_root.)"""
    items = _extras()
    kept = [s for s in items if s.id != source_id]
    if len(kept) == len(items):
        return False
    _save_extras(kept)
    _keys().set(f"src_{source_id}", "")
    return True


# ---- doing the work, whatever the kind -------------------------------------------------------------------------------------
class _Romm:
    @staticmethod
    def fetch(source, cred, folder, note, stop):
        from . import romm  # noqa: PLC0415
        return romm.fetch_library(source.url, cred, folder, note, stop)

    @staticmethod
    def download(source, cred, game, dest, progress, stop):
        from . import romm  # noqa: PLC0415
        return romm.Client(source.url, cred).download(game.remote_id, game.remote_name, max(1, game.remote_files), dest, progress, stop, game.size)

    @staticmethod
    def cover(source, cred, cover_url):
        from . import romm  # noqa: PLC0415
        return romm.Client(source.url, cred).cover(cover_url)

    @staticmethod
    def probe(source, cred):
        from . import romm  # noqa: PLC0415
        return romm.Client(source.url, cred).test(), ""


class _Links:
    @staticmethod
    def fetch(source, cred, folder, note, stop):
        from . import linksource  # noqa: PLC0415
        try:
            return linksource.fetch_library(source.url, cred, folder, note, stop)
        except SourceError as exc:
            raise SourceError(f"{source.name}: {exc}") from exc

    @staticmethod
    def download(source, cred, game, dest, progress, stop):
        from . import linksource  # noqa: PLC0415
        prefer = (_get_setting(f"server_{game.id}", "") if _get_setting else "") or ""  # the server the player picked for this game
        return linksource.download(game.remote_id, dest, progress, stop, prefer)

    @staticmethod
    def cover(source, cred, cover_url):
        return None  # a list of links has no pictures: the library finds the cover as it does for a game on this computer

    @staticmethod
    def probe(source, cred):
        from . import linksource  # noqa: PLC0415
        return linksource.probe(source.url)


class _Torrent:
    @staticmethod
    def fetch(source, cred, folder, note, stop):
        from . import torrentsource  # noqa: PLC0415
        try:
            return torrentsource.fetch_library(source.url, cred, folder, note, stop)
        except SourceError as exc:
            raise SourceError(f"{source.name}: {exc}") from exc

    @staticmethod
    def download(source, cred, game, dest, progress, stop):
        from . import torrentsource  # noqa: PLC0415
        return torrentsource.download(game.remote_id, dest, progress, stop)

    @staticmethod
    def cover(source, cred, cover_url):
        return None  # a torrent has no pictures: the library finds the cover as it does for a game on this computer

    @staticmethod
    def probe(source, cred):
        from . import torrentsource  # noqa: PLC0415
        return torrentsource.probe(source.url)


def _backend(source: Source):
    try:
        return {"romm": _Romm, "links": _Links, "torrent": _Torrent}[source.kind]
    except KeyError:
        raise SourceError(f"Distill doesn't know a source of kind '{source.kind}'.") from None


def fetch(source: Source, install_folder: Path, note: Callable[[str], None] | None = None, stop: threading.Event | None = None) -> list:
    """Every game the source lists, as romm.RemoteEntry objects (with the path each would be installed at)."""
    return _backend(source).fetch(source, credential(source), install_folder, note, stop)


def download(source: Source, game, dest: Path, progress: Callable[[int, int], None], stop: threading.Event) -> Path:
    """Install one game (a games.Game from this source) at `dest`; returns the file to start it from."""
    return _backend(source).download(source, credential(source), game, dest, progress, stop)


def cover(source: Source, cover_url: str) -> bytes | None:
    return _backend(source).cover(source, credential(source), cover_url)


def probe(source: Source, secret: str | None = None) -> tuple[str, str]:
    """Try a source: (what is wrong, '') or ('', a line saying what was found). `secret` tries a sign-in that is not saved yet."""
    return _backend(source).probe(source, credential(source) if secret is None else secret)


def test(source: Source, secret: str | None = None) -> str:
    """'' when the source answers and takes the sign-in, else a sentence saying what is wrong."""
    return probe(source, secret)[0]
