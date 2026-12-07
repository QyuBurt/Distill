"""Is this game's file a known good dump? Checked against the DATs in the player's DAT folder. No Qt.

    GOOD         its hash is a DAT entry (and, for a game of several files, all of them are there)
    INCOMPLETE   it is a dump the DAT knows, but files of the same game are missing (a track of a cue sheet, a second file)
    BAD          the DAT has a game of that name, but this file's contents are not it (a bad dump, a patch, a hack, a trim)
    UNKNOWN      in no DAT at all
    None         can't be said: no DAT for the console, or a format no DAT hashes (CHD, RVZ, CSO, PBP, WBFS ... are compressed or converted)

    check_game(path, system, dats, stop)   -> Result | None
    check_library(store, games, folder, stop, note, force)   hash what is out of date and keep the answers in the store

Hashes are of the file itself; a zip with one file in it is hashed by what is inside. Headers that a DAT leaves out are tried both ways: the
16 bytes of a NES / Lynx / 7800 header, a 512-byte SNES copier header, and an N64 ROM in the other byte orders (a DAT lists .z64). A cue or gdi
sheet is checked by its track files (the DAT's own .cue hash is not asked: sheets differ from tool to tool).
"""
from __future__ import annotations

import hashlib
import re
import threading
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import datlibrary as dl
from .cuebin import CueError, parse_cue
from .datverify import DatGame, DatRom, Hashes

GOOD, INCOMPLETE, BAD, UNKNOWN = "good", "incomplete", "bad", "unknown"
LABELS = {GOOD: "Good dump", INCOMPLETE: "Incomplete", BAD: "Doesn't match", UNKNOWN: "Not in the DAT"}
SHOWN = (GOOD, INCOMPLETE, BAD)  # the ones that get a badge: 'not in the DAT' is the normal state of a hack or a homebrew game

NOT_CHECKABLE = frozenset({".m3u", ".chd", ".rvz", ".wia", ".gcz", ".cso", ".zso", ".pbp", ".wbfs", ".ciso", ".nsz", ".xcz", ".nup", ".wux", ".wua",
                           ".7z", ".rar", ".pkg", ".vpk"})  # compressed or rebuilt: the bytes a DAT hashed are gone
SHEETS = frozenset({".cue", ".gdi"})
_SHEET_ROM = (".cue", ".gdi", ".m3u")  # DAT entries for the sheet itself
_HEADERS = {"NES": (16, b"NES\x1a"), "Atari Lynx": (64, b"LYNX"), "Atari 7800": (128, b"\x01ATARI7800")}
_GDI_TRACK = re.compile(r'^\s*\d+\s+\d+\s+\d+\s+\d+\s+(?:"([^"]+)"|(\S+))\s+\d+')  # track, lba, type, sector size, file name, offset
_SNES_HEADER = 512
_CHUNK = 4 << 20


@dataclass(slots=True)
class Result:
    status: str
    dat: str = ""  # the DAT it was checked against
    dat_game: str = ""  # the game the DAT calls it
    canonical: str = ""  # the file name the DAT gives it (only for a single file that matched; '' otherwise)
    note: str = ""  # a sentence for the game page ('2 of 3 tracks are missing')


LEVEL = {GOOD: "ok", INCOMPLETE: "warn", BAD: "bad"}  # the colour of a badge or a line ('' for the rest)


def describe(row: tuple | None) -> tuple[str, str]:
    """(the sentence for a game's page, its level 'ok' / 'warn' / 'bad' or '') from a GameStore.dump_statuses() row. ('', '') when nothing is known."""
    if not row or not row[0]:
        return "", ""
    status, dat, dat_game, _canonical, _sig, note = row[:6]
    where = f"{dat_game} in {dat}" if dat_game and dat else dat_game or dat
    if status == GOOD:
        return f"Good dump: it is {where}.", "ok"
    if status == INCOMPLETE:
        return f"Incomplete: {note or 'files of this game are missing'} ({where}).", "warn"
    if status == BAD:
        return f"Doesn't match {where}. {note}".strip(), "bad"
    return "Not in the DAT: no entry matches this file (a hack, a homebrew game or an unlisted dump).", ""


# ---- hashing -----------------------------------------------------------------------------------------------------
def _digest() -> tuple:
    return hashlib.md5(), hashlib.sha1(), 0, 0


def _finish(md5, sha1, crc: int, size: int) -> Hashes:
    return Hashes(size, f"{crc & 0xFFFFFFFF:08x}", md5.hexdigest(), sha1.hexdigest())


def _n64_order(first: bytes) -> str:
    return {b"\x80\x37\x12\x40": "z64", b"\x37\x80\x40\x12": "v64", b"\x40\x12\x37\x80": "n64"}.get(first[:4], "")


def _swap(chunk: bytes, order: str) -> bytes:
    """An N64 ROM in the order the DAT lists (z64): v64 has every pair of bytes swapped, n64 every four bytes reversed."""
    b = bytearray(chunk)
    if order == "v64" and len(chunk) % 2 == 0:
        b[0::2], b[1::2] = chunk[1::2], chunk[0::2]
    elif order == "n64" and len(chunk) % 4 == 0:
        b[0::4], b[1::4], b[2::4], b[3::4] = chunk[3::4], chunk[2::4], chunk[1::4], chunk[0::4]
    return bytes(b)


def hash_variants(path: Path, system: str, stop: threading.Event) -> list[Hashes] | None:
    """The hashes this file could be listed under: as it is, and (for a system whose DATs leave it out) without the header or byte-swapped to
    the order the DAT lists. None when it can't be read or the check was stopped."""
    try:
        if path.suffix.lower() == ".zip" and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                inner = [i for i in z.infolist() if not i.is_dir()]
                if len(inner) != 1:
                    return None
                with z.open(inner[0]) as f:
                    return _hash_stream(f, system, stop)
        with path.open("rb") as f:
            return _hash_stream(f, system, stop)
    except (OSError, zipfile.BadZipFile):
        return None


def _hash_stream(f, system: str, stop: threading.Event) -> list[Hashes] | None:
    first = f.read(_CHUNK)
    if not first:
        return [_finish(*_digest())]
    whole, strip, swapped = _digest(), None, None
    skip = 0
    if system in _HEADERS and first.startswith(_HEADERS[system][1]):
        skip = _HEADERS[system][0]
    # (the size of a SNES file with a copier header is a whole number of 1024 + 512, which the first chunk alone can't tell: counted below)
    order = _n64_order(first) if system == "Nintendo 64" else ""
    if skip:
        strip = _digest()
    if order and order != "z64":
        swapped = _digest()
    snes_strip = _digest() if system == "SNES" else None
    total = 0
    chunk, offset = first, 0
    while chunk:
        if stop.is_set():
            return None
        whole = _feed(whole, chunk)
        if strip is not None:
            part = chunk[max(0, skip - offset):] if offset < skip else chunk
            strip = _feed(strip, part)
        if swapped is not None:
            swapped = _feed(swapped, _swap(chunk, order))
        if snes_strip is not None:
            part = chunk[max(0, _SNES_HEADER - offset):] if offset < _SNES_HEADER else chunk
            snes_strip = _feed(snes_strip, part)
        total += len(chunk)
        offset += len(chunk)
        chunk = f.read(_CHUNK)
    out = [_finish(*whole)]
    if strip is not None:
        out.append(_finish(*strip))
    if swapped is not None:
        out.append(_finish(*swapped))
    if snes_strip is not None and total % 1024 == _SNES_HEADER:  # only a file that is 512 over a whole number of KB has a copier header
        out.append(_finish(*snes_strip))
    return out


def _feed(state: tuple, chunk: bytes) -> tuple:
    md5, sha1, crc, size = state
    md5.update(chunk)
    sha1.update(chunk)
    return md5, sha1, zlib.crc32(chunk, crc), size + len(chunk)


def _match(variants: Iterable[Hashes], dats: list[dl.Loaded]) -> tuple[dl.Loaded, DatGame, DatRom] | None:
    for h in variants:
        for d in dats:
            hit = d.index.get("sha1:" + h.sha1) or d.index.get("md5:" + h.md5) or d.index.get(f"crc:{h.crc}:{h.size}")
            if hit:
                return d, hit[0], hit[1]
    return None


def _data_roms(game: DatGame) -> list[DatRom]:
    return [r for r in game.roms if not r.name.lower().endswith(_SHEET_ROM)]


def _canonical(path: Path, game: DatGame, rom: DatRom) -> str:
    """The DAT's name for the file; a one-file game inside a .zip names the .zip after the game."""
    if path.suffix.lower() == ".zip" and not rom.name.lower().endswith(".zip"):
        return game.name + ".zip"
    return rom.name


# ---- one game ----------------------------------------------------------------------------------------------------
def sheet_files(sheet: Path) -> list[Path]:
    """The files a cue or gdi sheet names, in order (whether or not they are there)."""
    try:
        if sheet.suffix.lower() == ".gdi":
            names = [m[1] or m[2] for line in sheet.read_text(encoding="utf-8-sig", errors="replace").splitlines()[1:]
                     if (m := _GDI_TRACK.match(line))]
            return [sheet.parent / n for n in dict.fromkeys(names)]
        return [sheet.parent / n for n in dict.fromkeys(t.file for t in parse_cue(sheet))]
    except (OSError, CueError):
        return []


def check_game(path: Path, system: str, dats: list[dl.Loaded], stop: threading.Event) -> Result | None:
    """See the module's top. `dats` are the loaded DATs for the game's console."""
    suffix = path.suffix.lower()
    if not dats or suffix in NOT_CHECKABLE:
        return None
    if suffix in SHEETS:
        return _check_sheet(path, system, dats, stop)
    variants = hash_variants(path, system, stop)
    if variants is None:
        return None
    if hit := _match(variants, dats):
        d, game, rom = hit
        roms = _data_roms(game)
        if len(roms) > 1:
            others = [r for r in roms if r is not rom and not (path.parent / r.name).exists()]
            if others:
                return Result(INCOMPLETE, d.file.name, game.name, "", f"{len(others)} of its {len(roms)} files are missing: {others[0].name}" + ("..." if len(others) > 1 else ""))
        return Result(GOOD, d.file.name, game.name, _canonical(path, game, rom) if len(roms) <= 1 else "")
    for d in dats:  # not a known dump: is there a game of that name?
        if g := d.find_name(path.name):
            return Result(BAD, d.file.name, g.name, "", "Its contents are not the dump the DAT lists (a bad dump, a patch, a hack or a trimmed file).")
    return Result(UNKNOWN)


def _check_sheet(sheet: Path, system: str, dats: list[dl.Loaded], stop: threading.Event) -> Result | None:
    files = sheet_files(sheet)
    if not files:
        return None
    present = [f for f in files if f.is_file()]
    matched: list[tuple[dl.Loaded, DatGame, DatRom]] = []
    mismatched = 0
    for f in present:
        variants = hash_variants(f, system, stop)
        if variants is None:
            if stop.is_set():
                return None
            continue
        if hit := _match(variants, dats):
            matched.append(hit)
        else:
            mismatched += 1
    if not matched:
        for d in dats:
            if g := d.find_name(sheet.name):
                if len(files) == 1 and len(_data_roms(g)) > 1:
                    return None  # one merged image of a game the DAT lists track by track: a good copy, but not one a hash can vouch for
                return Result(BAD if present else INCOMPLETE, d.file.name, g.name, "",
                              "None of its tracks are the dump the DAT lists." if present else "Its track files are missing.")
        return Result(UNKNOWN)
    d, game, _rom = matched[0]
    roms = _data_roms(game)
    found = {id(m[2]) for m in matched if m[1] is game}
    missing_files = len(files) - len(present)
    if mismatched:
        return Result(BAD, d.file.name, game.name, "", f"{mismatched} of its {len(files)} track files are not the dump the DAT lists.")
    if missing_files or len(found) < len(roms):
        gone = max(missing_files, len(roms) - len(found))
        return Result(INCOMPLETE, d.file.name, game.name, "", f"{gone} of its {len(roms)} track files are missing.")
    return Result(GOOD, d.file.name, game.name, "")


# ---- the whole library -------------------------------------------------------------------------------------------
def file_signature(path: Path) -> str:
    """Size and time of the file (and of a sheet's track files): the same while nothing about it has changed."""
    parts = []
    for p in [path] + (sheet_files(path) if path.suffix.lower() in SHEETS else []):
        try:
            st = p.stat()
            parts.append(f"{st.st_size}:{int(st.st_mtime)}")
        except OSError:
            parts.append("-")
    return "|".join(parts)


@dataclass(slots=True)
class Summary:
    checked: int = 0
    skipped: int = 0  # unchanged since the last check
    no_dat: int = 0
    uncheckable: int = 0
    stopped: bool = False
    counts: dict[str, int] = field(default_factory=lambda: {GOOD: 0, INCOMPLETE: 0, BAD: 0, UNKNOWN: 0})

    def text(self) -> str:
        c = self.counts
        bits = [f"{c[GOOD]} good"] + [f"{c[k]} {w}" for k, w in ((INCOMPLETE, "incomplete"), (BAD, "don't match"), (UNKNOWN, "not in the DAT")) if c[k]]
        left = f"{self.skipped} already checked, " if self.skipped else ""
        nodat = f" {self.no_dat} game{' has' if self.no_dat == 1 else 's have'} no DAT for {'its' if self.no_dat == 1 else 'their'} console." if self.no_dat else ""
        return left + ", ".join(bits) + ("; stopped early" if self.stopped else "") + "." + nodat


def check_library(store, games: Iterable, folder: str | Path | None, stop: threading.Event, note: Callable[[str], None] | None = None,
                  force: bool = False, saved: Callable[[list[str]], None] | None = None) -> Summary:
    """Check these games against the DATs in `folder` and keep the answers in `store` (a GameStore). A game whose file and whose DATs are
    unchanged since its last check is not hashed again (force=True hashes it anyway). `saved(ids)` is called after each batch is kept, so the
    page can show badges as they arrive."""
    out = Summary()
    files = dl.scan(folder)
    todo = [g for g in games if not getattr(g, "remote", False) and g.path]
    old = store.dump_statuses([g.id for g in todo])
    loaded: dict[str, list[dl.Loaded]] = {}
    sigs: dict[str, str] = {}
    batch: list[tuple] = []
    for n, g in enumerate(todo, 1):
        if stop.is_set():
            out.stopped = True
            break
        mine = dl.for_system(files, g.system)
        if not mine:
            out.no_dat += 1
            continue
        if g.system not in loaded:
            ok = []
            for f in mine:
                try:
                    ok.append(dl.load(f))
                except Exception:  # noqa: BLE001 - a DAT that can't be read is skipped, the others still count
                    continue
            loaded[g.system], sigs[g.system] = ok, dl.signature(mine)
        dats = loaded[g.system]
        path = Path(g.path)
        sig = f"{sigs[g.system]}|{file_signature(path)}"
        if not force and (prev := old.get(g.id)) is not None and prev[4] == sig:
            out.skipped += 1
            continue
        if note:
            note(f"Checking {n} of {len(todo)}: {path.name}")
        result = check_game(path, g.system, dats, stop)
        if result is None:
            if stop.is_set():
                out.stopped = True
                break
            out.uncheckable += 1
            batch.append((g.id, "", "", "", "", sig, ""))  # (remembered, so it isn't hashed again: nothing to say about it)
        else:
            out.checked += 1
            out.counts[result.status] += 1
            batch.append((g.id, result.status, result.dat, result.dat_game, result.canonical, sig, result.note))
        if len(batch) >= 20:
            _keep(store, batch, saved)
            batch = []
    _keep(store, batch, saved)
    return out


def _keep(store, batch: list[tuple], saved) -> None:
    if not batch:
        return
    store.set_dump_statuses(batch)
    if saved:
        saved([row[0] for row in batch])


__all__ = ["GOOD", "INCOMPLETE", "BAD", "UNKNOWN", "LABELS", "SHOWN", "Result", "Summary", "check_game", "check_library", "hash_variants",
           "sheet_files", "file_signature"]
