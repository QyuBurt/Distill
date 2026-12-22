"""The player's choices for fetching pictures: how many screenshots, and which source is asked first. No Qt."""
from __future__ import annotations

import json

from . import artsources

FILE = artsources.FILE.with_name("distill_fetchprefs.json")
DEFAULT_SHOTS, MAX_SHOTS = 8, 30  # (fetched shots are numbered below gamemedia.CUSTOM_SHOT_FROM = 50)
PROVIDERS = {"steamgriddb": "SteamGridDB", "launchbox": "LaunchBox", "libretro": "libretro thumbnails", "gametdb": "GameTDB",
             "igdb": "IGDB", "wikipedia": "Wikipedia", "steam": "Steam"}


def _read() -> dict:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(**changes) -> None:
    try:
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({**_read(), **changes}, indent=1), encoding="utf-8")
        tmp.replace(FILE)
    except OSError:
        pass  # a preference: never interrupt the app for it


def shots() -> int:
    n = _read().get("shots", DEFAULT_SHOTS)
    return max(1, min(MAX_SHOTS, n)) if isinstance(n, int) else DEFAULT_SHOTS


def set_shots(n: int) -> None:
    _write(shots=int(n))


def order() -> list[str]:
    """The player's source order, every source once; [] when never changed (the built-in order then applies)."""
    saved = _read().get("order")
    if not isinstance(saved, list) or not saved:
        return []
    got = [s for s in dict.fromkeys(map(str, saved)) if s in PROVIDERS]
    return got + [s for s in PROVIDERS if s not in got]


def set_order(ids) -> None:
    _write(order=list(ids))


def before_launchbox() -> list[str]:
    o = order()
    return o[:o.index("launchbox")] if o else []
