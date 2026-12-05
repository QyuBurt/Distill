"""Games that are a whole folder, not one file: a PSP, Vita, Xbox, Xbox 360 or Wii U game dumped as the files the console reads, an Xbox 360
Games on Demand / Arcade package, or a PC game's installer folder. Each is known by a marker inside it (default.xex, PSP_GAME/PARAM.SFO...),
becomes ONE game named after its folder (or its game code, gamecodes.py), and what is inside it is not a game of its own. PS3 folders are
read by ps3games.py. No Qt.

    detect(folder, subdirs, names, root)   FolderGame for a folder the scan walked into, or None
"""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from . import gamecodes
from .formats import parse_sfo
from .ps3games import region_of_title_id
from .system import iter_files
from .systems import HINTS, region_of

# Folder names that never are a game ('Games', a console's name, an installers folder) and ones that say nothing about the game (the game
# takes its name from the folder above: 'Alpha Quest/Disc 1/default.xex'). Compared in lower case, letters and digits only.
NEVER = {"games", "roms", "isos", "downloads", "download", "files", "pcgames", "dosgames", "installers", "setups", "redist", "redists",
         "commonredist", "redistributable", "redistributables", "directx", "vcredist", "dotnet", "prerequisites", "prereqs", "support",
         "physx", "drivers"}
GENERIC = {"setup", "install", "installer", "installation", "game", "gamefiles", "files", "data", "content", "contents", "god",
           "gamesondemand", "xbla", "iso", "extracted"}
PC_FOLDERS = {"pc", "pcgames", "windows", "windowsgames", "dos", "dosgames"}
PACKAGES = {"00007000": "GOD", "000d0000": "XBLA"}  # an Xbox 360 package: <title id>/<type>/<40 hex digits>
_DISC = re.compile(r"(?:cd|dvd|disc|disk)(?:rom)?[0-9]*")
_HEX40 = re.compile(r"[0-9a-fA-F]{40}")
_HEX8 = re.compile(r"[0-9A-Fa-f]{8}")
_HEX16 = re.compile(r"[0-9a-f]{16}")
_VITA_ID = re.compile(r"^(?:PCS[A-Z]\d{5}|NP[A-Z]{2}\d{5})$")
_INSTALLER = re.compile(r"setup|install")
_MARKS = re.compile(r"[\u2122\u00ae\u00a9]")


@dataclass(slots=True)
class FolderGame:
    system: str
    title: str
    region: str
    launch: Path  # the file that starts it (default.xex, EBOOT.BIN...)
    root: Path  # the game's folder: everything under it belongs to it
    modified: float
    size: int


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


_SYSTEM_WORDS = {re.sub(r"[^a-z0-9]", "", k) for k in HINTS}  # folder names that are a console's name ('PS2', 'Xbox 360')


def _blocked(name: str) -> bool:
    c = _compact(name)
    return c in NEVER or c in _SYSTEM_WORDS or c in PC_FOLDERS


def _generic(name: str) -> bool:
    c = _compact(name)
    return c in GENERIC or bool(_DISC.fullmatch(c)) or bool(_HEX16.fullmatch(name.lower()))


def _read(path: Path, limit: int = 1 << 20) -> bytes:
    try:
        with path.open("rb") as f:
            return f.read(limit)
    except OSError:
        return b""


def _child(folder: Path, name: str) -> Path | None:
    """`name` in `folder` whatever case the disk writes it in."""
    direct = folder / name
    if direct.exists():
        return direct
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.name.lower() == name.lower():
                    return Path(e.path)
    except OSError:
        pass
    return None


def _sfo(path: Path | None) -> dict:
    return (parse_sfo(_read(path)) or {}) if path else {}


def _tree(root: Path) -> tuple[int, float]:
    size, newest = 0, 0.0
    for rel, n in iter_files(root):
        size += n
    try:
        newest = max((p.stat().st_mtime for p in root.iterdir()), default=root.stat().st_mtime)
    except OSError:
        newest = 0.0
    return size, newest


def _name_from_folders(folder: Path, root: Path) -> Path:
    """The folder whose name the game takes: its own, or (for 'Disc 1', 'Game', 'Setup') the nearest one above that says something."""
    cur = folder
    while _generic(cur.name) and cur != root and cur.parent != cur and not _blocked(cur.parent.name):
        cur = cur.parent
    return cur


def _title_and_region(platform: str, folder_name: str, extra_tags: list[str] = ()) -> tuple[str, str, list[str]]:
    title, tags = gamecodes.split_tags(folder_name)
    title, tags = gamecodes.name_by_code(platform, title, [*tags, *extra_tags])
    region = ""
    for t in tags:
        region = region_of(f"({t})")
        if region:
            break
    return _MARKS.sub("", title).strip(), region, tags


def _above_name(game_root: Path, root: Path) -> str:
    cur = game_root.parent
    while cur != root.parent and cur.parent != cur:
        if not _generic(cur.name) and not _blocked(cur.name):
            return cur.name
        cur = cur.parent
    return ""


def _make(system: str, platform: str, game_root: Path, launch: Path, root: Path, name_folder: Path | None = None,
          sfo_title: str = "", sfo_id: str = "", tags: list[str] = ()) -> FolderGame:
    top = name_folder or game_root  # (the folder the name comes from is the game: a 'Disc 1' folder is part of the game above it)
    title, region, tags = _title_and_region(platform, top.name, list(tags))
    code = gamecodes.game_code(platform, title)
    if code and not gamecodes.code_name(platform, code) and sfo_title:  # a bare code the list does not know: the game's own file says
        title = _MARKS.sub("", sfo_title).strip() or title
    if not region and sfo_id and platform in ("psp", "ps3"):
        region = region_of_title_id(sfo_id)
    size, modified = _tree(top)
    return FolderGame(system, title, region, launch, top, modified, size)


def _listing(folder: Path) -> tuple[list[str], list[str]]:
    """(sub-folder names, file names) of a folder, ([], []) when it can't be read."""
    subdirs: list[str] = []
    names: list[str] = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                (subdirs if e.is_dir(follow_symlinks=False) else names).append(e.name)
    except OSError:
        pass
    return subdirs, names


def detect(folder: Path, subdirs: list[str], names: list[str], root: Path) -> FolderGame | None:
    """The game a folder is, if its contents say it is one (the folder is `root` or below it). A folder with a marker whose own sub-folders
    hold two or more games is a collection of games, not a game: it is passed over so the games in it are found one by one."""
    made = _detect(folder, subdirs, names, root)
    if made is None or made.root != folder:
        return made
    kids = 0
    for d in subdirs:
        sub = folder / d
        if _detect(sub, *_listing(sub), root) is not None:
            kids += 1
            if kids >= 2:
                return None
    return made


def _detect(folder: Path, subdirs: list[str], names: list[str], root: Path) -> FolderGame | None:
    if _blocked(folder.name) and folder != root:
        return None
    low_names = {n.lower(): n for n in names}
    low_dirs = {d.lower(): d for d in subdirs}
    try:
        # an Xbox 360 Games on Demand / Arcade package: <title id>/00007000/<content id> (the title id folder is the game)
        for kind, tag in PACKAGES.items():
            if kind in low_dirs and _HEX8.fullmatch(folder.name):
                inner = folder / low_dirs[kind]
                data = next((p for p in sorted(inner.iterdir()) if p.is_file() and _HEX40.fullmatch(p.name)), None)
                if data is not None:
                    above = _above_name(folder, root)
                    made = _make("Xbox 360", "xbox360", folder, data, root, tags=[tag])
                    if gamecodes.game_code("xbox360", made.title) and not gamecodes.code_name("xbox360", made.title.upper()) and above:
                        made.title = gamecodes.split_tags(above)[0] or made.title  # (the list does not know the id: the folder above may)
                    return made
        if "default.xex" in low_names:
            return _make("Xbox 360", "xbox360", folder, folder / low_names["default.xex"], root, _name_from_folders(folder, root))
        if "default.xbe" in low_names:
            return _make("Xbox", "xbox", folder, folder / low_names["default.xbe"], root, _name_from_folders(folder, root))
        if "psp_game" in low_dirs:
            game = folder / low_dirs["psp_game"]
            sfo_path = _child(game, "PARAM.SFO")
            if sfo_path is not None:
                sfo = _sfo(sfo_path)
                boot = _child(game / "SYSDIR", "EBOOT.BIN") if (game / "SYSDIR").is_dir() else None
                return _make("PSP", "psp", folder, boot or sfo_path, root, _name_from_folders(folder, root),
                             str(sfo.get("TITLE", "")), str(sfo.get("DISC_ID", "")))
        if "sce_sys" in low_dirs and "eboot.bin" in low_names:
            sfo = _sfo(_child(folder / low_dirs["sce_sys"], "param.sfo"))
            if _VITA_ID.match(str(sfo.get("TITLE_ID", ""))):
                return _make("PlayStation Vita", "vita", folder, folder / low_names["eboot.bin"], root, _name_from_folders(folder, root),
                             str(sfo.get("TITLE", "")), str(sfo.get("TITLE_ID", "")))
        if "code" in low_dirs and (code := folder / low_dirs["code"]).is_dir() and _child(code, "app.xml") is not None:
            rpx = next((p for p in sorted(code.iterdir()) if p.suffix.lower() == ".rpx"), None)
            made = _make("Wii U", "wiiu", folder, rpx or code / "app.xml", root, _name_from_folders(folder, root))
            if (meta := _child(folder / low_dirs["meta"], "meta.xml") if "meta" in low_dirs else None) is not None and not made.region:
                made.region = _wiiu_region(meta)
            return made
        if (inst := _pc_installer(low_names)) and _on_pc(folder, root):
            top = _name_from_folders(folder, root)
            if not _generic(top.name) and not _blocked(top.name):  # (a setup.exe loose in 'PC/' or 'PC/Setup/' is a file, not a game)
                return _make("PC", "pc", folder, folder / inst, root, top)
    except OSError:
        return None
    return None


def _wiiu_region(meta: Path) -> str:
    try:
        node = ET.fromstring(_read(meta)).find("region")
        bits = int(node.text, 16) if node is not None and node.text else 0
    except (ET.ParseError, ValueError):
        return ""
    return {0x01: "Japan", 0x02: "USA", 0x04: "Europe"}.get(bits & 0x07, "") if bits & 0x07 in (1, 2, 4) else ""


def _pc_installer(low_names: dict[str, str]) -> str:
    for low, real in sorted(low_names.items()):
        if low.endswith(".exe") and "uninstall" not in low and _INSTALLER.search(low):
            return real
    return ""


def _on_pc(folder: Path, root: Path) -> bool:
    """A PC installer only makes a game where the folders say it is PC (a folder called PC, Windows, DOS above it, or the scanned one)."""
    try:
        parts = [root.name, *folder.relative_to(root).parts]
    except ValueError:
        parts = [folder.name]
    return any(_compact(p) in PC_FOLDERS for p in parts)
