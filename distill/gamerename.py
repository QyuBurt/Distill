"""Renaming games' files to the name a DAT gives them, with Undo. No Qt.

    plan_exact(games, statuses)      -> Planned   files whose contents are a DAT entry (dump status 'good') but whose name is not the DAT's
    apply(proposals, store, ...)     -> Applied   rename them, and keep everything the player has done with each game
    undo_last(store, ...)            -> Undone    put the last batch back
    rekey_files(old_id, new_id)                   move what is kept under a game's id (pictures, manual, save backups)

A game's id comes from its path, so a renamed file would otherwise be a new, empty game: no favourite, no play time, no collections, no
pictures. `apply` therefore re-keys the store (GameStore.rekey), the files named by id, and the soundtrack choice, and moves the files that
are named after the ROM: patches and saves beside it, and RetroArch's .srm / save states wherever its settings put them (the caller says
which, `saves_for`). Nothing is overwritten: a name that is taken is skipped and said. Every batch is written to a journal for Undo.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import dumpstatus as ds
from .layout import CONFIG_DIR

JOURNAL = CONFIG_DIR / "rename_journal.json"  # tests point this at their own file
MAX_BATCHES = 5
EXACT, POSSIBLE = "exact", "possible"
_SIDECAR = re.compile(r"^\.(ips|ups|bps|cht|srm|sav|rtc|state\d*|state\.auto|ss\d|mcr|dsv|eep|fla|sra|mpk|bsv)$", re.IGNORECASE)
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    """A file name the file system takes: illegal characters become '_', no trailing dots or spaces."""
    return _ILLEGAL.sub("_", name).strip().rstrip(". ")


@dataclass(slots=True)
class Proposal:
    game_id: str
    path: Path
    new_name: str
    title: str = ""  # how the game is shown now
    dat_game: str = ""  # what the DAT calls it
    kind: str = EXACT  # EXACT: the contents are the DAT's dump. POSSIBLE: only the name is alike; the player decides
    note: str = ""

    @property
    def new_path(self) -> Path:
        return self.path.with_name(self.new_name)


@dataclass(slots=True)
class Planned:
    proposals: list[Proposal] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (title, why)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def plan_exact(games: Iterable, statuses: dict[str, tuple]) -> Planned:
    """Proposals for the games that are a good dump under another name. statuses = GameStore.dump_statuses(). A file that changed since it was
    checked is left alone, as is a name that is taken, and two files that would get one name (the same dump twice) are both left."""
    out = Planned()
    for g in games:
        st = statuses.get(g.id)
        if getattr(g, "remote", False) or not st or st[0] != ds.GOOD or not st[3]:
            continue
        path = Path(g.path)
        new = safe_name(st[3])
        if not new or new == path.name or not path.is_file():
            continue
        if st[4].partition("|")[2] != ds.file_signature(path):
            out.skipped.append((g.title, "the file changed since it was checked"))
            continue
        target = path.with_name(new)
        if target.exists() and not _same_file(path, target):
            out.skipped.append((g.title, f"a file named {new} is already there"))
            continue
        out.proposals.append(Proposal(g.id, path, new, g.title, st[2]))
    seen: dict[tuple[str, str], list[Proposal]] = {}
    for p in out.proposals:
        seen.setdefault((str(p.path.parent).casefold(), p.new_name.casefold()), []).append(p)
    for group in seen.values():
        if len(group) > 1:
            for p in group:
                out.proposals.remove(p)
                out.skipped.append((p.title, f"{len(group)} files are the same dump and would get one name ({p.new_name})"))
    return out


# ---- the files that belong to a game ------------------------------------------------------------------------------------
def rekey_files(old_id: str, new_id: str, art_dir: Path | None = None, media_dir: Path | None = None, backup_folder: Callable[[str], Path] | None = None) -> int:
    """Move what Distill keeps under a game's id to its new id: the poster (and its markers), the media files (back / disc / cart pictures,
    screenshots, the manual) and the save backups. Returns how many were moved. Nothing that already exists under the new id is replaced."""
    from . import gamemedia, recomps as rc, savebackup  # noqa: PLC0415 - these import the games module
    art = art_dir if art_dir is not None else rc.art_dir()
    media = media_dir if media_dir is not None else gamemedia._dir()
    folder = backup_folder or savebackup._folder
    moved = 0

    def move(src: Path, dst: Path) -> None:
        nonlocal moved
        try:
            if src.exists() and not dst.exists():
                src.rename(dst)
                moved += 1
        except OSError:
            pass  # a picture that can't be moved is looked for again; never a reason to stop

    for f in list(art.glob(glob_escape(old_id) + ".*")):
        move(f, f.with_name(new_id + f.name[len(old_id):]))
    for f in list(media.iterdir()) if media.is_dir() else []:
        for sep in (".", "_"):
            if f"_{old_id}{sep}" in f.name:
                move(f, f.with_name(f.name.replace(f"_{old_id}{sep}", f"_{new_id}{sep}", 1)))
                break
    move(folder(old_id), folder(new_id))
    if moved:
        rc.invalidate_art_index()  # (posters are found through a short-lived index of the folder)
    return moved


def glob_escape(text: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", text)


def _side_renames(path: Path, new_stem: str, extra: Iterable[Path]) -> list[tuple[Path, Path]]:
    """(old, new) for the patches and saves named after the ROM: beside it, and the extra ones the caller found elsewhere."""
    stem = path.stem
    found: dict[str, Path] = {}
    try:
        for f in path.parent.iterdir():
            if f != path and f.name.casefold().startswith(stem.casefold()) and _SIDECAR.match(f.name[len(stem):]) and f.is_file():
                found[str(f)] = f
    except OSError:
        pass
    for f in extra:
        if f.name.casefold().startswith(stem.casefold()) and f.is_file():
            found[str(f)] = f
    return [(f, f.with_name(new_stem + f.name[len(stem):])) for f in found.values()]


def _rename(src: Path, dst: Path) -> None:
    if dst.exists() and not _same_file(src, dst):
        raise FileExistsError(f"{dst.name} is already there")
    os.rename(src, dst)


@dataclass(slots=True)
class Applied:
    done: list[dict] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)  # (title, why)
    side_skipped: list[str] = field(default_factory=list)  # save / patch files that kept their old name, with why

    @property
    def count(self) -> int:
        return len(self.done)


def apply(proposals: Iterable[Proposal], store, saves_for: Callable[[Proposal], Iterable[Path]] | None = None, media=None,
          stop=None, on_step: Callable[[int, int, str], None] | None = None, art_dir: Path | None = None, media_dir: Path | None = None,
          backup_folder: Callable[[str], Path] | None = None) -> Applied:
    """Rename each proposal's file to its new name and move the game's data with it. A proposal that can't be done is left exactly as it was
    (what had been renamed for it is put back) and is listed in `failed`. `store` is a GameStore, `media` an optional MediaStore."""
    props = list(proposals)
    out = Applied()
    for n, p in enumerate(props, 1):
        if stop is not None and stop.is_set():
            break
        if on_step:
            on_step(n, len(props), p.path.name)
        new_path = p.new_path
        sides = _side_renames(p.path, Path(p.new_name).stem, saves_for(p) if saves_for else ())
        renamed: list[tuple[Path, Path]] = []  # (from, to) done so far, to put back if it goes wrong
        try:
            _rename(p.path, new_path)
            renamed.append((p.path, new_path))
            kept: list[tuple[Path, Path]] = []
            for src, dst in sides:
                try:
                    _rename(src, dst)
                    renamed.append((src, dst))
                    kept.append((src, dst))
                except OSError as exc:
                    out.side_skipped.append(f"{src.name}: {exc}")
            new_id = store.rekey(p.game_id, str(new_path))
        except Exception as exc:  # noqa: BLE001 - an OSError, or a GameError from the store: put the files back
            for src, dst in reversed(renamed):
                try:
                    os.rename(dst, src)
                except OSError:
                    pass
            out.failed.append((p.title or p.path.name, str(exc)))
            continue
        rekey_files(p.game_id, new_id, art_dir, media_dir, backup_folder)
        if media is not None:
            try:
                media.rekey_game(p.game_id, new_id)
            except Exception:  # noqa: BLE001 - a soundtrack choice that is lost is chosen again
                pass
        out.done.append({"old": str(p.path), "new": str(new_path), "old_id": p.game_id, "new_id": new_id,
                         "side": [[str(a), str(b)] for a, b in kept]})
    if out.done:
        _journal_add(out.done)
    return out


# ---- Undo --------------------------------------------------------------------------------------------------------
def _journal() -> list[list[dict]]:
    try:
        raw = json.loads(JOURNAL.read_text(encoding="utf-8"))
        return [b for b in raw.get("batches", []) if isinstance(b, list)] if isinstance(raw, dict) else []
    except (OSError, ValueError):
        return []


def _journal_write(batches: list[list[dict]]) -> None:
    try:
        tmp = JOURNAL.with_suffix(".tmp")
        tmp.write_text(json.dumps({"batches": batches[-MAX_BATCHES:]}, indent=1), encoding="utf-8")
        tmp.replace(JOURNAL)
    except OSError:
        pass  # Undo is a convenience: failing to keep it must not undo or stop the rename


def _journal_add(entries: list[dict]) -> None:
    _journal_write(_journal() + [entries])


def undo_count() -> int:
    """How many files the last batch renamed (0 when there is nothing to undo)."""
    batches = _journal()
    return len(batches[-1]) if batches else 0


@dataclass(slots=True)
class Undone:
    count: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)


def undo_last(store, media=None, art_dir: Path | None = None, media_dir: Path | None = None, backup_folder: Callable[[str], Path] | None = None) -> Undone:
    """Put the last batch of renames back, newest first. A file that is gone, or whose old name is taken again, stays as it is and is listed."""
    batches = _journal()
    out = Undone()
    if not batches:
        return out
    for e in reversed(batches.pop()):
        new, old = Path(e["new"]), Path(e["old"])
        try:
            if not new.exists():
                raise FileNotFoundError(f"{new.name} is not there any more")
            _rename(new, old)
        except OSError as exc:
            out.failed.append((new.name, str(exc)))
            continue
        for a, b in e.get("side", []):  # (a is the old name, b the new one)
            try:
                _rename(Path(b), Path(a))
            except OSError:
                pass
        try:
            store.rekey(e["new_id"], str(old))
        except Exception as exc:  # noqa: BLE001 - the game was removed from the library meanwhile: the file is back, that is what matters
            out.failed.append((old.name, f"the file is back but the library entry could not follow: {exc}"))
            continue
        rekey_files(e["new_id"], e["old_id"], art_dir, media_dir, backup_folder)
        if media is not None:
            try:
                media.rekey_game(e["new_id"], e["old_id"])
            except Exception:  # noqa: BLE001
                pass
        out.count += 1
    _journal_write(batches)
    return out


__all__ = ["Proposal", "Planned", "Applied", "Undone", "EXACT", "POSSIBLE", "safe_name", "plan_exact", "apply", "undo_last", "undo_count", "rekey_files"]
