"""The player's DAT folder: which DAT files are there, which console each is for, and each one loaded once. No Qt.

A DAT (No-Intro, Redump, TOSEC; Logiqx XML or the older clrmamepro text) lists every known good dump of a console's games with their hashes.
The player points Distill at a folder of them (Settings); `dumpstatus` then says, per game, whether its file is one of those dumps.

    scan(folder)                 -> [DatFile]   every .dat / .xml under it (two levels), with the console read from its header name
    dat_system(name)             -> 'GameCube'  a DAT's header name ('Nintendo - GameCube (20240101-000000)') as a Distill console, or ''
    for_system(files, system)    -> [DatFile]   the ones for a console
    load(file)                   -> Loaded      parsed once, kept until the file changes
    signature(files)             -> str         changes when any of these files does (so an old check is known to be out of date)
"""
from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import artsources
from .datverify import Dat, DatGame, DatRom, load_dat

MAX_DEPTH = 2
_SUFFIX = re.compile(r"\s*(?:-\s*Datfile\b.*|\((?:[^()]*)\))+\s*$", re.IGNORECASE)  # '(20240101-1234)', '(Headered)', ' - Datfile (123) (2024-01-01)'
_NAME = re.compile(r"<name>\s*([^<]+?)\s*</name>", re.IGNORECASE)
_CMP_NAME = re.compile(r'clrmamepro\s*\(\s*name\s+(?:"([^"]*)"|(\S+))', re.IGNORECASE)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _systems() -> dict[str, str]:
    """No-Intro and Redump name their DATs 'Maker - Console', and libretro's thumbnail folders are named the same, so those give the
    console for each DAT. The aliases are the few that differ."""
    out: dict[str, str] = {}
    for system, console in artsources.CONSOLES.items():
        for folder in console.libretro:
            out.setdefault(_key(folder), system)
    out.update({_key("Nintendo - Nintendo 3DS (Decrypted)"): "Nintendo 3DS", _key("Nintendo - Wii U"): "",  # (Distill has no Wii U)
                _key("Sony - PlayStation 2 - BIOS Images"): "", _key("Sony - PlayStation - BIOS Images"): ""})
    return out


_SYSTEM_KEYS = _systems()


def dat_system(name: str) -> str:
    """The Distill console a DAT is for, from its header name or file name, or '' when it is not one Distill has (or is a BIOS list)."""
    name = (name or "").strip()
    if not name:
        return ""
    text = _SUFFIX.sub("", name).strip()
    return _SYSTEM_KEYS.get(_key(text)) or _SYSTEM_KEYS.get(_key(name)) or ""


@dataclass(frozen=True, slots=True)
class DatFile:
    path: Path
    name: str  # the header name, else the file's name
    system: str
    mtime: float
    size: int


def _header_name(path: Path) -> str:
    try:
        with path.open("rb") as f:
            head = f.read(16384).decode("utf-8", "replace")
    except OSError:
        return ""
    if m := _CMP_NAME.search(head):
        return (m[1] or m[2] or "").strip()
    if (m := re.search(r"<header>.*?</header>", head, re.IGNORECASE | re.DOTALL)) and (n := _NAME.search(m[0])):
        return n[1].strip()
    return ""


def scan(folder: str | Path | None) -> list[DatFile]:
    """The DAT files under a folder (itself and two levels down), sorted by name. Only the start of each file is read here."""
    if not folder:
        return []
    root = Path(folder)
    found: list[DatFile] = []
    try:
        if not root.is_dir():
            return []
        paths = [p for p in root.rglob("*") if p.suffix.lower() in (".dat", ".xml") and p.is_file() and len(p.relative_to(root).parts) <= MAX_DEPTH + 1]
    except OSError:
        return []
    for p in sorted(paths, key=lambda x: str(x).casefold()):
        try:
            st = p.stat()
        except OSError:
            continue
        name = _header_name(p) or p.stem
        system = dat_system(name) or dat_system(p.stem)
        found.append(DatFile(p, name, system, st.st_mtime, st.st_size))
    return found


def for_system(files: list[DatFile], system: str) -> list[DatFile]:
    return [f for f in files if f.system and f.system == system]


def signature(files: list[DatFile]) -> str:
    """A short text that is the same while these DATs are, and changes when one is added, replaced or removed."""
    h = hashlib.sha1()
    for f in sorted(files, key=lambda x: str(x.path)):
        h.update(f"{f.path}|{f.size}|{int(f.mtime)}\n".encode("utf-8", "replace"))
    return h.hexdigest()[:12]


def _norm(name: str) -> str:
    return re.sub(r"\.[a-z0-9]{1,5}$", "", name.casefold()).strip()


@dataclass(slots=True)
class Loaded:
    file: DatFile
    dat: Dat
    index: dict[str, tuple[DatGame, DatRom]]
    by_name: dict[str, DatGame] = field(default_factory=dict)  # normalised game / rom name -> game
    _titles: dict[str, list[DatGame]] | None = None

    def find_name(self, file_name: str) -> DatGame | None:
        return self.by_name.get(_norm(file_name))

    def titles(self) -> dict[str, list[DatGame]]:
        """The DAT's games by title with the region and revision tags left out ('Sonic The Hedgehog (USA)' and '(Europe)' under one key)."""
        if self._titles is None:
            idx: dict[str, list[DatGame]] = {}
            for g in self.dat.games:
                idx.setdefault(artsources.norm(g.name), []).append(g)
            self._titles = idx
        return self._titles


_LOADED: dict[str, tuple[float, int, Loaded]] = {}
_LOCK = threading.Lock()


def load(file: DatFile) -> Loaded:
    """The parsed DAT, with its hash index. Kept in memory until the file changes. Raises what load_dat raises for a file that can't be read."""
    key = str(file.path)
    with _LOCK:
        hit = _LOADED.get(key)
        if hit and hit[0] == file.mtime and hit[1] == file.size:
            return hit[2]
    dat = load_dat(file.path)
    by_name: dict[str, DatGame] = {}
    for g in dat.games:
        by_name.setdefault(_norm(g.name), g)
    for g in dat.games:
        for r in g.roms:
            by_name.setdefault(_norm(r.name), g)
    loaded = Loaded(file, dat, dat.index(), by_name)
    with _LOCK:
        _LOADED[key] = (file.mtime, file.size, loaded)
    return loaded


def forget() -> None:
    with _LOCK:
        _LOADED.clear()


__all__ = ["DatFile", "Loaded", "scan", "dat_system", "for_system", "load", "signature", "forget"]
