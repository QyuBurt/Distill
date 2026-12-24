"""The player's own arrangement of attract mode (made in the editor): where each element goes, whether it shows and in what order."""
from __future__ import annotations

import json

from . import attractmath as am
from .layout import ATTRACT_LAYOUT_FILE

# layout() key -> (name in the editor, default place in the fade-in order)
ELEMENTS = {
    "game": {"panel": ("Trailer", 0), "title": ("Game logo", 1), "logo": ("Platform logo", 2), "cover": ("Case and disc / cartridge", 3),
             "text": ("Description", 6), "card": ("Stats", 7)},
    "platform": {"logo": ("Platform logo", 0), "cover": ("Hardware", 1), "text": ("Description", 2), "facts": ("Release, media, players", 3),
                 "specs": ("Specs", 4), "stats": ("Library figures", 5)},
}
_GRID = {"facts": (3, 1), "stats": (2, 2)}  # groups of boxes: columns, rows


def load() -> dict:
    try:
        data = json.loads(ATTRACT_LAYOUT_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data: dict) -> None:
    ATTRACT_LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ATTRACT_LAYOUT_FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")


def default_rects(kind: str) -> dict:
    """Each element's standard box, as fractions of a 16:9 screen."""
    lay, out = am.layout(1920, 1080, kind, True), {}
    for key in ELEMENTS[kind]:
        r = lay[key]
        if key in _GRID:
            x, y = min(b[0] for b in r), min(b[1] for b in r)
            r = (x, y, max(b[0] + b[2] for b in r) - x, max(b[1] + b[3] for b in r) - y)
        out[key] = [r[0] / 1920, r[1] / 1080, r[2] / 1920, r[3] / 1080]
    return out


def apply(lay: dict, w: float, h: float, kind: str) -> dict:
    """Lay the saved arrangement over `lay`. What was never changed stays exactly as layout() made it."""
    kind = "platform" if kind == "platform" else "game"
    mine = load().get(kind) or {}
    order = mine.get("order") or []
    lay["n"] = {key: (order.index(key) if key in order else n) for key, (_name, n) in ELEMENTS[kind].items()}
    for key, item in (mine.get("elements") or {}).items():
        if key not in ELEMENTS[kind] or lay.get(key) is None:
            continue
        try:
            fx, fy, fw, fh = (float(v) for v in item["rect"])
        except (KeyError, TypeError, ValueError):
            continue
        x, y, bw, bh = fx * w, fy * h, fw * w, fh * h
        if not item.get("on", True):
            x, y = -3 * w, -3 * h  # off the screen: nothing else needs to know it is hidden
        if key in _GRID:
            cols, rows = _GRID[key]
            lay[key] = [(x + (i % cols) * bw / cols, y + (i // cols) * bh / rows, bw / cols, bh / rows) for i in range(cols * rows)]
        else:
            lay[key] = (x, y, bw, bh)
    return lay
