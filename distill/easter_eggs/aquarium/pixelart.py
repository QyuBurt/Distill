"""Pixel art made from maths (no Qt, no image files): fish, eggs, pearls, a crab, the squid, small icons and a digit font.

A Sprite is a grid of cells, each None (empty) or an (r, g, b, a) colour. Sprites get a one-cell white "sticker" outline and a darker
edge inside, which is what gives the whole tank its look. The Qt side only turns a Sprite into a pixmap and draws it at PIX screen pixels
a cell. Everything is the same every time it is made (hash-based patterns, no random calls), so it can be cached and tested."""
from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass

from . import shapes

PIX = 3  # screen pixels per cell
RGBA = tuple[int, int, int, int]
WHITE: RGBA = (255, 255, 255, 255)
INK: RGBA = (24, 28, 52, 255)


@dataclass
class Sprite:
    w: int
    h: int
    cells: list[list[RGBA | None]]

    def get(self, x: int, y: int) -> RGBA | None:
        return self.cells[y][x] if 0 <= x < self.w and 0 <= y < self.h else None

    def bgra(self, scale: int = PIX) -> bytes:
        """Raw pixels for a Qt ARGB32 image (on little-endian: B, G, R, A), every cell blown up to scale x scale."""
        out = bytearray()
        clear = bytes(4)
        for row in self.cells:
            line = bytearray()
            for c in row:
                line += (bytes((c[2], c[1], c[0], c[3])) if c else clear) * scale
            out += bytes(line) * scale
        return bytes(out)


def rgb(h: float, s: float, l: float, a: int = 255) -> RGBA:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return int(r * 255), int(g * 255), int(b * 255), a


def shade(c: RGBA, k: float) -> RGBA:
    """Darker for k < 1, lighter for k > 1."""
    if k <= 1:
        return int(c[0] * k), int(c[1] * k), int(c[2] * k), c[3]
    t = k - 1
    return int(c[0] + (255 - c[0]) * t), int(c[1] + (255 - c[1]) * t), int(c[2] + (255 - c[2]) * t), c[3]


def _hash(x: int, y: int, seed: int) -> int:
    n = (x * 374761393 + y * 668265263 + seed * 2147483647) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return n ^ (n >> 16)


def _blank(w: int, h: int) -> list[list[RGBA | None]]:
    return [[None] * w for _ in range(h)]


def finish(cells: list[list[RGBA | None]], outline: bool = True, edge: float = 0.62) -> Sprite:
    """Darken the inside edge of every shape and wrap the whole thing in a one-cell white outline (the canvas grows by one all round)."""
    h, w = len(cells), len(cells[0])
    padded = _blank(w + 2, h + 2)
    for y in range(h):
        for x in range(w):
            padded[y + 1][x + 1] = cells[y][x]
    src = [row[:] for row in padded]
    W, H = w + 2, h + 2
    for y in range(H):
        for x in range(W):
            c = src[y][x]
            if c is None:
                if outline and any(src[yy][xx] is not None for yy in range(max(0, y - 1), min(H, y + 2)) for xx in range(max(0, x - 1), min(W, x + 2))):
                    padded[y][x] = WHITE
            elif any(src[yy][xx] is None for xx, yy in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)) if 0 <= xx < W and 0 <= yy < H):
                padded[y][x] = shade(c, edge)
    return Sprite(W, H, padded)


# ---- fish ----------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Shape:
    length: int  # adult length in cells (the whole fish, tail included)
    yscale: float  # how tall against the model's chubby proportions: 1.0 is round, below that is slimmer


SHAPES = {
    "guppy": Shape(30, 1.0),
    "tetra": Shape(27, 0.85),
}


def _palette(variant: str, hue: float, fin_hue: float, accent_hue: float, sulk: float = 0.0) -> dict[str, RGBA]:
    if variant == "golden":
        body, fin, belly, dark, spot = rgb(0.115, 0.92, 0.56), rgb(0.08, 0.95, 0.52), rgb(0.14, 0.9, 0.8), rgb(0.07, 0.9, 0.4), rgb(0.16, 1.0, 0.72)
    elif variant == "ghost":
        body, fin, belly, dark, spot = rgb(0.55, 0.45, 0.8), rgb(0.62, 0.55, 0.78), rgb(0.5, 0.3, 0.93), rgb(0.66, 0.4, 0.6), rgb(0.48, 0.7, 0.9)
    else:
        body, fin, belly = rgb(hue, 0.72, 0.56), rgb(fin_hue, 0.8, 0.5), rgb(hue + 0.02, 0.6, 0.78)
        dark, spot = rgb(accent_hue, 0.72, 0.34), rgb(accent_hue, 0.85, 0.66)
    if sulk > 0:  # hungry fish fade: the cue to feed them
        grey = lambda c: tuple(int(c[i] + (150 - c[i]) * 0.5 * sulk) for i in range(3)) + (255,)  # noqa: E731
        body, fin, belly, dark, spot = grey(body), grey(fin), grey(belly), grey(dark), grey(spot)
    return {"body": body, "fin": fin, "belly": belly, "dark": dark, "spot": spot}


HATS = {
    1: (["..RRRR..", ".RrrrrR.", ".rrrrrr.", "dddddddd", "bbbbbbbbbb"], {"R": (255, 120, 120, 255), "r": (220, 60, 70, 255), "d": (120, 30, 50, 255), "b": (190, 45, 60, 255)}),
    2: (["y..y..y", "yyyyyyy", "yoyyyoy", "yyyyyyy"], {"y": (255, 214, 90, 255), "o": (230, 120, 60, 255)}),
}


def fish_sprite(species: str, variant: str, hue: float, pattern: int, growth: float, frame: int, sulk: float = 0.0,
                fin_hue: float | None = None, accent_hue: float | None = None, tail: int = 0, dorsal: int = 0, hat: int = 0) -> Sprite:
    """One sleek, bean-bodied fish facing right (as in the game), built from the vector parts in shapes.py and coloured here: back, flank and
    belly dithered where they meet, then one of four markings (0 blotches, 1 a neon mesh, 2 wavy contour lines, 3 a stripe along the back
    with bands) - the tetra keeps its neon stripe. `growth` 0..1 sizes it (a fry is about 60% of an adult); `frame` 0..3 is the tail beat;
    `tail` and `dorsal` pick the fin shapes (shapes.TAILS / DORSALS); `fin_hue` and `accent_hue` colour the fins and the markings; `hat` is 0
    for none or 1, 2 for a small red hat or a crown."""
    shape = SHAPES[species]
    long_ = max(14, round(shape.length * (0.6 + 0.4 * max(0.0, min(1.0, growth)))))
    w, h, g = shapes.fish_grids(shapes.TAILS[tail % 3], shapes.DORSALS[dorsal % 3], frame % 4, long_, shape.yscale)
    pal = _palette(variant, hue, hue + 0.07 if fin_hue is None else fin_hue, hue + 0.12 if accent_hue is None else accent_hue, sulk)
    cells = _blank(w, h)

    def on(part: str, x: int, y: int) -> bool:
        return 0 <= x < w and 0 <= y < h and g[part][y][x]

    def edge(part: str, x: int, y: int) -> bool:
        return any(not on(part, xx, yy) for xx, yy in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)))

    for y in range(h):  # the fins, behind the body: rays along them
        for x in range(w):
            for part in ("tail", "dorsal", "pelvic"):
                if g[part][y][x]:
                    c = pal["fin"]
                    if (x + y // 2) % 3 == 0:
                        c = shade(c, 0.84)
                    elif (x + y) % 5 == 0:
                        c = shade(c, 1.2)
                    cells[y][x] = c
    dark_belly = pattern % 4 in (1, 2)  # some are pale underneath, some dark, as in the game
    for y in range(h):
        for x in range(w):
            if not g["body"][y][x]:
                continue
            mx, my = shapes.to_model(x, y, long_, shape.yscale)
            t = (my + 19) / 40.0  # 0 at the back, 1 at the belly
            u = (mx + 41) / 91.0  # 0 at the tail end of the body, 1 at the nose
            dy = my / 19.0
            odd = (x + y) % 2
            belly = shade(pal["body"], 0.62) if dark_belly else pal["belly"]
            c = pal["body"]
            if t < 0.26 or (t < 0.34 and odd):
                c = shade(pal["body"], 0.8)
            elif t > 0.68 or (t > 0.6 and not odd):
                c = belly
            m = pattern % 4
            if m == 0 and _hash(x // 2, y // 2, 7) % 5 == 0 and dy < 0.7 and 0.05 < u < 0.9:
                c = pal["dark"]  # blotches
            elif m == 1 and 0.12 < u < 0.88 and abs(dy) < 0.85 and ((mx * 0.55 + my) % 10 < 1.7 or (mx * 0.55 - my) % 10 < 1.7):
                c = pal["spot"]  # a neon mesh
            elif m == 2:
                if abs((my - 4.5 * math.sin(mx * 0.2)) % 8) < 1.3 and 0.1 < u < 0.92 and dy > -0.5:
                    c = shade(pal["body"], 1.35)  # wavy contour lines
                if dy < -0.62:
                    c = pal["spot"]
            elif m == 3:
                if -0.88 < dy < -0.5 and 0.1 < u < 0.95:
                    c = pal["spot"]  # a stripe along the back
                elif 0.1 < u < 0.55 and int((mx + 41) // 9) % 2 == 0 and dy > 0.1:
                    c = pal["dark"]
            if species == "tetra" and variant == "common" and 0.1 < u < 0.95:
                if -0.45 < dy < -0.05:
                    c = (70, 235, 255, 255)  # the neon stripe
                elif dy >= -0.05 and u < 0.6:
                    c = (255, 70, 70, 255)
            if -0.95 < dy < -0.62 and 0.2 < u < 0.8 and x % 2 == 0:
                c = shade(c, 1.18)  # a shine along the back
            if 29.0 < mx < 31.6 and abs(dy) < 0.8:
                c = shade(c, 0.74)  # the gill line
            cells[y][x] = c
    for y in range(h):  # where the body meets a fin it gets a darker rim
        for x in range(w):
            if g["body"][y][x] and edge("body", x, y) and cells[y][x] is not None:
                cells[y][x] = shade(cells[y][x], 0.66)
    for y in range(h):  # the side fin, over the body
        for x in range(w):
            if g["pectoral"][y][x]:
                cells[y][x] = shade(pal["fin"], 0.72 if edge("pectoral", x, y) else (1.12 if (x + y) % 4 == 0 else 1.0))
    eye = [(x, y) for y in range(h) for x in range(w) if g["eye"][y][x]]
    if len(eye) < 2:  # a small fry still gets an eye you can see
        ex = round((33 + 41) / 91.0 * long_ * 0.95)
        ey = round(h * 0.36)
        eye = [(ex, ey), (ex + 1, ey)]
    for x, y in eye:
        cells[y][x] = pal["belly"] if len(eye) >= 3 else INK  # a pale patch with a dark dot at the front, as in the game
    front = max(eye, key=lambda c: (c[0], -c[1]))
    cells[front[1]][front[0]] = INK
    if hat in HATS:
        rows, hp = HATS[hat]
        hw = len(rows[-1])
        topy = min((y for y in range(h) for x in range(w) if g["body"][y][x] and x > w * 0.55), default=0)
        hx = round(long_ * 0.62) - hw // 2
        hy = topy - len(rows) + 1
        for yy, row in enumerate(rows):
            for xx, ch in enumerate(row):
                if ch in hp and 0 <= hx + xx < w and 0 <= hy + yy < h:
                    cells[hy + yy][hx + xx] = hp[ch]
    return finish(cells)


# ---- egg, pearl, gem, pellet ------------------------------------------------------------------------------------------------
def egg_sprite(hue: float) -> Sprite:
    cells = _blank(7, 8)
    for y in range(8):
        for x in range(7):
            dx, dy = (x + 0.5 - 3.5) / 3.5, (y + 0.5 - 4.2) / 4.0
            if dx * dx + dy * dy <= 1.0:
                cells[y][x] = rgb(hue, 0.3, 0.88)
    for x, y in ((2, 3), (4, 3), (3, 5), (5, 5), (2, 6)):
        if cells[y][x]:
            cells[y][x] = rgb(hue, 0.6, 0.6)
    if cells[1][2]:
        cells[1][2] = WHITE
    return finish(cells)


def pearl_sprite(shine: int = 0) -> Sprite:
    cells = _blank(5, 5)
    for y in range(5):
        for x in range(5):
            if (x - 2) ** 2 + (y - 2) ** 2 <= 5:
                cells[y][x] = (236, 220, 250, 255)
    cells[1][1] = WHITE
    if shine % 2:
        cells[1][2] = WHITE
        cells[2][1] = WHITE
    cells[3][3] = (200, 170, 235, 255)
    cells[3][2] = (170, 230, 245, 255)  # a pink and a blue gleam, as pearls have
    cells[2][3] = (250, 200, 230, 255)
    return finish(cells)


def gem_sprite() -> Sprite:
    """The green faceted gem that is the counter's icon."""
    rows = ["..###..", ".#####.", "#######", "#######", "#######", ".#####.", "..###.."]
    cells = _blank(7, 7)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "#":
                light = (x + y) < 6  # lit from the top left
                cells[y][x] = (150, 255, 205, 255) if (x + y) < 4 else ((70, 215, 140, 255) if light else (35, 150, 105, 255))
    cells[1][2] = WHITE
    cells[2][1] = (210, 255, 230, 255)
    cells[4][4] = (25, 120, 90, 255)
    return finish(cells)


def pellet_sprite() -> Sprite:
    cells = _blank(2, 2)
    cells[0][0] = (255, 205, 130, 255)
    cells[0][1] = (226, 160, 84, 255)
    cells[1][0] = (226, 160, 84, 255)
    cells[1][1] = (190, 120, 60, 255)
    return finish(cells)


# ---- helpers: crab, squid ----------------------------------------------------------------------------------------------------
def crab_sprite(frame: int, snip: bool = False) -> Sprite:
    body = (236, 96, 72, 255)
    dark = (176, 60, 52, 255)
    cells = _blank(13, 8)
    for y in range(2, 7):
        for x in range(3, 10):
            if (x - 6) ** 2 / 9.0 + (y - 4.5) ** 2 / 5.0 <= 1.0:
                cells[y][x] = body
    for i, x in enumerate((2, 4, 8, 10)):  # legs, alternating with the frame
        cells[7][x] = dark if (i + frame) % 2 else body
    open_ = snip and frame % 2 == 0  # claws open and shut while cutting
    for x, dx in ((1, 1), (11, -1)):
        cells[2][x] = body
        cells[3][x] = body
        cells[3][x + dx] = body
        cells[0 if open_ else 1][x] = body
        cells[1][x] = body
    cells[3][5] = INK
    cells[3][7] = INK
    return finish(cells)


def heart_sprite() -> Sprite:
    rows = [".##.##.", "#######", "#######", ".#####.", "..###..", "...#..."]
    cells = _blank(7, 6)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "#":
                cells[y][x] = (255, 90, 130, 255) if (x + y) % 4 else (255, 150, 175, 255)
    return finish(cells)


def bubble_sprite() -> Sprite:
    rows = [".###.", "#...#", "#..##", "#...#", ".###."]
    cells = _blank(5, 5)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch == "#":
                cells[y][x] = (210, 240, 255, 255)
    return finish(cells, edge=1.0)


# ---- small icons for the HUD -----------------------------------------------------------------------------------------------
def icon(name: str) -> Sprite:
    D, W_ = (46, 36, 76, 255), (245, 235, 215, 255)
    maps = {
        "fish": (["..........", "..ooooo.o.", ".obbbbboob", "obbebbbbbo", ".obbbbboob", "..ooooo.o."], {"o": (40, 40, 90, 255), "b": (255, 190, 70, 255), "e": WHITE}),
        "can": (["...rrr...", ".ooooooo.", "oGGGGGGGo", "oggggggGo", "ogggyygGo", "oggyyyygo", "ogggyygGo", "oggggggGo", "oGGGGGGGo", ".ooooooo."],
                {"o": D, "G": (120, 230, 160, 255), "g": (50, 170, 110, 255), "y": (255, 205, 80, 255), "r": (230, 70, 80, 255)}),
        "jar": (["..ooooo..", ".oLLLLLo.", ".opppppo.", "oppgggppo", "opgegegpo", "oppgggppo", ".opppppo.", "..ooooo.."],
                {"o": D, "L": (190, 150, 240, 255), "p": (120, 70, 170, 255), "g": (130, 235, 150, 255), "e": (30, 30, 60, 255)}),
        "spool": ([".oooooo.", "oppppppo", ".oPPPPo.", ".orrrro.", ".orrrro.", ".oPPPPo.", "oppppppo", ".oooooo."],
                  {"o": D, "p": (110, 100, 200, 255), "P": (80, 70, 160, 255), "r": (230, 60, 90, 255)}),
        "info": (["..ooooo..", ".obbbbbo.", "obbbwbbbo", "obbbbbbbo", "obbbwbbbo", "obbbwbbbo", "obbbwbbbo", ".obbbbbo.", "..ooooo.."],
                 {"o": D, "b": (80, 160, 235, 255), "w": WHITE}),
        "tub": ([".ooooooo.", ".owwwwwo.", "owwpwpwwo", "owpwwpwwo", "owwwpwpwo", "owpwwwwwo", ".ooooooo."],
                {"o": D, "w": (200, 230, 250, 255), "p": (255, 170, 80, 255)}),
        "clock": (["..ooooo..", ".owwwwwo.", "owwwxwwwo", "owwwxwwwo", "owwwxxxwo", "owwwwwwwo", ".owwwwwo.", "..ooooo.."],
                  {"o": D, "w": W_, "x": (255, 70, 110, 255)}),
        "sprout": (["...g.g...", "..ggggg..", "...ggg...", "....g....", "..bbbbb..", "..bbbbb..", "...bbb..."],
                   {"g": (90, 225, 140, 255), "b": (170, 105, 70, 255)}),
        "speaker": (["...o....", "..oo.o..", "ooooo.o.", "ooooo.o.", "ooooo.o.", "..oo.o..", "...o...."], {"o": (255, 206, 110, 255)}),
    }
    rows, pal = maps[name]
    w = max(len(r) for r in rows)
    cells = _blank(w, len(rows))
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch in pal:
                cells[y][x] = pal[ch]
    return finish(cells, edge=0.9)


# ---- digits ------------------------------------------------------------------------------------------------------------------
FONT = {
    "0": ["###", "#.#", "#.#", "#.#", "###"], "1": [".#.", "##.", ".#.", ".#.", "###"], "2": ["###", "..#", "###", "#..", "###"],
    "3": ["###", "..#", "###", "..#", "###"], "4": ["#.#", "#.#", "###", "..#", "..#"], "5": ["###", "#..", "###", "..#", "###"],
    "6": ["###", "#..", "###", "#.#", "###"], "7": ["###", "..#", ".#.", ".#.", ".#."], "8": ["###", "#.#", "###", "#.#", "###"],
    "9": ["###", "#.#", "###", "..#", "###"], "+": ["...", ".#.", "###", ".#.", "..."], "x": ["...", "#.#", ".#.", "#.#", "..."],
    "!": [".#.", ".#.", ".#.", "...", ".#."], "/": ["..#", "..#", ".#.", "#..", "#.."], "-": ["...", "...", "###", "...", "..."],
}


def text_sprite(text: str, color: RGBA = WHITE) -> Sprite:
    """Chunky 3x5 text (digits and a few signs), white inside, dark outline: the same look as the counters in the tank."""
    glyphs = [FONT[ch] for ch in text if ch in FONT]
    if not glyphs:
        return Sprite(1, 1, [[None]])
    w = len(glyphs) * 4 - 1
    cells = _blank(w, 5)
    for i, g in enumerate(glyphs):
        for y, row in enumerate(g):
            for x, ch in enumerate(row):
                if ch == "#":
                    cells[y][i * 4 + x] = color
    return finish_dark(cells)


def finish_dark(cells: list[list[RGBA | None]]) -> Sprite:
    h, w = len(cells), len(cells[0])
    out = _blank(w + 2, h + 2)
    for y in range(h):
        for x in range(w):
            if cells[y][x]:
                out[y + 1][x + 1] = cells[y][x]
    for y in range(h + 2):
        for x in range(w + 2):
            if out[y][x] is None and any(0 <= yy < h + 2 and 0 <= xx < w + 2 and out[yy][xx] is not None and out[yy][xx] != INK
                                         for yy in (y - 1, y, y + 1) for xx in (x - 1, x, x + 1)):
                out[y][x] = INK
    return Sprite(w + 2, h + 2, out)
