"""PC recomps: a catalog of native PC ports built from a game you already own, with one-click install from each project's
own GitHub releases, update checks, "do I own the game?" matching against the library, and cover art.

Nothing here imports Qt. Nothing here ships, fetches or copies a game, ROM or asset: a project's own release is
downloaded, and the player's own dump is only ever read (hashed) to see whether it is the right one.

    catalog (assets/recomps.json, plus an optional distill_recomps_catalog.json in the data folder)
      -> Recomp                      one project: game, console, repo, which dump it needs
    GitHub releases API              latest_release() / pick_asset() choose the download for this OS
    Installer                        download, verify, unpack, find the executable; records it in the Store
    match_library()                  library report entries -> RomMatch per recomp (verified / likely / mismatch)
    fetch_cover()                    SteamGridDB poster (with a key) -> LaunchBox poster -> the catalog's own cover (else a placeholder)

Run `python -m distill.recomps hash <file>` to print the checksums a catalog entry's "rom" block wants.
"""
from __future__ import annotations

import html as html_lib

import filecmp
import http.client
import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Callable, Iterable

from . import apikeys, layout, lbthrottle, needs
from .constants import APP_NAME, ASSETS_DIR
from .layout import CONFIG_DIR, RECOMPS_DIR
from .github_auth import github_token, reveal
from .models import fmt_size
from .systems import system_of_name


USER_AGENT = f"{APP_NAME}-recomps"
UNKNOWN_SYSTEM = "Unknown"
SOURCE_TTL = 6 * 3600  # how long a downloaded catalog source is reused
DISCOVER_TTL = 24 * 3600
RELEASE_TTL = 3600  # seconds a release listing is trusted before GitHub is asked again
ART_RETRY = 7 * 86400  # a game with no cover found is not searched for again for a week
MAX_ART_BYTES = 6 << 20
HASH_LIMIT = 512 << 20  # larger dumps (disc images) are matched by name: hashing them would take minutes each
ARCHIVE_SUFFIXES = (".zip", ".7z", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")
SINGLE_FILE_SUFFIXES = (".appimage", ".exe")
SKIP_SUFFIXES = (".sha256", ".sha1", ".md5", ".sig", ".asc", ".txt", ".md", ".pdb", ".zsync", ".json", ".yml", ".yaml",
                 ".deb", ".rpm", ".msi", ".pkg", ".apk", ".ipa", ".flatpak", ".snap", ".blockmap", ".dsym")


# ---- where things live ---------------------------------------------------------------------------------------
ROOT: Path | None = None  # tests point this at a temp folder


LIBRARY_MARKERS = ("games.db", "state.json", "emulators_state.json")  # what says a folder already holds the player's library and installs


def holds_library(folder: Path) -> bool:
    return any((folder / name).is_file() for name in LIBRARY_MARKERS)


def root() -> Path:
    """./data/recomps beside the app. Only a source checkout falls back to %LOCALAPPDATA% / ~/.local/share, and only for a library that
    doesn't exist yet: the packaged builds are portable (see layout.home).

    The folder that already holds the library always wins, even when it can't be written to right now. Falling through to the next folder
    used to open a fresh, empty games.db there, and to the player that looks like every library folder, RomM server and play time being
    forgotten (it happened on the first start after an update, while a virus scanner was busy with the new files)."""
    global ROOT
    if ROOT is None:
        ROOT = layout.home(RECOMPS_DIR, layout.fallback_bases("recomps"), holds_library, f"{APP_NAME.lower()}_recomps",
                           rank=lambda h: not (h / "games.db").is_file())  # the Games library first, then a folder with only installs
    return ROOT


def bundled_catalog() -> Path:
    return ASSETS_DIR / "recomps.json"


def user_catalog() -> Path:
    return CONFIG_DIR / "distill_recomps_catalog.json"  # the player's own additions and overrides, same format


def platform_key() -> str:
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def machine_key() -> str:
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x64"


# ---- the catalog ----------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RomSpec:
    """Which dump a project needs. `sha1` / `crc32` make a match verified; `names` (words that must all appear in a
    file name) make it likely. `exts` are the raw dump formats the project can read ('' = any)."""
    sha1: tuple[str, ...] = ()
    crc32: tuple[str, ...] = ()
    names: tuple[tuple[str, ...], ...] = ()
    exts: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class Recomp:
    id: str
    name: str  # the project's name: "Ship of Harkinian"
    game: str  # the game it plays: "The Legend of Zelda: Ocarina of Time"
    system: str  # a name systems.py uses: "Nintendo 64"
    repo: str  # "owner/name" on GitHub
    description: str = ""
    tags: tuple[str, ...] = ()
    website: str = ""
    discord: str = ""
    cover: str = ""  # a direct image address, when the project publishes one
    cover_path: str = ""  # an image inside the repo ("docs/cover.png")
    launchbox_id: str = ""  # a LaunchBox Games Database id, to skip the search
    asset: dict = field(default_factory=dict)  # per platform, a regex for the right release file when the guess is wrong
    exe: str = ""  # regex for the executable inside the download when the guess is wrong
    rom: RomSpec = RomSpec()
    platforms: tuple[str, ...] = ("windows", "linux", "macos")
    setup: str = ""  # one line of first-run advice shown on the page
    source: str = ""  # where the entry came from when it is not the bundled catalog ("" = bundled)
    stars: int = 0  # GitHub stars, when the source says (curation uses it)
    updated: str = ""  # date of the last commit (YYYY-MM-DD), when the source says
    score: float = 0.0  # the source's own quality score, used to pick one project per game
    others: tuple[tuple[str, str], ...] = ()  # (name, repo) of other projects for the same game that curation folded in
    ai: str = ""  # what the project says about AI in its code: "none", "assisted" or "generated" ("" = it doesn't say, or nobody asked)
    ai_note: str = ""  # the project's own words on it
    latest: str = ""  # the newest stable release tag the catalog knows (a hint: GitHub has the last word), "" = not known
    latest_at: str = ""  # the date of that release (YYYY-MM-DD)
    host: str = ""  # where a project that isn't on GitHub lives: its site's https address ("https://git.magicbean.dev"); "" = GitHub
    completeness: str = ""  # how far along the project says it is: "playable", "mostly", "partial" or "wip" ("" = it doesn't say)
    completeness_note: str = ""  # the project's own words on it
    deck: str = ""  # what it says about the Steam Deck: "verified", "works" or "mentioned" ("" = nothing)
    deck_note: str = ""
    features: tuple[tuple[str, str], ...] = ()  # (kind, the project's own words) for what it offers: kinds in FEATURE_LABELS
    uploaded_by: str = ""  # who put its release files up: "owner", "bot", "regular" (a regular contributor) or "other"
    uploaders: tuple[str, ...] = ()
    license: str = ""
    owner_since: str = ""  # when the owner's account was made (YYYY-MM-DD)
    scanned_at: str = ""  # when its downloads were last scanned for malware, and nothing was found (YYYY-MM-DD)
    downloads: int = 0  # how many times its releases have been downloaded
    takedown: bool = False  # Decomp Buddy says its host took it down
    archived: bool = False  # its owner archived it: no more builds
    listed: str = ""  # when Decomp Buddy first listed it (YYYY-MM-DD)
    delisted: bool = False  # installed here, but no longer in any list Distill reads (see build_catalog)
    folded: tuple["Recomp", ...] = ()  # the other projects for this game that curation put behind this one (see `others`, which names them)


def _tuple(v) -> tuple:
    return tuple(v) if isinstance(v, (list, tuple)) else ((v,) if v else ())


def _recomp(d: dict) -> Recomp:
    host = forge_base(str(d.get("host") or ""))
    if d.get("host") and not host:
        raise KeyError("host")  # a site Distill won't contact: the entry is skipped, not quietly read as a GitHub project of the same name
    r = d.get("rom") or {}
    rom = RomSpec(tuple(s.lower() for s in _tuple(r.get("sha1"))), tuple(s.lower().zfill(8) for s in _tuple(r.get("crc32"))),
                  tuple(tuple(w.lower() for w in (n.split() if isinstance(n, str) else n)) for n in _tuple(r.get("names"))),
                  tuple(e.lower() for e in _tuple(r.get("exts"))), r.get("note", ""))
    return Recomp(
        id=d["id"], name=d["name"], game=d.get("game") or resolve_game(d["name"], d.get("description", ""), always=True), system=d["system"], repo=d["repo"],
        description=d.get("description", ""), tags=_tuple(d.get("tags")), website=d.get("website", ""),
        discord=d.get("discord", ""), cover=d.get("cover", ""), cover_path=d.get("cover_path", ""),
        launchbox_id=str(d.get("launchbox_id", "")), asset=dict(d.get("asset") or {}), exe=d.get("exe", ""), rom=rom,
        platforms=_tuple(d.get("platforms")) or ("windows", "linux", "macos"), setup=d.get("setup", ""), host=host)


def load_catalog(paths: Iterable[Path] | None = None) -> list[Recomp]:
    """The bundled catalog, then the player's own file on top (same id replaces; a new id adds). A bad file is skipped."""
    out: dict[str, Recomp] = {}
    for path in paths if paths is not None else (bundled_catalog(), user_catalog()):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for d in data.get("recomps", data) if isinstance(data, dict) else data:
            try:
                rc = _recomp(d)
            except (KeyError, TypeError, AttributeError):
                continue
            out[rc.id] = rc
    return sorted(out.values(), key=lambda r: (r.game.casefold(), r.name.casefold()))


# ---- the player's own projects ----------------------------------------------------------------------------------
CUSTOM_SOURCE = "Your own list"  # what the page says in "Listed by" for an entry from the player's own file
CUSTOM_KINDS = {"Static recompilation": "Recomp", "Decompilation": "Decomp", "Source port": "Source port", "Engine remake": "Engine remake"}
PLATFORM_NAMES = {"windows": "Windows", "linux": "Linux", "macos": "macOS"}


def parse_repo(text: str) -> str:
    """'owner/name' from a GitHub address or the short form. Anything else is an error in plain words."""
    t = (text or "").strip()
    t = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", t, flags=re.IGNORECASE)
    parts = [p for p in t.split("?")[0].split("#")[0].split("/") if p]
    if len(parts) < 2:
        raise RecompError("Enter a GitHub address like github.com/owner/name, or owner/name.")
    owner, name = parts[0], re.sub(r"\.git$", "", parts[1])
    if not re.fullmatch(r"[\w.-]+", owner) or not re.fullmatch(r"[\w.-]+", name):
        raise RecompError("That doesn't look like a GitHub repository.")
    return f"{owner}/{name}"


_HOST_LIKE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.IGNORECASE)
_PAGE_WORDS = {"releases", "tags", "issues", "merge_requests", "pulls", "tree", "blob", "commits", "wikis", "src", "raw", "actions", "packages"}
_PROJECT_HELP = "Enter a GitHub address like github.com/owner/name (or owner/name), or a project on another site like https://git.example.com/owner/name."


def parse_project(text: str) -> tuple[str, str]:
    """(host, 'owner/name') from what the person typed: a GitHub address or the short form (host ''), or the address of a project on
    another site, GitLab or a Forgejo/Gitea server of its own (host is that site's https address). A page of the project (its
    releases, an issue) is fine: the address is cut back to the project. Anything else is an error in plain words."""
    t = (text or "").strip()
    gh = re.match(r"^(?:https?://)?(?:www\.)?github\.com/(.*)$", t, re.IGNORECASE)
    scheme = re.match(r"^([a-z][a-z0-9+.-]*)://", t, re.IGNORECASE)
    parts = [p for p in t.split("?")[0].split("#")[0].split("/") if p]
    # (owner/name is two parts, so a name that looks like a site followed by two more parts is an address without its https://)
    bare = not scheme and len(parts) >= 3 and bool(_HOST_LIKE.fullmatch(parts[0]))
    if gh or not (scheme or bare):
        try:
            return "", parse_repo(gh.group(1) if gh else t)
        except RecompError as exc:
            raise RecompError(_PROJECT_HELP if "Enter a GitHub address" in str(exc) else str(exc)) from exc
    url = t if scheme else "https://" + t
    base = forge_base(url)
    if not base:
        if scheme and scheme.group(1).lower() != "https":
            raise RecompError("Only https:// addresses can be added.")
        raise RecompError("Distill can only use a public https:// site (not an address made of numbers or one on your own network).")
    segs = [urllib.parse.unquote(p) for p in urllib.parse.urlsplit(url).path.split("/") if p]
    if "-" in segs:  # GitLab's own marker between a project and its pages
        segs = segs[:segs.index("-")]
    else:
        for i, seg in enumerate(segs):
            if i >= 2 and seg in _PAGE_WORDS:
                segs = segs[:i]
                break
    if forge_kind(base) != "gitlab":
        segs = segs[:2]  # (Forgejo and Gitea have no sub-groups)
    if segs:
        segs[-1] = re.sub(r"\.git$", "", segs[-1])
    if len(segs) < 2 or not all(re.fullmatch(r"[\w.-]+", seg) for seg in segs):
        raise RecompError(f"That doesn't look like a project address on {urllib.parse.urlsplit(base).hostname}. It should end in owner/name.")
    return base, "/".join(segs)


def is_custom(r: Recomp) -> bool:
    return r.source == CUSTOM_SOURCE


def custom_id(repo: str, host: str = "") -> str:
    site = urllib.parse.urlsplit(host).hostname + "-" if host else ""  # (the same owner/name can exist on two sites)
    return "custom-" + _slug(site + repo.replace("/", "-"))


def read_user_entries() -> list[dict]:
    """The raw entries of the player's own file (hand-written overrides included), or [] when there is none or it is unreadable."""
    try:
        data = json.loads(user_catalog().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("recomps", data) if isinstance(data, dict) else data
    return [d for d in items if isinstance(d, dict)] if isinstance(items, list) else []


def _write_user_entries(entries: list[dict]) -> None:
    path = user_catalog()
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"recomps": entries}, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        raise RecompError(f"Couldn't save your list: {exc}") from exc


def save_user_entry(entry: dict) -> None:
    """Add an entry to the player's own file, or replace the one with the same id. Everything else in the file is kept as it was."""
    entries = read_user_entries()
    for i, d in enumerate(entries):
        if d.get("id") == entry["id"]:
            entries[i] = entry
            break
    else:
        entries.append(entry)
    _write_user_entries(entries)


def remove_user_entry(rid: str) -> bool:
    entries = read_user_entries()
    kept = [d for d in entries if d.get("id") != rid]
    if len(kept) == len(entries):
        return False
    _write_user_entries(kept)
    return True


def _phrases(text: str) -> list[str]:
    return [t for t in re.split(r"[;,\n]+", text or "") if t.strip()]


def custom_entry(repo: str, name: str, game: str, system: str, *, kind: str = "Static recompilation", description: str = "", website: str = "",
                 discord: str = "", platforms: Iterable[str] = (), setup: str = "", cover: str = "", asset: dict | None = None, exe: str = "",
                 rom_names: str = "", rom_exts: str = "", rom_sha1: str = "", rom_note: str = "", rid: str = "", host: str = "") -> dict:
    """One entry for the player's own file, checked. Raises RecompError in plain words for anything that would make a broken entry.
    `rom_names` is phrases separated by ';' or newlines (each phrase's words must all appear in a dump's name); `rom_exts` and
    `rom_sha1` are lists separated by spaces or commas. `repo` is a project address (see parse_project), so a project on GitLab or its own
    Forgejo can be given as its address; `host` names the site when `repo` is only owner/name."""
    host, repo = parse_project(f"{host.rstrip('/')}/{repo}" if host else repo)
    name, game, system = name.strip(), game.strip(), system.strip()
    if not name:
        raise RecompError("Give the project a name.")
    if not game:
        raise RecompError("Say which game it plays.")
    if not system:
        raise RecompError("Say which console the game is for.")
    for label, url in (("website", website), ("Discord", discord), ("cover image", cover)):
        if url.strip() and not re.match(r"https?://\S+$", url.strip()):
            raise RecompError(f"The {label} address must start with http:// or https://.")
    plats = tuple(p for p in platforms if p in PLATFORM_NAMES) or tuple(PLATFORM_NAMES)
    patterns = {p: v.strip() for p, v in (asset or {}).items() if p in PLATFORM_NAMES and v.strip()}
    for label, pattern in [*((f"{PLATFORM_NAMES[p]} file", v) for p, v in patterns.items()), ("program", exe.strip())]:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise RecompError(f"The {label} pattern isn't valid: {exc}.") from exc
    sha1 = [s.lower() for s in re.split(r"[\s,;]+", rom_sha1.strip()) if s]
    if bad := [s for s in sha1 if not re.fullmatch(r"[0-9a-f]{40}", s)]:
        raise RecompError(f"'{bad[0]}' isn't a SHA-1 (40 letters and digits, 0-9 and a-f).")
    exts = [("." + e.lstrip(".")).lower() for e in re.split(r"[\s,;]+", rom_exts.strip()) if e.strip(".")]
    rom = {k: v for k, v in (("names", [n.split() for n in _phrases(rom_names) if n.split()]), ("exts", exts), ("sha1", sha1),
                             ("note", rom_note.strip())) if v}
    entry = {"id": rid or custom_id(repo, host), "name": name, "game": game, "system": system, "repo": repo, "host": host,
             "description": description.strip(), "tags": [CUSTOM_KINDS[kind]] if kind in CUSTOM_KINDS else [],
             "website": website.strip(), "discord": discord.strip(), "cover": cover.strip(),
             "platforms": list(plats) if set(plats) != set(PLATFORM_NAMES) else [], "setup": setup.strip(),
             "asset": patterns, "exe": exe.strip(), "rom": rom}
    return {k: v for k, v in entry.items() if v or k in ("id", "name", "game", "system", "repo")}


_KIND_WORDS = (("Static recompilation", ("static-recompilation", "static recompilation", "recompilation", "recomp", "recompiled")),
               ("Decompilation", ("decompilation", "decomp", "decompiled")),
               ("Source port", ("source-port", "source port")),
               ("Engine remake", ("engine-remake", "engine remake", "reimplementation", "re-implementation")))
_SYSTEM_WORDS = {"n64": "Nintendo 64", "nintendo-64": "Nintendo 64", "gamecube": "GameCube", "gc": "GameCube", "wii": "Wii", "snes": "SNES",
                 "nes": "NES", "gba": "Game Boy Advance", "nds": "Nintendo DS", "3ds": "Nintendo 3DS", "psx": "PlayStation", "ps1": "PlayStation",
                 "ps2": "PlayStation 2", "psp": "PSP", "dreamcast": "Dreamcast", "saturn": "Sega Saturn", "genesis": "Mega Drive",
                 "megadrive": "Mega Drive", "xbox": "Xbox", "xbox360": "Xbox 360", "xbox-360": "Xbox 360"}


def guess_kind(topics: Iterable[str], description: str) -> str:
    """The kind of project a repository's topics (then its description) say it is, or ''."""
    for text in ([t.lower() for t in topics], [description.lower()]):
        for label, words in _KIND_WORDS:
            if any(w in t for t in text for w in words):
                return label
    return ""


def guess_system(topics: Iterable[str], description: str) -> str:
    for t in topics:
        t = t.lower()
        if t in _SYSTEM_WORDS:
            return _SYSTEM_WORDS[t]
        if s := system_of_name(t.replace("-", " ")):
            return s
    for w in re.findall(r"[a-z0-9]+", description.lower()):
        if w in _SYSTEM_WORDS:
            return _SYSTEM_WORDS[w]
    return ""


@dataclass(slots=True)
class RepoReport:
    """What Distill could see about a repository before it is added to the player's own list."""
    repo: str
    host: str = ""  # the site a project that isn't on GitHub lives on ("" = GitHub)
    error: str = ""
    name: str = ""
    game: str = ""
    system: str = ""
    kind: str = ""
    description: str = ""
    website: str = ""
    stars: int = 0
    archived: bool = False
    pushed: str = ""
    release: str = ""
    released: str = ""
    downloads: dict = field(default_factory=dict)  # platform -> (file name, size, release tag)
    prerelease_only: bool = False

    @property
    def ok(self) -> bool:
        return not self.error


def _pretty_name(repo_name: str) -> str:
    words = re.sub(r"[-_.]+", " ", repo_name).strip()
    return words if any(c.isupper() for c in words) else words.title()


def inspect_repo(text: str, store: Store | None = None) -> RepoReport:
    """Look at a repository for the Add recomp window: what it says it is, how active it is, and which of this app's platforms it
    publishes a download for. Never raises: a problem comes back in `error`. Nothing is saved or downloaded."""
    try:
        host, repo = parse_project(text)
    except RecompError as exc:
        return RepoReport(repo=str(text), error=str(exc))
    rep = RepoReport(repo=repo, host=host)
    if host:
        return _inspect_forge(rep, store)
    try:
        facts = json.loads(_get(f"https://api.github.com/repos/{repo}", store.token() if store else "", "application/vnd.github+json"))
    except urllib.error.HTTPError as exc:
        rep.error = ("That repository doesn't exist, or it is private." if exc.code == 404 else
                     "GitHub is rate-limiting this PC. Try again later, or add a GitHub key under Settings > API Keys > Updates."
                     if exc.code in (403, 429) else f"GitHub answered {exc.code}.")
        return rep
    except (urllib.error.URLError, OSError, ValueError):
        rep.error = "Couldn't reach GitHub."
        return rep
    if isinstance(facts, dict):
        rep.repo = str(facts.get("full_name") or repo)  # GitHub's own capitalisation
        rep.description = str(facts.get("description") or "").strip()
        rep.website = str(facts.get("homepage") or "").strip() if re.match(r"https?://", str(facts.get("homepage") or "")) else ""
        rep.stars, rep.archived, rep.pushed = int(facts.get("stargazers_count") or 0), bool(facts.get("archived")), str(facts.get("pushed_at") or "")[:10]
        topics = [str(t) for t in facts.get("topics") or []]
        rep.name = _pretty_name(str(facts.get("name") or repo.split("/")[1]))
        rep.kind, rep.system = guess_kind(topics, rep.description), guess_system(topics, rep.description)
        rep.game = tidy_game(resolve_game(rep.name, rep.description, always=True))
    try:
        rels = releases(rep.repo, store, force=True)
    except RecompError as exc:
        rep.error = str(exc) if "rate-limiting" in str(exc) or "reach" in str(exc) else ""
        return rep  # no releases yet is not an error: a new project can be added before its first build
    return _fill_downloads(rep, rels)


def _fill_downloads(rep: RepoReport, rels: list[Release]) -> RepoReport:
    """Which of this app's platforms the releases have a download for (the same test an install uses), and the newest release."""
    probe = Recomp("probe", rep.name or rep.repo, rep.game, rep.system, rep.repo)
    for plat in PLATFORM_NAMES:
        found = choose_release(rels, probe, plat, "arm64" if plat == "macos" else "x64")
        if found:
            rel, asset = found
            rep.downloads[plat] = (asset["name"], int(asset.get("size") or 0), rel.tag)
    if rels:
        rep.release, rep.released = rels[0].tag, rels[0].published
        rep.prerelease_only = all(r.prerelease for r in rels)
    return rep


def _inspect_forge(rep: RepoReport, store: Store | None) -> RepoReport:
    """inspect_repo for a project on GitLab or a Forgejo/Gitea server: the same questions, asked of that site's own API. No login is sent."""
    base, repo = rep.host, rep.repo
    kind, site = forge_kind(base), urllib.parse.urlsplit(base).hostname
    url = f"{base}/api/v4/projects/{urllib.parse.quote(repo, safe='')}" if kind == "gitlab" else f"{base}/api/v1/repos/{repo}"
    try:
        facts = json.loads(_get(url, accept="application/json"))
    except urllib.error.HTTPError as exc:
        rep.error = (f"That project doesn't exist on {site}, or it is private." if exc.code in (401, 403, 404) else
                     f"{site} is rate-limiting this PC. Try again later." if exc.code == 429 else f"{site} answered {exc.code}.")
        return rep
    except (urllib.error.URLError, OSError, ValueError):
        rep.error = f"Couldn't reach {site}."
        return rep
    if isinstance(facts, dict):
        gitlab = kind == "gitlab"
        rep.description = str(facts.get("description") or "").strip()
        homepage = "" if gitlab else str(facts.get("website") or "").strip()  # (a GitLab project's own address is not a homepage)
        rep.website = homepage if re.match(r"https://", homepage) else ""
        rep.stars = int(facts.get("star_count" if gitlab else "stars_count") or 0)
        rep.archived = bool(facts.get("archived"))
        rep.pushed = str(facts.get("last_activity_at" if gitlab else "updated_at") or "")[:10]
        topics = [str(t) for t in (facts.get("topics") or facts.get("tag_list") or [])]
        rep.name = _pretty_name(str(facts.get("name") or repo.split("/")[-1]))
        rep.kind, rep.system = guess_kind(topics, rep.description), guess_system(topics, rep.description)
        rep.game = tidy_game(resolve_game(rep.name, rep.description, always=True))
    try:
        rels = forge_releases(base, repo, store, force=True)
    except RecompError as exc:
        rep.error = str(exc) if "rate-limiting" in str(exc) or "reach" in str(exc) else ""
        return rep  # no releases yet is not an error: a new project can be added before its first build
    return _fill_downloads(rep, rels)


# ---- extra catalogs: community lists and GitHub topic search ---------------------------------------------------
def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _name_words(text: str) -> tuple[str, ...]:
    return tuple(w for w in _TOKEN_SPLIT.split(text.lower()) if w)


_PLATFORM_SUFFIX = re.compile(r"\s+(?:(?:for|on)\s+(?:the\s+)?|-\s*)?(?:windows(?:\s*(?:pc|10|11))?|pc|linux|mac\s*os|macos|mac|steam\s*deck|desktop)"
                              r"(?:\s+port)?\s*$", re.IGNORECASE)


# Abbreviations projects use for an edition or expansion, spelled out so the poster search can find the game.
_ABBREVS = {"notr": "Night of the Raven"}
_ABBREV_RX = re.compile(r"\b(" + "|".join(_ABBREVS) + r")\b", re.IGNORECASE)


def _expand_abbrevs(title: str) -> str:
    """'Gothic 2 NOTR' is 'Gothic 2 Night of the Raven'."""
    return _ABBREV_RX.sub(lambda m: _ABBREVS[m[1].lower()], title)


def tidy_game(game: str) -> str:
    """A game title without the platform a port names on the end: 'Bloodborne for Windows' is 'Bloodborne'. Only PC and desktop
    platforms are removed (the console is kept in its own column), and never down to nothing."""
    game = _expand_abbrevs(game)
    cleaned = _PLATFORM_SUFFIX.sub("", game.strip()).rstrip(" -:")
    return cleaned if cleaned and len(cleaned) < len(game.strip()) and _sig_words(cleaned) else game


# What each project is, as the Awesome Decomp Games site sorts them. The first word of each pair is the label shown; the
# set is the tags (as lists and the catalog write them) that put a project under it.
KINDS = (("Static recompilation", {"recomp", "recompilation", "static recomp", "static recompilation", "static-recomp"}),
         ("Decompilation", {"decomp", "decompilation"}),
         ("Source port", {"source port", "source-port"}),
         ("Engine remake", {"engine remake", "engine-remake"}))
OTHER_KIND = "Other"


def kinds_of(r: Recomp) -> tuple[str, ...]:
    """Every kind a project belongs to (a few are both a recomp and a port), or ('Other',) when its tags don't say."""
    tags = {t.casefold() for t in r.tags}
    return tuple(label for label, keys in KINDS if tags & keys) or (OTHER_KIND,)


def kinds_in(catalog: Iterable[Recomp]) -> list[str]:
    """The kinds actually present, in the order above (Other last), for the filter's list."""
    present = {k for r in catalog for k in kinds_of(r)}
    return [label for label, _keys in KINDS if label in present] + ([OTHER_KIND] if OTHER_KIND in present else [])


# ---- the game a project plays, when its name doesn't say ------------------------------------------------------
_TITLE_TOK = r"[A-Z0-9][\w'\u2019!&+-]*"
_TITLE_RUN = re.compile(rf"{_TITLE_TOK}(?::?\s+(?:(?:of|the|and|a|an|de|vs|&|\+)\s+)*{_TITLE_TOK})*")
_LEAD_IN = re.compile(r"\b(?:re-?implementation|re-?make|re-?creation|re-?write|source port|port|decompilation|recompilation|clone|playing|"
                      r"engine|reverse[- ]engineering)\s*(?:of|for|from)?\s+", re.IGNORECASE)
_TITLE_THEN = re.compile(r"\s+(?:clone|remake|re-?implementation|re-?creation|port|source port|engine|decompilation|"
                         r"(?:re-?)?ported|re-?compiled|de-?compiled|re-?implemented|re-?built|re-?made|re-?mastered|re-?created|"
                         r"reverse[- ]engineered)\b", re.IGNORECASE)  # "Halo: Combat Evolved ported to Windows": the title comes first
_FILLER = {"the", "a", "an", "classic", "original", "game", "video", "popular", "famous", "legendary", "beloved", "old", "retro", "open",
           "source", "open-source", "opensource", "free", "unofficial", "fan", "fan-made", "modern", "cross-platform", "community",
           "native", "pc", "computer", "complete", "faithful", "fully", "playable", "new", "of", "for", "from"}
_NOT_GAMES = {"javascript", "typescript", "python", "rust", "java", "kotlin", "go", "golang", "c", "cpp", "csharp", "net", "dotnet", "linux",
              "windows", "macos", "mac", "osx", "pc", "dos", "sdl", "sdl2", "sdl3", "opengl", "vulkan", "directx", "webgl", "html", "html5", "web",
              "browser", "engine", "game", "games", "nintendo", "sony", "sega", "microsoft", "xbox", "playstation", "android", "ios", "steam",
              "github", "gnu", "unix", "tools", "tool", "library", "framework", "app", "apps", "software", "utility", "utilities", "code", "project", "wasm", "webassembly", "node", "js", "ts", "qt", "electron", "unity", "godot", "lua", "this", "that", "it"}


_ASIDE = re.compile(r"\s*[(\[][^)\]]{0,60}[)\]]")


def _plausible_title(text: str) -> bool:
    words = _sig_words(text)
    return (bool(words) and 3 <= len(text) <= 60 and len(text.split()) <= 8 and not words <= _NOT_GAMES
            and not text.rstrip().lower().endswith(("'s", "\u2019s")) and not system_of_name(text))


def _clean_title(text: str) -> str:
    words = text.rstrip(" :-").split()
    if len(words) > 1 and words[0] == "The" and words[1].lower() not in _FILLER:
        return " ".join(words)  # 'The Legend of Zelda': that "The" belongs to the title
    while words and words[0].lower() in _FILLER:
        words.pop(0)
    return _expand_abbrevs(" ".join(words))


def game_from_description(description: str) -> str:
    """The game a project's one-line description says it plays, or ''. A quick text check, no network: 'remake of SimCity 2000
    in JavaScript' and 'an open source Sim City 2000 clone' both give the title. It looks for a title right after words like
    port / remake / reimplementation / clone / engine, or right before one, and ignores things that are not games (a
    language, an OS, a console)."""
    text = " ".join(description.split())
    for lead in _LEAD_IN.finditer(text):
        pos = lead.end()
        while (w := re.compile(r"[A-Za-z-]+\s+").match(text, pos)) and w.group().strip().lower() in _FILLER and w.group().strip() != "The":
            pos = w.end()
        if (run := _TITLE_RUN.match(text, pos)) and _plausible_title(title := _clean_title(run.group())):
            return title
    for run in _TITLE_RUN.finditer(text):
        aside = _ASIDE.match(text, run.end())  # "Halo: Combat Evolved (for original Xbox) ported to ...": skip the bracketed note
        if _TITLE_THEN.match(text, aside.end() if aside else run.end()) and _plausible_title(title := _clean_title(run.group())):
            return title
    return ""


_PROJECT_WORDS = {"recomp", "recompiled", "recompilation", "decomp", "decompiled", "decompilation", "port", "ported", "remake", "remaster",
                  "remastered", "engine", "reimplementation", "clone", "unofficial", "native", "pc", "fan", "mod"}


def _looks_like_project_name(game: str) -> bool:
    """A title that names the project rather than a game: a single word ('OpenSC2K'), or one that says what the project is
    ('TotK PC Recomp', 'Doom Port')."""
    return len(game.split()) <= 1 or bool(set(_TOKEN_SPLIT.split(game.lower())) & _PROJECT_WORDS)


def resolve_game(game: str, description: str, always: bool = False) -> str:
    """The game a project plays: `game` as given, unless it is really just the project's own name (one word like 'OpenSC2K',
    one that says it is a port or recomp like 'TotK PC Recomp', or `always` when the list gave no separate game) and the description names a different title ('... SimCity 2000 clone').
    A title that already shares a word with the description's is left alone, so a real game title is never swapped."""
    game = tidy_game(game)
    if not always and not _looks_like_project_name(game):
        return game
    found = game_from_description(description)
    if not found or _sig_words(found) & _sig_words(game):
        return game
    return found


def parse_quiver_list(data: dict, source: str = "") -> list[Recomp]:
    """Quiver Launcher's list format: {"apps": [{name, project, repository, folderName, tags, releaseAssetFilter, appIconUrl}]}.
    Entries with no GitHub repository (manually managed, or on GitLab) can't be installed here and are left out. The
    console is read from the tags ('n64', 'gamecube' ...); without one the game is matched by name alone."""
    out = []
    for a in data.get("apps") or []:
        if not isinstance(a, dict) or not a.get("repository") or str(a.get("repositorySource", "github")).lower() != "github":
            continue
        repo = str(a["repository"]).strip().strip("/")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            continue
        tags = tuple(str(t) for t in a.get("tags") or [])
        system = next((system_of_name(t) for t in tags if system_of_name(t)), "") or UNKNOWN_SYSTEM
        title = str(a.get("name") or repo.split("/")[1])
        game = resolve_game(title, str(a.get("description") or ""), always=True)
        flt = a.get("releaseAssetFilter")
        shown = tuple(t.title() if len(t) > 3 else t.upper() for t in tags if not system_of_name(t) and t.lower() not in ("recomp", "decomp"))
        kinds = tuple(t.title() for t in tags if t.lower() in ("recomp", "decomp"))
        out.append(Recomp(
            id=_slug(a.get("folderName") or repo), name=str(a.get("project") or title), game=game, system=system, repo=repo,
            description=str(a.get("description") or ""), tags=kinds + shown, cover=str(a.get("appIconUrl") or ""),
            asset={p: re.escape(str(flt)) for p in ("windows", "linux", "macos")} if flt else {},
            rom=RomSpec(names=(_name_words(game),) if _name_words(game) else ()), source=source))
    return out


DECOMP_GAMES_URL = "https://submitgame.github.io/awesome-decomp-games/data/games.json"
DECOMP_GAMES_LABEL = "Awesome Decomp Games"
_DG_TYPES = {"static-recomp": "Recomp", "source-port": "Source port", "engine-remake": "Engine remake", "decompilation": "Decomp"}  # what can be installed
_PLATFORM_ALIASES = {"og xbox": "Xbox", "xbox og": "Xbox", "wii u": "Wii U", "ps vita": "PS Vita", "dos": "DOS", "pc": "PC"}
_DG_TITLE = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")


def parse_decomp_games(data: dict, source: str = "") -> list[Recomp]:
    """The awesome-decomp-games list ({"games": [{id, title, platform, type, repo, release, releases, note, ...}]}).
    Kept: static recomps, source ports, engine remakes and decompilations that live on GitHub, are not archived and have
    published a release (there's nothing to install otherwise). Left out: browser ports, disassemblies, tools.
    A title like 'Majora's Mask (Zelda64Recomp)' is the game plus the project's own name."""
    out = []
    for g in data.get("games") or []:
        if not isinstance(g, dict) or g.get("type") not in _DG_TYPES or g.get("archived"):
            continue
        repo = str(g.get("repo") or "").strip().strip("/")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not (g.get("release") or (g.get("releases") or 0) > 0):
            continue
        title = str(g.get("title") or repo.split("/")[1])
        m = _DG_TITLE.match(title)
        game, name = (m[1], m[2]) if m and m[1] else (title, repo.split("/")[1].replace("-", " ").replace("_", " "))
        game = tidy_game(game)  # 'Bloodborne for Windows' plays Bloodborne
        note = str(g.get("note") or g.get("description") or "")
        if (found := resolve_game(game, note)) != game:  # a title that is only the project's name ('OpenSC2K'): the game is in the note
            game, name = found, (name if m and m[1] else title)
        parts = [x.strip() for x in str(g.get("platform") or "").split("/") if x.strip()]
        system = next((_PLATFORM_ALIASES.get(x.lower()) or system_of_name(x) for x in parts if _PLATFORM_ALIASES.get(x.lower()) or system_of_name(x)), "")
        system = system or (parts[0] if parts else UNKNOWN_SYSTEM)
        words = tuple(sorted(_sig_words(game)))
        out.append(Recomp(
            id=_slug(str(g.get("id") or repo)), name=name, game=game, system=system, repo=repo,
            description=str(g.get("note") or g.get("description") or ""), tags=(_DG_TYPES[g["type"]],),
            website=str(g.get("homepage") or "") if str(g.get("homepage") or "").startswith("https://") and "discord" not in str(g.get("homepage")) else "",
            discord=str(g.get("homepage") or "") if "discord.gg" in str(g.get("homepage") or "") else "",
            rom=RomSpec(names=(words,) if words else ()), source=source,
            stars=int(g.get("stars") or 0), updated=str(g.get("last_commit") or "")[:10], score=float(g.get("score") or 0)))
    return out


DECOMP_BUDDY_URL = "https://tanookistudios.com/decomp-buddy/catalog.json"
DECOMP_BUDDY_LABEL = "Decomp Buddy"
AI_LABELS = {"none": "No AI", "assisted": "AI-assisted", "generated": "Made with AI"}
AI_MADE = ("assisted", "generated")  # what "hide AI-made" hides: a project that doesn't say is not hidden
_BUDDY_SYSTEMS = {"pc (windows)": "PC", "ibm pc (ms-dos)": "DOS", "others": UNKNOWN_SYSTEM}  # its console names that systems.py doesn't know
_PC_BUILDS = ("windows", "linux", "macos")  # the builds Distill can run; a port that is only for Android or a console isn't listed
AI_NOTE_MAX = 300


def is_decomp_buddy(data) -> bool:
    """Decomp Buddy's catalog ({schema, generatedAt, count, sources: {...}, games: [{id, repoUrl, ...}]}). Told from the awesome-decomp
    list, which also has a top-level "games", by the games' own `repoUrl` and the `sources` table."""
    return (isinstance(data, dict) and isinstance(data.get("sources"), dict) and isinstance(data.get("games"), list)
            and any(isinstance(g, dict) and "repoUrl" in g for g in data["games"][:20]))


def _buddy_repo(g: dict) -> tuple[str, str]:
    """(host, 'owner/name') of an entry: host is '' for GitHub, else the https address of the site it lives on (GitLab, a project's own
    Forgejo). ('', '') when it is neither, or the site's address isn't one Distill will contact (see forge_base)."""
    if str(g.get("host") or "github").lower() == "github":
        repo = str(g.get("repo") or "").strip().strip("/")
        return ("", repo) if re.fullmatch(r"[\w.-]+/[\w.-]+", repo) else ("", "")
    url = str(g.get("repoUrl") or "")
    base = forge_base(url)
    path = urllib.parse.urlsplit(url).path.strip("/").removesuffix(".git")
    return (base, path) if base and re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", path) else ("", "")


def release_core(tag: str) -> tuple[int, ...]:
    """The version a release tag names ('v5.0.1-android.3' -> (5, 0, 1); 'windows-v1.9.8.6' -> (1, 9, 8, 6)), or () when it names none
    ('rolling-pre-release'). Only the first dotted number counts, so a suffix on the tag can't make one build look newer than itself."""
    m = re.search(r"\d+(?:\.\d+)*", tag or "")
    return tuple(int(x) for x in m[0].split(".")) if m else ()


def newer_by_number(installed: str, latest: str) -> bool:
    """True only when both tags name a version and `latest` is plainly the higher. Unlike is_newer, a tag that is merely different
    (a rolling or named release) says nothing: this is for the catalog's hint, which may be wrong about what Distill would install."""
    a, b = release_core(installed), release_core(latest)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    return b + (0,) * (n - len(b)) > a + (0,) * (n - len(a))


COMPLETENESS_LABELS = {"playable": "Playable start to finish", "mostly": "Mostly playable", "partial": "Partly playable", "wip": "Not playable yet"}
DECK_LABELS = {"verified": "Steam Deck verified", "works": "Works on Steam Deck", "mentioned": "Steam Deck: mentioned"}
FEATURE_LABELS = {"fps60": "60 FPS+", "widescreen": "Widescreen", "hd": "HD", "mods": "Mods"}  # (the order the chips come in)
UPLOADERS = ("owner", "bot", "regular", "other")
NOTE_MAX = 200


def _note(text, limit: int = NOTE_MAX) -> str:
    """A project's own words, tidied onto one line and held to `limit`."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _buddy_facts(g: dict) -> dict:
    """What one Decomp Buddy entry tells about its project, as Recomp field values ('' where it says nothing)."""
    facts = g.get("facts") if isinstance(g.get("facts"), dict) else {}
    ai = facts.get("aiUse") if facts.get("aiUse") in AI_LABELS else ""
    note = " ".join(str(facts.get("aiQuote") or "").split()) if ai else ""
    if len(note) > AI_NOTE_MAX:
        note = note[:AI_NOTE_MAX - 3].rstrip() + "..."
    stable = g.get("status") == "latest" and g.get("version")  # a pre-release isn't what Distill installs, so it isn't a hint
    complete = facts.get("completeness") if facts.get("completeness") in COMPLETENESS_LABELS else ""
    deck = facts.get("steamDeck") if facts.get("steamDeck") in DECK_LABELS else ""
    offered = facts.get("features") if isinstance(facts.get("features"), dict) else {}
    trust = g.get("trust") if isinstance(g.get("trust"), dict) else {}
    scan = g.get("scan") if isinstance(g.get("scan"), dict) else {}
    count = g.get("downloads")
    return {"ai": ai, "ai_note": note, "latest": str(g.get("version")) if stable else "",
            "latest_at": str(g.get("updatedAt") or "")[:10] if stable else "",
            "completeness": complete, "completeness_note": _note(facts.get("completenessQuote")) if complete else "",
            "deck": deck, "deck_note": _note(facts.get("deckQuote")) if deck else "",
            "features": tuple((k, _note(offered[k])) for k in FEATURE_LABELS if isinstance(offered.get(k), str) and offered[k].strip()),
            "uploaded_by": trust.get("uploadedBy") if trust.get("uploadedBy") in UPLOADERS else "",
            "uploaders": tuple(str(u)[:40] for u in (trust.get("uploaders") if isinstance(trust.get("uploaders"), list) else []) if isinstance(u, str))[:3],
            "license": _note(trust.get("license"), 60), "owner_since": str(trust.get("ownerSince") or "")[:10],
            "scanned_at": str(scan.get("at") or "")[:10],
            "downloads": count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0,
            "takedown": bool(facts.get("takedown")), "archived": bool(facts.get("archived")), "listed": str(g.get("listedAt") or "")[:10]}


def _buddy_prefer(g: dict) -> dict:
    """What Decomp Buddy has measured itself, for a project another list only copied: it wins over a built-in list's figure. (Its stars and last
    push are read from GitHub by the site; the builds are the release files it found, where the other list assumes all three.)"""
    facts = g.get("facts") if isinstance(g.get("facts"), dict) else {}
    stars = g.get("stars")
    platforms = tuple(p for p in (str(x).lower() for x in g.get("platforms") or []) if p in _PC_BUILDS)
    return {k: v for k, v in {"stars": stars if isinstance(stars, int) and not isinstance(stars, bool) and stars > 0 else 0,
                              "updated": str(facts.get("pushedAt") or g.get("updatedAt") or "")[:10], "platforms": platforms}.items() if v}


def buddy_facts(data) -> dict[str, dict]:
    """repo_key -> what Decomp Buddy knows of it (AI use, newest stable release, how far along, the Steam Deck, who uploaded it, a malware scan...):
    laid over projects from any list. Under "_prefer" are the figures it measures itself, which replace a built-in list's (see apply_buddy_facts)."""
    out: dict[str, dict] = {}
    if is_decomp_buddy(data):
        count: dict[str, int] = {}
        for g in data["games"]:
            if isinstance(g, dict) and (hr := _buddy_repo(g))[1]:
                key = f"{hr[0]}|{hr[1]}".lower()
                count[key] = count.get(key, 0) + 1
        for g in data["games"]:
            if isinstance(g, dict) and (hr := _buddy_repo(g))[1]:
                key = f"{hr[0]}|{hr[1]}".lower()
                site = str(g.get("website") or "")
                extra = {"_prefer": _buddy_prefer(g), "website": site if site.startswith("https://") else "",
                         "description": " ".join(str(g.get("description") or "").split()) if count[key] == 1 else ""}  # (a repo of several games: no one line fits)
                out.setdefault(key, {**_buddy_facts(g), **extra})
    return out


def known_to_buddy(r: Recomp) -> bool:
    """True when Decomp Buddy has something to say about the project (it is listed there, scanned, or described): its entries carry more than any
    other list gives, so among rivals for one game they come first."""
    return bool(r.listed or r.scanned_at or r.uploaded_by or r.completeness or r.ai or r.latest)


def apply_buddy_facts(entries: Iterable[Recomp], facts: dict[str, dict]) -> list[Recomp]:
    """Lay what Decomp Buddy knows over projects from any list. What a list already says is kept, except for a project the built-in list (awesome-
    decomp-games) gave: there Decomp Buddy's own figures win (stars, last push, the builds it really has), because it measures them and the
    other list only copies them."""
    out = []
    for r in entries:
        f = facts.get(repo_key(r))
        if f:
            fill = {k: v for k, v in f.items() if k != "_prefer" and v and not getattr(r, k)}
            if r.source == DECOMP_GAMES_LABEL:
                fill.update({k: v for k, v in (f.get("_prefer") or {}).items() if v != getattr(r, k)})
            if fill:
                r = replace(r, **fill)
        if r.folded:  # (the projects behind it are listed projects too)
            r = replace(r, folded=tuple(apply_buddy_facts(r.folded, facts)))
        out.append(r)
    return out


def parse_decomp_buddy(data, source: str = "", github: bool = True) -> list[Recomp]:
    """One project per repository, on GitHub or on another site (GitLab, a project's own Forgejo: `github=False` leaves the GitHub ones
    out). Left out: archived or taken-down projects, ones with no release (nothing to install), and ports that only run on Android or
    a console. A repository that ships several games is one project that says so.
    The feed doesn't say what kind of project it is, so that is read from the project's name (and left as 'Other' when it says
    nothing); it has no quality score, so curation ranks by stars."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for g in data.get("games") or []:
        if isinstance(g, dict) and (hr := _buddy_repo(g))[1] and (github or hr[0]):
            groups.setdefault((hr[0], hr[1].lower()), []).append(g)
    out = []
    for entries in groups.values():
        g = entries[0]
        facts = g.get("facts") if isinstance(g.get("facts"), dict) else {}
        if facts.get("archived") or facts.get("takedown") or g.get("status") == "none":
            continue
        platforms = tuple(p for p in (str(x).lower() for x in g.get("platforms") or []) if p in _PC_BUILDS)
        if not platforms:
            continue
        host, repo = _buddy_repo(g)
        name = str(g.get("project") or repo.split("/")[-1])
        title = str(g.get("title") or name)
        if title.lower().endswith(f"({name})".lower()):  # "Game (Project)": the project is named beside the game already
            title = title[:-len(name) - 2].rstrip() or title
        game = tidy_game(title)
        console = str(g.get("console") or "")
        system = _BUDDY_SYSTEMS.get(console.lower()) or _PLATFORM_ALIASES.get(console.lower()) or system_of_name(console) or console or UNKNOWN_SYSTEM
        more = [tidy_game(str(e.get("title") or "")) for e in entries[1:] if e.get("title")]
        about = str(g.get("description") or "").strip()
        if more:
            about = (about + " " if about else "") + "Also plays: " + ", ".join(more[:6]) + (" and more." if len(more) > 6 else ".")
        kind = CUSTOM_KINDS.get(guess_kind((), f"{name} {repo}"), "")
        site = str(g.get("website") or "")
        words = tuple(sorted(_sig_words(game)))
        out.append(Recomp(
            id=_slug(f"{urllib.parse.urlsplit(host).hostname}/{repo}" if host else repo), name=name, game=game, system=system, repo=repo, description=about, tags=(kind,) if kind else (),
            website=site if site.startswith("https://") else "", platforms=platforms, rom=RomSpec(names=(words,) if words else ()), source=source, host=host,
            stars=int(g.get("stars") or 0), updated=str(facts.get("pushedAt") or g.get("updatedAt") or "")[:10], **_buddy_facts(g)))
    return out


def parse_catalog(data, source: str = "") -> list[Recomp]:
    """Our own format ({"recomps": [...]} or a bare list), Quiver's ({"apps": [...]}), awesome-decomp-games' ({"games": [...]}) or
    Decomp Buddy's, told apart by their shape."""
    if isinstance(data, dict) and "apps" in data:
        return parse_quiver_list(data, source)
    if is_decomp_buddy(data):
        return parse_decomp_buddy(data, source)  # (before the next test: its list is called "games" too)
    if isinstance(data, dict) and isinstance(data.get("games"), list):
        return parse_decomp_games(data, source)
    out = []
    for d in data.get("recomps", []) if isinstance(data, dict) else data if isinstance(data, list) else []:
        try:
            out.append(_replace_source(_recomp(d), source))
        except (KeyError, TypeError, AttributeError):
            continue
    return out


def _replace_source(r: Recomp, source: str) -> Recomp:
    return replace(r, source=source or r.source)


def _source_cache(spec: str) -> Path:
    d = root() / "sources"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha1(spec.encode()).hexdigest()[:16] + ".json")


def _read_source(spec: str, force: bool) -> object | None:
    """The JSON behind a source: a local file read fresh, or a URL downloaded at most every few hours (a failed
    download falls back to the last copy)."""
    if not spec.lower().startswith(("http://", "https://")):
        try:
            return json.loads(Path(spec).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    cache = _source_cache(spec)
    if not force and cache.exists() and time.time() - cache.stat().st_mtime < SOURCE_TTL:
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    check = _validators(cache) if cache.exists() else {}  # what the server said about the copy we hold: ask it whether that is still the one
    ask = {"If-None-Match": check["etag"]} if check.get("etag") else {"If-Modified-Since": check["modified"]} if check.get("modified") else {}
    try:
        raw = _get(spec, timeout=20, **({"headers": ask} if ask else {}))
        data = json.loads(raw)
        cache.write_bytes(raw)
        _keep_validators(cache, getattr(_LAST, "headers", None))
        return data
    except urllib.error.HTTPError as exc:
        if exc.code == 304:  # "not modified": the copy we hold is current, so nothing was downloaded; it is good for another few hours
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
                os.utime(cache, None)
                return data
            except (OSError, ValueError):
                pass
        return _stale_source(cache)
    except (urllib.error.URLError, OSError, ValueError):
        return _stale_source(cache)


def _stale_source(cache: Path) -> object | None:
    try:
        return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _validators(cache: Path) -> dict[str, str]:
    """The ETag and Last-Modified the server gave for the cached copy (kept beside it), or {}."""
    try:
        data = json.loads(cache.with_name(cache.name + ".check").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in ("etag", "modified") and isinstance(v, str) and v} if isinstance(data, dict) else {}


def _keep_validators(cache: Path, headers) -> None:
    """Remember what the server said identifies the copy just saved (nothing when it said nothing: the next refresh then downloads it)."""
    mine = cache.with_name(cache.name + ".check")
    got = {"etag": str(headers.get("ETag") or ""), "modified": str(headers.get("Last-Modified") or "")} if headers is not None else {}
    try:
        if any(got.values()):
            mine.write_text(json.dumps(got), encoding="utf-8")
        else:
            mine.unlink(missing_ok=True)
    except OSError:
        pass


def fetch_source(spec: str, force: bool = False, _depth: int = 0) -> list[Recomp]:
    """Every project in one catalog source. An index that only points at other lists ({"lists": [{"remoteLocation": url}]})
    is followed one level, to at most 30 lists. A source that can't be read gives an empty list, never an error."""
    data = _read_source(spec, force)
    if data is None:
        return []
    label = (data.get("name") if isinstance(data, dict) else "") or (DECOMP_BUDDY_LABEL if is_decomp_buddy(data) else "") or (DECOMP_GAMES_LABEL if isinstance(data, dict) and "games" in data else "") or Path(urllib.parse.urlparse(spec).path).stem or spec
    if isinstance(data, dict) and isinstance(data.get("lists"), list) and _depth < 1:
        out: list[Recomp] = []
        for item in data["lists"][:30]:
            url = item.get("remoteLocation") if isinstance(item, dict) else None
            if isinstance(url, str) and url.lower().startswith("https://"):
                out += fetch_source(url, force, _depth + 1)
        return out
    return parse_catalog(data, str(label))


DISCOVER_TOPICS = ("recomp", "static-recompilation", "recompilation")


def discover(force: bool = False, min_stars: int = 15) -> list[Recomp]:
    """Projects found by searching GitHub for the recomp topics. Only repos that are not forks or archived and have a few
    stars; the console is read from the repo's topics. Unverified: some hits are tools, not games."""
    cache = root() / "discover.json"
    items = None
    if not force and cache.exists() and time.time() - cache.stat().st_mtime < DISCOVER_TTL:
        try:
            items = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            items = None
    if items is None:
        items = []
        try:
            for topic in DISCOVER_TOPICS:
                url = f"https://api.github.com/search/repositories?q=topic:{topic}+stars:>={min_stars}&sort=stars&per_page=60"
                items += json.loads(_get(url, github_token(), "application/vnd.github+json")).get("items", [])
            cache.write_text(json.dumps(items), encoding="utf-8")
        except (urllib.error.URLError, OSError, ValueError):
            try:
                items = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
    seen, out = set(), []
    for it in items:
        repo = it.get("full_name", "")
        if not repo or repo in seen or it.get("fork") or it.get("archived"):
            continue
        seen.add(repo)
        topics = tuple(it.get("topics") or [])
        system = next((system_of_name(t) for t in topics if system_of_name(t)), "") or UNKNOWN_SYSTEM
        name = it.get("name", repo).replace("-", " ").replace("_", " ")
        game = resolve_game(name, it.get("description") or "", always=True)
        out.append(Recomp(id=_slug(repo), name=name, game=game, system=system, repo=repo, description=it.get("description") or "",
                          tags=("Unverified",), website=it.get("homepage") or "", source="GitHub search",
                          rom=RomSpec(names=(_name_words(game),) if _name_words(game) else ())))
    return out


CURATION_MODES = {"curated": "Active or popular, one project per game", "all": "Everything in the lists"}
ACTIVE_DAYS = 365  # a commit within this many days = in progress
ACTIVE_MIN_STARS = 25  # ...and enough stars that it isn't somebody's empty experiment
POPULAR_STARS = 1000  # this many stars = worth listing even when development has stopped


def _days_since(day: str, now: float | None = None) -> int | None:
    try:
        then = datetime.strptime(day[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return int(((now if now is not None else time.time()) - then.timestamp()) // 86400)


def curate(entries: Iterable[Recomp], now: float | None = None) -> list[Recomp]:
    """Keep what is in progress (a commit in the last year and a few stars) or popular (1,000+ stars). A popular project
    that has gone quiet is kept but tagged 'Inactive'. Entries with no activity data (hand-written or Quiver lists) are
    left alone: there is nothing to judge them by."""
    out = []
    for r in entries:
        if not r.updated:
            out.append(r)
            continue
        age = _days_since(r.updated, now)
        unrated = bool(r.host) and r.stars == 0  # a site that gives no star count: 0 means "not known", not "nobody likes it"
        active = age is not None and age <= ACTIVE_DAYS and (r.stars >= ACTIVE_MIN_STARS or unrated)
        if active:
            out.append(r)
        elif r.stars >= POPULAR_STARS:
            out.append(replace(r, tags=r.tags + ("Inactive",)))
    return out


def _game_key(r: Recomp) -> tuple[str, str, str]:
    """What makes two projects rivals for one slot in the catalog: the same game on the same system, on the same site. A project on
    another site (GitLab, its own Forgejo) is never folded under a GitHub one, or the other way round: finding those is what the extra
    sources are for, and there are few enough that they don't crowd the list."""
    return "".join(sorted(_sig_words(r.game))), r.system.casefold(), r.host


def _rank(r: Recomp) -> tuple:
    # A project Decomp Buddy knows comes before one it doesn't (its entries say more: how far along, the Steam Deck, who uploaded it, a malware
    # scan), then by the list's own score and the stars. (downloads: a site with no star count still has a measure of who uses it)
    return (known_to_buddy(r), r.score, r.stars, r.downloads, r.updated)


PRIOR_STARS = 100  # how many stars a project needs before its own score counts as much as the catalog-wide average


def weighted_scores(catalog: Iterable[Recomp], prior: int = PRIOR_STARS) -> dict[str, float]:
    """id -> score pulled toward the catalog's average score in proportion to how few stars stand behind it (a Bayesian
    average, as film sites rank with). A 4.8 with 2,000 stars stays near 4.8; a 4.8 with 5 stars lands near the average.
    Stars stand in for the number of ratings, which the project lists do not give. Unscored projects get 0."""
    items = list(catalog)
    scored = [r.score for r in items if r.score > 0]
    mean = sum(scored) / len(scored) if scored else 0.0
    out: dict[str, float] = {}
    for r in items:
        v = max(r.stars, 0)
        out[r.id] = (v * r.score + prior * mean) / (v + prior) if r.score > 0 else 0.0
    return out


def snapshot(r: Recomp) -> dict:
    """What is needed to list a project again from nothing but this (the form a saved entry of the player's own takes, plus where it
    was listed): kept for every installed project, so that one a list stops mentioning can still be shown, and uninstalled."""
    return {"id": r.id, "name": r.name, "game": r.game, "system": r.system, "repo": r.repo, "host": r.host, "description": r.description,
            "tags": list(r.tags), "website": r.website, "discord": r.discord, "cover": r.cover, "cover_path": r.cover_path,
            "launchbox_id": r.launchbox_id, "platforms": list(r.platforms), "setup": r.setup, "source": r.source,
            "rom": {"sha1": list(r.rom.sha1), "crc32": list(r.rom.crc32), "names": [" ".join(n) for n in r.rom.names], "exts": list(r.rom.exts), "note": r.rom.note}}


def from_snapshot(rid: str, snap: dict | None) -> Recomp:
    """A project listed again from what was remembered of it; with nothing remembered, from its id alone (no address, so no links)."""
    try:
        if isinstance(snap, dict):
            return replace(_recomp(dict(snap, id=rid)), source=str(snap.get("source") or ""))
    except (KeyError, TypeError, AttributeError):
        pass
    name = _pretty_name(rid.removeprefix("custom-"))
    return Recomp(rid, name, name, UNKNOWN_SYSTEM, "")


def build_catalog(sources: Iterable[str] = (), find_new: bool = False, force: bool = False, curation: str = "curated",
                  builtin: bool = True, buddy_list: bool = False, store: Store | None = None) -> list[Recomp]:
    """Everything the page lists: the bundled catalog, the built-in community list (awesome-decomp-games), the person's own
    sources, GitHub search, and finally the player's own catalog file.

    Decomp Buddy's catalog is read as well (with the built-in list). It tells, for any project from any list, whether the project
    says it uses AI and what its newest stable release is, and that is laid over what is listed. It also lists the projects that
    aren't on GitHub (a handful: GitLab, a project's own Forgejo), which nothing else here can. `buddy_list` lists its GitHub projects
    too (a few thousand: curation keeps about a third), after every other list.

    Decomp Buddy is the favoured source: where it knows a project the built-in list also gave, its stars, last push and builds replace that
    list's, and among rivals for one game the project it knows is the one that is kept in front (the others are behind it).

    A project already listed (same repo) is never replaced by a later source, so the checked entries win; only the
    player's own file overrides by id. In 'curated' mode the lists' entries are filtered to in-progress or popular
    projects, and only the best project per game and console is kept (the others are named on its page); the bundled
    entries are always kept. 'all' lists everything.

    With `store`, a project that is installed here is never dropped or folded away, whatever curation says; and one that no list mentions
    any more (while the lists did load: offline says nothing about it) is listed from what was remembered of it, marked `delisted`.
    Each project that folds others behind it carries them in `folded`."""
    keep = store.installed_ids() if store is not None else set()
    base = {r.id: r for r in load_catalog([bundled_catalog()])}
    repos = {repo_key(r) for r in base.values()}
    extra = [r for spec in ([DECOMP_GAMES_URL] if builtin else []) + list(sources) for r in fetch_source(spec, force)]
    buddy = _read_source(DECOMP_BUDDY_URL, force) if builtin else None
    facts = buddy_facts(buddy)
    if facts:  # last of the lists, so a project listed above is not listed twice. Its projects on other sites are always listed: nothing else
        extra += parse_decomp_buddy(buddy, DECOMP_BUDDY_LABEL, github=buddy_list)  # here can list them. Its GitHub ones only when asked for.
    if find_new:
        extra += discover(force)
    if facts:  # Decomp Buddy's word comes first: its figures and facts are on the projects before curation looks at them and picks the best of each game
        extra = apply_buddy_facts(extra, facts)
    lists_loaded = bool(extra) or bool(facts)  # (a catalog built offline has nothing to say about what is no longer listed)
    if curation != "all":
        mine = [r for r in extra if r.id in keep or _slug(r.repo) in keep]  # installed here: curation doesn't get to drop these
        extra = sorted(curate([r for r in extra if r not in mine]) + mine, key=_rank, reverse=True)  # best first, so the best of each game is the one kept
    winners: dict[tuple[str, str], str] = {}
    folded: dict[str, list[tuple[str, str]]] = {}
    folded_full: dict[str, list[Recomp]] = {}
    if curation != "all":
        for r in base.values():
            winners.setdefault(_game_key(r), r.id)
    for r in extra:
        if repo_key(r) in repos:
            continue
        rid = r.id if r.id not in base else _slug(r.repo)
        if rid in base:
            continue
        if curation != "all":
            key = _game_key(r)
            if key in winners and rid not in keep:  # (an installed project is never put behind another)
                folded.setdefault(winners[key], []).append((r.name, repo_url(r) if r.host else r.repo))  # (a full address when it isn't on GitHub)
                folded_full.setdefault(winners[key], []).append(r if r.id == rid else replace(r, id=rid))
                repos.add(repo_key(r))
                continue
            winners.setdefault(key, rid)
        repos.add(repo_key(r))
        base[rid] = r if rid == r.id else replace(r, id=rid)
    for rid, more in folded.items():
        if rid in base and more:
            base[rid] = replace(base[rid], others=base[rid].others + tuple(more), folded=base[rid].folded + tuple(c for c in folded_full[rid] if c.id not in base))
    for r in load_catalog([user_catalog()]):
        base[r.id] = replace(r, source=r.source or CUSTOM_SOURCE)  # the player's own entries say so on their page, and can be edited there
    if store is not None:
        for rid in sorted(keep - set(base)):  # installed, and in no list now
            back = from_snapshot(rid, store.known(rid))
            base[rid] = replace(back, delisted=lists_loaded and repo_key(back) not in repos)
        store.remember(r for r in base.values() if r.id in keep and not r.delisted)
    return sorted((_with_needs_names(r) for r in apply_buddy_facts(base.values(), facts)), key=lambda r: (r.game.casefold(), r.name.casefold()))



def _with_needs_names(r: Recomp) -> Recomp:
    """A project whose entry names no game words gets them from the list of what recomps ask for (assets/recomp_needs.json), so the library check can find its game."""
    if r.rom.names:
        return r
    words = needs.name_words(r)
    return replace(r, rom=replace(r.rom, names=words)) if words else r

# ---- saved state ----------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Installed:
    id: str
    version: str  # release tag
    folder: str
    exe: str  # relative to folder
    when: float = 0.0
    linked: str = ""  # "" = installed by Distill; "folder" = the person's own install in a folder of its own; "file" = their own, sharing a folder
    stamp: str = ""  # an opaque build id for projects whose tag never changes (a release digest or date)

    def exe_path(self) -> Path:
        return Path(self.folder) / self.exe


@dataclass(slots=True)
class RomMatch:
    status: str  # 'verified' | 'likely' | 'mismatch'
    path: str
    note: str = ""
    game_id: str = ""  # the Games library entry it was found as ('' = a file from the Library Report)
    remote: bool = False  # the game is on one of the Games sources and has not been downloaded yet: `path` is where it would go
    source: str = ""  # that source's name, for the button ('RomM')
    auto: bool = False  # Distill was certain which game it is and matched it without being asked (the card's Change game undoes it)
    confirmed: bool = False  # the player said this is the right game (chose it, or pressed "Mark as correct"): it counts as checked, whatever the check says


try:  # an optional file beside this one (distill/local_keys.py, never shipped in an update) that holds the person's own keys
    from .local_keys import SGDB_API_KEY as _LOCAL_SGDB_KEY
except ImportError:
    _LOCAL_SGDB_KEY = ""
BUILTIN_SGDB_KEY = reveal(_LOCAL_SGDB_KEY)  # a key saved from the Sources dialog wins; then this; then $SGDB_API_KEY


class Store:
    """state.json: what is installed, which games the library check found, and a short-lived release cache."""

    def __init__(self, path: Path | None = None):
        self.path = path or root() / "state.json"
        self._lock = threading.RLock()
        self.data: dict = {}
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self.data = {}

    def save(self) -> None:
        with self._lock:
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                pass

    def installed(self, rid: str) -> Installed | None:
        with self._lock:
            d = (self.data.get("installed") or {}).get(rid)
        try:
            return Installed(rid, d["version"], d["folder"], d["exe"], d.get("when", 0.0), d.get("linked", ""), d.get("stamp", "")) if d else None
        except (KeyError, TypeError):
            return None

    def installed_ids(self) -> set[str]:
        with self._lock:
            table = self.data.get("installed")
        return {k for k in table if isinstance(k, str)} if isinstance(table, dict) else set()

    def known(self, rid: str) -> dict | None:
        """What was remembered about an installed project while a list still named it (see snapshot), or None."""
        with self._lock:
            table = self.data.get("known")
            snap = table.get(rid) if isinstance(table, dict) else None
        return snap if isinstance(snap, dict) else None

    def remember(self, projects: Iterable[Recomp]) -> None:
        """Keep a snapshot of each of these (installed) projects, saving only when one changed."""
        fresh = {r.id: snapshot(r) for r in projects}
        with self._lock:
            table = self.data.get("known")
            table = table if isinstance(table, dict) else {}
            if any(table.get(k) != v for k, v in fresh.items()):
                table.update(fresh)
                self.data["known"] = table
                self.save()

    def set_installed(self, inst: Installed | None, rid: str = "") -> None:
        with self._lock:
            table = self.data.setdefault("installed", {})
            if inst is None:
                table.pop(rid, None)
            else:
                table[inst.id] = {"version": inst.version, "folder": inst.folder, "exe": inst.exe, "when": inst.when,
                                  "linked": inst.linked, "stamp": inst.stamp}
            self.save()

    def owned(self) -> dict[str, RomMatch]:
        with self._lock:
            raw = dict(self.data.get("owned") or {})
        out = {}
        for rid, d in raw.items():
            try:
                out[rid] = RomMatch(d["status"], d.get("path", ""), d.get("note", ""), str(d.get("game_id", "")), bool(d.get("remote", False)),
                                    str(d.get("source", "")), bool(d.get("auto", False)), bool(d.get("confirmed", False)))
            except (KeyError, TypeError, AttributeError):
                pass
        return out

    def set_owned(self, matches: dict[str, RomMatch]) -> None:
        with self._lock:
            self.data["owned"] = {k: {"status": m.status, "path": m.path, "note": m.note, "game_id": m.game_id, "remote": m.remote, "source": m.source, "auto": m.auto, "confirmed": m.confirmed}
                                  for k, m in matches.items()}
            self.data["owned_at"] = time.time()
            self.save()

    # -- the bookmarks: projects the person wants to keep an eye on without installing them
    def bookmarks(self) -> dict[str, str]:
        """id -> the release tag the person last saw for it ('' = no release seen yet)."""
        with self._lock:
            raw = self.data.get("bookmarks")
        if not isinstance(raw, dict):
            return {}
        return {k: str(v.get("seen", "")) if isinstance(v, dict) else "" for k, v in raw.items() if isinstance(k, str)}

    def is_bookmarked(self, rid: str) -> bool:
        return rid in self.bookmarks()

    def set_bookmarked(self, rid: str, on: bool, seen: str = "") -> None:
        with self._lock:
            table = self.data.get("bookmarks")
            table = table if isinstance(table, dict) else {}
            if on:
                table.setdefault(rid, {"seen": seen, "when": time.time()})
            else:
                table.pop(rid, None)
            self.data["bookmarks"] = table
            self.save()

    def mark_seen(self, rid: str, tag: str) -> None:
        """Note the newest release the person has looked at for a bookmarked project (a project that isn't bookmarked is left alone)."""
        with self._lock:
            table = self.data.get("bookmarks")
            entry = table.get(rid) if isinstance(table, dict) else None
            if isinstance(entry, dict) and entry.get("seen") != tag:
                entry["seen"] = tag
                self.save()

    def sources(self) -> list[str]:
        """The person's own extra project lists (the community list is built in, not a setting)."""
        with self._lock:
            return [x for x in self.data.get("sources") or [] if isinstance(x, str)]

    def curation(self) -> str:
        with self._lock:
            return self.data.get("curation") if self.data.get("curation") in CURATION_MODES else "curated"

    def set_curation(self, mode: str) -> None:
        with self._lock:
            self.data["curation"] = mode if mode in CURATION_MODES else "curated"
            self.save()

    def install_from(self, rid: str) -> tuple[str, str] | None:
        """(host, 'owner/name') the person chose to install this project from, or None. Checked again on every read: the file can be
        edited by hand, and an address Distill won't contact is ignored."""
        with self._lock:
            raw = (self.data.get("install_from") or {}).get(rid) if isinstance(self.data.get("install_from"), dict) else None
        if not isinstance(raw, dict):
            return None
        try:
            host, repo = parse_project(f"{raw.get('host')}/{raw.get('repo')}" if raw.get("host") else str(raw.get("repo") or ""))
        except RecompError:
            return None
        return host, repo

    def set_install_from(self, rid: str, host: str, repo: str) -> None:
        with self._lock:
            table = self.data.get("install_from")
            table = table if isinstance(table, dict) else {}
            table[rid] = {"host": host, "repo": repo}
            self.data["install_from"] = table
            self.save()

    def clear_install_from(self, rid: str) -> None:
        with self._lock:
            table = self.data.get("install_from")
            if isinstance(table, dict) and table.pop(rid, None) is not None:
                self.save()

    def buddy_list(self) -> bool:
        """Also list Decomp Buddy's own projects (off unless asked for; its AI and release information is used either way)."""
        with self._lock:
            return self.data.get("buddy_list") is True

    def set_buddy_list(self, on: bool) -> None:
        with self._lock:
            self.data["buddy_list"] = bool(on)
            self.save()

    def hide_ai(self) -> bool:
        """The person's standing choice to hide projects that say they were written with AI."""
        with self._lock:
            return self.data.get("hide_ai") is True

    def set_hide_ai(self, on: bool) -> None:
        with self._lock:
            self.data["hide_ai"] = bool(on)
            self.save()

    def set_sources(self, sources: list[str], find_new: bool) -> None:
        with self._lock:
            self.data["sources"] = list(dict.fromkeys(s.strip() for s in sources if s.strip()))
            self.data["find_new"] = bool(find_new)
            self.save()

    def find_new(self) -> bool:
        with self._lock:
            return bool(self.data.get("find_new"))

    def sgdb_key(self) -> str:
        """The key saved in Settings > API Keys > Games & artwork; then one saved by an older version here (moved over on first
        use); then the built-in one; then $SGDB_API_KEY."""
        with self._lock:
            if old := str(self.data.pop("sgdb_key", "") or "").strip():
                if not apikeys.get("sgdb"):
                    apikeys.set("sgdb", old)
                self.save()
        return apikeys.get("sgdb") or BUILTIN_SGDB_KEY or os.environ.get("SGDB_API_KEY", "")

    def set_sgdb_key(self, key: str) -> None:
        apikeys.set("sgdb", key)

    def get(self, key: str, default: object = None) -> object:
        with self._lock:
            return self.data.get(key, default)

    def put(self, key: str, value: object) -> None:
        with self._lock:
            self.data[key] = value
            self.save()

    def token(self) -> str:
        return github_token() or str(self.data.get("github_token") or "")  # (the field is an older hand-edit; Settings > API Keys holds the key now)

    def cache_get(self, key: str, ttl: float = RELEASE_TTL) -> object | None:
        with self._lock:
            hit = (self.data.get("cache") or {}).get(key)
        return hit["v"] if hit and time.time() - hit["t"] < ttl else None

    def cache_stale(self, key: str) -> object | None:
        with self._lock:
            hit = (self.data.get("cache") or {}).get(key)
        return hit["v"] if hit else None

    def cache_put(self, key: str, value: object) -> None:
        with self._lock:
            self.data.setdefault("cache", {})[key] = {"t": time.time(), "v": value}
            self.save()


# ---- GitHub ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Release:
    tag: str
    name: str
    body: str
    published: str
    prerelease: bool
    url: str
    assets: tuple[dict, ...]


class RecompError(RuntimeError):
    """Something the person should be told in plain words."""


_LAST = threading.local()  # the headers of the last answer _get got on this thread (what a conditional request needs to remember)


def _get(url: str, token: str = "", accept: str = "", timeout: int = 20, headers: dict | None = None) -> bytes:
    headers = {"User-Agent": USER_AGENT, **(headers or {})}
    _LAST.headers = None
    if accept:
        headers["Accept"] = accept
    host = urllib.parse.urlparse(url).hostname
    if token and host in ("api.github.com", "www.steamgriddb.com"):
        headers["Authorization"] = f"Bearer {token}"
    throttle = lbthrottle.for_host(host)
    if throttle is None:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            _LAST.headers = getattr(resp, "headers", None)
            return resp.read()
    # The LaunchBox Games Database: only as many requests at once as it is putting up with (see lbthrottle), and a "slow down" (a 429 or 5xx,
    # a 403 or a Cloudflare page on its pages, a dropped or timed-out connection) is waited out and asked again, never taken for "no such game".
    image = bool(host) and host.startswith(("images.", "gamesdb-images."))
    for attempt in range(3):
        wait, failure = 0.0, None
        try:
            with throttle.slot():
                data = _pooled_get(url, headers, timeout) if image else None  # (pictures: one connection kept open per thread and server)
                if data is None:
                    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                        data = resp.read()
            if not image and lbthrottle.is_block_page(data):
                raise lbthrottle.Busy("LaunchBox sent a block page")
            throttle.good()
            return data
        except urllib.error.HTTPError as exc:
            if not lbthrottle.is_slowdown(exc.code, image):
                raise
            wait, failure = lbthrottle.retry_after(exc.headers), exc
        except lbthrottle.Busy as exc:
            failure = exc
        except (TimeoutError, ConnectionError) as exc:
            failure = lbthrottle.Busy(str(exc) or "connection dropped")
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, (TimeoutError, ConnectionError)):
                raise  # (no network, a name that does not resolve: not a slow-down, it fails at once)
            failure = lbthrottle.Busy(str(exc.reason))
        throttle.busy(wait)  # everything holds back; the next try waits for that in `slot()`
        if attempt == 2:
            raise failure
    raise AssertionError("unreachable")  # pragma: no cover


_POOL = threading.local()  # (per thread: server -> an open connection)


def _pooled_get(url: str, headers: dict, timeout: int) -> bytes | None:
    """GET over a connection that is kept open for the next picture from the same server (a new TLS handshake for every one is most of the
    time a small picture takes). None when this cannot be done here (not https, a redirect, any trouble): the caller then asks the usual way.
    An HTTP error status is raised as urllib's HTTPError, as the usual way does."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or not parts.netloc:
        return None
    conns = getattr(_POOL, "conns", None)
    if conns is None:
        conns = _POOL.conns = {}
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    for attempt in (0, 1):
        conn = conns.get(parts.netloc)
        fresh = conn is None
        if conn is None:
            conn = conns[parts.netloc] = http.client.HTTPSConnection(parts.netloc, timeout=timeout)
        try:
            conn.request("GET", path, headers={**headers, "Accept-Encoding": "identity"})
            resp = conn.getresponse()
            body = resp.read()
        except (http.client.HTTPException, OSError):
            conn.close()
            conns.pop(parts.netloc, None)
            if fresh or attempt:
                return None  # (the usual way will say what is wrong)
            continue  # (the server closed an idle connection: once more on a new one)
        if resp.will_close:
            conn.close()
            conns.pop(parts.netloc, None)
        if 300 <= resp.status < 400:
            return None
        if resp.status >= 400:
            raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers, None)
        return body
    return None


def _release_of(d: dict) -> Release:
    return Release(d.get("tag_name", ""), d.get("name") or d.get("tag_name", ""), d.get("body") or "", (d.get("published_at") or "")[:10],
                   bool(d.get("prerelease")), d.get("html_url", ""),
                   tuple({"name": a.get("name", ""), "size": a.get("size", 0), "url": a.get("browser_download_url", ""),
                          "digest": a.get("digest") or ""} for a in d.get("assets") or []))


# ---- projects that don't live on GitHub ------------------------------------------------------------------------
# Some projects host their own releases (Longshot is on its own Forgejo, several are on GitLab). Forgejo and Gitea answer the same
# kind of release listing as GitHub, under /api/v1; GitLab has its own, under /api/v4. Nothing here is ever sent a login.
_LOCAL_NAMES = (".local", ".localhost", ".internal", ".lan", ".home", ".intranet", ".corp", ".private", ".test", ".example", ".invalid")


def forge_base(url: str) -> str:
    """The https address of a site that hosts projects ('https://git.magicbean.dev'), or '' when Distill won't talk to it. The address
    can come from a list somebody else keeps, so it must be a plain https name: no address typed as numbers, no 'localhost' or
    local-network name, no login or odd port in it. (Which stops a list from pointing this PC at something on its own network.)"""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return ""
    if parts.scheme != "https" or not host or not host.isascii() or parts.username or parts.password or port not in (None, 443):
        return ""
    if "." not in host or host == "localhost" or host.endswith(_LOCAL_NAMES):
        return ""
    try:
        ipaddress.ip_address(host)
        return ""
    except ValueError:
        return f"https://{host}"


def forge_kind(base: str) -> str:
    """'gitlab' for GitLab, 'gitea' for anything else (Forgejo and Gitea answer the same API)."""
    return "gitlab" if "gitlab" in (urllib.parse.urlsplit(base).hostname or "").split(".") else "gitea"


def source_name(r: Recomp) -> str:
    """Where the project lives, as the person reads it: GitHub, GitLab, or the site's name."""
    if not r.host:
        return "GitHub"
    return "GitLab" if forge_kind(r.host) == "gitlab" else (urllib.parse.urlsplit(r.host).hostname or "its own site")


def repo_url(r: Recomp) -> str:
    return f"{r.host or 'https://github.com'}/{r.repo}"


def repo_links(r: Recomp) -> list[tuple[str, str]]:
    """(label, address) of the project's page, its releases and its issues."""
    if not r.repo:
        return []  # (a project remembered without an address: there is no page to link to)
    base, dash = repo_url(r), ("/-" if r.host and forge_kind(r.host) == "gitlab" else "")
    return [(source_name(r), base), ("All releases", f"{base}{dash}/releases"), ("Report an issue", f"{base}{dash}/issues")]


def repo_key(r: Recomp) -> str:
    """What makes two entries the same project: the host as well as the name, since 'owner/name' can exist on two sites."""
    return f"{r.host}|{r.repo}".lower()


_FILE_ENDINGS = ARCHIVE_SUFFIXES + (".exe", ".appimage", ".dmg", ".msi", ".gz", ".xz", ".bz2", ".rar")  # what a release file's name ends in


def _gitlab_release(d: dict) -> dict:
    """A GitLab release in the shape GitHub (and Gitea) give. The release's own links are its files; a link's name often has no
    extension, so the file's name is read from its address then."""
    assets = []
    for a in (d.get("assets") or {}).get("links") or []:
        url = str(a.get("direct_asset_url") or a.get("url") or "")
        if not forge_base(url):
            continue
        name = str(a.get("name") or "")
        if not name.lower().endswith(_FILE_ENDINGS):
            name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]) or name
        assets.append({"name": name, "size": 0, "browser_download_url": url, "digest": ""})
    return {"tag_name": d.get("tag_name"), "name": d.get("name"), "body": d.get("description"), "draft": False,
            "published_at": d.get("released_at") or d.get("created_at"), "prerelease": bool(d.get("upcoming_release")),
            "html_url": str((d.get("_links") or {}).get("self") or ""), "assets": assets}


def forge_releases(base: str, repo: str, store: Store | None = None, force: bool = False) -> list[Release]:
    """Recent releases of a project on Forgejo, Gitea or GitLab, newest first, with the same cache and the same fallbacks as
    `releases`. A file is only offered when its address is a plain https one (see forge_base)."""
    base = forge_base(base)
    if not base:
        raise RecompError("That project's site isn't an address Distill will contact.")
    kind, site = forge_kind(base), urllib.parse.urlsplit(base).hostname
    key = f"rel:{base}/{repo}"
    if store and not force and (hit := store.cache_get(key)) is not None:
        return [_release_of(d) for d in hit]
    url = (f"{base}/api/v4/projects/{urllib.parse.quote(repo, safe='')}/releases?per_page=15" if kind == "gitlab"
           else f"{base}/api/v1/repos/{repo}/releases?limit=15")
    try:
        raw = json.loads(_get(url, accept="application/json"))
        if not isinstance(raw, list):
            raise ValueError("not a list of releases")
    except urllib.error.HTTPError as exc:
        if store and (stale := store.cache_stale(key)) is not None:
            return [_release_of(d) for d in stale]
        if exc.code == 429:
            raise RecompError(f"{site} is rate-limiting this PC. Try again later.") from exc
        if exc.code in (401, 403, 404):
            raise RecompError(f"{repo} has no public releases on {site}.") from exc
        raise RecompError(f"{site} answered {exc.code}.") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if store and (stale := store.cache_stale(key)) is not None:
            return [_release_of(d) for d in stale]
        raise RecompError(f"Couldn't reach {site}.") from exc
    keep = [_gitlab_release(d) if kind == "gitlab" else d for d in raw if isinstance(d, dict) and not d.get("draft")]
    clean = [{k: d.get(k) for k in ("tag_name", "name", "body", "published_at", "prerelease", "html_url")}
             | {"assets": [{k: a.get(k) for k in ("name", "size", "browser_download_url", "digest")}
                           for a in d.get("assets") or [] if forge_base(str(a.get("browser_download_url") or ""))]} for d in keep]
    if store:
        store.cache_put(key, clean)
    return [_release_of(d) for d in clean]


def releases_for(r: Recomp, store: Store | None = None, force: bool = False) -> list[Release]:
    """The project's recent releases from wherever it lives."""
    return forge_releases(r.host, r.repo, store, force) if r.host else releases(r.repo, store, force)


def releases(repo: str, store: Store | None = None, force: bool = False) -> list[Release]:
    """Recent releases, newest first, drafts left out. Cached for an hour; when GitHub refuses (rate limit) or is
    unreachable the last cached listing is used instead of an error."""
    key = f"rel:{repo}"
    if store and not force and (hit := store.cache_get(key)) is not None:
        return [_release_of(d) for d in hit]
    url = f"https://api.github.com/repos/{repo}/releases?per_page=15"
    try:
        raw = json.loads(_get(url, store.token() if store else "", "application/vnd.github+json"))
    except urllib.error.HTTPError as exc:
        if store and (stale := store.cache_stale(key)) is not None:
            return [_release_of(d) for d in stale]
        if exc.code in (403, 429):
            raise RecompError("GitHub is rate-limiting this PC. Try again later, or add a GitHub key under Settings > API Keys > Updates.") from exc
        if exc.code == 404:
            raise RecompError(f"{repo} has no public releases.") from exc
        raise RecompError(f"GitHub answered {exc.code}.") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if store and (stale := store.cache_stale(key)) is not None:
            return [_release_of(d) for d in stale]
        raise RecompError("Couldn't reach GitHub.") from exc
    keep = [d for d in raw if isinstance(d, dict) and not d.get("draft")]
    if store:
        store.cache_put(key, [{k: d.get(k) for k in ("tag_name", "name", "body", "published_at", "prerelease", "html_url", "assets")}
                              | {"assets": [{k: a.get(k) for k in ("name", "size", "browser_download_url", "digest")}
                                            for a in d.get("assets") or []]} for d in keep])
    return [_release_of(d) for d in keep]


_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_OS_WORDS = {"windows": {"windows", "win", "win32", "win64", "w64", "x86_64-pc-windows"}, "macos": {"macos", "mac", "osx", "darwin", "apple"},
             "linux": {"linux", "appimage", "gnu"}}
_ARM = {"arm64", "aarch64", "arm"}
_X64 = {"x64", "x86_64", "amd64", "win64", "64bit", "64"}
_BAD = {"source", "src", "debug", "symbols", "dbg", "headless", "server", "dedicated", "wasm", "android", "ios", "switch", "wiiu"}


def pick_asset(assets: Iterable[dict], rc: Recomp | None = None, plat: str = "", machine: str = "") -> dict | None:
    """The release file for this OS and CPU: a per-project regex (or list of them, best first; keyed "windows" or "windows-arm64") when the catalog gives one, else a scored guess.
    Archives beat installers; a file naming another OS is out; an ARM build is only taken on ARM."""
    plat, machine = plat or platform_key(), machine or machine_key()
    assets = [a for a in assets if a.get("url") and a.get("name")]
    if rc and (pattern := rc.asset.get(f"{plat}-{machine}") or rc.asset.get(plat)):
        # "windows-arm64" beats "windows"; a list is tried in order, so the build wanted most wins and the next is the fallback
        for one in ([pattern] if isinstance(pattern, str) else pattern):
            rx = re.compile(one, re.IGNORECASE)
            if hit := next((a for a in assets if rx.search(a["name"])), None):
                return hit
        return None
    best, best_score = None, 0
    for a in assets:
        name = a["name"].lower()
        if name.endswith(SKIP_SUFFIXES):
            continue
        is_archive = name.endswith(ARCHIVE_SUFFIXES)
        if not (is_archive or name.endswith(SINGLE_FILE_SUFFIXES) or name.endswith(".dmg")):
            continue
        words = set(_TOKEN_SPLIT.split(name))
        if words & _BAD:
            continue
        mine = bool(words & _OS_WORDS[plat]) or (plat == "linux" and name.endswith(".appimage")) \
            or (plat == "windows" and name.endswith(".exe")) or (plat == "macos" and name.endswith(".dmg"))
        other = any(words & ws for p, ws in _OS_WORDS.items() if p != plat)
        if not mine or (other and not (words & _OS_WORDS[plat])):
            continue
        score = 10 + (4 if is_archive else 0) - (2 if name.endswith(".dmg") else 0) - (3 if name.endswith(".exe") and not is_archive else 0)
        arm = bool(words & _ARM)
        if arm != (machine == "arm64") and not (plat == "macos" and "universal" in words):
            score -= 6 if arm else 1
        if words & _X64 and machine == "x64":
            score += 1
        if "universal" in words:
            score += 1
        if score > best_score:
            best, best_score = a, score
    return best


def choose_release(rels: list[Release], rc: Recomp, plat: str = "", machine: str = "") -> tuple[Release, dict] | None:
    """The newest stable release that has a file for this system; failing that, the newest pre-release that does."""
    for want_pre in (False, True):
        for rel in rels:
            if rel.prerelease != want_pre:
                continue
            if asset := pick_asset(rel.assets, rc, plat, machine):
                return rel, asset
    return None


def sha256_of(asset: dict) -> str:
    d = asset.get("digest") or ""
    return d.split(":", 1)[1].lower() if d.startswith("sha256:") else ""


def is_newer(installed: str, latest: str) -> bool:
    """Different tags mean an update unless the installed one is the newer (compared as dotted numbers when both are)."""
    if installed == latest or re.sub(r"^\D+", "", installed) == re.sub(r"^\D+", "", latest) != "":
        return False  # "1.3.197" against "Canary-1.3.197": the same build, only the tag has a prefix
    a, b = (tuple(int(x) for x in re.findall(r"\d+", t)) for t in (installed, latest))
    return b > a if a and b and a != b else True


# ---- the developer's own description ---------------------------------------------------------------------------
ABOUT_TTL = 24 * 3600


def project_about(repo: str, store: Store | None = None, force: bool = False, fallback: str = "", host: str = "") -> str:
    """The one-line description the developers gave the repository on GitHub, else `fallback`. Cached for a day; when
    GitHub can't be reached the last copy is used. A project on another site is not looked up on GitHub (an 'owner/name' there
    could be somebody else's project): it keeps `fallback`."""
    if host:
        return fallback
    key = f"about:{repo}"
    if store and not force and (hit := store.cache_get(key, ABOUT_TTL)) is not None:
        return str(hit)
    try:
        info = json.loads(_get(f"https://api.github.com/repos/{repo}", store.token() if store else "", "application/vnd.github+json", 15))
        text = " ".join(str(info.get("description") or "").split())
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        text = ""
    if text:
        if store:
            store.cache_put(key, text)
        return text
    return (str(store.cache_stale(key) or "") if store else "") or fallback


# ---- installing -----------------------------------------------------------------------------------------------
class Cancelled(Exception):
    pass


def _safe_join(base: Path, member: str) -> Path:
    target = (base / member).resolve()
    if base.resolve() not in (target, *target.parents):
        raise RecompError("The download contains a file outside its folder; it was not unpacked.")
    return target


NEEDS_7ZIP = ("{name} uses a compression method (such as BCJ2) that Distill's built-in unpacker can't read. "
              "Install 7-Zip (7-zip.org) or NanaZip, then press Install again.")


def _reject_escaping_links(dest: Path) -> None:
    """A native 7-Zip keeps symbolic links as they are in the archive; none may point outside the folder it was unpacked into."""
    base = dest.resolve()
    for folder, dirs, files in os.walk(dest):
        for entry in (*dirs, *files):
            p = Path(folder) / entry
            if p.is_symlink() and base not in (target := p.resolve(), *target.parents):
                raise RecompError("The download contains a link that points outside its folder; it was not unpacked.")


def _extract_7z(archive: Path, dest: Path) -> None:
    """A real 7-Zip (or NanaZip) when one is installed: it reads every .7z filter, which py7zr doesn't (RetroArch's archives use BCJ2),
    and it is far faster. py7zr is the fallback; when that can't read the archive either, say what to install."""
    from .constants import SUBPROCESS_FLAGS
    from .system import _py7zr, find_7zip
    if sevenzip := find_7zip():
        run = subprocess.run([sevenzip, "x", "-y", "-bso0", "-bsp0", f"-o{dest}", str(archive)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace", creationflags=SUBPROCESS_FLAGS)
        if run.returncode not in (0, 1):  # 1 is a warning (a file that couldn't be read back, say), not a failure
            tail = (run.stderr or "").strip().splitlines()[-1:] or [""]
            raise RecompError(f"7-Zip couldn't unpack {archive.name} (exit code {run.returncode}). {tail[0]}".strip())
        _reject_escaping_links(dest)
        return
    try:
        py7zr = _py7zr()
    except RuntimeError as exc:
        raise RecompError(NEEDS_7ZIP.format(name=archive.name)) from exc
    try:
        with py7zr.SevenZipFile(archive) as z:
            for member in z.getnames():
                _safe_join(dest, member)
            z.extractall(path=dest)
    except RecompError:
        raise
    except Exception as exc:  # py7zr raises its own family (UnsupportedCompressionMethodError, Bad7zFile...) plus lzma / OS errors
        if "Unsupported" in type(exc).__name__ or "filter" in str(exc).lower():
            raise RecompError(NEEDS_7ZIP.format(name=archive.name)) from exc
        raise RecompError(f"Couldn't unpack {archive.name}: {type(exc).__name__}: {exc}") from exc


def extract(archive: Path, dest: Path) -> None:
    name = archive.name.lower()
    dest.mkdir(parents=True, exist_ok=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                _safe_join(dest, info.filename)
            z.extractall(dest)
            for info in z.infolist():  # zip keeps the executable bit in the high bits of external_attr
                mode = info.external_attr >> 16
                if mode & stat.S_IXUSR and (p := dest / info.filename).is_file():
                    p.chmod(p.stat().st_mode | 0o111)
    elif name.endswith(".7z"):
        _extract_7z(archive, dest)
    elif name.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                _safe_join(dest, m.name)
                if m.issym() or m.islnk():  # a link could point anywhere once unpacked
                    _safe_join(dest, str(Path(m.name).parent / m.linkname))
            if hasattr(tarfile, "data_filter"):  # the safe-extraction filter: 3.12+, and backported to 3.10.12 / 3.11.4
                t.extractall(dest, filter="data")
            else:
                t.extractall(dest)  # members were checked above
    else:
        raise RecompError(f"Don't know how to unpack {archive.name}.")


def _extract_dmg(dmg: Path, dest: Path) -> None:
    if sys.platform != "darwin":
        raise RecompError("A .dmg can only be opened on a Mac.")
    mount = Path(tempfile.mkdtemp(prefix="dmg_"))
    try:
        subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), str(dmg)],
                       check=True, capture_output=True, timeout=120)
        apps = list(mount.glob("*.app"))
        if not apps:
            raise RecompError("The disk image has no app in it.")
        for app in apps:
            shutil.copytree(app, dest / app.name, symlinks=True, dirs_exist_ok=True)
    except subprocess.SubprocessError as exc:
        raise RecompError("Couldn't open the disk image.") from exc
    finally:
        subprocess.run(["hdiutil", "detach", str(mount), "-force"], capture_output=True)
        shutil.rmtree(mount, ignore_errors=True)


_NOT_THE_GAME = re.compile(r"unins|uninst|crash|updater|vc_?redist|dxsetup|setup|installer|helper|launcher_?old|elevate|7z", re.IGNORECASE)


def find_executable(folder: Path, rc: Recomp, plat: str = "") -> Path | None:
    """The file to run inside an unpacked download: the catalog's regex if given, else the best name match."""
    plat = plat or platform_key()
    if rc.exe:
        rx = re.compile(rc.exe, re.IGNORECASE)
        for p in sorted(folder.rglob("*")):
            if rx.search(p.relative_to(folder).as_posix()) and (p.is_file() or p.suffix == ".app"):
                return p
        return None
    cands: list[Path] = []
    if plat == "macos":
        cands = [p for p in folder.rglob("*.app") if p.is_dir()]
    else:
        for p in folder.rglob("*"):
            if not p.is_file() or _NOT_THE_GAME.search(p.name):
                continue
            low = p.name.lower()
            if plat == "windows" and low.endswith(".exe"):
                cands.append(p)
            elif plat == "linux" and (low.endswith(".appimage") or "." not in low and _looks_executable(p)):
                cands.append(p)
    if not cands:
        return None
    words = {w for w in _TOKEN_SPLIT.split(f"{rc.name} {rc.repo} {rc.id}".lower()) if len(w) > 2}

    def score(p: Path) -> tuple:
        stem = set(_TOKEN_SPLIT.split(p.stem.lower()))
        return (len(stem & words), -len(p.relative_to(folder).parts), p.stat().st_size)
    return max(cands, key=score)


def _looks_executable(p: Path) -> bool:
    try:
        with p.open("rb") as f:
            magic = f.read(4)
    except OSError:
        return False
    return magic == b"\x7fELF" or magic[:2] == b"#!"


def writable(folder: Path) -> bool:
    """Can this program add files to the folder? (Windows keeps folders like Program Files closed to normal programs, and
    asking the permission bits is not reliable there, so this simply tries.)"""
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".distill-write-test-"):
            pass
        return True
    except OSError:
        return False


def not_writable_message(name: str, folder: Path | str) -> str:
    return (f"{name} is in {folder}, a protected folder that Distill isn't allowed to change (Windows keeps folders such as "
            f"Program Files closed to normal programs), so it can't be updated there.\n\nMove {name} to a folder you can write to "
            f"(for example inside your Emulators folder), link it again with \"I already have it...\", then update it.")


def _replace_file(item: Path, target: Path) -> None:
    """Move `item` to `target`, replacing what is there. The new file is put beside the old one first and swapped in with one
    rename, so a failure part-way can never leave the player without the file, and a refusal from the system (a protected
    folder, a file in use) is reported in plain words instead of as a raw error."""
    side = target.with_name(target.name + ".distill-new")
    try:
        shutil.move(str(item), str(side))
        os.replace(side, target)
    except OSError as exc:
        try:
            side.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, PermissionError):
            hint = " It may be in use (close it and try again), or in a protected folder such as Program Files (move the program to a folder you can write to)."
        else:
            hint = ""
        raise RecompError(f"Couldn't replace {target}: {exc.strerror or exc}.{hint}") from exc


def _merge_tree(src: Path, dest: Path) -> None:
    """Copy src over dest: new files replace old ones of the same name; anything else already there (saves, settings,
    the player's own mods) is left alone. Updating therefore never costs the player their data."""
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RecompError(f"Couldn't create {dest}: {exc.strerror or exc}.") from exc
    for item in src.iterdir():
        target = dest / item.name
        if item.is_dir() and not item.is_symlink():
            _merge_tree(item, target)
        else:
            _replace_file(item, target)


class Installer:
    """One install or update. `progress(text, done, total)` is called from the worker thread; `cancel` stops it."""

    keep_undo = True  # an update keeps what it replaces so it can be taken back (see rollback). Installers for other things turn this off.

    def __init__(self, store: Store, progress: Callable[[str, int, int], None] = lambda *_: None,
                 cancel: threading.Event | None = None):
        self.store, self.progress, self.cancel = store, progress, cancel or threading.Event()

    def folder_for(self, rc: Recomp) -> Path:
        return root() / "games" / rc.id

    def _guard(self, rc: Recomp) -> None:
        cur = self.store.installed(rc.id)
        if cur and cur.linked == "file":
            raise RecompError(f"{rc.name} sits in a folder shared with other programs, so Distill won't update it. "
                              "Move it into a folder of its own, then link it again.")

    def live_for(self, rc: Recomp) -> Path:
        """Where the unpacked files end up: an update goes where the project already is (linked or not); a fresh install goes to
        <Recomps folder>/<Name> when the person has chosen one, else into Distill's own folder. Subclasses may override this."""
        self._guard(rc)
        cur = self.store.installed(rc.id)
        if cur:
            return Path(cur.folder)
        folder = recomps_root(self.store)
        return folder / folder_name(rc) if folder else self.folder_for(rc) / "app"

    def record_for(self, rc: Recomp, rel: Release, asset: dict, live: Path, exe: Path) -> Installed:
        return Installed(rc.id, rel.tag, str(live), exe.relative_to(live).as_posix(), time.time())

    def find_exe(self, live: Path, rc: Recomp) -> Path | None:
        return find_executable(live, rc)

    def check_asset(self, rc: Recomp, asset: dict) -> None:
        """Called before anything is downloaded; raise RecompError to refuse the file."""
        self._guard(rc)

    def download(self, asset: dict, dest: Path) -> None:
        req = urllib.request.Request(asset["url"], headers={"User-Agent": USER_AGENT})
        sha, done = hashlib.sha256(), 0
        try:
            with urllib.request.urlopen(req, timeout=30) as resp, dest.open("wb") as out:
                total = int(resp.headers.get("Content-Length") or asset.get("size") or 0)
                while chunk := resp.read(1 << 18):
                    if self.cancel.is_set():
                        raise Cancelled
                    out.write(chunk)
                    sha.update(chunk)
                    done += len(chunk)
                    self.progress(f"Downloading {asset['name']}  {fmt_size(done)}" + (f" / {fmt_size(total)}" if total else ""), done, total)
        except (urllib.error.URLError, OSError) as exc:
            raise RecompError(f"Download failed: {exc}") from exc
        if (size := asset.get("size")) and done != size:
            raise RecompError("The download was incomplete.")
        if (want := sha256_of(asset)) and sha.hexdigest() != want:
            raise RecompError("The download's checksum doesn't match what GitHub published; it was discarded.")

    def install(self, rc: Recomp, rel: Release, asset: dict) -> Installed:
        self.check_asset(rc, asset)
        game_dir = self.folder_for(rc)
        game_dir.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="dl_", dir=game_dir))
        try:
            archive = tmp / asset["name"]
            self.download(asset, archive)
            if self.cancel.is_set():
                raise Cancelled
            self.progress("Unpacking...", 0, 0)
            stage = tmp / "stage"
            low = archive.name.lower()
            if low.endswith(ARCHIVE_SUFFIXES):
                extract(archive, stage)
            elif low.endswith(".dmg"):
                stage.mkdir()
                _extract_dmg(archive, stage)
            else:  # a single AppImage / exe
                stage.mkdir()
                shutil.move(str(archive), str(stage / archive.name))
                (stage / archive.name).chmod(0o755)
            while True:  # a lone top-level folder ("Game-1.2/") is peeled so updates always land in the same place
                kids = list(stage.iterdir())
                if len(kids) == 1 and kids[0].is_dir() and kids[0].suffix != ".app":
                    inner = kids[0]
                    inner.rename(stage.with_name("peeled"))
                    shutil.rmtree(stage)
                    stage = stage.with_name("peeled")
                else:
                    break
            live = self.live_for(rc)
            undo = _start_undo(rc.id, live, stage, self.store.installed(rc.id)) if self.keep_undo else None  # (what this update changes, kept so it can be taken back)
            _merge_tree(stage, live)
            exe = self.find_exe(live, rc)
            if exe is None:
                raise RecompError("Unpacked the download but found nothing to run in it. Open the release page to install by hand.")
            if sys.platform != "win32" and exe.is_file():
                exe.chmod(exe.stat().st_mode | 0o111)
            inst = self.record_for(rc, rel, asset, live, exe)
            self.store.set_installed(inst)
            _finish_undo(undo, inst)
            self.progress("Installed.", 1, 1)
            return inst
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def deletable_folder(store: Store, inst: Installed | None) -> Path | None:
    """The folder uninstalling would delete: only inside a folder Distill installs into, never one of those folders themselves, and
    never a copy the person linked. None for anything else."""
    if inst is None or inst.linked:
        return None
    folder = Path(inst.folder)
    try:
        here = folder.resolve()
        homes = [m.resolve() for m in managed_roots(store)]
    except OSError:
        return None
    return folder if any(m in here.parents for m in homes) and here not in homes else None


def dir_size(path: Path) -> int:
    """Bytes in a folder, all the way down (0 when it isn't there)."""
    total = 0
    try:
        for p in path.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


def install_size(store: Store, rid: str) -> int | None:
    """How much room an install Distill made takes: everything uninstalling would delete. That is its folder and the project's own
    folder under games/, which for a default install is the folder around it (games/<id>/app, with saves and settings beside it):
    whichever holds the other is counted once. None when there is nothing Distill would delete: not installed, or a copy the person
    linked (that one is only forgotten, never deleted)."""
    folder = deletable_folder(store, store.installed(rid))
    if folder is None:
        return None
    own = root() / "games" / rid
    try:
        a, b = folder.resolve(), own.resolve()
    except OSError:
        return dir_size(folder) + dir_size(own)
    if a == b or b in a.parents:  # the install is the project's folder, or inside it: that folder holds everything
        return dir_size(own)
    if a in b.parents:  # (the other way round: the project's folder is inside the install)
        return dir_size(folder)
    return dir_size(folder) + dir_size(own)


# ---- taking an update back ---------------------------------------------------------------------------------------
# An update is merged over the folder the project is in (see _merge_tree), so the files it replaces are gone. Before merging, the ones it
# is about to change are copied aside (games/<id>/previous), and the ones it adds are listed, which is enough to put the folder back as it
# was: no second copy of the whole program, and nothing the player's own saves or settings are mixed up in unless the update replaced
# that very file. Only the last update can be taken back: the next one starts a fresh journal.
UNDO_DIR = "previous"
UNDO_MANIFEST = "undo.json"


def _undo_dir(rid: str) -> Path:
    return root() / "games" / rid / UNDO_DIR


def _safe_relative(rel: object) -> PurePosixPath | None:
    """A path inside a folder, written with '/', or None for anything that could point outside it."""
    if not isinstance(rel, str) or not rel or "\\" in rel or ":" in rel:
        return None
    path = PurePosixPath(rel)
    return None if path.is_absolute() or ".." in path.parts or str(path) != rel else path  # (only the plain form a journal writes: no "./", "//" or trailing "/")


def _start_undo(rid: str, live: Path, stage: Path, before: Installed | None) -> Path | None:
    """Called right before an update's files are merged in: keeps what it will change. Best effort: when the room isn't there, the update
    goes ahead without a way back. Returns the journal's manifest (None for a first install, or when it couldn't be kept)."""
    undo = _undo_dir(rid)
    shutil.rmtree(undo, ignore_errors=True)  # (an older update's journal: this one replaces it)
    if before is None or not live.is_dir():
        return None
    replaced: list[str] = []
    added: list[str] = []
    try:
        for src in sorted(stage.rglob("*")):
            if src.is_dir() or src.is_symlink():
                continue
            rel = src.relative_to(stage)
            target = live / rel
            if target.is_symlink() or target.is_dir():
                continue
            if not target.exists():
                added.append(rel.as_posix())
            elif not filecmp.cmp(src, target, shallow=False):  # (a file the update leaves as it was needs no copy)
                (undo / "files" / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, undo / "files" / rel)
                replaced.append(rel.as_posix())
        manifest = undo / UNDO_MANIFEST
        manifest.write_text(json.dumps({"status": "pending", "before": asdict(before), "added": added, "replaced": replaced, "after": ""}), encoding="utf-8")
        return manifest
    except OSError:
        shutil.rmtree(undo, ignore_errors=True)
        return None


def _finish_undo(manifest: Path | None, after: Installed) -> None:
    """The update went in: the journal now says what it is the way back from."""
    if manifest is None:
        return
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data.update(status="done", after=after.version, after_folder=after.folder)
        manifest.write_text(json.dumps(data), encoding="utf-8")
    except (OSError, ValueError):
        shutil.rmtree(manifest.parent, ignore_errors=True)


def rollback_info(store: Store, rid: str) -> dict | None:
    """{'version': what an undo goes back to, 'from': what is installed now, 'files': how many files it puts back or takes out} when the
    last update of an install Distill made can be taken back, else None. The journal must belong to the install as it is now."""
    try:
        data = json.loads((_undo_dir(rid) / UNDO_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    inst = store.installed(rid)
    before = data.get("before") if isinstance(data, dict) else None
    if (inst is None or not isinstance(before, dict) or data.get("status") != "done" or data.get("after") != inst.version
            or data.get("after_folder") != inst.folder or not before.get("version")):
        return None
    return {"version": str(before["version"]), "from": inst.version, "files": len(data.get("added") or []) + len(data.get("replaced") or [])}


def rollback(store: Store, rid: str) -> str:
    """Put the project back as it was before its last update: the files that update replaced are restored, the ones it added are removed,
    and the installed version is what it was. Saves and settings are left alone, except a file the update itself replaced. Raises
    RecompError, with the journal kept so it can be tried again, when a file can't be written (is the program running?)."""
    info = rollback_info(store, rid)
    inst = store.installed(rid)
    if info is None or inst is None:
        raise RecompError("There is no update to take back.")
    undo = _undo_dir(rid)
    data = json.loads((undo / UNDO_MANIFEST).read_text(encoding="utf-8"))
    live = Path(inst.folder)
    try:
        live_real = live.resolve()
    except OSError as exc:
        raise RecompError(f"Couldn't reach {live}.") from exc
    if not live.is_dir():
        raise RecompError("The program's folder is gone, so there is nothing to put back.")
    replaced = [_safe_relative(x) for x in data.get("replaced") or []]
    added = [_safe_relative(x) for x in data.get("added") or []]
    if None in replaced or None in added:
        raise RecompError("The saved undo information is damaged, so Distill won't use it.")
    for rel in replaced:
        src, dst = undo / "files" / rel, live / rel
        if not src.is_file() or live_real not in dst.resolve().parents:
            raise RecompError("The saved undo information is incomplete, so Distill won't use it.")
    for rel in replaced:
        dst = live / rel
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(undo / "files" / rel, dst)
        except OSError as exc:
            raise RecompError(f"Couldn't put {rel} back: {exc.strerror or exc}. Is the program still running?") from exc
    for rel in added:
        dst = live / rel
        try:
            if dst.is_file() and not dst.is_symlink() and live_real in dst.resolve().parents:
                dst.unlink()
            folder = dst.parent  # (a folder that held only what the update added goes too)
            while folder != live and live_real in folder.resolve().parents and not any(folder.iterdir()):
                folder.rmdir()
                folder = folder.parent
        except OSError:
            pass
    before = data["before"]
    store.set_installed(Installed(**{k: v for k, v in before.items() if k in Installed.__dataclass_fields__}))
    shutil.rmtree(undo, ignore_errors=True)
    return f"Rolled back to {info['version']}."


def uninstall(store: Store, rc: Recomp) -> str:
    """Remove an install Distill made. A project the person linked is only forgotten, never deleted. Returns a sentence saying
    what happened."""
    inst = store.installed(rc.id)
    if inst is not None and inst.linked:
        store.set_installed(None, rc.id)
        shutil.rmtree(_undo_dir(rc.id), ignore_errors=True)  # (the way back from an update of a copy that is no longer Distill's to manage)
        return "Removed from Distill. Your files were left where they are."
    if (folder := deletable_folder(store, inst)) is not None:
        shutil.rmtree(folder, ignore_errors=True)
    shutil.rmtree(root() / "games" / rc.id, ignore_errors=True)
    store.set_installed(None, rc.id)
    return "Uninstalled."


# ---- the Recomps folder, and installs the person already has ----------------------------------------------------
SCAN_SKIP = {"saves", "savestates", "shaders", "cache", "mods", "logs", "screenshots", "textures", "roms", "rom", "node_modules",
             ".git", "$recycle.bin", "system volume information"}
SCAN_DEPTH = 2
EXE_DEPTH = 3  # how far into a project's folder to look for its program
_ILLEGAL_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def recomps_root(store: Store) -> Path | None:
    """The folder the person chose to keep their recomps in, if any."""
    v = store.get("rc_root")
    return Path(str(v)) if v else None


def set_recomps_root(store: Store, path: Path | str | None) -> None:
    """Choose (or, with None, clear) the Recomps folder. Folders chosen before are remembered, so a project Distill installed into
    one of them can still be uninstalled after the choice changes."""
    if path:
        past = [x for x in store.get("rc_past_roots") or [] if isinstance(x, str)]
        if (old := recomps_root(store)) and str(old) not in past:
            past.append(str(old))
        store.put("rc_past_roots", past)
    store.put("rc_root", str(path) if path else "")


def managed_roots(store: Store) -> list[Path]:
    """Folders Distill itself installs projects into: its own, the Recomps folder, and the ones used before."""
    out = [root()]
    for v in (store.get("rc_root"), *(store.get("rc_past_roots") or [])):
        if isinstance(v, str) and v and Path(v) not in out:
            out.append(Path(v))
    return out


def folder_name(rc: Recomp) -> str:
    return _ILLEGAL_NAME.sub("", rc.name).strip(" .") or rc.id


def update_available(inst: Installed | None, latest_tag: str) -> bool:
    """A project whose version isn't known (one the person already had) is never reported as out of date: there is nothing to compare."""
    return bool(inst and inst.version and is_newer(inst.version, latest_tag))


def _ago(iso_date: str, today: datetime) -> str:
    """'3 days ago', '5 weeks ago', '8 months ago' for a YYYY-MM-DD date; '' when it isn't one."""
    try:
        days = (today.date() - datetime.strptime(iso_date[:10], "%Y-%m-%d").date()).days
    except ValueError:
        return ""
    if days < 0:
        return ""
    if days < 14:
        return "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{days // 30} months ago" if days < 700 else f"{days // 365} years ago"


def new_within(r: Recomp, days: int, today: datetime | None = None) -> bool:
    """True when Decomp Buddy first listed the project in the last `days` days. A project from a list that gives no date is never "new":
    nothing says when it appeared."""
    today = today or datetime.now(timezone.utc)
    try:
        age = (today.date() - datetime.strptime(r.listed[:10], "%Y-%m-%d").date()).days
    except ValueError:
        return False
    return 0 <= age < days


def gone_state(r: Recomp) -> str:
    """Why a project can't be downloaded again from here: 'takedown' (Decomp Buddy says its host took it down), 'delisted' (no list
    mentions it any more), or '' (nothing is wrong). Only an installed project can be in either state: nothing else is kept once it is gone."""
    return "takedown" if r.takedown else "delisted" if r.delisted else ""


def gone_notes(r: Recomp) -> list[tuple[str, str]]:
    """(level, text) notes for a project that is gone or archived, said plainly: what it means for the copy that is installed."""
    out: list[tuple[str, str]] = []
    state = gone_state(r)
    if state == "takedown":
        out.append(("bad", "Taken down. Decomp Buddy reports that this project's host took it down. Your installed copy still runs, but there will be "
                           "no updates, and it may not be possible to download it again."))
    elif state == "delisted":
        out.append(("warn", "No longer listed. No list Distill reads has this project now: it may have been removed, renamed or moved. Your installed "
                            "copy still runs, but it may not be possible to download it again or to update it."))
    if r.archived:
        out.append(("warn", "Archived by its owner: it won't get any more updates."))
    return out


def reinstall_warning(projects: Iterable[Recomp]) -> str:
    """A sentence for the confirmation before uninstalling, naming the projects that couldn't be downloaded again; '' when there are none."""
    names = [p.name for p in projects if gone_state(p)]
    if not names:
        return ""
    return (f"{names[0]} is no longer available to download, so once it is uninstalled it may be gone for good." if len(names) == 1 else
            f"{', '.join(names[:3])}{' and more' if len(names) > 3 else ''} are no longer available to download, so once uninstalled they may be gone for good.")


NEW_ACCOUNT_DAYS = 30  # an owner account younger than this is pointed out (most projects' owners are young: the scene is new)


def fact_chips(r: Recomp) -> list[tuple[str, str, str]]:
    """(text, tone, tip) for the chips under a project's title: how far along it is, the Steam Deck, and what it offers. The tip is the
    project's own sentence behind the chip. tone: 'ok', 'accent', 'warn', 'bad' or 'muted'."""
    out: list[tuple[str, str, str]] = []
    if r.completeness:
        tone = {"playable": "ok", "mostly": "accent", "partial": "warn", "wip": "bad"}[r.completeness]
        out.append((COMPLETENESS_LABELS[r.completeness], tone, r.completeness_note))
    if r.deck:
        out.append((DECK_LABELS[r.deck], "muted" if r.deck == "mentioned" else "ok", r.deck_note))
    out.extend((FEATURE_LABELS[k], "muted", quote) for k, quote in r.features if k in FEATURE_LABELS)
    return out


def trust_rows(r: Recomp, today: datetime | None = None) -> list[tuple[str, str, str]]:
    """(label, text, level) for what is known about who stands behind a project's downloads; level is 'warn' for what deserves a look and
    '' otherwise. The uploader kinds are Decomp Buddy's own (who put the release files up); nothing here says a download is safe."""
    today = today or datetime.now(timezone.utc)
    out: list[tuple[str, str, str]] = []
    who = ", ".join(r.uploaders)
    if r.uploaded_by == "owner":
        out.append(("Release files", "Uploaded by the project's owner", ""))
    elif r.uploaded_by == "bot":
        out.append(("Release files", "Uploaded by an automated build", ""))
    elif r.uploaded_by == "regular":
        out.append(("Release files", f"Uploaded by {who or 'a regular contributor'}" + (" (a regular contributor)" if who else ""), ""))
    elif r.uploaded_by == "other":
        out.append(("Release files", f"Uploaded by {who or 'someone'}, who isn't the owner or a regular contributor", "warn"))
    if r.owner_since:
        ago = _ago(r.owner_since, today)
        try:
            young = (today.date() - datetime.strptime(r.owner_since[:10], "%Y-%m-%d").date()).days < NEW_ACCOUNT_DAYS
        except ValueError:
            young = False
        if ago:
            out.append(("Owner account", f"Created {r.owner_since[:10]} ({ago})", "warn" if young else ""))
    if r.license:
        out.append(("License", r.license, ""))
    if r.scanned_at:
        out.append(("Malware scan", f"Nothing found when Decomp Buddy scanned its downloads ({r.scanned_at})", ""))
    if r.downloads:
        out.append(("Downloads", f"{r.downloads:,}", ""))
    return out


@dataclass(frozen=True, slots=True)
class SourceChoice:
    """One repository a project can be installed from."""
    label: str
    host: str  # "" = GitHub
    repo: str
    note: str = ""
    recommended: bool = False  # what is used until the person chooses
    original: bool = False  # the repository the project was listed with


_ALTERNATIVES: dict[str, tuple[int, list[dict]]] = {}  # path -> (modified time, what it said): it is asked about for every project listed


def _alternative_table() -> list[dict]:
    path = ASSETS_DIR / "recomp_sources.json"
    try:
        stamp = path.stat().st_mtime_ns
        held = _ALTERNATIVES.get(str(path))
        if held is not None and held[0] == stamp:
            return held[1]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    table = [a for a in data.get("alternatives", []) if isinstance(a, dict)] if isinstance(data, dict) else []
    _ALTERNATIVES[str(path)] = (stamp, table)
    return table


def alternatives_for(r: Recomp) -> list[SourceChoice]:
    """The repositories this project can be installed from: the recommended one (if the bundled table knows one) first, then the project's
    own listing, then any others the table knows. Every address in the table is checked like one the person types."""
    here = (r.host, r.repo.lower())
    choices: list[SourceChoice] = []
    for entry in _alternative_table():
        mine = entry.get("for") or {}
        if (forge_base(str(mine.get("host") or "")) if mine.get("host") else "", str(mine.get("repo") or "").lower()) != here:
            continue
        for o in entry.get("options") or []:
            try:
                host, repo = parse_project(f"{o.get('host')}/{o.get('repo')}" if o.get("host") else str(o.get("repo") or ""))
            except (RecompError, AttributeError):
                continue
            choices.append(SourceChoice(str(o.get("label") or repo), host, repo, str(o.get("note") or ""), bool(o.get("recommended")),
                                        (host, repo.lower()) == here))
    if not any(c.original for c in choices):
        choices.append(SourceChoice(f"{r.name} as listed", r.host, r.repo, "", False, True))
    return sorted(choices, key=lambda c: (not c.recommended, not c.original))


def with_chosen_source(r: Recomp, store: Store) -> Recomp:
    """The project as it will be installed: from the repository the person chose, else the bundled table's recommended one, else the one
    it was listed with. What the catalog said about the newest release belonged to the listed repository, so it is dropped for another."""
    pick = store.install_from(r.id)
    if pick is None:
        pick = next(((c.host, c.repo) for c in alternatives_for(r) if c.recommended), None)
    if pick is None or (pick[0], pick[1].lower()) == (r.host, r.repo.lower()):
        return r
    return replace(r, host=pick[0], repo=pick[1], latest="", latest_at="")


def update_hinted(inst: Installed | None, r: Recomp) -> bool:
    """update_available on the catalog's word for the newest release, before GitHub has been asked: only when the installed version and
    the catalog's both name a version and the catalog's is higher. It never reports a mere difference of tags."""
    return bool(inst and inst.version and r.latest and newer_by_number(inst.version, r.latest))


def news_hinted(seen: str | None, r: Recomp) -> bool:
    """bookmark_news on the catalog's word for the newest release (same strictness as update_hinted)."""
    return bool(seen and r.latest and newer_by_number(seen, r.latest))


def bookmark_news(seen: str | None, latest_tag: str) -> bool:
    """True when a bookmarked project has a release newer than the one the person last saw. `seen` is that tag as `Store.bookmarks()` holds it
    (None = not bookmarked, '' = bookmarked before any release was known: nothing to compare with yet)."""
    return bool(seen and latest_tag and is_newer(seen, latest_tag))


def note_release(store: Store, rid: str, latest_tag: str) -> None:
    """A project bookmarked before any release was known takes the first release seen as its starting point, so that one is not news."""
    if latest_tag and store.bookmarks().get(rid) == "":
        store.mark_seen(rid, latest_tag)


@dataclass(slots=True)
class Found:
    id: str
    folder: str
    exe: str  # relative to folder
    linked: str  # "folder" | "file"
    version: str = ""
    released: tuple[str, ...] = ()  # link(): projects that had been pointed at this same program and no longer are


def _spaced(text: str) -> str:
    return " ".join(w for w in _TOKEN_SPLIT.split(text.lower()) if w)


def _compact(text: str) -> str:
    return _TOKEN_SPLIT.sub("", text.lower())


class _Matcher:
    """Does a folder or file name look like one of this project's names?"""

    def __init__(self, rc: Recomp):
        names = {rc.id, rc.name, rc.repo.split("/")[-1]}
        self.forms = [(_spaced(n), _compact(n)) for n in names if len(_compact(n)) >= 3]

    def __call__(self, name: str) -> int:
        """0 = no, else how many characters of the name matched (a longer match beats a shorter one)."""
        spaced, compact, best = _spaced(name), _compact(name), 0
        for sp, co in self.forms:
            if spaced == sp or spaced.startswith(sp + " ") or compact == co or (compact.startswith(co) and compact[len(co)].isdigit()):
                best = max(best, len(co))
        return best


def _version_in_name(name: str) -> str:
    m = re.search(r"(?<![\w.])v?(\d+(?:\.\d+){1,3})(?![\w])", name)
    return m.group(1) if m else ""


def locate_exe(folder: Path, rc: Recomp, plat: str = "", depth: int = EXE_DEPTH) -> Path | None:
    """The file to run inside a project's folder. Looks a few levels down only, and not into folders that hold saves or mods."""
    plat = plat or platform_key()
    rx = re.compile(rc.exe, re.IGNORECASE) if rc.exe else None
    cands: list[Path] = []
    base = len(folder.parts)
    for dirpath, dirnames, filenames in os.walk(folder):
        here = Path(dirpath)
        level = len(here.parts) - base
        if plat == "macos":
            apps = [d for d in dirnames if d.lower().endswith(".app")]
            cands += [here / d for d in apps]
            dirnames[:] = [d for d in dirnames if not d.lower().endswith(".app")]
        dirnames[:] = [d for d in dirnames if d.lower() not in SCAN_SKIP] if level < depth else []
        for fn in filenames:
            p = here / fn
            if rx:
                if rx.search(p.relative_to(folder).as_posix()):
                    cands.append(p)
                continue
            low = fn.lower()
            if _NOT_THE_GAME.search(fn):
                continue
            if plat == "windows" and low.endswith(".exe") or plat == "linux" and (low.endswith(".appimage") or "." not in low and _looks_executable(p)):
                cands.append(p)
    if rx and plat == "macos":
        cands = [p for p in cands if rx.search(p.relative_to(folder).as_posix())]
    if not cands:
        return None
    words = {w for w in _TOKEN_SPLIT.split(f"{rc.name} {rc.repo} {rc.id}".lower()) if len(w) > 2}

    def score(p: Path) -> tuple:
        stem = set(_TOKEN_SPLIT.split(p.stem.lower()))
        try:
            when = p.stat().st_mtime
        except OSError:
            when = 0.0
        return (len(stem & words), -len(p.relative_to(folder).parts), when)  # newest wins, so an update beats the old version beside it
    return max(cands, key=score)


def _is_program(p: Path, plat: str) -> bool:
    low = p.name.lower()
    return low.endswith(".exe") if plat == "windows" else low.endswith(".app") if plat == "macos" else low.endswith(".appimage")


def scan_folder(folder_: Path, catalog: Iterable[Recomp], plat: str = "", depth: int = SCAN_DEPTH,
                stop: Callable[[], bool] = lambda: False) -> dict[str, Found]:
    """Projects already in `folder_`: a folder named like one (Ship of Harkinian, 2ship-v3.0) with its program inside, or a loose
    AppImage / exe named like one. The first match for each project wins."""
    plat = plat or platform_key()
    matchers = {r.id: (r, _Matcher(r)) for r in catalog if plat in r.platforms}
    found: dict[str, Found] = {}

    def best(name: str) -> Recomp | None:
        score, r = max(((m(name), r) for r, m in matchers.values()), key=lambda t: t[0], default=(0, None))
        return r if score else None

    def walk(here: Path, left: int) -> None:
        try:
            kids = sorted(here.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return
        for kid in kids:
            if stop():
                return
            if kid.name.startswith(".") or kid.name.lower() in SCAN_SKIP:
                continue
            try:
                is_dir = kid.is_dir()
            except OSError:
                continue
            if is_dir and kid.suffix.lower() != ".app":
                r = best(kid.name)
                if r and r.id not in found and (exe := locate_exe(kid, r, plat)):
                    found[r.id] = Found(r.id, str(kid), exe.relative_to(kid).as_posix(), "folder", _version_in_name(kid.name) or _version_in_name(exe.name))
                elif not r and left > 1:
                    walk(kid, left - 1)
            elif _is_program(kid, plat):
                r = best(kid.stem)
                if r and r.id not in found:
                    found[r.id] = Found(r.id, str(here), kid.name, "file", _version_in_name(kid.stem))
    walk(folder_, depth)
    return found


def scan_all(store: Store, catalog: Iterable[Recomp], plat: str = "", stop: Callable[[], bool] = lambda: False) -> dict[str, Found]:
    """What is already in the Recomps folder (nothing, if none has been chosen)."""
    folder = recomps_root(store)
    return scan_folder(folder, list(catalog), plat, SCAN_DEPTH, stop) if folder and folder.is_dir() else {}


def _program_key(folder: str, exe: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.join(folder, exe)))


def others_at(store: Store, rid: str, folder: str, exe: str) -> list[str]:
    """The ids of other projects the store records at this very program. One program is one project."""
    key = _program_key(folder, exe)
    out = []
    for other in list((store.data.get("installed") or {})):
        if other != rid and (inst := store.installed(other)) is not None and _program_key(inst.folder, inst.exe) == key:
            out.append(other)
    return out


def apply_scan(store: Store, found: dict[str, Found]) -> list[str]:
    """Remember what a scan found. An install whose files are still there is kept; a missing or new one is set. Returns the ids
    that are newly linked."""
    new = []
    for rid, f in found.items():
        cur = store.installed(rid)
        if cur and cur.exe_path().exists():
            continue
        if others_at(store, rid, f.folder, f.exe):
            continue  # another project already has this program: a name match doesn't take it
        store.set_installed(Installed(rid, f.version, f.folder, f.exe, time.time(), f.linked))
        new.append(rid)
    return new


def link(store: Store, rc: Recomp, path: Path | str, plat: str = "") -> Found:
    """Point Distill at an install the person chose by hand: its program, or the folder holding it."""
    plat = plat or platform_key()
    path = Path(path)
    if path.is_dir() and path.suffix.lower() != ".app":
        exe = locate_exe(path, rc, plat)
        if exe is None:
            raise RecompError(f"Found nothing to run for {rc.name} in that folder.")
        folder = path
    elif path.exists():
        exe, folder = path, path.parent
    else:
        raise RecompError("That file or folder doesn't exist.")
    shared = {Path.home()}
    if chosen := recomps_root(store):
        shared.add(chosen)
    kind = "file" if folder in shared else "folder"  # a program sitting loose in a shared folder: never merge updates into it
    rel = exe.relative_to(folder).as_posix()
    rivals = others_at(store, rc.id, str(folder), rel)
    for other in rivals:
        held = store.installed(other)
        if held is not None and not held.linked:
            raise RecompError(f"That is the copy Distill installed for {other}, so it can't also be {rc.name}.")
    version = _version_in_name(folder.name) or _version_in_name(exe.name) if kind == "folder" else _version_in_name(exe.stem)
    store.set_installed(Installed(rc.id, version, str(folder), rel, time.time(), kind))
    for other in rivals:  # the person has said what this program is: whoever else was pointed at it lets go
        store.set_installed(None, other)
    return Found(rc.id, str(folder), rel, kind, version, tuple(rivals))


def _is_console_exe(exe: Path) -> bool:
    """True for a Windows program built for a console (PE subsystem 3). Such a program must be given a console of its own when started
    from a window-only app like this one: with none, some (Ryujinx) stop at once. A normal double-click gives them one."""
    try:
        with exe.open("rb") as f:
            head = f.read(64)
            at = int.from_bytes(head[0x3C:0x40], "little")
            f.seek(at)
            pe = f.read(24 + 70)
    except OSError:
        return False
    return len(pe) >= 24 + 70 and pe[:4] == b"PE\0\0" and int.from_bytes(pe[24 + 68:24 + 70], "little") == 3


def launch(inst: Installed, detach: bool = True) -> subprocess.Popen:
    """Start an installed project. With `detach` off it stays in the caller's process tree (and on a Mac `open` waits for it to quit), which is
    what `distill --launch` needs so that whatever started it, Sunshine for one, can tell when the game ends."""
    exe = inst.exe_path()
    if not exe.exists():
        raise RecompError("The game's files are missing. Install it again.")
    flags = 0
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        if _is_console_exe(exe):
            flags, quiet = subprocess.CREATE_NEW_CONSOLE, {}  # as when double-clicked: its own console, its own streams
        elif detach:
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        cmd = [str(exe)]
    elif sys.platform == "darwin" and exe.suffix == ".app":
        cmd = ["open", str(exe)] if detach else ["open", "-W", str(exe)]
    else:
        cmd = [str(exe)]
    try:
        return subprocess.Popen(cmd, cwd=str(exe.parent), creationflags=flags, close_fds=True,
                                start_new_session=(detach and sys.platform != "win32"), **quiet)
    except OSError as exc:
        raise RecompError(f"Couldn't start it: {exc}") from exc


# ---- do I own the game? ---------------------------------------------------------------------------------------
_N64_MAGIC = {b"\x80\x37\x12\x40": None, b"\x37\x80\x40\x12": "v64", b"\x40\x12\x37\x80": "n64"}


def rom_hashes(path: Path, stop: threading.Event | None = None) -> tuple[str, str] | None:
    """(sha1, crc32) of a dump as the preservation databases list it. N64 dumps in the other byte orders (.v64, .n64)
    are put back to big-endian first, so the same game matches whatever the file was saved as."""
    sha, crc = hashlib.sha1(), 0
    try:
        with path.open("rb") as f:
            head = f.read(4)
            order = _N64_MAGIC.get(head)
            f.seek(0)
            while chunk := f.read(1 << 20):
                if stop is not None and stop.is_set():
                    return None
                if order == "v64":
                    chunk = _swap(chunk, 2)
                elif order == "n64":
                    chunk = _swap(chunk, 4)
                sha.update(chunk)
                crc = zlib.crc32(chunk, crc)
    except OSError:
        return None
    return sha.hexdigest(), f"{crc & 0xFFFFFFFF:08x}"


_HASH_CACHE: dict[tuple[str, int, int], tuple[str, str]] = {}
_HASH_CACHE_MAX = 4096


def cached_rom_hashes(path: Path, stop: threading.Event | None = None) -> tuple[str, str] | None:
    """`rom_hashes`, remembered while the file is unchanged (same size and modified time): checking the library again after a pick must
    not read every game from disk again."""
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return rom_hashes(path, stop)
    hit = _HASH_CACHE.get(key)
    if hit is not None:
        return hit
    got = rom_hashes(path, stop)
    if got is not None:
        if len(_HASH_CACHE) >= _HASH_CACHE_MAX:
            _HASH_CACHE.pop(next(iter(_HASH_CACHE)))
        _HASH_CACHE[key] = got
    return got


def _swap(data: bytes, width: int) -> bytes:
    data = data[:len(data) - len(data) % width]
    out = bytearray(data)
    for i in range(width):
        out[i::width] = data[width - 1 - i::width]
    return bytes(out)


def _words(name: str) -> set[str]:
    return {w for w in _TOKEN_SPLIT.split(name.lower()) if w}


def _same_system(a: str, b: str) -> bool:
    """Same console. A community entry whose console isn't known ('Unknown') is compared by name alone."""
    return b == UNKNOWN_SYSTEM or a.casefold() == b.casefold()


def match_library(recomps: Iterable[Recomp], entries: Iterable, stop: threading.Event | None = None,
                  note: Callable[[str], None] = lambda _t: None) -> dict[str, RomMatch]:
    """Which projects the library can run. `entries` are library report rows (name, system, kind, size, path).

    A file counts when it is for the project's console and its name holds the game's words ('likely'). When the
    catalog lists checksums the file is hashed too: a hit is 'verified', a miss 'mismatch' (the wrong region or a
    bad dump). Only files that look right are ever read."""
    entries = [e for e in entries if getattr(e, "path", "")]
    out: dict[str, RomMatch] = {}
    cache: dict[str, tuple[str, str] | None] = {}
    traits: dict[int, tuple[str, set[str]]] = {}  # per file: (extension, name words), worked out once, not once per project
    for rc in recomps:
        if stop is not None and stop.is_set():
            break
        best: RomMatch | None = None
        rank = {"verified": 3, "likely": 2, "mismatch": 1}
        for e in entries:
            if not _same_system(e.system, rc.system):
                continue
            if id(e) not in traits:
                traits[id(e)] = ("." + e.kind.lower().lstrip("."), _sig_words(Path(e.name).stem))
            ext, words = traits[id(e)]
            named = any(bool(need := {w for w in n if w not in _STOP_WORDS}) and need <= words for n in rc.rom.names)
            if not named and not (rc.rom.sha1 or rc.rom.crc32):
                continue
            is_folder = e.kind.upper() == "FOLDER"  # a game dumped as a folder: its file is the one that starts it (default.xex, EBOOT.BIN)
            if is_folder:
                have = {".folder", Path(e.path).suffix.lower()}
                raw = not rc.rom.exts or bool(have & set(rc.rom.exts))
            else:
                raw = not rc.rom.exts or ext in rc.rom.exts
            hashable = bool(rc.rom.sha1 or rc.rom.crc32) and raw and e.size <= HASH_LIMIT and not is_folder
            got = None
            if hashable:
                if e.path not in cache:
                    note(f"Checking {e.name}...")
                    cache[e.path] = cached_rom_hashes(Path(e.path), stop)
                got = cache[e.path]
            result: RomMatch | None = None
            if got and (got[0] in rc.rom.sha1 or got[1] in rc.rom.crc32):
                result = RomMatch("verified", e.path)
            elif got and named:
                result = RomMatch("mismatch", e.path, "The file's checksum isn't one this project accepts (wrong region or revision?).")
            elif not got and named:
                result = RomMatch("likely", e.path, "" if raw else "It's a folder of extracted files; the project needs the original dump." if is_folder
                                  else f"It's a {ext[1:].upper()} file; the project needs the original dump.")
            if result and (best is None or rank[result.status] > rank[best.status]):
                best = result
        if best:
            out[rc.id] = best
    return out


_RANK = {"verified": 3, "likely": 2, "mismatch": 1}


def merge_matches(*found: dict[str, RomMatch]) -> dict[str, RomMatch]:
    """The best match for each project out of several checks: a better status wins, and for the same status a game that is already on this
    computer wins over one that still has to be downloaded."""
    out: dict[str, RomMatch] = {}
    for matches in found:
        for rid, m in matches.items():
            old = out.get(rid)
            if old is None or (_RANK[m.status], not m.remote) > (_RANK[old.status], not old.remote):
                out[rid] = m
    return out


def match_games(recomps: Iterable[Recomp], games: Iterable, stop: threading.Event | None = None,
                note: Callable[[str], None] = lambda _t: None, label: Callable[[str], str] = lambda sid: "") -> dict[str, RomMatch]:
    """Which projects the Games library can run: the games found on this computer (hashed, as `match_library` does) and the games a source
    lists that are not downloaded yet (matched by console and name alone, and marked `remote` so the page can offer to fetch them).
    `games` are games.Game objects; `label(source id)` names a source."""
    recomps = list(recomps)
    here, remote = [], []
    by_path: dict[str, object] = {}
    for g in games:
        if not getattr(g, "path", ""):
            continue
        entry = SimpleNamespace(name=g.name, system=g.system, kind=g.kind, size=int(g.size or 0), path=g.path)
        if getattr(g, "installed", True):
            here.append(entry)
        else:
            entry.size = HASH_LIMIT + 1  # its file isn't here: nothing to read
            remote.append(entry)
        by_path[g.path] = g
    out = []
    for entries, is_remote in ((here, False), (remote, True)):
        found = match_library(recomps, entries, stop, note)
        for m in found.values():
            g = by_path.get(m.path)
            if g is not None:
                m.game_id = getattr(g, "id", "")
            if is_remote:
                m.remote, m.source = True, label(getattr(g, "source", "")) if g is not None else ""
                m.note = m.note or "Not downloaded yet."
        out.append(found)
    return merge_matches(*out)


# ---- cover art ------------------------------------------------------------------------------------------------
_IMG_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF")  # PNG, JPEG, GIF, WebP


_KEPT_COVERS = ("custom", "romm", "steamgriddb")  # where a poster came from that a change in how LaunchBox boxes are chosen can't have got wrong


def _recheck_found_covers(d: Path) -> None:
    """Once, after boxes began to be chosen by console: let go of the posters Distill found by itself (the LaunchBox ones), so each is looked for again and a PS3 case that was kept for the PC or Xbox 360 version is replaced. A poster the person
    chose, one from their RomM server and one from SteamGridDB stay."""
    for src in d.glob("*.src"):
        try:
            kept = src.read_text(encoding="utf-8").strip() in _KEPT_COVERS
        except OSError:
            continue
        if not kept:
            for pic in d.glob(f"{src.stem}.*"):
                if pic.suffix.lower() in (".jpg", ".png", ".gif", ".webp", ".src"):
                    pic.unlink(missing_ok=True)
    (d / ".by-console").write_text("1", encoding="utf-8")


def art_dir() -> Path:
    d = root() / "posters-v3"
    d.mkdir(parents=True, exist_ok=True)
    if not (d / ".by-console").exists():
        try:
            _recheck_found_covers(d)
        except OSError:  # (a poster the window has open this moment goes next time)
            pass
    return d


_COVER_SUFFIXES = (".jpg", ".png", ".gif", ".webp")
_ART_INDEX: dict = {"root": None, "mtime": None, "at": 0.0, "files": {}}
_ART_INDEX_LOCK = threading.Lock()
_ART_INDEX_TTL = 1.0  # seconds: a poster written by another thread shows up within this, and the folder is not walked per paint


def _art_index() -> dict[str, Path]:
    """{poster id: file} for the poster folder, rebuilt when the folder changes (or after a second), not on every lookup."""
    now = time.monotonic()
    idx = _ART_INDEX
    base = root()
    with _ART_INDEX_LOCK:
        if idx["root"] == base and now - idx["at"] < _ART_INDEX_TTL:
            return idx["files"]
    d = art_dir()
    try:
        mtime = d.stat().st_mtime_ns
    except OSError:
        mtime = None
    with _ART_INDEX_LOCK:
        if idx["root"] == base and idx["mtime"] == mtime and mtime is not None and now - idx["at"] < 8 * _ART_INDEX_TTL:
            idx["at"] = now
            return idx["files"]
    files: dict[str, Path] = {}
    try:
        with os.scandir(d) as it:
            for entry in it:
                name = entry.name
                dot = name.rfind(".")
                if dot > 0 and name[dot:].lower() in _COVER_SUFFIXES:
                    files.setdefault(name[:dot], Path(entry.path))
    except OSError:
        pass
    with _ART_INDEX_LOCK:
        idx.update(root=base, mtime=mtime, at=now, files=files)
    return files


def invalidate_art_index() -> None:
    with _ART_INDEX_LOCK:
        _ART_INDEX["at"] = 0.0
        _ART_INDEX["mtime"] = None


def art_index_snapshot() -> dict[str, Path]:
    """{poster id: file} as the poster folder was last read (see _art_index)."""
    return _art_index()


def cached_cover(rc: Recomp) -> Path | None:
    hit = _art_index().get(rc.id)
    if hit is not None and not hit.exists():  # (gone since the folder was read)
        invalidate_art_index()
        return None
    return hit


def _image(url: str) -> bytes | None:
    try:
        data = _get(url, timeout=15)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if 1024 < len(data) <= MAX_ART_BYTES and data.startswith(_IMG_MAGIC) else None


def _ext_of(data: bytes) -> str:
    return ".png" if data.startswith(b"\x89PNG") else ".gif" if data.startswith(b"GIF8") else ".webp" if data.startswith(b"RIFF") else ".jpg"


_LB_SEARCH = "https://gamesdb.launchbox-app.com/games/results/"
_LB_DETAIL = "https://gamesdb.launchbox-app.com/games/details/"
_LB_IMAGES = "https://gamesdb.launchbox-app.com/games/images/"
_LB_IMG = re.compile(r"https?://(?:images\.launchbox-app\.com|gamesdb-images\.launchbox\.gg)/+(?:r2_)?[0-9a-f-]{36}\.(?:jpg|jpeg|png|webp)", re.IGNORECASE)  # (two hosts; the older pictures are written with a double slash)
_LB_LINK = re.compile(r"/games/(?:details|images)/(\d+)(?:-([a-z0-9-]+))?", re.IGNORECASE)
_OG_IMG = re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', re.IGNORECASE)
LB_PLATFORMS = {"GameCube": "Nintendo GameCube", "Wii": "Nintendo Wii", "Wii U": "Nintendo Wii U", "Xbox": "Microsoft Xbox", "Xbox 360": "Microsoft Xbox 360",
                "PlayStation": "Sony Playstation", "PlayStation 2": "Sony Playstation 2", "PlayStation 3": "Sony Playstation 3",
                "PlayStation 4": "Sony Playstation 4", "PSP": "Sony PSP", "PS Vita": "Sony Playstation Vita", "SNES": "Super Nintendo Entertainment System",
                "NES": "Nintendo Entertainment System", "Nintendo 64": "Nintendo 64", "Nintendo DS": "Nintendo DS", "Nintendo 3DS": "Nintendo 3DS",
                "3DS": "Nintendo 3DS", "Switch": "Nintendo Switch", "Dreamcast": "Sega Dreamcast", "Saturn": "Sega Saturn", "Sega Saturn": "Sega Saturn",
                "PC": "Windows", "DOS": "MS-DOS"}
# Consoles whose box is told apart from the same game's box on another console (a game is on a PC, an Xbox 360 and a PS3 at once). An entry the
# site shows on a different one of these is never used for the game: a PS3 case on the PC or Xbox 360 version is wrong, a plain placeholder is not.
_LB_STRICT = frozenset(_c for _c in ("Windows", "MS-DOS", "Microsoft Xbox", "Microsoft Xbox 360", "Sony Playstation", "Sony Playstation 2", "Sony Playstation 3",
                                     "Sony Playstation 4", "Sony PSP", "Sony Playstation Vita", "Nintendo GameCube", "Nintendo Wii", "Nintendo Wii U",
                                     "Nintendo Switch", "Nintendo 3DS", "Nintendo DS", "Nintendo 64", "Sega Dreamcast", "Sega Saturn"))
_LB_PLATFORM_LINK = re.compile(r"/platforms/games/\d+-([^\"'/<>?#\s]+)", re.IGNORECASE)


def lb_platform(system: str) -> str:
    """LaunchBox's name for one of Distill's systems ('PC' -> 'Windows', 'Xbox 360' -> 'Microsoft Xbox 360'); a name it already is, or one with no
    entry in the table, as it is; '' for an unknown system."""
    return "" if not system or system == UNKNOWN_SYSTEM else LB_PLATFORMS.get(system, system)


def _entry_platform(page: str) -> str:
    """The platform a LaunchBox game page says the game is on (the first platform link under its heading), or '' when it can't be read."""
    link = _LB_PLATFORM_LINK.search(page, max(page.find("<h1"), 0))
    return urllib.parse.unquote(link[1]).replace("-", " ") if link else ""


def _on_other_console(want: str, page: str) -> bool:
    """True when the page is for the game on a console other than `want` (and `want` is one whose boxes differ). A page that doesn't say is not."""
    if want not in _LB_STRICT:
        return False
    have = _entry_platform(page)
    return bool(have) and _squash(have) != _squash(want)


# image types worth showing as a cover, best first: the front box, a rebuilt front box scan (when there is no plain one), then (for games with no box scan) a poster,
# and an advertisement flyer last. Several of one type are put in the person's region order (Settings > General > Cover art).
_LB_TYPES = (("box front", re.compile(r"box\s*-\s*front(?!\s*-\s*reconstructed)", re.IGNORECASE)),
             ("box front reconstructed", re.compile(r"box\s*-\s*front\s*-\s*reconstructed", re.IGNORECASE)),
             ("poster", re.compile(r"poster", re.IGNORECASE)), ("flyer", re.compile(r"flyer\s*-\s*front", re.IGNORECASE)))
# picture types that are NOT a cover but can sit beside one: fan-made art (even fan-made box fronts), a spine, back, 3D render, a flyer's back...
_LB_NOT_COVER = re.compile(r"fan\s*-?\s*art[^<>\"\n]*|box\s*-\s*(?!\s*front)\w+|(?:flyer|poster)\s*-\s*(?!\s*front)\w+|\b(?:cart(?:ridge)?|disc|manual|banner|clear\s*logo|screenshot|marquee|"
                           r"arcade|control\s*panel|background|icon|spine|3d)\b", re.IGNORECASE)
COVER_REGIONS = ("Europe", "North America", "Japan", "Asia")  # the regions the person can put in order
_REGION_WORDS = {"europe": "Europe", "pal": "Europe", "united kingdom": "Europe", "germany": "Europe", "france": "Europe", "spain": "Europe", "italy": "Europe",
                 "north america": "North America", "united states": "North America", "usa": "North America", "canada": "North America",
                 "japan": "Japan", "asia": "Asia", "korea": "Asia", "china": "Asia", "hong kong": "Asia", "taiwan": "Asia"}
_cover_regions: list[str] = list(COVER_REGIONS)


def set_cover_regions(order) -> None:
    """The person's order of preference for box art regions (each of COVER_REGIONS once; any left out follow, in the default order)."""
    got = [r for r in dict.fromkeys(order or ()) if r in COVER_REGIONS]
    _cover_regions[:] = got + [r for r in COVER_REGIONS if r not in got]


def cover_regions() -> list[str]:
    return list(_cover_regions)


def _region_rank(text: str) -> int:
    """Where the region named in a picture's label '(Europe)' stands in the person's order; World and unlabelled ones come after the
    chosen regions, then regions that are not on the list."""
    m = re.search(r"\(([^()]*)\)", text)
    region = _REGION_WORDS.get(m[1].strip().lower(), "") if m else ""
    order = _cover_regions
    if region in order:
        return order.index(region)
    return len(order) if (not m or m[1].strip().lower() in ("world", "")) else len(order) + 1


_STOP_WORDS = {"the", "of", "a", "an", "and", "for", "to"}


_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}  # 'Gothic II' = 'Gothic 2'


def _sig_words(text: str) -> set[str]:
    """The words that identify a title: lower-cased, apostrophes dropped ("Majora's" = "majoras"), roman numerals made
    arabic, small words ignored."""
    return {_ROMAN.get(w, w) for w in _TOKEN_SPLIT.split(re.sub(r"['\u2019]", "", text.lower())) if w and w not in _STOP_WORDS}


def _squash(text: str) -> str:
    return _TOKEN_SPLIT.sub("", re.sub(r"['\u2019]", "", text.lower()))


def _names_game(game: str, found: str) -> bool:
    """`found` (a search result's title) is this game: it has every word of the title, or, for a long enough title, the same
    letters run together ('Sim City 2000' is 'SimCity 2000')."""
    if _sig_words(game) <= _sig_words(found):
        return True
    a = _squash(game)
    return len(a) >= 8 and a in _squash(found)


def _lb_game_ids(page: str, game: str, platform: str) -> list[str]:
    """Search-result games worth trying, best first. A result must be this game (its address names every word of the
    title); among those the right console comes first, then the fewest extra words ('... Multiplayer' loses to the
    plain title). Results are never taken on position alone, which is how a different game's box got shown."""
    want = _sig_words(game)
    seen: dict[str, dict] = {}
    for m in _LB_LINK.finditer(page):
        info = seen.setdefault(m[1], {"slug": "", "plat": False, "pos": len(seen)})
        info["slug"] = info["slug"] or (m[2] or "")
        if platform.lower() in page[max(0, m.start() - 300):m.end() + 600].lower():
            info["plat"] = True
    ranked = []
    for gid, i in seen.items():
        words = _sig_words(i["slug"].replace("-", " ")) if i["slug"] else None
        if words is not None and not _names_game(game, i["slug"].replace("-", " ")):
            continue
        ranked.append((not i["plat"], len(words - want) if words is not None else 99, i["pos"], gid))
    return [g for *_k, g in sorted(ranked)]


def _lb_posters(page: str) -> list[str]:
    """Poster-like pictures on a LaunchBox page, best first (Poster, then Box - Front, then Flyer - Front). Each image
    is labelled by the nearest type name in the text around its address."""
    found: dict[str, tuple[int, int]] = {}
    for m in _LB_IMG.finditer(page):
        lo = max(0, m.start() - 400)
        blank = lambda t: re.sub(r"https?://[^\s\"'<>]+", lambda u: " " * len(u[0]), t)  # noqa: E731  (an address is not a label: 'launchbox-app' is not a box)
        around = blank(page[lo:m.end() + 400])
        start = page.rfind("<", 0, m.start())
        tag = blank(page[start:page.find(">", m.end()) + 1]) if start >= 0 else ""  # the picture's own alt text names its type and region
        rank = None
        if _LB_NOT_COVER.search(tag):
            continue  # its own label says fan art, a spine, a back...: never a cover
        rank = next((i for i, (_n, rx) in enumerate(_LB_TYPES) if rx.search(tag)), None)
        if rank is None:  # no type in the tag: the nearest type name in the text around it, unless that is a kind of picture that is not a cover
            hits = [(abs(lo + h.start() - m.start()), i, h.span()) for i, (_n, rx) in enumerate(_LB_TYPES) for h in rx.finditer(around)]
            nots = [(abs(lo + h.start() - m.start()), -1, h.span()) for h in _LB_NOT_COVER.finditer(around)]
            hits = [h for h in hits if not any(n[2][0] <= h[2][0] and h[2][1] <= n[2][1] for n in nots)]  # ('Fanart - Box - Front' is not a box front)
            best = min(hits + nots, default=None)
            rank = best[1] if best and best[1] >= 0 else None
        if rank is not None and m[0] not in found:
            found[m[0]] = (rank, _region_rank(tag))
    return [u for u, _r in sorted(found.items(), key=lambda kv: kv[1])]


_ARABIC_ROMAN = {"2": "II", "3": "III", "4": "IV", "5": "V", "6": "VI", "7": "VII", "8": "VIII", "9": "IX"}


def _title_fallbacks(game: str) -> list[str]:
    """Titles to search for, most specific first: the full title, then without the subtitle ('Gothic 2: Night of the Raven' and
    'Gothic 2 Night of the Raven' both give 'Gothic 2'). A poster for the base game beats no poster."""
    out = [game]
    head = re.split(r"\s*(?::|\s-\s|\u2013|\u2014)\s*", game, maxsplit=1)[0]
    out.append(head)
    words = head.split()
    for i, w in enumerate(words[:-1]):  # a number or roman numeral with words after it ends the base title
        if i and (w.isdigit() or w.upper() in _ARABIC_ROMAN.values()):
            out.append(" ".join(words[:i + 1]))
            break
    return [t for t in dict.fromkeys(out) if len(t) >= 3 and _sig_words(t)]


def _search_queries(title: str) -> list[str]:
    """What to type into a poster search for the title: as written, letters only, and with its numbers as roman numerals."""
    roman = " ".join(_ARABIC_ROMAN.get(w, w) for w in title.split())
    return list(dict.fromkeys([title, " ".join(_name_words(title.replace("'", ""))), roman]))


def _lb_posters_for(ids: list[str], platform: str = "") -> list[str]:
    """Pictures for the first of these entries that has any. With a `platform`, an entry whose page says it is on another console (see
    _LB_STRICT) is passed over, however well its title fits: its box is that console's."""
    for gid in ids[:5 if platform else 3]:
        pages: dict[str, str] = {}
        for url in (_LB_IMAGES + gid, _LB_DETAIL + gid):
            try:
                pages[url] = _get(url, timeout=15).decode("utf-8", "replace")
            except (urllib.error.URLError, OSError, ValueError):
                continue
        if platform and (detail := pages.get(_LB_DETAIL + gid)) is not None and _on_other_console(platform, detail):
            continue
        out: list[str] = []
        for url, page in pages.items():
            out += [u for u in _lb_posters(page) if u not in out]
            if url.startswith(_LB_DETAIL) and (m := _OG_IMG.search(page)):
                out.append(urllib.parse.urljoin(_LB_DETAIL, m[1]))
        if out:
            return out
    return []


PREFER_SGDB = False  # True: a SteamGridDB poster is looked for before LaunchBox's (slower, and its look); False: LaunchBox's from the local database shows at once and SteamGridDB's replaces it when it has one
_ID_MEMO: dict[tuple, str] = {}


def local_lb_id(rc: Recomp, platform: str | None = None) -> str:
    """The LaunchBox id of the game a project plays, from the catalog's own id or the local database ('' when neither knows it): the full
    title, then without its subtitle. No page is read. A game found only by its title is not taken on another of the consoles whose boxes
    differ (see _LB_STRICT). Remembered until the database is replaced."""
    if rc.launchbox_id:
        return rc.launchbox_id
    from . import lbdump  # noqa: PLC0415  (late: lbdump imports this module when it builds covers)
    if not lbdump.available():
        return ""
    platform = lb_platform(rc.system) if platform is None else platform
    memo = (lbdump.generation(), rc.game, platform)
    if memo in _ID_MEMO:
        return _ID_MEMO[memo]
    found = ""
    for title in _title_fallbacks(rc.game) or [rc.game]:
        gid = lbdump.best(title, platform)
        if gid and platform in _LB_STRICT:
            have = (lbdump.entry(gid) or {}).get("platform", "")
            if have and _squash(have) != _squash(platform):
                gid = ""
        if gid:
            found = gid
            break
    if len(_ID_MEMO) > 4096:
        _ID_MEMO.clear()
    _ID_MEMO[memo] = found
    return found


def _local_covers(rc: Recomp, platform: str) -> list[str]:
    """Box art from the local LaunchBox database (no page read at all); [] when it has none or does not know the game."""
    from . import lbdump  # noqa: PLC0415
    gid = local_lb_id(rc, platform)
    return (lbdump.covers(gid) or []) if gid else []


def launchbox_covers(rc: Recomp) -> list[str]:
    """Poster candidates for the game from the LaunchBox Games Database, best first, by scraping its public pages:
    search (title and console checked), then each likely game's images page, then its details page. Best effort: when
    the site's layout changes this finds nothing and the grid shows a plain placeholder instead."""
    platform = lb_platform(rc.system)
    if local := _local_covers(rc, platform):  # the local database lists its pictures: no page, no search
        return local
    if rc.launchbox_id:
        return _lb_posters_for([rc.launchbox_id])  # (an entry that was picked, or matched, is trusted)
    for title in _title_fallbacks(rc.game):
        for q in ([f"{title} {platform}"] if platform else []) + _search_queries(title):  # (the console in the words first: the entry on it comes up top)
            try:
                page = _get(_LB_SEARCH + urllib.parse.quote(q), timeout=15).decode("utf-8", "replace")
            except (urllib.error.URLError, OSError, ValueError):
                continue
            if ids := _lb_game_ids(page, title, platform):
                if out := _lb_posters_for(ids, platform):
                    return out
                break
    return []


_META_DESC = re.compile(r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]*content=["\']([^"\']*)["\']'
                        r'|<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:name|property)=["\'](?:og:)?description["\']', re.IGNORECASE)
_LB_OVERVIEW_END = ("Developers", "Publishers", "Platform", "Genre", "Alternate Names", "Wikipedia", "Video", "Advertisement", "Media")
OVERVIEW_TTL = 7 * 24 * 3600


def _lb_overview(page: str) -> str:
    """The Overview text on a LaunchBox game page, or ''. The page's description tag only holds the start of a long one, so the text
    under the Overview heading is read first (up to the next labelled block); the description tag is the fallback."""
    full = ""
    if m := re.search(r"<h[1-6][^>]*>\s*Overview\b.*?</h[1-6]>(.*)", page, re.IGNORECASE | re.DOTALL):
        section = m[1]
        if cut := re.search(r"(?i)>\s*(?:Developers?|Publishers?|Genres?|Alternate Names|Also Known As|Wikipedia)\s*:?\s*<", section):
            section = section[:max(0, section.rfind("<", 0, cut.start() + 1))]  # the facts table after the Overview (who made it, genre...) is not part of it
        body = re.sub(r"(?i)<li\b[^>]*>", "\n\u2022 ", section)
        body = re.sub(r"(?i)</?(?:p|br|li|ul|ol|div|section|h[1-6]|tr|td)\b[^>]*>", "\n", body)  # block tags end a line; inline ones don't
        body = html_lib.unescape(re.sub(r"<[^>]+>", "", body))
        kept: list[str] = []
        for ln in (x.strip() for x in body.splitlines()):
            if not ln or ln == "Edit":
                continue
            if ln.rstrip(":").strip() in _LB_OVERVIEW_END or re.match(r"(?i)(?:developers?|publishers?|genres?|alternate names|also known as)\b\s*:?\s*$", ln) \
                    or (len(ln) < 120 and re.match(r"(?:Developers|Publishers)\s+\S", ln)):
                break
            kept.append(re.sub(r"^[*\u2022-]\s+", "\u2022 ", ln))
        full = "\n\n".join(kept)
    short = ""
    if m := _META_DESC.search(page):
        short = html_lib.unescape(m[1] or m[2] or "").strip()
        short = re.sub(r"[ \t]*\*[ \t]+", "\n\n\u2022 ", short)  # the description tag runs bullets together as ' * item'
    text = max((full.strip(), short), key=len)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text if len(text) >= 20 else ""


def launchbox_overview(rc: Recomp, store: Store | None = None, force: bool = False) -> str:
    """The LaunchBox Games Database Overview of the game a project plays, or '' when it has none (an engine remake of a
    game nobody listed, say). Found the way covers are: the catalog's id, else a search checked for title and console.
    Cached for a week, a miss too."""
    from . import lbdump  # noqa: PLC0415
    key = f"lbov2:{rc.id}"
    if store and not force and (hit := store.cache_get(key, OVERVIEW_TTL)) is not None and not (not str(hit) and lbdump.available()):  # (an empty answer from before the local database is asked again: it is instant now)
        return str(hit)
    if (gid := local_lb_id(rc)) and (entry := lbdump.entry(gid)) and (local := (entry.get("overview") or "").strip()):  # the local database has it: no page
        if store:
            store.cache_put(key, local)
        return local

    def read(ids: list[str]) -> str:
        for gid in ids[:3]:
            try:
                page = _get(_LB_DETAIL + gid, timeout=15).decode("utf-8", "replace")
            except (urllib.error.URLError, OSError, ValueError):
                continue
            if text := _lb_overview(page):
                return text
        return ""
    text, reached = "", False
    if rc.launchbox_id:
        text = read([rc.launchbox_id])
    else:
        platform = LB_PLATFORMS.get(rc.system, rc.system if rc.system != UNKNOWN_SYSTEM else "")
        for title in _title_fallbacks(rc.game):
            for q in _search_queries(title):
                try:
                    page = _get(_LB_SEARCH + urllib.parse.quote(q), timeout=15).decode("utf-8", "replace")
                    reached = True
                except (urllib.error.URLError, OSError, ValueError):
                    continue
                if ids := _lb_game_ids(page, title, platform):
                    if text := read(ids):
                        break
                    break
            if text:
                break
    if store and (text or reached or rc.launchbox_id):  # a miss is only remembered when the site answered
        store.cache_put(key, text)
    return text or (str(store.cache_stale(key) or "") if store else "")


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a PNG, JPEG or GIF from its header, or None (WebP and anything odd)."""
    try:
        if data.startswith(b"\x89PNG"):
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data.startswith(b"GIF8"):
            return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        if data.startswith(b"\xff\xd8"):
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
                i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    except (IndexError, ValueError):
        pass
    return None


def is_portrait(data: bytes) -> bool:
    """Tall enough to be a poster. A picture whose shape can't be read is given the benefit of the doubt."""
    size = image_size(data)
    return size is None or size[1] >= size[0] * 1.15


SGDB_API = "https://www.steamgriddb.com/api/v2"
SGDB_DIMS = "600x900,342x482,660x930"  # SteamGridDB's portrait grid sizes: real posters, not banners or squares


class SgdbBusy(Exception):
    """SteamGridDB kept answering 'too many requests'. Not a miss: the game must not be remembered as having no poster."""


def _sgdb(path: str, key: str) -> list[dict]:
    for attempt in range(3):  # a 429 is waited out (as long as the server says, up to 5 s), not taken for "no poster"
        try:
            data = json.loads(_get(SGDB_API + path, key, "application/json", 15))
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            if attempt == 2:
                raise SgdbBusy from exc
            try:
                wait = float(exc.headers.get("Retry-After", "")) if exc.headers else 0.0
            except ValueError:
                wait = 0.0
            time.sleep(min(5.0, wait or 1.5 * (attempt + 1)))
    out = data.get("data") if isinstance(data, dict) else None
    return [d for d in out if isinstance(d, dict)] if isinstance(out, list) else []


def sgdb_test(key: str) -> str:
    """'' when the key works, else a sentence saying what is wrong."""
    try:
        _sgdb("/search/autocomplete/zelda", key)
        return ""
    except SgdbBusy:
        return "SteamGridDB is busy right now. Try again in a minute."
    except urllib.error.HTTPError as exc:
        return "SteamGridDB rejected the key." if exc.code in (401, 403) else f"SteamGridDB answered {exc.code}."
    except (urllib.error.URLError, OSError, ValueError):
        return "Couldn't reach SteamGridDB."


def sgdb_posters(rc: Recomp, key: str) -> list[str]:
    """600x900-style portrait posters for the game from SteamGridDB, best-scored first. The search result must be this game
    (every word of the title in its name); the plainest title wins. When the full title finds nothing, the title without its
    subtitle is tried ('Gothic 2'). Needs the person's own free API key."""
    for title in _title_fallbacks(rc.game):
        want = _sig_words(title)
        found: list[dict] = []
        for q in _search_queries(title):
            try:
                found = _sgdb("/search/autocomplete/" + urllib.parse.quote(q, safe=""), key)
            except (urllib.error.URLError, OSError, ValueError):
                continue
            found = [g for g in found if _names_game(title, str(g.get("name", "")))]
            if found:
                break
        found.sort(key=lambda g: (len(_sig_words(str(g.get("name", ""))) - want), not g.get("verified")))
        for g in found[:3]:
            try:
                grids = _sgdb(f"/grids/game/{int(g['id'])}?dimensions={SGDB_DIMS}&types=static&nsfw=false&humor=false", key)
            except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
                continue
            urls = [x["url"] for x in sorted(grids, key=lambda x: -(x.get("score") or 0)) if isinstance(x.get("url"), str)]
            if urls:
                return urls[:5]
    return []


def _src_file(rc: Recomp) -> Path:
    return art_dir() / f"{rc.id}.src"


def cover_source(rc: Recomp) -> str:
    """Where the cached poster came from ('steamgriddb', 'other', or 'steamgriddb-miss' = SteamGridDB had none)."""
    try:
        return _src_file(rc).read_text().strip()
    except OSError:
        return ""


def cover_settled(rc: Recomp, sgdb_key: str = "") -> bool:
    """True when the cached poster is as good as it will get: any poster with no SteamGridDB key, or one that came from
    SteamGridDB (or that SteamGridDB has been asked about and has nothing for). A cover the person picked is final, and so
    is the choice to have none: neither is ever looked up again."""
    source = cover_source(rc)
    if source == REMOVED_SRC:
        return True
    return cached_cover(rc) is not None and (not sgdb_key or source in ("steamgriddb", "steamgriddb-miss", CUSTOM_SRC))


def _store_cover(rc: Recomp, source: str, data: bytes) -> Path:
    """Keep `data` as the project's poster (`source` is noted beside it). The window reads this folder while it is being written (a cover is
    looked for every time its card is drawn), so the new picture is written whole under another name and swapped in, never seen
    half-written, and an older one in another format is cleared only after."""
    dest = art_dir() / f"{rc.id}{_ext_of(data)}"
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    invalidate_art_index()
    for f in art_dir().glob(f"{rc.id}.*"):
        if f != dest and f.suffix.lower() != ".src":  # (the .src note is rewritten just below)
            try:
                f.unlink(missing_ok=True)
            except OSError:  # (Windows: the window has that old picture open this moment; it goes next time)
                pass
    _src_file(rc).write_text(source)
    invalidate_art_index()
    return dest


def fetch_cover(rc: Recomp, token: str = "", retry: bool = False, sgdb_key: str = "", on_first: Callable[[Path], None] | None = None) -> Path | None:
    """The cached poster, or find and cache one. Tries, in order: SteamGridDB (with the person's key), LaunchBox's poster
    (else front box art), the catalog's own address, a file in the repo. A portrait picture always beats a landscape one.
    With a key and an older non-SteamGridDB poster cached, only SteamGridDB is tried, to upgrade it. Returns None when
    nothing worked (remembered for a week, so a missing poster doesn't cost a search every launch)."""
    old = cached_cover(rc)
    if old and cover_settled(rc, sgdb_key):
        return old
    if not old and not retry and cover_source(rc) == REMOVED_SRC:
        return None  # the person took the cover off on purpose: not searched for again
    miss = art_dir() / f"{rc.id}.none"
    if not old and not retry and miss.exists() and time.time() - miss.stat().st_mtime < ART_RETRY:
        try:
            if miss.read_text(encoding="utf-8").strip() == rc.game:  # looked for this title lately; a different title is worth a new search
                return None
        except OSError:
            return None
    if sgdb_key and not old and not PREFER_SGDB:  # LaunchBox's poster from the local database first: it is there at once (`on_first` hears of it), then SteamGridDB's, if it has one, replaces it
        for url in _local_covers(rc, lb_platform(rc.system))[:3]:
            if data := _image(url):
                first = _store_cover(rc, "other", data)
                if on_first is not None:
                    on_first(first)
                return fetch_cover(rc, token, retry, sgdb_key)
    sources: list[tuple[str, Callable[[], list[str]]]] = []
    if sgdb_key:
        sources.append(("steamgriddb", lambda: sgdb_posters(rc, sgdb_key)))
    if not old:
        sources.append(("launchbox", lambda: launchbox_covers(rc)))
        if rc.cover:
            sources.append(("other", lambda: [rc.cover]))
        if rc.cover_path:
            if not rc.host:  # (a path inside a GitHub repository)
                sources.append(("other", lambda: [f"https://raw.githubusercontent.com/{rc.repo}/HEAD/{rc.cover_path.lstrip('/')}"]))
    # No README picture or owner avatar as a last resort: those are banners and logos, and a plain placeholder looks tidier.
    spare: tuple[str, bytes] | None = None  # first picture that worked but is not portrait: used only if nothing portrait turns up
    chosen: tuple[str, bytes] | None = None
    for name, source in sources:
        try:
            urls = source()
        except SgdbBusy:
            raise  # rate-limited: say nothing was decided, so the game is asked about again later
        except Exception:  # a scraper must never take the page down
            continue
        for url in filter(None, urls):
            if not (data := _image(url)):
                continue
            if name == "launchbox" or is_portrait(data):  # (LaunchBox's list is already in order, box fronts first: boxes are wide on some consoles, tall on others, so shape never passes one over)
                chosen = ("other" if name == "launchbox" else name, data)
                break
            spare = spare or ("other" if name == "launchbox" else name, data)
        if chosen:
            break
    if old and not chosen:  # the upgrade found nothing: keep what we have and don't ask SteamGridDB again
        _src_file(rc).write_text("steamgriddb-miss")
        return old
    chosen = chosen or spare
    if chosen:
        return _store_cover(rc, chosen[0], chosen[1])
    miss.write_text(rc.game, encoding="utf-8")
    if sgdb_key:
        _src_file(rc).write_text("steamgriddb-miss")
    return None


# ---- a cover the person chooses ---------------------------------------------------------------------------------
CUSTOM_SRC = "custom"  # the cached poster was picked in the Add / Edit window (SteamGridDB search or a file of their own)
REMOVED_SRC = "removed"  # the person took the cover off: there is none, and none is looked for
POSTER_SIZE = (600, 900)  # SteamGridDB's standard poster, 2:3. The Add / Edit window's empty poster has this shape


def sgdb_games(term: str, key: str) -> list[dict]:
    """Games on SteamGridDB that match a search, as {"id", "name", "verified"}, best first. [] for a blank search.
    Raises SgdbBusy when SteamGridDB keeps saying 'too many requests', and urllib errors when it can't be reached."""
    term = (term or "").strip()
    if not term:
        return []
    found = _sgdb("/search/autocomplete/" + urllib.parse.quote(term, safe=""), key)
    return [{"id": int(g["id"]), "name": str(g.get("name") or ""), "verified": bool(g.get("verified"))}
            for g in found if isinstance(g.get("id"), int)][:12]


def sgdb_grids(game_id: int, key: str) -> list[dict]:
    """The portrait posters SteamGridDB has for one game, highest scored first: {"url", "thumb", "score", "author"}."""
    grids = _sgdb(f"/grids/game/{int(game_id)}?dimensions={SGDB_DIMS}&types=static&nsfw=false&humor=false", key)
    out = []
    for g in sorted(grids, key=lambda x: -(x.get("score") or 0)):
        url = g.get("url")
        if isinstance(url, str) and url.startswith("http"):
            thumb = g.get("thumb") if isinstance(g.get("thumb"), str) and str(g.get("thumb")).startswith("http") else url
            author = g.get("author") if isinstance(g.get("author"), dict) else {}
            out.append({"url": url, "thumb": thumb, "score": g.get("score") or 0, "author": str(author.get("name") or "")})
    return out


def fetch_image(url: str) -> bytes | None:
    """A picture from the web, if it is one this app can show and is not too big. None otherwise."""
    return _image(url)


def check_cover_bytes(data: bytes) -> bytes:
    """`data` when it is a picture the posters can use (PNG, JPEG, GIF or WebP, under the size limit); else a RecompError in
    plain words."""
    if not data.startswith(_IMG_MAGIC) or (data.startswith(b"RIFF") and data[8:12] != b"WEBP"):
        raise RecompError("That isn't a picture Distill can use. Pick a PNG, JPEG, WebP or GIF.")
    if len(data) > MAX_ART_BYTES:
        raise RecompError(f"That picture is too big ({len(data) / (1 << 20):.1f} MB). Pick one under {MAX_ART_BYTES >> 20} MB.")
    return data


def set_cover(rid: str, data: bytes, source: str = CUSTOM_SRC) -> Path:
    """Make `data` the poster of the project `rid`, replacing whatever was cached. The choice is final: neither the page nor a
    SteamGridDB key will swap it for another poster later."""
    check_cover_bytes(data)
    folder = art_dir()
    for f in folder.glob(f"{rid}.*"):
        f.unlink(missing_ok=True)
    invalidate_art_index()
    dest = folder / f"{rid}{_ext_of(data)}"
    try:
        dest.write_bytes(data)
        (folder / f"{rid}.src").write_text(source, encoding="utf-8")
    except OSError as exc:
        raise RecompError(f"Couldn't save the cover: {exc}") from exc
    finally:
        invalidate_art_index()
    return dest


def clear_cover(rid: str) -> None:
    """Take the poster of the project `rid` away, and leave a note that it is to stay away (no new search, no placeholder
    fetch), until a cover is chosen again."""
    folder = art_dir()
    for f in folder.glob(f"{rid}.*"):
        f.unlink(missing_ok=True)
    invalidate_art_index()
    try:
        (folder / f"{rid}.src").write_text(REMOVED_SRC, encoding="utf-8")
    except OSError as exc:
        raise RecompError(f"Couldn't remove the cover: {exc}") from exc


if __name__ == "__main__":  # python -m distill.recomps hash <file> ...
    if len(sys.argv) > 2 and sys.argv[1] == "hash":
        for arg in sys.argv[2:]:
            got = rom_hashes(Path(arg))
            print(f'{arg}\n  "sha1": ["{got[0]}"], "crc32": ["{got[1]}"]' if got else f"{arg}: unreadable")
    else:
        print(__doc__)
