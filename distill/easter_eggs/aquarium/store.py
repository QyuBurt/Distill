"""The aquarium's save file: one small versioned JSON file (no Qt). Loading never raises: a missing file is a new game, an unreadable
one is set aside and replaced, one from a newer Distill is used for this run but never written over."""
from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from pathlib import Path

from . import catalog as C
from .tank import Fish, Stalk, Tank


@dataclass
class Loaded:
    tank: Tank
    unlocked: bool = False
    visible: bool = True
    last_saved: float = 0.0  # wall-clock seconds (time.time()) of the last save; 0 when there was none
    sfx: bool = False  # sound effects (off unless switched on)
    status: str = "new"  # new | ok | corrupt | newer
    writable: bool = True  # False for a file from a newer version: this run leaves it alone


def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if n != n:  # NaN
        return default
    return max(lo, min(hi, n))


def to_dict(tank: Tank, *, unlocked: bool, visible: bool, now: float | None = None, sfx: bool = False) -> dict:
    w, h = max(tank.w, 1.0), max(tank.h, 1.0)
    return {
        "version": C.SAVE_VERSION,
        "unlocked": bool(unlocked),
        "visible": bool(visible),
        "sfx": bool(sfx),
        "last_saved_timestamp": time.time() if now is None else float(now),
        "seaweed": round(tank.seaweed, 3),
        "pearls": round(tank.pearls, 3),
        "total_seaweed": round(tank.total_seaweed, 3),
        "total_pearls": round(tank.total_pearls, 3),
        "levels": {k: int(v) for k, v in tank.levels.items()},
        "sprout": round(tank.sprout, 2),
        "roots": [{"id": s.id, "x": round(s.x_frac, 4), "length": round(s.length, 3), "phase": round(s.phase, 3)} for s in tank.stalks],
        "fish": [{"id": f.id, "species": f.species, "variant": f.variant, "hue": round(f.hue, 3), "fin": round(f.fin_hue, 3), "accent": round(f.accent_hue, 3), "pattern": f.pattern, "tail": f.tail, "dorsal": f.dorsal, "hat": f.hat, "x": round(f.x / w, 4),
                  "y": round(f.y / h, 4), "growth": round(f.growth, 3), "egg": round(f.egg, 2), "hunger": round(f.hunger, 3),
                  "fed": f.fed, "eaten": f.eaten} for f in tank.fish],
    }


def from_dict(data: dict, rng: random.Random | None = None) -> Loaded:
    """A tank from saved data, every value checked and clamped: a hand-edited or damaged file can't produce a broken tank."""
    tank = Tank(rng=rng)
    tank.seaweed = _num(data.get("seaweed"), 0.0, 0.0, 1e12)
    tank.pearls = _num(data.get("pearls"), 0.0, 0.0, 1e12)
    tank.total_seaweed = max(tank.seaweed, _num(data.get("total_seaweed"), 0.0, 0.0, 1e12))
    tank.total_pearls = max(tank.pearls, _num(data.get("total_pearls"), 0.0, 0.0, 1e12))
    tank.sprout = _num(data.get("sprout"), 0.0, 0.0, C.SPROUT_S)
    levels = data.get("levels") if isinstance(data.get("levels"), dict) else {}
    for key in tank.levels:
        tank.levels[key] = int(_num(levels.get(key), 0, 0, C.level_max(key)))
    for raw in (data.get("roots") if isinstance(data.get("roots"), list) else [])[: C.MAX_STALKS]:
        if isinstance(raw, dict):
            s = Stalk(int(_num(raw.get("id"), 0, 0, 1e9)), _num(raw.get("x"), 0.5, 0.02, 0.9),
                      _num(raw.get("length"), 1.0, 0.1, C.MAX_SEGMENTS), _num(raw.get("phase"), 0.0, 0.0, 7.0))
            tank.stalks.append(s)
    for raw in (data.get("fish") if isinstance(data.get("fish"), list) else [])[: C.MAX_FISH]:
        if isinstance(raw, dict) and raw.get("species") in C.SPECIES:
            variant = raw.get("variant") if raw.get("variant") in C.VARIANTS else "common"
            fid = int(_num(raw.get("id"), 0, 0, 1e9))
            hue = _num(raw.get("hue"), 0.5, 0.0, 0.999)  # (fin, accent and pattern are new: an older save gets the colours its fish always had)
            f = Fish(fid, raw["species"], variant, hue,
                     _num(raw.get("x"), 0.5, 0.0, 1.0) * tank.w, _num(raw.get("y"), 0.5, 0.0, 1.0) * tank.h,
                     fin_hue=_num(raw.get("fin"), (hue + 0.07) % 1.0, 0.0, 0.999), accent_hue=_num(raw.get("accent"), (hue + 0.12) % 1.0, 0.0, 0.999),
                     pattern=int(_num(raw.get("pattern"), fid % 4, 0, 3)), tail=int(_num(raw.get("tail"), fid % 3, 0, 2)),
                     dorsal=int(_num(raw.get("dorsal"), (fid // 3) % 3, 0, 2)), hat=int(_num(raw.get("hat"), 0, 0, 2)),
                     growth=_num(raw.get("growth"), 1.0, 0.0, 1.0), egg=_num(raw.get("egg"), 0.0, 0.0, C.EGG_TIME),
                     hunger=_num(raw.get("hunger"), 0.2, 0.0, 1.0),
                     fed=int(_num(raw.get("fed"), 0, 0, 99)), eaten=int(_num(raw.get("eaten"), 0, 0, 1e9)))
            f.dir = tank.rng.choice((-1.0, 1.0))
            f.phase = tank.rng.uniform(0, 6.28)
            tank._new_goal(f)
            tank.fish.append(f)
    # ids must be unique, or a crab could chase the wrong stalk
    seen: set[int] = set()
    tank.adopt_ids()
    for thing in [*tank.stalks, *tank.fish]:
        if thing.id in seen or thing.id <= 0:
            thing.id = tank._new_id()
        seen.add(thing.id)
    tank.adopt_ids()
    if not tank.fish and not tank.stalks:  # nothing usable (an empty or stripped file): start the tank afresh, keeping the kelp
        keep = (tank.seaweed, tank.pearls, tank.total_seaweed, tank.total_pearls, dict(tank.levels))
        tank.new_game()
        tank.seaweed, tank.pearls, tank.total_seaweed, tank.total_pearls, tank.levels = keep
    tank.sync_crabs()
    return Loaded(tank, bool(data.get("unlocked")), bool(data.get("visible", True)),
                  _num(data.get("last_saved_timestamp"), 0.0, 0.0, 1e12), bool(data.get("sfx", False)), "ok")


def load(path: Path, rng: random.Random | None = None) -> Loaded:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        fresh = Tank(rng=rng)
        fresh.new_game()
        return Loaded(fresh)
    except OSError:
        fresh = Tank(rng=rng)
        fresh.new_game()
        return Loaded(fresh, unlocked=True, status="corrupt", writable=False)  # can't read it: don't try to write over it either
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("no usable version")
    except ValueError:
        _set_aside(path)
        fresh = Tank(rng=rng)
        fresh.new_game()
        return Loaded(fresh, unlocked=True, status="corrupt")  # the file was there, so the egg had been found
    if version > C.SAVE_VERSION:
        loaded = from_dict(data, rng)
        loaded.status, loaded.writable = "newer", False
        return loaded
    return from_dict(migrate(data), rng)


def migrate(data: dict) -> dict:
    """Bring an older save up to the current format.
    1 -> 2: kelp became seaweed and fish earnings became pearls (the old kelp is kept as seaweed); "seaweed" (the list) became "roots";
    the species and variants that were dropped for now (angelfish, pufferfish, veil) become the nearest ones that remain."""
    data = dict(data)
    if data.get("version") == 1:
        data["roots"] = data.get("seaweed") if isinstance(data.get("seaweed"), list) else []
        data["seaweed"] = data.get("kelp", 0)
        data["total_seaweed"] = data.get("total_kelp", 0)
        data["pearls"] = 0
        fish = []
        for raw in data.get("fish") if isinstance(data.get("fish"), list) else []:
            if isinstance(raw, dict):
                raw = dict(raw)
                raw["species"] = {"guppy": "guppy", "angel": "tetra", "puffer": "guppy"}.get(raw.get("species"), "guppy")
                raw["variant"] = {"golden": "golden", "veil": "ghost"}.get(raw.get("variant"), "common")
                fish.append(raw)
        data["fish"] = fish
        data["version"] = 2
    return data


def peek_unlocked(path: Path) -> bool:
    """Cheap check the window makes at start-up: has the egg been found? (An unreadable file means it had been.)"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return path.exists()
    return bool(data.get("unlocked")) if isinstance(data, dict) else True


def save(path: Path, tank: Tank, *, unlocked: bool, visible: bool, now: float | None = None, sfx: bool = False) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(to_dict(tank, unlocked=unlocked, visible=visible, now=now, sfx=sfx), indent=1), encoding="utf-8")
        tmp.replace(path)  # a crash mid-write leaves the old save whole
        return True
    except OSError:
        return False  # a convenience: never interrupt the app for it


def _set_aside(path: Path) -> None:
    try:
        path.replace(path.with_suffix(path.suffix + ".bad"))
    except OSError:
        pass
