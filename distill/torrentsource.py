"""A Games source that is a torrent: the games are the files in it. No Qt.

The address is a .torrent file (a path or a web address), a magnet link, or several of them one per line, with [Platform] headers and # notes
as in a list of web links. A .torrent already holds its file list, so reading one needs no network and no torrent client; a magnet link
needs the torrent engine (libtorrent, the VPN rules of Downloads > Torrent Privacy) to learn the file list from the swarm. Installing one
game fetches only that game's files: every piece is checked by the engine against the torrent's hashes, the files are moved into the game's
folder, and nothing is shared back (the torrent leaves the swarm as soon as the files are here).

    parse_lines(text) / address_problem(address)    what the player typed
    parse_torrent(data)                             a .torrent file's name, info hash and files
    fetch_library(...) / probe(address)             the games in it
    download(remote_id, dest, progress, stop)       install one game
"""
from __future__ import annotations

import contextlib
import hashlib
import re
import shutil
import threading
import time
import urllib.parse
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import linksource, torrents
from .romm import RemoteEntry, safe_name
from .sources import SourceError

SCHEME = "torrent://"
MAX_TORRENT = 16 * 1024 * 1024
STALL_SECONDS = 15 * 60  # no byte for this long and no peer: give up (the part stays for next time)
_HEADER = re.compile(r"\[(.+)\]")


@dataclass(slots=True)
class Line:
    ref: str  # a magnet link, a .torrent path, a .torrent web address
    system: str = ""


@dataclass(slots=True)
class Torrent:
    name: str
    info_hash: str  # 40 hex digits (v1)
    files: list[tuple[str, int]] = field(default_factory=list)  # ('Name/dir/file.iso', size): the path libtorrent saves it under
    data: bytes = b""  # the .torrent file itself (kept so a game can be installed later)


# ---- what the player typed ---------------------------------------------------------------------------------------------
def _is_ref(text: str) -> bool:
    return text.lower().startswith("magnet:?") or bool(re.search(r"\.torrent(?:[?#]\S*)?$", text, re.I))


def parse_lines(text: str) -> list[Line]:
    """The torrents in what was typed: one per line, `[Platform]` headers set the console of the lines under them, `#` lines are notes,
    a `torrent ` word in front of a line is allowed. Anything else is not a torrent and is left out."""
    from . import systems as sysmod  # noqa: PLC0415

    out: list[Line] = []
    system = ""
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if (m := _HEADER.fullmatch(line)) is not None:
            word = m.group(1).strip()
            system = "" if word.lower() in ("auto", "") else (sysmod.system_of_name(word) or word)
            continue
        line = re.sub(r"(?i)^torrent[:\s]+", "", line).strip().strip("\"'")
        if _is_ref(line) and line not in seen:
            seen.add(line)
            out.append(Line(line, system))
    return out


def read_text(address: str) -> str:
    """What the address says: the typed lines, or (for one path that is a list, not a torrent) that file's lines."""
    a = (address or "").strip()
    if "\n" not in a and not _is_ref(re.sub(r"(?i)^torrent[:\s]+", "", a)):
        try:
            p = Path(a.strip("\"'"))
            if p.is_file() and p.stat().st_size < 1_000_000:
                return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return a


def summary(address: str, width: int = 70) -> str:
    """A short line saying what an address stands for, for a list: the address itself, or 'N torrents' for several lines typed in."""
    lines = parse_lines(read_text(address))
    if len(lines) > 1:
        return f"{len(lines)} torrents"
    one = (lines[0].ref if lines else (address or "").strip())
    return one if len(one) <= width else one[:width - 12] + "..." + one[-9:]


def address_problem(address: str) -> str:
    """'' when the address can be used, else a sentence saying what is wrong. Looks at nothing on the network."""
    a = (address or "").strip()
    if not a:
        return "Give the source's address: a .torrent file, a magnet link, or several of them (one per line)."
    if not parse_lines(read_text(a)):
        return "No torrent found there. Use a .torrent file (its path or web address) or a magnet link."
    return ""


# ---- reading a .torrent -----------------------------------------------------------------------------------------------
class _Bad(ValueError):
    pass


def _dec(data: bytes, i: int, depth: int, spans: dict):
    if i >= len(data):
        raise _Bad("cut short")
    c = data[i:i + 1]
    if c == b"i":
        j = data.index(b"e", i)
        return int(data[i + 1:j]), j + 1
    if c == b"l":
        i += 1
        out = []
        while data[i:i + 1] != b"e":
            v, i = _dec(data, i, depth + 1, spans)
            out.append(v)
        return out, i + 1
    if c == b"d":
        i += 1
        out = {}
        while data[i:i + 1] != b"e":
            k, i = _dec(data, i, depth + 1, spans)
            if not isinstance(k, bytes):
                raise _Bad("bad key")
            start = i
            v, i = _dec(data, i, depth + 1, spans)
            if depth == 0 and k == b"info":
                spans["info"] = (start, i)
            out[k] = v
        return out, i + 1
    if c.isdigit():
        j = data.index(b":", i)
        n = int(data[i:j])
        if n < 0 or j + 1 + n > len(data):
            raise _Bad("cut short")
        return data[j + 1:j + 1 + n], j + 1 + n
    raise _Bad("not bencoded")


def _text(v) -> str:
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else ""


def parse_torrent(data: bytes) -> Torrent:
    """Name, info hash and file list of a .torrent file. Raises SourceError for anything that isn't a usable v1 torrent."""
    spans: dict = {}
    try:
        top, _end = _dec(data, 0, 0, spans)
        info = top[b"info"]
        start, end = spans["info"]
        name = _text(info.get(b"name.utf-8") or info.get(b"name")).replace("\\", "/").strip("/")
        if not name or b"pieces" not in info:
            raise _Bad("no files")
        files: list[tuple[str, int]] = []
        if b"files" in info:
            for f in info[b"files"]:
                parts = [_text(s) for s in (f.get(b"path.utf-8") or f[b"path"])]
                attr = _text(f.get(b"attr"))
                if "p" in attr or not parts or any(p in ("", ".", "..") or "/" in p or "\\" in p or ":" in p for p in parts):
                    continue  # padding, or a path trying to leave the folder
                files.append(("/".join([name, *parts]), int(f[b"length"])))
        else:
            files.append((name, int(info[b"length"])))
    except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
        raise SourceError("That isn't a usable .torrent file (only version 1 torrents are read).") from exc
    if name in ("..", ".") or ":" in name.split("/")[0] or not files:
        raise SourceError("That torrent has no downloadable files.")
    return Torrent(name, hashlib.sha1(data[start:end]).hexdigest(), files, data)  # noqa: S324 - the torrent's own identity, not security


def _quote(path: str) -> str:
    return "/".join(urllib.parse.quote(seg, safe="") for seg in path.split("/"))


def file_url(info_hash: str, path: str) -> str:
    return f"{SCHEME}{info_hash}/{_quote(path)}"


# ---- getting a torrent ------------------------------------------------------------------------------------------------
def _save(t: Torrent) -> None:
    with contextlib.suppress(OSError):
        torrents.TORRENT_DIR.mkdir(parents=True, exist_ok=True)
        (torrents.TORRENT_DIR / f"{t.info_hash}.torrent").write_bytes(t.data)


def _engine_error(exc: Exception) -> SourceError:
    return SourceError(str(exc))


def load(ref: str, note: Callable[[str], None] | None = None) -> Torrent:
    """The torrent a line points at (a .torrent file, a web address, or a magnet link answered by the swarm)."""
    if ref.lower().startswith("magnet:"):
        try:
            torrents.ENGINE.ensure(torrents.load_torrent_settings())
            torrents.ENGINE.note = note or (lambda _t: None)
            data = torrents.ENGINE.fetch_metadata(ref)
        except Exception as exc:  # noqa: BLE001 - LinkError / TorrentSafetyError / libtorrent's own
            raise _engine_error(exc) from exc
    elif re.match(r"https?://", ref, re.I):
        try:
            with linksource._open(ref) as resp:
                data = resp.read(MAX_TORRENT + 1)
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError(linksource._describe(exc, ref)) from exc
    else:
        try:
            p = Path(ref.strip("\"'"))
            if p.stat().st_size > MAX_TORRENT:
                raise SourceError("That .torrent file is too big to be one.")
            data = p.read_bytes()
        except OSError as exc:
            raise SourceError(f"Couldn't read {ref}: {exc.strerror or exc}") from exc
    if len(data) > MAX_TORRENT:
        raise SourceError("That .torrent file is too big to be one.")
    t = parse_torrent(data)
    _save(t)
    return t


# ---- the list of games ------------------------------------------------------------------------------------------------
def build(found: list[tuple[Torrent, str]], folder: Path) -> list[RemoteEntry]:
    """Group the files of these torrents ((torrent, console from a header)) into games, as a list of web links is."""
    files: list[tuple[str, str]] = []
    sizes: dict[str, int] = {}
    for t, system in found:
        for path, size in t.files:
            url = file_url(t.info_hash, path)
            files.append((url, system))
            sizes[url] = size
    out = []
    for e in linksource.build_entries(files, folder):
        total = sum(sizes.get(u, 0) for u in e.remote_id.replace("\t", "\n").split("\n"))
        out.append(replace(e, size=total))
    return out


def fetch_library(address: str, credential: str, folder: Path, note: Callable[[str], None] | None = None,
                  stop: threading.Event | None = None) -> list[RemoteEntry]:
    lines = parse_lines(read_text(address))
    if not lines:
        raise SourceError(address_problem(address) or "No torrent found there.")
    found: list[tuple[Torrent, str]] = []
    failed: list[str] = []
    for line in lines:
        if stop is not None and stop.is_set():
            break
        if note:
            note(f"Reading {line.ref[:60]}...")
        try:
            found.append((load(line.ref, note), line.system))
        except SourceError as exc:
            failed.append(str(exc))
    entries = build(found, folder)
    if not entries and not (stop is not None and stop.is_set()):
        raise SourceError(failed[0] if failed else "None of the files in that torrent looks like a game file.")
    return entries


def probe(address: str) -> tuple[str, str]:
    """(what is wrong, '') or ('', 'N games in M torrents'). A magnet link needs the swarm, so it is only counted, not opened."""
    if problem := address_problem(address):
        return problem, ""
    lines = parse_lines(read_text(address))
    found: list[tuple[Torrent, str]] = []
    magnets = 0
    for line in lines[:6]:
        if line.ref.lower().startswith("magnet:"):
            magnets += 1
            continue
        try:
            found.append((load(line.ref), line.system))
        except SourceError as exc:
            return str(exc), ""
    if not found:
        return "", f"{magnets} magnet link{'s' if magnets != 1 else ''}: the games are listed when the source is read (it joins the swarm, with the VPN rules)."
    entries = build(found, Path("."))
    if not entries:
        return "None of the files in that torrent looks like a game file.", ""
    return "", f"Found {len(entries)} game{'s' if len(entries) != 1 else ''} in {len(found)} torrent{'s' if len(found) != 1 else ''}."


# ---- installing -------------------------------------------------------------------------------------------------------
def _wanted(remote_id: str) -> dict[str, list[str]]:
    """{info hash: [path inside the torrent]} of a game's files."""
    out: dict[str, list[str]] = {}
    for line in remote_id.split("\n"):
        line = line.split("\t")[0].strip()
        if not line.startswith(SCHEME):
            continue
        ih, _slash, rest = line[len(SCHEME):].partition("/")
        if re.fullmatch(r"[0-9a-f]{40}", ih) and rest:
            out.setdefault(ih, []).append(urllib.parse.unquote(rest))
    return out


def download(remote_id: str, dest: Path, progress: Callable[[int, int], None], stop: threading.Event) -> Path:
    """Fetch this game's files from their torrent(s) next to `dest` and return `dest`. Only the game's files are asked of the swarm, checked
    piece by piece, and the work folder (`.distill_torrent_*`, next to the game) keeps what is done if the install is stopped."""
    wanted = _wanted(remote_id)
    if not wanted:
        raise SourceError("This game has no torrent to fetch from.")
    folder = dest.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SourceError(f"Couldn't make the folder {folder}: {exc}") from exc
    n_files = sum(len(v) for v in wanted.values())
    target_of = {}
    for paths in wanted.values():
        for path in paths:
            name = safe_name(path.rsplit("/", 1)[-1])
            target_of[path] = dest if n_files == 1 or name == dest.name else folder / name
    todo = {ih: [p for p in paths if not (target_of[p].is_file() and target_of[p].stat().st_size > 0)] for ih, paths in wanted.items()}
    todo = {ih: ps for ih, ps in todo.items() if ps}
    done_files = n_files - sum(len(v) for v in todo.values())
    progress(int(done_files / n_files * 1000), 1000)
    for ih, paths in todo.items():
        _swarm(ih, paths, target_of, folder, lambda frac, base=done_files: progress(int((base + frac * len(paths)) / n_files * 1000), 1000), stop)
        done_files += len(paths)
    if not dest.is_file():
        raise SourceError("The download finished but the game's main file isn't there.")
    return dest


def _swarm(ih: str, paths: list[str], target_of: dict[str, Path], folder: Path, fraction: Callable[[float], None], stop: threading.Event) -> None:
    try:
        data = (torrents.TORRENT_DIR / f"{ih}.torrent").read_bytes()
    except OSError:
        raise SourceError("This torrent's details are missing. Read the source again (Games > Libraries) and retry.") from None
    t = parse_torrent(data)
    index = {p: (i, s) for i, (p, s) in enumerate(t.files)}
    if any(p not in index for p in paths):  # (the torrent changed under the list)
        raise SourceError("A file this game needs is not in the torrent any more. Read the source again.")
    try:
        torrents.ENGINE.ensure(torrents.load_torrent_settings())
    except Exception as exc:  # noqa: BLE001 - no libtorrent, no VPN, VPN down: the engine says which
        raise _engine_error(exc) from exc
    lt, ses = torrents.ENGINE.lt, torrents.ENGINE.ses
    work = folder / f".distill_torrent_{ih[:10]}"
    work.mkdir(parents=True, exist_ok=True)
    handle = None
    try:
        info = lt.torrent_info(lt.bdecode(data))
        priorities = [0] * info.num_files()
        for p in paths:
            priorities[index[p][0]] = 4
        params = lt.add_torrent_params()
        params.ti, params.save_path, params.file_priorities = info, str(work), priorities
        handle = ses.add_torrent(params)
        total = sum(index[p][1] for p in paths) or 1
        last_bytes, last_move = -1, time.monotonic()
        while True:
            if stop.is_set():
                raise SourceError("Cancelled.")
            if torrents.ENGINE.bound_ip and not torrents.ip_is_local(torrents.ENGINE.bound_ip):
                raise SourceError("The VPN dropped, so the torrent was stopped. Reconnect it and install again (what is done is kept).")
            progress = handle.file_progress()
            have = sum(min(int(progress[index[p][0]]), index[p][1]) for p in paths)
            fraction(min(1.0, have / total))
            if all(int(progress[index[p][0]]) >= index[p][1] for p in paths):
                break
            now = time.monotonic()
            if have != last_bytes:
                last_bytes, last_move = have, now
            elif now - last_move > STALL_SECONDS and handle.status().num_peers == 0:
                raise SourceError("No one is sharing this torrent right now (no peers for 15 minutes). What is done is kept; try again later.")
            stop.wait(0.5)
        with contextlib.suppress(Exception):
            ses.remove_torrent(handle)  # leave the swarm: nothing is shared back
        handle = None
        for p in paths:
            src = work / p
            if not src.is_file() or src.stat().st_size != index[p][1]:
                raise SourceError(f"{p.rsplit('/', 1)[-1]} did not come out the size the torrent says. Try again.")
        for p in paths:
            target_of[p].parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(work / p), str(target_of[p]))
        fraction(1.0)
        shutil.rmtree(work, ignore_errors=True)
    except OSError as exc:
        raise SourceError(f"Couldn't save the game: {exc.strerror or exc}") from exc
    finally:
        if handle is not None:
            with contextlib.suppress(Exception):
                ses.remove_torrent(handle)
