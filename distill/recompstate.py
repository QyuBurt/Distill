"""What is known about a recomp once it is installed: its README, game files already in its folder, and the "already set up" mark. No Qt.

    find_readmes(folder) / read_text(path) / game_lines(text)    the README, and the few sentences in it about the game's files
    in_folder(folder)                                            game files already inside the recomp's folder
    signature(recomp_version, needs)                             what a mark was made against
    mark(store, rid, sig) / unmark / state(store, rid, sig)      'set' | 'changed' | '' (not marked)
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
from pathlib import Path

README_NAME = re.compile(r"(?i)^(read[ _-]?me|leia[ _-]?me|leeme|lisez[ _-]?moi|lies[ _-]?mich)([ ._-].*)?\.(txt|md|markdown|rst|html?)$|^(read[ _-]?me|leia[ _-]?me|leeme|lisez[ _-]?moi|lies[ _-]?mich)$")
README_SKIP = re.compile(r"(?i)^(fonts?|filters?|textures?|tools?|src|source|licen[sc]es?|mods?|shaders?|cache|logs?|saves?|plugins?|docs?|node_modules|\.git)$")
README_DEPTH = 2
MAX_README = 256 << 10
GAME_KINDS = {".iso", ".xiso", ".chd", ".cue", ".gdi", ".rvz", ".wbfs", ".gcz", ".wia", ".cso", ".zso", ".z64", ".n64", ".v64", ".sfc", ".smc",
              ".nes", ".gba", ".nds", ".3ds", ".nsp", ".xci", ".xex", ".xbe", ".pkg"}
GAME_MARKERS = {"default.xex", "default.xbe", "param.sfo", "eboot.bin"}
MIN_ROM = 1 << 20  # a small file of a game's kind is the recomp's own data


def find_readmes(folder: str | Path) -> list[Path]:
    """READMEs in a recomp's folder and the folders under it (two deep), the one at its top first. Folders of fonts, textures, source, licences
    and the like are about that, not the game, and are not looked into."""
    root = Path(folder)
    out: list[Path] = []
    stack = [(root, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < README_DEPTH and not README_SKIP.match(e.name) and not e.name.startswith("."):
                        stack.append((Path(e.path), depth + 1))
                elif e.is_file() and README_NAME.match(e.name):
                    out.append(Path(e.path))
            except OSError:
                continue
    out.sort(key=lambda p: (p.parent != root, str(p).lower()))
    return out


def read_text(path: Path) -> str:
    try:
        raw = Path(path).read_bytes()[:MAX_README]
    except OSError:
        return ""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        text = raw[:exc.start].decode("utf-8-sig") if exc.start >= len(raw) - 3 else raw.decode("cp1252", "replace")  # (a Windows README with accents)
    if str(path).lower().endswith((".html", ".htm")):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h[1-6]>|</div>", "\n\n", text)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return text.replace("\r\n", "\n").replace("\r", "\n")


def sentences(text: str) -> list[str]:
    out: list[str] = []
    for para in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+]|\d+[.)])\s)|\n(?=#)", text):
        p = " ".join(x.strip() for x in para.split("\n"))
        p = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", p)
        p = re.sub(r"^\s*(?:#+|[-*+]|\d+[.)])\s*", "", p).replace("**", "").replace("__", "")
        p = re.sub(r"\s+", " ", p).strip()
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(`\"])", p) if p else ():
            if 12 <= len(s.strip()) <= 400:
                out.append(s.strip())
    return out


_ABOUT_GAME = re.compile(r"(?i)\b(iso|rom|dump|disc|extracted|game files|your (own )?(copy|game)|region|serial|title ?id|\.xex|\.xbe|\.z64|\.chd|\.rvz|dlc|"
                         r"update|decrypted|usa|europe|japan|ntsc|pal|sha-?1|crc)\b")
_NOT_THERE = re.compile(r"(?i)\b(no|not|doesn't|does not|without)\b[^.]{0,30}\b(game files|assets|roms?)\b[^.]{0,20}\b(included|shipped|provided|bundled)\b")


def game_lines(text: str, limit: int = 8) -> list[str]:
    """The sentences of a README that talk about the game's files, as written. Sentences saying what is NOT included are left out."""
    out: list[str] = []
    for s in sentences(text):
        if _ABOUT_GAME.search(s) and not _NOT_THERE.search(s) and s not in out:
            out.append(s)
            if len(out) >= limit:
                break
    return out


def in_folder(folder: str | Path, depth: int = 2) -> list[tuple[str, int]]:
    """[(path relative to the folder, size)] of game files already in a recomp's folder: a disc image or ROM of some size, or an extracted game's
    marker file (default.xex, default.xbe, PARAM.SFO, EBOOT.BIN)."""
    root = Path(folder)
    out: list[tuple[str, int]] = []
    stack = [(root, 0)]
    while stack:
        d, level = stack.pop()
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if level < depth and not e.name.startswith("."):
                        stack.append((Path(e.path), level + 1))
                elif e.is_file():
                    low = e.name.lower()
                    size = e.stat().st_size
                    if low in GAME_MARKERS or (Path(low).suffix in GAME_KINDS and size >= MIN_ROM):
                        out.append((str(Path(e.path).relative_to(root)), size))
            except OSError:
                continue
    return sorted(out)


# ---- the "already set up" mark -----------------------------------------------------------------------------------
def signature(version: str, wants) -> str:
    """What a mark is made against: the installed version and what the project asks for (kinds, regions, ids, update)."""
    games = []
    for g in (getattr(wants, "games", None) or ()):
        games.append([g.title, list(g.kinds), list(g.regions), list(g.serials), list(g.title_ids), g.update, list(g.update_need)])
    return hashlib.sha1(json.dumps([version, games], sort_keys=True).encode()).hexdigest()[:16]


def _table(store) -> dict:
    return store.data.setdefault("setup", {})


def mark(store, rid: str, sig: str) -> None:
    with store._lock:
        _table(store)[rid] = sig
        store.save()


def unmark(store, rid: str) -> None:
    with store._lock:
        if _table(store).pop(rid, None) is not None:
            store.save()


def state(store, rid: str, sig: str) -> str:
    """'' = not marked, 'set' = marked and nothing changed since, 'changed' = marked, but the project or what it asks for is not what it was."""
    with store._lock:
        old = (store.data.get("setup") or {}).get(rid)
    return "" if not old else "set" if old == sig else "changed"
