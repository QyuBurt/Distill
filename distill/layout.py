"""Where Distill keeps what it writes, and the one-time move from the older, flat layout.

A fresh unzip holds Distill.exe and _internal/. Everything the program makes lives in ONE folder beside them:

    data/
      config/        settings, saved keys, rules, history, undo journals, your own catalog entries
      cache/         anything that can be fetched again: pictures, LaunchBox data, tracker lists
      logs/          crash and run logs
      music/         Resonance: its library database, kept covers, streamed audio, soundtrack settings
      tools/         the conversion tools Distill downloads
      recomps/       installed recomps and emulators, downloaded games, the games library database
      game_media/    screenshots, manuals and other media kept for games
      save_backups/  zipped save backups
      torrents/      a copy of each torrent's details, so a restored list can resume
      keys/          key files you put there yourself (prod.keys)
      Watch/         the drop folder

Older versions put every one of these loose beside the program. migrate() runs first thing at start-up, moves what is there
into the folders above and rewrites the paths other files kept to what it moved (a recomp's install folder, a tool's
location), so nothing is lost and nothing needs doing by hand. It only ever renames (or, for a small file that is locked,
copies): nothing is deleted, and a folder that cannot be moved right now (something inside it is running, or a virus scanner
has it open) stays where it is and is used from there until the next start.

The packaged builds (the folder build and the single .exe) are portable: everything stays in data/, never in %LOCALAPPDATA%. Older
versions could fall back there when data/ was not writable for a moment (a virus scanner busy with the files of an update); migrate()
brings what they left there home (adopt_strays), and home() is how a module picks its folder without ever leaving data/ again.

Modules import the folders they need BY NAME (`from .layout import CONFIG_DIR`) and build their paths at module level, so the
test run can point every one of them at a throw-away folder (see tests/__init__.py).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .constants import APP_DIR, APP_NAME

DATA_NAME = "data"
DATA_DIR = APP_DIR / DATA_NAME
CONFIG_DIR = DATA_DIR / "config"
CACHE_DIR = DATA_DIR / "cache"
LOGS_DIR = DATA_DIR / "logs"
MUSIC_DIR = DATA_DIR / "music"
TOOLS_DIR = DATA_DIR / "tools"
RECOMPS_DIR = DATA_DIR / "recomps"
GAME_MEDIA_DIR = DATA_DIR / "game_media"
SAVE_BACKUPS_DIR = DATA_DIR / "save_backups"
TORRENTS_DIR = DATA_DIR / "torrents"
KEYS_DIR = DATA_DIR / "keys"
WATCH_DIR = DATA_DIR / "Watch"

PORTABLE = bool(getattr(sys, "frozen", False))  # a packaged build keeps everything in data/; a source checkout may use the per-user folders
STRAY_NAMES = (("tools", "tools"), ("recomps", "recomps"))  # what older versions put under %LOCALAPPDATA%\Distill when data/ was busy
PROBE_TRIES, PROBE_WAIT = 12, 0.25  # a folder is asked for about three seconds before it counts as one that can't be written to
STRAY_COPY_MAX = 4 << 30  # across drives a stray folder is copied, not renamed: anything bigger stays where it is (and is still used from there)
_DB_SIDES = ("-wal", "-shm", "-journal")
_NO_REL = "\x00"  # a moved stray has no "./name" form for _rewrite_references to look for

# The folders that are always made at start-up. Writers of small files (settings, logs, journals) do not make their own parent.
STANDARD_DIRS = ("CONFIG_DIR", "CACHE_DIR", "LOGS_DIR", "MUSIC_DIR")

# (name beside the program in older versions, where it lives now, relative to data/)
FOLDER_MOVES: tuple[tuple[str, str], ...] = (
    ("tools", "tools"),
    ("recomps", "recomps"),
    ("game_media", "game_media"),
    ("save_backups", "save_backups"),
    ("distill_torrents", "torrents"),
    ("keys", "keys"),
    ("Watch", "Watch"),
    ("icon_cache", "cache/icons"),
    ("lb_cache", "cache/launchbox"),
    ("youtube_audio", "music/youtube_audio"),
    ("distill_covers", "music/distill_covers"),  # the media database's sibling folders: MediaStore finds them next to the database
    ("distill_audio_cache", "music/distill_audio_cache"),
    ("pkg_logs", "logs/pkg_logs"),
)

# Folders that hold the person's own things: if one cannot be moved, the program keeps using it where it is (name -> constant).
_DEFERRABLE = {"tools": "TOOLS_DIR", "recomps": "RECOMPS_DIR", "game_media": "GAME_MEDIA_DIR", "save_backups": "SAVE_BACKUPS_DIR",
               "distill_torrents": "TORRENTS_DIR", "keys": "KEYS_DIR", "Watch": "WATCH_DIR"}

# (old file name, where it lives now, relative to data/). A database brings its -wal and -shm files along.
_DB_SIDE = ("", "-wal", "-shm")
FILE_MOVES: tuple[tuple[str, str], ...] = (
    *((f"distill_{n}.json", f"config/distill_{n}.json") for n in (
        "settings", "keys", "apikeys", "logins", "rules", "ytdlp", "torrent_settings", "download_session", "search_history",
        "artsources", "emulators_catalog", "forks", "recomps_catalog", "aquarium")),
    ("distill_archive_passwords.txt", "config/distill_archive_passwords.txt"),
    ("rename_journal.json", "config/rename_journal.json"),
    ("ps3_names.json", "cache/ps3_names.json"),
    ("distill_trackers.txt", "cache/distill_trackers.txt"),
    ("lb_Metadata.zip", "cache/lb_Metadata.zip"),
    *((f"lb_meta.db{s}", f"cache/lb_meta.db{s}") for s in _DB_SIDE),
    ("distill_crash.txt", "logs/distill_crash.txt"),
    ("distill_organise_log.txt", "logs/distill_organise_log.txt"),
    ("distill_motion.txt", "logs/distill_motion.txt"),
    ("distill_torbox_debug.json", "logs/distill_torbox_debug.json"),
    ("theme_timing.txt", "logs/theme_timing.txt"),
    *((f"distill_media.db{s}", f"music/distill_media.db{s}") for s in _DB_SIDE),
    ("distill_soundtrack_cache.json", "music/distill_soundtrack_cache.json"),
    ("distill_soundtracks.json", "music/distill_soundtracks.json"),
    ("distill_soundtrack_saves.json", "music/distill_soundtrack_saves.json"),
)
# Anything else called distill_*.json / distill_*.txt (an undo journal, or a file a later version adds) is a setting.
_LEFTOVER_PATTERNS = ("distill_*.json", "distill_*.txt")

# Files that can hold a path into a folder that moved: whole-file JSON, and the text columns of these databases.
_JSON_FOLDERS = ("config", "recomps", "music")
_JSON_MAX_BYTES = 32 << 20
_SQL_TARGETS = {
    "recomps/games.db": {"games": ("path", "folder", "root"), "settings": ("value",)},
    "music/distill_media.db": {"audio_cache": ("file",), "meta": ("value",)},
}
_DB_BACKUP_MAX_BYTES = 1 << 30
_PENDING = ".layout-pending.json"
_LOCK = ".migrating"


# ---- what a run did --------------------------------------------------------------------------------------------------
@dataclass
class Report:
    moved: list[tuple[Path, Path]] = field(default_factory=list)
    copied: list[tuple[Path, Path]] = field(default_factory=list)  # a locked small file: copied, original left in place
    deferred: list[str] = field(default_factory=list)  # folders that could not be moved this time
    left: list[str] = field(default_factory=list)  # both the old and the new place exist: nothing was touched
    rewritten: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def did_anything(self) -> bool:
        return bool(self.moved or self.copied or self.deferred or self.left or self.rewritten or self.errors)

    def lines(self) -> list[str]:
        out = [f"moved {a} -> {b}" for a, b in self.moved]
        out += [f"copied (original is locked) {a} -> {b}" for a, b in self.copied]
        out += [f"could not move {n} yet; it is used where it is until the next start" for n in self.deferred]
        out += [f"left {n}: it exists in both places" for n in self.left]
        out += [f"updated paths in {n}" for n in self.rewritten]
        out += [f"problem: {e}" for e in self.errors]
        return out


# ---- choosing a folder that is never somewhere else by surprise ------------------------------------------------------
def can_write(folder: Path, tries: int | None = None, wait: float | None = None) -> bool:
    """Can a file be made in `folder`? Asked again for a few seconds: on the first start after an update a virus scanner is still going
    through the new files and can hold the folder, or the test file, for a moment. Only the write decides. A test file that can't be
    removed straight away (the scanner has it open) still proves the folder can be written to, and each test file has a name of its own, so
    two copies of Distill starting together (the window and a Sunshine launch) can't take each other's away."""
    tries = PROBE_TRIES if tries is None else tries
    wait = PROBE_WAIT if wait is None else wait
    for attempt in range(max(1, tries)):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".write_test-", dir=folder)
        except OSError:
            if attempt + 1 < tries:
                time.sleep(wait)
            continue
        with contextlib.suppress(OSError):
            os.close(fd)
            os.unlink(name)
        return True
    return False


def fallback_bases(name: str) -> list[Path]:
    """Where a source checkout may keep `name` when data/ can't be written to. None for a packaged build: it is portable."""
    if PORTABLE:
        return []
    out = []
    if local := os.environ.get("LOCALAPPDATA"):
        out.append(Path(local) / APP_NAME / name)
    out.append(Path.home() / ".local" / "share" / APP_NAME / name)
    return out


def home(primary: Path, fallbacks: list[Path], holds, temp_name: str, rank=None) -> Path:
    """The folder to use: the first that already `holds` what the player has (even when it can't be written to right now: never an empty
    one elsewhere, which looks like everything was forgotten or has to be downloaded again), else the first that can be written to.
    A packaged build has no fallbacks, so it always answers `primary`. `rank` orders the folders that hold something (stable sort)."""
    homes = [primary, *fallbacks]
    kept = [h for h in homes if holds(h)]
    if rank is not None:
        kept.sort(key=rank)
    if kept:
        return next((h for h in kept if can_write(h)), kept[0])
    if not fallbacks:
        can_write(primary)  # made if it can be; when it can't, the start-up warning has said why
        return primary
    for i, target in enumerate(homes):
        if can_write(target, None if i == 0 else 1):
            return target
    temp = Path(tempfile.gettempdir()) / temp_name
    temp.mkdir(parents=True, exist_ok=True)
    return temp


def has_files(folder: Path) -> bool:
    """Is there anything (a downloaded tool, say) in `folder`, a test file aside?"""
    with contextlib.suppress(OSError):
        return any(not p.name.startswith(".write_test") for p in folder.iterdir())
    return False


# ---- bringing home what older versions left in %LOCALAPPDATA% --------------------------------------------------------
def stray_bases() -> list[tuple[Path, str]]:
    """(folder an older version may have used outside data/, where it belongs relative to data/), for a packaged build on Windows."""
    local = os.environ.get("LOCALAPPDATA")
    if not (PORTABLE and local):
        return []
    return [(Path(local) / APP_NAME / old, new) for old, new in STRAY_NAMES]


def _side_of(name: str) -> str:
    """'games.db-wal' -> 'games.db': a database's side files go wherever the database goes, never on their own."""
    return next((name[: -len(s)] for s in _DB_SIDES if name.endswith(s)), "")


def _tree_size(path: Path, limit: int) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(dirpath, f))
            if total > limit:
                return total
    return total


def _move_home(src: Path, dst: Path) -> bool:
    """Rename; across drives, copy and remove (folders up to STRAY_COPY_MAX)."""
    if _rename(src, dst):
        return True
    try:
        if src.is_dir():
            if _tree_size(src, STRAY_COPY_MAX) > STRAY_COPY_MAX:
                return False
            shutil.copytree(src, dst, symlinks=True)
            shutil.rmtree(src, ignore_errors=True)
        else:
            shutil.copy2(src, dst)
            src.unlink()
        return True
    except OSError:
        with contextlib.suppress(OSError):
            shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
        return False


def _merge_home(src: Path, dst: Path, rules: list, report: "Report", skip: frozenset = frozenset()) -> None:
    """Move what is in `src` into `dst`, item by item. Something already in `dst` wins and the stray copy is left alone (a database
    together with its -wal and -shm files: a side file must never be joined to another database)."""
    try:
        children = sorted(src.iterdir())
    except OSError:
        return
    names = {c.name for c in children}
    clash = {c.name for c in children if (dst / c.name).exists() and not (c.is_dir() and (dst / c.name).is_dir())}
    clash |= {n for n in names if _side_of(n) in clash}
    clash |= {c.name for c in children if (base := _side_of(c.name)) and base in names and (dst / base).exists()}
    for child in children:
        if child.name.startswith(".write_test") or child.name in skip:
            with contextlib.suppress(OSError):
                if child.name.startswith(".write_test"):
                    child.unlink()
            continue
        target = dst / child.name
        if child.name in clash:
            report.left.append(f"{child} (data has its own)")
            continue
        if child.is_dir() and target.is_dir():
            _merge_home(child, target, rules, report)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if _move_home(child, target):
            report.moved.append((child, target))
            rules.append((str(child), str(target), _NO_REL, _NO_REL))
        else:
            report.deferred.append(str(child))


def _prune(folder: Path) -> None:
    """Remove `folder` and the folders under it that are empty now."""
    if not folder.is_dir():
        return
    for dirpath, _dirs, _files in os.walk(folder, topdown=False):
        with contextlib.suppress(OSError):
            os.rmdir(dirpath)


def adopt_strays(data: Path, rules: list, report: "Report", strays: list[tuple[Path, str]] | None = None) -> None:
    """Bring what an older version kept under %LOCALAPPDATA%\\Distill into data/ (tools, recomps and emulators, the games library), so
    the portable build uses one folder and nothing is downloaded again. Paths saved to it are rewritten like any other move."""
    parents = set()
    for old, new_rel in stray_bases() if strays is None else strays:
        if not old.is_dir():
            continue
        dest = data / Path(*new_rel.split("/"))
        dest.mkdir(parents=True, exist_ok=True)
        _merge_home(old, dest, rules, report)
        _prune(old)
        parents.add(old.parent)
    for parent in parents:  # %LOCALAPPDATA%\\Distill itself, once nothing is left in it
        if parent.name == APP_NAME:
            with contextlib.suppress(OSError):
                parent.rmdir()


# ---- the public entry points -----------------------------------------------------------------------------------------
def ensure_dirs() -> None:
    """Make the folders small-file writers expect to find. Cheap, and safe to call any number of times."""
    for name in ("DATA_DIR", *STANDARD_DIRS):
        with contextlib.suppress(OSError):
            globals()[name].mkdir(parents=True, exist_ok=True)


def migrate(app_dir: Path | None = None, strays: list[tuple[Path, str]] | None = None) -> Report:
    """Move an older, flat layout into data/ (see the module docstring). Never raises: the program must start whatever happens
    here. With no argument it works on the real app folder (and makes the standard folders); tests pass a folder of their own."""
    real = app_dir is None
    base = Path(APP_DIR if real else app_dir)
    data = base / DATA_NAME
    report = Report()
    try:
        data.mkdir(parents=True, exist_ok=True)
        with _locked(data) as got:
            if got:
                _run(base, data, report, rebind=real, strays=strays if strays is not None else (stray_bases() if real else []))
    except Exception as exc:  # (a read-only folder, an odd file where a folder should be ...)
        report.errors.append(f"{type(exc).__name__}: {exc}")
    if real:
        ensure_dirs()
    if report.did_anything:
        _log(data, report)
    return report


def modernise(value: str) -> str:
    """'./tools/x/y.exe' as an older version saved it -> './data/tools/x/y.exe'. Anything else comes back unchanged."""
    for old, new in FOLDER_MOVES:
        m = re.match(rf"(\.[\\/]){re.escape(old)}(?=[\\/]|$)", value, re.IGNORECASE)
        if m:
            sep = "\\" if "\\" in m[1] else "/"
            return sep.join((".", DATA_NAME, *new.split("/"))) + value[m.end():]
    return value


# ---- the move --------------------------------------------------------------------------------------------------------
def _run(base: Path, data: Path, report: Report, rebind: bool, strays: list[tuple[Path, str]] = ()) -> None:
    pending = _read_pending(data)
    rules: list[tuple[str, str, str, str]] = [tuple(r) for r in pending]  # (old abs, new abs, old rel, new rel)

    for old_name, new_rel in FOLDER_MOVES:
        old, new = base / old_name, data / Path(*new_rel.split("/"))
        if not (old.exists() or old.is_symlink()):
            continue
        if new.exists():
            report.left.append(old_name)
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        if _rename(old, new):
            report.moved.append((old, new))
            rules.append((str(old), str(new), old_name, new_rel))
        else:
            report.deferred.append(old_name)
            if rebind and old_name in _DEFERRABLE:
                globals()[_DEFERRABLE[old_name]] = old  # keep working from where it is; the next start tries again

    for old_name, new_rel in _file_moves(base):
        old, new = base / old_name, data / Path(*new_rel.split("/"))
        if not old.is_file():
            continue
        if new.exists():
            report.left.append(old_name)
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        if _rename(old, new):
            report.moved.append((old, new))
        elif _copy(old, new):  # small and locked (a scanner has it): a copy is as good, and the original can go next time
            report.copied.append((old, new))
        else:
            report.errors.append(f"could not move {old_name}")

    if strays:
        adopt_strays(data, rules, report, list(strays))

    if not rules:
        return
    _write_pending(data, rules)  # so a run that stops half-way finishes the job next time
    if _rewrite_references(data, rules, report):
        with contextlib.suppress(OSError):
            (data / _PENDING).unlink()


def _file_moves(base: Path):
    seen = set()
    for old_name, new_rel in FILE_MOVES:
        seen.add(old_name)
        yield old_name, new_rel
    with contextlib.suppress(OSError):
        for pattern in _LEFTOVER_PATTERNS:
            for p in sorted(base.glob(pattern)):
                if p.name not in seen and p.is_file():
                    seen.add(p.name)
                    yield p.name, f"config/{p.name}"


def _rename(src: Path, dst: Path, tries: int = 4) -> bool:
    for attempt in range(tries):
        try:
            os.rename(src, dst)
            return True
        except FileExistsError:
            return False
        except OSError:
            if attempt + 1 < tries:
                time.sleep(0.25)  # a virus scanner or the indexer lets go within moments
    return False


def _copy(src: Path, dst: Path) -> bool:
    try:
        if src.stat().st_size > (64 << 20):
            return False
        shutil.copy2(src, dst)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            dst.unlink()
        return False


# ---- paths other files kept to what moved ----------------------------------------------------------------------------
_SEP = r"[\\/]+"
_END = r"""(?=[\\/\s"'<>|;,)\]}]|$)"""


def _abs_pattern(path: str) -> re.Pattern:
    lead = r"[\\/]" if path.startswith(("/", "\\")) else ""
    parts = [re.escape(p) for p in re.split(r"[\\/]+", path) if p]
    return re.compile(r"(?<![\w.])" + lead + _SEP.join(parts) + _END, re.IGNORECASE)


def _rel_pattern(old_rel: str) -> re.Pattern:
    return re.compile(r"(?<![\w./\\])\.[\\/]" + re.escape(old_rel) + _END, re.IGNORECASE)


def _compile(rules: list[tuple[str, str, str, str]]):
    out = []
    for old_abs, new_abs, old_rel, new_rel in rules:
        out.append((_abs_pattern(old_abs), new_abs, _rel_pattern(old_rel), "./" + DATA_NAME + "/" + new_rel))
    return out


def _styled(replacement: str, matched: str) -> str:
    """The replacement written with the slashes the matched text used (a path saved with / stays with /)."""
    if "\\" in matched:
        return replacement.replace("/", "\\")
    if "/" in matched:
        return replacement.replace("\\", "/")
    return replacement


def remap_text(text: str, compiled) -> str:
    for abs_re, new_abs, rel_re, new_rel in compiled:
        text = abs_re.sub(lambda m, n=new_abs: _styled(n, m.group(0)), text)
        text = rel_re.sub(lambda m, n=new_rel: _styled(n, m.group(0)), text)
    return text


def _remap_json(value, compiled):
    if isinstance(value, str):
        return remap_text(value, compiled)
    if isinstance(value, list):
        return [_remap_json(v, compiled) for v in value]
    if isinstance(value, dict):
        return {(remap_text(k, compiled) if isinstance(k, str) else k): _remap_json(v, compiled) for k, v in value.items()}
    return value


def _rewrite_references(data: Path, rules, report: Report) -> bool:
    """Point every saved path at the folder's new home. True when every file that needed it was done (the marker is then dropped)."""
    compiled = _compile(rules)
    ok = True
    files: list[Path] = []
    for folder in _JSON_FOLDERS:
        with contextlib.suppress(OSError):
            files += sorted((data / folder).glob("*.json"))
    for path in files:
        try:
            if path.stat().st_size > _JSON_MAX_BYTES:
                continue
            raw = path.read_text(encoding="utf-8")
            doc = json.loads(raw)
        except (OSError, ValueError):
            continue  # not ours to fix (sealed, empty, unreadable): the program copes with these already
        new_doc = _remap_json(doc, compiled)
        if new_doc == doc:
            continue
        try:
            _backup(data, path)
            _atomic_write(path, json.dumps(new_doc, ensure_ascii=False, indent=2 if "\n" in raw.strip() else None,
                                           separators=None if "\n" in raw.strip() else (",", ":")))
            report.rewritten.append(path.relative_to(data).as_posix())
        except OSError as exc:
            ok = False
            report.errors.append(f"could not update {path.name}: {exc}")
    for rel, tables in _SQL_TARGETS.items():
        db = data / Path(*rel.split("/"))
        if db.is_file():
            ok = _rewrite_database(data, db, tables, compiled, report) and ok
    return ok


def _rewrite_database(data: Path, db: Path, tables: dict, compiled, report: Report) -> bool:
    try:
        con = sqlite3.connect(str(db), timeout=5)
    except sqlite3.OperationalError as exc:
        report.errors.append(f"could not open {db.name}: {exc}")
        return False
    except sqlite3.Error as exc:
        report.errors.append(f"left {db.name} as it is: {exc}")
        return True
    try:
        changes: list[tuple[str, str, int, str]] = []
        existing = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, columns in tables.items():
            if table not in existing:
                continue
            have = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
            for column in columns:
                if column not in have:
                    continue
                for rowid, text in con.execute(f'SELECT rowid, "{column}" FROM "{table}" WHERE typeof("{column}") = \'text\''):
                    new = remap_text(text, compiled)
                    if new != text:
                        changes.append((table, column, rowid, new))
        if not changes:
            return True
        with contextlib.suppress(OSError):
            if db.stat().st_size <= _DB_BACKUP_MAX_BYTES:
                con.commit()
                _backup(data, db)
        with con:  # one transaction: all of it, or none
            for table, column, rowid, new in changes:
                con.execute(f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?', (new, rowid))
        report.rewritten.append(f"{db.relative_to(data).as_posix()} ({len(changes)} entries)")
        return True
    except sqlite3.OperationalError as exc:  # locked by another copy of the program: try again at the next start
        report.errors.append(f"could not update {db.name}: {exc}")
        return False
    except sqlite3.Error as exc:  # not a database at all (damaged): retrying cannot help, so say so once and go on
        report.errors.append(f"left {db.name} as it is: {exc}")
        return True
    finally:
        con.close()


def _backup(data: Path, path: Path) -> None:
    """A copy of a file about to be changed, kept in logs/ where it is plainly safe to delete."""
    dest = data / "logs" / "migration-backup" / path.relative_to(data).as_posix().replace("/", "__")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copy2(path, dest)


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---- bookkeeping -----------------------------------------------------------------------------------------------------
def _read_pending(data: Path) -> list[list[str]]:
    try:
        rules = json.loads((data / _PENDING).read_text(encoding="utf-8"))
        return [r for r in rules if isinstance(r, list) and len(r) == 4 and all(isinstance(x, str) for x in r)]
    except (OSError, ValueError, TypeError):
        return []


def _write_pending(data: Path, rules) -> None:
    with contextlib.suppress(OSError):
        _atomic_write(data / _PENDING, json.dumps([list(r) for r in rules]))


def _log(data: Path, report: Report) -> None:
    with contextlib.suppress(OSError):
        folder = data / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "migration.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  tidied the older layout into data/\n")
            for line in report.lines():
                f.write("    " + line + "\n")


@contextlib.contextmanager
def _locked(data: Path):
    """Two copies of the program started together must not both do the move. Yields False when another one is busy with it."""
    lock = data / _LOCK
    deadline = time.time() + 20
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > 120:  # left behind by a crash
                    lock.rmdir()
                    continue
            if time.time() > deadline:
                yield False
                return
            time.sleep(0.2)
        except OSError:
            yield True  # cannot lock (a read-only folder): go on, the work will fail the same way and be reported
            return
    try:
        yield True
    finally:
        with contextlib.suppress(OSError):
            lock.rmdir()

# the player's own pictures of each console, shown by attract mode
HARDWARE_DIR = APP_DIR / "media" / "Hardware"

# attract mode as the player arranged it in the editor
ATTRACT_LAYOUT_FILE = CONFIG_DIR / "attract_layout.json"
