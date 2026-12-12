"""Ryubing LDN parties: set up local wireless play with friends so nobody has to guess.

A lobby is made by the game itself, in its local-play menu, so nothing here can create one. What this does is everything around it:

  host    Distill makes a private passphrase and an invite code. The code holds the passphrase and a manifest of the host's files: the
          game, its update, its DLC, its mods and the Ryubing build.
  guest   pastes the code. Distill builds the same manifest from the guest's files and compares the two, saying plainly what differs
          ("the host is on v196608, you have v131072") before anyone boots anything.
  both    Distill sets Ryubing's multiplayer mode and the passphrase in its Config.json, starts the game, and puts those settings back
          when the game closes (see `apply_party` / `restore`).

No Qt, no network: tested on its own (tests/test_ldnparty.py). The settings it writes are the ones Ryubing's LDN guide tells people to
set by hand: mode RyuLDN, the same passphrase, guest internet access off, vsync on.
"""
from __future__ import annotations

import base64
import binascii
import difflib
import json
import os
import re
import secrets
import struct
import sys
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .fingerprint import quick_fingerprint

INVITE_TAG = "DPARTY1"
MAX_MOD_FILES = 4000  # a mod folder is read for its file list, no further than this


class PartyError(Exception):
    """Something that stops a party, in words the person can act on."""


# ---- passphrase --------------------------------------------------------------------------------------------------
_PASSPHRASE = re.compile(r"Ryujinx-[0-9a-fA-F]{8}")


def new_passphrase() -> str:
    """A private passphrase in the one form Ryubing treats as private: 'Ryujinx-' and eight hex digits. Anything else counts as no passphrase,
    which would make the lobby public."""
    return "Ryujinx-" + secrets.token_hex(4)


def valid_passphrase(text: str) -> bool:
    return bool(_PASSPHRASE.fullmatch(text or ""))


# ---- reading a Switch game's name and files ---------------------------------------------------------------------------
_TITLE_TAG = re.compile(r"\[([0-9A-Fa-f]{16})\]")
_VERSION_TAG = re.compile(r"\[v(\d+)\]", re.IGNORECASE)


def name_tags(name: str) -> tuple[str, str]:
    """(title id, version) from the tags dumps carry in their file names: 'Game [0100ABC001234000][v131072].nsp'. '' for what isn't there."""
    t, v = _TITLE_TAG.search(name or ""), _VERSION_TAG.search(name or "")
    return (t.group(1).upper() if t else ""), (v.group(1) if v else "")


def base_title_id(title_id: str) -> str:
    """The game an update belongs to: an update's title id is its game's with 800 at the end."""
    tid = (title_id or "").upper()
    return tid[:-3] + "000" if len(tid) == 16 and tid.endswith("800") else tid


_SIG_SPACE = {0x010000: 0x200 + 0x3C, 0x010001: 0x100 + 0x3C, 0x010002: 0x3C + 0x40,
              0x010003: 0x200 + 0x3C, 0x010004: 0x100 + 0x3C, 0x010005: 0x3C + 0x40}  # signature + padding, by ticket signature type
_RIGHTS_ID_AT = 0x160  # in the ticket body


def nsp_title_id(path: Path) -> str:
    """The title id in the ticket inside an NSP ('' when there is none, or the file is not an NSP). Tickets are not encrypted, so this needs no
    keys; an NSP with standard crypto has no ticket, and its title id is not readable without them."""
    try:
        with path.open("rb") as f:
            head = f.read(16)
            if len(head) < 16 or head[:4] != b"PFS0":
                return ""
            count, strings = struct.unpack("<II", head[4:12])
            if not 0 < count <= 4096 or strings > 1 << 20:
                return ""
            entries = [struct.unpack("<QQII", f.read(24)) for _ in range(count)]
            table = f.read(strings)
            data_start = 16 + 24 * count + strings
            for offset, size, name_at, _pad in entries:
                name = table[name_at:table.find(b"\0", name_at)].decode("utf-8", "replace")
                if not name.lower().endswith(".tik") or size < 0x200:
                    continue
                f.seek(data_start + offset)
                ticket = f.read(min(size, 0x500))
                space = _SIG_SPACE.get(struct.unpack("<I", ticket[:4])[0]) if len(ticket) >= 4 else None
                at = 4 + space + _RIGHTS_ID_AT if space else 0
                if space and len(ticket) >= at + 8:
                    return ticket[at:at + 8].hex().upper()
    except (OSError, struct.error):
        pass
    return ""


@dataclass(frozen=True)
class FileInfo:
    name: str  # the file's name only: nothing of the person's folders goes into an invite
    size: int
    fp: str = ""  # quick fingerprint (see fingerprint.py): the same bytes give the same one
    title_id: str = ""
    version: str = ""

    @property
    def ext(self) -> str:
        return Path(self.name).suffix.lower()


def describe_file(path: Path, read_ticket: bool = False) -> FileInfo:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise PartyError(f"Couldn't read {path.name}: {exc.strerror or exc}") from exc
    tid, ver = name_tags(path.name)
    if not tid and read_ticket and path.suffix.lower() == ".nsp":
        tid = nsp_title_id(path)
    return FileInfo(path.name, size, quick_fingerprint(path, size) or "", tid, ver)


# ---- what Ryubing keeps about a game: its update, DLC and mods -----------------------------------------------------------
def data_dir(exe: Path) -> Path | None:
    """The folder Ryubing keeps its settings in: 'portable' beside the program when it has one, else the system's place for it."""
    if (exe.parent / "portable").is_dir():
        return exe.parent / "portable"
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return Path(base) / "Ryujinx" if base else None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Ryujinx"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Ryujinx"


def _child(parent: Path, name: str) -> Path | None:
    """A file or folder of `parent` by name, ignoring case (Ryubing writes ids in lower case, dumps carry them in upper)."""
    try:
        for p in parent.iterdir():
            if p.name.lower() == name.lower():
                return p
    except OSError:
        pass
    return None


def find_config(data: Path | None) -> Path | None:
    return _child(data, "Config.json") if data is not None else None


def _json_file(path: Path | None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")) if path is not None else None
    except (OSError, ValueError):
        return None


def _game_dir(data: Path, title_id: str) -> Path | None:
    games = _child(data, "games")
    return _child(games, title_id) if games is not None else None


def installed_update(data: Path, title_id: str) -> Path | None:
    """The update file Ryubing has selected for a game (its updates.json), when it is still there."""
    d = _json_file(_child(_game_dir(data, title_id), "updates.json")) if _game_dir(data, title_id) else None
    chosen = d.get("selected") if isinstance(d, dict) else None
    return Path(chosen) if isinstance(chosen, str) and chosen and Path(chosen).is_file() else None


def installed_dlc(data: Path, title_id: str) -> list[Path]:
    """The DLC files Ryubing has added for a game (its dlc.json) that are switched on and still there."""
    d = _json_file(_child(_game_dir(data, title_id), "dlc.json")) if _game_dir(data, title_id) else None
    out = []
    for entry in d if isinstance(d, list) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not Path(entry["path"]).is_file():
            continue
        ncas = [n for n in entry.get("dlc_nca_list") or () if isinstance(n, dict)]
        if not ncas or any(n.get("is_enabled", True) for n in ncas):
            out.append(Path(entry["path"]))
    return out


def _mod_digest(folder: Path) -> str:
    """A short digest of what is in a mod's folder (file names and sizes), so two mods with one name but different files differ."""
    parts, n = [], 0
    for root, _dirs, files in os.walk(folder):
        for name in sorted(files):
            n += 1
            if n > MAX_MOD_FILES:
                break
            p = Path(root) / name
            try:
                parts.append(f"{p.relative_to(folder).as_posix()}:{p.stat().st_size}")
            except (OSError, ValueError):
                continue
    return f"{zlib.crc32(chr(10).join(sorted(parts)).encode('utf-8')):08x}"


def installed_mods(data: Path, title_id: str) -> tuple[str, ...]:
    """The mods and cheats Ryubing would load for a game, as 'name:digest', in order. A mod its mods.json switches off is left out."""
    off: set[str] = set()
    meta = _json_file(_child(_game_dir(data, title_id), "mods.json")) if _game_dir(data, title_id) else None
    for m in (meta.get("mods") if isinstance(meta, dict) else None) or ():
        if isinstance(m, dict) and m.get("enabled") is False and isinstance(m.get("name"), str):
            off.add(m["name"].lower())
    found = []
    roots = [(_child(data, "mods"), "contents"), (_child(data, "sdcard"), "atmosphere/contents")]
    for base, sub in roots:
        folder = base
        for step in sub.split("/") if folder is not None else ():
            folder = _child(folder, step) if folder is not None else None
        game = _child(folder, title_id) if folder is not None else None
        try:
            mods = sorted(p for p in game.iterdir() if p.is_dir()) if game is not None else []
        except OSError:
            mods = []
        found += [f"{p.name}:{_mod_digest(p)}" for p in mods if p.name.lower() not in off]
    return tuple(found)


# ---- the manifest -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Manifest:
    title: str
    title_id: str = ""
    game: FileInfo | None = None
    update: FileInfo | None = None
    dlc: tuple[FileInfo, ...] = ()
    mods: tuple[str, ...] = ()
    build: str = ""  # the Ryubing release this player has

    @property
    def version(self) -> str:
        """The version that is played: the update's when there is one, else the game's own."""
        if self.update:
            return self.update.version
        return self.game.version if self.game else ""


def build_manifest(game_path: Path, title: str, data: Path | None = None, build: str = "") -> Manifest:
    """Everything about one player's copy of a game that has to match for local wireless to work."""
    game = describe_file(game_path, read_ticket=True)
    tid = base_title_id(game.title_id)
    update, dlc, mods = None, [], ()
    if data is not None and tid:
        up = installed_update(data, tid)
        update = describe_file(up) if up else None
        dlc = [describe_file(p) for p in installed_dlc(data, tid)]
        mods = installed_mods(data, tid)
    return Manifest(title, tid, game, update, tuple(dlc), mods, build)


def _file_json(f: FileInfo | None) -> dict | None:
    return None if f is None else {"n": f.name, "s": f.size, "f": f.fp, "i": f.title_id, "v": f.version}


def _file_from(d) -> FileInfo | None:
    if d is None:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("n"), str) or not isinstance(d.get("s"), int):
        raise PartyError("That invite is damaged: a file entry in it can't be read.")
    return FileInfo(d["n"], d["s"], str(d.get("f") or ""), str(d.get("i") or ""), str(d.get("v") or ""))


def manifest_to_json(m: Manifest) -> dict:
    return {"t": m.title, "i": m.title_id, "g": _file_json(m.game), "u": _file_json(m.update),
            "d": [_file_json(f) for f in m.dlc], "o": list(m.mods), "b": m.build}


def manifest_from_json(d) -> Manifest:
    if not isinstance(d, dict) or not isinstance(d.get("t"), str):
        raise PartyError("That invite is damaged: the game's details can't be read.")
    dlc = tuple(f for f in (_file_from(x) for x in d.get("d") or ()) if f is not None)
    return Manifest(d["t"], str(d.get("i") or ""), _file_from(d.get("g")), _file_from(d.get("u")), dlc,
                    tuple(str(x) for x in d.get("o") or ()), str(d.get("b") or ""))


# ---- the invite code --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Invite:
    passphrase: str
    manifest: Manifest
    created: float = 0.0


def _crc(text: str) -> str:
    return f"{zlib.crc32(text.encode('ascii')):08x}"


def encode_invite(inv: Invite) -> str:
    """One line of text to paste into a chat. It carries the passphrase, so whoever has it can join: it is for the friends it was sent to."""
    if not valid_passphrase(inv.passphrase):
        raise PartyError("The passphrase must be 'Ryujinx-' and eight hex digits, or the lobby would be public.")
    raw = json.dumps({"v": 1, "p": inv.passphrase, "c": int(inv.created or time.time()), "m": manifest_to_json(inv.manifest)},
                     separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii").rstrip("=")
    return f"{INVITE_TAG}.{body}.{_crc(body)}"


def decode_invite(text: str) -> Invite:
    """Read a pasted invite. Chat apps wrap lines and add quotes, so whitespace and the usual wrappers are ignored; a typo is caught by the
    checksum before anything is read."""
    clean = re.sub(r"\s+", "", text or "").strip("\"'<>`")
    if not clean.upper().startswith(INVITE_TAG + "."):
        raise PartyError("That isn't a Distill party invite. It starts with DPARTY1.")
    parts = clean.split(".")
    if len(parts) != 3 or not parts[1]:
        raise PartyError("That invite is incomplete: copy the whole line.")
    body, check = parts[1], parts[2].lower()
    if _crc(body) != check:
        raise PartyError("That invite has a typo or is cut short: copy it again.")
    try:
        data = json.loads(zlib.decompress(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))).decode("utf-8"))
    except (binascii.Error, zlib.error, ValueError) as exc:
        raise PartyError("That invite can't be read: copy it again.") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise PartyError("That invite is from a newer Distill. Update Distill and ask for a new one.")
    if not valid_passphrase(str(data.get("p") or "")):
        raise PartyError("That invite's passphrase isn't a private one, so it isn't safe to use.")
    created = data.get("c")
    return Invite(data["p"], manifest_from_json(data.get("m")), float(created) if isinstance(created, (int, float)) else 0.0)


# ---- finding the game in a library, and comparing ---------------------------------------------------------------------
def _flat(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"\[[^\]]*\]|\([^)]*\)", "", text or "").lower())


def rank_games(candidates: list[tuple[str, str]], want: Manifest) -> list[int]:
    """Which of the player's games (file path, title) is the invite's, best first. A title id in the file name settles it; else the closest
    title wins, and only a close one is listed."""
    scored = []
    for i, (path, title) in enumerate(candidates):
        tid, _v = name_tags(Path(path).name)
        if want.title_id and base_title_id(tid) == want.title_id:
            scored.append((2.0, i))
            continue
        a, b = _flat(title), _flat(want.title)
        ratio = difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0
        if ratio >= 0.8:
            scored.append((ratio, i))
    return [i for _score, i in sorted(scored, key=lambda s: (-s[0], s[1]))]


@dataclass(frozen=True)
class Finding:
    level: str  # "ok" | "info" | "warn" | "bad"
    what: str  # "game" | "update" | "dlc" | "mods" | "build"
    text: str


def _ver(v: str) -> str:
    return f"v{v}" if v else "an unknown version"


def _compare_file(label: str, theirs: FileInfo | None, mine: FileInfo | None, what: str) -> list[Finding]:
    if theirs is None and mine is None:
        return []
    if theirs is None:
        return [Finding("bad", what, f"You have a {label} ({_ver(mine.version)}) the host doesn't, so you would be on different versions.")]
    if mine is None:
        return [Finding("bad", what, f"The host has a {label} ({_ver(theirs.version)}, {theirs.name}) and you don't have one for it.")]
    if theirs.fp and theirs.fp == mine.fp and theirs.size == mine.size:
        return [Finding("ok", what, f"Your {label} is the same file as the host's.")]
    if theirs.version and mine.version and theirs.version != mine.version:
        return [Finding("bad", what, f"The host's {label} is {_ver(theirs.version)}, yours is {_ver(mine.version)}.")]
    if theirs.version and mine.version:
        if theirs.ext == mine.ext:
            return [Finding("warn", what, f"Your {label} says {_ver(mine.version)} like the host's, but the contents differ: one may be modified or damaged.")]
        return [Finding("info", what, f"Your {label} is a different dump ({mine.ext or 'file'} vs {theirs.ext or 'file'}) of {_ver(mine.version)}: it should match.")]
    return [Finding("warn", what, f"Your {label} is a different file from the host's, and its version can't be read from the name, so a match can't be confirmed.")]


def compare(host: Manifest, mine: Manifest | None) -> list[Finding]:
    """What differs between the host's files and mine, worst first. No 'bad' finding means the files are fit to play together."""
    if mine is None or mine.game is None:
        return [Finding("bad", "game", f"You don't have {host.title} in your library.")]
    out: list[Finding] = []
    if host.title_id and mine.title_id and host.title_id != mine.title_id:
        return [Finding("bad", "game", f"That is a different game: the host's is {host.title_id}, this one is {mine.title_id}.")]
    if host.update or mine.update:  # an update decides the version played, so the base files only need to be the same game
        if host.game and mine.game and host.game.fp and host.game.fp == mine.game.fp:
            out.append(Finding("ok", "game", "Your game file is the same as the host's."))
    else:
        out += _compare_file("game file", host.game, mine.game, "game")
    out += _compare_file("update", host.update, mine.update, "update")
    theirs, own = {_dlc_key(f): f for f in host.dlc}, {_dlc_key(f): f for f in mine.dlc}
    for key, f in theirs.items():
        if key not in own:
            out.append(Finding("warn", "dlc", f"The host has DLC you don't: {f.name}."))
        elif f.fp and own[key].fp and f.fp != own[key].fp:
            out.append(Finding("warn", "dlc", f"Your copy of {f.name} differs from the host's."))
    for key, f in own.items():
        if key not in theirs:
            out.append(Finding("info", "dlc", f"You have DLC the host doesn't: {f.name}. It may change what the game offers."))
    if set(host.mods) != set(mine.mods):
        out.append(Finding("warn", "mods", "Your mods and cheats differ from the host's. A mod that changes the game can desync a session "
                                           f"(host {len(host.mods)}, you {len(mine.mods)})."))
    if host.build and mine.build and host.build != mine.build:
        out.append(Finding("info", "build", f"The host uses Ryubing {host.build}, you have {mine.build}. Update if the lobby won't connect."))
    if not any(f.what == "game" for f in out):
        out.insert(0, Finding("ok", "game", "Same game."))
    order = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
    return sorted(out, key=lambda f: order[f.level])


def _dlc_key(f: FileInfo) -> str:
    return f.title_id or _flat(Path(f.name).stem)


def ready(findings: list[Finding]) -> bool:
    return not any(f.level == "bad" for f in findings)


# ---- Ryubing's settings -----------------------------------------------------------------------------------------------
MODE_KEY, PASS_KEY = "multiplayer_mode", "multiplayer_ldn_passphrase"
GUEST_KEY, VSYNC_KEY = "enable_internet_access", "enable_vsync"
RYULDN_NUMBER, RYULDN_NAME = 1, "LdnRyu"  # MultiplayerMode is Disabled, LdnRyu, LdnMitm; the file holds the number or the name


def read_config(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise PartyError("Ryubing's settings file (Config.json) couldn't be read. Open Ryubing once, close it, and try again.") from exc
    if not isinstance(data, dict):
        raise PartyError("Ryubing's settings file (Config.json) isn't what was expected.")
    return data


def _write_config(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".distill-tmp")
    try:
        tmp.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        raise PartyError(f"Couldn't save Ryubing's settings: {exc.strerror or exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)


def party_changes(cfg: dict, passphrase: str) -> dict[str, Any]:
    """The settings a party needs that are not already so. Keys Ryubing's file doesn't have (a build that names them differently) are left alone,
    except the mode and passphrase, which are what the party is."""
    want: dict[str, Any] = {MODE_KEY: RYULDN_NAME if isinstance(cfg.get(MODE_KEY), str) else RYULDN_NUMBER, PASS_KEY: passphrase}
    if isinstance(cfg.get(GUEST_KEY), bool):
        want[GUEST_KEY] = False
    if isinstance(cfg.get(VSYNC_KEY), bool):
        want[VSYNC_KEY] = True
    return {k: v for k, v in want.items() if cfg.get(k, object()) != v}


@dataclass
class Pending:
    """What a party changed in Ryubing's settings, kept so it can be put back when the game closes (or the next time Distill starts)."""
    path: str
    applied: dict[str, Any] = field(default_factory=dict)  # the values written
    saved: dict[str, Any] = field(default_factory=dict)  # key -> {"had": bool, "value": ...} before

    def to_json(self) -> str:
        return json.dumps({"path": self.path, "applied": self.applied, "saved": self.saved})

    @staticmethod
    def from_json(text: str) -> Pending | None:
        try:
            d = json.loads(text) if text else None
        except ValueError:
            return None
        if not isinstance(d, dict) or not isinstance(d.get("path"), str) or not isinstance(d.get("applied"), dict) \
                or not isinstance(d.get("saved"), dict):
            return None
        return Pending(d["path"], d["applied"], d["saved"])


def apply_party(config: Path, passphrase: str) -> Pending:
    """Set Ryubing up for a party: RyuLDN, this passphrase, guest internet off, vsync on. The old values are returned so `restore` can put them back."""
    if not valid_passphrase(passphrase):
        raise PartyError("The passphrase must be 'Ryujinx-' and eight hex digits.")
    cfg = read_config(config)
    changes = party_changes(cfg, passphrase)
    saved = {k: {"had": k in cfg, "value": cfg.get(k)} for k in changes}
    if changes:
        try:
            backup = config.with_name(config.stem + ".distill-backup" + config.suffix)
            backup.write_bytes(config.read_bytes())
        except OSError:
            pass  # a convenience: the settings are also kept in `saved`
        _write_config(config, {**cfg, **changes})
    return Pending(str(config), changes, saved)


def restore(pending: Pending) -> bool:
    """Put back what `apply_party` changed. A setting the person changed in the meantime stays as they set it. True when the file was rewritten."""
    path = Path(pending.path)
    if not path.is_file() or not pending.applied:
        return False
    cfg = read_config(path)
    out, changed = dict(cfg), False
    for key, ours in pending.applied.items():
        if key not in cfg or cfg[key] != ours:
            continue
        old = pending.saved.get(key) or {}
        if old.get("had"):
            out[key] = old.get("value")
        else:
            out.pop(key, None)
        changed = True
    if changed:
        _write_config(path, out)
    return changed
