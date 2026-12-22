"""More places to look for a game's pictures and facts, after LaunchBox and SteamGridDB have had their turn. No Qt.

Ported from RomShelf (see its LICENSE.txt: for use inside Distill only; the credit line stays). Each source can be switched off, and one
that needs a key is skipped without it.

    libretro   thumbnails.libretro.com: box art and in-game snaps by No-Intro / Redump name (folder listings kept a week). No key.
    gametdb    GameTDB: box art for Wii, GameCube, DS, 3DS, Switch and PlayStation 3, found by name in its title list. No key.
    igdb       IGDB: covers, screenshots, a description, trailers, for every console. A free Twitch client ID and secret.
    wikipedia  a description, and the page's picture when nothing else had a cover. No key.
    steam      screenshots, trailers and the price, for games that are also on Steam. Off until switched on.

    Query(title, system, region, stem)         what is being looked for
    cover_urls(q, state) / shot_urls(q, state)  (source, address) pairs, best first; lazily, so a later source is only asked when the
                                                earlier ones had nothing. `state.busy` says a site asked to be left alone (do not remember
                                                "nothing found" then).
    steam_extras(q) / info(q)                   trailers and price, and a description
    enabled(id) / set_enabled(id, on)           the switches (distill_artsources.json); sources() lists them for the Settings page

Every request goes through http(), which spaces requests to a site and, on HTTP 429 / 503, leaves that site alone for a while (Retry-After
is honoured) instead of failing the picture.
"""
from __future__ import annotations

import difflib
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from . import apikeys
from . import recomps as rc
from .layout import CONFIG_DIR

FILE = CONFIG_DIR / "distill_artsources.json"  # tests point this at their own file
LIBRETRO = "https://thumbnails.libretro.com"
GAMETDB_LIST = "https://www.gametdb.com/{db}tdb.txt?LANG=EN"
GAMETDB_ART = "https://art.gametdb.com/{db}/cover/{folder}/{id}{ext}"
STEAM_SEARCH = "https://store.steampowered.com/api/storesearch/"
STEAM_DETAILS = "https://store.steampowered.com/api/appdetails"
STEAM_COVER = "https://cdn.cloudflare.steamstatic.com/steam/apps/{id}/library_600x900.jpg"
TWITCH_TOKEN = "https://id.twitch.tv/oauth2/token"
IGDB_API = "https://api.igdb.com/v4"
IGDB_IMG = "https://images.igdb.com/igdb/image/upload/{size}/{id}.jpg"
WIKI_API = "https://en.wikipedia.org/w/api.php"
LIST_TTL = 7 * 86400
MAX_LIST = 24 << 20


# ---- the switches ----------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Source:
    id: str
    label: str
    blurb: str
    kinds: tuple[str, ...]  # 'cover', 'shot', 'info', 'video', 'price'
    key: str = ""  # the API key service it needs ('' = none)
    default: bool = True


SOURCES = (
    Source("libretro", "libretro thumbnails", "Box art and in-game pictures for retro consoles, matched by file name. No key.", ("cover", "shot")),
    Source("gametdb", "GameTDB", "Box art for Wii, GameCube, DS, 3DS, Switch and PlayStation 3 games. No key.", ("cover",)),
    Source("igdb", "IGDB", "Covers, screenshots, a description and trailers for every console. Needs a free Twitch client ID and secret "
                           "(Settings > API Keys).", ("cover", "shot", "info", "video"), key="igdb"),
    Source("wikipedia", "Wikipedia", "A description, and the page's picture when nothing else has a cover. No key.", ("cover", "info")),
    Source("steam", "Steam", "Screenshots, trailers and the price, for games that are also on Steam. Matched by exact name; off until you "
                             "turn it on.", ("shot", "video", "price"), default=False),
)
BY_ID = {s.id: s for s in SOURCES}
_FILE_LOCK = threading.Lock()


def _read() -> dict[str, bool]:
    try:
        raw = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, bool)} if isinstance(raw, dict) else {}


def keys_ready(source: Source) -> bool:
    """True when the source needs no key, or its key is saved (IGDB: both the client ID and the secret)."""
    if source.key == "igdb":
        return bool(apikeys.get("igdb_id") and apikeys.get("igdb_secret"))
    return True


def enabled(source_id: str) -> bool:
    """Is it switched on (by the player, else by its default) and, when it needs a key, is the key saved?"""
    s = BY_ID.get(source_id)
    if s is None:
        return False
    return _read().get(source_id, s.default) and keys_ready(s)


def switched_on(source_id: str) -> bool:
    """The switch alone, whatever the key says (for the Settings page's tick box)."""
    s = BY_ID.get(source_id)
    return bool(s) and _read().get(source_id, s.default)


def set_enabled(source_id: str, on: bool) -> None:
    if source_id not in BY_ID:
        return
    with _FILE_LOCK:
        data = _read()
        data[source_id] = bool(on)
        try:
            tmp = FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            tmp.replace(FILE)
        except OSError:
            pass  # a convenience: never interrupt the app for it


def sources() -> tuple[Source, ...]:
    return SOURCES


# ---- polite HTTP -----------------------------------------------------------------------------------------------------
class SiteBusy(OSError):
    """A site asked to be left alone for a while (HTTP 429 / 503). Not the same as 'nothing found'."""


_GAP = {"store.steampowered.com": 1.5, "api.steampowered.com": 1.5}
_DEFAULT_GAP = 0.15
_gate_lock = threading.Lock()
_last: dict[str, float] = {}
_paused: dict[str, float] = {}


def _wait_turn(host: str) -> None:
    with _gate_lock:
        now = time.time()
        if _paused.get(host, 0) > now:
            raise SiteBusy(f"{host} asked to be left alone for a while.")
        at = max(now, _last.get(host, 0) + _GAP.get(host, _DEFAULT_GAP))
        _last[host] = at
    if at > now:
        time.sleep(at - now)


def http(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 20, limit: int = 12 << 20) -> bytes:
    """The body of a page. SiteBusy when the site is busy (and it is not asked again for a while); other network errors as urllib raises them."""
    host = urllib.parse.urlparse(url).hostname or ""
    _wait_turn(host)
    req = urllib.request.Request(url, data=data, headers={"User-Agent": rc.USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(limit + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (429, 503):
            try:
                wait = min(300.0, max(10.0, float((exc.headers or {}).get("Retry-After", 60))))
            except (TypeError, ValueError):
                wait = 60.0
            with _gate_lock:
                _paused[host] = time.time() + wait
            raise SiteBusy(f"{host} is busy (HTTP {exc.code}).") from exc
        raise
    if len(body) > limit:
        raise ValueError("The answer was bigger than expected.")
    return body


def http_json(url: str, **kw):
    return json.loads(http(url, **kw).decode("utf-8", "replace"))


# ---- names -----------------------------------------------------------------------------------------------------------
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", s)
    s = re.sub(r"^(the|a|an)\s+", "", s)
    s = re.sub(r",\s*(the|a|an)\b", "", s)
    return re.sub(r"[^a-z0-9]", "", s)


def words(s: str) -> list[str]:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", s)
    s = re.sub(r"^(the|a|an)\s+", "", s)
    s = re.sub(r",\s*(the|a|an)\b", "", s)
    return re.findall(r"[a-z0-9]+", s.replace("'", ""))


def _numbers(s: str) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", s)]


def same_name(want: str, have: str, cutoff: float = 0.92) -> bool:
    """Nearly the same name. Numbers must match: 'Demo Disc 08' is not 'Demo Disc 18'."""
    a, b = norm(want), norm(have)
    if not a:
        return False
    return a == b or (_numbers(a) == _numbers(b) and difflib.SequenceMatcher(None, a, b).ratio() >= cutoff)


# ---- what each Distill console is called at each site -----------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Console:
    libretro: tuple[str, ...] = ()  # folders on thumbnails.libretro.com
    tdb: str = ""  # GameTDB database
    tdb_ext: str = ".jpg"
    igdb: tuple[int, ...] = ()  # IGDB platform ids
    wiki: str = ""  # words added to a Wikipedia search


CONSOLES: dict[str, Console] = {
    "NES": Console(("Nintendo - Nintendo Entertainment System",), igdb=(18,), wiki="NES"),
    "Famicom Disk System": Console(("Nintendo - Family Computer Disk System",), igdb=(51,), wiki="Famicom Disk System"),
    "SNES": Console(("Nintendo - Super Nintendo Entertainment System",), igdb=(19,), wiki="Super NES"),
    "Nintendo 64": Console(("Nintendo - Nintendo 64",), igdb=(4,), wiki="Nintendo 64"),
    "Game Boy": Console(("Nintendo - Game Boy",), igdb=(33,), wiki="Game Boy"),
    "Game Boy Color": Console(("Nintendo - Game Boy Color",), igdb=(22,), wiki="Game Boy Color"),
    "Game Boy Advance": Console(("Nintendo - Game Boy Advance",), igdb=(24,), wiki="Game Boy Advance"),
    "Nintendo DS": Console(("Nintendo - Nintendo DS",), "ds", ".jpg", (20,), "Nintendo DS"),
    "Nintendo 3DS": Console(("Nintendo - Nintendo 3DS",), "3ds", ".jpg", (37,), "Nintendo 3DS"),
    "GameCube": Console(("Nintendo - GameCube",), "wii", ".png", (21,), "GameCube"),
    "Wii": Console(("Nintendo - Wii",), "wii", ".png", (5,), "Wii"),
    "Switch": Console((), "switch", ".jpg", (130,), "Nintendo Switch"),
    "Switch 2": Console((), igdb=(508,), wiki="Nintendo Switch 2"),
    "Virtual Boy": Console(("Nintendo - Virtual Boy",), igdb=(87,), wiki="Virtual Boy"),
    "Master System": Console(("Sega - Master System - Mark III",), igdb=(64,), wiki="Master System"),
    "Mega Drive": Console(("Sega - Mega Drive - Genesis",), igdb=(29,), wiki="Sega Genesis"),
    "Sega CD": Console(("Sega - Mega-CD - Sega CD",), igdb=(78,), wiki="Sega CD"),
    "Game Gear": Console(("Sega - Game Gear",), igdb=(35,), wiki="Game Gear"),
    "Sega Saturn": Console(("Sega - Saturn",), igdb=(32,), wiki="Sega Saturn"),
    "Dreamcast": Console(("Sega - Dreamcast",), igdb=(23,), wiki="Dreamcast"),
    "PlayStation": Console(("Sony - PlayStation",), igdb=(7,), wiki="PlayStation"),
    "PlayStation 2": Console(("Sony - PlayStation 2",), igdb=(8,), wiki="PlayStation 2"),
    "PlayStation 3": Console(("Sony - PlayStation 3",), "ps3", ".jpg", (9,), "PlayStation 3"),
    "PSP": Console(("Sony - PlayStation Portable",), igdb=(38,), wiki="PlayStation Portable"),
    "PlayStation 4": Console(igdb=(48,), wiki="PlayStation 4"),
    "PlayStation 5": Console(igdb=(167,), wiki="PlayStation 5"),
    "Xbox": Console(("Microsoft - Xbox",), igdb=(11,), wiki="Xbox"),
    "Xbox 360": Console(("Microsoft - Xbox 360",), igdb=(12,), wiki="Xbox 360"),
    "PC Engine": Console(("NEC - PC Engine - TurboGrafx 16",), igdb=(86,), wiki="TurboGrafx-16"),
    "PC Engine CD": Console(("NEC - PC Engine CD - TurboGrafx-CD",), igdb=(150,), wiki="TurboGrafx-CD"),
    "Neo Geo Pocket": Console(("SNK - Neo Geo Pocket Color", "SNK - Neo Geo Pocket"), igdb=(119, 120), wiki="Neo Geo Pocket"),
    "WonderSwan": Console(("Bandai - WonderSwan Color", "Bandai - WonderSwan"), igdb=(57,), wiki="WonderSwan"),
    "Atari 2600": Console(("Atari - 2600",), igdb=(59,), wiki="Atari 2600"),
    "Atari 7800": Console(("Atari - 7800",), igdb=(60,), wiki="Atari 7800"),
    "Atari Lynx": Console(("Atari - Lynx",), igdb=(61,), wiki="Atari Lynx"),
    "3DO": Console(("The 3DO Company - 3DO",), igdb=(50,), wiki="3DO"),
}
_REGION_CODE = {"europe": "EU", "uk": "EU", "united kingdom": "EU", "germany": "EU", "france": "EU", "spain": "EU", "italy": "EU", "australia": "EU",
                "usa": "US", "united states": "US", "north america": "US", "canada": "US", "japan": "JP", "korea": "KR", "asia": "KR", "world": ""}
_COVER_CODE = {"Europe": "EU", "North America": "US", "Japan": "JP", "Asia": "KR"}


@dataclass(frozen=True, slots=True)
class Query:
    title: str
    system: str
    region: str = ""  # as the library shows it ('USA', 'Europe')
    stem: str = ""  # the file's own name without its extension: for a No-Intro / Redump named file it is the exact name libretro lists


@dataclass(slots=True)
class State:
    busy: bool = False  # a site asked to be left alone: 'nothing found' is not to be remembered
    tried: list[str] = field(default_factory=list)


def region_codes(q: Query) -> tuple[list[str], list[str]]:
    """(the game's own region as a code list, the player's order of preference). Codes: US, EU, JP, KR."""
    mine = [c for c in (_REGION_CODE.get(q.region.strip().lower(), ""),) if c]
    prefer = [_COVER_CODE[r] for r in rc.cover_regions() if r in _COVER_CODE]
    return mine, prefer


def _region_of_tags(name: str) -> list[str]:
    out: list[str] = []
    for tag in re.findall(r"\(([^)]*)\)", name):
        for part in re.split(r",\s*", tag):
            code = _REGION_CODE.get(part.strip().lower())
            if code and code not in out:
                out.append(code)
    return out


def cache_dir() -> Path:
    d = rc.root() / "art-sources"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _cached_text(path: Path) -> str | None:
    try:
        if time.time() - path.stat().st_mtime < LIST_TTL:
            return path.read_text(encoding="utf-8")
    except OSError:
        pass
    return None


# ---- libretro --------------------------------------------------------------------------------------------------------
_LIBRETRO_MEM: dict[tuple[str, str], tuple[list[str], dict[str, list[str]]]] = {}
_LIBRETRO_LOCK = threading.Lock()


def libretro_listing(folder: str, kind: str) -> tuple[list[str], dict[str, list[str]]]:
    """(names, name index) of a libretro folder ('Named_Boxarts', 'Named_Snaps'). Kept a week on disk. An empty answer (404, an outage) is never
    saved, so an outage does not blank a console's covers for a week."""
    key = (folder, kind)
    with _LIBRETRO_LOCK:
        if key in _LIBRETRO_MEM:
            return _LIBRETRO_MEM[key]
    path = cache_dir() / (re.sub(r"[^A-Za-z0-9]+", "_", f"libretro_{folder}_{kind}") + ".json")
    names: list[str] = []
    if (text := _cached_text(path)) is not None:
        try:
            raw = json.loads(text)
            names = [n for n in raw if isinstance(n, str)] if isinstance(raw, list) else []
        except ValueError:
            names = []
    if not names:
        try:
            page = http(f"{LIBRETRO}/{urllib.parse.quote(folder)}/{kind}/", timeout=60, limit=MAX_LIST).decode("utf-8", "replace")
        except urllib.error.HTTPError:
            page = ""  # (a console with no folder: nothing is remembered)
        names = [urllib.parse.unquote(h)[:-4] for h in re.findall(r'href="([^"?/]+\.png)"', page)]
        if names:
            try:
                _write(path, json.dumps(names))
            except OSError:
                pass
    index: dict[str, list[str]] = {}
    for n in names:
        # libretro writes &*/:`<>?\| as "_", so "_" may have been "&" or ":".
        for k in {norm(n.replace("_", " ")), norm(n.replace("_", " and "))}:
            index.setdefault(k, []).append(n)
    if names:
        with _LIBRETRO_LOCK:
            _LIBRETRO_MEM[key] = (names, index)
    return names, index


def libretro_forget() -> None:
    with _LIBRETRO_LOCK:
        _LIBRETRO_MEM.clear()


def _libretro_name(stem: str) -> str:
    return re.sub(r'[&*/:`<>?\\|"]', "_", stem)


def libretro_find(folder: str, kind: str, q: Query) -> str | None:
    """The address of the picture for a game, or None. The file's own name first (exact), then the title matched by name, the game's region
    and the player's region order deciding between versions; betas, protos and demos last."""
    names, index = libretro_listing(folder, kind)
    if not names:
        return None
    where = lambda n: f"{LIBRETRO}/{urllib.parse.quote(folder)}/{kind}/{urllib.parse.quote(n)}.png"  # noqa: E731
    if q.stem and (own := _libretro_name(q.stem)) in set(names):
        return where(own)
    key = norm(q.title)
    cands = index.get(key)
    if not cands:
        close = difflib.get_close_matches(key, index.keys(), n=1, cutoff=0.9)
        if not close:  # "Halo 3" vs "Halo 3 - Limited Edition": a subtitle on one side only
            head = norm(q.title.split(" - ")[0])
            close = [head] if head and head != key and head in index else []
        if not close or (_numbers(close[0]) != _numbers(key) and close[0] != key):
            return None
        cands = index[close[0]]
    mine, prefer = region_codes(q)

    def score(n: str) -> float:
        tags = re.findall(r"\(([^)]*)\)", n)
        r = _region_of_tags(n)
        s = 10 if set(r) & set(mine) else 0
        s += sum(5 - i for i, code in enumerate(prefer) if code in r)
        if any(t.lower().startswith(("beta", "proto", "demo", "sample", "kiosk")) for t in tags):
            s -= 20
        return s - len(n) / 1000

    return where(max(cands, key=score))


# ---- GameTDB ---------------------------------------------------------------------------------------------------------
_TDB_FOLDER = {"US": "US", "EU": "EN", "JP": "JA", "KR": "KO"}
_TDB_MEM: dict[str, dict[str, list[str]]] = {}
_TDB_TITLES: dict[str, dict[str, str]] = {}  # database -> {game id: title}
_TDB_LOCK = threading.Lock()


def _tdb_region(db: str, gid: str) -> str:
    """Region from a game ID: RMCP01 (Wii, P = Europe), BLES00123 (PS3, E = Europe)."""
    gid = gid.upper()
    if db == "ps3":
        return {"U": "US", "E": "EU", "J": "JP", "K": "KR"}.get(gid[2:3], "")
    if db == "switch" or len(gid) < 4:
        return ""
    c = gid[3]
    return "US" if c == "E" else "JP" if c == "J" else "KR" if c == "K" else "EU" if c in "PDFSIUXYZVL" else ""


def gametdb_index(db: str) -> dict[str, list[str]]:
    with _TDB_LOCK:
        if db in _TDB_MEM:
            return _TDB_MEM[db]
    path = cache_dir() / f"gametdb_{db}.txt"
    text = _cached_text(path)
    if text is None:
        try:
            text = http(GAMETDB_LIST.format(db=db), timeout=60, limit=MAX_LIST).decode("utf-8", "replace")
            _write(path, text)
        except SiteBusy:
            raise
        except (OSError, ValueError):
            try:
                text = path.read_text(encoding="utf-8")  # an old list beats none
            except OSError:
                return {}
    idx: dict[str, list[str]] = {}
    titles: dict[str, str] = {}
    for line in text.splitlines()[1:]:
        gid, sep, title = line.partition(" = ")
        if sep and gid.strip() and title.strip():
            idx.setdefault(norm(title), []).append(gid.strip())
            titles[gid.strip().upper()] = title.strip()
    with _TDB_LOCK:
        _TDB_MEM[db] = idx
        _TDB_TITLES[db] = titles
    return idx


def gametdb_title(system: str, code: str) -> str:
    """GameTDB's title for a game id read from a disc or cart header ('GM8E01' -> 'Metroid Prime'), or ''. Fetches the list the first time."""
    c = CONSOLES.get(system)
    if not c or not c.tdb or not code:
        return ""
    gametdb_index(c.tdb)
    with _TDB_LOCK:
        return _TDB_TITLES.get(c.tdb, {}).get(code.upper(), "")


def gametdb_forget() -> None:
    with _TDB_LOCK:
        _TDB_MEM.clear()
        _TDB_TITLES.clear()


def gametdb_urls(q: Query) -> list[str]:
    """Cover addresses to try in order (some IDs have no cover in some regions)."""
    c = CONSOLES.get(q.system)
    if not c or not c.tdb:
        return []
    idx = gametdb_index(c.tdb)
    key = norm(q.title)
    ids = idx.get(key)
    if not ids:
        close = difflib.get_close_matches(key, idx.keys(), n=1, cutoff=0.92)
        if not close or _numbers(close[0]) != _numbers(key):
            return []
        ids = idx[close[0]]
    mine, prefer = region_codes(q)

    def score(gid: str) -> int:
        r = _tdb_region(c.tdb, gid)
        return (10 if r in mine else 0) + sum(5 - i for i, code in enumerate(prefer) if r == code)

    urls: list[str] = []
    for gid in sorted(ids, key=score, reverse=True)[:3]:
        r = _tdb_region(c.tdb, gid)
        folders = ([_TDB_FOLDER[r]] if r in _TDB_FOLDER else []) + [_TDB_FOLDER[p] for p in prefer if p in _TDB_FOLDER]
        for folder in list(dict.fromkeys(folders + ["US", "EN", "JA"]))[:3]:
            urls.append(GAMETDB_ART.format(db=c.tdb, folder=folder, id=urllib.parse.quote(gid), ext=c.tdb_ext))
    return urls[:6]


# ---- IGDB ------------------------------------------------------------------------------------------------------------
_igdb_lock = threading.Lock()
_igdb_token: tuple[str, str, str, float] = ("", "", "", 0.0)  # (client id, secret, token, expires at)


def _igdb_auth(renew: bool = False) -> tuple[str, str]:
    cid, secret = apikeys.get("igdb_id"), apikeys.get("igdb_secret")
    global _igdb_token
    with _igdb_lock:
        if not renew and _igdb_token[:2] == (cid, secret) and _igdb_token[2] and time.time() < _igdb_token[3] - 3600:
            return cid, _igdb_token[2]
        body = urllib.parse.urlencode({"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"}).encode()
        try:
            j = json.loads(http(TWITCH_TOKEN, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}))
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 401, 403):
                raise ValueError("IGDB: Twitch refused that client ID and secret. Check them at dev.twitch.tv/console.") from None
            raise
        _igdb_token = (cid, secret, str(j["access_token"]), time.time() + int(j.get("expires_in") or 3600))
        return cid, _igdb_token[2]


def igdb_check() -> None:
    """Get a token now (for the Test button): a typo is reported straight away."""
    _igdb_auth(renew=True)


def _igdb_query(endpoint: str, body: str):
    for renew in (False, True):
        cid, token = _igdb_auth(renew)
        try:
            return json.loads(http(f"{IGDB_API}/{endpoint}", data=body.encode("utf-8"),
                                   headers={"Client-ID": cid, "Authorization": "Bearer " + token, "Accept": "application/json"}))
        except urllib.error.HTTPError as exc:
            if exc.code != 401 or renew:
                raise
    return []


@dataclass(slots=True)
class Facts:
    cover: str = ""
    shots: list[str] = field(default_factory=list)
    videos: list[str] = field(default_factory=list)  # YouTube watch addresses
    summary: str = ""
    year: str = ""
    developer: str = ""
    publisher: str = ""
    genres: str = ""
    page: str = ""  # where the facts came from, for a link


_IGDB_MEM: dict[tuple[str, str], Facts | None] = {}


def igdb_find(q: Query) -> Facts | None:
    key = (q.title, q.system)
    if key in _IGDB_MEM:
        return _IGDB_MEM[key]
    c = CONSOLES.get(q.system)
    safe = q.title.replace("\\", " ").replace('"', " ")
    fields = ("fields name,alternative_names.name,cover.image_id,summary,screenshots.image_id,videos.video_id,first_release_date,genres.name,"
              "involved_companies.company.name,involved_companies.developer,involved_companies.publisher;")
    where = f"where platforms = ({','.join(map(str, c.igdb))}); " if c and c.igdb else ""
    hits = _igdb_query("games", f'search "{safe}"; {fields} {where}limit 10;')
    names = lambda h: [h.get("name", "")] + [a.get("name", "") for a in h.get("alternative_names") or [] if isinstance(a, dict)]  # noqa: E731
    hits = [h for h in hits if isinstance(h, dict)] if isinstance(hits, list) else []
    pick = next((h for h in hits if any(norm(n) == norm(q.title) for n in names(h))), None) or next(
        (h for h in hits if same_name(q.title, h.get("name", ""))), None)
    out: Facts | None = None
    if pick:
        cover = (pick.get("cover") or {}).get("image_id") if isinstance(pick.get("cover"), dict) else None
        ok = lambda s, rx: isinstance(s, str) and re.fullmatch(rx, s)  # noqa: E731
        shots = [s.get("image_id") for s in pick.get("screenshots") or [] if isinstance(s, dict) and ok(s.get("image_id"), r"[A-Za-z0-9_]{1,40}")]
        vids = [v.get("video_id") for v in pick.get("videos") or [] if isinstance(v, dict) and ok(v.get("video_id"), r"[A-Za-z0-9_-]{6,20}")]
        devs: list[str] = []
        pubs: list[str] = []
        for ic in pick.get("involved_companies") or []:
            comp = ic.get("company") if isinstance(ic, dict) else None
            name = " ".join(comp["name"].split())[:120] if isinstance(comp, dict) and isinstance(comp.get("name"), str) else ""
            if name and ic.get("developer") and name not in devs:
                devs.append(name)
            if name and ic.get("publisher") and name not in pubs:
                pubs.append(name)
        year = ""
        ts = pick.get("first_release_date")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool) and -3_000_000_000 <= ts <= 4_000_000_000:
            y = time.gmtime(ts).tm_year
            year = str(y) if 1950 <= y <= 2100 else ""
        genres = [" ".join(g["name"].split())[:80] for g in pick.get("genres") or [] if isinstance(g, dict) and isinstance(g.get("name"), str)]
        out = Facts(IGDB_IMG.format(size="t_cover_big_2x", id=cover) if ok(cover, r"[A-Za-z0-9_]{1,40}") else "",
                    [IGDB_IMG.format(size="t_screenshot_big", id=s) for s in shots[:16]], [f"https://www.youtube.com/watch?v={v}" for v in vids[:6]],
                    (pick.get("summary") or "").strip() if isinstance(pick.get("summary"), str) else "", year, ", ".join(devs[:4]),
                    ", ".join(pubs[:4]), ", ".join(dict.fromkeys(genres)))
    _IGDB_MEM[key] = out
    return out


# ---- Steam (screenshots, trailers, the price) --------------------------------------------------------------------------
_STEAM_HOST = re.compile(r"(?:[a-z0-9-]+\.)+(?:steamstatic\.com|akamaihd\.net)")
_STEAM_EXTRAS = {"demo", "soundtrack", "ost", "pack", "dlc", "upgrade", "artbook", "prologue", "playtest", "bundle", "season", "expansion"}
_STEAM_MEM: dict[str, int | None] = {}


def steam_image(u) -> str | None:
    """u when it is an https address on Steam's own picture hosts (the query string dropped), else None."""
    if not isinstance(u, str) or len(u) > 600:
        return None
    try:
        p = urllib.parse.urlsplit(u)
        host, port = (p.hostname or ""), p.port
    except ValueError:
        return None
    if p.scheme != "https" or port is not None or p.username or p.password or not _STEAM_HOST.fullmatch(host):
        return None
    bare = u.split("?")[0]
    return bare if re.fullmatch(r"[A-Za-z0-9/._~%:-]+", bare) else None


def steam_app(title: str) -> int | None:
    """The Steam app whose name is exactly this one (a demo, soundtrack or DLC is not it), or None."""
    if title in _STEAM_MEM:
        return _STEAM_MEM[title]
    ans = http_json(f"{STEAM_SEARCH}?{urllib.parse.urlencode({'term': ' '.join(title.split())[:200], 'l': 'english', 'cc': 'US'})}")
    items = ans.get("items") if isinstance(ans, dict) else None
    if not isinstance(items, list):
        raise ValueError("Steam's search gave no list.")
    apps = [i for i in items if isinstance(i, dict) and i.get("type") == "app" and isinstance(i.get("name"), str) and isinstance(i.get("id"), int)]
    mine = set(words(title))
    exact = [i for i in apps if norm(i["name"]) == norm(title)] if norm(title) else []
    exact.sort(key=lambda i: words(i["name"]) != words(title))
    pick = exact[0] if exact else next((i for i in apps if same_name(title, i["name"]) and not (set(words(i["name"])) - mine) & _STEAM_EXTRAS), None)
    found = int(pick["id"]) if pick and pick["id"] > 0 else None
    _STEAM_MEM[title] = found
    return found


@dataclass(slots=True)
class Extras:
    shots: list[str] = field(default_factory=list)
    videos: list[str] = field(default_factory=list)  # direct video addresses
    price: str = ""  # 'US$9.99', 'Free', or ''
    page: str = ""  # the store page


def steam_extras(q: Query) -> Extras | None:
    appid = steam_app(q.title)
    if not appid:
        return None
    ans = http_json(f"{STEAM_DETAILS}?{urllib.parse.urlencode({'appids': appid, 'cc': 'us', 'l': 'english'})}")
    entry = ans.get(str(appid)) if isinstance(ans, dict) else None
    data = entry.get("data") if isinstance(entry, dict) and entry.get("success") else None
    if not isinstance(data, dict):
        return None
    shots = [u for s in data.get("screenshots") or [] if isinstance(s, dict) and (u := steam_image(s.get("path_full")))]
    vids: list[str] = []
    for m in data.get("movies") or []:
        mp4 = m.get("mp4") if isinstance(m, dict) else None
        if isinstance(mp4, dict) and (u := steam_image(mp4.get("max") or mp4.get("480"))):
            vids.append(u)
    price = ""
    if data.get("is_free") is True:
        price = "Free"
    elif isinstance(data.get("price_overview"), dict) and isinstance(data["price_overview"].get("final_formatted"), str):
        price = " ".join(data["price_overview"]["final_formatted"].split())[:20]
    return Extras(shots[:12], vids[:4], price, f"https://store.steampowered.com/app/{appid}")


# ---- Wikipedia -------------------------------------------------------------------------------------------------------
_WIKI_PROPS = dict(action="query", format="json", prop="pageimages|extracts|info", piprop="thumbnail", pithumbsize="500", pilicense="any",
                   exintro="1", explaintext="1", exsentences="5", exlimit="max", inprop="url", redirects="1")


def _wiki_page_result(pg: dict) -> tuple[str, str, str]:
    extract = (pg.get("extract") or "").strip()
    img = (pg.get("thumbnail") or {}).get("source") if isinstance(pg.get("thumbnail"), dict) else None
    if not isinstance(img, str) or img.lower().split("?")[0].endswith(".svg") or not img.startswith("https://upload.wikimedia.org/"):
        img = ""
    return extract, img, str(pg.get("fullurl") or "")


def _is_game_page(pg: dict) -> bool:
    if "missing" in pg or "invalid" in pg:
        return False
    extract = (pg.get("extract") or "")[:400].lower()
    head, title = extract[:160], str(pg.get("title", "")).lower()
    if "series)" in title or "franchise)" in title:
        return False
    if re.search(r"\b(game|media)\s+(series|franchise)\b|\bis an? (\w+ ){0,3}(series|franchise)\b", head):
        return False
    return "may refer to" not in extract and "game" in extract and "upcoming" not in head


def wikipedia(q: Query) -> tuple[str, str, str]:
    """(description, picture address, page address) of the game's article, or three empty strings. Exact page names first ('X (video game)'
    so a franchise page loses), then a search whose hit has the same name."""
    title = q.title.strip()
    wiki_title = title.replace(" - ", ": ")
    names = [f"{wiki_title} (video game)", wiki_title] + ([title] if wiki_title != title else [])
    data = http_json(WIKI_API + "?" + urllib.parse.urlencode(dict(_WIKI_PROPS, titles="|".join(names)))).get("query") or {}
    hop = {x["from"]: x["to"] for x in (data.get("normalized") or []) + (data.get("redirects") or []) if isinstance(x, dict)}
    by_title = {pg.get("title"): pg for pg in (data.get("pages") or {}).values() if isinstance(pg, dict)}
    for n in names:
        for _ in range(3):
            n = hop.get(n, n)
        if (pg := by_title.get(n)) and _is_game_page(pg):
            return _wiki_page_result(pg)
    c = CONSOLES.get(q.system)
    query = f"{title} {c.wiki if c else ''} video game".strip()
    data = http_json(WIKI_API + "?" + urllib.parse.urlencode(dict(_WIKI_PROPS, generator="search", gsrsearch=query, gsrlimit="5"))).get("query") or {}
    want = norm(title)
    for pg in sorted((data.get("pages") or {}).values(), key=lambda p: p.get("index", 99)):
        pt = re.sub(r"\s*\((?:[^)]*video game[^)]*|\d{4})\)$", "", str(pg.get("title", "")))
        if want and norm(pt) != want and difflib.SequenceMatcher(None, want, norm(pt)).ratio() < 0.92:
            continue
        if want and _numbers(norm(pt)) != _numbers(want):
            continue
        if _is_game_page(pg):
            return _wiki_page_result(pg)
    return "", "", ""


# ---- what the rest of Distill asks ---------------------------------------------------------------------------------------
def _safely(state: State | None, source_id: str, fn: Callable[[], list]) -> list:
    """fn()'s list, or [] when the source is off, lacks a key, is busy (state.busy) or fails: a source never takes the page down."""
    if not enabled(source_id):
        return []
    if state is not None:
        state.tried.append(source_id)
    try:
        return fn()
    except SiteBusy:
        if state is not None:
            state.busy = True
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return []


def _igdb_cover(q: Query) -> list:
    f = igdb_find(q)
    return [("igdb", f.cover)] if f and f.cover else []


def _igdb_shots(q: Query) -> list:
    f = igdb_find(q)
    return [("igdb", u) for u in f.shots] if f else []


def _steam_shots(q: Query) -> list:
    e = steam_extras(q)
    return [("steam", u) for u in e.shots] if e else []


def _wiki_cover(q: Query) -> list:
    img = wikipedia(q)[1]
    return [("wikipedia", img)] if img else []


def cover_urls(q: Query, state: State | None = None, only: list[str] | None = None) -> Iterator[tuple[str, str]]:
    """(source, address) of box art to try, best first: libretro, GameTDB, IGDB, then Wikipedia's picture. Lazy: the next source is only asked
    when the caller has not been satisfied by the one before."""
    c = CONSOLES.get(q.system)
    if c is None:
        return

    def libretro() -> list:
        out = []
        for folder in c.libretro:
            if url := libretro_find(folder, "Named_Boxarts", q):
                out.append(("libretro", url))
        return out

    fns = {"libretro": libretro, "gametdb": lambda: [("gametdb", u) for u in gametdb_urls(q)],
           "igdb": lambda: _igdb_cover(q), "wikipedia": lambda: _wiki_cover(q)}
    from . import fetchprefs  # noqa: PLC0415
    order = fetchprefs.order() or list(fns)
    for source_id, fn in ((s, fns[s]) for s in (order if only is None else only) if s in fns):
        yield from _safely(state, source_id, fn)


def shot_urls(q: Query, state: State | None = None, limit: int = 8, only: list[str] | None = None) -> Iterator[tuple[str, str]]:
    """(source, address) of in-game pictures: libretro's snap, then IGDB's screenshots, then Steam's (when switched on)."""
    c = CONSOLES.get(q.system)
    n = 0

    def libretro() -> list:
        return [("libretro", u) for folder in (c.libretro if c else ()) for u in (libretro_find(folder, "Named_Snaps", q),) if u]

    fns = {"libretro": libretro, "igdb": lambda: _igdb_shots(q), "steam": lambda: _steam_shots(q)}
    from . import fetchprefs  # noqa: PLC0415 - fetchprefs imports this module
    order = fetchprefs.order() or list(fns)
    for source_id, fn in ((s, fns[s]) for s in (order if only is None else only) if s in fns):
        for item in _safely(state, source_id, fn):
            yield item
            n += 1
            if n >= limit:
                return


def info(q: Query, state: State | None = None) -> Facts | None:
    """A description and the facts IGDB has (else Wikipedia's description). None when nothing was found."""
    facts = None
    for f in _safely(state, "igdb", lambda: [x] if (x := igdb_find(q)) and (x.summary or x.developer or x.year) else []):
        facts = f
    if facts is None or not facts.summary:
        for text, _img, page in _safely(state, "wikipedia", lambda: [t] if (t := wikipedia(q))[0] else []):
            facts = facts or Facts()
            facts.summary, facts.page = text, page
    return facts


def trailers(q: Query, state: State | None = None) -> list[str]:
    """Trailer addresses: IGDB's YouTube ones, then Steam's own videos."""
    out: list[str] = []
    for f in _safely(state, "igdb", lambda: [x] if (x := igdb_find(q)) else []):
        out += f.videos
    for e in _safely(state, "steam", lambda: [x] if (x := steam_extras(q)) else []):
        out += e.videos
    return list(dict.fromkeys(out))


def price(q: Query, state: State | None = None) -> tuple[str, str]:
    """(price, store page) from Steam when switched on, else ('', '')."""
    for e in _safely(state, "steam", lambda: [x] if (x := steam_extras(q)) and x.price else []):
        return e.price, e.page
    return "", ""


def reset() -> None:
    """Forget everything remembered in memory (tests, and a changed key)."""
    libretro_forget()
    gametdb_forget()
    _IGDB_MEM.clear()
    _STEAM_MEM.clear()
    _paused.clear()
    _last.clear()
    global _igdb_token
    _igdb_token = ("", "", "", 0.0)


__all__ = ["Source", "SOURCES", "Query", "State", "Facts", "Extras", "SiteBusy", "enabled", "switched_on", "set_enabled", "sources", "cover_urls",
           "shot_urls", "info", "trailers", "price", "reset", "norm", "same_name"]
