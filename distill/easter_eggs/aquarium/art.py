"""Everything in the tank is drawn here, live, from the simulation's state: pixel art made by pixelart.py (or, with catalog.RENDER_STYLE =
"vector", smooth QPainterPath shapes from vector_art.py), nothing loaded from disk. Every thing is drawn through a transform that carries its
squash-and-stretch, so a poke, a chomp or a landing bends the sprite and springs it back. Nothing here changes the game."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from . import catalog as C
from . import sprites, vector_art
from .motion import Particle, VerletChain
from .pixelart import PIX
from .tank import Crab, Fish, Hit, Pearl, Pellet, Stalk, Tank

NO_PEN = Qt.PenStyle.NoPen


def _fl(*flags) -> int:
    """Qt flags as the plain number drawText wants (PySide6's flags are enums, which cannot be added up directly)."""
    out = 0
    for f in flags:
        out |= int(getattr(f, "value", f))
    return out


def _cell(v: float) -> int:
    """Snap to the sprite grid, so everything lines up as pixels."""
    return int(v // PIX) * PIX


def _vector() -> bool:
    return C.RENDER_STYLE == "vector"


def paint_snow(p: QPainter, tank: Tank) -> None:
    p.setPen(NO_PEN)
    p.setBrush(QColor(255, 255, 255, 210))
    for x, y in tank.snow():
        p.drawRect(_cell(x), _cell(y), PIX, PIX)


# ---- seaweed ---------------------------------------------------------------------------------------------------------
def paint_stalk(p: QPainter, tank: Tank, s: Stalk, hover: Hit | None) -> None:
    pts = tank.stalk_points(s)
    cut_from = hover.k if (hover is not None and hover.kind == "stalk" and hover.ref is s) else None
    n = max(1, len(pts) - 1)
    if _vector():
        if len(pts) >= 2:
            for i in range(len(pts) - 1):
                f = i / n
                col = QColor(255, 244, 170) if (cut_from is not None and i >= cut_from) else QColor(int(50 + 60 * f), int(185 + 50 * f), int(110 + 40 * f))
                p.setPen(QPen(col, 7.0 - 3.5 * f, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(*pts[i]), QPointF(*pts[i + 1]))
        return
    p.setPen(NO_PEN)
    for i in range(len(pts) - 1):
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        f = i / n
        steps = max(1, int(math.hypot(x1 - x0, y1 - y0) // PIX))
        for j in range(steps):
            t = j / steps
            x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            if cut_from is not None and i >= cut_from:  # what a click here would cut lights up
                col = QColor(255, 244, 170)
            elif (j + i) % 3 == 0:
                col = QColor(int(120 + 70 * f), 255, int(180 + 30 * f))
            else:
                col = QColor(int(50 + 60 * f), int(200 + 40 * f), int(120 + 40 * f))
            wide = 2 if i < 2 else 1
            p.fillRect(_cell(x) - PIX, _cell(y), PIX, PIX, QColor(255, 255, 255, 70))  # a pale edge, as the strands in the game have
            p.fillRect(_cell(x), _cell(y), PIX * wide, PIX, col)
        if i % 2 == 1 and cut_from is None:  # a small leaf, alternating sides
            side = 1 if (i // 2) % 2 == 0 else -1
            lx, ly = _cell(x1) + side * PIX * 2, _cell(y1)
            p.fillRect(lx, ly, PIX, PIX, QColor(130, 255, 190))
            p.fillRect(lx + side * PIX, ly - PIX, PIX, PIX, QColor(90, 225, 150))
    if len(pts) >= 2 and int(s.length) >= C.CRAB_TRIM_AT and int(tank.time * 3 + s.phase) % 2 == 0:  # tall enough to cut: the tip blinks
        tx, ty = pts[-1]
        p.fillRect(_cell(tx), _cell(ty) - PIX, PIX, PIX, QColor(255, 255, 255))
    elif len(pts) < 2:  # a sprout
        p.fillRect(_cell(pts[0][0]), _cell(pts[0][1]) - PIX, PIX, PIX * 2, QColor(120, 240, 170))


# ---- fish and eggs -------------------------------------------------------------------------------------------------------
def _fish_colours(f: Fish) -> tuple[QColor, QColor, QColor]:
    s = 0.72 * (1 - 0.5 * max(0.0, min(1.0, (f.hunger - C.SULK_AT) / (1 - C.SULK_AT))))  # a hungry fish fades
    if f.variant == "golden":
        return QColor.fromHslF(0.115, 0.9, 0.56), QColor.fromHslF(0.08, 0.95, 0.52), QColor.fromHslF(0.14, 0.9, 0.82)
    return QColor.fromHslF(f.hue % 1.0, s, 0.56), QColor.fromHslF(f.fin_hue % 1.0, s + 0.05, 0.54), QColor.fromHslF((f.hue + 0.02) % 1.0, s * 0.6, 0.86)


def paint_fish(p: QPainter, tank: Tank, f: Fish) -> None:
    sx, sy = f.squash.scale
    if f.egg > 0:
        pm = sprites.egg(f)
        wobble = round(math.sin(tank.time * 14) * 2) if f.egg < 5.0 else 0  # it rocks as it is about to hatch
        p.save()
        p.translate(round(f.x) + wobble, round(f.y))
        p.scale(sx, sy)
        p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
        p.restore()
        return
    speed = math.hypot(f.vx, f.vy)
    tilt = max(-25.0, min(25.0, math.degrees(math.atan2(f.vy, abs(f.vx) + 25))))
    p.save()
    p.translate(round(f.x), round(f.y + math.sin(f.phase * 1.7) * 2))  # a gentle bob
    p.scale(f.dir * sx, sy)  # drawn facing right; the squash is the springy scale
    p.rotate(tilt)
    if _vector():
        body, fin, belly = _fish_colours(f)
        spec = C.SPECIES[f.species]
        k = spec.length * tank.fish_scale(f) / 105.0
        vector_art.draw_modular_fish(p, QPointF(0, 0), k, True, body, fin, belly, ("fork", "fan", "point")[f.tail % 3],
                                     ("none", "bump", "fin")[f.dorsal % 3], f.phase * (2.0 + speed / 40))
    else:
        pm = sprites.fish(f, int(f.phase * (1.1 + speed / 60)))
        p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
    p.restore()


def paint_pearl(p: QPainter, tank: Tank, c: Pearl, hover: Hit | None) -> None:
    pm = sprites.pearl(int(tank.time * 2 + c.phase))
    lost_soon = c.on_floor > C.PEARL_FLOOR_LIFE * 0.6  # it blinks before it is lost
    if lost_soon and int(tank.time * 6) % 2:
        return
    x, y = round(c.x) - pm.width() // 2, round(c.y) - pm.height() // 2
    if hover is not None and hover.kind == "pearl" and hover.ref is c:
        p.setPen(QPen(QColor(255, 255, 255, 220), 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(x - 3, y - 3, pm.width() + 6, pm.height() + 6)
    p.drawPixmap(x, y, pm)


def paint_pellet(p: QPainter, pl: Pellet) -> None:
    pm = sprites.pellet()
    p.save()
    p.translate(round(pl.x), round(pl.y))
    p.scale(max(0.01, pl.scale.x), max(0.01, pl.scale.x))  # it pops in
    p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
    p.restore()


def paint_crab(p: QPainter, tank: Tank, c: Crab) -> None:
    snip = c.state == "snip"
    pm = sprites.crab(int(c.x / 6) if c.state != "snip" else int(tank.time * 10), snip)
    sx, sy = c.squash.scale
    p.save()
    p.translate(round(c.x), round(tank.floor_y) - pm.height() // 2 - round(max(0.0, c.hop.x)))  # it hops
    p.scale((c.dir if c.dir else 1.0) * sx, sy)
    p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
    p.restore()


# ---- the shopkeeper: his hole, the square, his arms and his wares ---------------------------------------------------------------
def paint_hole(p: QPainter, tank: Tank) -> None:
    """Him, under the lifted square: a plain black block with a white edge and two red bar eyes near the bottom, as in the game. (The square
    is drawn over him, so only the gap shows until it is shifted right away.)"""
    sq = tank.squid
    if not sq.visible:
        return
    x, y, s = sq.rect  # type: ignore[misc]
    t = tank.time
    p.save()
    p.setPen(QPen(QColor(255, 255, 255), 3))
    p.setBrush(QColor(0, 0, 0))
    p.drawRoundedRect(QRectF(x, y, s, s), 12, 12)
    blink = (t % 4.3) > 4.18
    wake = 1.0 + (0.18 if sq.hover == "squid" else 0.0)  # his eyes widen when the pointer is on him
    ew, eh = s * 0.22 * wake, s * 0.075 * wake
    ey = y + s - s * 0.17 - (1.0 - min(1.0, max(0.0, sq.peek.x))) * s * 0.06
    p.setPen(NO_PEN)
    sx, sy = sq.squash.scale
    for cx in (x + s * 0.30, x + s * 0.70):
        h = eh * (0.22 if blink else 1.0) * sy
        w = ew * sx
        p.setBrush(QColor(226, 34, 58))
        p.drawRect(QRectF(cx - w / 2, ey - h / 2, w, h))
        p.setBrush(QColor(255, 84, 98))  # a lighter top edge
        p.drawRect(QRectF(cx - w / 2, ey - h / 2, w, max(1.0, h * 0.33)))
    p.restore()


def paint_tile(p: QPainter, tank: Tank, tile) -> None:
    """The square itself: a picture of that part of the window, with soft rounded corners and a thin white edge, lifted and tipped, with a soft
    shadow falling to its lower left, so it looks like a piece of Distill he has pushed up out of the way."""
    sq = tank.squid
    if not sq.visible:
        return
    x, y, s = sq.rect  # type: ignore[misc]
    lx, ly = sq.lift.pos
    p.save()
    p.translate(x + s / 2 + lx, y + s / 2 + ly)
    p.rotate(sq.tilt.x)
    half = s / 2
    if abs(lx) + abs(ly) > 1.0:  # the shadow, in three soft steps
        p.setPen(NO_PEN)
        for grow, alpha in ((14, 22), (8, 34), (2, 46)):
            p.setBrush(QColor(0, 0, 0, alpha))
            p.drawRoundedRect(QRectF(-half - grow - 6, -half - grow + 8, s + 2 * grow, s + 2 * grow), 14, 14)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(-half, -half, s, s), 10, 10)
    p.save()
    p.setClipPath(clip)
    if tile is not None and not tile.isNull():
        p.drawPixmap(QRectF(-half, -half, s, s), tile, QRectF(tile.rect()))
    else:
        p.fillRect(QRectF(-half, -half, s, s), QColor(44, 56, 88))
    p.restore()
    p.setPen(QPen(QColor(255, 255, 255), 2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(-half, -half, s, s), 10, 10)
    p.restore()


def paint_arm(p: QPainter, chain: VerletChain, tip_pad: bool = False) -> None:
    """One arm of his: a smooth hot-pink rope with a white sticker edge, a lighter line along its top and a dark stitched dash along its
    underside, as in the game, following the Verlet chain node to node."""
    pts = chain.pts
    n = len(pts) - 1
    if _vector():
        for width, col in ((14.0, QColor("#ffffff")), (10.0, QColor("#e8466e"))):
            for i in range(n):
                p.setPen(QPen(col, width * (1.0 - 0.25 * i / n), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(*pts[i]), QPointF(*pts[i + 1]))
        return
    p.setPen(NO_PEN)
    spots = []
    for i in range(n):
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        steps = max(1, int(math.hypot(x1 - x0, y1 - y0) // PIX))
        for j in range(steps):
            t = j / steps
            spots.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, 1.0 - (i + t) / n, len(spots)))
    for x, y, f, _k in spots:  # the white edge first, then the rope over it, so the edge is even all along
        r = int(PIX * (1.0 + 0.55 * f))
        p.fillRect(_cell(x) - r - PIX, _cell(y) - r - PIX, 2 * r + 2 * PIX, 2 * r + 2 * PIX, QColor(255, 255, 255))
    for x, y, f, k in spots:
        r = int(PIX * (1.0 + 0.55 * f))
        cx, cy = _cell(x), _cell(y)
        p.fillRect(cx - r, cy - r, 2 * r, 2 * r, QColor(232, 66, 108))
        p.fillRect(cx - r, cy - r, 2 * r, PIX, QColor(255, 150, 182))  # the light along the top
        if k % 6 < 3:
            p.fillRect(cx - r, cy + r - PIX, 2 * r, PIX, QColor(120, 24, 52))  # the stitched dash along the underside
    if tip_pad:
        tx, ty = pts[-1]
        p.fillRect(_cell(tx) - PIX, _cell(ty) - PIX, 3 * PIX, 3 * PIX, QColor(255, 120, 160))


def _tag(cost: int, currency: str) -> tuple[int, int]:
    """A pink price tag's contents: the number in chunky digits and the icon of what it costs; returns the size to draw the tag at."""
    label = sprites.text(str(cost), 3)
    icon = sprites.gem() if currency == "seaweed" else sprites.pearl(0)
    return label.width() + icon.width() + 22, max(label.height(), icon.height()) + 12


def paint_items(p: QPainter, tank: Tank, hover: Hit | None) -> None:
    """His wares, each hanging from the tip of an arm with a pink price tag on a string."""
    sq = tank.squid
    if sq.state not in ("open", "closing"):
        return
    shop = {i.key: i for i in tank.shop_items()}
    t = tank.time
    for key in sq.items:
        item = shop.get(key)
        if item is None:
            continue
        scale = max(0.01, sq.pop[key].x)
        if scale < 0.05:
            continue
        ix, iy = sq.item_pos(key)
        iy += math.sin(t * 2.0 + hash(key) % 7) * 2.5  # they sway a little
        hot = hover is not None and hover.kind == "item" and hover.ref == key
        affordable = item.available and tank.balance(item.currency) + 1e-9 >= item.cost
        tw, th = _tag(item.cost if item.available else 0, item.currency)
        tx, ty = ix + 40 * scale, iy - 56 * scale
        p.save()
        p.setPen(QPen(QColor(255, 255, 255), 2, Qt.PenStyle.DashLine))  # the string
        p.drawLine(QPointF(ix + 8, iy - 10), QPointF(tx, ty + th / 2))
        p.restore()
        p.save()
        p.translate(tx, ty)
        p.scale(scale * (1.08 if hot else 1.0), scale * (1.08 if hot else 1.0))
        p.setPen(QPen(QColor(255, 255, 255), 3))
        p.setBrush(QColor(255, 63, 110) if affordable else QColor(176, 120, 140))
        p.drawRoundedRect(QRectF(0, 0, tw, th), th / 2, th / 2)
        if item.available:
            label = sprites.text(str(item.cost), 3)
            icon = sprites.gem() if item.currency == "seaweed" else sprites.pearl(0)
            p.drawPixmap(10, (th - label.height()) // 2, label)
            p.drawPixmap(10 + label.width() + 4, (th - icon.height()) // 2, icon)
        else:
            maxed = sprites.text("-", 3)
            p.drawPixmap((tw - maxed.width()) // 2, (th - maxed.height()) // 2, maxed)
        p.restore()
        pm = sprites.item(key)
        p.save()
        p.translate(round(ix), round(iy))
        p.scale(scale * (1.12 if hot else 1.0), scale * (1.12 if hot else 1.0))
        p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
        p.restore()


def paint_tooltip(p: QPainter, tank: Tank, hover: Hit | None, w: float, h: float) -> None:
    """What a ware is, when the pointer is on it: its name, what it does, how far along it is, and what it costs."""
    if hover is None or hover.kind != "item" or tank.pointer is None:
        return
    item = next((i for i in tank.shop_items() if i.key == hover.ref), None)
    if item is None:
        return
    font = p.font()
    font.setPointSizeF(9.0)
    p.save()
    p.setFont(font)
    bold = p.font()
    bold.setBold(True)
    fm = p.fontMetrics()
    inner = 250
    body = fm.boundingRect(QRectF(0, 0, inner, 400).toRect(), _fl(Qt.TextFlag.TextWordWrap), item.blurb)
    cost = f"{item.cost} {item.currency}" if item.available else item.note
    affordable = item.available and tank.balance(item.currency) + 1e-9 >= item.cost
    box_w, box_h = inner + 24, 24 + 20 + body.height() + 20 + 22 + 14
    px, py = tank.pointer
    bx = min(max(8.0, px + 18), w - box_w - 8)
    by = min(max(8.0, py + 22), h - box_h - 8)
    p.setPen(QPen(QColor(255, 111, 168), 3))
    p.setBrush(QColor(255, 244, 222))
    p.drawRoundedRect(QRectF(bx, by, box_w, box_h), 9, 9)
    p.setFont(bold)
    p.setPen(QColor(70, 46, 110))
    p.drawText(QRectF(bx + 12, by + 10, inner, 20), _fl(Qt.AlignmentFlag.AlignLeft), item.name)
    p.setFont(font)
    p.setPen(QColor(100, 80, 140))
    p.drawText(QRectF(bx + 12, by + 32, inner, 18), _fl(Qt.AlignmentFlag.AlignLeft), item.status)
    p.setPen(QColor(70, 46, 110))
    p.drawText(QRectF(bx + 12, by + 54, inner, body.height() + 4), _fl(Qt.TextFlag.TextWordWrap), item.blurb)
    p.setFont(bold)
    p.setPen(QColor(40, 140, 90) if affordable else QColor(200, 70, 90))
    p.drawText(QRectF(bx + 12, by + box_h - 30, inner, 20), _fl(Qt.AlignmentFlag.AlignLeft), ("Click to buy: " if affordable else "") + cost)
    p.restore()


# ---- popups ----------------------------------------------------------------------------------------------------------------
def paint_particle(p: QPainter, pt: Particle) -> None:
    p.save()
    p.setOpacity(pt.alpha)
    s = max(0.01, pt.scale)
    if pt.kind == "ring":
        k = pt.age / pt.life
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, int(200 * (1 - k))), 2))
        r = 5 + 20 * k
        p.drawEllipse(QPointF(pt.x, pt.y), r, r * 0.45)  # a ripple on the water
    elif pt.kind in ("heart", "bubble"):
        pm = sprites.heart() if pt.kind == "heart" else sprites.bubble()
        p.translate(round(pt.x), round(pt.y))
        p.scale(s, s)
        p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
    else:  # seaweed / pearl: "+N" and its icon
        label = sprites.text(pt.text, 4)
        icon = sprites.gem() if pt.kind == "seaweed" else sprites.pearl(0)
        width = label.width() + icon.width() + 4
        p.translate(round(pt.x), round(pt.y))
        p.scale(s, s)
        p.drawPixmap(-width // 2, -label.height() // 2, label)
        p.drawPixmap(-width // 2 + label.width() + 4, -icon.height() // 2, icon)
    p.restore()


def paint_toast(p: QPainter, w: float, text: str, age: float, life: float) -> None:
    k = age / life
    alpha = min(1.0, k * 10, (1 - k) * 4)
    if alpha <= 0:
        return
    p.save()
    p.setOpacity(alpha)
    font = p.font()
    font.setBold(True)
    font.setPointSizeF(10.0)
    p.setFont(font)
    tw = p.fontMetrics().horizontalAdvance(text) + 36
    box = QRectF((w - tw) / 2, 22, tw, 34)
    p.setPen(QPen(QColor(255, 111, 168), 3))
    p.setBrush(QColor(255, 236, 200))
    p.drawRoundedRect(box, 8, 8)
    p.setPen(QColor(70, 46, 110))
    p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
    p.restore()
