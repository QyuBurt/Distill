"""The Games page's own widgets: the poster and platform delegates, the grid, a game's backdrop, the stat tiles, the pills, the selection bar and
the empty-library screen. No page logic here: the page itself (`GamesMixin`) is in games_page.py, the engine in distill/games.py."""
from __future__ import annotations

import math
import time
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QStringListModel, QBuffer, QByteArray, QEasingCurve, QEvent, QIODevice, QObject, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QConicalGradient, QDesktopServices, QFont, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListView, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStyle,
                               QStyledItemDelegate, QToolButton, QToolTip, QVBoxLayout, QWidget)

from .. import dumpstatus
from .. import games as gm
from .. import platformlogos as pl
from .. import mediashape as mshape
from . import fillmath, framemath, icons, loadmath, motion, shimmermath, spinmath
from .shimmer import paint_band
from .emu_cards import SourceChip, clear_layout
from .recomp_page import CELL_W, ID_ROLE, POSTER_H, POSTER_W, art_rect, rounded_pixmap, star_polygon
from .assets import asset
from .theme import AlignC, T, set_css
from .widgets import accent_button, BackdropView, SegmentedStrip, symbolize  # noqa: F401  (BackdropView lives in widgets.py now; the Recomp page uses it too)

CELL_H = 322  # a poster, then the title and the system under it
DOT = 20  # the select dot in a poster's top-left corner
EDIT_BTN = 30  # the pencil in its bottom-right corner (shown while the pointer is over the poster)
FAV_COLOUR = QColor("#ff6b81")  # the Favourites pill's colour: one pink for the heart wherever it shows
PILL_COLOURS = {"all": QColor("#53b1cf"), "fav": QColor("#ff6b81"), "recent": QColor("#a78bfa"), "new": QColor("#4ade80"), "installed": QColor("#fbbf24")}  # All games, Favourites, Recently played, Recently added, Installed


def _when(epoch: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(epoch)) if epoch > 0 else ""


ZOOM_STEPS = (70, 85, 100, 115, 130)  # the poster sizes the slider offers, in percent


def cell_metrics(zoom: float) -> tuple[int, int, float, float]:
    """(cell width, cell height, poster width, poster height) at a poster size (1.0 = normal): the space round a poster stays the same."""
    pw, ph = POSTER_W * zoom, POSTER_H * zoom
    return round(CELL_W - POSTER_W + pw), round(CELL_H - POSTER_H + ph), pw, ph


def poster_rect(cell: QRect, pix: QPixmap | None, zoom: float = 1.0) -> QRectF:
    """Where a game's cover is inside its grid cell (the slot is centred in the cell, the cover rests on its bottom edge)."""
    _cw, _ch, pw, ph = cell_metrics(zoom)
    slot = QRectF(cell.x() + (cell.width() - pw) / 2, cell.y() + 6, pw, ph)
    return art_rect(slot, pix)


def dot_rect(poster: QRectF) -> QRectF:
    """The select dot, in the poster's top-right corner (the rating is top-left, as on the Recomp posters)."""
    return QRectF(poster.right() - 9 - DOT, poster.y() + 9, DOT, DOT)


RATE_STAR, RATE_GAP, RATE_PAD = 16, 3, 10  # a star in the rating when it opens out to five, the space between them, the room at each end
RATE_FULL = 2 * RATE_PAD + gm.MAX_RATING * RATE_STAR + (gm.MAX_RATING - 1) * RATE_GAP  # the open rating's width
RATE_EASE_MS = 240  # how long the one star takes to become five (and back)


def rating_rect(poster: QRectF, rated: bool, t: float = 0.0) -> QRectF:
    """The rating in the poster's top-left corner: a small star (and the number once rated) at t = 0, five stars at t = 1."""
    closed = 40.0 if rated else 26.0
    return QRectF(poster.x() + 8, poster.y() + 8, closed + (RATE_FULL - closed) * max(0.0, min(1.0, t)), 20)


def rating_star_at(poster: QRectF, x: float) -> int:
    """Which of the five stars (1 to 5) an x position is over in the open rating."""
    return max(1, min(gm.MAX_RATING, int((x - (poster.x() + 8 + RATE_PAD)) // (RATE_STAR + RATE_GAP)) + 1))


SHOT_W, SHOT_H = 236, 133  # a screenshot tile (16:9)
BADGE = 64  # an achievement's rounded square
ROMM_COLOUR = "#8B74E8"  # the RomM chip (a game from the player's RomM server): RomM's own violet-blue, a shade apart from the Recently played pill
RA_COLOUR = "#DDB13B"  # RetroAchievements' chip: a gold that sits well with the accent on both themes
PLAY_BTN = 54  # the play button that appears in the middle of a poster under the pointer


SOURCE_CHIP_W, SOURCE_CHIP_H = 30, 20  # the RomM chip: an icon in a violet pill, bottom-left of the poster


def source_chip_rect(poster: QRectF) -> QRectF:
    return QRectF(poster.x() + 9, poster.bottom() - 29, SOURCE_CHIP_W, SOURCE_CHIP_H)


def play_rect(poster: QRectF) -> QRectF:
    return QRectF(poster.center().x() - PLAY_BTN / 2, poster.center().y() - PLAY_BTN / 2, PLAY_BTN, PLAY_BTN)


def edit_rect(poster: QRectF) -> QRectF:
    return QRectF(poster.right() - EDIT_BTN - 9, poster.bottom() - EDIT_BTN - 9, EDIT_BTN, EDIT_BTN)


def _tint(c: QColor, alpha: int) -> str:
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


class GameDelegate(QStyledItemDelegate):
    """One game in the grid: its cover (or a quiet card with its title), the select dot top-left, a star top-right if it is a favourite, the
    pencil bottom-right while the pointer is over it, and the title and the platform under it. Selected games get an accent outline."""

    def __init__(self, window):
        super().__init__(window)
        self.win = window

    def sizeHint(self, option, index) -> QSize:
        cw, ch, _pw, _ph = cell_metrics(self.win._gm_zoom)
        return QSize(cw, ch)

    def paint(self, p: QPainter, option, index) -> None:
        gid = index.data(ID_ROLE)
        g = self.win._gm_by_id.get(gid)
        if g is None:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(0.0 if gid == self.win._gm_hold_id else 1.0)  # a cover still in the air towards this cell leaves its place empty until it lands
        cell = option.rect
        _cw, _ch, pw, ph = cell_metrics(self.win._gm_zoom)
        slot = QRectF(cell.x() + (cell.width() - pw) / 2, cell.y() + 6, pw, ph)
        pix = self.win._gm_pixmap(g)
        poster = art_rect(slot, pix)
        clip = QPainterPath()
        clip.addRoundedRect(poster, 12, 12)
        selected = gid in self.win._gm_selected
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        p.setClipPath(clip)
        if pix is not None:
            came = self.win._gm_fade_of(gid)  # a cover that has just arrived comes in over the placeholder instead of appearing
            if came < 1.0:
                p.fillRect(poster, T.input)
                was = p.opacity()
                p.setOpacity(was * came)
                p.drawPixmap(poster, pix, QRectF(pix.rect()))
                p.setOpacity(was)
            else:
                p.drawPixmap(poster, pix, QRectF(pix.rect()))
        else:
            p.fillRect(poster, T.input)
            p.setPen(T.fg3)
            f = QFont(p.font())
            f.setBold(True)
            f.setPointSizeF((f.pointSizeF() if f.pointSizeF() > 0 else 10.0) + 1)
            p.setFont(f)
            p.drawText(poster.adjusted(12, 12, -12, -12), int(Qt.AlignmentFlag.AlignCenter) | int(Qt.TextFlag.TextWordWrap), g.name)
            if gid in self.win._gm_art_pending and motion.on():  # the cover is on its way: a light band sweeps the card (neighbours a beat apart)
                paint_band(p, poster, shimmermath.stagger(index.row() % 8))
        if selected:
            wash = QColor(T.accent)
            wash.setAlpha(36)
            p.fillRect(poster, wash)
        missing = gid in self.win._gm_missing
        if missing:
            p.fillRect(poster, QColor(0, 0, 0, 140))
        p.restore()
        p.setPen(QPen(T.accent if hovered or selected else T.card_border, 3 if selected else 2 if hovered else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(clip)
        # the select dot: only under the pointer, or on every poster once something is selected (so more can be added); a tick when selected
        dot = dot_rect(poster)
        if hovered or selected or self.win._gm_selected:
            p.setPen(QPen(QColor(255, 255, 255, 215 if selected or hovered else 150), 1.6))
            p.setBrush(T.accent if selected else QColor(0, 0, 0, 150))
            p.drawEllipse(dot)
        if selected:
            p.drawPixmap(int(dot.center().x() - 6), int(dot.center().y() - 6), icons.pixmap("check", QColor("#ffffff"), 12, stroke=2.6))
        if g.favorite:  # beside the select dot, which is in the top-right corner
            box = QRectF(dot.x() - 6 - 26, poster.y() + 8, 26, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(box, 10, 10)
            p.drawPixmap(int(box.center().x() - 7), int(box.center().y() - 7), icons.pixmap("heart-filled", FAV_COLOUR, 14))  # a heart: a star here means a rating
        if hovered or g.rating or self.win.gm_list.rate_state(gid)[0] > 0:  # an unrated game's empty star waits for the pointer; a rating always shows
            self._paint_rating(p, option, poster, g, gid)
        versions = len(gm.visible_versions(self.win._gm_groups.get(gid, [])))
        lift = 0
        if g.source:  # a game from the player's RomM server wears its chip bottom-left (an icon; the server's name is its tooltip), and a bar fills along the bottom while it installs
            chip = source_chip_rect(poster)
            colour = QColor(ROMM_COLOUR)
            p.setPen(QPen(QColor(colour.red(), colour.green(), colour.blue(), 200), 1))
            p.setBrush(QColor(colour.red() // 4, colour.green() // 4, colour.blue() // 3, 225))
            p.drawRoundedRect(chip, 10, 10)
            p.drawPixmap(int(chip.center().x() - 7), int(chip.center().y() - 7), icons.pixmap("server", colour.lighter(135), 14, stroke=2.0))
            lift = 26
            frac = self.win._gm_installs.get(gid)
            if frac is not None:
                track = QRectF(poster.x() + 6, poster.bottom() - 7, poster.width() - 12, 4)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(0, 0, 0, 170))
                p.drawRoundedRect(track, 2, 2)
                p.setBrush(colour)
                p.drawRoundedRect(QRectF(track.x(), track.y(), max(4.0, track.width() * frac), 4), 2, 2)
        if versions > 1 or missing or g.discs > 1:
            text = "File missing" if missing else f"{versions} versions" if versions > 1 else f"{g.discs} discs"
            f = QFont(option.font)
            f.setPointSizeF(8.5)
            f.setBold(True)
            p.setFont(f)
            tag = QRectF(poster.x() + 9, poster.bottom() - 29 - lift, p.fontMetrics().horizontalAdvance(text) + 16, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 200))
            p.drawRoundedRect(tag, 10, 10)
            p.setPen(T.warn if missing else QColor("#ffffff"))
            p.drawText(tag, AlignC, text)
        if hovered and not self.win._gm_selected:  # (while games are selected a click selects, so there is nothing to play with it)
            big = play_rect(poster)
            glow = QColor(T.accent)
            glow.setAlpha(235)
            p.setPen(QPen(QColor(255, 255, 255, 90), 1.5))
            p.setBrush(glow)
            p.drawEllipse(big)
            p.drawPixmap(int(big.center().x() - 12 + 1.5), int(big.center().y() - 12), icons.pixmap("play", QColor("#ffffff"), 24))
        if hovered:
            btn = edit_rect(poster)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1))
            p.setBrush(QColor(14, 14, 20, 205))
            p.drawEllipse(btn)
            p.drawPixmap(int(btn.center().x() - 8), int(btn.center().y() - 8), icons.pixmap("edit", QColor("#ffffff"), 16))
        if (dump := self.win._gm_dumps.get(gid)) and dump[0] in dumpstatus.SHOWN:  # is the file a known good dump? a small badge beside the pencil
            level = dumpstatus.LEVEL[dump[0]]
            badge = QRectF(poster.right() - EDIT_BTN - 9 - 6 - 20, poster.bottom() - 9 - 20 - 5, 20, 20)
            p.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
            p.setBrush(getattr(T, level))
            p.drawEllipse(badge)
            p.drawPixmap(int(badge.center().x() - 5), int(badge.center().y() - 5),
                         icons.pixmap({"ok": "check", "warn": "alert", "bad": "close"}[level], QColor("#ffffff"), 10, stroke=2.4))
        name_font = QFont(option.font)
        name_font.setBold(True)
        p.setFont(name_font)
        p.setPen(T.title)
        name_rect = QRectF(slot.x(), slot.bottom() + 8, pw, 20)
        p.drawText(name_rect, AlignC, p.fontMetrics().elidedText(g.name, Qt.TextElideMode.ElideRight, int(pw)))
        sub = QFont(option.font)
        sub.setPointSizeF(9.0)
        p.setFont(sub)
        p.setPen(T.fg3)
        line = g.system + (f"  ·  {g.region}" if g.region else "")
        p.drawText(QRectF(slot.x(), name_rect.bottom() + 1, pw, 18), AlignC, p.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight, int(pw)))
        if g.last_played > 0:  # when it was last started, in words
            ago = QFont(sub)
            ago.setPointSizeF(8.5)
            p.setFont(ago)
            p.setPen(T.fg3)
            p.drawText(QRectF(slot.x(), name_rect.bottom() + 19, pw, 16), AlignC, f"Played {gm.fmt_ago(g.last_played)}")
        p.restore()

    def _paint_rating(self, p: QPainter, option, poster: QRectF, g, gid) -> None:
        """The player's rating in the top-left corner, as on a recomp's poster: an empty star until the game is rated, then a small filled star and
        the number. With the pointer on it the one star eases out into five that light up under the pointer (the grid keeps the animation)."""
        t, hover = self.win.gm_list.rate_state(gid)
        box = rating_rect(poster, bool(g.rating), t)
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 190))
        p.drawRoundedRect(box, 10, 10)
        gold = QColor(255, 196, 0)
        if t < 0.5:  # the closed rating fades out as the box opens...
            p.setOpacity(1.0 - 2.0 * t)
            if g.rating:
                f = QFont(option.font)
                f.setPointSizeF(9.0)
                f.setBold(True)
                p.setFont(f)
                p.setBrush(gold)
                p.drawPolygon(star_polygon(box.x() + 13, box.center().y() + 0.5, 6.5))
                p.setPen(QColor(255, 255, 255))
                p.drawText(QRectF(box.x() + 22, box.y(), 14, box.height()), AlignC, str(g.rating))
            else:
                p.setPen(QPen(QColor(255, 255, 255, 190), 1.3))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPolygon(star_polygon(box.center().x(), box.center().y() + 0.5, 5.8))
        else:  # ... and the five stars fade in
            p.setOpacity(2.0 * t - 1.0)
            shown = hover or g.rating
            for i in range(gm.MAX_RATING):
                on = i < shown
                p.setPen(QPen(gold if on else QColor(255, 255, 255, 170), 1.3))
                p.setBrush(gold if on else Qt.BrushStyle.NoBrush)
                p.drawPolygon(star_polygon(box.x() + RATE_PAD + RATE_STAR / 2 + i * (RATE_STAR + RATE_GAP), box.center().y() + 0.5, RATE_STAR / 2 - 2))
        p.restore()


RAIL_COUNT_W, RAIL_COUNT_PAD = 44, 8  # the count column in the platform sidebar, and the space at its right edge
COUNT_ROLE = Qt.ItemDataRole.UserRole + 7  # a rail row's game count
HEALTH_ROLE = Qt.ItemDataRole.UserRole + 8  # a platform row's setup health: 'ok', 'warn' or 'bad' (a dot is drawn for the last two)
LOGO_BOX = QSize(112, 30)  # the room a platform's logo gets in the sidebar
LOGO_NAMES = {"PC Engine": "NEC PC Engine", "Mega Drive": "Sega Mega Drive", "Switch": "Nintendo Switch", "PlayStation 4": "Sony PlayStation 4", "PlayStation 5": "Sony PlayStation 5",
              "PC": "Windows"}  # the logo to use where LaunchBox's name differs
_logos: dict[tuple, QPixmap | None] = {}


def logo_names(system: str) -> tuple[str, str]:
    """The other names a platform's logo may be filed under."""
    return LOGO_NAMES.get(system, ""), gm.LB_PLATFORM_NAMES.get(system, "")


def platform_logo(system: str, dark: bool, dpr: float = 2.0, box: QSize = LOGO_BOX) -> QPixmap | None:
    """The logo for a platform, fitted to `box` (LOGO_BOX: the sidebar's): one the user added, else a bundled one (the light-coloured set
    on the dark theme, the dark-coloured set on the light one; platformlogos.find_logo says how a name finds its file). None when there
    is no logo for it (the sidebar then shows the platform's name)."""
    key = (system, dark, dpr, box.width(), box.height())
    if key in _logos:
        return _logos[key]
    pix = None
    path = pl.find_logo(system, dark, logo_names(system))
    if path is not None and path.suffix.lower() == ".svg":  # a traced logo: drawn at the size it is shown, so its edges are as sharp as the screen can be
        pix = _svg_pixmap(path, int(box.width() * dpr), int(box.height() * dpr))
        if pix is not None:
            pix.setDevicePixelRatio(dpr)
        _logos[key] = pix
        return pix
    if path is not None:
        src = QPixmap(str(path))
        if not src.isNull() and pl.is_custom_file(path):  # the user's own: its empty margins don't count, so it fills its box like the bundled ones
            trimmed = _trim_empty_margins(src.toImage().convertToFormat(QImage.Format.Format_ARGB32))
            src = QPixmap.fromImage(trimmed) if not trimmed.isNull() else src
        if not src.isNull():
            pix = src.scaled(int(box.width() * dpr), int(box.height() * dpr), Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
            pix.setDevicePixelRatio(dpr)
    _logos[key] = pix
    return pix


def _svg_pixmap(path: Path, width: int, height: int) -> QPixmap | None:
    """The vector at `path` fitted inside width x height (never stretched), or None when it cannot be drawn."""
    renderer = QSvgRenderer(str(path))
    if not renderer.isValid():
        return None
    size = renderer.defaultSize()
    if size.width() <= 0 or size.height() <= 0:
        return None
    fitted = size.scaled(max(1, width), max(1, height), Qt.AspectRatioMode.KeepAspectRatio)
    pix = QPixmap(fitted)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return pix


def clear_logo_cache() -> None:
    """A logo was added or taken away: the next draw looks the files up again."""
    _logos.clear()


CUSTOM_LOGO_PX = 640  # a logo the user adds is kept at most this wide: plenty for the biggest place it is drawn


def load_logo_picture(source: str) -> tuple[QImage, str]:
    """The picture at `source` as a logo to work on: any picture Qt can read (PNG, JPEG, WebP, GIF, BMP, SVG), at most CUSTOM_LOGO_PX wide.
    Returns (picture, '') or (empty picture, what went wrong in words)."""
    try:
        path = Path(source)
        if not path.is_file():
            return QImage(), "That file is not there any more."
        if path.stat().st_size > pl.MAX_SOURCE_BYTES:
            return QImage(), "That picture is too big to be a logo (over 20 MB)."
        if path.suffix.lower() == ".svg":
            renderer = QSvgRenderer(str(path))
            if not renderer.isValid():
                return QImage(), "That SVG file could not be read."
            size = renderer.defaultSize()
            size = QSize(CUSTOM_LOGO_PX, max(1, CUSTOM_LOGO_PX * size.height() // max(1, size.width()))) if size.width() else QSize(CUSTOM_LOGO_PX, 200)
            image = QImage(size, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            renderer.render(painter)
            painter.end()
        else:
            image = QImage(str(path))
        if image.isNull():
            return QImage(), "That file is not a picture Distill can read."
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
        if image.width() > CUSTOM_LOGO_PX:
            image = image.scaledToWidth(CUSTOM_LOGO_PX, Qt.TransformationMode.SmoothTransformation)
        if image.width() < 4 or image.height() < 4:
            return QImage(), "That picture is too small to be a logo."
        return image, ""
    except Exception as exc:  # a bad file: say so, never crash the Games page
        return QImage(), f"That picture could not be opened ({exc})."


def cut_out_background(image: QImage) -> QImage:
    """A logo saved as a JPEG (or a PNG on a white box) has its plain background made transparent, so only the logo is left."""
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    px = bytearray(bytes(image.constBits())[: stride * h])
    if not pl.remove_background(px, w, h, stride):
        return image
    return QImage(bytes(px), w, h, stride, QImage.Format.Format_ARGB32).copy()


def _png(image: QImage) -> bytes:
    buf = QByteArray()
    stream = QBuffer(buf)
    stream.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(stream, "PNG")
    stream.close()
    return bytes(buf.data())


def save_platform_logo(system: str, edited: QImage, original: QImage, theme: str = "", svg: str = "") -> str:
    """Keep `edited` as the logo for a platform (for both themes, or for 'on-dark' / 'on-light' only), and `original` (the picture it was made
    from, the same size) beside it so the editor can bring parts back later, and `svg` (the logo traced as a vector, when it could be) which is the
    copy the app draws. Returns '' when it worked, or what went wrong in words."""
    try:
        if not _has_content(edited):
            return "That logo is empty: everything in it was taken away."
        pl.save_custom(system, _png(edited), theme, original=_png(original), svg=svg or None)
    except Exception as exc:  # an unwritable folder: say so
        return f"The logo could not be saved ({exc})."
    clear_logo_cache()
    return ""


def custom_logo_theme(system: str, dark: bool) -> str | None:
    """Which of the user's logos for a platform is the one on show on this theme: 'on-dark' / 'on-light', '' (both themes), or None."""
    mine = pl.custom_logos(system)
    for theme in (("on-dark" if dark else "on-light"), "", ("on-light" if dark else "on-dark")):
        if theme in mine:
            return theme
    return None


def stored_logo_pictures(system: str, theme: str) -> tuple[QImage, QImage] | None:
    """(the logo as it is kept, the picture it was made from) for editing it again; None where it can't be read. A logo kept with no original
    (not made here) is its own original."""
    edited = QImage(str(pl.custom_path(system, theme)))
    if edited.isNull():
        return None
    edited = edited.convertToFormat(QImage.Format.Format_ARGB32)
    original = QImage(str(pl.original_path(system, theme)))
    if original.isNull() or original.size() != edited.size():
        return edited, edited
    return edited, original.convertToFormat(QImage.Format.Format_ARGB32)


def _has_content(image: QImage) -> bool:
    return not _trim_empty_margins(image.convertToFormat(QImage.Format.Format_ARGB32)).isNull()


def remove_platform_logo(system: str) -> None:
    pl.remove_custom(system)
    clear_logo_cache()


def _trim_empty_margins(image: QImage) -> QImage:
    """The picture without the rows and columns around it that are (nearly) transparent."""
    w, h = image.width(), image.height()
    data = bytes(image.constBits())[: image.bytesPerLine() * h]
    stride = image.bytesPerLine()
    rows = [i for i in range(h) if max(data[i * stride + 3: i * stride + 4 * w: 4], default=0) > 8]
    if not rows:
        return QImage()
    cols_alpha = [0] * w
    for i in range(rows[0], rows[-1] + 1):
        row = data[i * stride + 3: i * stride + 4 * w: 4]
        for x, a in enumerate(row):
            if a > cols_alpha[x]:
                cols_alpha[x] = a
    cols = [x for x, a in enumerate(cols_alpha) if a > 8]
    return image.copy(cols[0], rows[0], cols[-1] - cols[0] + 1, rows[-1] - rows[0] + 1)


class RailDelegate(QStyledItemDelegate):
    """A platform in the sidebar: its logo on the left and its game count on the right (the name in text where there is no logo)."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), 28 if index.data(COUNT_ROLE) is None else LOGO_BOX.height() + 18)

    def paint(self, p: QPainter, option, index) -> None:
        system, count = index.data(ID_ROLE), index.data(COUNT_ROLE)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(option.rect).adjusted(2, 1, -2, -1)
        if count is None:  # the "PLATFORMS" heading
            p.setFont(index.data(Qt.ItemDataRole.FontRole) or option.font)
            p.setPen(T.fg3)
            p.drawText(r.adjusted(10, 0, 0, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), str(index.data(Qt.ItemDataRole.DisplayRole)))
            p.restore()
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.select if selected else T.hover)
            p.drawRoundedRect(r, 9, 9)
        num_w = RAIL_COUNT_W
        if index.data(HEALTH_ROLE) in ("warn", "bad"):  # the platform's setup needs attention (right-click > Platform setup)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.bad if index.data(HEALTH_ROLE) == "bad" else T.warn)
            p.drawEllipse(QPointF(r.x() + 14, r.center().y()), 4.5, 4.5)
        # three columns: the status dot, the logo (or name) centred in what is left, and the count right-aligned in a column of its own, so
        # a four- or five-digit count never touches a logo
        mid = QRectF(r.x() + 28, r.y(), r.width() - 28 - num_w - RAIL_COUNT_PAD * 2, r.height())
        is_collection = str(system).startswith(("@c:", "@s:"))
        pix = None if is_collection else platform_logo(str(system), T.dark)
        name = str(index.data(Qt.ItemDataRole.DisplayRole))
        bold = QFont(option.font)
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(T.title if selected else T.fg2)
        if is_collection:  # a small list icon and the name, together in the middle
            text = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(mid.width() - 24))
            total = 24 + p.fontMetrics().horizontalAdvance(text)
            x0 = r.center().x() - total / 2
            p.drawPixmap(int(x0), int(r.center().y() - 8), icons.pixmap("list", T.title if selected else T.fg2, 16))
            p.drawText(QRectF(x0 + 24, r.y(), total - 24 + 2, r.height()), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        elif pix is not None:
            w, h = pix.width() / pix.devicePixelRatio(), pix.height() / pix.devicePixelRatio()
            p.drawPixmap(QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h), pix, QRectF(pix.rect()))
        else:
            p.drawText(mid, int(Qt.AlignmentFlag.AlignCenter), p.fontMetrics().elidedText(str(system), Qt.TextElideMode.ElideRight, int(mid.width())))
        f = QFont(option.font)  # the count: a size up, a weight up and a colour up from before, which read as faint next to the logos
        f.setPointSizeF(10.0)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(T.fg if selected else T.fg2)
        p.drawText(QRectF(r.right() - RAIL_COUNT_PAD - num_w, r.y(), num_w, r.height()), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight), f"{int(count):,}")
        p.restore()


def _game_tip(win, game, grid=False):
    versions = len(gm.visible_versions(win._gm_groups.get(game.id, [])))
    return (f"{game.name}\n{game.system}" + (f", {game.region}" if game.region else "")
            + (f"\n{versions} versions in your library" if versions > 1 else "")
            + (f"\n{game.discs} discs" if grid and game.discs > 1 else ""))


class PosterRows(QStringListModel):
    """Qt does uniform grid layout on a list of IDs without calling Python for each index."""
    def __init__(self, window, view):
        super().__init__(view)
        self.win = window
        self.rows = []
        self.by_id = {}

    def replace(self, games):
        ids = [g.id for g in games]
        if self.rows != ids:
            self.rows = ids
            self.by_id = {gid: i for i, gid in enumerate(ids)}
            self.setStringList(ids)
        else:
            self.parent().viewport().update()

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and index.row() < len(self.rows):
            gid = self.rows[index.row()]
            if role == ID_ROLE:
                return gid
            if role == Qt.ItemDataRole.ToolTipRole:
                return _game_tip(self.win, self.win._gm_by_id[gid], grid=True)
            if role == Qt.ItemDataRole.DisplayRole:
                return self.win._gm_by_id[gid].name
        return None


class GameRows(QAbstractTableModel):
    """The ordered games for the list view. Only visible cells need formatting."""

    keys = tuple(gm.LIST_COLUMNS)
    numeric = frozenset(("year", "rating", "last_played", "play_seconds", "added"))

    def __init__(self, window, view):
        super().__init__(view)
        self.win = window
        self.rows = []
        self.by_id = {}
        self.now = 0.

    def replace(self, games):
        ids = [g.id for g in games]
        changed = ids != self.rows
        if changed:
            self.beginResetModel()
            self.rows = ids
            self.by_id = {gid: row for row, gid in enumerate(ids)}
        self.now = time.time()
        if changed:
            self.endResetModel()
        elif ids:
            self.refresh()

    def refresh(self):
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, self.columnCount() - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.keys)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole and 0 <= section < len(self.keys):
            return gm.LIST_COLUMNS[self.keys[section]][0]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        gid = self.rows[index.row()]
        if role == ID_ROLE:
            return gid
        g = self.win._gm_by_id.get(gid)
        if g is None:
            return None
        key = self.keys[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return gm.column_text(g, key, self.now)
        if role == Qt.ItemDataRole.ToolTipRole and not index.column():
            return _game_tip(self.win, g)
        if role == Qt.ItemDataRole.TextAlignmentRole and key in self.numeric:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(T.disabled_fg if gid in self.win._gm_missing else T.fg)
        return None


class GameGrid(QListView):
    """The posters. Pressing a poster's dot selects it, pressing its pencil edits it (neither opens the game); Esc clears the selection, Delete removes it and
    Ctrl+A selects everything shown; right-click opens a menu for the game."""

    def __init__(self, window):
        super().__init__()
        self.win = window
        self.setModel(PosterRows(window, self))
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self._swallow = False  # a press on the dot or the pencil: its release is not a click on the game
        self._rate_gid, self._rate_t, self._rate_hover, self._rate_open = "", 0.0, 0, False  # the poster whose rating is open (or closing)
        self._rate_pos = QPoint()  # a point inside that poster's cell, to find it again while it animates
        self._rate_anim = QVariantAnimation(self)
        self._rate_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._rate_anim.valueChanged.connect(self._rate_step)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self._rate_snap())
        self.setMouseTracking(True)
        self.setSelectionMode(QListView.SelectionMode.NoSelection)  # selection is the page's own (`_gm_selected`), drawn by the delegate

    # ---- the rating opening out to five stars ------------------------------------------------------------------
    def rate_state(self, gid: str) -> tuple[float, int]:
        """(how far open the rating is, 0 to 1; the star under the pointer, 0 for none) for one poster."""
        return (self._rate_t, self._rate_hover) if gid == self._rate_gid else (0.0, 0)

    def _rate_repaint(self) -> None:
        item = self.indexAt(self._rate_pos)
        self.viewport().update(self.visualRect(item).adjusted(-4, -4, 4, 4) if item.isValid() else self.viewport().rect())

    def _rate_step(self, value) -> None:
        self._rate_t = float(value)
        self._rate_repaint()

    def _rate_to(self, target: float) -> None:
        self._rate_anim.stop()
        if abs(target - self._rate_t) < 0.001:
            self._rate_t = target
            return
        self._rate_anim.setDuration(max(60, int(RATE_EASE_MS * abs(target - self._rate_t))))
        self._rate_anim.setStartValue(self._rate_t)
        self._rate_anim.setEndValue(target)
        self._rate_anim.start()

    def _rate_snap(self) -> None:
        """Close the rating at once (the grid scrolled, or the pointer left it)."""
        self._rate_anim.stop()
        was = self._rate_t > 0 or self._rate_hover
        self._rate_open, self._rate_t, self._rate_hover = False, 0.0, 0
        if was:
            self.viewport().update()

    def _rate_track(self, pos) -> bool:
        """Follow the pointer over the rating corner: open it when the pointer is on it, light the star under the pointer, close it when the
        pointer leaves. True while the pointer is on it."""
        item = self.indexAt(pos)
        g = self.win._gm_by_id.get(str(item.data(ID_ROLE))) if item.isValid() else None
        inside, gid, poster = False, "", QRectF()
        if g is not None:
            gid = g.id
            poster = poster_rect(self.visualRect(item), self.win._gm_art.get(gid), self.win._gm_zoom)
            same = gid == self._rate_gid and self._rate_open
            inside = rating_rect(poster, bool(g.rating), 1.0 if same else 0.0).adjusted(-3, -3, 3, 3).contains(QPointF(pos))
        if inside:
            if gid != self._rate_gid:
                self._rate_anim.stop()
                self._rate_gid, self._rate_t, self._rate_hover = gid, 0.0, 0
            self._rate_pos = QPoint(pos)
            if not self._rate_open:
                self._rate_open = True
                self._rate_to(1.0)
            hover = rating_star_at(poster, pos.x()) if self._rate_t >= 0.5 else 0
            if hover != self._rate_hover:
                self._rate_hover = hover
                self._rate_repaint()
        elif self._rate_open:
            self._rate_open, self._rate_hover = False, 0
            self._rate_to(0.0)
            self._rate_repaint()
        return inside

    def _rate_set(self, gid: str, stars: int) -> None:
        self.win._gm_save_mine(gid, rating=stars)
        self.viewport().update()

    def leaveEvent(self, event) -> None:
        self._rate_snap()
        super().leaveEvent(event)

    def viewportEvent(self, event) -> bool:
        """The RomM chip is only an icon, so the server it came from is its tooltip."""
        if event.type() == QEvent.Type.ToolTip:
            pos = event.pos()
            item = self.indexAt(pos)
            g = self.win._gm_by_id.get(str(item.data(ID_ROLE))) if item.isValid() else None
            if g is not None and g.source:
                poster = poster_rect(self.visualRect(item), self.win._gm_art.get(g.id), self.win._gm_zoom)
                if source_chip_rect(poster).adjusted(-3, -3, 3, 3).contains(QPointF(pos)):
                    QToolTip.showText(event.globalPos(), f"On your RomM server: {gm.source_label(g.source)}", self.viewport())
                    return True
        return super().viewportEvent(event)

    def _hit(self, pos) -> tuple[str, str]:
        item = self.indexAt(pos)
        if not item.isValid():
            return "", ""
        gid = str(item.data(ID_ROLE))
        poster = poster_rect(self.visualRect(item), self.win._gm_art.get(gid), self.win._gm_zoom)
        at = QPointF(pos)
        g = self.win._gm_by_id.get(gid)
        if g is not None and rating_rect(poster, bool(g.rating), self._rate_t if gid == self._rate_gid else 0.0).adjusted(-3, -3, 3, 3).contains(at):
            return gid, "rate"
        if not self.win._gm_selected and play_rect(poster).contains(at):
            return gid, "play"
        if dot_rect(poster).adjusted(-5, -5, 5, 5).contains(at):
            return gid, "dot"
        if edit_rect(poster).adjusted(-3, -3, 3, 3).contains(at):
            return gid, "edit"
        return gid, ""

    def mousePressEvent(self, event) -> None:
        self._swallow = False
        if event.button() == Qt.MouseButton.LeftButton:
            gid, what = self._hit(event.position().toPoint())
            if what == "rate":
                self._swallow = True
                g = self.win._gm_by_id.get(gid)
                if g is not None and gid == self._rate_gid and self._rate_t >= 0.5:  # (a click while it is still one star opens it, it doesn't rate)
                    star = rating_star_at(poster_rect(self.visualRect(self.indexAt(event.position().toPoint())), self.win._gm_art.get(gid), self.win._gm_zoom),
                                          event.position().x())
                    stars = 0 if star == g.rating else star  # the same star again clears the rating, as on the game's page
                    QTimer.singleShot(0, lambda: self._rate_set(gid, stars))
                event.accept()
                return
            if what:
                self._swallow = True
                action = {"dot": self.win._gm_toggle_select, "play": self.win._gm_quick_play}.get(what, self.win._gm_edit)
                QTimer.singleShot(0, lambda: action(gid))  # after the press has finished: the edit window is modal
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._swallow:
            self._swallow = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event) -> None:
        pos = event.position().toPoint()
        on_rating = self._rate_track(pos)
        _gid, what = self._hit(pos)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if what or on_rating else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and self.win._gm_selected:
            self.win._gm_clear_selection()
        elif event.key() == Qt.Key.Key_Delete and self.win._gm_selected:
            self.win._gm_bulk_remove()
        elif event.key() == Qt.Key.Key_A and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.win._gm_select_all()
        else:
            super().keyPressEvent(event)


class HStrip(QScrollArea):
    """A row of tiles that scrolls sideways (the mouse wheel scrolls it too)."""

    def __init__(self, tile_height: int):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(tile_height + 18)  # room for the scroll bar under the tiles
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.viewport().setAutoFillBackground(False)
        host = QWidget()
        host.setObjectName("stripHost")
        host.setStyleSheet("#stripHost { background: transparent; }")
        self._lay = QHBoxLayout(host)
        self._lay.setContentsMargins(0, 0, 0, 6)
        self._lay.setSpacing(10)
        self.setWidget(host)

    def set_tiles(self, tiles: list[QWidget]) -> None:
        for t in tiles:  # a tile that is already in the row stays alive (a playing video must not start over each time the row is refilled)
            self._lay.removeWidget(t)
        clear_layout(self._lay)
        for t in tiles:
            self._lay.addWidget(t, 0, Qt.AlignmentFlag.AlignTop)
        self._lay.addStretch(1)

    def wheelEvent(self, event) -> None:
        bar = self.horizontalScrollBar()
        delta = event.angleDelta().y() or event.angleDelta().x()
        bar.setValue(bar.value() - delta)
        event.accept()


def _tile_pixmap(path: Path, w: int, h: int, radius: int, dim: bool = False) -> QPixmap | None:
    src = QPixmap(str(path))
    if src.isNull():
        return None
    dpr = 2.0
    pix = src.scaled(int(w * dpr), int(h * dpr), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    pix = pix.copy((pix.width() - int(w * dpr)) // 2, (pix.height() - int(h * dpr)) // 2, int(w * dpr), int(h * dpr))
    pix.setDevicePixelRatio(dpr)
    if dim:
        faded = QPixmap(pix.size())
        faded.setDevicePixelRatio(dpr)
        faded.fill(Qt.GlobalColor.transparent)
        q = QPainter(faded)
        q.setOpacity(0.5)
        q.drawPixmap(0, 0, pix)
        q.end()
        pix = faded
    return rounded_pixmap(pix, radius)


class LinkChip(SourceChip):
    """A source chip that opens the source's page when it is clicked."""

    def __init__(self, text: str, tip: str, colour: str, url: str = ""):
        super().__init__(text, tip, colour)
        self._url = url
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_url(self, url: str, tip: str = "") -> None:
        self._url = url
        if tip:
            self.setToolTip(tip)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._url and self.rect().contains(event.position().toPoint()):
            QDesktopServices.openUrl(QUrl(self._url))
        super().mouseReleaseEvent(event)


class PlatformLogo(QWidget):
    """A platform's logo, right-aligned in its box: at the top right of a game's card. Nothing is drawn for a platform that has no logo
    (`has_logo` says which, so the card can hide it)."""
    BOX = QSize(132, 38)

    def __init__(self):
        super().__init__()
        self.setFixedSize(self.BOX)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._system = ""

    def set_system(self, system: str) -> bool:
        self._system = system
        self.update()
        return self.has_logo()

    def has_logo(self) -> bool:
        return bool(self._system) and platform_logo(self._system, T.dark, box=self.BOX) is not None

    def refresh(self) -> bool:
        """Draw again (the platform's logo may have changed); True when there is one to draw."""
        self.update()
        return self.has_logo()

    def paintEvent(self, _event) -> None:
        pix = platform_logo(self._system, T.dark, box=self.BOX) if self._system else None
        if pix is None:
            return
        dpr = pix.devicePixelRatio() or 1.0
        w, h = pix.width() / dpr, pix.height() / dpr
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(QRectF(self.width() - w, (self.height() - h) / 2, w, h), pix, QRectF(pix.rect()))


class ElideLabel(QLabel):
    """A one-line label that cuts its text short with '...' instead of making its row wider."""

    def __init__(self):
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(10)

    def set_full_text(self, text: str) -> None:
        self._full = text
        self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(10, self.width())))


class CoverStage(QWidget):
    """The game page's cover with the game's own media: a disc turning slowly half behind the cover, or a cartridge poking half way up from
    behind it. The cover is a child, so it paints over the media; this widget makes room for the part that sticks out and draws it.
    Without media it is exactly the cover's size."""

    DISC_SCALE = 0.78  # the disc's diameter, as a share of the cover's height
    CORNER_CLEAR = 19  # px: the cover's 16 px round corners and 3 more. A disc is never taller than the cover's straight right edge,
    #                    so its rim stays behind the cover instead of showing in the corners (a CD is the same height as its case)
    CART_SCALE = 0.66  # the cartridge's width, as a share of the cover's width
    DEGREES_PER_SECOND = 14.0  # one turn in about 26 seconds
    THROW_TAU = 2.0  # seconds: the drag on a thrown disc (a fast spin keeps over half its speed for a second, like a real one)
    THROW_DRY = 40.0  # degrees a second, every second: the little constant friction that brings it back to its own speed in the end
    MAX_SPIN = 1080.0  # the fastest a throw can spin it, in degrees a second (three turns)
    HOLD_STILL_S = 0.08  # a cartridge held this long without moving before the let-go is put down, not flicked
    HUB_CLEAR = 0.12  # the pointer's angle is not trusted this close to the disc's centre (as a share of its radius): it swings wildly there
    CART_PUSH = 0.92  # how far down a cartridge can be pushed, as a share of the part that sticks out (it never quite vanishes)
    CART_SPRING = 60.0  # how hard it is pulled back up (per second squared)
    CART_DAMPING = 4.0  # how quickly its motion dies away (per second)
    CART_BOUNCE = 0.55  # the share of its speed it keeps when it hits its stop at the top
    MAX_CART_SPEED = 700.0  # the fastest a flick can send it, in pixels a second

    def __init__(self, cover: QWidget) -> None:
        super().__init__()
        self._cover = cover
        cover.setParent(self)
        cover.move(0, 0)
        self._kind = ""
        self._shape = ""  # what is drawn: "disc", "cart" or "umd" (a PSP disc in its shell: the disc turns, the shell stays)
        self._spec_scale = 0.0  # its size, from mediashape (0 = the class defaults)
        self._umd_disc: tuple[float, float, float] | None = None  # the disc inside a UMD picture: centre x, y and radius, in the picture's pixels
        self._disc_pix: QPixmap | None = None  # the turning disc cut out of a UMD picture
        self._disc_c = QPointF(0, 0)  # its centre inside the shell, and its radius, in logical pixels
        self._disc_r = 0.0
        self._source: QPixmap | None = None
        self._pix: QPixmap | None = None  # the picture at the size it is drawn
        self._size = (0, 0)  # what it is drawn at, in logical pixels
        self._top = 0  # how far the cover sits below the top, for a cartridge
        self._angle = 0.0
        self._speed = self.DEGREES_PER_SECOND  # how fast it is turning now (a throw changes it, then it eases back)
        self._held = False  # grabbed with the mouse
        self._grip = 0.0  # the angle of the pointer round the disc's centre at the last move
        self._track = spinmath.SpinTracker()  # how fast the pointer has been going round, read over the last tenth of a second or so
        self._cart_dy = 0.0  # how far a cartridge has been pushed down into the cover (0 = resting)
        self._cart_v = 0.0  # how fast it is moving, in pixels a second (down is positive)
        self._cart_held = False  # grabbed with the mouse
        self._cart_anchor = 0.0  # where the pointer was, less how far down the cartridge already was
        self._cart_flick = 0.0  # how fast the pointer has been going up or down, in pixels a second (smoothed)
        self._cart_moved = 0.0  # when the pointer last moved
        self._cart_anim = False  # springing back
        self._last = 0.0
        self.setMouseTracking(True)
        self.on_top_pad = None  # called with the cover's offset, so the text beside it can line up with the cover
        self._timer = motion.frame_timer(self)  # (a precise timer: the default snaps to the system clock, ~15 ms on Windows, so frames arrive unevenly)
        self._timer.timeout.connect(self._tick)
        self.sync()

    def set_media(self, kind: str, pix: QPixmap | None, system: str = "") -> None:
        """Show `kind` ('disc' or 'cart') with this picture, or nothing (kind '' or no picture). A cartridge must have see-through corners to
        look right, so one without them is not shown; a disc without them is cut round. `system` sets the media's size against the cover
        (a GameCube disc is smaller than a PS1 one, a PS2 disc looks smaller in its taller case) and makes a PSP's picture a UMD."""
        if not kind or pix is None or pix.isNull() or (kind == "cart" and not pix.hasAlphaChannel()):
            kind, pix = "", None
        self._kind, self._source = kind, pix
        spec = mshape.known_spec(system) if kind else None
        if spec is not None and (spec.shape == "cart") != (kind == "cart"):
            spec = None  # (a system whose table entry does not match the picture's kind: use the defaults)
        self._shape = spec.shape if spec else kind
        self._spec_scale = spec.scale if spec else 0.0
        self._umd_disc = self._find_umd_disc(pix) if self._shape == "umd" and pix is not None else None
        if self._shape == "umd" and self._umd_disc is None:  # no disc in the picture: the UMD stays hidden
            self._kind, self._source, self._shape, self._spec_scale = "", None, "", 0.0
        self._angle, self._speed, self._held = 0.0, self.DEGREES_PER_SECOND, False
        self._cart_reset()
        self.unsetCursor()
        self.sync()

    def media_kind(self) -> str:
        return self._kind if self._pix is not None else ""

    def media_source(self) -> tuple[str, QPixmap | None]:
        """('disc' or 'cart', the picture) of the game's own media, or ('', None) when there is none (the loading overlay then draws a plain
        one). A PSP's UMD is a shell and a disc in one picture: it is not used here."""
        if self._pix is None or self._shape == "umd":
            return "", None
        return self._kind, self._source

    def sync(self) -> None:
        """Lay the cover and the media out again. Call it whenever the cover's size changes."""
        cw, ch = self._cover.width(), self._cover.height()
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        self._pix, self._size, right, self._top = None, (0, 0), 0, 0
        self._disc_pix = None
        if self._source is not None and cw > 0 and ch > 0:
            if self._shape == "umd":
                right = self._sync_umd(cw, ch, dpr)
            elif self._kind == "disc":
                d = max(8, round(ch * (self._spec_scale or self.DISC_SCALE)))
                d = min(d, max(8, ch - 2 * self.CORNER_CLEAR))
                self._pix, self._size, right = self._round(self._source, d, dpr), (d, d), d // 2
            else:
                w = max(8, round(cw * (self._spec_scale or self.CART_SCALE)))
                if self._spec_scale:
                    w = max(mshape.MIN_CART_PX, w)
                h = max(8, round(w * self._source.height() / max(1, self._source.width())))
                self._pix = self._source.scaled(round(w * dpr), round(h * dpr), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._pix.setDevicePixelRatio(dpr)
                self._size, self._top = (w, h), h // 2
        self._cover.move(0, self._top)
        self.setFixedSize(cw + right, ch + self._top)
        if callable(self.on_top_pad):
            self.on_top_pad(self._top)
        self._run(self.isVisible())
        self.update()

    @staticmethod
    def _find_umd_disc(pix: QPixmap) -> tuple[float, float, float] | None:
        """Where the round disc is inside a picture of a whole UMD (its shell and the disc), in the picture's own pixels; None when it cannot
        be told (then the UMD is shown still)."""
        img = pix.toImage().convertToFormat(QImage.Format.Format_ARGB32)
        k = max(1, max(img.width(), img.height()) // 400)  # (a smaller copy is plenty to find a circle)
        if k > 1:
            img = img.scaled(img.width() // k, img.height() // k, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
        data, bpl = bytes(img.constBits()), img.bytesPerLine()

        def dark(x: int, y: int) -> bool:  # the disc is dark or coloured; the shell is pale grey and the background white or see-through
            i = y * bpl + x * 4
            b, g, r, a = data[i], data[i + 1], data[i + 2], data[i + 3]
            return a > 128 and (0.3 * r + 0.59 * g + 0.11 * b < 165 or max(r, g, b) - min(r, g, b) > 40)

        found = mshape.find_disc(img.width(), img.height(), dark)
        return None if found is None else (found[0] * k, found[1] * k, found[2] * k)

    def _sync_umd(self, cw: int, ch: int, dpr: float) -> int:
        """Size a UMD: the shell as a share of the cover's height; the disc in it is cut out to turn on its own. Returns how far it sticks out."""
        src = self._source
        side = min(round(ch * 0.9), max(mshape.MIN_UMD_PX, round(ch * self._spec_scale)))
        w = max(8, side)
        h = max(8, round(w * src.height() / max(1, src.width())))
        k = w / max(1, src.width())  # logical pixels per pixel of the picture
        shell = src.scaled(round(w * dpr), round(h * dpr), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        shell.setDevicePixelRatio(dpr)
        self._pix, self._size = shell, (w, h)
        if self._umd_disc is not None:
            cx, cy, r = (v * k for v in self._umd_disc)
            r = max(4.0, r - 1.5)  # (a hair inside the disc's rim, so the shell's own rim stays drawn and no pale edge shows)
            d = max(8, round(2 * r * dpr))
            cut = QPixmap(d, d)
            cut.fill(Qt.GlobalColor.transparent)
            q = QPainter(cut)
            q.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            clip = QPainterPath()
            clip.addEllipse(QRectF(0, 0, d, d))
            q.setClipPath(clip)
            q.drawPixmap(QPointF(0, 0), shell, QRectF(cx * dpr - d / 2, cy * dpr - d / 2, d, d))
            q.end()
            cut.setDevicePixelRatio(dpr)
            self._disc_pix, self._disc_c, self._disc_r = cut, QPointF(cx, cy), d / dpr / 2
        return w // 2

    def _umd_origin(self) -> QPointF:
        """Where the UMD's top left corner is: its middle on the cover's right edge, half behind the cover."""
        w, h = self._size
        return QPointF(self._cover.width() - w / 2, self._top + self._cover.height() / 2 - h / 2)

    def _spins(self) -> bool:
        """Whether something is turning: a disc, or the disc inside a UMD (a UMD that could not be read is shown still)."""
        return self._kind == "disc" and self._pix is not None and (self._shape != "umd" or self._disc_pix is not None)

    @staticmethod
    def _round(source: QPixmap, d: int, dpr: float) -> QPixmap:
        """The picture as a d x d disc: see-through pictures are only scaled, others are cut to a circle."""
        px = round(d * dpr)
        out = QPixmap(px, px)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not source.hasAlphaChannel():
            clip = QPainterPath()
            clip.addEllipse(QRectF(0, 0, px, px))
            p.setClipPath(clip)
        fitted = source.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding if not source.hasAlphaChannel() else Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap((px - fitted.width()) // 2, (px - fitted.height()) // 2, fitted)
        p.end()
        out.setDevicePixelRatio(dpr)
        return out

    def _disc_rect(self) -> QRect:
        d = self._size[0]
        return QRect(self._cover.width() - d // 2 - 1, self._cover.height() // 2 - d // 2 - 1, d + 2, d + 2)

    def _disc_dirty(self) -> QRect:
        """Where the disc changes from one frame to the next: the half that sticks out to the right. The other half is under the cover, and
        asking for it to be repainted would repaint the cover too, on every frame."""
        d = self._size[0]
        if self._shape == "umd":
            o = self._umd_origin()
            return QRect(self._cover.width(), int(o.y()) - 1, d // 2 + 2, self._size[1] + 3)
        return QRect(self._cover.width(), self._top + self._cover.height() // 2 - d // 2 - 1, d // 2 + 2, d + 2)

    def _frame_ms(self) -> int:
        """One frame at the screen's own refresh rate (60, 120 Hz...), so the motion is as smooth as the screen can show it."""
        return motion.frame_ms(self)

    def _run(self, on: bool) -> None:
        """Run only while something is moving: a disc is on screen, or a cartridge is springing back. Not at all when motion is reduced
        (it is then shown still)."""
        spin = on and self._pix is not None and motion.on() and (self._spins() or (self._kind == "cart" and self._cart_anim))
        if spin and not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start(self._frame_ms())
        elif not spin:
            self._timer.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = framemath.step_seconds(now, self._last)  # (a stall, a dragged window say, must not make it lurch)
        self._last = now
        if self._kind == "cart":
            self._cart_advance(dt)
            self.update(self._cart_rect())
            return
        self._advance(dt)
        self.update(self._disc_dirty())

    def _advance(self, dt: float) -> None:
        """Turn the disc for `dt` seconds. A thrown disc's speed eases back to the usual one (through zero if it was thrown the other way)."""
        if self._held:
            return  # the pointer is turning it
        base = self.DEGREES_PER_SECOND
        before = self._speed
        after = base + spinmath.coast(before - base, dt, self.THROW_TAU, self.THROW_DRY)
        self._speed = after
        # the angle moves by the average of the speed over the frame (not its value at the end), so a fast throw is the same
        # at any frame rate, and the first frame after a let-go does not lurch
        self._angle = (self._angle + 0.5 * (before + after) * dt) % 360.0

    # ---- the easter egg: grab the disc and throw it ------------------------------------------------------------
    def _centre(self) -> QPointF:
        if self._shape == "umd":
            return self._umd_origin() + self._disc_c
        return QPointF(self._cover.width(), self._top + self._cover.height() / 2)

    def _on_disc(self, pos: QPointF) -> bool:
        if not self._spins() or not motion.on():
            return False
        c, r = self._centre(), (self._disc_r if self._shape == "umd" else self._size[0] / 2)
        return (pos.x() - c.x()) ** 2 + (pos.y() - c.y()) ** 2 <= r * r

    def _pointer_angle(self, pos: QPointF) -> float:
        c = self._centre()
        return math.degrees(math.atan2(pos.y() - c.y(), pos.x() - c.x()))  # clockwise from the right, as the painter turns

    def _grab(self, pos: QPointF, now: float) -> None:
        self._held, self._grip = True, self._pointer_angle(pos)
        self._track.reset()
        self._speed = 0.0  # (a hand on it stops it: a let-go with no throw puts it down, and it picks up its own speed from there)

    def _near_hub(self, pos: QPointF) -> bool:
        c = self._centre()
        r = (self._disc_r if self._shape == "umd" else self._size[0] / 2) * self.HUB_CLEAR
        return (pos.x() - c.x()) ** 2 + (pos.y() - c.y()) ** 2 < r * r

    def _drag_to(self, pos: QPointF, now: float) -> None:
        if self._near_hub(pos):  # right over the middle the angle flips about with every pixel: wait until the pointer is out of it
            return
        a = self._pointer_angle(pos)
        turn = (a - self._grip + 180.0) % 360.0 - 180.0  # the short way round
        self._angle = (self._angle + turn) % 360.0
        self._grip = a
        self._track.add(now, turn)

    def _release(self, now: float) -> None:
        """Let go: it keeps the speed the pointer was really turning at (read over the last moments, so a hand that had stopped reads as
        stopped), and then coasts back to its own speed."""
        self._held = False
        thrown = spinmath.throw_speed(self._track.speed(now), self.MAX_SPIN)
        self._speed = self.DEGREES_PER_SECOND if thrown is None else thrown
        self._track.reset()
        self._last = time.monotonic()

    # ---- the cartridge: push it down and it springs back up ----------------------------------------------------
    def _cart_reset(self) -> None:
        self._cart_dy = self._cart_v = self._cart_flick = 0.0
        self._cart_held = self._cart_anim = False

    def _cart_rect(self) -> QRect:
        """The part of the cartridge that shows above the cover (the rest is behind it)."""
        w = self._size[0]
        return QRect(round((self._cover.width() - w) / 2) - 2, 0, w + 4, self._top + 1)

    def _on_cart(self, pos: QPointF) -> bool:
        if self._kind != "cart" or self._pix is None or not motion.on():
            return False
        w = self._size[0]
        left = (self._cover.width() - w) / 2
        return left <= pos.x() <= left + w and self._cart_dy <= pos.y() <= self._top  # the part that sticks out, not the cover

    def _cart_pull(self, raw: float) -> float:
        """How far down it goes for a pointer that has moved `raw` pixels: one to one at first, then it resists (a rubber band)."""
        limit = self._top * self.CART_PUSH
        return limit * math.tanh(raw / limit) if raw > 0 and limit > 0 else 0.0

    def _cart_grab(self, pos: QPointF, now: float) -> None:
        self._cart_held, self._cart_anim, self._cart_v = True, False, 0.0
        self._cart_anchor, self._cart_moved, self._cart_flick = pos.y() - self._cart_dy, now, 0.0

    def _cart_drag_to(self, pos: QPointF, now: float) -> None:
        before = self._cart_dy
        self._cart_dy = self._cart_pull(pos.y() - self._cart_anchor)
        if (dt := now - self._cart_moved) >= 0.004:  # (moves a few thousandths of a second apart say nothing about speed)
            self._cart_flick = 0.55 * ((self._cart_dy - before) / dt) + 0.45 * self._cart_flick
            self._cart_moved = now

    def _cart_release(self, now: float) -> None:
        """Let go: it springs back up, carrying the speed the pointer had (unless it was held still first)."""
        self._cart_held = False
        fast = now - self._cart_moved <= self.HOLD_STILL_S
        self._cart_v = max(-self.MAX_CART_SPEED, min(self.MAX_CART_SPEED, self._cart_flick)) if fast else 0.0
        self._cart_flick = 0.0
        self._cart_anim = self._cart_dy > 0.01 or abs(self._cart_v) > 1.0
        self._last = time.monotonic()
        self._run(self.isVisible())

    def _cart_advance(self, dt: float) -> None:
        """Spring it back up for `dt` seconds. At the top it hits its stop and bounces a few times, smaller each time, then rests."""
        if self._cart_held or not self._cart_anim:
            return
        steps = max(1, math.ceil(min(dt, 0.1) / 0.008))  # small steps, so a slow frame cannot throw it about
        h = min(dt, 0.1) / steps
        floor = self._top * self.CART_PUSH
        for _ in range(steps):
            self._cart_v += (-self.CART_SPRING * self._cart_dy - self.CART_DAMPING * self._cart_v) * h
            self._cart_dy += self._cart_v * h
            if self._cart_dy < 0.0:  # it has hit its stop at the top
                self._cart_dy, self._cart_v = 0.0, -self._cart_v * self.CART_BOUNCE
            elif self._cart_dy > floor:  # (a hard flick down) it cannot go further in than this
                self._cart_dy, self._cart_v = floor, min(self._cart_v, 0.0)
        if self._cart_dy < 0.25 and abs(self._cart_v) < 12.0:  # settled
            self._cart_dy, self._cart_v, self._cart_anim = 0.0, 0.0, False
            self._run(self.isVisible())
            self.update(self._cart_rect())

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._on_disc(event.position()):
                self._grab(event.position(), time.monotonic())
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
            if self._on_cart(event.position()):
                self._cart_grab(event.position(), time.monotonic())
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._held:
            self._drag_to(event.position(), time.monotonic())
            self.update(self._disc_dirty())
            event.accept()
            return
        if self._cart_held:
            self._cart_drag_to(event.position(), time.monotonic())
            self.update(self._cart_rect())
            event.accept()
            return
        if self._on_disc(event.position()) or self._on_cart(event.position()):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and (self._held or self._cart_held):
            if self._held:
                self._release(time.monotonic())
            else:
                self._cart_release(time.monotonic())
                self.update(self._cart_rect())
            over = self._on_disc(event.position()) or self._on_cart(event.position())
            self.setCursor(Qt.CursorShape.OpenHandCursor if over else Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._run(True)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._held = False
        self._cart_reset()  # (a cartridge that was mid-bounce is simply at rest when the page comes back)
        self._run(False)

    def paintEvent(self, _event) -> None:  # noqa: N802
        if self._pix is None:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self._size
        if self._shape == "umd":
            o = self._umd_origin()
            p.drawPixmap(o, self._pix)  # the shell stays where it is
            if self._disc_pix is not None:
                p.translate(o + self._disc_c)
                p.rotate(self._angle)  # only the disc inside it turns
                p.drawPixmap(QPointF(-self._disc_r, -self._disc_r), self._disc_pix)
        elif self._kind == "disc":
            p.translate(self._cover.width(), self._top + self._cover.height() / 2)  # the disc's centre is on the cover's right edge: half behind it
            p.rotate(self._angle)
            p.drawPixmap(QPointF(-w / 2, -h / 2), self._pix)
        else:
            p.drawPixmap(QPointF((self._cover.width() - w) / 2, self._cart_dy), self._pix)  # its lower half is behind the cover, which starts half way down it; pushed down, more of it is


class LoadOverlay(QWidget):
    """Lies over a game's page while the game comes in (downloaded, then unpacked if it came as a zip): the game's own disc turns and fills round
    like a clock as it arrives, or its cartridge hops and fills from the bottom with a rippling edge. A picture from the game's page is used when
    there is one; otherwise a plain disc or cartridge is drawn. With Reduce Motion nothing turns or hops, the fill just grows. A Cancel button
    stops the download (not while unpacking)."""

    cancel_clicked = Signal()
    SIZE = 190  # the disc's diameter, or the cartridge's height, in pixels
    SPIN = 150.0  # degrees a second
    HOP_HZ = 1.5  # hops a second
    HOP_PX = 34  # how high the cartridge goes

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self._kind = "disc"
        self._art: QPixmap | None = None
        self._source: QPixmap | None = None
        self._on = False
        self._title = ""
        self._status = ""
        self._goal = 0.0
        self._shown = 0.0
        self._angle = 0.0
        self._phase = 0.0
        self._wave = 0.0
        self._last = 0.0
        self._timer = motion.frame_timer(self)
        self._timer.timeout.connect(self._tick)
        self._cancel = QPushButton("Cancel", self)
        self._cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel.setFixedSize(110, 34)
        self._cancel.clicked.connect(self.cancel_clicked)
        host.installEventFilter(self)
        self.hide()

    @property
    def active(self) -> bool:
        return self._on

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._host and event.type() == QEvent.Type.Resize and self._on:
            self.setGeometry(self._host.rect())
        return False

    # ---- what it shows ---------------------------------------------------------------------------------------
    def begin(self, title: str, kind: str, pix: QPixmap | None) -> None:
        """Start for this game: its name, 'disc' or 'cart', and the picture of that (None = draw a plain one)."""
        self._kind = kind if kind in ("disc", "cart") else "disc"
        self._source = pix if pix is not None and not pix.isNull() and (self._kind == "disc" or pix.hasAlphaChannel()) else None
        self._title, self._status = title, ""
        self._goal = self._shown = 0.0
        self._angle = self._phase = self._wave = 0.0
        self._on = True
        self._cancel.show()
        self._build_art()
        self.setGeometry(self._host.rect())
        self._place()
        self.raise_()
        self.show()
        self._run()
        self.update()

    def progress(self, frac: float, text: str) -> None:
        if not self._on:
            return
        self._goal = max(self._goal, loadmath.clamp01(frac))
        self._status = text
        self._cancel.show()
        if not motion.on() or not self.isVisible():
            self._shown = self._goal
        self.update()

    def unpacking(self, text: str) -> None:
        """The download is in and is being unpacked: full, nothing to cancel."""
        if not self._on:
            return
        self._goal, self._status = 1.0, text
        self._cancel.hide()
        if not motion.on() or not self.isVisible():
            self._shown = 1.0
        self.update()

    def finish(self) -> None:
        if not self._on:
            return
        self._on = False
        self._timer.stop()
        self.hide()

    # ---- the pictures ----------------------------------------------------------------------------------------
    def _dpr(self) -> float:
        return self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0

    def _build_art(self) -> None:
        dpr = self._dpr()
        if self._kind == "disc":
            src = self._source if self._source is not None else self._plain_disc(self.SIZE, dpr)
            self._art = CoverStage._round(src, self.SIZE, dpr)
            return
        h = self.SIZE
        if self._source is not None:
            w = max(8, round(h * self._source.width() / max(1, self._source.height())))
            if w > h:  # (a wide picture: keep it inside the same room)
                w, h = h, max(8, round(h * self._source.height() / max(1, self._source.width())))
            art = self._source.scaled(round(w * dpr), round(h * dpr), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        else:
            art = self._plain_cart(round(h * 0.82), h, dpr)
        art.setDevicePixelRatio(dpr)
        self._art = art

    @staticmethod
    def _plain_disc(d: int, dpr: float) -> QPixmap:
        """A silvery disc with a hole, for a game whose picture was not found."""
        px = round(d * dpr)
        out = QPixmap(px, px)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = px / 2
        grad = QConicalGradient(c, c, 0)
        for stop, colour in ((0.0, "#e9edf2"), (0.2, "#9aa3b0"), (0.4, "#f4f6f9"), (0.6, "#8d96a3"), (0.8, "#e3e8ee"), (1.0, "#e9edf2")):
            grad.setColorAt(stop, QColor(colour))
        p.setBrush(grad)
        p.setPen(QPen(QColor(0, 0, 0, 70), max(1.0, px / 120)))
        p.drawEllipse(QRectF(1, 1, px - 2, px - 2))
        p.setBrush(QColor(255, 255, 255, 50))
        p.drawEllipse(QRectF(c - px * 0.24, c - px * 0.24, px * 0.48, px * 0.48))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)  # the hole
        p.setBrush(Qt.GlobalColor.black)
        p.drawEllipse(QRectF(c - px * 0.07, c - px * 0.07, px * 0.14, px * 0.14))
        p.end()
        out.setDevicePixelRatio(dpr)
        return out

    @staticmethod
    def _plain_cart(w: int, h: int, dpr: float) -> QPixmap:
        """A grey cartridge with a label, for a game whose picture was not found."""
        out = QPixmap(round(w * dpr), round(h * dpr))
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(dpr, dpr)
        body = QPainterPath()
        body.addRoundedRect(QRectF(1, 1, w - 2, h - 2), w * 0.07, w * 0.07)
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, QColor("#b9bfc8"))
        grad.setColorAt(1.0, QColor("#7e8692"))
        p.setBrush(grad)
        p.setPen(QPen(QColor(0, 0, 0, 80), 1.2))
        p.drawPath(body)
        p.setBrush(QColor("#e8ebef"))  # the label
        p.drawRoundedRect(QRectF(w * 0.12, h * 0.1, w * 0.76, h * 0.5), w * 0.04, w * 0.04)
        p.setBrush(QColor("#3d434d"))  # the slot at the bottom
        p.drawRoundedRect(QRectF(w * 0.18, h * 0.78, w * 0.64, h * 0.1), 2, 2)
        p.end()
        return out

    # ---- time ------------------------------------------------------------------------------------------------
    def _run(self) -> None:
        if self._on and self.isVisible() and motion.on():
            if not self._timer.isActive():
                self._last = time.monotonic()
                self._timer.start(motion.frame_ms(self))
        else:
            self._timer.stop()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._run()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = framemath.step_seconds(now, self._last)
        self._last = now
        self._shown = loadmath.ease(self._shown, self._goal, dt)
        self._angle = (self._angle + self.SPIN * dt) % 360.0
        self._phase = (self._phase + 2.0 * math.pi * self.HOP_HZ * dt) % (2.0 * math.pi * 1000.0)
        self._wave = (self._wave + 5.0 * dt) % (2.0 * math.pi * 1000.0)
        self.update()

    # ---- drawing ---------------------------------------------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def _centre(self) -> QPointF:
        return QPointF(self.width() / 2, self.height() / 2 - 36)

    def _place(self) -> None:
        c = self._centre()
        self._cancel.move(round(c.x() - self._cancel.width() / 2), round(c.y() + self.SIZE / 2 + 92))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        event.accept()  # (the page underneath cannot be clicked while the game comes in)

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._on or self._art is None:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(6, 8, 14, 205))
        c = self._centre()
        if self._kind == "disc":
            self._paint_disc(p, c)
        else:
            self._paint_cart(p, c)
        p.setPen(T.fg)
        title_font = QFont(self.font())
        title_font.setPointSizeF(title_font.pointSizeF() * 1.35)
        title_font.setBold(True)
        p.setFont(title_font)
        box = QRectF(c.x() - 260, c.y() + self.SIZE / 2 + 22, 520, 32)
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, p.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, int(box.width())))
        p.setPen(T.fg3)
        p.setFont(self.font())
        p.drawText(QRectF(c.x() - 260, c.y() + self.SIZE / 2 + 56, 520, 26), Qt.AlignmentFlag.AlignCenter, self._status)

    def _paint_disc(self, p: QPainter, c: QPointF) -> None:
        r = self.SIZE / 2
        p.save()  # the whole disc, faint, turning
        p.translate(c)
        p.rotate(self._angle)
        p.setOpacity(0.26)
        p.drawPixmap(QPointF(-r, -r), self._art)
        p.restore()
        lit = QPainterPath()  # the lit part: a wedge from 12 o'clock round to the right (the picture turns under it; the wedge does not)
        if self._shown >= 0.999:
            lit.addEllipse(c, r + 1, r + 1)
        elif self._shown > 0.0:
            lit.moveTo(c)
            lit.arcTo(QRectF(c.x() - r - 1, c.y() - r - 1, 2 * r + 2, 2 * r + 2), 90.0, -loadmath.sweep_degrees(self._shown))
            lit.closeSubpath()
        else:
            return
        p.save()
        p.setClipPath(lit)
        p.translate(c)
        p.rotate(self._angle)
        p.drawPixmap(QPointF(-r, -r), self._art)
        p.restore()

    def _paint_cart(self, p: QPainter, c: QPointF) -> None:
        w, h = self._art.width() / self._art.devicePixelRatio(), self._art.height() / self._art.devicePixelRatio()
        ground = c.y() + self.SIZE / 2
        lift, squash = loadmath.hop(self._phase if motion.on() else math.pi / 2)
        if not motion.on():
            lift, squash = 0.0, 0.0
        p.setPen(Qt.PenStyle.NoPen)  # its shadow on the ground: smaller and fainter the higher it is
        p.setBrush(QColor(0, 0, 0, round(120 * (1.0 - 0.6 * lift))))
        sw = w * (0.85 - 0.3 * lift)
        p.drawEllipse(QRectF(c.x() - sw / 2, ground - 4, sw, 10))
        p.save()
        p.translate(c.x(), ground - lift * self.HOP_PX)  # the cartridge's bottom middle
        p.scale(1.0 + 0.07 * squash, 1.0 - 0.09 * squash)
        p.setOpacity(0.26)
        p.drawPixmap(QPointF(-w / 2, -h), self._art)
        p.setOpacity(1.0)
        if self._shown > 0.0:
            top = -h * self._shown  # the colour's top edge, with a ripple
            amp = loadmath.wave_amplitude(self._shown, 4.0)
            edge = QPainterPath()
            edge.moveTo(-w / 2 - 1, 2)
            steps = 28
            for i in range(steps + 1):
                x = i / steps
                edge.lineTo(-w / 2 - 1 + (w + 2) * x, top + loadmath.wave(x, self._wave, amp))
            edge.lineTo(w / 2 + 1, 2)
            edge.closeSubpath()
            p.setClipPath(edge)
            p.drawPixmap(QPointF(-w / 2, -h), self._art)
        p.restore()


class StatStrip(QFrame):
    """The facts about a game (released, time played, last played, genre) as one rounded panel, its cells divided by thin lines, rather than
    four separate boxes. Add `StatTile`s with `add`; the strip draws the panel and the dividers."""

    def __init__(self, backdrop: "BackdropView | None" = None):
        super().__init__()
        self.setObjectName("statStrip")
        self._backdrop = backdrop  # the picture behind the page: the panel shows it blurred and darkened
        if backdrop is not None:
            backdrop.artChanged.connect(self.update)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(4, 4, 4, 4)
        self._lay.setSpacing(0)
        T.bind(self, self._restyle)

    def add(self, tile: "StatTile", stretch: int = 1) -> None:
        if self._lay.count():
            line = QFrame()
            line.setFixedWidth(1)
            line.setObjectName("statDivider")
            self._lay.addWidget(line)
        self._lay.addWidget(tile, stretch)
        self._restyle()

    def paintEvent(self, _event) -> None:
        """A frosted panel: the game's picture behind it, blurred, under a dark wash (a light one on a light theme) that is mostly see-through."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
        p.setClipPath(shape)
        if self._backdrop is not None:
            top_left = self.mapTo(self._backdrop, QPoint(0, 0))
            p.drawPixmap(0, 0, self._backdrop.frosted(QRect(top_left, self.size())))
        light = T.bg.lightness() > 128
        p.fillPath(shape, QColor(255, 255, 255, 110) if light else QColor(0, 0, 0, 105))
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 30) if not light else QColor(0, 0, 0, 30), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)

    def _restyle(self) -> None:
        self.setStyleSheet(f"QFrame#statDivider {{ background: {T.card_border.name()}; border: none; margin: 10px 0; }}")
        self.update()


class StatTile(QFrame):
    """One cell of the StatStrip: an icon in a soft round chip, a small caption and a single value ('-' in a quiet colour when there is nothing to show)."""

    def __init__(self, icon: str, caption: str):
        super().__init__()
        self.setObjectName("statTile")
        self._icon, self._empty = icon, True
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 7, 12, 7)
        lay.setSpacing(12)
        self.glyph = QLabel()
        self.glyph.setFixedSize(34, 34)
        self.glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.glyph, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.caption = QLabel(caption)
        self.value = ElideLabel()
        self.value.set_full_text("-")
        col.addStretch(1)
        col.addWidget(self.caption)
        col.addWidget(self.value)
        col.addStretch(1)
        lay.addLayout(col, 1)
        T.bind(self, self._restyle)

    def set_value(self, text: str, tip: str = "") -> None:
        self._empty = not text
        self.value.set_full_text(text or "-")
        self.setToolTip(tip or text)
        self._restyle()

    def _restyle(self) -> None:
        a = T.accent_text
        self.setStyleSheet("QFrame#statTile { background: transparent; border: none; }"
                           "QLabel { background: transparent; border: none; }")
        self.glyph.setStyleSheet(f"background: rgba({a.red()}, {a.green()}, {a.blue()}, 38); border-radius: 17px;")  # a soft chip of the accent colour
        self.glyph.setPixmap(icons.pixmap(self._icon, a if not self._empty else T.fg3, 17))
        set_css(self.caption, f"color: {T.fg3.name()}; font-size: 9pt; font-weight: 600;")
        set_css(self.value, f"color: {(T.fg3 if self._empty else T.title).name()}; font-size: 11.5pt; font-weight: 700;")


class StarRating(QWidget):
    """Five stars the player clicks to rate a game. Clicking the star that is already the rating clears it. `changed` is sent with the new
    number of stars (0 = none) only when the player clicks, never when `set_value` is called."""

    changed = Signal(int)
    STAR = 22  # one star's size, in pixels

    def __init__(self, value: int = 0, editable: bool = True):
        super().__init__()
        self._value, self._hover, self._editable = gm.clamp_rating(value), 0, editable
        self.setFixedSize(self.STAR * gm.MAX_RATING + 4 * 3, self.STAR + 4)
        self.setMouseTracking(True)
        if editable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Your rating. Click a star to rate this game; click the same star again to clear it.")
        T.bind(self, self.update)

    def value(self) -> int:
        return self._value

    def set_value(self, value: int) -> None:
        self._value = gm.clamp_rating(value)
        self.update()

    def _star_at(self, x: float) -> int:
        return max(1, min(gm.MAX_RATING, int(x // (self.STAR + 3) + 1)))

    def mouseMoveEvent(self, e) -> None:
        if self._editable:
            self._hover = self._star_at(e.position().x())
            self.update()

    def leaveEvent(self, _e) -> None:
        self._hover = 0
        self.update()

    def mouseReleaseEvent(self, e) -> None:
        if self._editable and e.button() == Qt.MouseButton.LeftButton:
            star = self._star_at(e.position().x())
            self._value = 0 if star == self._value else star
            self.update()
            self.changed.emit(self._value)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shown = self._hover or self._value
        for i in range(gm.MAX_RATING):
            on = i < shown
            p.setPen(QPen(T.warn if on else T.fg3, 1.4))
            p.setBrush(T.warn if on else Qt.BrushStyle.NoBrush)
            p.drawPolygon(star_polygon(2 + self.STAR / 2 + i * (self.STAR + 3), self.height() / 2 + 0.5, self.STAR / 2 - 1))
        p.end()


class NotesEdit(QPlainTextEdit):
    """The notes box on a game's page. `committed` is sent with the text shortly after typing stops, and at once when the box loses focus."""

    committed = Signal(str)
    MIN_H, MAX_H = 64, 360  # the box is two lines tall while empty, grows with what is typed, and scrolls past MAX_H

    def __init__(self):
        super().__init__()
        self.setPlaceholderText("Your own notes: where you got to, tips, what to try next")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)
        self._fit()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(700)
        self._timer.timeout.connect(lambda: self.committed.emit(self.toPlainText()))
        self.textChanged.connect(self._timer.start)

    def _fit(self, *_args) -> None:
        """Be as tall as the text needs (a plain-text document counts its height in lines, wrapped ones included)."""
        lines = max(1, int(self.document().size().height()))
        need = lines * self.fontMetrics().lineSpacing() + int(self.document().documentMargin() * 2) + self.frameWidth() * 2 + 14
        self.setFixedHeight(max(self.MIN_H, min(self.MAX_H, need)))

    def set_text(self, text: str) -> None:
        """Show another game's notes (nothing is sent; call `flush` first if the last game's are still pending)."""
        self._timer.stop()
        if self.toPlainText() != text:
            self.blockSignals(True)
            self.setPlainText(text)
            self.blockSignals(False)
        self._fit()

    def flush(self) -> None:
        """Send what was typed now, if it has not been sent yet."""
        if self._timer.isActive():
            self._timer.stop()
            self.committed.emit(self.toPlainText())

    def focusOutEvent(self, e) -> None:
        self.flush()
        super().focusOutEvent(e)


class Pill(QPushButton):
    """A rounded filter button: grey until it is chosen, then tinted with its own colour."""

    def __init__(self, text: str, colour: QColor):
        super().__init__(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        T.bind_css(self, lambda: (
            f"QPushButton {{ background: {T.input.name()}; color: {T.fg3.name()}; border: 1px solid {T.card_border.name()}; border-radius: 16px; "
            f"padding: 0 16px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {T.hover.name()}; color: {T.fg2.name()}; }}"
            f"QPushButton:checked {{ background: {_tint(colour, 44)}; color: {colour.name()}; border: 1px solid {_tint(colour, 190)}; }}"))


PAGE_MIN_H = 560  # the Games page is never shorter than this while there are games (the window scrolls instead); with none it fits the window


class LibraryLogo(QWidget):
    """The picture on the empty page: three posters fanned out, the one in front carrying a game pad."""

    def __init__(self, size: int = 120):
        super().__init__()
        self.setFixedSize(size, size)

    def set_side(self, size: int) -> None:
        if size != self.width():
            self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cw, ch = w * 0.46, h * 0.64
        for angle, dx, alpha in ((-13, -w * 0.20, 70), (13, w * 0.20, 70), (0, 0, 255)):
            p.save()
            p.translate(w / 2 + dx, h * 0.54)
            p.rotate(angle)
            card = QRectF(-cw / 2, -ch / 2, cw, ch)
            if alpha == 255:
                grad = QLinearGradient(card.topLeft(), card.bottomRight())
                grad.setColorAt(0.0, QColor("#5b9bd5"))
                grad.setColorAt(1.0, QColor("#9a5bd6"))
                p.setBrush(grad)
                p.setPen(Qt.PenStyle.NoPen)
            else:
                edge = QColor(T.accent)
                edge.setAlpha(120)
                fill = QColor(T.accent)
                fill.setAlpha(alpha // 3)
                p.setBrush(fill)
                p.setPen(QPen(edge, 1.4))
            p.drawRoundedRect(card, 9, 9)
            p.restore()
        glyph = icons.pixmap("gamepad", QColor("#ffffff"), int(w * 0.30))
        p.drawPixmap(int(w / 2 - w * 0.15), int(h * 0.54 - w * 0.15), glyph)


class EmptyLibrary(QWidget):
    """What the Games page shows with no games: no card, just the logo, a line and one button.

    Like the selection bar it floats over the window's visible area (the scroll area's viewport) rather than sitting in the page, so it
    is centred in what the window really shows however tall the page behind it is, and it never needs the page to scroll. When the window
    is short the logo and the line under the title shrink (then go), so the button is always in view."""

    TIERS = ((120, True), (84, True), (56, False), (0, False))  # (logo size, show the line under the title), biggest first

    def __init__(self, on_choose):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 24)  # the margin lifts the block a touch above true centre, which looks centred
        lay.setSpacing(10)
        lay.addStretch(1)
        self._logo = LibraryLogo()
        lay.addWidget(self._logo, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(8)
        title = QLabel("Build your library")
        T.bind_css(title, lambda: f"font-size: 20pt; font-weight: 700; color: {T.title.name()}; background: transparent;")
        lay.addWidget(title, 0, Qt.AlignmentFlag.AlignHCenter)
        sub = QLabel("Pick the folder that holds your games. Distill finds them, works out each platform and adds covers.\nNothing in the folder is changed.")
        sub.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        sub.setWordWrap(True)
        T.bind_css(sub, lambda: f"color: {T.fg3.name()}; background: transparent;")
        self._title, self._sub = title, sub
        lay.addWidget(sub, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(10)
        pick = accent_button("Choose library folder...")
        pick.setMinimumHeight(40)
        pick.setMinimumWidth(230)
        pick.clicked.connect(on_choose)
        self.pick = pick
        lay.addWidget(pick, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(1)
        self._empty = False  # the library has no games
        self._page_on = False  # the grid's page is the one showing
        self.hide()

    def attach(self, host: QWidget) -> None:
        """Move onto the window's visible area (the scroll area's viewport), once, and keep covering it."""
        if self.parentWidget() is host:
            return
        self.setParent(host)
        host.installEventFilter(ResizeWatch(self, self.place))
        self._sync()

    def place(self) -> None:
        host = self.parentWidget()
        if host is not None:
            self.setGeometry(0, 0, host.width(), host.height())

    def set_empty(self, empty: bool) -> None:
        self._empty = empty
        self._sync()

    def page_shown(self, shown: bool) -> None:
        self._page_on = shown
        self._sync()

    def _sync(self) -> None:
        show = self._empty and self._page_on and self.parentWidget() is not None
        if show:
            self.place()
            self._fit()
        self.setVisible(show)
        if show:
            self.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """Use the biggest logo and wording that fit in the height there is."""
        lay = self.layout()
        width = max(160, min(460, self.width() - 48))
        wrap = getattr(Qt.TextFlag.TextWordWrap, "value", Qt.TextFlag.TextWordWrap)
        text_h = self._sub.fontMetrics().boundingRect(QRect(0, 0, width, 10000), int(wrap), self._sub.text()).height()
        self._sub.setFixedSize(width, text_h + 4)  # worked out here: a wrapped label's own height-for-width comes out too short in a box this wide
        for side, with_line in self.TIERS:
            self._logo.setVisible(side > 0)
            if side:
                self._logo.set_side(side)
            self._sub.setVisible(with_line)
            lay.invalidate()
            if lay.totalSizeHint().height() <= self.height():
                break


class SelectionBar(QFrame):
    """The bar that slides up from the bottom of the grid while games are selected: add them to a platform, favourite them, remove them."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("gmBar")
        self.setFixedHeight(56)
        T.bind_css(self, lambda: f"QFrame#gmBar {{ background: {T.card.name()}; border: 1px solid {T.border.name()}; border-radius: 16px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 8, 10, 8)
        lay.setSpacing(8)
        self.count = QLabel()
        T.bind_css(self.count, lambda: f"color: {T.title.name()}; font-weight: 700; background: transparent;")
        self.all_btn = QPushButton("Select all")
        self.platform_btn = QPushButton("Add to...")
        self.platform_btn.setToolTip("Add the selected games to a collection or move them to a platform.")
        self.fav_btn = QPushButton("Favourite")
        self.match_btn = QPushButton("Get info")
        self.match_btn.setToolTip("Look the selected games up in the LaunchBox Games Database and fill in their developer, publisher, year and genre where empty.")
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setToolTip("Take the selected games out of the library. Their files are not deleted.")
        self.close_btn = QToolButton()
        self.close_btn.setIcon(QIcon(icons.pixmap("close", T.fg2, 16)))
        self.close_btn.setToolTip("Clear the selection (Esc)")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setAutoRaise(True)
        for b in (self.all_btn, self.platform_btn, self.match_btn, self.fav_btn, self.remove_btn):
            b.setMinimumHeight(36)
        symbolize(self.all_btn, "select-all", "Select all", width=44)
        symbolize(self.platform_btn, "plus", width=56)  # (wider: it has a menu arrow beside its symbol)
        symbolize(self.match_btn, "info", width=44)
        symbolize(self.remove_btn, "trash", width=44, danger=True)
        self._fav_all = False  # the selected games are all favourites already: the button then takes them off
        self.fav_btn.setText("")
        self.fav_btn.setFixedSize(44, 36)
        self.fav_btn.setIconSize(QSize(18, 18))
        self.fav_btn.setProperty("tight", True)
        T.bind(self.fav_btn, self._paint_fav)
        self.set_all_favourite(False)
        lay.addWidget(self.count)
        lay.addStretch(1)
        lay.addWidget(SegmentedStrip().add_all(self.all_btn, self.platform_btn, self.match_btn, self.fav_btn))
        lay.addWidget(self.remove_btn)  # (apart: the destructive one stays quiet until it is pointed at)
        lay.addWidget(self.close_btn)
        self._open = False
        self._page_on = False
        self._follow: Follow | None = None
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._settled)
        self.hide()

    def attach(self, host: QWidget) -> None:
        """Move the bar onto the window's visible area (the scroll area's viewport), once, and keep it at that area's bottom."""
        if self.parentWidget() is host:
            return
        self.setParent(host)
        self._follow = Follow(self)
        host.installEventFilter(self._follow)
        self.place()
        if self._open and self._page_on:  # setParent hid it
            self.show()
            self.raise_()

    def page_shown(self, shown: bool) -> None:
        self._page_on = shown
        if shown and self._open:
            self.place()
            self.show()
            self.raise_()
        elif not shown:
            self._anim.stop()
            self.hide()

    def _spots(self) -> tuple[int, int, int]:
        """(width, x, y when shown); the bar rests just above the grid's bottom edge and hides just below it."""
        host = self.parentWidget()
        width = max(320, min(720, host.width() - 32))
        return width, (host.width() - width) // 2, host.height() - self.height() - 18

    def place(self) -> None:
        """Keep the bar where it belongs after the page has been resized."""
        width, x, shown = self._spots()
        self.setFixedWidth(width)
        if self._open and self._page_on and not self._anim.state() == QPropertyAnimation.State.Running:
            self.move(x, shown)

    def set_all_favourite(self, on: bool) -> None:
        """The favourite button's star: filled (and 'Unfavourite') when every selected game is a favourite already."""
        self._fav_all = on
        self.fav_btn.setToolTip("Unfavourite" if on else "Favourite")
        self.fav_btn.setAccessibleName("Unfavourite" if on else "Favourite")
        self._paint_fav()

    def _paint_fav(self) -> None:
        self.fav_btn.setIcon(icons.icon("heart-filled", FAV_COLOUR, 18) if self._fav_all else icons.icon("heart", T.fg, 18))

    def set_open(self, open_: bool) -> None:
        if open_ == self._open:
            self.place()
            return
        self._open = open_
        self._anim.stop()
        width, x, shown = self._spots()
        hidden = self.parentWidget().height() + 6
        self.setFixedWidth(width)
        if open_ and self._page_on:
            self.move(x, hidden if not self.isVisible() else self.y())
            self.show()
            self.raise_()
        end = QPoint(x, shown if open_ else hidden)
        if not motion.on() or not self._page_on:
            self.move(end)
            if not open_:
                self.hide()
            return
        self._anim.setStartValue(self.pos())
        self._anim.setEndValue(end)
        self._anim.start()

    def _settled(self) -> None:
        if not self._open:
            self.hide()


class Follow(QObject):
    """Keeps a bar at the bottom of the window's visible area: it listens for the area being resized."""

    def __init__(self, bar: SelectionBar):
        super().__init__(bar)
        self.bar = bar

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self.bar.place()
        return False


class ResizeWatch(QObject):
    """Calls `fn` whenever the widget it is installed on (as an event filter) changes size."""

    def __init__(self, parent: QObject, fn):
        super().__init__(parent)
        self._fn = fn

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self._fn()
        return False


class GridPage(QWidget):
    """The grid's page. The selection bar belongs to the visible area, not to this page (the page can be taller than the window), so it is only
    shown while this page is."""

    def __init__(self):
        super().__init__()
        self.bar: SelectionBar | None = None
        self.empty: EmptyLibrary | None = None  # the 'Build your library' block, which floats over the visible area while this page shows

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.bar is not None:
            self.bar.page_shown(True)
        if self.empty is not None:
            self.empty.page_shown(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if self.bar is not None:
            self.bar.page_shown(False)
        if self.empty is not None:
            self.empty.page_shown(False)


class ButtonFill(QWidget):
    """Lies over a button while something installs and fills it from the left as the download comes in, with the same rippling edge as the
    emulator cards' fill. Clicks pass straight through it."""

    def __init__(self, button: QWidget):
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._button = button
        self._frac = 0.0  # what is shown, 0..1
        self._goal = 0.0  # what it is moving to
        self._phase = 0.0
        self._on = False
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._step)
        self._clock = motion.FrameClock()
        self._ripple = motion.frame_timer(self)
        self._ripple.timeout.connect(self._tick)
        self.hide()

    def begin(self) -> None:
        self._on, self._frac, self._goal = True, 0.0, 0.0
        self.setGeometry(self._button.rect())
        self.raise_()
        self.show()
        if motion.on():
            self._clock.reset()
            self._ripple.start(motion.frame_ms(self))

    def progress(self, frac: float) -> None:
        if not self._on:
            return
        self._goal = max(self._goal, min(1.0, max(0.0, frac)))
        self._anim.stop()
        if not motion.on() or not self.isVisible():
            self._step(self._goal)
            return
        self._anim.setDuration(220)
        self._anim.setStartValue(self._frac)
        self._anim.setEndValue(self._goal)
        self._anim.start()

    def finish(self) -> None:
        self._on = False
        self._ripple.stop()
        self._anim.stop()
        self._frac = 0.0
        self.hide()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.setGeometry(self._button.rect())

    def _step(self, value) -> None:
        self._frac = float(value)
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 8.75 * self._clock.dt()) % (2 * math.pi)  # 8.75 radians a second: what 0.35 a frame was at 25 fps
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._on or self._frac <= 0:
            return
        w, h = self.width(), self.height()
        edge = w * self._frac
        amp = fillmath.wave_amplitude(self._frac, min(9.0, w * 0.03)) if motion.on() else 0.0
        wave = lambda y: edge + amp * math.sin(2 * math.pi * y / max(1, h) + self._phase)  # noqa: E731
        water = QPainterPath()  # everything left of the rippling edge: the part that is in
        water.moveTo(0, 0)
        water.lineTo(wave(0), 0)
        for y in range(3, h + 3, 3):
            water.lineTo(wave(min(y, h)), min(y, h))
        water.lineTo(0, h)
        water.closeSubpath()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 8, 8)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipPath(clip.intersected(water))
        p.fillRect(self.rect(), QColor(255, 255, 255, 70))
        p.end()
