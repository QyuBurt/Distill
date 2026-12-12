"""Which Switch file is the game, which is its update and which is DLC.

A Switch library holds several files per game: the game itself, one or more updates, and DLC, and a scan finds each as a file of its own.
Only the base game can be started. Nintendo's title ids say which is which:

    0100152000022000   the game        ends in 000, and the 13th digit is even
    0100152000022800   its update      the game's id with 800 at the end
    0100152000023001   its DLC         the 13th digit is odd; the game is that id, minus 0x1000, with the last three digits 000

Dumps carry the id in their name ('Game [0100152000022800][v1245184].nsp'), so that is read first. Without one the name's own words
('[DLC]', '[Update]') are used, then the version tag ('[v0]' is the game's own dump; a higher number is most likely an update), then
the kind of file (a cartridge image is a game). The last two are guesses and are marked as such: `playable` hides a recognised update
or DLC whenever some game file is there, but only hides a guessed one when a game was recognised for certain, so a library of badly
named files still shows everything.

No Qt and nothing read from the file: it works on names, so it is cheap enough to run over a whole library.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, TypeVar

BASE, UPDATE, DLC, UNKNOWN = "base", "update", "dlc", "unknown"
SWITCH_SYSTEMS = ("Switch", "Switch 2")

_TITLE_TAG = re.compile(r"[\[(]\s*(01[0-9A-Fa-f]{14})\s*[\])]")
_VERSION_TAG = re.compile(r"[\[(]\s*v(\d+)\s*[\])]", re.IGNORECASE)
_WORD_TAG = re.compile(r"[\[(]\s*(base|dlc|update|upd|patch)\b[^\])]*[\])]", re.IGNORECASE)
_WORD_KIND = {"base": BASE, "dlc": DLC, "update": UPDATE, "upd": UPDATE, "patch": UPDATE}


def is_switch(system: str) -> bool:
    return system in SWITCH_SYSTEMS


def name_tags(name: str) -> tuple[str, str]:
    """(title id, version) from the tags dumps carry in their file names: 'Game [0100ABC001234000][v131072].nsp'. '' for what isn't there."""
    t, v = _TITLE_TAG.search(name or ""), _VERSION_TAG.search(name or "")
    return (t.group(1).upper() if t else ""), (v.group(1) if v else "")


def title_kind(title_id: str) -> str:
    """BASE, UPDATE or DLC for a title id, UNKNOWN for anything that is not the id of an application."""
    tid = (title_id or "").upper()
    if len(tid) != 16 or not re.fullmatch(r"[0-9A-F]{16}", tid):
        return UNKNOWN
    if int(tid[12], 16) % 2:  # an odd 13th digit: DLC ids start at the game's id + 0x1000
        return DLC
    if tid.endswith("800"):
        return UPDATE
    return BASE if tid.endswith("000") else UNKNOWN


def base_title_id(title_id: str) -> str:
    """The id of the game that a title id belongs to: itself for a game, the game for its update or DLC. A string that isn't an id comes back as given."""
    tid = (title_id or "").upper()
    kind = title_kind(tid)
    if kind == UPDATE:
        return tid[:-3] + "000"
    if kind == DLC:
        return f"{(int(tid, 16) & ~0xFFF) - 0x1000:016X}"
    return tid


@dataclass(frozen=True)
class SwitchFile:
    kind: str  # BASE | UPDATE | DLC
    title_id: str = ""  # as tagged in the name ('' = none)
    base_id: str = ""  # the game's id (the same as title_id for a game), '' when there is no id
    version: str = ""
    certain: bool = False  # True when the id (or the name's own words) said so; False when it was guessed from the version or file type


def classify(filename: str) -> SwitchFile:
    """What a Switch file is, from its name alone."""
    tid, version = name_tags(filename)
    by_id = title_kind(tid)
    if by_id in (BASE, UPDATE, DLC):
        return SwitchFile(by_id, tid, base_title_id(tid), version, True)
    word = _WORD_TAG.search(filename or "")
    if word:
        return SwitchFile(_WORD_KIND[word.group(1).lower()], tid, "", version, True)
    if Path(filename or "").suffix.lower() in (".xci", ".xcz"):  # a cartridge image is the game, whatever else is inside it
        return SwitchFile(BASE, tid, "", version, False)
    if version == "0":  # '[v0]' is how a game's own dump is tagged
        return SwitchFile(BASE, tid, "", version, True)
    if version and int(version) > 0:  # a higher number with no id is most likely an update
        return SwitchFile(UPDATE, tid, "", version, False)
    return SwitchFile(BASE, tid, "", version, False)


T = TypeVar("T")


def playable(items: Iterable[T], name_of: Callable[[T], str]) -> list[T]:
    """The files of one game that can be started: its base files. An update or DLC the name proves is left out whenever there is some game
    file; one that was only guessed at is left out only when a game was recognised for certain. With no game file at all everything is
    kept, so a library of oddly named files never loses a game."""
    items = list(items)
    kinds = [classify(name_of(i)) for i in items]
    has_base = any(k.kind == BASE for k in kinds)
    has_certain_base = any(k.kind == BASE and k.certain for k in kinds)

    def keep(k: SwitchFile) -> bool:
        if k.kind == BASE:
            return True
        return not has_certain_base if not k.certain else not has_base

    return [i for i, k in zip(items, kinds) if keep(k)]


def role_rank(name: str) -> int:
    """0 for a game recognised for certain, 1 for a likely one, 2 for an update or DLC: the lower is the one to show and start."""
    k = classify(name)
    return 2 if k.kind != BASE else 0 if k.certain else 1
