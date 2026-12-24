"""Which logo a platform gets in the Games sidebar and on a game's card.

The bundled logos are named after LaunchBox's platform names ('nintendo-wii-u.png', 'casio-pv-1000.png'), but the names a library
holds are whatever the sources call a platform: Distill's own short names ('Wii U'), RomM's ('Watara/QuickShot Supervision',
'Videopac+ G7400', 'Super A'Can') and so on. So a logo is looked up in steps, the first that finds a file wins:

1. one the user added themselves (for this theme, then for both themes);
2. a bundled file whose whole name matches one of the names we know for the platform;
3. a short list of aliases ('Videopac+ G7400' is the Philips Videopac);
4. a bundled file that ends in the platform's name without its maker: 'Wii U' is 'nintendo-wii-u', 'Pokémon mini' is
   'nintendo-pokémon-mini' (only where exactly one file fits: 'Lynx' is both Atari's and Camputers');
5. the same four for the other theme's set (a logo that is only there for one theme still beats a name in text);
6. a logo the user added for the other theme only.

No Qt in here, so it can be tested on its own. Custom logos live in <data folder>/platform_logos/ as PNG files."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from . import constants

THEMES = ("on-dark", "on-light")  # the folder names under assets/platforms: the light-coloured set for the dark theme, and the reverse
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".svg")  # what the user may pick (all are stored as PNG)
MAX_SOURCE_BYTES = 20_000_000

# Names a platform goes by that no rule can tell are a bundled logo's. Keys are written as people write them (they go through key()).
ALIASES = {
    "videopac g7400": "phillips-videopac", "videopac+ g7400": "phillips-videopac", "philips videopac": "phillips-videopac",
    "philips videopac+": "phillips-videopac", "videopac": "phillips-videopac",
    "watara/quickshot supervision": "watara-supervision", "quickshot supervision": "watara-supervision",
    "playstation vita": "sony-ps-vita", "playstation portable": "sony-psp", "playstation vr": "sony-playstation-vr",
    "xbox series x": "microsoft-xbox-series", "xbox series x|s": "microsoft-xbox-series", "xbox series s": "microsoft-xbox-series",
    "ps1": "sony-playstation", "psx": "sony-playstation", "ps2": "sony-playstation-2", "ps3": "sony-playstation-3",
    "ps4": "sony-playstation-4", "ps5": "sony-playstation-5", "vita": "sony-ps-vita",
    "n64": "nintendo-64", "gb": "nintendo-game-boy", "gbc": "nintendo-game-boy-color", "gba": "nintendo-game-boy-advance",
    "nds": "nintendo-ds", "gc": "nintendo-gamecube", "dos": "ms-dos", "msx turbo r": "microsoft-msx-turbo-r",
    "mega drive": "sega-mega-drive", "genesis": "sega-genesis", "sms": "sega-master-system", "game gear": "sega-game-gear",
    "turbografx 16": "nec-turbografx-16", "turbografx-16 / pc engine": "nec-turbografx-16",
    "zx spectrum": "sinclair-zx-spectrum", "c64": "commodore-64", "commodore 64": "commodore-64",
}
# A name this short or this common is never matched against the end of a file's name ('2' would find every sequel).
_NO_SUFFIX_MATCH = {"classics", "games", "system", "arcade", "color", "colour", "console", "handheld", "computer"}


def key(name: str) -> str:
    """A name as just its letters and digits: accents dropped, 'and' for '&', 'plus' for '+', everything else gone."""
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", text.replace("&", "and").replace("+", "plus"))


def _decode_stem(stem: str) -> str:
    """The bundled set has 'nintendo-pok-u00e9mon-mini' for 'Pokémon mini': put the escaped letter back."""
    return re.sub(r"u00([0-9a-f]{2})", lambda m: chr(int(m.group(1), 16)), stem.lower())


class LogoSet:
    """The logo files of one folder, indexed so a name can be found by its whole or by its end."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.files: dict[str, Path] = {}  # stem -> file
        self.whole: dict[str, str] = {}  # key of the whole name -> stem
        self.ends: dict[str, set[str]] = {}  # key of the name without its first words -> stems that end so
        if folder.is_dir():
            for path in sorted(folder.glob("*.png")):
                self.files[path.stem] = path
        for stem in self.files:
            words = [w for w in re.split(r"[-_\s]+", _decode_stem(stem)) if w]
            keys = ["".join(key(w) for w in words[i:]) for i in range(len(words))]
            self.whole.setdefault(keys[0], stem)
            self.whole.setdefault(key(stem), stem)
            for k in keys[1:]:
                if len(k) >= 2:
                    self.ends.setdefault(k, set()).add(stem)

    def by_whole(self, name: str) -> Path | None:
        stem = self.whole.get(key(name)) if name else None
        return self.files.get(stem) if stem else None

    def by_alias(self, name: str) -> Path | None:
        wanted = ALIASES.get(str(name).strip().lower())
        return self.files.get(wanted) if wanted else None

    def by_end(self, name: str) -> Path | None:
        k = key(name)
        if len(k) < 3 or str(name).strip().lower() in _NO_SUFFIX_MATCH:
            return None
        stems = self.ends.get(k)
        return self.files[next(iter(stems))] if stems and len(stems) == 1 else None

    def find(self, system: str, names: tuple[str, ...]) -> Path | None:
        tried = [n for n in (*names, system) if n]
        for name in tried:
            if (path := self.by_whole(name)) is not None:
                return path
        for name in tried:
            if (path := self.by_alias(name)) is not None:
                return path
        for name in tried:
            if (path := self.by_end(name)) is not None:
                return path
        return None


_sets: dict[Path, LogoSet] = {}


def bundled_root() -> Path:
    return constants.ASSETS_DIR / "platforms"


def logo_set(theme: str, root: Path | None = None) -> LogoSet:
    folder = (root or bundled_root()) / theme
    if folder not in _sets:
        _sets[folder] = LogoSet(folder)
    return _sets[folder]


# ---- the user's own logos -------------------------------------------------------------------------------------------
def custom_dir() -> Path:
    from . import recomps as rc  # where the data folder is worked out (it has to be a place that can be written to)
    return rc.root() / "platform_logos"


def custom_stem(system: str) -> str:
    """A file name for a platform: readable, and different for names that only differ in their symbols."""
    plain = unicodedata.normalize("NFKD", system).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40] or "platform"
    return f"{slug}-{hashlib.sha1(system.strip().casefold().encode('utf-8')).hexdigest()[:6]}"


def custom_path(system: str, theme: str = "", folder: Path | None = None) -> Path:
    """Where the user's logo for `system` is kept: for both themes (theme '') or for one ('on-dark' or 'on-light')."""
    if theme and theme not in THEMES:
        raise ValueError(f"unknown theme {theme!r}")
    return (folder or custom_dir()) / (custom_stem(system) + (f".{theme}" if theme else "") + ".png")


def svg_path(system: str, theme: str = "", folder: Path | None = None) -> Path:
    """The vector copy of a logo (traced when it was saved), drawn by the app in place of the PNG: the PNG stays, to edit again from."""
    return custom_path(system, theme, folder).with_suffix(".svg")


def repo_path(system: str, theme: str, folder: Path | None = None) -> Path:
    """Where a downloaded logo (logofetch.py) is kept: apart from the user's own, which always win over it."""
    return (folder or custom_dir()) / "repo" / f"{custom_stem(system)}.{theme}.png"


def custom_logos(system: str, folder: Path | None = None) -> dict[str, Path]:
    """The logos the user added for a platform, by theme ('' = both): the file to draw, the vector copy where there is one."""
    found = {}
    for theme in ("", *THEMES):
        path = custom_path(system, theme, folder)
        if path.is_file():
            vector = svg_path(system, theme, folder)
            found[theme] = vector if vector.is_file() else path
    return found


def is_custom_file(path: Path, folder: Path | None = None) -> bool:
    return path.parent == (folder or custom_dir())


def has_custom(system: str, folder: Path | None = None) -> bool:
    return bool(custom_logos(system, folder))


def original_path(system: str, theme: str = "", folder: Path | None = None) -> Path:
    """The picture a logo was made from (before its background and parts were taken away), kept so '+' in the editor can bring things back."""
    path = custom_path(system, theme, folder)
    return path.with_name(path.stem + ".orig.png")


def save_custom(system: str, png: bytes, theme: str = "", folder: Path | None = None, original: bytes | None = None,
                svg: str | None = None) -> Path:
    """Keep `png` as the logo for a platform (all of the bytes: they were written by whoever made the PNG), `original` beside it, and `svg`
    (the traced vector copy the app draws) when there is one. An older vector copy is taken away when there is no new one: it would show the
    old logo. Returns the PNG's path."""
    path = custom_path(system, theme, folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    vector = svg_path(system, theme, folder)
    for target, data in ((path, png), (original_path(system, theme, folder), original),
                         (vector, svg.encode("utf-8") if svg else None)):
        if data is None:
            continue
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    if not svg:
        try:
            vector.unlink()
        except OSError:
            pass
    return path


def remove_custom(system: str, folder: Path | None = None) -> int:
    """Take the user's logos for a platform away (the bundled one, if there is one, shows again). Returns how many files went."""
    gone = 0
    for theme in ("", *THEMES):
        png = custom_path(system, theme, folder)
        for file in (png, original_path(system, theme, folder), svg_path(system, theme, folder)):
            try:
                file.unlink()
                gone += file is png
            except OSError:
                pass
    return gone


# ---- cutting a logo out of its background ------------------------------------------------------------------------------
# All of these work in place on a QImage's Format_ARGB32 bytes (`px`: blue, green, red, alpha for each pixel, as on every machine Distill
# runs on; `stride` is the bytes in a row), so they can be tested without Qt.
BG_NEAR = 26  # how far (largest difference in any one of red, green, blue) a pixel may be from the background colour to count as it
BG_SOFT = 44  # pixels this much further out, next to the background, are its soft edge: partly see-through, the more so the nearer they are
BG_EDGE_SHARE = 0.6  # the picture's outer edge has to be this much one colour, or it is not a logo on a plain background and is left alone


def _rgb(px: bytearray, stride: int, x: int, y: int) -> tuple[int, int, int]:
    o = y * stride + x * 4
    return px[o + 2], px[o + 1], px[o]


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def _knock_out(px: bytearray, width: int, height: int, stride: int, gone: bytearray, colour: tuple[int, int, int], near: int) -> bool:
    """Make the pixels marked in `gone` transparent, and fade the ones next to them that are nearly the same colour (the logo's soft edge)."""
    changed = False
    for y in range(height):
        for x in range(width):
            o = y * stride + x * 4 + 3
            if gone[y * width + x]:
                if px[o]:
                    px[o] = 0
                    changed = True
                continue
            if not px[o]:
                continue
            d = _distance(_rgb(px, stride, x, y), colour)
            if d >= near + BG_SOFT:
                continue
            if any(0 <= x + dx < width and 0 <= y + dy < height and gone[(y + dy) * width + x + dx]
                   for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                faded = max(0, min(255, (d - near) * 255 // BG_SOFT))
                if faded < px[o]:
                    px[o] = faded
                    changed = True
    return changed


def _flood(px: bytearray, width: int, height: int, stride: int, seeds: list[tuple[int, int]], colour: tuple[int, int, int], near: int) -> bytearray:
    """Marks (1) every pixel next to the seeds, and next to each other, that is within `near` of `colour`."""
    gone = bytearray(width * height)
    stack = [(x, y) for x, y in seeds if px[y * stride + x * 4 + 3] and _distance(_rgb(px, stride, x, y), colour) <= near]
    for x, y in stack:
        gone[y * width + x] = 1
    while stack:
        x, y = stack.pop()
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if (0 <= nx < width and 0 <= ny < height and not gone[ny * width + nx] and px[ny * stride + nx * 4 + 3]
                    and _distance(_rgb(px, stride, nx, ny), colour) <= near):
                gone[ny * width + nx] = 1
                stack.append((nx, ny))
    return gone


def remove_background(px: bytearray, width: int, height: int, stride: int) -> bool:
    """Make the plain background around a logo transparent. Only a background that touches the edge of the picture and is one colour (give
    or take JPEG's noise) is taken away, so a logo that already has transparency, or sits on a photo, is not touched; the same colour
    inside the logo (the hole of an 'O') stays (`remove_colour` is for that). Returns whether anything was changed."""
    if width < 8 or height < 8 or len(px) < stride * height:
        return False
    seethrough = sum(1 for i in range(0, width * height, 7) if px[(i // width) * stride + (i % width) * 4 + 3] < 250)
    if seethrough > width * height / 7 * 0.02:
        return False  # already cut out
    border = [(x, 0) for x in range(width)] + [(x, height - 1) for x in range(width)] + [(0, y) for y in range(1, height - 1)] \
        + [(width - 1, y) for y in range(1, height - 1)]
    colours = [_rgb(px, stride, x, y) for x, y in border]
    bg = tuple(sorted(c[i] for c in colours)[len(colours) // 2] for i in range(3))
    if sum(1 for c in colours if _distance(c, bg) <= BG_NEAR) < len(border) * BG_EDGE_SHARE:
        return False
    return _knock_out(px, width, height, stride, _flood(px, width, height, stride, border, bg, BG_NEAR), bg, BG_NEAR)


def remove_colour(px: bytearray, width: int, height: int, stride: int, x: int, y: int, tolerance: int = BG_NEAR, connected: bool = False) -> bool:
    """The editor's '-' click: make transparent every pixel of about the colour at (x, y), wherever it is in the picture (or only the area
    it is part of, `connected`). `tolerance` is how different a colour may be and still go. Returns whether anything changed."""
    if not (0 <= x < width and 0 <= y < height) or not px[y * stride + x * 4 + 3]:
        return False
    colour = _rgb(px, stride, x, y)
    if connected:
        gone = _flood(px, width, height, stride, [(x, y)], colour, tolerance)
    else:
        gone = bytearray(width * height)
        for yy in range(height):
            for xx in range(width):
                if px[yy * stride + xx * 4 + 3] and _distance(_rgb(px, stride, xx, yy), colour) <= tolerance:
                    gone[yy * width + xx] = 1
    return _knock_out(px, width, height, stride, gone, colour, tolerance)


def paint_circle(px: bytearray, original: bytes | bytearray, width: int, height: int, stride: int, cx: int, cy: int, radius: int,
                 restore: bool) -> bool:
    """The editor's brush: erase a round patch (make it transparent), or put back what the picture had there at the start (`original`)."""
    changed = False
    for y in range(max(0, cy - radius), min(height, cy + radius + 1)):
        for x in range(max(0, cx - radius), min(width, cx + radius + 1)):
            if (x - cx) ** 2 + (y - cy) ** 2 > radius * radius:
                continue
            o = y * stride + x * 4
            if restore:
                if px[o:o + 4] != original[o:o + 4]:
                    px[o:o + 4] = original[o:o + 4]
                    changed = True
            elif px[o + 3]:
                px[o + 3] = 0
                changed = True
    return changed


def content_box(px: bytes | bytearray, width: int, height: int, stride: int, threshold: int = 8) -> tuple[int, int, int, int] | None:
    """The smallest box (left, top, right, bottom: right and bottom are one past the last pixel) around everything that is not (nearly)
    transparent, or None for a picture with nothing in it. `px` is Format_ARGB32 bytes."""
    rows = [y for y in range(height) if max(px[y * stride + 3: y * stride + 4 * width: 4], default=0) > threshold]
    if not rows:
        return None
    columns = [0] * width
    for y in range(rows[0], rows[-1] + 1):
        for x, a in enumerate(px[y * stride + 3: y * stride + 4 * width: 4]):
            if a > columns[x]:
                columns[x] = a
    xs = [x for x, a in enumerate(columns) if a > threshold]
    return xs[0], rows[0], xs[-1] + 1, rows[-1] + 1


# ---- the magic brush --------------------------------------------------------------------------------------------------
MAGIC_PALETTE = 64  # colours kept from what was painted over (the most different ones): plenty for a flat logo, quick to compare with
MAGIC_SOFT = 0.12  # how wide, in the share of the way between the two kinds of colour, the see-through edge is


def disc(cx: int, cy: int, radius: int, width: int, height: int) -> list[tuple[int, int]]:
    """The pixels of a round brush dab, inside the picture."""
    return [(x, y) for y in range(max(0, cy - radius), min(height, cy + radius + 1)) for x in range(max(0, cx - radius), min(width, cx + radius + 1))
            if (x - cx) ** 2 + (y - cy) ** 2 <= radius * radius]


def _palette(px: bytes | bytearray, stride: int, points) -> list[tuple[int, int, int]]:
    """The colours at `points`, boiled down to a few distinct ones (JPEG noise makes a thousand shades of one colour)."""
    seen: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    for x, y in points:
        o = y * stride + x * 4
        rgb = (px[o + 2], px[o + 1], px[o])
        seen.setdefault((rgb[0] >> 3, rgb[1] >> 3, rgb[2] >> 3), rgb)
    colours = list(seen.values())
    if len(colours) > MAGIC_PALETTE:  # spread what is kept evenly over what there is, ordered by brightness
        colours.sort(key=lambda c: (c[0] * 3 + c[1] * 6 + c[2], c))
        colours = [colours[i * len(colours) // MAGIC_PALETTE] for i in range(MAGIC_PALETTE)]
    return colours


def _nearest(rgb: tuple[int, int, int], palette: list[tuple[int, int, int]]) -> float:
    return min(((rgb[0] - c[0]) ** 2 + (rgb[1] - c[1]) ** 2 + (rgb[2] - c[2]) ** 2 for c in palette), default=1e9) ** 0.5


def magic_alpha(px: bytes | bytearray, width: int, height: int, stride: int, background: list[tuple[int, int]], keep: list[tuple[int, int]],
                tolerance: int = BG_NEAR, connected: bool = False) -> bytearray:
    """The magic brush: for every pixel (width x height, one byte each) how much of it stays (0 = gone, 255 = stays), worked out from the
    colours painted over. `background` and `keep` are the pixels the brush went over with '-' and with '+'. A pixel goes where its colour is nearer
    the background colours than the logo's; with no '+' marks, where it is within `tolerance` of a background colour. A colour that is in both
    (the white of the box around a logo and the white of its letters) goes only where it joins the background that was painted over, as
    does everything when `connected` is set. `px` is Format_ARGB32 bytes; only its colours are read."""
    plane = bytearray(b"\xff" * (width * height))
    bg, kp = _palette(px, stride, background), _palette(px, stride, keep)
    if not bg:
        return plane
    tolerance = max(1, tolerance)
    shift = max(-0.2, min(0.3, (tolerance - BG_NEAR) / (120 - BG_NEAR) * 0.25))
    both = tolerance // 2 + 4  # a colour this near to one of each is in both
    verdict: dict[tuple[int, int, int], int] = {}  # colour -> 0 gone, 255 stays, 256 depends on where it is, or a see-through in between
    for y in range(height):
        row = y * stride
        for x in range(width):
            o = row + x * 4
            if px[o + 3] == 0:
                continue
            key = (px[o + 2] >> 2, px[o + 1] >> 2, px[o] >> 2)
            v = verdict.get(key)
            if v is None:
                rgb = (px[o + 2], px[o + 1], px[o])
                near_bg = _nearest(rgb, bg)
                if kp:
                    near_kp = _nearest(rgb, kp)
                    if near_bg <= both and near_kp <= both:
                        v = 256
                    else:
                        t = near_bg / (near_bg + near_kp) if near_bg + near_kp else 0.5
                        v = int(max(0.0, min(1.0, (t - (0.5 + shift)) / MAGIC_SOFT + 0.5)) * 255)
                else:
                    v = 0 if near_bg <= tolerance else int(min(255, (near_bg - tolerance) * 255 // BG_SOFT))
                verdict[key] = v
            plane[y * width + x] = 255 if v == 256 else v
    depends = bytearray(width * height)
    if kp:
        for y in range(height):
            for x in range(width):
                o = y * stride + x * 4
                key = (px[o + 2] >> 2, px[o + 1] >> 2, px[o] >> 2)
                if px[o + 3] and verdict.get(key) == 256:
                    depends[y * width + x] = 1
    if connected or any(depends):
        reach = bytearray(width * height)  # what joins the background that was painted over, through pixels that may go
        stack = [(x, y) for x, y in background if plane[y * width + x] == 0 or depends[y * width + x]]
        for x, y in stack:
            reach[y * width + x] = 1
        while stack:
            x, y = stack.pop()
            for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                i = ny * width + nx
                if 0 <= nx < width and 0 <= ny < height and not reach[i] and (plane[i] == 0 or depends[i]):
                    reach[i] = 1
                    stack.append((nx, ny))
        for i in range(width * height):
            if depends[i]:
                plane[i] = 0 if reach[i] else 255
            elif connected and plane[i] < 255 and not reach[i]:
                x, y = i % width, i // width
                if not any(0 <= x + dx < width and 0 <= y + dy < height and reach[(y + dy) * width + x + dx] for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                    plane[i] = 255  # a patch of the colour that does not join the background: part of the logo
    return plane


def apply_alpha(px: bytearray, base: bytes | bytearray, plane: bytearray, width: int, height: int, stride: int) -> None:
    """px = the picture `base` with each pixel's alpha cut down to the magic brush's `plane` (never more than `base` had)."""
    px[:] = base
    for y in range(height):
        for x in range(width):
            o = y * stride + x * 4 + 3
            a = plane[y * width + x]
            if a < px[o]:
                px[o] = a


# ---- clean edges: trim the pale outline, feather the rim, and give the rim the logo's own colours --------------------------
def _shift(plane: bytes, pw: int, dx: int, dy: int) -> bytes:
    """`plane` (rows `pw` wide, padded with a zero border so nothing wraps) moved by (dx, dy)."""
    n = dx + dy * pw
    if n == 0:
        return plane
    return (b"\x00" * n + plane[:-n]) if n > 0 else (plane[-n:] + b"\x00" * -n)


def _erode(plane: bytes, pw: int) -> bytes:
    """Each pixel becomes the smallest of itself and its four neighbours: an opaque shape loses a one-pixel rim."""
    out = bytes(map(min, plane, _shift(plane, pw, 1, 0)))
    out = bytes(map(min, out, _shift(plane, pw, -1, 0)))
    out = bytes(map(min, out, _shift(plane, pw, 0, 1)))
    return bytes(map(min, out, _shift(plane, pw, 0, -1)))


def _blur(plane: bytes, pw: int) -> bytes:
    """A 3 x 3 average (a one-pixel soft edge): across, then down."""
    across = bytes(map(lambda a, b, c: (a + b + c) // 3, _shift(plane, pw, 1, 0), plane, _shift(plane, pw, -1, 0)))
    return bytes(map(lambda a, b, c: (a + b + c) // 3, _shift(across, pw, 0, 1), across, _shift(across, pw, 0, -1)))


def _curve(low: int, high: int) -> bytes:
    """A lookup table that turns a blurred edge back into a short, smooth one (smoothstep between `low` and `high`)."""
    table = bytearray(256)
    for v in range(256):
        t = min(1.0, max(0.0, (v - low) / max(1, high - low)))
        table[v] = round(t * t * (3 - 2 * t) * 255)
    return bytes(table)


def clean_edges(px: bytearray, width: int, height: int, stride: int, trim: int = 1, feather: int = 1) -> bool:
    """Tidy the rim of a cut-out logo, in place (`px` is Format_ARGB32 bytes):
    1. `trim` pixels are taken off the outside, which is where a pale or dark fringe from the old background sits;
    2. the rim is feathered (`feather` soft pixels, then pulled in again so it stays crisp, not smudged);
    3. every rim pixel is given the colour of the nearest solid pixel inside the logo, so no trace of the old background's colour is left.
    Returns whether anything changed. Pure Python on whole rows, so a 600-pixel logo takes well under a second."""
    if width < 4 or height < 4 or len(px) < stride * height or (trim <= 0 and feather <= 0):
        return False
    pw = width + 2
    alpha = bytearray(pw * (height + 2))
    for y in range(height):
        alpha[(y + 1) * pw + 1:(y + 1) * pw + 1 + width] = px[y * stride + 3:y * stride + width * 4:4]
    before = bytes(alpha)
    plane = before
    for _ in range(max(0, trim)):
        plane = _erode(plane, pw)
    if feather > 0:
        for _ in range(feather):
            plane = _blur(plane, pw)
        plane = bytes(map(min, plane.translate(_curve(60, 200)), before))  # never more than the picture had
    if plane == before:
        return False
    # the colours: solid pixels well inside the shape (`inner`) are the truth; the rim copies the nearest of them
    solid = plane.translate(bytes([0] * 250 + [1] * 6))
    inner = solid
    for _ in range(max(1, trim + feather)):
        inner = bytes(map(min, inner, _shift(solid, pw, 1, 0)))
        inner = bytes(map(min, inner, _shift(solid, pw, -1, 0)))
        inner = bytes(map(min, inner, _shift(solid, pw, 0, 1)))
        inner = bytes(map(min, inner, _shift(solid, pw, 0, -1)))
        solid = inner
    from itertools import compress
    shrunk = bytes(map(min, inner, _shift(inner, pw, 1, 0)))
    shrunk = bytes(map(min, shrunk, _shift(inner, pw, -1, 0), _shift(inner, pw, 0, 1), _shift(inner, pw, 0, -1)))
    rim = bytes(map(lambda a, b: 1 if a and not b else 0, inner, shrunk))  # the solid pixels that touch something less solid
    colour: dict[int, tuple[int, int, int]] = {}
    frontier = list(compress(range(len(rim)), rim))
    for i in frontier:
        o = (i // pw - 1) * stride + (i % pw - 1) * 4
        colour[i] = (px[o], px[o + 1], px[o + 2])
    while frontier:  # spread outward one pixel at a time, so each rim pixel takes the colour of the nearest solid pixel
        nxt: list[int] = []
        for i in frontier:
            c = colour[i]
            for n in (i + 1, i - 1, i + pw, i - pw):
                if n not in colour and plane[n] and not inner[n]:
                    colour[n] = c
                    nxt.append(n)
        frontier = nxt
    for y in range(height):  # the new see-through plane, a row at a time
        px[y * stride + 3:y * stride + width * 4:4] = plane[(y + 1) * pw + 1:(y + 1) * pw + 1 + width]
    for i, c in colour.items():
        if not inner[i]:
            o = (i // pw - 1) * stride + (i % pw - 1) * 4
            px[o], px[o + 1], px[o + 2] = c
    return True


# ---- crisp: trace the logo's shapes as a vector (the vtracer package, optional) -----------------------------------------
def vectorizer_available() -> bool:
    """Whether the vtracer package (pip install vtracer) is there to trace with."""
    try:
        import vtracer  # noqa: F401
    except ImportError:
        return False
    return True


def vectorize_svg(png: bytes) -> str:
    """The shapes in a PNG logo as an SVG document (flat colours, smooth curves, small specks dropped). Raises ImportError without
    vtracer, and whatever vtracer raises for a picture it cannot read."""
    import vtracer
    options = dict(hierarchical="stacked", mode="spline", filter_speckle=4, color_precision=6,
                   layer_difference=16, corner_threshold=60, length_threshold=4.0, max_iterations=10,
                   splice_threshold=45, path_precision=3)
    if hasattr(vtracer, "convert_bytes"):  # vtracer 1.0 moved options to Config
        config = vtracer.Config(clustering="color-cluster", **options)
        return vtracer.convert_bytes(png, config=config, format="png")
    return vtracer.convert_raw_image_to_svg(png, img_format="png", colormode="color", **options)


# ---- the choice -------------------------------------------------------------------------------------------------------
def find_logo(system: str, dark: bool, names: tuple[str, ...] = (), *, custom: Path | None = None, bundled: Path | None = None) -> Path | None:
    """The file to draw for a platform on the dark or the light theme, or None where nothing fits (the name is shown in text instead).
    `names` are other names the caller knows the platform by (LaunchBox's, say)."""
    theme, other = ("on-dark", "on-light") if dark else ("on-light", "on-dark")
    mine = custom_logos(system, custom) if system else {}
    if theme in mine:
        return mine[theme]
    if "" in mine:
        return mine[""]
    if system:
        for t in (theme, other):  # downloaded ones stand in front of the bundled set
            if (path := repo_path(system, t, custom)).is_file():
                return path
        for t in (theme, other):
            if (path := logo_set(t, bundled).find(system, names)) is not None:
                return path
    return mine.get(other)
