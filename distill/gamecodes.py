"""Folder games that are named by their game code: a folder called "BLES00932" or "4D5307E6 - Halo 3" is named from a list of 19,000 codes
(assets/game_codes.json: PS3, PSP, Vita, Xbox, Xbox 360). Nothing is asked of any site. No Qt.

    split_tags(name)                    "Halo 3 (USA) [4D5307E6]" -> ("Halo 3", ["USA", "4D5307E6"])
    game_code(platform, text)           the text as one of the platform's game codes, or None
    code_name(platform, code)           (name, regions) the list gives a code, or None
    name_by_code(platform, title, tags) the title and tags of a folder whose name is, or carries, a game code
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from .constants import ASSETS_DIR
from .systems import region_of

PATH: Path = ASSETS_DIR / "game_codes.json"  # tests point this at their own file
PLATFORMS = ("ps3", "psp", "vita", "xbox", "xbox360")
SONY = ("ps3", "psp", "vita")
_SONY_CODE = re.compile(r"([A-Za-z]{4})-?([0-9]{5})")
_XBOX_CODE = re.compile(r"[0-9A-Fa-f]{8}")
_TAG = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_LOCK = threading.Lock()
_CODES: dict[str, dict[str, list]] | None = None


def codes() -> dict[str, dict[str, list]]:
    global _CODES
    with _LOCK:
        if _CODES is None:
            try:
                data = json.loads(PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            _CODES = {p: v for p, v in data.items() if p in PLATFORMS and isinstance(v, dict)}
        return _CODES


def reset() -> None:
    global _CODES
    with _LOCK:
        _CODES = None


def split_tags(name: str) -> tuple[str, list[str]]:
    """A folder's name as (the title, the notes in its brackets): 'Halo 3 (USA) [4D5307E6]' -> ('Halo 3', ['USA', '4D5307E6'])."""
    tags = [t.strip() for t in _TAG.findall(name) if t.strip()]
    title = " ".join(_TAG.sub(" ", name).split()).strip(" -_.")
    return title or name.strip(), tags


def game_code(platform: str, text: str) -> str | None:
    """`text` as one of this platform's game codes ('BLES-00932' -> 'BLES00932'), else None."""
    text = text.strip()
    if platform in SONY:
        m = _SONY_CODE.fullmatch(text)
        return (m.group(1) + m.group(2)).upper() if m else None
    if platform in ("xbox", "xbox360") and _XBOX_CODE.fullmatch(text):
        return text.upper()
    return None


def code_name(platform: str, code: str) -> tuple[str, list[str]] | None:
    v = (codes().get(platform) or {}).get(code)
    if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and v[0].strip() and isinstance(v[1], list) and all(isinstance(t, str) for t in v[1]):
        return v[0], list(v[1])
    return None


def _same_words(a: str, b: str) -> bool:
    return re.sub(r"[^a-z0-9]", "", a.lower()) == re.sub(r"[^a-z0-9]", "", b.lower())


def _has_region(tags: list[str]) -> bool:
    return any(region_of(f"({t})") for t in tags)


def name_by_code(platform: str, title: str, tags: list[str]) -> tuple[str, list[str]]:
    """The (title, tags) of a folder game whose name is, or carries, a game code: 'BLES00932' -> Demon's Souls, tags Europe, BLES00932 (from the
    list); a code the list lacks keeps a name the folder gives ('BLUS30443-[Demon's Souls]'), else stays the code; '4D5307E6 - Halo 3' -> Halo 3,
    tag 4D5307E6; "Demon's Souls [BLES00932]" keeps its name and gets its region from the list when it has none. Never a guess: only the
    platform's own code shapes, and an Xbox code (8 hex digits) only where the list knows it."""
    if platform not in PLATFORMS:
        return title, tags
    sony = platform in SONY
    code = game_code(platform, title)
    if code:
        rest = [t for t in tags if game_code(platform, t) != code]
        known = code_name(platform, code)
        if known:
            name, more = known
            rest = [t for t in rest if not _same_words(t, name)]
            return name, [t for t in more if t not in rest] + [code] + rest
        named = [t for t in rest if not _has_region([t]) and not game_code(platform, t) and re.search(r"[A-Za-z]{2}", t)]
        if named:
            return named[0], [code] + [t for t in rest if t != named[0]]
        return title, tags
    for pat, at in ((r"(\S+?)[\s._-]+(.*\S)", 1), (r"(.*\S)[\s._-]+(\S+)", 2)):
        m = re.fullmatch(pat, title)
        if not m:
            continue
        code = game_code(platform, m.group(at))
        if code and (sony or code_name(platform, code)):
            name = m.group(3 - at).strip(" -_.")
            if re.search(r"[A-Za-z0-9]", name):
                title, tags = name, [code] + tags
                break
    if not _has_region(tags):
        for t in tags:
            known = code_name(platform, game_code(platform, t) or "")
            if known:
                tags = [r for r in known[1] if region_of(f"({r})") and r not in tags] + tags
                break
    return title, tags
