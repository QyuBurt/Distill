"""Update / DLC copy: find a game's updates and DLC, and put them where a recomp takes them. No Qt.

Only offered when the project says it takes one (needs.Game.update is "merge" or "beside", needs.Game.dlc is set). The player's own files are
only ever read. Two ways in, as the project's README says:

    beside   the update or DLC is copied next to the game (a file as a file, a folder as a folder). Never replaces anything.
    merge    the update's files are laid over the game's extracted folder (a folder, a zip, or a single file). Files of the same name are
             replaced, so the player is told which first (conflicts) and has to agree (run(..., overwrite=True)). Only ever inside the
             recomp's own folder: a copy of the game that Make copy made, never the player's original.

    classify(name)                          'update' | 'dlc' | '' from the words and folders in a name
    find(game_path, titles, ...)            the Addons that belong to a game, from the game's own folder, a library and title ids
    meets(addon, need)                      does the update's version reach what the project needs (True / False / None = can't tell)
    game_root(folder) / drop_folder(...)    where an extracted game is, and where 'beside' puts things
    plan(addon, mode, dest)                 -> Plan, or raises recompcopy.CopyError with the reason in words
    conflicts(plan)                         what a merge would replace
    run(plan, ...)                          -> Path of what was made
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .recompcopy import CopyError, _copy_file, _fresh_tmp, _safe_extract
from .recompstate import GAME_MARKERS

UPDATE, DLC = "update", "dlc"
_DLC_WORDS = re.compile(r"(?i)(?<![a-z])(dlcs?|add[ _-]?ons?|addcont|expansions?|season[ _-]?pass|content[ _-]?pack)(?![a-z])")
_UPDATE_WORDS = re.compile(r"(?i)(?<![a-z])(updates?|patch(?:es)?|title[ _-]?updates?|tu[ _-]?\d+|upd)(?![a-z])")
_UPDATE_DIRS = {"update", "updates", "patch", "patches", "title update", "title updates", "title-updates", "titleupdates", "tu"}
_DLC_DIRS = {"dlc", "dlcs", "addcont", "add-ons", "addons", "add ons"}
_JUNK_EXT = {".txt", ".nfo", ".jpg", ".jpeg", ".png", ".gif", ".md", ".sfv", ".dat", ".db", ".url", ".htm", ".html", ".xml", ".json", ".log", ".md5", ".sha1"}
_VERSION = (re.compile(r"(?i)(?<![a-z0-9])v(?:er(?:sion)?)?[ _.]?(\d+(?:\.\d+)*)"), re.compile(r"(?i)(?:update|patch)[ _-]*(\d+(?:\.\d+)*)"),
            re.compile(r"(?i)(?<![a-z])tu[ _-]?(\d+)"))
_TAGS = re.compile(r"[\[(][^\])]*[\])]")
_STOP = {"the", "a", "an", "of", "and", "in", "to"}
_HEX16 = re.compile(r"(?i)(?<![0-9a-f])([0-9a-f]{16})(?![0-9a-f])")


@dataclass(frozen=True, slots=True)
class Addon:
    path: Path
    kind: str  # UPDATE | DLC
    version: str = ""  # as the name says it ("1.3", "4"), '' when it doesn't
    size: int = 0
    is_dir: bool = False

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def label(self) -> str:
        what = "Update" if self.kind == UPDATE else "DLC"
        return f"{what}{' ' + self.version if self.version else ''}: {self.path.name}"


# ---- recognising them ------------------------------------------------------------------------------------------------
def classify(name: str, parent: str = "") -> str:
    """'update', 'dlc' or '' (neither) from a file or folder name, and the name of the folder it sits in. DLC wins when both words show."""
    low = parent.strip().lower()
    if low in _DLC_DIRS or _DLC_WORDS.search(name):
        return DLC
    if low in _UPDATE_DIRS or _UPDATE_WORDS.search(name):
        return UPDATE
    return ""


def version_of(name: str) -> str:
    """The version a name gives ('Game Update v1.3.nsp' -> '1.3', 'TU4' -> '4'), or ''."""
    for rx in _VERSION:
        if m := rx.search(name):
            return m.group(1)
    return ""


def _ints(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def meets(addon: Addon, need: Iterable[str]) -> bool | None:
    """Does the update reach the version the project needs? None when either side has no version to compare, or it is a Switch-style number."""
    need = [n for n in need if _ints(n)]
    have = _ints(addon.version)
    if addon.kind != UPDATE or not need or not have or have[0] >= 1000:
        return None
    return have >= _ints(need[0])


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP}


def _id_kind(found: str, base: str) -> str:
    """What a Switch title id is to a base id: its update (same first 13 digits, ends 800) or DLC (the 13th digit is one up), else ''."""
    found, base = found.lower(), base.lower()
    if len(found) != 16 or len(base) != 16 or found == base:
        return ""
    try:
        a, b = int(found[:13], 16), int(base[:13], 16)
    except ValueError:
        return ""
    if a == b and found.endswith("800"):
        return UPDATE
    return DLC if a == b + 1 else ""


def _belongs(name: str, titles: Iterable[str], title_ids: Iterable[str]) -> tuple[bool, str]:
    """(it is about the game, the kind a Switch title id says it is or ''). By the game's words, or by a title id in the name."""
    have = _words(name)
    for t in titles:
        w = _words(_TAGS.sub(" ", t))
        if w and w <= have:
            return True, ""
    low = name.lower()
    ids = [i for i in title_ids if i]
    for i in ids:
        if i.lower() in low:
            return True, ""
    for m in _HEX16.finditer(name):
        for i in ids:
            if kind := _id_kind(m.group(1), i):
                return True, kind
    return False, ""


# ---- finding them ----------------------------------------------------------------------------------------------------
def _entries(folder: Path) -> list[os.DirEntry]:
    try:
        return sorted(os.scandir(folder), key=lambda e: e.name.lower())
    except OSError:
        return []


def _addon(path: Path, kind: str, is_dir: bool) -> Addon:
    try:
        size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if is_dir else path.stat().st_size
    except OSError:
        size = 0
    return Addon(path, kind, version_of(path.name), size, is_dir)


def find(game_path: str | Path | None, titles: Iterable[str], title_ids: Iterable[str] = (), library: Iterable[str | Path] = (),
         limit: int = 40) -> list[Addon]:
    """The updates and DLC that belong to a game: files and folders next to the game's own file (and in an update / dlc folder there), and the
    library's files (`library` = their paths). One belongs when its name has all the words of one of `titles` or a `title_ids` id, and it
    says it is an update or DLC. Newest version first, updates before DLC."""
    titles, ids = [t for t in titles if t], [i for i in title_ids if i]
    game = Path(game_path) if game_path else None
    cands: list[tuple[Path, str]] = []  # (path, name of the folder it was found in)
    if game is not None and game.parent.is_dir():
        for e in _entries(game.parent):
            if e.is_dir(follow_symlinks=False) and e.name.lower() in (_UPDATE_DIRS | _DLC_DIRS):
                cands += [(Path(x.path), e.name) for x in _entries(Path(e.path))]
            else:
                cands.append((Path(e.path), ""))
    cands += [(Path(p), Path(p).parent.name) for p in library]
    out: dict[str, Addon] = {}
    for path, parent in cands:
        if (game is not None and path == game) or path.suffix.lower() in _JUNK_EXT:
            continue
        ok, id_kind = _belongs(path.name, titles, ids)  # (the name first: a library can be thousands of paths, maybe on a network drive)
        kind = classify(path.name, parent) or id_kind
        if not ok or not kind:
            continue
        try:
            is_dir = path.is_dir()
            if not is_dir and not path.is_file():
                continue
        except OSError:
            continue
        key = os.path.normcase(str(path))
        if key not in out:
            out[key] = _addon(path, kind, is_dir)
    rows = sorted(out.values(), key=lambda a: (a.kind != UPDATE, [-n for n in _ints(a.version)] or [0], a.name.lower()))
    return rows[:limit]


# ---- where they go ---------------------------------------------------------------------------------------------------
def game_root(folder: str | Path, depth: int = 3) -> Path | None:
    """The folder of an extracted game inside a recomp's folder: the shallowest one holding default.xex, default.xbe, PARAM.SFO or EBOOT.BIN."""
    root = Path(folder)
    level = [root]
    for _ in range(depth + 1):
        nxt: list[Path] = []
        for d in level:
            for e in _entries(d):
                try:
                    if e.is_file() and e.name.lower() in GAME_MARKERS:
                        return d
                    if e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
                        nxt.append(Path(e.path))
                except OSError:
                    continue
        level = nxt
    return None


def drop_folder(folder: str | Path, held: Iterable[tuple[str, int]], mode: str) -> Path | None:
    """The folder an add-on goes in, or None while the game isn't in the recomp's folder yet. `held` = recompstate.in_folder(folder).
    merge: the extracted game's own folder. beside: the folder the game's file is in (for an extracted game, the folder holding it)."""
    base = Path(folder)
    held = list(held)
    if not held:
        return None
    root = game_root(base)
    if mode == "merge":
        return root
    if root is not None:
        return root.parent if root != base else base
    rel = max(held, key=lambda h: h[1])[0]  # the biggest file is the game
    return (base / rel).parent


@dataclass(frozen=True, slots=True)
class Plan:
    addon: Addon
    mode: str  # "beside" | "merge"
    dest: Path  # the folder it lands in
    how: str  # "file" (one file) | "tree" (a folder as it is) | "unzip" (a zip laid over the game)

    @property
    def label(self) -> str:
        what = "update" if self.addon.kind == UPDATE else "DLC"
        return f"Adding the {what}" if self.mode == "beside" else f"Merging the {what} into the game"


def plan(addon: Addon, mode: str, dest: Path) -> Plan:
    if mode not in ("beside", "merge"):
        raise CopyError(f"Unknown way to add it: {mode}")
    if not addon.path.exists():
        raise CopyError(f"{addon.name} is not there any more.")
    dest = Path(dest)
    if mode == "merge" and not dest.is_dir():
        raise CopyError("Merging needs the game as a folder of extracted files in the project's folder. Make a copy of the game that way first.")
    if addon.is_dir:
        return Plan(addon, mode, dest, "tree")
    if mode == "merge" and addon.path.suffix.lower() == ".zip":
        return Plan(addon, mode, dest, "unzip")
    return Plan(addon, mode, dest, "file")


def _tree_files(src: Path) -> list[Path]:
    out: list[Path] = []
    for cur, dirs, files in os.walk(src, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(cur) / d).is_symlink()]
        out += [Path(cur) / f for f in files if not (Path(cur) / f).is_symlink()]
    return sorted(out)


def conflicts(p: Plan) -> list[str]:
    """What the add-on would replace in the folder. beside: the one name that is already there (and is never replaced). merge: each file."""
    if p.mode == "beside":
        return [p.addon.name] if (p.dest / p.addon.name).exists() else []
    if p.how == "tree":
        names = [str(f.relative_to(p.addon.path)) for f in _tree_files(p.addon.path)]
    elif p.how == "unzip":
        try:
            with zipfile.ZipFile(p.addon.path) as zf:
                names = [i.filename for i in zf.infolist() if not i.is_dir()]
        except (OSError, zipfile.BadZipFile) as exc:
            raise CopyError(f"{p.addon.name} could not be read as a zip: {exc}") from exc
    else:
        names = [p.addon.name]
    return sorted(n for n in names if (p.dest / n).exists())


def _stage_tree(src: Path, into: Path, stop: threading.Event | None, progress: Callable[[float], None]) -> None:
    for cur, dirs, _files in os.walk(src, followlinks=False):  # (folders first, so an empty one arrives too)
        dirs[:] = [d for d in dirs if not (Path(cur) / d).is_symlink()]
        for d in dirs:
            (into / (Path(cur) / d).relative_to(src)).mkdir(parents=True, exist_ok=True)
    files = _tree_files(src)
    total = max(1, sum(f.stat().st_size for f in files))
    done = 0
    for f in files:
        out = into / f.relative_to(src)
        out.parent.mkdir(parents=True, exist_ok=True)
        base = done
        _copy_file(f, out, stop, lambda frac, f=f, base=base: progress((base + frac * f.stat().st_size) / total))
        done += f.stat().st_size


def _inside(root: Path, rel: str) -> Path:
    target = (root / rel).resolve()
    if not target.is_relative_to(root.resolve()):
        raise CopyError("A path in the update points outside the game's folder, so nothing was added.")
    return target


def run(p: Plan, stop: threading.Event | None = None, progress: Callable[[float], None] = lambda _f: None,
        overwrite: bool = False) -> Path:
    """Add it. Staged in a hidden folder first, so a failed or stopped run leaves the game's folder as it was. 'beside' never replaces
    anything. 'merge' replaces files of the same name only when `overwrite` is True (see `conflicts`). Returns the folder it went into, or
    for a file beside the game the file."""
    clash = conflicts(p)
    if p.mode == "beside" and clash:
        raise CopyError(f"{clash[0]} is already there, so nothing was added. Move or rename it first.")
    if clash and not overwrite:
        raise CopyError(f"{len(clash)} file{'s are' if len(clash) != 1 else ' is'} already there ({clash[0]}...). Agree to replace them, or nothing is added.")
    p.dest.mkdir(parents=True, exist_ok=True)
    tmp = _fresh_tmp(p.dest)
    try:
        stage = tmp / "stage"
        stage.mkdir()
        if p.how == "tree":
            into = stage if p.mode == "merge" else stage / p.addon.name
            into.mkdir(exist_ok=True)  # (a folder with nothing in it still arrives)
            _stage_tree(p.addon.path, into, stop, progress)
        elif p.how == "unzip":
            with zipfile.ZipFile(p.addon.path) as zf:
                _safe_extract(zf, stage)
        else:
            _copy_file(p.addon.path, stage / p.addon.name, stop, progress)
        if p.mode == "beside":
            made = p.dest / p.addon.name
            if made.exists():
                raise CopyError(f"{made.name} is already there, so nothing was added. Move or rename it first.")
            (stage / p.addon.name).replace(made)
            progress(1.0)
            return made
        for f in _tree_files(stage):  # merge: every file moves into place now that all of it is staged (a Stop no longer applies: half a merge is worse)
            target = _inside(p.dest, str(f.relative_to(stage)))
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(f, target)
        progress(1.0)
        return p.dest
    except zipfile.BadZipFile as exc:
        raise CopyError(f"{p.addon.name} could not be read as a zip: {exc}") from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


__all__ = ["Addon", "Plan", "UPDATE", "DLC", "classify", "version_of", "meets", "find", "game_root", "drop_folder", "plan", "conflicts", "run"]
