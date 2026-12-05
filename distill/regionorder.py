"""Which version of a game comes first: the player's order of regions (Settings > General > Cover art) and of languages.

The same order picks the version a poster shows, the cover, and the version a download or a match takes. No Qt, no network.

    region_group(text)     'Europe' | 'North America' | 'Japan' | 'Asia' | 'World' | '' for a region as a file name says it ('USA', 'Germany')
    languages(path)        the language codes a file name lists ('(Europe) (En,Fr,De)' -> En, Fr, De), else its region's
    rank(region, path)     (language place, region place) of a version: smaller comes first
    set_languages / languages_order   the player's language order ([] = no preference)
"""
from __future__ import annotations

import re
from pathlib import Path

from . import recomps as rc

LANGUAGES = ("En", "Fr", "De", "Es", "It", "Nl", "Pt", "Sv", "No", "Da", "Fi", "Ja", "Ko", "Zh", "Ru", "Pl")
_order: list[str] = []

# a region word (lower case) -> the place it sits in the region order
_WORDS = {
    "usa": "North America", "us": "North America", "united states": "North America", "america": "North America", "canada": "North America",
    "brazil": "North America", "mexico": "North America",
    "europe": "Europe", "eu": "Europe", "pal": "Europe", "uk": "Europe", "united kingdom": "Europe", "germany": "Europe", "france": "Europe",
    "spain": "Europe", "italy": "Europe", "netherlands": "Europe", "sweden": "Europe", "denmark": "Europe", "norway": "Europe",
    "finland": "Europe", "portugal": "Europe", "russia": "Europe", "poland": "Europe", "australia": "Europe", "new zealand": "Europe",
    "scandinavia": "Europe", "nordic": "Europe", "austria": "Europe", "switzerland": "Europe", "greece": "Europe",
    "japan": "Japan", "jp": "Japan",
    "asia": "Asia", "korea": "Asia", "china": "Asia", "taiwan": "Asia", "hong kong": "Asia",
    "world": "World",
}
# a region that has one language (the guess when the file name lists none)
_REGION_LANG = {"usa": "En", "us": "En", "canada": "En", "uk": "En", "australia": "En", "new zealand": "En", "germany": "De", "france": "Fr",
                "spain": "Es", "italy": "It", "netherlands": "Nl", "sweden": "Sv", "denmark": "Da", "norway": "No", "finland": "Fi",
                "portugal": "Pt", "russia": "Ru", "poland": "Pl", "japan": "Ja", "korea": "Ko", "china": "Zh", "taiwan": "Zh", "hong kong": "Zh"}
_LANG_TAG = re.compile(r"\(\s*([A-Z][a-z](?:-[A-Z][A-Za-z]+)?(?:\s*,\s*[A-Z][a-z](?:-[A-Z][A-Za-z]+)?)*)\s*\)")
_SPLIT = re.compile(r"\s*(?:,|/|&|\+|\band\b)\s*", re.IGNORECASE)


def set_languages(order) -> None:
    """The player's language order (each code once, from LANGUAGES; any other word is ignored). [] = no preference."""
    _order[:] = [c for c in dict.fromkeys(str(x).strip().capitalize() for x in (order or ())) if c in LANGUAGES]


def languages_order() -> list[str]:
    return list(_order)


def _tokens(region: str) -> list[str]:
    return [t for t in (x.strip().lower() for x in _SPLIT.split(region or "")) if t]


def region_group(region: str) -> str:
    """The place of a region text in the region order, taking the best of several ('USA, Europe' follows the order). '' when unknown."""
    order = rc.cover_regions()
    found = [_WORDS[t] for t in _tokens(region) if t in _WORDS]
    named = [g for g in found if g in order]
    if named:
        return min(named, key=order.index)
    return "World" if "World" in found else ""


def region_rank(region: str) -> int:
    order = rc.cover_regions()
    group = region_group(region)
    if group in order:
        return order.index(group)
    return len(order) if group == "World" else len(order) + 1


def languages(path: str, region: str = "") -> list[str]:
    """Language codes a file name lists in its tags ('(En,Fr,De)'), else the one language of its region ('Germany' -> De)."""
    found: list[str] = []
    for m in _LANG_TAG.finditer(Path(path or "").name):
        found += [x.strip() for x in m.group(1).split(",") if x.strip().split("-")[0] in LANGUAGES]
    if not found:
        found = [_REGION_LANG[t] for t in _tokens(region) if t in _REGION_LANG]
    return [x.split("-")[0] for x in dict.fromkeys(found)]


def language_rank(path: str, region: str = "") -> int:
    if not _order:
        return 0
    have = languages(path, region)
    return min((_order.index(x) for x in have if x in _order), default=len(_order))


def rank(region: str, path: str = "") -> tuple[int, int]:
    """Where a version stands: its best language in the player's order, then its region. Smaller comes first."""
    return language_rank(path, region), region_rank(region)
