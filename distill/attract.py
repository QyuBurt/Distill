"""What attract mode shows, gathered from the library (no Qt in here, so it is tested on its own): the games that may be drawn, the facts and
pictures of one game, the words on a scene, which games were shown lately, and a platform's year, maker and one line about it.
The picking rules are in attractmath.py and the window is ui/attract.py."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .layout import HARDWARE_DIR
from . import attractmath as am
from . import constants
from . import gamemedia as media
from . import games as gm

SHOWN_KEY = "attract_shown"  # in the games database's settings: {game id: when it was last shown}
SHOWN_LIMIT = 600
RECENT_SCENES = 40  # a game shown among the last this many is passed over


# ---- platforms -----------------------------------------------------------------------------------------------------------
_info: dict[str, dict] | None = None


def _load_info() -> dict[str, dict]:
    global _info
    if _info is None:
        try:
            raw = json.loads((constants.ASSETS_DIR / "platform_info.json").read_text(encoding="utf-8"))
            _info = {k.casefold(): v for k, v in raw.items()}
        except (OSError, ValueError):
            _info = {}
    return _info


def hardware_image(*names: str):
    """The picture in media/Hardware (beside the app) named for this platform, or None."""
    folder = HARDWARE_DIR
    key = lambda s: "".join(c for c in s.casefold() if c.isalnum())
    try:
        folder.mkdir(parents=True, exist_ok=True)
        files = {key(p.stem): p for p in folder.iterdir() if p.suffix.lower() in (".png", ".jpg", ".webp")}
    except OSError:
        return None
    return next((files[key(n)] for n in names if n and key(n) in files), None)


def platform_info(system: str) -> dict:
    """{'year', 'maker', 'blurb'} for a platform, or {} when we know nothing about it (its scene then shows only the numbers)."""
    return dict(_load_info().get(system.casefold(), {}))


# ---- which games were shown lately -------------------------------------------------------------------------------------
def load_shown(store) -> dict[str, float]:
    try:
        data = json.loads(store.setting(SHOWN_KEY, "{}") or "{}")
    except ValueError:
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))} if isinstance(data, dict) else {}


def remember_shown(shown: dict[str, float], game_id: str, when: float | None = None, limit: int = SHOWN_LIMIT) -> None:
    shown[game_id] = time.time() if when is None else when
    if len(shown) > limit:  # forget the oldest
        for k in sorted(shown, key=shown.get)[: len(shown) - limit]:
            del shown[k]


def save_shown(store, shown: dict[str, float]) -> None:
    store.set_setting(SHOWN_KEY, json.dumps(shown, separators=(",", ":")))


def recent_ids(shown: dict[str, float], count: int = RECENT_SCENES) -> tuple[str, ...]:
    return tuple(sorted(shown, key=shown.get, reverse=True)[:count])


# ---- the games that may be drawn -------------------------------------------------------------------------------------
def candidates(games, shown: dict[str, float], released_of=lambda gid: "", missing=frozenset(), key_of=lambda gid: gid, has_cover=None) -> list[am.Cand]:
    """One Cand per game: what the picker needs (art, video, rating, when it was added and last shown). `released_of(id)` gives a full release
    date where the library has one (the details cache); it is only for the 'On this day' scene. Versions of one game that the Games page shows as one
    (`key_of` gives the id its pictures are kept under) appear once, as the version the page shows. `has_cover(game)` says whether a game has a
    cover (default: look the file up; the show passes gm.cover_checker(), one look at the folder index for the whole library)."""
    out = []
    backs, videos = media.media_index()  # one folder pass, not a lookup per game
    has_cover = has_cover or (lambda g: gm.cover_path(g) is not None)
    for g in games:
        key = key_of(g.id)
        if key != g.id:
            continue
        try:
            cover = has_cover(g)
        except OSError:
            cover = False
        out.append(am.Cand(
            id=g.id, system=g.system, title=g.name, year=g.year, released=released_of(g.id) or "", favorite=g.favorite, rating=g.rating,
            added=g.added, play_seconds=g.play_seconds, tags=g.tags, has_cover=cover, has_backdrop=key in backs,
            has_video=key in videos, last_shown=shown.get(g.id, 0.0),
            missing=g.id in missing))  # (`missing`: ids whose file is gone, as the library health check found; a server game not yet installed is not one)
    return out


# ---- one game, ready to show ----------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Facts:
    game_id: str
    title: str
    system: str
    year: str = ""
    genre: str = ""
    developer: str = ""
    publisher: str = ""
    released: str = ""
    overview: str = ""
    rating: int = 0
    public_rating: float = 0.0
    play_seconds: float = 0.0
    discs: int = 0
    on_server: bool = False  # a game on the player's RomM server that is not installed: P installs it
    cover: Path | None = None
    backdrop: Path | None = None
    shots: list[Path] = field(default_factory=list)
    video: Path | None = None
    logo: Path | None = None
    media: Path | None = None  # the game's own disc or cartridge
    media_kind: str = ""  # 'disc' | 'cart' | ''
    album: object | None = None  # the chosen soundtrack album, if any


def facts_for(game, details=None, media_store=None, shots: int = 3, key: str = "") -> Facts:
    """The words and picture files of a game. `details` is games.Details from the cache (never fetched here: the show must not wait on a site)."""
    f = facts_words(game, details, media_store)
    facts_files(f, game, key or game.id, shots)
    return f


def facts_words(game, details=None, media_store=None) -> Facts:
    """The words of a game (and its soundtrack album): what is in memory and the databases. Quick, but it reads a database, so it stays on the
    thread that owns it; the file lookups are facts_files."""
    d = details
    f = Facts(game_id=game.id, title=game.name, system=game.system, year=game.year or "", genre=game.genre or "", developer=game.developer or "",
              publisher=game.publisher or "", rating=game.rating, play_seconds=game.play_seconds, discs=game.discs,
              on_server=bool(game.remote and not game.installed))
    if d is not None and not d.empty():
        f.genre = f.genre or d.genres.split(",")[0].strip()
        f.developer = f.developer or d.developers.split(",")[0].strip()
        f.publisher = f.publisher or d.publishers.split(",")[0].strip()
        f.released = d.released
        f.overview = d.overview
    if not f.overview or not f.rating:
        from . import games as gm, lbdump
        found = lbdump.best(game.name, gm.LB_PLATFORM_NAMES.get(game.system, game.system))
        if found:
            f.overview = f.overview or (lbdump.entry(found) or {}).get("overview", "")
            f.public_rating = lbdump.rating(found)
    if media_store is not None:
        try:
            f.album = media_store.game_album(game.id)
        except Exception:  # an unreadable music database must not stop the show
            f.album = None
    return f


def facts_files(f: Facts, game, key: str, shots: int = 3) -> Facts:
    """Fill in the picture and video files of `f`: folder scans and globs, which touch no database and no widget, so they can run on a worker
    thread while the scene before is still on screen."""
    f.cover = gm.cover_path(game)
    f.backdrop = media.cached_backdrop(key)
    f.shots = [p for p in media.cached_screenshots(key) if p.is_file()][:shots]
    f.video = media.cached_video(key)
    f.logo = media.cached_logo(key)
    f.media_kind = media.media_kind(game.system)
    f.media = media.cached_media_art(key, f.media_kind) if f.media_kind else None
    return f


def hours_text(seconds: float) -> str:
    if seconds < 60:
        return ""
    if seconds < 3600:
        return f"Played {int(seconds // 60)} min"
    h = seconds / 3600.0
    return f"Played {h:.0f} h" if h >= 10 else f"Played {h:.1f} h".replace(".0 h", " h")


def chips(f: Facts) -> list[str]:
    """The small labels under the title, in the order they matter, at most five."""
    out = [f.genre, f.developer]
    if f.rating:
        out.append("★" * max(1, min(5, f.rating)))
    out.append(hours_text(f.play_seconds))
    if f.discs > 1:
        out.append(f"{f.discs} discs")
    if f.on_server:
        out.append("On server")
    return [c for c in out if c][:5]


def eyebrow(scene: am.Scene, f: Facts) -> str:
    """The line above a title: the scene's own lead ('On this day · 1998'), then platform and year."""
    tail = " · ".join(x for x in (f.system, f.year) if x)
    if scene.note:
        return f"{scene.note} · {f.system}"
    return tail


def blurb(text: str, limit: int = 220) -> str:
    """An overview cut at a sentence end (or a space) so it fits a scene, never mid-word."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit * 0.5:
        return cut[: end + 1]
    return cut[: cut.rfind(" ")].rstrip(",;:-") + "…"


def platform_facts(cands: list[am.Cand], system: str) -> dict:
    """Everything a platform scene says: the bundled year, maker and line, and counts from the library."""
    info = platform_info(system)
    stats = am.platform_stats(cands, system)
    return {"system": system, "year": info.get("year", 0), "maker": info.get("maker", ""), "blurb": info.get("blurb", ""), **stats}
