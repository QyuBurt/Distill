"""What game files a PC recomp asks for: the kinds of file, region, disc serial or title id, the folder they go in, and whether an update
or DLC is taken. The facts come from RomShelf's hand-checked list (assets/recomp_needs.json, built from each project's README).
No Qt, no network. Nothing here reads, copies or ships a game.

    for_recomp(r)      the Needs of a project, or None when the list doesn't know it
    describe(n)        short lines for the page ("Wants: ISO, or the extracted folder (default.xex)")
    name_words(r)      word sets from the game's titles, to find it in the library when the catalog gave no names
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .constants import ASSETS_DIR

KIND_LABELS = {
    "iso": "ISO", "cue": "BIN/CUE", "chd": "CHD", "xex": "extracted files (default.xex)", "xbe": "extracted files (default.xbe)",
    "xiso": "XISO", "z64": "Z64", "n64": "N64", "sfc": "SFC", "rvz": "RVZ", "wbfs": "WBFS", "nsp": "NSP", "xci": "XCI", "nup": "NUP",
    "gba": "GBA", "nds": "NDS", "3ds": "3DS", "nes": "NES", "pkg": "PKG", "package": "Xbox package (GOD/XBLA)", "folder": "a folder of extracted files",
    "elf": "ELF", "cso": "CSO", "gdi": "GDI", "cia": "CIA", "wad": "WAD",
    "zip": "ZIP", "gen": "Mega Drive ROM", "gb": "Game Boy ROM", "gbc": "Game Boy Color ROM", "vb": "Virtual Boy ROM", "wua": "WUA", "ipa": "IPA",
    "apk": "APK", "rsdk": "RSDK data file",
}
PLATFORMS = {
    "xbox360": "Xbox 360", "xbox": "Xbox", "n64": "Nintendo 64", "ps1": "PlayStation", "ps2": "PlayStation 2", "ps3": "PlayStation 3",
    "ps4": "PlayStation 4", "ps5": "PlayStation 5", "psp": "PlayStation Portable", "psvita": "PlayStation Vita", "snes": "Super Nintendo",
    "nes": "NES", "gc": "GameCube", "wii": "Wii", "wiiu": "Wii U", "switch": "Switch", "switch2": "Switch 2", "gba": "Game Boy Advance",
    "nds": "Nintendo DS", "3ds": "Nintendo 3DS", "genesis": "Mega Drive / Genesis", "saturn": "Saturn", "dreamcast": "Dreamcast",
    "pc": "PC", "dos": "DOS", "arcade": "Arcade", "gb": "Game Boy", "gbc": "Game Boy Color", "cdi": "Philips CD-i", "vita": "PlayStation Vita",
    "amiga": "Amiga", "ios": "iOS", "vb": "Virtual Boy", "32x": "Sega 32X", "atarist": "Atari ST", "mac": "Mac",
}
_STOP = {"the", "a", "an", "of", "and", "in", "to"}


@dataclass(frozen=True, slots=True)
class Game:
    title: str
    alt: tuple[str, ...] = ()
    serials: tuple[str, ...] = ()
    title_ids: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    dest: str = ""  # the folder inside the recomp's own folder the files go in ("" = its top)
    dest_new: bool = False  # that folder is made with the copy
    update: str = ""  # "" = no update, "merge" = copied over the base game, "beside" = next to it
    update_need: tuple[str, ...] = ()
    dlc: str = ""  # "" = takes none, "optional" = takes it but runs without, "needed" = the project asks for it
    notes: str = ""
    update_optional: bool = False  # the project takes an update but runs without it
    update_named: tuple[str, ...] = ()  # the update(s) the project names ("3.2.0", "Title Update 6")
    update_only: str = ""  # the one base version it takes, with no update ("1.0.0")
    versions: tuple[str, ...] = ()  # the game version(s) it was made for ("1.0")
    platform: str = ""  # this game's own console, when it differs from the project's (a launcher that plays several)
    xiso_patched: bool = False  # the disc image has to be an extract-xiso media-patched XISO


@dataclass(frozen=True, slots=True)
class Needs:
    project: str
    platform: str  # a RomShelf platform code ('xbox360'); PLATFORMS names it
    verified: bool
    games: tuple[Game, ...] = field(default_factory=tuple)

    @property
    def console(self) -> str:
        return PLATFORMS.get(self.platform, "")


_LOCK = threading.Lock()
_DATA: dict | None = None
PATH: Path = ASSETS_DIR / "recomp_needs.json"  # tests point this at their own file


def _data() -> dict:
    global _DATA
    with _LOCK:
        if _DATA is None:
            try:
                raw = json.loads(PATH.read_text(encoding="utf-8")).get("needs")
                _DATA = raw if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                _DATA = {}
        return _DATA


def reset() -> None:
    global _DATA
    with _LOCK:
        _DATA = None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _t(v) -> tuple[str, ...]:
    return tuple(str(x) for x in v) if isinstance(v, list) else ()


def _game(d: dict) -> Game:
    u = d.get("update") or {}
    return Game(str(d.get("title", "")), _t(d.get("alt")), _t(d.get("serials")), _t(d.get("ids")), _t(d.get("regions")), _t(d.get("kinds")),
                str(d.get("dest", "")), bool(d.get("new")), str(u.get("mode") or ""), _t(u.get("need")),
                str(d.get("dlc") or ""), str(d.get("notes", "")), bool(u.get("optional")), _t(u.get("named")), str(u.get("only") or ""),
                _t(d.get("versions")), str(d.get("platform") or ""), bool(d.get("xiso_patched")))


def for_recomp(r) -> Needs | None:
    """The list's entry for a project: by its repository first, else by its name. When two entries share a repository, the one whose
    project name is closest to ours is taken."""
    data = _data()
    repo = (getattr(r, "repo", "") or "").lower()
    entries = data.get(repo) or data.get("name:" + _slug(getattr(r, "name", ""))) or []
    if not entries:
        return None
    if len(entries) > 1:
        mine = _slug(getattr(r, "name", ""))
        entries = sorted(entries, key=lambda e: (_slug(e["project"]) != mine, mine not in _slug(e["project"])))
    e = entries[0]
    try:
        return Needs(str(e["project"]), str(e.get("platform", "")), bool(e.get("verified")), tuple(_game(g) for g in e.get("games", ())))
    except (KeyError, TypeError, AttributeError):
        return None


def _words(text: str) -> tuple[str, ...]:
    return tuple(w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP)


def name_words(r) -> tuple[tuple[str, ...], ...]:
    """Word sets (every word must be in a file name) from the game's titles. Titles of one word are left out: too many files would match."""
    n = for_recomp(r)
    out: list[tuple[str, ...]] = []
    for g in (n.games if n else ()):
        for title in (g.title, *g.alt):
            w = _words(title)
            if len(w) >= 2 and w not in out:
                out.append(w)
    return tuple(out)


def describe(n: Needs) -> list[str]:
    """What the page says in a few short lines (one block per game when the project plays several)."""
    lines: list[str] = []
    many = len(n.games) > 1
    for g in n.games:
        head = f"{g.title}: " if many else ""
        if g.kinds:
            ks = [k for k in g.kinds if not (k == "folder" and ({"xex", "xbe"} & set(g.kinds)))]  # (extracted files already say "a folder")
            kinds = [KIND_LABELS.get(k, k.upper()) for k in ks]
            lines.append(f"{head}Wants {' or '.join(kinds)}.")
        if g.regions:
            lines.append(f"{head}Region: {', '.join(g.regions)}.")
        if g.versions and tuple(g.versions) != (g.update_only,):  # ("Base game 1.0.0 only" already says it)
            lines.append(f"{head}Version: {', '.join(g.versions)}.")
        if g.platform and g.platform != n.platform:
            lines.append(f"{head}Console: {PLATFORMS.get(g.platform, g.platform)}.")
        ids = [*g.serials, *g.title_ids]
        if ids:
            lines.append(f"{head}{'Serial' if g.serials else 'Title ID'}: {', '.join(ids[:4])}.")
        if g.dest:
            lines.append(f"{head}Put the files in its \"{g.dest}\" folder" + (" (made for you)." if g.dest_new else "."))
        opt = "optional " if g.update_optional else ""
        named = f" ({', '.join(g.update_named)})" if g.update_named else ""
        if g.update == "merge":
            lines.append(f"{head}Takes the {opt}update merged over the game{named}." + (f" Needs: {', '.join(g.update_need)}." if g.update_need else ""))
        elif g.update == "beside":
            lines.append(f"{head}Takes the {opt}update beside the game{named}." + (f" Needs: {', '.join(g.update_need)}." if g.update_need else ""))
        elif g.update_optional or g.update_named:
            lines.append(f"{head}Update{named or ''}: {'optional' if g.update_optional else 'named by the project'}.")
        if g.update_only:
            lines.append(f"{head}Base game {g.update_only} only, no update.")
        if g.xiso_patched:
            lines.append(f"{head}The XISO must carry extract-xiso's media patch (a plain dump is refused).")
        if g.dlc:
            lines.append(f"{head}DLC: {'needed' if g.dlc == 'needed' else 'taken, but not needed'}.")
    return lines
