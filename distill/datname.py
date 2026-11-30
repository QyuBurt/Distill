"""Naming a file from what is inside it, when its hash is in no DAT (a trimmed, patched, re-dumped or odd-format copy). No Qt.

    read_code(path, system)          the game id in a disc or cart header ('GM8E01' for a GameCube / Wii disc, an 'AMCE' for a DS cart), or ''
    identify(path, system)           -> Ident | None   that id and GameTDB's title for it (the title needs GameTDB's list, fetched once)
    possible_matches(title, dats)    -> [Candidate]    the DAT games whose names are alike, best first
    plan_possible(games, statuses, folder)   -> gamerename.Planned   proposals of kind POSSIBLE for games that were checked and are in no DAT

A possible match is only a name that looks alike. Nothing here renames anything: the proposals go to the player, who ticks the ones that are
right (gamerename.apply does the rest). A file whose hash did match is never offered here: that is an exact match, planned by
gamerename.plan_exact. Games with only the usual hash failure ('Doesn't match') are not offered either: they already have the DAT's name.
"""
from __future__ import annotations

import difflib
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import artsources, datlibrary as dl, dumpstatus as ds
from .gamerename import POSSIBLE, Planned, Proposal, safe_name

_GC_MAGIC, _WII_MAGIC = b"\xc2\x33\x9f\x3d", b"\x5d\x1c\x9e\xa3"
_ID = re.compile(rb"^[A-Z0-9]{4}(?:[A-Z0-9]{2})?$")


@dataclass(frozen=True, slots=True)
class Ident:
    code: str
    title: str = ""  # GameTDB's name for it, '' when it has none


@dataclass(frozen=True, slots=True)
class Candidate:
    dat: str  # the DAT's name
    game: str  # the game's name in it
    score: float  # 1.0 = the same title


def read_code(path: Path, system: str) -> str:
    """The game id in the header of an uncompressed image: GameCube / Wii (.iso, .gcm, and the copy of the header inside a .wbfs) and DS (.nds).
    '' for anything else or a header that doesn't look like one."""
    try:
        with path.open("rb") as f:
            head = f.read(0x240)
    except OSError:
        return ""
    if system in ("GameCube", "Wii"):
        if head[:4] == b"WBFS" and len(head) >= 0x220:
            head = head[0x200:]  # the disc's own header is kept at 0x200
        if (len(head) >= 0x20 and head[0x1C:0x20] == _GC_MAGIC) or head[0x18:0x1C] == _WII_MAGIC:
            code = head[:6]
            return code.decode("ascii") if _ID.match(code) else ""
    elif system == "Nintendo DS" and len(head) >= 0x10:
        code = head[0x0C:0x10]
        if _ID.match(code) and path.suffix.lower() == ".nds":
            return code.decode("ascii")
    return ""


def identify(path: Path, system: str) -> Ident | None:
    code = read_code(path, system)
    if not code:
        return None
    try:
        title = artsources.gametdb_title(system, code)
    except (OSError, ValueError):  # no connection: the code alone is still something
        title = ""
    return Ident(code, title)


def _numbers(text: str) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", text)]


def possible_matches(title: str, dats: Iterable[dl.Loaded], region: str = "", limit: int = 3, cutoff: float = 0.86) -> list[Candidate]:
    """DAT games whose title (tags left out) is the same as `title` or alike (numbers must match: 'Mega Man 3' is not 'Mega Man 4'). The game's own
    region breaks ties between versions; a DAT's order does otherwise."""
    key = artsources.norm(title)
    if len(key) < 3:
        return []
    found: list[tuple[float, int, str, str]] = []
    mine = {c for c in (artsources._REGION_CODE.get(region.strip().lower(), ""),) if c}
    for d in dats:
        for k, games in d.titles().items():
            if k == key:
                score = 1.0
            elif k[:3] == key[:3] and 0.6 <= len(k) / len(key) <= 1.6 and _numbers(k) == _numbers(key):
                score = difflib.SequenceMatcher(None, key, k).ratio()
                if score < cutoff:
                    continue
            else:
                continue
            for g in games:
                same_region = bool(mine & set(artsources._region_of_tags(g.name)))
                found.append((score, 1 if same_region else 0, d.file.name, g.name))
    found.sort(key=lambda x: (-x[0], -x[1]))
    out: list[Candidate] = []
    for score, _r, dat, name in found:
        if all(c.game != name for c in out):
            out.append(Candidate(dat, name, round(score, 3)))
        if len(out) >= limit:
            break
    return out


def plan_possible(games: Iterable, statuses: dict[str, tuple], folder: str | Path | None, stop: threading.Event | None = None,
                  note: Callable[[str], None] | None = None) -> Planned:
    """Proposals of kind POSSIBLE for the games whose dump status is 'not in the DAT': the header's title when it has one, else the game's own
    title, matched against the console's DATs. One proposal per game (its best candidate); the file keeps its own extension."""
    out = Planned()
    files = dl.scan(folder)
    loaded: dict[str, list[dl.Loaded]] = {}
    todo = [g for g in games if not getattr(g, "remote", False) and (st := statuses.get(g.id)) and st[0] == ds.UNKNOWN]
    for n, g in enumerate(todo, 1):
        if stop is not None and stop.is_set():
            break
        if g.system not in loaded:
            ok = []
            for f in dl.for_system(files, g.system):
                try:
                    ok.append(dl.load(f))
                except Exception:  # noqa: BLE001
                    continue
            loaded[g.system] = ok
        if not loaded[g.system]:
            continue
        path = Path(g.path)
        if note:
            note(f"Looking for a match {n} of {len(todo)}: {path.name}")
        ident = identify(path, g.system)
        title = ident.title if ident and ident.title else g.title
        cands = possible_matches(title, loaded[g.system], g.region)
        if not cands:
            continue
        best = cands[0]
        new = safe_name(best.game + path.suffix)
        if new == path.name:
            continue
        if path.with_name(new).exists():
            out.skipped.append((g.title, f"a file named {new} is already there"))
            continue
        why = f"The name is {'the same' if best.score >= 1 else 'alike'}, but the file is not a dump the DAT lists."
        if ident:
            why = f"Its header says {ident.code}" + (f" ({ident.title})" if ident.title else "") + f". {why}"
        out.proposals.append(Proposal(g.id, path, new, g.title, best.game, POSSIBLE, why))
    return out


__all__ = ["Ident", "Candidate", "read_code", "identify", "possible_matches", "plan_possible"]
