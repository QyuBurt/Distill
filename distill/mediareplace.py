"""Fetching a picture again without losing it: the old files are set aside, and come back unless a new one arrives. No Qt."""
from __future__ import annotations

from typing import Callable

from . import gamemedia as mm
from . import recomps as rc

KINDS = ("cover", "back", "disc", "logo", "shots")


def allowed(key: str, system: str, kind: str, gid: str) -> bool:
    """May this be replaced? Never what the player chose or removed, or a server's own cover."""
    if kind == "cover":
        if not gid:
            return False
        try:
            source = (rc.art_dir() / f"{gid}.src").read_text().strip()
        except OSError:
            source = ""
        return source not in (rc.CUSTOM_SRC, rc.REMOVED_SRC, "romm")
    if kind == "shots":
        return not mm.screenshots_off(key)
    stem = mm.media_kind(system) if kind == "disc" else kind
    return bool(stem) and mm.art_state(key, stem) not in ("custom", "off")


def _files(key: str, system: str, kind: str, gid: str) -> list:
    if kind == "cover":
        return [p for p in rc.art_dir().glob(f"{gid}.*") if p.is_file()]
    base = mm._dir()
    if kind == "shots":
        return [p for p in base.glob(f"shot_{key}_*.jpg") if not mm._is_custom_shot(p)] + list(base.glob(f"shot_{key}.miss"))
    stem = mm.media_kind(system) if kind == "disc" else kind
    return [p for p in (base / f"{stem}_{key}.{mm.ART_EXT[stem]}", base / f"{stem}_{key}.miss") if p.is_file()]


def replacing(key: str, system: str, kind: str, gid: str, fetch: Callable[[], bool | None]) -> bool | None:
    if not allowed(key, system, kind, gid):
        return False
    moved = []
    for path in _files(key, system, kind, gid):
        spare = path.parent / ".replaced" / path.name
        spare.parent.mkdir(exist_ok=True)
        path.replace(spare)
        moved.append((path, spare))
    if kind == "cover":
        rc.invalidate_art_index()
    ok = None
    try:
        ok = fetch()
    finally:
        if ok:
            for _path, spare in moved:
                spare.unlink(missing_ok=True)
        else:
            for new in _files(key, system, kind, gid):
                new.unlink(missing_ok=True)
            for path, spare in moved:
                spare.replace(path)
            if kind == "cover":
                rc.invalidate_art_index()
    return ok
