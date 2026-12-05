"""Make copy: put a recomp's game into the form and place the recomp asks for. No Qt.

The player's own file is only ever read. The copy is made in a hidden folder beside where it goes and moved into place when it worked; a file or
folder of that name that is already there is never replaced (the copy refuses, and says so).

    plan(src, want, tools)      -> Plan, or raises CopyError with the reason in words (a tool is missing, no way from this to that)
    run(plan, dest_dir, ...)    -> Path of what was made
    wanted_kind(src, kinds)     which of the kinds a recomp lists this file already is, or the first one a copy can make
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

TMP_PREFIX = ".distill-copy-"
CHUNK = 4 << 20


class CopyError(RuntimeError):
    """Something the player can be told in plain words."""


@dataclass(frozen=True, slots=True)
class Plan:
    src: Path
    want: str  # the kind it ends up as ("iso", "z64", "folder", "same")
    how: str  # "copy" | "chd" | "mkchd" | "dolphin" | "cso" | "swap" | "unzip" | "xdvdfs"
    tool: str = ""  # the program for how, when it needs one
    name: str = ""  # the file or folder name it is given

    @property
    def label(self) -> str:
        return {"copy": "Copy", "chd": "Extract from CHD", "mkchd": "Compress to CHD", "dolphin": "Convert with DolphinTool", "cso": "Unpack with maxcso",
                "swap": "Swap bytes to .z64", "unzip": "Unpack the zip", "xdvdfs": "Extract files with xdvdfs"}[self.how]


def kind_of(path: Path) -> str:
    return path.suffix.lower().lstrip(".") if path.is_file() else "folder"


def wanted_kind(src: Path, kinds: tuple[str, ...]) -> str:
    """The kind the copy should be: the file's own when the recomp takes it, else the first kind there is a way to make from it."""
    have = kind_of(src)
    if not kinds or have in kinds or (have in ("bin",) and "cue" in kinds):
        return "same"
    for k in kinds:
        try:
            plan(src, k, {})
        except CopyError as exc:
            if "needs" in str(exc):  # a way exists, the tool is only missing
                return k
            continue
        return k
    return "same"


def plan(src: Path, want: str, tools: dict[str, str]) -> Plan:
    """How to get `want` from `src`. `tools` maps 'chdman', 'dolphin', 'maxcso', 'xdvdfs' to a program ('' = not set)."""
    src = Path(src)
    have = kind_of(src)
    if want in ("same", have):
        return Plan(src, "same", "copy", name=src.name)

    def need(key: str, label: str) -> str:
        if not tools.get(key):
            raise CopyError(f"Making {want.upper()} from {have.upper()} needs {label}. Set it under Settings > Tools.")
        return tools[key]

    if have == "chd" and want in ("iso", "cue", "gdi"):  # (a Dreamcast CHD back to the GDI sheet and track files a recomp opens)
        return Plan(src, want, "chd", need("chdman", "chdman"), src.stem + "." + want)
    if have in ("gdi", "cue") and want == "chd":  # (CD-style discs only: a DVD image is another command, so ISO is not offered)
        return Plan(src, want, "mkchd", need("chdman", "chdman"), src.stem + ".chd")
    if have in ("rvz", "wia", "gcz", "wbfs") and want == "iso":
        return Plan(src, want, "dolphin", need("dolphin", "DolphinTool"), src.stem + ".iso")
    if have in ("cso", "zso") and want == "iso":
        return Plan(src, want, "cso", need("maxcso", "maxcso"), src.stem + ".iso")
    if have in ("n64", "v64") and want == "z64":
        return Plan(src, want, "swap", name=src.stem + ".z64")
    if have == "zip":
        return Plan(src, want, "unzip", name=src.stem)
    if have in ("iso", "xiso") and want in ("folder", "xex", "xbe"):
        return Plan(src, want, "xdvdfs", need("xdvdfs", "xdvdfs"), src.stem)
    raise CopyError(f"There is no way to make {want.upper()} from {have.upper()} here.")


def _free(dest: Path) -> None:
    if dest.exists():
        raise CopyError(f"{dest.name} is already there, so nothing was copied. Move or rename it first.")


def _fresh_tmp(dest_dir: Path) -> Path:
    n = 0
    while (tmp := dest_dir / f"{TMP_PREFIX}{n}").exists():
        n += 1
    tmp.mkdir(parents=True)
    if hasattr(shutil, "copystat"):
        try:  # hidden on Windows too
            import ctypes  # noqa: PLC0415
            ctypes.windll.kernel32.SetFileAttributesW(str(tmp), 0x2)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - not Windows
            pass
    return tmp


def _copy_file(src: Path, dst: Path, stop: threading.Event | None, progress: Callable[[float], None]) -> None:
    total = max(1, src.stat().st_size)
    done = 0
    with open(src, "rb") as a, open(dst, "wb") as b:
        while chunk := a.read(CHUNK):
            if stop is not None and stop.is_set():
                raise CopyError("Stopped.")
            b.write(chunk)
            done += len(chunk)
            progress(done / total)


def _swap(src: Path, dst: Path, stop: threading.Event | None, progress: Callable[[float], None]) -> None:
    """.n64 (little-endian words) or .v64 (byte-swapped) to .z64 (big-endian), the order the recomps read."""
    with open(src, "rb") as f:
        head = f.read(4)
    if head == b"\x80\x37\x12\x40":
        return _copy_file(src, dst, stop, progress)  # already .z64
    little = head == b"\x40\x12\x37\x80"
    total = max(1, src.stat().st_size)
    done = 0
    with open(src, "rb") as a, open(dst, "wb") as b:
        while chunk := a.read(CHUNK - CHUNK % 4):
            if stop is not None and stop.is_set():
                raise CopyError("Stopped.")
            buf = bytearray(chunk)
            if little:
                buf[0::4], buf[1::4], buf[2::4], buf[3::4] = chunk[3::4], chunk[2::4], chunk[1::4], chunk[0::4]
            else:
                buf[0::2], buf[1::2] = chunk[1::2], chunk[0::2]
            b.write(buf)
            done += len(chunk)
            progress(done / total)


def _safe_extract(zf: zipfile.ZipFile, into: Path) -> None:
    root = into.resolve()
    for info in zf.infolist():
        if not (into / info.filename).resolve().is_relative_to(root):
            raise CopyError("The zip holds a path outside its own folder, so it was not unpacked.")
    zf.extractall(into)


def _tool(cmd: list[str], stop: threading.Event | None, say: Callable[[str], None]) -> None:
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        raise CopyError(f"{Path(cmd[0]).name} could not be started: {exc}") from exc
    tail: list[str] = []
    assert proc.stdout is not None
    with proc.stdout:
        for line in proc.stdout:
            line = line.strip()
            if line:
                tail = (tail + [line])[-6:]
                say(line[:120])
            if stop is not None and stop.is_set():
                proc.kill()
                proc.wait()
                raise CopyError("Stopped.")
    if proc.wait() != 0:
        raise CopyError(f"{Path(cmd[0]).name} failed: {' '.join(tail[-2:]) or 'no message'}")


def _move_set(parts: list[Path], dest_dir: Path, main: str, progress: Callable[[float], None]) -> Path:
    """Move a sheet and its track files out of the work folder into `dest_dir`. Nothing already there is replaced, and if a move fails the
    ones already moved are taken back out again."""
    for part in parts:
        _free(dest_dir / part.name)
    moved: list[Path] = []
    try:
        for part in parts:
            target = dest_dir / part.name
            part.replace(target)
            moved.append(target)
    except OSError:
        for target in moved:
            target.unlink(missing_ok=True)
        raise
    progress(1.0)
    return dest_dir / main


def run(p: Plan, dest_dir: Path, stop: threading.Event | None = None, progress: Callable[[float], None] = lambda _f: None,
        say: Callable[[str], None] = lambda _t: None) -> Path:
    """Make the copy in `dest_dir` and return what was made. Raises CopyError."""
    dest_dir = Path(dest_dir)
    final = dest_dir / p.name
    _free(final)
    if p.src.is_dir():
        raise CopyError("Copying a whole folder is not done here yet.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp = _fresh_tmp(dest_dir)
    try:
        out = tmp / p.name
        if p.how == "copy":
            _copy_file(p.src, out, stop, progress)
        elif p.how == "swap":
            _swap(p.src, out, stop, progress)
        elif p.how == "unzip":
            out.mkdir()
            with zipfile.ZipFile(p.src) as zf:
                _safe_extract(zf, out)
            kids = list(out.iterdir())
            if len(kids) == 1 and kids[0].is_file():  # a zip of one file: that file, not a folder holding it
                single = tmp / kids[0].name
                kids[0].replace(single)
                out.rmdir()
                out, final = single, dest_dir / kids[0].name
                _free(final)
        elif p.how == "chd" and p.want in ("cue", "gdi"):
            # A sheet and its track files (name01.bin, name02.raw ...): all of them go into the folder, or none do.
            _tool([p.tool, "extractcd", "-i", str(p.src), "-o", str(out)], stop, say)
            if not out.is_file():
                raise CopyError(f"chdman made no {p.want.upper()} file. The CHD may not be a {'Dreamcast GD-ROM' if p.want == 'gdi' else 'CD'} image.")
            return _move_set(sorted(tmp.iterdir()), dest_dir, p.name, progress)
        elif p.how == "mkchd":
            _tool([p.tool, "createcd", "-i", str(p.src), "-o", str(out)], stop, say)
        elif p.how == "chd":
            sub = "extractdvd" if p.want == "iso" else "extractcd"
            args = [p.tool, sub, "-i", str(p.src), "-o", str(out)]
            if p.want == "iso":
                args.append("-f")
            _tool(args, stop, say)
        elif p.how == "dolphin":
            _tool([p.tool, "convert", "-i", str(p.src), "-o", str(out), "-f", "iso"], stop, say)
        elif p.how == "cso":
            _tool([p.tool, "--decompress", str(p.src), "-o", str(out)], stop, say)
        elif p.how == "xdvdfs":
            out.mkdir()
            _tool([p.tool, "unpack", str(p.src), str(out)], stop, say)
        else:  # pragma: no cover
            raise CopyError(f"Unknown way to copy: {p.how}")
        _free(final)
        out.replace(final)
        progress(1.0)
        return final
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
