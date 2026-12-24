"""The LaunchBox Games Database as a file on disk (Metadata.zip), so matching, details and picture lists need no web page.

LaunchBox publishes the whole database as one zip (Metadata.xml inside). `update` downloads it, reads the XML in one pass without holding
it in memory, and builds a small SQLite index (lb_meta.db): every game with its platform, year, developer, publisher, genres and overview,
every alternate name, and every picture (file name and type). `search`, `read`, `details` and `images` then answer from that index.
Everything here is optional: with no index (never downloaded, or switched off) they return None / empty and the callers use the web pages
as before. No Qt. The download and the zip are swappable for a local file, so it is all tested without a network.
"""
from __future__ import annotations
import json

import contextlib
import os
import re
import sqlite3
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree as ET

from .layout import CACHE_DIR

URL = "https://gamesdb.launchbox-app.com/Metadata.zip"
IMAGE_BASE = "https://images.launchbox-app.com/"
DB_FILE = CACHE_DIR / "lb_meta.db"
ZIP_FILE = CACHE_DIR / "lb_Metadata.zip"
STALE_AFTER = 14 * 86400  # the dump is refreshed about every two weeks
ENABLED = True  # tests that mean to use the web pages switch it off
SCHEMA = 1
_UA = {"User-Agent": "Distill"}

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_conn_path: str = ""


def _norm(text: str) -> str:
    from .lbmatch import norm_title  # (late: lbmatch imports this module)
    return norm_title(text)


# ---- building the index ----------------------------------------------------------------------------------------------------
_SQL = """
CREATE TABLE ratings (id TEXT PRIMARY KEY, stars REAL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE games (id TEXT PRIMARY KEY, name TEXT, norm TEXT, platform TEXT, year TEXT, developer TEXT, publisher TEXT, genres TEXT,
                    overview TEXT, released TEXT);
CREATE TABLE alt (id TEXT, norm TEXT);
CREATE TABLE images (id TEXT, file TEXT, type TEXT, region TEXT);
"""
_INDEXES = """
CREATE INDEX games_norm ON games(norm);
CREATE INDEX alt_norm ON alt(norm);
CREATE INDEX alt_id ON alt(id);
CREATE INDEX images_id ON images(id);
"""
_YEAR = re.compile(r"\b(\d{4})\b")


def _text(el: ET.Element, tag: str) -> str:
    child = el.find(tag)
    return (child.text or "").strip() if child is not None else ""


def build(xml, dest: Path, progress: Callable[[int], None] | None = None) -> int:
    """Read Metadata.xml (a file object) into a new index at `dest`; returns the number of games. The file is written beside `dest` and
    moved into place when done, so a half-built index never replaces a good one."""
    part = dest.with_name(dest.name + ".part")
    with contextlib.suppress(OSError):
        part.unlink()
    db = sqlite3.connect(str(part))
    games = 0
    notes: dict[str, dict] = {}
    try:
        db.executescript(_SQL)
        root = None
        for event, el in ET.iterparse(xml, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = el
                continue
            tag = el.tag
            if tag == "Game":
                gid, name = _text(el, "DatabaseID"), _text(el, "Name")
                if gid and name:
                    released = _text(el, "ReleaseDate")
                    year = m[1] if (m := _YEAR.search(released)) else _text(el, "ReleaseYear")
                    db.execute("INSERT OR REPLACE INTO games VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (gid, name, _norm(name), _text(el, "Platform"), year, _text(el, "Developer"), _text(el, "Publisher"),
                                ", ".join(g.strip() for g in _text(el, "Genres").split(";") if g.strip()), _text(el, "Overview"), released[:10]))
                    games += 1
                    with contextlib.suppress(ValueError):
                        db.execute("INSERT OR REPLACE INTO ratings VALUES (?,?)", (gid, float(_text(el, "CommunityRating"))))
                    if progress and games % 5000 == 0:
                        progress(games)
            elif tag == "GameAlternateName":
                gid, alt = _text(el, "DatabaseID"), _text(el, "AlternateName")
                if gid and alt:
                    db.execute("INSERT INTO alt VALUES (?,?)", (gid, _norm(alt)))
            elif tag == "GameImage":
                gid, file = _text(el, "DatabaseID"), _text(el, "FileName")
                if gid and file:
                    db.execute("INSERT INTO images VALUES (?,?,?,?)", (gid, file, _text(el, "Type"), _text(el, "Region")))
            elif tag == "Platform" and el.find("Name") is not None:  # (a Game also has a <Platform>, which is only text)
                notes[_text(el, "Name").casefold()] = {"notes": _text(el, "Notes"), "released": _text(el, "ReleaseDate")[:10],
                                                     **{key: _text(el, tag) for key, tag in _PLATFORM_FIELDS.items()}}
            else:
                continue
            el.clear()  # (the XML is large: nothing is kept once it is in the index)
            root.clear()  # (a finished element is a direct child of the root: it is let go of too)
        if games == 0:
            raise ValueError("Metadata.xml holds no games")
        db.executescript(_INDEXES)
        db.execute("INSERT INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
        db.execute("INSERT INTO meta VALUES ('built', ?)", (str(time.time()),))
        db.execute("INSERT INTO meta VALUES ('games', ?)", (str(games),))
        db.commit()
    except BaseException:
        db.close()
        with contextlib.suppress(OSError):
            part.unlink()
        raise
    db.close()
    close()  # the old index is let go of before it is replaced (Windows will not replace a file that is open)
    os.replace(part, dest)
    dest.with_name("lb_platforms.json").write_text(json.dumps(notes), encoding="utf-8")
    return games


_PLATFORM_FIELDS = {"developer": "Developer", "manufacturer": "Manufacturer", "cpu": "Cpu", "memory": "Memory", "graphics": "Graphics",
                    "sound": "Sound", "display": "Display", "media": "Media", "players": "MaxControllers"}


def platform_notes(name: str) -> dict:
    """LaunchBox's {notes, released} for a platform ({} until the database has been downloaded or imported again)."""
    try:
        found = json.loads(DB_FILE.with_name("lb_platforms.json").read_text(encoding="utf-8"))
        key = lambda s: "".join(c for c in s.casefold() if c.isalnum())
        index = {}
        for lb_name, info in found.items():  # also without the maker in front: "PlayStation Vita" is "Sony Playstation Vita"
            first, _, rest = lb_name.partition(" ")
            if rest and first in ("sony", "sega", "nintendo", "microsoft", "nec", "snk", "commodore"):
                index.setdefault(key(rest), info)
        index.update({key(k): v for k, v in found.items()})
        return index.get(key(name)) or {}
    except (OSError, ValueError):
        return {}


def download(dest: Path | None = None, opener: Callable | None = None, progress: Callable[[int, int], None] | None = None) -> Path:
    """Fetch Metadata.zip to `dest` (through a .part file). `progress(done, total)` is called as it arrives; total is 0 when unknown."""
    dest = dest or ZIP_FILE
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(URL, headers=_UA)
    with (opener or urllib.request.urlopen)(req, timeout=60) as resp, part.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0) if getattr(resp, "headers", None) else 0
        done = 0
        while chunk := resp.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if not zipfile.is_zipfile(part):
        part.unlink(missing_ok=True)
        raise ValueError("the download is not a zip file")
    os.replace(part, dest)
    return dest


def import_zip(zip_path: Path | str, dest: Path | None = None, progress: Callable[[int], None] | None = None) -> int:
    """Build the index from a Metadata.zip already on disk (one the player downloaded by hand, or `download` fetched)."""
    dest = dest or DB_FILE
    with zipfile.ZipFile(zip_path) as z:
        name = next((n for n in z.namelist() if n.lower().endswith("metadata.xml")), None)
        if name is None:
            raise ValueError("this zip has no Metadata.xml")
        with z.open(name) as xml:
            return build(xml, dest, progress)


def update(force: bool = False, progress: Callable[[str], None] | None = None) -> int:
    """Download and index the database if there is none or it is old. Returns the number of games indexed, or 0 when nothing was done.
    Raises on a failed download or a bad file (the old index is kept)."""
    if not force and not stale():
        return 0
    say = progress or (lambda _s: None)
    say("Downloading the LaunchBox database…")
    zip_path = download(progress=lambda d, t: say(f"Downloading the LaunchBox database… {d >> 20} MB" + (f" of {t >> 20}" if t else "")))
    say("Indexing…")
    try:
        return import_zip(zip_path, progress=lambda n: say(f"Indexing… {n:,} games"))
    finally:
        with contextlib.suppress(OSError):
            zip_path.unlink()  # (the XML is in the index now; the zip is large)


# ---- reading it ------------------------------------------------------------------------------------------------------------
_generation = 0  # counts the times the index was let go of (replaced or closed): what is remembered about it is only good for one


def generation() -> int:
    return _generation


def close() -> None:
    global _conn, _conn_path, _generation
    with _lock:
        _generation += 1
        if _conn is not None:
            with contextlib.suppress(sqlite3.Error):
                _conn.close()
        _conn, _conn_path = None, ""


def _db() -> sqlite3.Connection | None:
    global _conn, _conn_path
    if not ENABLED:
        return None
    with _lock:
        if _conn is not None and _conn_path == str(DB_FILE):
            return _conn
        if _conn is not None:
            with contextlib.suppress(sqlite3.Error):
                _conn.close()
            _conn = None
        if not DB_FILE.is_file():
            return None
        try:
            conn = sqlite3.connect(f"file:{DB_FILE.as_posix()}?mode=ro", uri=True, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("SELECT 1 FROM games LIMIT 1")
            with contextlib.suppress(sqlite3.Error):
                conn.execute("PRAGMA mmap_size = 268435456")  # (read-only and hit by many threads: let the OS page cache serve it)
                conn.execute("PRAGMA cache_size = -65536")
        except sqlite3.Error:
            return None
        _conn, _conn_path = conn, str(DB_FILE)
        return conn


def available() -> bool:
    return _db() is not None


def built_at() -> float:
    db = _db()
    if db is None:
        return 0.0
    try:
        row = db.execute("SELECT value FROM meta WHERE key = 'built'").fetchone()
        return float(row[0]) if row else 0.0
    except (sqlite3.Error, ValueError):
        return 0.0


def stale(now: float | None = None) -> bool:
    return (time.time() if now is None else now) - built_at() >= STALE_AFTER


def count() -> int:
    db = _db()
    if db is None:
        return 0
    try:
        return int(db.execute("SELECT COUNT(*) FROM games").fetchone()[0])
    except sqlite3.Error:
        return 0


def search(title: str, platform: str = "", limit: int = 12) -> tuple[list[str], dict[str, str]] | None:
    """(ids, slugs) like games.lb_candidates, from the index; None when there is no index (so the caller searches the web). `platform` is
    LaunchBox's name for it. An entry on that platform comes first, then the exact titles, then ones that start with the title."""
    db = _db()
    if db is None:
        return None
    want = _norm(title)
    if not want:
        return [], {}
    plat = (platform or "").casefold()
    try:
        rows = db.execute(
            "SELECT id, name, platform, 0 AS rank FROM games WHERE norm = ? "
            "UNION SELECT g.id, g.name, g.platform, 0 FROM alt a JOIN games g ON g.id = a.id WHERE a.norm = ? "
            "UNION SELECT id, name, platform, 1 FROM games WHERE norm >= ? AND norm < ? LIMIT 400",  # (a range, not LIKE: LIKE cannot use the index and read every game)
            (want, want, want + " ", want + "!")).fetchall()
    except sqlite3.Error:
        return None
    rows = sorted(rows, key=lambda r: (r["rank"], (r["platform"] or "").casefold() != plat if plat else False, len(r["name"]), r["name"]))
    ids: list[str] = []
    slugs: dict[str, str] = {}
    for r in rows:
        if r["id"] not in slugs:
            ids.append(r["id"])
            slugs[r["id"]] = re.sub(r"\s+", "-", r["name"].strip())
    return ids[:limit], {i: slugs[i] for i in ids[:limit]}


def rating(lb_id: str) -> float:
    """The community's rating out of 5 (0 when unknown, or the index predates ratings)."""
    db = _db()
    try:
        row = db.execute("SELECT stars FROM ratings WHERE id = ?", (lb_id,)).fetchone() if db else None
    except sqlite3.Error:
        return 0.0
    return float(row[0]) if row else 0.0


def _row(lb_id: str) -> sqlite3.Row | None:
    db = _db()
    if db is None or not lb_id:
        return None
    try:
        return db.execute("SELECT * FROM games WHERE id = ?", (str(lb_id),)).fetchone()
    except sqlite3.Error:
        return None


def entry(lb_id: str) -> dict | None:
    """One game's facts as a dict (name, platform, year, developer, publisher, genres, overview, released), or None."""
    row = _row(lb_id)
    return dict(row) if row else None


def images(lb_id: str) -> dict[str, list[str]] | None:
    """The game's pictures sorted as gamemedia.parse_launchbox_images does ('screenshots', 'fanart', and 'disc' / 'cart' when it has
    them); None when the index does not know the game (so the caller reads its page)."""
    db = _db()
    if db is None or _row(lb_id) is None:
        return None
    from . import gamemedia as mm  # (late: gamemedia imports this module)
    out: dict[str, list[str]] = {"screenshots": [], "fanart": []}
    order = ("front", "front+fan", "other", "other+fan", "back", "back+fan")
    media: dict[str, dict[str, list[str]]] = {k: {o: [] for o in order} for k in ("disc", "cart", "logo")}
    try:
        rows = db.execute("SELECT file, type, region FROM images WHERE id = ?", (str(lb_id),)).fetchall()
    except sqlite3.Error:
        return None
    # North America and World first, so the picture a player expects is the first of its kind
    pref = {"north america": 0, "world": 1, "united states": 0, "": 2}
    rows = sorted(rows, key=lambda r: (0 if (r["type"] or "").casefold() == "screenshot - gameplay" else 1, pref.get((r["region"] or "").casefold(), 3)))  # (gameplay shots before title and menu screens)
    seen: set[str] = set()
    for r in rows:
        url = IMAGE_BASE + r["file"]
        if url in seen:
            continue
        seen.add(url)
        kind, side, fan = mm._kind_of((r["type"] or "").casefold())
        if kind in ("screenshots", "fanart"):
            out[kind].append(url)
        elif kind:
            media[kind][side + ("+fan" if fan else "")].append(url)
    for kind, sides in media.items():
        if found := [u for o in order for u in sides[o]]:
            out[kind] = found
    return out


def covers(lb_id: str) -> list[str] | None:
    """The entry's box art as addresses, best first (Box - Front, then its reconstruction, Poster, Flyer - Front; the player's region order
    first), the same choice recomps._lb_posters makes from the web page. Fan art, spines, backs, discs, logos are left out. None when the
    index does not know the game (so the caller reads its pages); [] when it knows it and has no box art."""
    db = _db()
    if db is None or _row(lb_id) is None:
        return None
    from . import recomps as rc  # (late: recomps imports this module)
    try:
        rows = db.execute("SELECT file, type, region FROM images WHERE id = ?", (str(lb_id),)).fetchall()
    except sqlite3.Error:
        return None
    ranked: dict[str, tuple[int, int]] = {}
    for r in rows:
        kind = r["type"] or ""
        if rc._LB_NOT_COVER.search(kind):
            continue
        rank = next((i for i, (_n, rx) in enumerate(rc._LB_TYPES) if rx.search(kind)), None)
        if rank is None:
            continue
        key = (rank, rc._region_rank(f"({r['region'] or ''})"))
        url = IMAGE_BASE + r["file"]
        if url not in ranked or key < ranked[url]:
            ranked[url] = key
    return [u for u, _k in sorted(ranked.items(), key=lambda kv: kv[1])]


def best(title: str, platform: str = "") -> str:
    """The id of the entry that is this title, on this platform when there is one ('' when the index has none or is not there)."""
    found = search(title, platform)
    if not found:
        return ""
    want, plat = _norm(title), (platform or "").casefold()
    exact = [i for i in found[0] if (e := entry(i)) and _norm(e["name"]) == want]
    on_it = [i for i in exact if plat and (entry(i) or {}).get("platform", "").casefold() == plat]
    return (on_it or exact or [""])[0]
