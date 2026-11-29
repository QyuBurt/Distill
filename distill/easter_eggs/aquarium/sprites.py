"""Turns pixelart.Sprite grids into QPixmaps, once each (they are cached by what makes them different)."""
from __future__ import annotations

from PySide6.QtGui import QImage, QPixmap

from . import pixelart as px
from .tank import Fish

_cache: dict[tuple, QPixmap] = {}


def to_pixmap(sprite: px.Sprite, scale: int = px.PIX) -> QPixmap:
    data = sprite.bgra(scale)
    w, h = sprite.w * scale, sprite.h * scale
    img = QImage(data, w, h, w * 4, QImage.Format.Format_ARGB32)
    return QPixmap.fromImage(img.copy())  # the copy, so the image does not point into `data` once that goes


def cached(key: tuple, make, scale: int = px.PIX) -> QPixmap:
    pm = _cache.get(key)
    if pm is None:
        if len(_cache) > 600:  # (a hue, a size and a frame each: far more than a tank ever shows at once)
            _cache.clear()
        pm = _cache[key] = to_pixmap(make(), scale)
    return pm


def fish(f: Fish, frame: int) -> QPixmap:
    sulk = 0 if f.hunger < 0.5 else (1 if f.hunger < 0.75 else 2)
    growth = round(f.growth * 6) / 6
    hue, fin, accent = round(f.hue * 36) / 36, round(f.fin_hue * 24) / 24, round(f.accent_hue * 12) / 12
    return cached(("fish", f.species, f.variant, hue, fin, accent, f.pattern, f.tail, f.dorsal, f.hat, growth, frame % 4, sulk),
                  lambda: px.fish_sprite(f.species, f.variant, hue, f.pattern, growth, frame, sulk * 0.5, fin, accent, f.tail, f.dorsal, f.hat))


def egg(f: Fish) -> QPixmap:
    hue = round(f.hue * 36) / 36
    return cached(("egg", hue), lambda: px.egg_sprite(hue))


def pearl(shine: int) -> QPixmap:
    return cached(("pearl", shine % 2), lambda: px.pearl_sprite(shine))


def gem() -> QPixmap:
    return cached(("gem",), px.gem_sprite)


def pellet() -> QPixmap:
    return cached(("pellet",), px.pellet_sprite)


def crab(frame: int, snip: bool) -> QPixmap:
    return cached(("crab", frame % 2, snip), lambda: px.crab_sprite(frame, snip))


def heart() -> QPixmap:
    return cached(("heart",), px.heart_sprite)


def bubble() -> QPixmap:
    return cached(("bubble",), px.bubble_sprite)


def icon(name: str, scale: int = px.PIX) -> QPixmap:
    return cached(("icon", name, scale), lambda: px.icon(name), scale)


ITEM_ICONS = {"egg": "egg", "pellet_value": "jar", "pellet_stock": "can", "pellet_cooldown": "spool", "fertiliser": "sprout", "crab": "crab"}


def item(key: str, scale: int = 4) -> QPixmap:
    """The picture of a ware on the end of an arm."""
    name = ITEM_ICONS.get(key, "can")
    if name == "egg":
        return cached(("item", "egg", scale), lambda: px.egg_sprite(0.1), scale)
    if name == "crab":
        return cached(("item", "crab", scale), lambda: px.crab_sprite(0), scale)
    return icon(name, scale)


def text(s: str, scale: int = px.PIX) -> QPixmap:
    return cached(("text", s, scale), lambda: px.text_sprite(s), scale)
