"""PC Recomps page: a poster grid of native PC ports, a page per project with install / update / play, and a toggle that
shows only the projects the player added. All the work is in `distill.recomps`; this file lays it out."""
from __future__ import annotations

import dataclasses
import html
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, QStandardPaths, Qt, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QFont, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QProgressBar, QPushButton, QSpinBox, QStyledItemDelegate, QStyle, QTextBrowser, QToolButton, QVBoxLayout, QWidget, QWidgetAction,
)

from ..artqueue import ArtQueue
from .. import gamemedia as mm
from .. import games as library_games
from .. import needs
from .perf import LruDict, debounce_text
from .. import recompaddons
from .. import recompcard as cc
from .. import recompcopy
from .. import recompmatch
from .. import recompstate
from .. import lbdump
from .. import recomps as rc
from .. import sources as game_sources
from ..systems import SYSTEM_NAMES
from . import flight, icons, motion, msgbox
from .emu_cards import LAUNCHBOX_COLOUR, Callout, chip_css, clear_layout, break_path, FactList, pill_css, section_header, SourceChip, tint, TwoColumn
from .motion import smooth_scroll
from .theme import AlignC, AlignL, AlignV, T
from . import pinmath
from .pinshape import paint_pin, pin_icon
from .recomp_card import CardView, GameCard
from .recomp_dialog import AddRecompDialog, CoverSearchDialog, read_picture
from .recomp_match_dialog import MatchGameDialog
from .posterart import paint_placeholder, placeholder_pixmap
from .recomp_group import GroupPicker
from .source_dialog import SourceDialog
from .uninstall_dialog import Entry, RemoveError, UninstallDialog
from .widgets import accent_button, AnimRadio, BackdropView, Card, detail_shell, FolderStrip, ModalStack, SegmentedStrip, hint, symbolize

POSTER_W, POSTER_H = 176, 250  # the cover, 7:10
CELL_W, CELL_H = 196, 346
DETAIL_W, DETAIL_H = 220, 314
POSTER_CARD = QSize(92, 130)  # the cover on the Game card
ID_ROLE, STATE_ROLE = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1
ART_CACHE_MAX = 400
PIN_BOX = 26  # the round pin badge on a poster
PREFETCH = 48  # posters asked for ahead of being painted, when the local database makes them cheap
ART_WORKERS_LOCAL = 12  # ...with the local LaunchBox database the posters only come off the picture servers (paced by lbthrottle), so more at once
ART_WORKERS = 6  # posters fetched at once, only for what is on screen; a rate-limit answer from SteamGridDB is waited out, never taken for a miss


def cover_pixmap(path: Path | None, w: int, h: int, dpr: float = 1.0) -> QPixmap | None:
    """The whole picture scaled to fit inside w x h, or None when it can't be read. Box art comes in every shape (N64 boxes are wider
    than tall), so this never crops (the grid's posters are cut to one shape afterwards: poster_fill) - and never padded either: the picture keeps its own shape and whoever draws it sizes the
    poster to match (`art_rect` in the grid, the cover label on the page), so there are no grey bars beside a narrow cover."""
    if path is None:
        return None
    pix = QPixmap(str(path))
    if pix.isNull():
        return None
    pix = pix.scaled(int(w * dpr), int(h * dpr), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    pix.setDevicePixelRatio(dpr)
    return pix


def cover_image(path: Path | None, w: int, h: int, dpr: float = 1.0):
    """cover_pixmap's picture as a QImage, which (unlike a pixmap) may be made on a worker thread. None when it can't be read."""
    if path is None:
        return None
    img = QImage(str(path))
    if img.isNull():
        return None
    img = img.scaled(int(w * dpr), int(h * dpr), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    img.setDevicePixelRatio(dpr)
    return img


def poster_fill(pix: QPixmap, w: int, h: int) -> QPixmap:
    """The cover as a poster of exactly w x h, so every poster in the grid is the same shape. A cover close to portrait is scaled to
    fill it and trimmed at the edges (a box a few per cent off 7:10 loses next to nothing); one far from it (an N64 box, a wide
    banner) is shown whole, centred on the card colour, rather than cut in half."""
    dpr = pix.devicePixelRatio() or 1.0
    tw, th = max(1, int(w * dpr)), max(1, int(h * dpr))
    out = QPixmap(tw, th)
    out.setDevicePixelRatio(dpr)
    out.fill(T.card)
    if pix.width() <= 0 or pix.height() <= 0:
        return out
    shape, want = pix.width() / pix.height(), w / h
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if abs(shape - want) / want <= 0.3:
        fit = pix.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap(0, 0, fit, (fit.width() - tw) // 2, (fit.height() - th) // 2, tw, th)
    else:
        fit = pix.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap((tw - fit.width()) // 2, (th - fit.height()) // 2, fit)
    p.end()
    return out


def title_lines(fm, text: str, width: int) -> list[str]:
    """A game's title in at most two lines of the given width, the second elided when it still doesn't fit."""
    if fm.horizontalAdvance(text) <= width:
        return [text]
    first = ""
    words = text.split()
    for n, word in enumerate(words):
        trial = f"{first} {word}".strip()
        if fm.horizontalAdvance(trial) > width and first:
            return [first, fm.elidedText(" ".join(words[n:]), Qt.TextElideMode.ElideRight, width)]
        first = trial
    return [fm.elidedText(text, Qt.TextElideMode.ElideRight, width)]  # (one very long word)


def art_rect(slot: QRectF, pix: QPixmap | None) -> QRectF:
    """Where a cover goes inside its slot: as large as fits, in its own shape, centred across and resting on the bottom edge so the
    name under it stays close. With no picture (a placeholder card) it is the whole slot."""
    if pix is None:
        return slot
    dpr = pix.devicePixelRatio() or 1.0
    pw, ph = pix.width() / dpr, pix.height() / dpr
    if pw <= 0 or ph <= 0:
        return slot
    k = min(slot.width() / pw, slot.height() / ph)
    w, h = pw * k, ph * k
    return QRectF(slot.x() + (slot.width() - w) / 2, slot.bottom() - h, w, h)


class CoverLoader(QObject):
    """Shared two-worker disk queue for both grids. Only QImages cross threads."""
    loaded = Signal(str, object, object, bool)
    MAX_PENDING = 128

    def __init__(self, window, ready):
        super().__init__(window)
        if not hasattr(window, "_cover_workers"):
            window._cover_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="grid-cover")
        self._pool = window._cover_workers
        self._pending = {}
        self._ready = ready
        self.loaded.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def discard(self, gid):
        job = self._pending.pop(gid, None)
        if job:
            job[3].cancel()

    def request(self, entry, target, key, dpr):
        if entry.id in self._pending:
            return
        # A fast scrollbar drag should never leave thousands of obsolete
        # reads ahead of the covers that have just entered the viewport.
        dropped = None
        if len(self._pending) >= self.MAX_PENDING:
            dropped = next(iter(self._pending))
            self.discard(dropped)
        ticket = object()
        job = self._pool.submit(self._read, target, key, dpr, ticket)
        self._pending[entry.id] = (ticket, entry, key, job)
        return dropped

    def _read(self, target, key, dpr, ticket):
        image, settled = None, False
        try:
            path = rc.cached_cover(target)
            settled = rc.cover_settled(target, key)
            image = cover_image(path, DETAIL_W, DETAIL_H, dpr)
        except (OSError, ValueError, RuntimeError):
            pass  # the cache can be moved or rewritten while scrolling
        try:
            self.loaded.emit(target.id, ticket, image, settled)
        except RuntimeError:
            pass  # the window closed

    def _deliver(self, gid, ticket, image, settled):
        job = self._pending.get(gid)
        if job and job[0] is ticket:
            del self._pending[gid]
            self._ready(job[1], job[2], QPixmap.fromImage(image) if image is not None else None, settled)


def rounded_pixmap(pix: QPixmap, radius: int = 16) -> QPixmap:
    """The picture with round corners and a hairline edge, the way the grid draws its posters (the poster grid clips as it paints)."""
    dpr = pix.devicePixelRatio() or 1.0
    w, h = pix.width() / dpr, pix.height() / dpr
    out = QPixmap(pix.size())
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(clip)
    p.drawPixmap(QRectF(0, 0, w, h), pix, QRectF(pix.rect()))
    p.setClipping(False)
    p.setPen(QPen(T.card_border, 1.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    edge = QPainterPath()
    edge.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), radius, radius)
    p.drawPath(edge)
    p.end()
    return out


def star_polygon(cx: float, cy: float, outer: float) -> QPolygonF:
    """A five-pointed star centred on (cx, cy), one point straight up."""
    inner = outer * 0.45
    pts = []
    for i in range(10):
        r = outer if i % 2 == 0 else inner
        a = -math.pi / 2 + i * math.pi / 5
        pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))
    return QPolygonF(pts)


class CoverFrame(QLabel):
    """The poster on a project's page. A small edit button shows in its bottom-right corner only while the pointer is over the poster."""

    editRequested = Signal()

    def __init__(self, hover_edit: bool = True) -> None:
        super().__init__()
        self.hover_edit = hover_edit  # False where the page already has an Edit button of its own (the game page)
        self.edit_btn = QToolButton(self)
        self.edit_btn.setFixedSize(34, 34)
        self.edit_btn.setIconSize(QSize(18, 18))
        self.edit_btn.setIcon(QIcon(icons.pixmap("edit", QColor("#ffffff"), 18)))
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.setToolTip("Change the cover")
        self.edit_btn.setStyleSheet("QToolButton { background: rgba(14, 14, 20, 175); border: 1px solid rgba(255, 255, 255, 60); border-radius: 17px; }"
                                    "QToolButton:hover { background: rgba(14, 14, 20, 230); border-color: rgba(255, 255, 255, 140); }")
        self.edit_btn.installEventFilter(self)
        self.edit_btn.clicked.connect(self.editRequested)
        self.edit_btn.hide()
        self._place()

    def _place(self) -> None:
        self.edit_btn.move(self.width() - self.edit_btn.width() - 10, self.height() - self.edit_btn.height() - 10)

    def _pointer_inside(self) -> bool:
        return self.rect().contains(self.mapFromGlobal(QCursor.pos()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def enterEvent(self, event) -> None:
        if self.hover_edit:
            self._place()
            self.edit_btn.show()
            self.edit_btn.raise_()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self._pointer_inside():  # moving onto the button itself is still being over the poster
            self.edit_btn.hide()
        super().leaveEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.edit_btn and event.type() == QEvent.Type.Leave and not self._pointer_inside():
            self.edit_btn.hide()
        return super().eventFilter(obj, event)


class _Fade(QWidget):
    """A soft fade into the card's colour along the bottom edge of cut-off text."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event) -> None:  # noqa: N802
        from PySide6.QtGui import QLinearGradient
        clear, solid = QColor(T.card), QColor(T.card)
        clear.setAlpha(0)
        grad = QLinearGradient(0, 0, 0, self.height())
        grad.setColorAt(0.0, clear)
        grad.setColorAt(1.0, solid)
        p = QPainter(self)
        p.fillRect(self.rect(), grad)
        p.end()


class ClampedText(QWidget):
    """Wrapped text that shows at most `limit` pixels of itself, fading out at the cut, until it is expanded. `overflows` is True when
    the text is taller than that, which is when the caller shows its Show more button."""

    def __init__(self, limit: int = 230):
        super().__init__()
        self._limit = limit
        self._expanded = False
        self._natural = 0
        self.label = QLabel(self)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._fade = _Fade(self)
        self._fade.hide()
        self._anim = QVariantAnimation(self, duration=240, easingCurve=QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(lambda v: self.setFixedHeight(int(v)))
        self.on_overflow = lambda _o: None
        self.setFixedHeight(0)

    @property
    def overflows(self) -> bool:
        return self._natural > self._limit + 12

    def setText(self, text: str) -> None:
        self.label.setText(text)
        self._expanded = False
        self._relayout(animate=False)

    def set_expanded(self, on: bool) -> None:
        self._expanded = on
        self._relayout(animate=True)

    def _target(self) -> int:
        return self._natural if self._expanded or not self.overflows else self._limit

    def _relayout(self, animate: bool) -> None:
        w = self.width()
        if w < 10:
            return
        self.label.setGeometry(0, 0, w, 10)
        self._natural = max(0, self.label.heightForWidth(w))
        self.label.setGeometry(0, 0, w, self._natural)
        target = self._target()
        self._anim.stop()
        if animate and motion.on() and self.isVisible() and self.height() != target:
            self._anim.setStartValue(self.height())
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self.setFixedHeight(target)
        self._place_fade()
        self.on_overflow(self.overflows)

    def _place_fade(self) -> None:
        show = self.overflows and not self._expanded
        self._fade.setGeometry(0, max(0, self._target() - 34), self.width(), 34)
        self._fade.setVisible(show)
        self._fade.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if event.oldSize().width() != self.width():
            self._relayout(animate=False)
        else:
            self._place_fade()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, lambda: self._relayout(animate=False))


class PosterDelegate(QStyledItemDelegate):
    """One game: its cover (or a coloured placeholder with the name), badges for what you own and have installed, and
    the project's name and game under it."""

    def __init__(self, window):
        super().__init__(window)
        self.win = window

    def sizeHint(self, option, index) -> QSize:
        return QSize(CELL_W, CELL_H)

    def poster_rect(self, cell: QRect, r: rc.Recomp) -> QRectF:
        """Where the poster is drawn in a cell: the cover's own shape, centred in the slot the posters share."""
        slot = QRectF(cell.x() + (cell.width() - POSTER_W) / 2, cell.y() + 6, POSTER_W, POSTER_H)
        return art_rect(slot, self.win._rc_pixmap(r))

    def pin_rect(self, cell: QRect, r: rc.Recomp) -> QRectF:
        """The pin badge: the bottom-right corner of the poster (which takes the cover's own shape), so it always sits on the picture."""
        poster = self.poster_rect(cell, r)
        return QRectF(poster.right() - 8 - PIN_BOX, poster.bottom() - 8 - PIN_BOX, PIN_BOX, PIN_BOX)

    def editorEvent(self, event, model, option, index) -> bool:  # noqa: N802
        """A click on the pin badge bookmarks (or un-bookmarks) the project; the page is not opened (the view's own click is told to stand down)."""
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            r = self.win._rc_by_id.get(index.data(ID_ROLE))
            if r is not None and self.pin_rect(option.rect, r).contains(QPointF(event.position())):
                self.win._rc_pin_click = time.monotonic()
                self.win._rc_toggle_bookmark(r.id)
                return True
        return False

    def paint(self, p: QPainter, option, index) -> None:
        rid = index.data(ID_ROLE)
        r = self.win._rc_by_id.get(rid)
        if r is None:
            return
        state = index.data(STATE_ROLE) or {}
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(0.0 if r.id == self.win._rc_hold_id else 1.0)  # a cover still in the air towards this cell leaves its place empty until it lands
        cell = option.rect
        slot = QRectF(cell.x() + (cell.width() - POSTER_W) / 2, cell.y() + 6, POSTER_W, POSTER_H)  # the room a poster has; the text lines up to it
        pix = self.win._rc_pixmap(r)
        poster = art_rect(slot, pix)  # the poster itself takes the cover's own shape, so nothing is padded to fill the slot
        clip = QPainterPath()
        clip.addRoundedRect(poster, 12, 12)
        p.save()
        p.setClipPath(clip)
        if pix is not None:
            p.drawPixmap(poster, pix, QRectF(pix.rect()))
        else:
            paint_placeholder(p, poster, r.game)  # no poster found: one made from the letters of the game's title
        p.restore()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = option.state & QStyle.StateFlag.State_Selected
        p.setPen(QPen(T.accent if hovered or selected else T.card_border, 2 if hovered or selected else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(clip)
        badges = []
        installed_chip = False  # the Installed chip says whether the game is matched, so the ROM chip is left out beside it
        if state.get("gone") == "takedown":
            badges.append(("Taken down", T.bad))  # installed, and its host took it down
        elif state.get("gone") == "delisted":
            badges.append(("Unlisted", T.warn))  # installed, and no list has it any more
        elif state.get("update"):
            badges.append(("Update", T.warn))
        elif state.get("installed"):
            badges.append(("Installed", T.ok if state.get("installed_tone") == "ok" else T.warn))  # green: its game is matched (or it needs none); yellow: it is not
            installed_chip = True
        elif state.get("news"):
            badges.append(("New", T.accent_text))  # a bookmarked project with a release newer than the one last seen
        if state.get("setup") == "set":
            badges.append(("Set up ✓", T.ok))
        elif state.get("setup") == "changed":
            badges.append(("Check again", T.warn))  # marked set up, but the project or what it asks for has changed
        if (rom := state.get("rom")) is not None and not installed_chip:  # one chip for the game's file: green ✓ (right game), yellow ? (probably), red ✗ (not a dump the project takes), ↓ (not downloaded yet)
            badges.append((rom[0], {"ok": T.ok, "warn": T.warn, "bad": T.bad}.get(rom[1], T.accent_text)))
        x = poster.right() - 8
        small = QFont(p.font())
        small.setPointSizeF(9.0)  # the badge on a poster: nothing in the app is set smaller than 9pt
        small.setBold(True)
        p.setFont(small)
        fm = p.fontMetrics()
        for text, col in badges:
            w = fm.horizontalAdvance(text) + 14
            box = QRectF(x - w, poster.y() + 8, w, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(box, 10, 10)
            p.setPen(col)
            p.drawText(box, AlignC, text)
            x -= w + 4
        if r.score > 0:  # the score sits top-left, opposite the status badges: a small star and the number
            text = f"{r.score:.1f}"
            w = fm.horizontalAdvance(text) + 34
            box = QRectF(poster.x() + 8, poster.y() + 8, w, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(box, 10, 10)
            p.setBrush(QColor(255, 196, 0))
            p.drawPolygon(star_polygon(box.x() + 13, box.center().y() + 0.5, 6.5))
            p.setPen(QColor(255, 255, 255))
            p.drawText(QRectF(box.x() + 22, box.y(), w - 26, box.height()), AlignL | AlignV, text)
        if (count := state.get("group")):  # several projects play this game: the count sits bottom-left, opposite the pin, and a click lists them
            text = f"{count} recomps"
            w = fm.horizontalAdvance(text) + 14
            box = QRectF(poster.x() + 8, poster.bottom() - 8 - 20, w, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(box, 10, 10)
            p.setPen(T.accent_text)
            p.drawText(box, AlignC, text)
        pose = self.win._rc_pin_pose(r.id)  # (while it is being put in or pulled out)
        if state.get("bookmarked") or hovered or pose is not None:  # the tools' pin: filled and upright once bookmarked; an outline appears under the pointer to offer it
            box = self.pin_rect(cell, r)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawEllipse(box)
            on = bool(state.get("bookmarked"))
            solid = pose.fill >= 0.5 if pose is not None else on  # (the colour follows the head: accent while it is filled, white once hollow)
            paint_pin(p, box.center().x(), box.center().y(), T.accent if solid else QColor(255, 255, 255, 215), on, 0.85, pose)
        p.setOpacity(1.0)
        name_font = QFont(option.font)
        name_font.setBold(True)
        p.setFont(name_font)
        p.setPen(T.title)
        text_w = POSTER_W  # the text sits exactly under the cover, centred on it
        lines = title_lines(p.fontMetrics(), r.game, int(text_w))  # the game's title, over up to two lines; the project is behind the poster
        top = slot.bottom() + 8
        for n, text in enumerate(lines):
            p.drawText(QRectF(slot.x(), top + n * 19, text_w, 20), AlignC, text)
        sub = QFont(option.font)
        sub.setPointSizeF(9.0)
        p.setFont(sub)
        p.setPen(T.accent_text)
        p.drawText(QRectF(slot.x(), top + len(lines) * 19 + 1, text_w, 18), AlignC, r.system)
        p.restore()


class RecompMixin:
    """Methods only; the state lives on DistillWindow (initialised by `_rc_init`)."""

    def _rc_init(self) -> None:
        self._rc_catalog: list[rc.Recomp] = []
        self._rc_by_id: dict[str, rc.Recomp] = {}
        self._rc_store: rc.Store | None = None
        self._rc_owned: dict[str, rc.RomMatch] = {}
        self._rc_checked = False  # the library has been checked for games this session (it is, once, when the page is first opened)
        self._rc_latest: dict[str, object] = {}  # id -> (Release, asset) | error text
        self._rc_art: LruDict = LruDict()
        self._rc_loader = CoverLoader(self, self._rc_cached)
        self._rc_checked_art = {}
        self._rc_art_tried: set[str] = set()  # asked for this session (queued, fetched, or settled)
        self._rc_art_q = ArtQueue(lambda r, key, token: rc.fetch_cover(r, token, False, key, on_first=lambda p, rid=r.id: self.ui_q.put(("recomp_art", rid, p))),
                                  lambda r, found: self.ui_q.put(("recomp_art", r.id, found)),
                                  workers=ART_WORKERS_LOCAL if lbdump.available() else ART_WORKERS, busy=rc.SgdbBusy, on_busy=self._rc_art_busy_again)  # rate-limited: ask again next time it is drawn
        self._rc_busy: dict[str, threading.Event] = {}  # installs in progress (the Event cancels)
        self._rc_inspected: dict[str, tuple[float, list, list, list]] = {}  # rid -> (when, READMEs, their game lines, game files in its folder)
        self._rc_copying: dict[str, threading.Event] = {}  # "Make copy" / "Add update" runs in progress (the Event stops them)
        self._rc_copy_done: dict[str, str] = {}  # rid -> what the page says when that run is done ('' = "Copy made")
        self._rc_addon_cache: dict[str, tuple[float, str, list]] = {}  # rid -> (when, the game's file, updates and DLC found for it)
        self._rc_disk_busy: set[str] = set()  # projects whose folder is being looked through on a worker thread right now
        self._rc_copy_frac: dict[str, tuple[float, str]] = {}  # rid -> how far a copy has got, and what it says (for the Game card)
        self._rc_games_cache: tuple[float, list] = (0.0, [])  # the Games library as the page last read it (reading it is a database query)
        self._rc_card_art: dict[str, QPixmap] = {}  # game id (or title) -> the poster on the Game card
        self._rc_current = ""
        self._rc_banner_key = ""  # the game whose banner the page is showing or waiting for
        self._rc_banner_real = False  # True once real banner art (not the cover stand-in) is on the page
        self._rc_banner_busy: set[str] = set()  # banners being looked for right now
        self._rc_snap = False  # the next detail refresh follows a change of game: no animation
        self._rc_flight: flight.Flight | None = None  # the cover in the air between the grid and a page
        self._rc_flight_id = 0  # bumped by every new flight and cancellation
        self._rc_hold_id = ""  # the game whose grid cell is left empty while its cover flies to it
        self._rc_open_after = ""  # a project just added or edited: its page opens once the rebuilt catalog arrives
        self._rc_list_scroll = 0  # where the grid was scrolled to when a page was opened
        self._rc_loaded = False
        self._rc_game: dict[str, str] = {}  # id -> the LaunchBox Overview of the game ('' = none found)
        self._rc_about: dict[str, str] = {}  # id -> the one-line description the developers gave the repository
        self._rc_check_stop = threading.Event()
        self._rc_scanning = False  # looking through the Recomps folder right now
        self._rc_group_picker: GroupPicker | None = None  # the list of a game's projects, while it is open
        self._rc_group_click_closed = ("", 0.0)  # which game's poster a click put its list away on, and when (see _rc_group_open)
        self._rc_pin_click = 0.0  # when the poster's pin badge last took a click (the grid ignores the click that follows it)
        self._rc_catalog_raw: list[rc.Recomp] = []  # the projects as listed...
        self._rc_raw: dict[str, rc.Recomp] = {}  # ...by id. (_rc_catalog and _rc_by_id are as they will be installed: see with_chosen_source)
        self._rc_pins: dict[str, tuple[float, bool]] = {}  # id -> (when its pin started moving, True if it is being put in): pins in motion
        self._rc_pin_timer = motion.frame_timer(self)
        self._rc_pin_timer.timeout.connect(self._rc_pin_tick)

    @property
    def rc_store(self) -> rc.Store:
        if self._rc_store is None:
            self._rc_store = rc.Store()
            rc.PREFER_SGDB = bool(self._rc_store.data.get("prefer_sgdb"))  # (set "prefer_sgdb": true in the recomps settings file to look for SteamGridDB's poster first)
        return self._rc_store

    # ---- building -------------------------------------------------------------------------------------------
    def _build_recomp_page(self) -> QWidget:
        self._rc_init()
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.rc_views = ModalStack()
        self.rc_views.dismissed.connect(self._rc_back)
        self.rc_views.addWidget(self._rc_build_grid())
        self.rc_views.addWidget(self._rc_build_detail())
        lay.addWidget(self.rc_views, 1)
        page.setMinimumSize(1, 560)  # a width of 1, not 0: Qt reads 0 as "unset" and falls back to the widest child (the grid's toolbar)
        return page

    def _rc_build_grid(self) -> QWidget:
        view = QWidget()
        lay = QVBoxLayout(view)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.rc_root_btn = QPushButton("Browse...")
        self.rc_root_btn.clicked.connect(self._rc_choose_root)
        symbolize(self.rc_root_btn, "folder-open", "Choose the Recomps folder")
        self.rc_scan_btn = QPushButton("Find installed")
        self.rc_scan_btn.setToolTip("Look in the Recomps folder for recomps you already have, and link them. Nothing is changed.")
        self.rc_scan_btn.clicked.connect(self._rc_scan_clicked)
        symbolize(self.rc_scan_btn, "search", "Find installed: " + self.rc_scan_btn.toolTip())
        # where recomps live is set up once: a quiet line of text (not a card with an input in it) once it is set
        self.rc_root_edit = FolderStrip("Recomps folder", "Not set. New installs go into Distill's own folder; pick one to keep them all together.",
                                        "Where recomps are installed, and the place Distill looks for ones you already have. "
                                        "Updates keep your saves and settings: only files the download replaces are touched.",
                                        SegmentedStrip().add_all(self.rc_root_btn, self.rc_scan_btn))
        lay.addWidget(self.rc_root_edit)
        bar = QHBoxLayout()  # two rows: filters on top, actions below, so the page never needs more width than the window has
        bar.setSpacing(8)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.rc_search = QLineEdit()
        self.rc_search.setPlaceholderText("Search games and projects...")
        self.rc_search.setClearButtonEnabled(True)
        debounce_text(self.rc_search, self._rc_fill, 200)
        self.rc_system = QComboBox()
        self.rc_system.currentIndexChanged.connect(self._rc_fill)
        self.rc_kind = QComboBox()
        self.rc_kind.setToolTip("What kind of project it is: a static recompilation, a decompilation, a source port or an engine remake.")
        self.rc_kind.currentIndexChanged.connect(self._rc_fill)
        self.rc_mine = AnimRadio("My recomps")
        self.rc_mine.setAutoExclusive(False)  # a radio that can be switched off again: it is a filter, not one of a set
        self.rc_mine.setToolTip("Show only the projects you added yourself with Add recomp.")
        self.rc_mine.toggled.connect(self._rc_fill)
        self.rc_installed = AnimRadio("Installed")
        self.rc_installed.setAutoExclusive(False)  # a filter, like My recomps: it can be switched off again
        self.rc_installed.setToolTip("Show only the projects installed on this computer.")
        self.rc_installed.toggled.connect(self._rc_fill)
        self.rc_bookmarked = AnimRadio("Bookmarked")
        self.rc_bookmarked.setAutoExclusive(False)  # a filter, like Installed: it can be switched off again
        self.rc_bookmarked.setToolTip("Show only the projects you bookmarked. Bookmarked projects are checked for new releases, installed or not.")
        self.rc_bookmarked.toggled.connect(self._rc_fill)
        self.rc_new = AnimRadio("New in the last")
        self.rc_new.setAutoExclusive(False)
        self.rc_new.setToolTip("Show only projects Decomp Buddy first listed in the last few days. A project from a list that gives no date is hidden.")
        self.rc_new.toggled.connect(self._rc_fill)
        self.rc_new_days = QSpinBox()  # the number the radio above counts: a week to begin with
        self.rc_new_days.setRange(1, 90)
        self.rc_new_days.setValue(7)
        self.rc_new_days.setSuffix(" days")
        self.rc_new_days.setToolTip("How many days back counts as new.")
        self.rc_new_days.valueChanged.connect(lambda _v: self._rc_fill() if self.rc_new.isChecked() else None)
        self.rc_playable = AnimRadio("Playable only")
        self.rc_playable.setAutoExclusive(False)
        self.rc_playable.setToolTip("Show only projects that say they can be played start to finish, or mostly, as Decomp Buddy reads their pages. "
                                    "A project that says nothing is hidden.")
        self.rc_playable.toggled.connect(self._rc_fill)
        self.rc_deck = AnimRadio("Steam Deck")
        self.rc_deck.setAutoExclusive(False)
        self.rc_deck.setToolTip("Show only projects that are verified, or reported to work, on the Steam Deck. A project that says nothing is hidden.")
        self.rc_deck.toggled.connect(self._rc_fill)
        self.rc_has_game = AnimRadio("I have the game")
        self.rc_has_game.setAutoExclusive(False)
        self.rc_has_game.setToolTip("Show only projects whose game your library has (here, or on a source you can download it from). Run Check my library first.")
        self.rc_has_game.toggled.connect(self._rc_fill)
        self.rc_set_up = AnimRadio("Already set up")
        self.rc_set_up.setAutoExclusive(False)
        self.rc_set_up.setToolTip("Show only projects you marked as set up. Press the button again to hide them instead: use it with Installed to see what is left to do.")
        self.rc_set_up.toggled.connect(self._rc_fill)
        self.rc_hide_ai = AnimRadio("Hide AI-made")
        self.rc_hide_ai.setAutoExclusive(False)
        self.rc_hide_ai.setToolTip("Hide projects that say their code was written with AI (assisted or generated), as Decomp Buddy reads it from each "
                                   "project's own page. A project that doesn't say is still shown. Kept for next time.")
        self.rc_hide_ai.setChecked(self.rc_store.hide_ai())
        self.rc_hide_ai.toggled.connect(self._rc_hide_ai_changed)
        # The on/off options sit in one popup behind a single icon, so the page shows search and the two pickers and not a row of radios.
        self.rc_filter_btn = QPushButton()
        self.rc_filter_btn.setAccessibleName("Filters")
        self.rc_filter_btn.setFixedSize(46, 36)
        self.rc_filter_btn.setIconSize(QSize(18, 18))
        self.rc_filter_btn.setStyleSheet("padding: 0;")  # (the global button padding would crowd the icon out)
        self.rc_filter_btn.clicked.connect(self._rc_show_filters)
        self.rc_filter_menu = QMenu(self)
        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setContentsMargins(14, 10, 14, 10)
        column.setSpacing(8)
        for title, boxes in self._rc_filter_groups():
            heading = QLabel(title)
            heading.setObjectName("pathLabel")
            column.addWidget(heading)
            for box in boxes:
                if box is self.rc_new:  # (the one option with a number to set beside it)
                    row = QHBoxLayout()
                    row.setSpacing(8)
                    row.addWidget(box)
                    row.addWidget(self.rc_new_days)
                    row.addStretch(1)
                    column.addLayout(row)
                else:
                    column.addWidget(box)
                box.toggled.connect(self._rc_filters_changed)
        self.rc_filter_clear = symbolize(QPushButton("Clear filters"), "close", "Clear filters", width=44)
        self.rc_filter_clear.setAutoDefault(False)
        self.rc_filter_clear.clicked.connect(self._rc_clear_filters)
        column.addWidget(self.rc_filter_clear)
        holder = QWidgetAction(self.rc_filter_menu)
        holder.setDefaultWidget(panel)
        self.rc_filter_menu.addAction(holder)
        T.bind(self.rc_filter_btn, self._rc_paint_filters)
        self._rc_filters_changed()
        self.rc_check_btn = symbolize(QPushButton("Check my library"), "check", "Check my library", width=44)
        self.rc_check_btn.setToolTip("Compare the Games library (including games on your sources that aren't downloaded yet) and the last Library Report with "
                                     "what each project needs. Files are only read, never changed.")
        self.rc_check_btn.clicked.connect(self._rc_check_library)
        self.rc_updates_btn = QPushButton("Check for updates")
        self.rc_updates_btn.clicked.connect(self._rc_check_updates)
        symbolize(self.rc_updates_btn, "refresh", "Check for updates")
        bar.addWidget(self.rc_search, 1)
        bar.addWidget(self.rc_system)
        bar.addWidget(self.rc_kind)
        bar.addWidget(self.rc_filter_btn)
        actions.addStretch(1)
        actions.addWidget(self.rc_check_btn)
        self.rc_add_btn = QPushButton("Add recomp...")
        self.rc_add_btn.setToolTip("Add a project that isn't listed yet: its address (GitHub, GitLab or a Forgejo server), the game it plays and what kind of project it is.")
        self.rc_add_btn.clicked.connect(lambda: self._rc_add_dialog())
        symbolize(self.rc_add_btn, "plus", "Add a recomp: " + self.rc_add_btn.toolTip())
        actions.addWidget(self.rc_add_btn)
        self.rc_manage_btn = QPushButton("Installed recomps...")
        self.rc_manage_btn.setToolTip("How much room your installed recomps take, with a way to uninstall one or several at once.")
        self.rc_manage_btn.clicked.connect(lambda: self._rc_installed_window())
        symbolize(self.rc_manage_btn, "trash", "Installed recomps: " + self.rc_manage_btn.toolTip())
        actions.addWidget(self.rc_manage_btn)
        actions.addWidget(self.rc_updates_btn)
        lay.addLayout(bar)
        lay.addLayout(actions)
        self.rc_status = hint("", live=True)
        lay.addWidget(self.rc_status)
        self.rc_list = QListWidget()
        self.rc_list.setViewMode(QListView.ViewMode.IconMode)
        self.rc_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.rc_list.setMovement(QListView.Movement.Static)
        self.rc_list.setUniformItemSizes(True)
        self.rc_list.setSpacing(4)
        self.rc_list.setMouseTracking(True)
        self.rc_list.setFrameShape(QFrame.Shape.NoFrame)
        self.rc_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rc_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.rc_list.setItemDelegate(PosterDelegate(self))
        self.rc_list.setMinimumHeight(480)
        smooth_scroll(self.rc_list, bounce=True)  # a gentler, gliding wheel (the default flies through a long catalog) that gives a little at either end
        self.rc_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.rc_list.customContextMenuRequested.connect(self._rc_grid_menu)
        self.rc_list.itemActivated.connect(self._rc_open_item)
        self.rc_list.itemClicked.connect(self._rc_open_item)
        lay.addWidget(self.rc_list, 1)
        return view

    def _rc_hero_css(self) -> str:
        """The top card, with no card: no fill and no outline, so the page's art behind it is the card."""
        return "QFrame#card { background: transparent; border: none; }"

    def _rc_banner_on(self) -> bool:
        return getattr(self, "rcd_view", None) is not None and self.rcd_view._src is not None

    def _rc_build_detail(self) -> QWidget:
        """One project's page: a hero (rounded poster, name, what the library has, the buttons), then two columns - what to know before
        playing, what the developers say and the release notes on the left; facts and links in a side panel that drops below when narrow."""
        view = BackdropView()  # paints the game's banner art across the top of the page, fading into the page's colour
        self.rcd_view = view
        lay = detail_shell(view)  # no back button: click outside the card (or Esc) to close it

        # -- the hero
        hero = Card()
        hero.lay.setContentsMargins(22, 20, 22, 18)
        hero.lay.setSpacing(16)
        self.rcd_hero = hero
        T.bind_css(hero, self._rc_hero_css)
        top = QHBoxLayout()
        top.setSpacing(22)
        self.rcd_cover = CoverFrame()
        self.rcd_cover.editRequested.connect(self._rc_cover_menu)
        self.rcd_cover.setFixedSize(DETAIL_W, DETAIL_H)
        self.rcd_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rcd_cover.setWordWrap(True)
        top.addWidget(self.rcd_cover, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(6)
        chips = QHBoxLayout()
        chips.setSpacing(8)
        self.rcd_chips = QHBoxLayout()  # the system, then the tags: refilled for each game
        self.rcd_chips.setSpacing(6)
        chips.addLayout(self.rcd_chips)
        chips.addStretch(1)
        self.rcd_status = QLabel()  # Installed / Update available / Not installed
        chips.addWidget(self.rcd_status)
        info.addLayout(chips)
        self.rcd_title = QLabel()
        self.rcd_title.setObjectName("pageTitle")
        self.rcd_title.setStyleSheet("font-size: 20pt;")  # the page title above is 22pt already: this one a step down
        self.rcd_title.setWordWrap(True)
        info.addWidget(self.rcd_title)
        self.rcd_sub = QLabel()
        self.rcd_sub.setObjectName("muted")
        self.rcd_sub.setWordWrap(True)
        info.addWidget(self.rcd_sub)
        self.rcd_facts_box = QWidget()  # how far along it is, the Steam Deck, what it offers: each chip says what the project itself said
        self.rcd_fact_chips = QHBoxLayout(self.rcd_facts_box)
        self.rcd_fact_chips.setContentsMargins(0, 2, 0, 2)
        self.rcd_fact_chips.setSpacing(6)
        info.addWidget(self.rcd_facts_box)
        info.addSpacing(6)
        self.rcd_desc = QLabel()
        self.rcd_desc.setWordWrap(True)
        self.rcd_desc.setTextFormat(Qt.TextFormat.RichText)
        info.addWidget(self.rcd_desc)
        info.addSpacing(6)
        self.rcd_card = GameCard()  # the game this plays: found or not, where it is, download / make copy / update + DLC
        self.rcd_card.actionRequested.connect(self._rc_card_action)
        self.rcd_card.matchRequested.connect(self._rc_open_match)
        self.rcd_card.confirmRequested.connect(lambda: self._rc_toggle_confirmed(self._rc_current))
        self.rcd_card.showRequested.connect(self._rc_show_rom)
        self.rcd_addons_menu = self.rcd_card.addons_menu
        self.rcd_card.setVisible(False)
        info.addWidget(self.rcd_card)
        self.rcd_rom_box = QVBoxLayout()  # the few warnings that matter (see recompcard.warnings)
        self.rcd_rom_box.setSpacing(8)
        info.addLayout(self.rcd_rom_box)
        info.addStretch(1)
        top.addLayout(info, 1)
        hero.add(top)
        rule = QFrame()
        rule.setFixedHeight(1)
        T.bind_css(rule, lambda: f"background: {T.card_border.name()}; border: none;")
        hero.add(rule)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.rcd_main = accent_button("Install")
        self.rcd_main.setMinimumHeight(40)
        self.rcd_main.setMinimumWidth(112)
        self.rcd_main.clicked.connect(self._rc_main_action)
        self.rcd_bookmark = QPushButton()  # just the tools' pin: an outline, or filled and upright once the project is bookmarked
        self.rcd_bookmark.setAccessibleName("Bookmark")
        self.rcd_bookmark.setFixedSize(46, 40)
        self.rcd_bookmark.setIconSize(QSize(32, 32))  # (room for the pin to rise and for the ripple while it moves)
        self.rcd_bookmark.setStyleSheet("padding: 0;")  # (the strip below squares its joins and rounds its ends)
        self.rcd_bookmark.setProperty("bookmarked", False)
        T.bind(self.rcd_bookmark, self._rc_paint_bookmark)
        self.rcd_bookmark.clicked.connect(lambda: self._rc_toggle_bookmark(self._rc_current))
        self.rcd_play = QPushButton("Play")  # Play while Install / Update leads; once the project is installed and current, Play moves to the big button and this one is Reinstall
        self.rcd_play.clicked.connect(self._rc_small_action)
        self._rc_main_role = ""
        self._rc_small_icon = "play"
        self.rcd_more = QPushButton("Open folder")
        self.rcd_more.clicked.connect(self._rc_open_folder)
        self.rcd_locate = QPushButton("I already have it...")  # (an icon: the words are its tooltip)
        locate_menu = QMenu(self.rcd_locate)
        locate_menu.addAction("Choose its folder...", self._rc_locate_folder)
        locate_menu.addAction("Choose its program file...", self._rc_locate_file)
        self.rcd_locate.setMenu(locate_menu)
        self.rcd_remove = QPushButton("Uninstall")
        self.rcd_remove.clicked.connect(self._rc_uninstall)
        self.rcd_setup = QPushButton("Mark as set up")  # only a mark: nothing is copied or changed
        self.rcd_setup.setCheckable(True)
        self.rcd_setup.clicked.connect(self._rc_toggle_setup)
        self.rcd_readme = QPushButton("Read README")
        self.rcd_readme.clicked.connect(self._rc_read_readme)
        self.rcd_rollback = QPushButton("Roll back")  # only while the last update can be taken back
        self.rcd_rollback.clicked.connect(self._rc_rollback)
        self.rcd_source = QPushButton("Install from...")
        self.rcd_source.clicked.connect(self._rc_choose_source)
        self.rcd_edit = QPushButton("Edit...")  # only for a project from the player's own list
        self.rcd_edit.clicked.connect(lambda: self._rc_add_dialog(self._rc_raw.get(self._rc_current)))
        self.rcd_unlist = QPushButton("Remove from my list")
        self.rcd_unlist.clicked.connect(self._rc_unlist)
        for b in (self.rcd_play, self.rcd_more, self.rcd_locate, self.rcd_setup, self.rcd_readme, self.rcd_rollback, self.rcd_source, self.rcd_edit,
                  self.rcd_unlist, self.rcd_remove):
            b.setMinimumHeight(40)
        symbolize(self.rcd_play, "play", "Play")
        symbolize(self.rcd_more, "folder-open", "Open the project's folder")
        symbolize(self.rcd_locate, "link", "I already have it: point Distill at a copy you already installed, so it can start and update it.")
        symbolize(self.rcd_setup, "check", "Mark as set up. Only a mark: nothing is copied or changed.")
        symbolize(self.rcd_readme, "book", "Read the project's README")
        symbolize(self.rcd_rollback, "undo", "Roll back: undo the last update.")
        symbolize(self.rcd_source, "branch", "Install from a different repository.")
        symbolize(self.rcd_edit, "edit", "Edit this project: its name, game, which download to pick, or its repository.")
        symbolize(self.rcd_unlist, "close", "Take this project off your own list. An installed copy has to be uninstalled first.")
        symbolize(self.rcd_remove, "trash", "Delete this install.")
        self.rcd_locate.setStyleSheet("QPushButton { padding: 0; } QPushButton::menu-indicator { image: none; width: 0px; }")
        T.bind_css(self.rcd_setup, lambda: f"QPushButton {{ padding: 0; }} QPushButton:checked {{ background: {tint(T.ok, 40)}; border-color: {T.ok.name()}; }}")
        T.bind_css(self.rcd_remove, lambda: f"QPushButton {{ padding: 0; }} QPushButton:hover {{ background: {T.btn_danger[0].name()}; border-color: {T.btn_danger[1].name()}; }}")  # only the hover is red: it sits apart and stays quiet until pointed at
        self.rcd_strip = SegmentedStrip()  # the icon buttons as one joined control: only its two ends are rounded, whichever of them are showing
        for w in (self.rcd_play, self.rcd_bookmark, self.rcd_source, self.rcd_locate, self.rcd_more, self.rcd_rollback, self.rcd_setup, self.rcd_readme,
                  self.rcd_edit):
            self.rcd_strip.add(w)
        row.addWidget(self.rcd_main)
        row.addWidget(self.rcd_strip)
        row.addStretch(1)
        row.addWidget(self.rcd_unlist)
        row.addWidget(self.rcd_remove)
        hero.add(row)
        self.rcd_bar = QProgressBar()
        self.rcd_bar.setTextVisible(False)
        self.rcd_bar.setFixedHeight(8)
        T.bind_css(self.rcd_bar, lambda: f"QProgressBar {{ border: none; border-radius: 4px; background: {T.input.name()}; }}"
                                   f"QProgressBar::chunk {{ border-radius: 4px; background: {T.gradient_css()}; }}")
        hero.add(self.rcd_bar)
        self.rcd_msg = hint("", live=True)
        hero.add(self.rcd_msg)
        lay.addWidget(hero)

        # -- the left column
        main = QWidget()
        left = QVBoxLayout(main)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(14)
        self.rcd_game_card = Card()  # the game's Overview from the LaunchBox Games Database; only shown when there is one
        self.rcd_game_card.lay.setContentsMargins(20, 16, 20, 18)
        self.rcd_game_card.lay.setSpacing(12)
        game_head = section_header("About the game", "info")
        game_head.addWidget(SourceChip("LaunchBox", "From the LaunchBox Games Database", LAUNCHBOX_COLOUR))
        self.rcd_game_card.add(game_head)
        self.rcd_game = ClampedText()
        self.rcd_game_card.add(self.rcd_game)
        self.rcd_game_toggle = QPushButton()
        self.rcd_game_toggle.setCheckable(True)
        self.rcd_game_toggle.setFlat(True)
        self.rcd_game_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rcd_game_toggle.setIconSize(QSize(icons.CHEVRON_PX, icons.CHEVRON_PX))
        self.rcd_game_toggle.setStyleSheet("text-align: left; padding: 2px 0;")
        self.rcd_game_toggle.toggled.connect(self._rc_toggle_game)
        self.rcd_game_toggle.setVisible(False)
        self.rcd_game.on_overflow = self._rc_game_overflow
        self.rcd_game_card.add(self.rcd_game_toggle)
        self.rcd_game_card.setVisible(False)
        left.addWidget(self.rcd_game_card)
        self.rcd_about_card = Card()
        self.rcd_about_card.lay.setContentsMargins(20, 16, 20, 18)
        self.rcd_about_card.lay.setSpacing(12)
        self.rcd_about_card.add(section_header("From the developers", "branch"))
        self.rcd_about = QLabel()
        self.rcd_about.setWordWrap(True)
        self.rcd_about.setTextFormat(Qt.TextFormat.RichText)
        self.rcd_about_card.add(self.rcd_about)
        left.addWidget(self.rcd_about_card)
        self.rcd_notes_card = Card()
        self.rcd_notes_card.lay.setContentsMargins(20, 16, 20, 14)
        notes_head = section_header("Release notes", "clock")
        self.rcd_notes_ver = QLabel()
        T.bind_css(self.rcd_notes_ver, lambda: pill_css(T.accent_text))
        notes_head.addWidget(self.rcd_notes_ver)
        self.rcd_notes_card.add(notes_head)
        self.rcd_notes_toggle = QPushButton()
        self.rcd_notes_toggle.setCheckable(True)
        self.rcd_notes_toggle.setFlat(True)
        self.rcd_notes_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rcd_notes_toggle.setIconSize(QSize(icons.CHEVRON_PX, icons.CHEVRON_PX))
        self.rcd_notes_toggle.setStyleSheet("text-align: left; padding: 2px 0;")
        self.rcd_notes_toggle.toggled.connect(self._rc_toggle_notes)
        self.rcd_notes_card.add(self.rcd_notes_toggle)
        self.rcd_notes = QTextBrowser()
        self.rcd_notes.setOpenExternalLinks(True)
        self.rcd_notes.setMinimumHeight(160)
        self.rcd_notes.setVisible(False)  # collapsed until asked for
        self.rcd_notes_card.add(self.rcd_notes)
        left.addWidget(self.rcd_notes_card)
        left.addStretch(1)

        # -- the side panel
        side = QWidget()
        right = QVBoxLayout(side)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)
        facts_card = Card()
        facts_card.lay.setContentsMargins(18, 16, 18, 16)
        facts_card.lay.setSpacing(12)
        facts_card.add(section_header("Details", "list"))
        self.rcd_facts = FactList()
        facts_card.add(self.rcd_facts)
        right.addWidget(facts_card)
        links_card = Card()
        links_card.lay.setContentsMargins(18, 16, 18, 10)
        links_card.lay.setSpacing(10)
        links_card.add(section_header("Links", "external"))
        self.rcd_links = QLabel()
        self.rcd_links.setTextFormat(Qt.TextFormat.RichText)
        self.rcd_links.setWordWrap(True)  # "Other projects for this game: ..." can be long
        self.rcd_links.setOpenExternalLinks(False)
        self.rcd_links.linkActivated.connect(lambda u: QDesktopServices.openUrl(QUrl(u)))
        links_card.add(self.rcd_links)
        right.addWidget(links_card)
        lay.addWidget(TwoColumn(main, side))
        lay.addStretch(1)
        return view

    # ---- showing the page -----------------------------------------------------------------------------------
    def _rc_on_show(self) -> None:
        """Called each time the page is opened: loads the catalog the first time, and pulls in a fresh Library Report."""
        if not self._rc_loaded:
            self._rc_loaded = True
            self._rc_owned = self.rc_store.owned()
            self._rc_apply_catalog(rc.load_catalog(), first=True)
            self._rc_reload_catalog()  # extra sources and GitHub search, off the UI thread
            self._rc_check_updates(quiet=True)
            if folder := rc.recomps_root(self.rc_store):
                self.rc_root_edit.setText(str(folder))
                self._rc_scan(quiet=True)  # picks up anything put there since last time
        if not self._rc_checked and self.gm_store.totals()[0]:
            self._rc_checked = True
            self._rc_check_library(quiet=True)  # which games from the Games library (and its sources) the projects need
        self._rc_refresh_status()

    def _rc_apply_catalog(self, catalog: list, first: bool = False) -> None:
        keep = self.rc_system.currentData() if self.rc_system.currentIndex() > 0 else ""
        self._rc_catalog_raw = catalog
        self._rc_raw = {r.id: r for r in catalog}
        catalog = [rc.with_chosen_source(r, self.rc_store) for r in catalog]  # (from the repository the person chose, or the recommended one)
        self._rc_catalog = catalog
        self._rc_by_id = {r.id: r for r in catalog}
        for r in catalog:  # the projects folded behind each one can be opened, installed and bookmarked like any other
            for kid in r.folded:
                self._rc_raw.setdefault(kid.id, kid)
                self._rc_by_id.setdefault(kid.id, rc.with_chosen_source(kid, self.rc_store))
        self.rc_system.blockSignals(True)
        self.rc_system.clear()
        self.rc_system.addItem("All systems", "")
        per_system: dict[str, int] = {}
        for r in catalog:
            per_system[r.system] = per_system.get(r.system, 0) + 1
        for system in sorted(per_system, key=str.casefold):  # (A-Z: a long list is found by name; the count says how many are there)
            self.rc_system.addItem(f"{system} ({per_system[system]})", system)
        if keep and (i := self.rc_system.findData(keep)) > 0:
            self.rc_system.setCurrentIndex(i)
        self.rc_system.blockSignals(False)
        keep_kind = self.rc_kind.currentData() if self.rc_kind.currentIndex() > 0 else ""
        self.rc_kind.blockSignals(True)
        self.rc_kind.clear()
        self.rc_kind.addItem("All types", "")
        per_kind: dict[str, int] = {}
        for r in catalog:
            for k in rc.kinds_of(r):
                per_kind[k] = per_kind.get(k, 0) + 1
        for kind in rc.kinds_in(catalog):
            self.rc_kind.addItem(f"{kind} ({per_kind.get(kind, 0)})", kind)
        if keep_kind and (i := self.rc_kind.findData(keep_kind)) > 0:
            self.rc_kind.setCurrentIndex(i)
        self.rc_kind.blockSignals(False)
        self._rc_fill()
        if self._rc_open_after in self._rc_by_id:
            rid, self._rc_open_after = self._rc_open_after, ""
            self._rc_show_detail(rid)

    def _rc_reload_catalog(self, force: bool = False) -> None:
        """Rebuild the catalog from the bundled list plus the sources and GitHub search, in a worker thread."""
        sources, find_new, curation, buddy_list = self.rc_store.sources(), self.rc_store.find_new(), self.rc_store.curation(), self.rc_store.buddy_list()
        self.rc_status.setText("Loading project lists...")

        def work() -> None:
            try:
                self.ui_q.put(("recomp_catalog", rc.build_catalog(sources, find_new, force, curation, buddy_list=buddy_list, store=self.rc_store), ""))
            except Exception as exc:  # a bad list must not take the page down
                self.ui_q.put(("recomp_catalog", None, f"Couldn't load the project lists: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    def _rc_add_dialog(self, existing: rc.Recomp | None = None) -> None:
        """Add a project to the player's own list (or, with `existing`, change one that is already there)."""
        systems = sorted({r.system for r in self._rc_catalog} | set(SYSTEM_NAMES), key=str.casefold)
        dlg = AddRecompDialog(self, self.rc_store, systems, existing)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.entry is None:
            return
        try:
            rc.save_user_entry(dlg.entry)
        except rc.RecompError as exc:
            self.rc_status.setText(str(exc))
            return
        moved = existing is not None and (existing.host, existing.repo) != (dlg.entry.get("host", ""), dlg.entry["repo"])
        if existing is not None and moved:
            self.rc_store.clear_install_from(existing.id)  # (the person just said where it lives: an older "install from" choice is stale)
        if existing and moved and self.rc_store.installed(existing.id):
            now = dlg.entry["repo"] if not dlg.entry.get("host") else f"{dlg.entry['host']}/{dlg.entry['repo']}"
            self.rc_status.setText(f"Saved. {existing.name} is installed from {existing.repo}; it will update from {now} from now on.")
        else:
            self.rc_status.setText(f"{'Saved' if existing else 'Added'} {dlg.entry['name']}. It is in your own list.")
        message = self.rc_status.text()
        if dlg.cover_changed:  # a cover was chosen or taken off in the window: draw the new state, not the old picture
            self._rc_loader.discard(dlg.entry["id"])
            self._rc_checked_art.pop(dlg.entry["id"], None)
            self._rc_art.pop(dlg.entry["id"], None)
            self._rc_art_tried.discard(dlg.entry["id"])
            if dlg.cover_path is not None:
                self._rc_set_art(dlg.entry["id"], dlg.cover_path, repaint=False)
        self._rc_open_after = dlg.entry["id"]
        self._rc_reload_catalog()  # (says "Loading project lists..." while it works)
        QTimer.singleShot(0, lambda: self.rc_status.setText(message))

    # ---- changing a project's cover from its page --------------------------------------------------------------
    def _rc_cover_menu(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None or r.id in self._rc_busy:
            return
        menu = QMenu(self)
        search = menu.addAction("Search SteamGridDB...")
        upload = menu.addAction("Upload from this computer...")
        menu.addSeparator()
        remove = menu.addAction("Remove cover")
        remove.setEnabled(rc.cached_cover(r) is not None)
        chosen = menu.exec(QCursor.pos())
        if chosen is search:
            key = self.rc_store.sgdb_key()
            if not key:
                msgbox.information(self, "Search SteamGridDB", "Searching SteamGridDB needs a free API key. Add yours under Settings > API Keys > Games & artwork, then try again.")
                return
            dlg = CoverSearchDialog(self, key, r.game or r.name)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen:
                self._rc_apply_cover(r, dlg.chosen)
        elif chosen is upload:
            path, _f = QFileDialog.getOpenFileName(self, "Choose a cover", "", "Pictures (*.png *.jpg *.jpeg *.webp *.gif *.bmp);;All files (*)")
            if path:
                try:
                    data = read_picture(path)
                except rc.RecompError as exc:
                    msgbox.warning(self, "Choose a cover", str(exc))
                    return
                self._rc_apply_cover(r, data)
        elif chosen is remove:
            if msgbox.question(self, "Remove cover", f"Remove the cover of {r.name}?\n\nNone will be looked for afterwards. You can choose one again here at any time.") \
                    == QMessageBox.StandardButton.Yes:
                self._rc_apply_cover(r, None)

    def _rc_apply_cover(self, r: rc.Recomp, data: bytes | None) -> None:
        """Keep `data` as the project's cover (or, with None, take its cover away) and redraw the page and the grid."""
        try:
            path = rc.set_cover(r.id, data) if data is not None else rc.clear_cover(r.id)
        except rc.RecompError as exc:
            msgbox.warning(self, "Cover", str(exc))
            return
        self._rc_loader.discard(r.id)
        self._rc_checked_art.pop(r.id, None)
        self._rc_art.pop(r.id, None)
        self._rc_art_tried.discard(r.id)
        if path is not None:
            self._rc_set_art(r.id, path)
        else:
            self._rc_detail_cover(r)
            self.rc_list.viewport().update()
        self.rc_status.setText(f"Changed the cover of {r.name}." if data is not None else f"Removed the cover of {r.name}.")

    def _rc_unlist(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None or not rc.is_custom(r) or r.id in self._rc_busy:
            return
        if self.rc_store.installed(r.id):
            msgbox.information(self, "Remove from my list", f"{r.name} is installed. Uninstall it first, so its files go too, then take it off your list.")
            return
        if msgbox.question(self, "Remove from my list", f"Take {r.name} off your own list?\n\nIt can be added again later.") != QMessageBox.StandardButton.Yes:
            return
        rc.remove_user_entry(r.id)
        self._rc_back()
        self.rc_status.setText(f"Removed {r.name} from your list.")
        self._rc_reload_catalog()

    def _rc_state(self, r: rc.Recomp, bookmarks: dict[str, str] | None = None) -> dict:
        bookmarks = self.rc_store.bookmarks() if bookmarks is None else bookmarks
        inst = self.rc_store.installed(r.id)
        latest = self._rc_latest.get(r.id)
        if isinstance(latest, tuple):  # GitHub has answered: its word is final
            update = rc.update_available(inst, latest[0].tag)
            news = inst is None and rc.bookmark_news(bookmarks.get(r.id), latest[0].tag)
        elif latest is None:  # not asked yet: the catalog's word on the newest release, so the grid can show it without a request each
            update = rc.update_hinted(inst, r)
            news = inst is None and rc.news_hinted(bookmarks.get(r.id), r)
        else:  # GitHub was asked and had no usable release (or couldn't be reached): nothing to say
            update = news = False
        own = self._rc_owned.get(r.id)
        kids = self._rc_group_kids(r.id)
        return {"group": len(kids) + 1 if kids else 0, "installed": inst is not None, "update": bool(update), "owned": ("remote" if own.remote else own.status) if own else "", "rom": cc.badge(own), "installed_tone": cc.installed_tone(own, self._rc_needs_game(r)), "bookmarked": r.id in bookmarks,
                "news": bool(news), "ai": r.ai, "gone": rc.gone_state(r) if inst is not None else "", "archived": bool(r.archived and inst is not None),
                "setup": recompstate.state(self.rc_store, r.id, recompstate.signature(inst.version, needs.for_recomp(r))) if inst is not None else ""}

    def _rc_all(self) -> list[rc.Recomp]:
        """Every project that is a card in its own right: the catalog, and any project folded behind one that has been installed since
        (it steps out of the stack: an installed project is never kept behind another)."""
        out = list(self._rc_catalog)
        for r in self._rc_catalog:
            out.extend(c for kid in r.folded if (c := self._rc_by_id.get(kid.id)) is not None and self.rc_store.installed(kid.id))
        return out

    def _rc_group_kids(self, rid: str) -> list[rc.Recomp]:
        """The other projects for this project's game, as they will be installed from. (An installed one is a poster of its own, not listed here.)"""
        r = self._rc_by_id.get(rid)
        if r is None:
            return []
        return [c for kid in r.folded if (c := self._rc_by_id.get(kid.id)) is not None and not self.rc_store.installed(kid.id)]

    def _rc_group_members(self, rid: str) -> list[rc.Recomp]:
        """Everything that plays this poster's game, the recommended project (the poster's own) first."""
        r = self._rc_by_id.get(rid)
        return [] if r is None else [r, *self._rc_group_kids(rid)]

    def _rc_group_open(self, item: QListWidgetItem) -> None:
        """List a game's projects beside its poster."""
        rid = item.data(ID_ROLE)
        (closed, at), self._rc_group_click_closed = self._rc_group_click_closed, ("", 0.0)
        if rid == closed and time.monotonic() - at < 0.8:  # a click on the poster puts an open list away (Qt does that, then passes the click on): it is not a second open
            return
        if self._rc_group_picker is not None and self._rc_group_picker.members[0].id == rid:
            self._rc_group_close()  # (and where the click did reach the poster with the list still open, the click closes it)
            return
        r, members = self._rc_by_id.get(rid), self._rc_group_members(rid)
        if r is None or len(members) < 2:
            self._rc_show_detail(rid)
            return
        self._rc_group_close()
        poster = self.rc_list.itemDelegate().poster_rect(self.rc_list.visualItemRect(item), r)
        view = self.rc_list.viewport()
        anchor = QRect(view.mapToGlobal(poster.topLeft().toPoint()), poster.size().toSize())
        self._rc_group_picker = GroupPicker(self, r.game, members)
        self._rc_group_picker.show_beside(anchor)

    def _rc_group_close(self) -> None:
        picker, self._rc_group_picker = self._rc_group_picker, None
        if picker is not None:
            picker.close()

    def _rc_group_refresh(self) -> None:
        if self._rc_group_picker is not None:
            self._rc_group_picker.refresh()

    def _rc_fill(self, *_a) -> None:
        text = self.rc_search.text().lower().split()
        system = self.rc_system.currentData() or ""
        kind = self.rc_kind.currentData() or ""
        mine = self.rc_mine.isChecked()
        installed = self.rc_installed.isChecked()
        only_bookmarked = self.rc_bookmarked.isChecked()
        hide_ai = self.rc_hide_ai.isChecked()
        playable, deck = self.rc_playable.isChecked(), self.rc_deck.isChecked()
        new_days = self.rc_new_days.value() if self.rc_new.isChecked() else 0
        bookmarks = self.rc_store.bookmarks()
        self._rc_group_close()
        self.rc_list.clear()
        shown = 0
        ahead: list[rc.Recomp] = []
        # by game title, A to Z (a game's own projects are behind its poster, in the list that opens from it)
        pool = self._rc_all()
        if only_bookmarked:  # (a bookmarked project folded behind another is found here: that is what bookmarking it is for)
            have = {r.id for r in pool}
            pool += [c for r in self._rc_catalog for kid in r.folded if kid.id in bookmarks and kid.id not in have and (c := self._rc_by_id.get(kid.id)) is not None]
        for r in sorted(pool, key=lambda r: (r.game.casefold(), -r.stars, r.name.casefold())):
            if system and r.system != system:  # cheap filters first: _rc_state() touches disk
                continue
            if kind and kind not in rc.kinds_of(r):
                continue
            if mine and not rc.is_custom(r):
                continue
            if hide_ai and r.ai in rc.AI_MADE:
                continue
            if new_days and not rc.new_within(r, new_days):
                continue
            if playable and r.completeness not in ("playable", "mostly"):
                continue
            if deck and r.deck not in ("verified", "works"):
                continue
            if text:
                blob = f"{r.name} {r.game} {r.system} {' '.join(r.tags)}".lower()
                if not all(t in blob for t in text):
                    continue
            state = self._rc_state(r, bookmarks)
            if installed and not state.get("installed"):
                continue
            if self.rc_has_game.isChecked() and not state.get("owned"):
                continue
            if self.rc_set_up.isChecked() and state.get("setup") != "set":
                continue
            if only_bookmarked and not state.get("bookmarked"):
                continue
            item = QListWidgetItem()
            item.setData(ID_ROLE, r.id)
            item.setData(STATE_ROLE, state)
            item.setSizeHint(QSize(CELL_W, CELL_H))
            item.setToolTip(f"{r.name}: {r.game} ({r.system})" + (f". {state['group']} projects play this game: click to choose" if state.get("group") else ""))
            self.rc_list.addItem(item)
            shown += 1
            if lbdump.available() and shown <= PREFETCH and r.id not in self._rc_art and rc.cached_cover(r) is None:
                ahead.append(r)  # (queued below, after the list is built, so what is painted first still goes first)
        for r in reversed(ahead):  # (the queue takes the newest first: the first posters of the grid are asked for first)
            self._rc_ensure_art(r)
        self._rc_refresh_status(shown)

    def _rc_refresh_status(self, shown: int | None = None) -> None:
        total = len(self._rc_catalog)
        shown = self.rc_list.count() if shown is None else shown
        if self.rc_mine.isChecked():
            msg = (f"{shown} of your own project{'s' if shown != 1 else ''}." if shown else
                   "You haven't added any recomps yet. Press Add recomp... to add one from its address (GitHub, GitLab or a Forgejo server).")
        elif self.rc_bookmarked.isChecked():
            msg = (f"{shown} bookmarked project{'s' if shown != 1 else ''}." if shown else
                   "Nothing is bookmarked yet. Click the pin on a poster, or on a project's page, to keep an eye on it without installing it.")
        elif self.rc_installed.isChecked():
            msg = (f"{shown} of {total} projects installed." if shown else "Nothing is installed yet. Open a project and press Install, or choose your Recomps folder and press Find installed.")
        else:
            msg = f"{shown} of {total} projects."
            if not self._rc_owned:
                msg += " Run the Library Report and press Check my library to see which ones you can play."
        self.rc_status.setText(msg)

    # ---- covers ---------------------------------------------------------------------------------------------
    def _rc_art_busy_again(self, r):
        self._rc_art_tried.discard(r.id)
        self._rc_checked_art.pop(r.id, None)

    def _rc_pixmap(self, r: rc.Recomp) -> QPixmap | None:
        """The poster for the grid. Called while painting, so only what is on screen is ever loaded or fetched."""
        if r.id not in self._rc_art:
            now = time.monotonic()
            if now - self._rc_checked_art.get(r.id, -3.) >= 3.:
                self._rc_checked_art[r.id] = now
                dropped = self._rc_loader.request(r, r, self.rc_store.sgdb_key(), self.devicePixelRatioF())
                self._rc_checked_art.pop(dropped, None)
        return self._rc_poster(r.id)

    def _rc_cached(self, r, key, pix, settled):
        if pix is not None:
            self._rc_art.put(r.id, pix, ART_CACHE_MAX)
            self.rc_list.viewport().update()
        if not settled and r.id not in self._rc_art_tried:
            self._rc_art_tried.add(r.id)
            self._rc_art_q.add(r, key, self.rc_store.token())

    def _rc_poster(self, rid: str) -> QPixmap | None:
        """The grid's poster for a recomp: its cover cut to the one poster shape (see poster_fill), kept until the cover changes.
        The page's own big cover keeps the picture's real shape (`_rc_art`)."""
        art = self._rc_art.get(rid)
        if art is None:
            return None
        cache = self.__dict__.setdefault("_rc_poster_cache", {})
        hit = cache.get(rid)
        if hit is not None and hit[0] == art.cacheKey():
            return hit[1]
        if len(cache) > ART_CACHE_MAX:
            cache.clear()
        poster = poster_fill(art, POSTER_W, POSTER_H)
        cache[rid] = (art.cacheKey(), poster)
        return poster

    def _rc_ensure_art(self, r: rc.Recomp) -> None:
        """Load the cached poster now, and queue a background fetch for a missing one (or a better one, once a SteamGridDB key is set)."""
        if r.id not in self._rc_art and (hit := rc.cached_cover(r)) is not None:
            self._rc_set_art(r.id, hit, repaint=False)
        key = self.rc_store.sgdb_key()
        if r.id in self._rc_art_tried or rc.cover_settled(r, key):
            return
        self._rc_art_tried.add(r.id)
        self._rc_art_q.add(r, key, self.rc_store.token())

    def _rc_set_art(self, rid: str, path: Path | None, repaint: bool = True) -> None:
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        pix = cover_pixmap(path, DETAIL_W, DETAIL_H, dpr)
        if pix is None:
            return
        self._rc_loader.discard(rid)
        self._rc_art.put(rid, pix, ART_CACHE_MAX)
        if repaint:
            self.rc_list.viewport().update()
            self._rc_group_refresh()  # (a row in the list may be the one whose cover just arrived)
        if rid == self._rc_current and (cur := self._rc_by_id.get(rid)) is not None:
            self._rc_detail_cover(cur)
            if not self._rc_banner_real:
                self._rc_set_banner(self._rc_banner_stand_in(cur), False)

    # ---- the banner behind a project's page -------------------------------------------------------------------
    def _rc_set_banner(self, pix: QPixmap | None, real: bool) -> None:
        self.rcd_view.set_art(pix)
        self._rc_banner_real = real and pix is not None and not pix.isNull()
        self.rcd_hero.setStyleSheet(self._rc_hero_css())  # see-through while there is art behind it

    def _rc_banner_stand_in(self, r: rc.Recomp) -> QPixmap | None:
        """Until real banner art is found (or if there is none) the poster, blown up soft, stands in for it."""
        cover = self._rc_art.get(r.id)
        return cover.scaled(32, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation) if cover is not None else None

    def _rc_load_banner(self, r: rc.Recomp) -> None:
        """Put the banner of the game this project plays behind its page: a saved one shows at once, otherwise it is looked for in the
        background (SteamGridDB with the person's key, else LaunchBox fan art) and swaps in when it arrives."""
        key = mm.recomp_banner_key(r.game)
        self._rc_banner_key = key
        saved = mm.cached_recomp_banner(r.game)
        if saved is not None:
            self._rc_set_banner(QPixmap(str(saved)), True)
            return
        self._rc_set_banner(self._rc_banner_stand_in(r), False)
        if key in self._rc_banner_busy:
            return
        self._rc_banner_busy.add(key)
        sgdb, q = self.rc_store.sgdb_key(), self.ui_q

        def work() -> None:
            try:
                found = mm.fetch_recomp_banner(r, sgdb)
            except Exception:  # a banner is a nicety: whatever goes wrong, the page just goes without
                found = None
            q.put(("recomp_banner", key, str(found) if found else ""))
        threading.Thread(target=work, daemon=True).start()

    # ---- opening a project ----------------------------------------------------------------------------------
    def _rc_open_item(self, item: QListWidgetItem | None) -> None:
        if item is None or time.monotonic() - self._rc_pin_click < 0.3:  # (the click that just bookmarked a poster is not a click on the poster)
            return
        self._rc_group_open(item)  # (a game with several projects lists them first; a game with one goes straight to its page)

    def _rc_back(self) -> None:
        rid = self._rc_current
        self._rc_mark_seen(rid)
        self._rc_cancel_flight()
        leaving = None  # the page's cover and where it is, for it to glide back to its place in the grid
        if rid and self._rc_can_fly() and self.rc_views.currentIndex() == 1:
            view = self.settings_scroll.viewport()
            box = flight.box_of(self.rcd_cover, view)
            if view.rect().intersects(box):
                leaving = (flight.picture_of(self.rcd_cover), box)
        self._rc_current = ""
        self.rc_views.setCurrentIndex(0)
        self._rc_fill()
        self._rc_scroll_list(self._rc_list_scroll)  # back to where the grid was
        if leaving is not None:
            self._rc_fly_to_poster(rid, *leaving)

    # ---- the cover's flight between the grid and a page -------------------------------------------------------
    def _rc_can_fly(self) -> bool:
        return False  # the detail is a card over the blurred list: no cover flight

    def _rc_scroll_list(self, value: int) -> None:
        """Move the grid's scroll bar, now and once more after it has been laid out (a rebuilt list starts at the top)."""
        bar = self.rc_list.verticalScrollBar()
        bar.setValue(value)
        QTimer.singleShot(0, lambda: bar.setValue(value))

    def _rc_poster_box(self, rid: str) -> QRect | None:
        """Where this game's cover is in the grid, in the coordinates of the scroll area's viewport (where the flying picture lives);
        None when the game isn't in the grid or its row is scrolled out of sight."""
        if rid not in self._rc_by_id:
            return None
        for i in range(self.rc_list.count()):
            item = self.rc_list.item(i)
            if item.data(ID_ROLE) == rid:
                break
        else:
            return None
        cell = self.rc_list.visualItemRect(item)
        grid = self.rc_list.viewport()
        if not grid.rect().intersects(cell):
            return None
        slot = QRectF(cell.x() + (cell.width() - POSTER_W) / 2, cell.y() + 6, POSTER_W, POSTER_H)  # the same slot the delegate paints into
        poster = art_rect(slot, self._rc_poster(rid)).toRect()
        return QRect(grid.mapTo(self.settings_scroll.viewport(), poster.topLeft()), poster.size())

    def _rc_cancel_flight(self) -> None:
        self._rc_flight_id += 1
        if self._rc_flight is not None:
            self._rc_flight.finish()  # puts back whatever it was holding hidden
            self._rc_flight = None

    def _rc_fly_to_page(self, start: QRect) -> None:
        """The grid's cover glides to its place on the page while the page fades in; the page's own copy stays hidden until it lands."""
        view = self.settings_scroll.viewport()
        cover = self.rcd_cover
        picture = flight.picture_of(cover)
        motion.reveal(self.rc_views.widget(1))
        flight.hold(cover)
        self._rc_flight = flight.Flight(view, picture, start, lambda: flight.box_of(cover, view), done=lambda: flight.release(cover)).go()

    def _rc_fly_to_poster(self, rid: str, picture, start: QRect) -> None:
        """The page's cover glides back down to its cell while the grid fades in. The cell is looked up on every frame (the grid may still be
        settling) and its own cover stays out of sight until the picture lands on it."""
        view = self.settings_scroll.viewport()
        self._rc_hold_id = rid
        self.rc_list.viewport().update()

        def done() -> None:
            self._rc_hold_id = ""
            self.rc_list.viewport().update()

        motion.reveal(self.rc_views.widget(0))
        self._rc_flight = flight.Flight(view, picture, start, lambda: self._rc_poster_box(rid), done=done).go()

    def _rc_show_detail(self, rid: str) -> None:
        r = self._rc_by_id.get(rid)
        if r is None:
            return
        self._rc_cancel_flight()
        leaving = None  # where this game's cover is in the grid, for it to glide up from
        if self.rc_views.currentIndex() == 0:
            self._rc_list_scroll = self.rc_list.verticalScrollBar().value()
            if self._rc_can_fly():
                leaving = self._rc_poster_box(rid)
        self._rc_current = rid
        self._rc_snap = True  # a different game: its buttons swap at once; only a change to the same one animates
        self.rc_views.setCurrentIndex(1)
        self._rc_detail_cover(r)
        self._rc_ensure_art(r)
        self._rc_load_banner(r)
        clear_layout(self.rcd_chips)
        self.rcd_chips.addWidget(self._rc_chip(r.system.upper(), chip_css(T.accent_text)))
        for tag in r.tags[:4]:
            self.rcd_chips.addWidget(self._rc_chip(tag, pill_css(T.warn if tag == "Unverified" else T.fg3)))
        clear_layout(self.rcd_fact_chips)
        tones = {"ok": T.ok, "accent": T.accent_text, "warn": T.warn, "bad": T.bad, "muted": T.fg3}
        for text, tone, tip in rc.fact_chips(r):
            chip = self._rc_chip(text, pill_css(tones[tone]))
            chip.setToolTip((f"The project says: “{tip}”\n" if tip else "") + "As read from its own page by Decomp Buddy.")
            self.rcd_fact_chips.addWidget(chip)
        self.rcd_fact_chips.addStretch(1)
        self.rcd_facts_box.setVisible(self.rcd_fact_chips.count() > 1)
        self.rcd_title.setText(r.name)
        self.rcd_sub.setText(f"Plays {r.game}  ·  by {r.repo.split('/')[0]}")
        self.rcd_desc.setVisible(False)  # (the "From the developers" card below says this, and falls back to this text: it was on the page twice)
        links = rc.repo_links(r)  # (GitHub, or the site the project lives on)
        if r.website:
            links.insert(0, ("Website", r.website))
        if r.discord:
            links.append(("Discord", r.discord))
        accent = T.accent_text.name()

        def link(text: str, url: str) -> str:
            return (f'<p style="margin: 0 0 8px 0;"><a href="{html.escape(url, quote=True)}" style="color: {accent}; '
                    f'text-decoration: none;">{html.escape(text)}&nbsp;&nbsp;↗</a></p>')
        body = "".join(link(t, u) for t, u in links)
        if r.others:  # other projects for the same game that the curated list folded into this one
            body += (f'<p style="margin: 10px 0 6px 0; color: {T.fg3.name()}; font-size: 9pt; font-weight: 600;">'
                     "Other projects for this game</p>" + "".join(link(name, repo if repo.startswith("https://") else f"https://github.com/{repo}") for name, repo in r.others[:6]))
        self.rcd_links.setText(body)
        self.rcd_notes.setMarkdown(f"Checking {rc.source_name(r)}...")
        self._rc_set_about(self._rc_about.get(rid) or r.description or "Loading...")
        self.rcd_notes_toggle.setChecked(False)  # release notes start collapsed
        if rid not in self._rc_about:
            self._rc_fetch_about(r)
        self._rc_set_game(self._rc_game.get(rid, ""))
        if rid not in self._rc_game:
            self._rc_fetch_game(r)
        self.rcd_bar.setValue(0)
        self.rcd_msg.setText("")
        self._rc_refresh_detail()
        if rid not in self._rc_latest:
            self._rc_fetch_latest(r)
        if leaving is not None:
            self._rc_fly_to_page(leaving)

    def _rc_toggle_notes(self, open_: bool) -> None:
        motion.set_visible(self.rcd_notes, open_, axis="height", animate=not self._rc_snap)
        self._rc_notes_title()

    def _rc_notes_title(self) -> None:
        latest = self._rc_latest.get(self._rc_current)
        version = latest[0].tag if isinstance(latest, tuple) else ""
        self.rcd_notes_ver.setText(version)
        self.rcd_notes_ver.setVisible(bool(version))
        on = self.rcd_notes_toggle.isChecked()
        self.rcd_notes_toggle.setText("Hide release notes" if on else "Show release notes")
        self.rcd_notes_toggle.setIcon(icons.icon("chevron-down" if on else "chevron-right", T.fg3, icons.CHEVRON_PX))

    @staticmethod
    def _rc_needs_game(r: rc.Recomp) -> bool:
        """An engine remake rebuilds the game from scratch, so it doesn't need the person's own copy."""
        return "Engine remake" not in rc.kinds_of(r)

    @staticmethod
    def _rc_para(text: str) -> str:
        return f'<p style="margin: 0; line-height: 155%;">{html.escape(text)}</p>'

    def _rc_set_about(self, text: str) -> None:
        self.rcd_about.setText(self._rc_para(text))

    @staticmethod
    def _rc_chip(text: str, css: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(css)
        return label

    def _rc_detail_cover(self, r: rc.Recomp) -> None:
        """The poster on the page with round corners, or - when there is none yet - one made from the letters of the game's title."""
        pix = self._rc_art.get(r.id)
        if pix is not None:
            self.rcd_cover.setText("")
            self.rcd_cover.setStyleSheet("background: transparent; border: none;")
            dpr = pix.devicePixelRatio() or 1.0
            self.rcd_cover.setFixedSize(math.ceil(pix.width() / dpr), math.ceil(pix.height() / dpr))  # the container is the poster's own size
            self.rcd_cover.setPixmap(rounded_pixmap(pix, 16))
            return
        self.rcd_cover.setText("")
        self.rcd_cover.setStyleSheet("background: transparent; border: none;")
        self.rcd_cover.setFixedSize(DETAIL_W, DETAIL_H)
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        self.rcd_cover.setPixmap(rounded_pixmap(placeholder_pixmap(r.game, DETAIL_W, DETAIL_H, dpr), 16))  # the same poster the grid shows

    def _rc_refresh_detail(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None:
            return
        animate, self._rc_snap = not self._rc_snap, False  # buttons come and go smoothly when this game's state changes
        inst = self.rc_store.installed(r.id)
        latest = self._rc_latest.get(r.id)
        busy = r.id in self._rc_busy
        own = self._rc_owned.get(r.id)
        unverified = "Unverified" in r.tags
        clear_layout(self.rcd_rom_box)
        unavailable = bool(inst is not None and rc.gone_state(r))  # (installed, and no longer to be had: not the same as "files missing" below)
        gone = bool(inst and not inst.exe_path().exists())  # a linked copy that was moved or deleted
        shared = bool(inst and inst.linked == "file")  # the person's own, in a folder with other programs: started, never updated
        seen = self.rc_store.bookmarks().get(r.id)
        # -- the game: one card (found or not, where it is, download / make copy / update + DLC)
        readmes, _said, held = self._rc_inspect(r, inst)
        addon_game, addons, addon_notes = self._rc_addon_state(r, inst, own, held)
        self._rc_paint_card(r, inst, own, held, addon_game, addons, addon_notes, animate)
        # -- the warnings: only what the player must not miss, worst first, a few at most (the rest lives in the card, the badges and Details)
        notes: list[tuple[str, str]] = list(cc.gone_lines(r)) if inst is not None else []
        if gone:
            notes.append(("bad", f"Its files are missing from {inst.folder}. Reinstall it, or point Distill at your copy."))
        elif shared:
            notes.append(("info", "Shares a folder with other programs: Distill starts it but won't update it."))
        if inst is None and isinstance(latest, tuple) and rc.bookmark_news(seen, latest[0].tag):
            notes.append(("info", f"New release {latest[0].tag} since you last looked."))
        elif inst is None and latest is None and rc.news_hinted(seen, r):  # (GitHub not asked yet: the catalog's word)
            notes.append(("info", f"New release {r.latest} since you last looked."))
        listed = self._rc_raw.get(r.id)
        if listed is not None and (listed.host, listed.repo.lower()) != (r.host, r.repo.lower()):  # installing from somewhere other than the listing
            pick = next((c for c in rc.alternatives_for(listed) if (c.host, c.repo.lower()) == (r.host, r.repo.lower())), None)
            notes.append(("info", f"Installs from {pick.label if pick else rc.repo_url(r)}."))
        if r.uploaded_by == "other":
            who = ", ".join(r.uploaders) or "someone"
            notes.append(("warn", f"Files uploaded by {who}, who isn't the project's owner. Only install them if you know who that is."))
        if r.ai == "generated":
            notes.append(("warn", f"{rc.AI_LABELS[r.ai]}." + (f" {r.ai_note}" if r.ai_note else "")))
        if unverified:
            notes.append(("warn", "Found by a GitHub search and not checked: it may not be a game."))
        stamp = recompstate.state(self.rc_store, r.id, recompstate.signature(inst.version, needs.for_recomp(r))) if inst else ""
        if stamp == "changed":
            notes.append(("warn", "Updated since you marked it set up: check again."))
        for note in cc.warnings(notes, 3):
            self.rcd_rom_box.addWidget(Callout(*note))
        self.rcd_setup.setChecked(stamp == "set")
        self.rcd_setup.setToolTip("Set up. Click to unmark." if stamp == "set" else "Updated since you marked it set up. Click to mark it again." if stamp == "changed"
                                  else "Mark as set up. Only a mark: nothing is copied or changed.")
        motion.set_visible(self.rcd_setup, inst is not None, axis="width", animate=animate)
        motion.set_visible(self.rcd_readme, bool(readmes), axis="width", animate=animate)
        self.rcd_bookmark.setProperty("bookmarked", seen is not None)
        self._rc_paint_bookmark()
        undo = rc.rollback_info(self.rc_store, r.id) if not busy else None  # (not while it is being installed)
        if undo is not None:
            self.rcd_rollback.setToolTip(f"Roll back: undo the last update and go back to {undo['version']}.")
        motion.set_visible(self.rcd_rollback, undo is not None, axis="width", animate=animate)
        update = bool(isinstance(latest, tuple) and rc.update_available(inst, latest[0].tag))
        if busy:
            status, colour = "Working...", T.accent_text
        elif gone:
            status, colour = "Files missing", T.bad
        elif update:
            status, colour = "Update available", T.warn
        elif inst:
            status, colour = "Installed", T.ok
        else:
            status, colour = "Not installed", T.fg3
        self.rcd_status.setText(status)
        T.bind_css(self.rcd_status, lambda: pill_css(colour))
        rows: list[tuple[str, str, object]] = []
        if inst:
            rows.append(("Installed", inst.version or "Version unknown", None))
            rows.append(("Install", "Your own copy, linked" if inst.linked else "Installed by Distill", None))
        if isinstance(latest, tuple):
            rel, asset = latest
            rows.append(("Latest release", rel.tag, T.warn if update else None))
            rows.append(("Released", rel.published, None))
            rows.append(("Download", f"{asset['name']} ({rc.fmt_size(asset['size'])})", None))
            self.rcd_notes.setMarkdown(rel.body or "_No release notes._")
        elif isinstance(latest, str):
            rows.append(("Latest release", latest, None))
            self.rcd_notes.setMarkdown("_Release notes unavailable._")
        elif unavailable:
            rows.append(("Latest release", "Not available any more", T.bad))
        elif r.latest:
            rows.append(("Latest release", f"{r.latest} (checking {rc.source_name(r)}...)", None))
        else:
            rows.append(("Latest release", "Checking...", None))
        if inst:
            rows.append(("Location", break_path(inst.folder), None))
        rows.append(("Developer", r.repo.split("/")[0], None))
        if r.stars:
            rows.append((f"{rc.source_name(r)} stars", f"★ {r.stars:,}", None))
        if r.updated:
            rows.append(("Last commit", r.updated, None))
        if unavailable:
            rows.insert(0, ("Availability", "Taken down" if r.takedown else "No longer listed", T.bad if r.takedown else T.warn))
        if r.ai:
            rows.append(("AI use", f"{rc.AI_LABELS[r.ai]} (per Decomp Buddy)", T.warn if r.ai == "generated" else None))
        for label, text, level in rc.trust_rows(r):
            rows.append((label, text, T.warn if level == "warn" else None))
        if r.source:
            rows.append(("Listed by", r.source, None))
        if listed is not None and (listed.host, listed.repo.lower()) != (r.host, r.repo.lower()):
            rows.append(("Installs from", rc.source_name(r), None))
        self.rcd_source.setToolTip("Install from a different repository: the one it was listed with, another the app knows, or an address you type.")
        self.rcd_facts.set_facts(rows)
        unknown = bool(inst and inst.linked and not inst.version)  # linked, version not known: the latest release is offered as an update
        # Installed and up to date: Play is the thing to do, so it is the big button, and the rarer Reinstall takes the small one's place.
        play_leads = bool(inst is not None and not busy and not (update or unknown) and not gone)
        self._rc_main_role = "play" if play_leads else "install"
        can_download = isinstance(latest, tuple) and not shared
        why_not = self._rc_install_reason(r, inst, latest, unavailable, shared)
        if play_leads:
            self.rcd_main.setText("Play")
            self.rcd_main.setEnabled(True)
            self.rcd_main.setToolTip(f"Start {r.name}.")
        else:
            self.rcd_main.setText("Cancel" if busy else "Update" if update or unknown else "Install" if not inst else "Reinstall")
            self.rcd_main.setEnabled(busy or can_download)
            self.rcd_main.setToolTip("" if busy or can_download else why_not)  # a disabled button says why, as its tooltip
        small = "refresh" if play_leads else "play"
        if small != self._rc_small_icon:
            symbolize(self.rcd_play, small, "")
            self._rc_small_icon = small
        if play_leads:
            self.rcd_play.setAccessibleName("Reinstall")
            self.rcd_play.setToolTip("Reinstall: download this version again over your install. Only the files the download replaces are touched." if can_download
                                     else f"Reinstall isn't available: {why_not[0].lower() + why_not[1:] if why_not else 'the download is not known yet.'}")
            self.rcd_play.setEnabled(can_download)
        else:
            self.rcd_play.setAccessibleName("Play")
            self.rcd_play.setToolTip("Play")
            self.rcd_play.setEnabled(inst is not None and not busy and not gone)
        motion.set_visible(self.rcd_play, inst is not None, axis="width", animate=animate)
        self.rcd_locate.setEnabled(not busy)
        forget = bool(inst and inst.linked)
        self.rcd_remove.setAccessibleName("Remove" if forget else "Uninstall")  # (an icon: the words are the tooltip and the accessible name)
        self.rcd_remove.setToolTip("Remove: forget this copy. Your files are left where they are." if forget else "Uninstall: delete this install.")
        motion.set_visible(self.rcd_more, inst is not None, axis="width", animate=animate)
        motion.set_visible(self.rcd_remove, inst is not None, axis="width", animate=animate)
        self.rcd_remove.setEnabled(not busy)
        mine = rc.is_custom(r)
        motion.set_visible(self.rcd_edit, mine, axis="width", animate=animate)
        motion.set_visible(self.rcd_unlist, mine, axis="width", animate=animate)
        self.rcd_unlist.setEnabled(not busy)
        motion.set_visible(self.rcd_bar, busy, axis="height", animate=animate)
        self._rc_notes_title()

    @staticmethod
    def _rc_install_reason(r: rc.Recomp, inst, latest, unavailable: bool, shared: bool) -> str:
        """Why Install / Update / Reinstall can't be pressed right now, in a sentence (the button's tooltip); '' when it can."""
        if shared:
            return "This copy shares a folder with other programs, so Distill will start it but won't update or replace it."
        if isinstance(latest, tuple):
            return ""
        if isinstance(latest, str):
            return latest  # e.g. "No download for windows in the recent releases. Use the GitHub link."
        if unavailable:
            return "This project isn't available to download any more."
        return "Still looking up the latest release. This lights up when a download for your system is found."

    # ---- latest release -------------------------------------------------------------------------------------
    def _rc_fetch_latest(self, r: rc.Recomp, force: bool = False) -> None:
        store = self.rc_store
        if rc.gone_state(r) and store.installed(r.id):
            return  # (nothing to ask about: it isn't available any more, and the page says so)

        def work() -> None:
            try:
                found = rc.choose_release(rc.releases_for(r, store, force), r)
                out: object = found if found else f"No download for {rc.platform_key()} in the recent releases. Use the {rc.source_name(r)} link."
            except rc.RecompError as exc:
                out = str(exc)
            self.ui_q.put(("recomp_latest", r.id, out))
        threading.Thread(target=work, daemon=True).start()

    def _rc_fetch_about(self, r: rc.Recomp, force: bool = False) -> None:
        store = self.rc_store

        def work() -> None:
            self.ui_q.put(("recomp_about", r.id, rc.project_about(r.repo, store, force, r.description, host=r.host)))
        threading.Thread(target=work, daemon=True).start()

    def _rc_fetch_game(self, r: rc.Recomp, force: bool = False) -> None:
        store = self.rc_store

        def work() -> None:
            try:
                text = rc.launchbox_overview(r, store, force)
            except Exception:  # the card is a nicety: whatever goes wrong, it just stays hidden
                text = ""
            self.ui_q.put(("recomp_game", r.id, text))
        threading.Thread(target=work, daemon=True).start()

    def _rc_set_game(self, text: str) -> None:
        paras = [pp.strip() for pp in text.split("\n\n") if pp.strip()]
        self.rcd_game_toggle.blockSignals(True)
        self.rcd_game_toggle.setChecked(False)  # a new text starts collapsed
        self.rcd_game_toggle.blockSignals(False)
        self.rcd_game.setText("".join(f'<p style="margin: 0 0 8px 0; line-height: 155%;">{html.escape(pp)}</p>' for pp in paras))
        self.rcd_game_card.setVisible(bool(paras))
        self._rc_game_overflow(self.rcd_game.overflows)

    def _rc_game_overflow(self, over: bool) -> None:
        self.rcd_game_toggle.setVisible(over)
        on = self.rcd_game_toggle.isChecked()
        self.rcd_game_toggle.setText("Show less" if on else "Show more")
        self.rcd_game_toggle.setIcon(icons.icon("chevron-up" if on else "chevron-down", T.fg3, icons.CHEVRON_PX))

    def _rc_toggle_game(self, open_: bool) -> None:
        self.rcd_game.set_expanded(open_)
        self._rc_game_overflow(self.rcd_game.overflows)

    def _rc_check_updates(self, quiet: bool = False) -> None:
        """Ask GitHub about every installed or bookmarked project (and refresh the open one)."""
        bookmarks = self.rc_store.bookmarks()
        # a bookmarked project the catalog already knows the newest release of needs no request of its own, unless the person asked to check
        todo = [r for r in self._rc_all() if (self.rc_store.installed(r.id) and not rc.gone_state(r)) or (r.id in bookmarks and (not quiet or not r.latest))]
        if self._rc_current and self._rc_current in self._rc_by_id and self._rc_by_id[self._rc_current] not in todo:
            todo.append(self._rc_by_id[self._rc_current])
        if not todo:
            if not quiet:
                self.rc_status.setText("Nothing installed or bookmarked yet, so nothing to check.")
            return
        if not quiet:
            self.rc_status.setText(f"Checking {len(todo)} project(s) for updates...")
        for r in todo:
            self._rc_fetch_latest(r, force=not quiet)

    # ---- install / update / play ----------------------------------------------------------------------------
    def _rc_main_action(self) -> None:
        """The big button: Play once the project is installed and current, else Install / Update / Reinstall / Cancel."""
        if self._rc_main_role == "play":
            self._rc_play()
        else:
            self._rc_install_action()

    def _rc_small_action(self) -> None:
        """The small icon button: Reinstall while Play leads, else Play."""
        if self._rc_main_role == "play":
            self._rc_install_action()
        else:
            self._rc_play()

    def _rc_install_action(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None:
            return
        if r.id in self._rc_busy:
            self._rc_busy[r.id].set()
            self.rcd_msg.setText("Cancelling...")
            return
        latest = self._rc_latest.get(r.id)
        if not isinstance(latest, tuple):
            return
        rel, asset = latest
        if self._rc_owned and not self._rc_owned.get(r.id) and self._rc_needs_game(r) and msgbox.question(
                self, "Install without the game?",
                f"Your library check hasn't found {r.game}.\n\n{r.name} needs your own copy of the game to run. Install it anyway?"
        ) != QMessageBox.StandardButton.Yes:
            return
        cancel = threading.Event()
        self._rc_busy[r.id] = cancel
        self.rcd_bar.setRange(0, 0)
        self.rcd_msg.setText("Starting...")
        self._rc_refresh_detail()
        store = self.rc_store

        def progress(text: str, done: int, total: int) -> None:
            self.ui_q.put(("recomp_prog", r.id, text, done, total))

        def work() -> None:
            try:
                inst = rc.Installer(store, progress, cancel).install(r, rel, asset)
                self.ui_q.put(("recomp_done", r.id, inst, ""))
            except rc.Cancelled:
                self.ui_q.put(("recomp_done", r.id, None, "Cancelled."))
            except rc.RecompError as exc:
                self.ui_q.put(("recomp_done", r.id, None, str(exc)))
            except Exception as exc:  # whatever else goes wrong is shown, not lost in a thread
                self.ui_q.put(("recomp_done", r.id, None, f"{type(exc).__name__}: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    def _rc_play(self) -> None:
        inst = self.rc_store.installed(self._rc_current)
        if inst is None:
            return
        try:
            rc.launch(inst)
            self.rcd_msg.setText("Started.")
        except rc.RecompError as exc:
            self.rcd_msg.setText(str(exc))

    def _rc_open_folder(self) -> None:
        if inst := self.rc_store.installed(self._rc_current):
            QDesktopServices.openUrl(QUrl.fromLocalFile(inst.folder))

    def _rc_show_rom(self) -> None:
        if (own := self._rc_owned.get(self._rc_current)) and own.path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(own.path).parent)))

    def _rc_rollback(self) -> None:
        """Take the last update back: say exactly what happens, then do it (it is a few files, so no waiting)."""
        r = self._rc_by_id.get(self._rc_current)
        if r is None or r.id in self._rc_busy:
            return
        info = rc.rollback_info(self.rc_store, r.id)
        if info is None:
            self._rc_refresh_detail()
            return
        many = "s" if info["files"] != 1 else ""
        ask = msgbox.question(self, "Roll back", f"Go back from {info['from']} to {info['version']}?\n\nThe update is undone: the {info['files']} file{many} it changed are "
                                                 "put back as they were. Your saves and settings stay, except a file the update itself replaced. "
                                                 "You can update again at any time.")
        if ask != QMessageBox.StandardButton.Yes:
            return
        try:
            self.rcd_msg.setText(rc.rollback(self.rc_store, r.id))
        except rc.RecompError as exc:
            self.rcd_msg.setText(str(exc))
        self._rc_refresh_detail()
        self._rc_refresh_item(r.id)

    def _rc_uninstall(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None or r.id in self._rc_busy:
            return
        inst = self.rc_store.installed(r.id)
        if inst is not None and inst.linked:
            ask = msgbox.question(self, "Remove from Distill", f"Stop managing {r.name}?\n\nYour files stay exactly where they are; Distill just "
                                                               "forgets where it is. You can link it again at any time.")
        else:
            gone = rc.reinstall_warning([r])  # (a project that can't be downloaded again: said before it is deleted, not after)
            ask = msgbox.question(self, "Uninstall", f"Remove {r.name} from this PC?\n\n" + (gone + "\n\n" if gone else "") +
                                  "Its folder is deleted, including any saves or settings the game keeps there. Your own game files are not touched.")
        if ask != QMessageBox.StandardButton.Yes:
            return
        self.rcd_msg.setText(rc.uninstall(self.rc_store, r))
        self._rc_refresh_detail()
        self._rc_refresh_item(r.id)

    # ---- stars: keeping an eye on a project without installing it --------------------------------------------
    def _rc_paint_bookmark(self) -> None:
        """The bookmark button on a project's page: the pin, filled and upright once bookmarked, an outline otherwise."""
        on = bool(self.rcd_bookmark.property("bookmarked"))
        pose = self._rc_pin_pose(self._rc_current)
        solid = pose.fill >= 0.5 if pose is not None else on
        self.rcd_bookmark.setIcon(pin_icon(T.accent if solid else T.fg, on, 20, pose, 32))
        self.rcd_bookmark.setToolTip("Bookmarked: click to remove the bookmark" if on else
                                     "Bookmark this project to keep an eye on it. Bookmarked projects are checked for new releases, installed or not.")

    def _rc_toggle_bookmark(self, rid: str) -> None:
        r = self._rc_by_id.get(rid)
        if r is None:
            return
        store = self.rc_store
        if store.is_bookmarked(rid):
            store.set_bookmarked(rid, False)
            self._rc_pin_play(rid, False)
        else:
            self._rc_pin_play(rid, True)
            latest = self._rc_latest.get(rid)
            seen = latest[0].tag if isinstance(latest, tuple) else (r.latest if rc.release_core(r.latest) else "")  # (the catalog's, when GitHub hasn't been asked)
            store.set_bookmarked(rid, True, seen)
            if not seen:
                self._rc_fetch_latest(r)  # its newest release becomes the starting point: only later ones are news
        if self.rc_bookmarked.isChecked():
            QTimer.singleShot(0, self._rc_fill)  # (not now: this may be inside the click that is still being handled on the grid)
        else:
            self._rc_refresh_item(rid)
        if rid == self._rc_current:
            self._rc_refresh_detail()
        self._rc_refresh_status()

    def _rc_filter_groups(self) -> list[tuple[str, list[AnimRadio]]]:
        """The filter menu's options under short headings, in the order they are shown."""
        return [("Yours", [self.rc_mine, self.rc_installed, self.rc_bookmarked, self.rc_set_up, self.rc_has_game]),
                ("Compatibility", [self.rc_playable, self.rc_deck]),
                ("Show", [self.rc_new, self.rc_hide_ai])]

    def _rc_filter_options(self) -> list[AnimRadio]:
        return [box for _title, boxes in self._rc_filter_groups() for box in boxes]

    def _rc_clear_filters(self) -> None:
        for box in self._rc_filter_options():
            if box.isChecked():
                box.setChecked(False)

    def _rc_show_filters(self) -> None:
        self.rc_filter_menu.exec(self.rc_filter_btn.mapToGlobal(QPoint(0, self.rc_filter_btn.height() + 4)))

    def _rc_filters_changed(self, _on: bool = False) -> None:
        """The filter button says whether any option is on: it takes the accent colour, and its tooltip lists them."""
        names = [box.text() for box in self._rc_filter_options() if box.isChecked()]
        self.rc_filter_btn.setProperty("accent", bool(names))
        self.rc_filter_btn.setText(str(len(names)) if names else "")  # how many are on, beside the icon
        self.rc_filter_btn.setFixedWidth(62 if names else 46)
        clear = getattr(self, "rc_filter_clear", None)
        if clear is not None:
            clear.setEnabled(bool(names))
        self.rc_filter_btn.style().unpolish(self.rc_filter_btn)
        self.rc_filter_btn.style().polish(self.rc_filter_btn)
        self.rc_filter_btn.setToolTip("Filters on: " + ", ".join(names) + ". Click to change them." if names else
                                      "Filters: show only installed, bookmarked, new, playable or Steam Deck projects, or your own, or hide the ones that say AI wrote them.")
        self._rc_paint_filters()

    def _rc_paint_filters(self) -> None:
        on = bool(self.rc_filter_btn.property("accent"))
        self.rc_filter_btn.setIcon(icons.icon("sliders", "#ffffff" if on else T.fg, 18))

    def _rc_hide_ai_changed(self, on: bool) -> None:
        self.rc_store.set_hide_ai(on)
        self._rc_fill()

    def _rc_choose_source(self) -> None:
        """Install from a different repository: ask which, then read its releases and show the page for it."""
        rid = self._rc_current
        listed, now = self._rc_raw.get(rid), self._rc_by_id.get(rid)
        if listed is None or now is None:
            return
        dlg = SourceDialog(self, listed.name, rc.alternatives_for(listed), (now.host, now.repo))
        if not dlg.exec():
            return
        if dlg.use_recommended:
            self.rc_store.clear_install_from(rid)
        elif dlg.choice is not None:
            self.rc_store.set_install_from(rid, *dlg.choice)
        else:
            return
        self._rc_source_changed(rid, now)

    def _rc_source_changed(self, rid: str, before: rc.Recomp) -> None:
        """The repository a project installs from was changed: list it again, forget what was known about the old one's releases, ask the new."""
        self._rc_apply_catalog(self._rc_catalog_raw)
        self._rc_latest.pop(rid, None)
        after = self._rc_by_id.get(rid)
        if after is None:
            return
        if self._rc_current == rid:
            self._rc_refresh_detail()
        self._rc_fetch_latest(after, force=True)
        if self.rc_store.installed(rid) and (before.host, before.repo.lower()) != (after.host, after.repo.lower()):
            self.rc_status.setText(f"Saved. {after.name} is installed from {before.repo}; it will update from {after.repo} from now on. "
                                   "To switch what is installed, uninstall it and install it again.")
        else:
            self.rc_status.setText(f"{after.name} will install from {rc.repo_url(after)}.")

    def _rc_pin_play(self, rid: str, landing: bool) -> None:
        """Start the pin moving: put in (`landing`) or pulled out. With animations off (Settings) it just changes."""
        if not motion.on():
            return
        self._rc_pins[rid] = (time.monotonic(), landing)
        if not self._rc_pin_timer.isActive():
            self._rc_pin_timer.start(motion.frame_ms(self))

    def _rc_pin_pose(self, rid: str) -> pinmath.Pose | None:
        """What this project's pin looks like right now, or None when it isn't moving (draw it settled)."""
        started = self._rc_pins.get(rid)
        if started is None:
            return None
        m = pinmath.progress((time.monotonic() - started[0]) * 1000.0, started[1])
        return None if m is None else pinmath.pose(m, started[1])

    def _rc_pin_tick(self) -> None:
        done = [rid for rid in self._rc_pins if self._rc_pin_pose(rid) is None]
        showing = self._rc_current in self._rc_pins
        for rid in done:
            del self._rc_pins[rid]
        self.rc_list.viewport().update()
        self._rc_group_refresh()
        if showing:
            self._rc_paint_bookmark()  # (also once more after it ends, which draws it settled)
        if not self._rc_pins:
            self._rc_pin_timer.stop()

    def _rc_mark_seen(self, rid: str) -> None:
        """Leaving a bookmarked project's page: the release it shows is the one the person has now seen."""
        latest, r = self._rc_latest.get(rid), self._rc_by_id.get(rid)
        tag = latest[0].tag if isinstance(latest, tuple) else (r.latest if r is not None and latest is None and rc.release_core(r.latest) else "")
        if rid and tag and self.rc_store.is_bookmarked(rid):
            self.rc_store.mark_seen(rid, tag)

    def _rc_grid_menu(self, pos) -> None:
        item = self.rc_list.itemAt(pos)
        r = self._rc_by_id.get(item.data(ID_ROLE)) if item is not None else None
        if r is None:
            return
        menu = QMenu(self)
        menu.addAction("Open", lambda: self._rc_show_detail(r.id))
        menu.addAction("Remove bookmark" if self.rc_store.is_bookmarked(r.id) else "Bookmark", lambda: self._rc_toggle_bookmark(r.id))
        own = self._rc_owned.get(r.id)
        if own is not None and not own.remote and own.status != "verified":
            if recompmatch.marks(self.rc_store).get(r.id) is not None:
                menu.addAction("Take back \"ROM is correct\"", lambda: self._rc_toggle_confirmed(r.id))
            elif cc.can_confirm(own):
                menu.addAction("Mark ROM as correct", lambda: self._rc_toggle_confirmed(r.id))
        inst = self.rc_store.installed(r.id)
        if inst is not None and not inst.linked and r.id not in self._rc_busy:
            menu.addSeparator()
            menu.addAction("Uninstall...", lambda: self._rc_installed_window([r.id]))
        menu.exec(self.rc_list.viewport().mapToGlobal(pos))

    # ---- the installed recomps card ---------------------------------------------------------------------------
    def _rc_installed_window(self, only: list[str] | None = None) -> None:
        self._rc_installed_dialog(only).exec()

    def _rc_installed_dialog(self, only: list[str] | None = None) -> UninstallDialog:
        """Every recomp Distill installed, with the room it takes, to uninstall one or several. A copy the person linked is never listed:
        Distill never deletes it. `only` ticks those projects (from a right-click)."""
        store = self.rc_store
        entries = []
        for r in self._rc_all():
            size = None if r.id in self._rc_busy else rc.install_size(store, r.id)
            if size is not None:
                entries.append(Entry(r.id, r.name, r.system, size, r))

        def remove(e: Entry) -> int:
            r = e.payload
            if r.id in self._rc_busy:
                raise RemoveError("It is being installed right now.")
            folder = rc.deletable_folder(store, store.installed(r.id))
            rc.uninstall(store, r)
            if folder is not None and folder.exists():  # (the install is forgotten either way; what is left is only files)
                self._rc_uninstalled([r.id])
                raise RemoveError(f"Some files in {folder} couldn't be deleted. Is it still running? Delete what is left by hand.")
            return e.size

        dlg = UninstallDialog(
            self, "Installed recomps", entries, rc.recomps_root(store) or rc.root(), lambda e: self._rc_pixmap(e.payload), remove, self._rc_uninstalled,
            noun=("recomp", "recomps"), groups="Console", tip="Uninstall this recomp",
            empty="No recomps installed by Distill are on this computer. A copy you linked yourself is never deleted: remove it from its own page.",
            warn="This deletes the project's folder and frees {size}, including any saves or settings the game keeps there. "
                 "The project stays in the catalog and can be installed again. Your own game files are not touched.",
            extra=lambda entries: rc.reinstall_warning(e.payload for e in entries))
        if only:
            dlg.preselect(set(only))
        return dlg

    def _rc_uninstalled(self, ids: list[str]) -> None:
        """Projects were uninstalled from the card: the grid and an open page show them as not installed."""
        if self.rc_installed.isChecked():
            self._rc_fill()
        else:
            for rid in ids:
                self._rc_refresh_item(rid)
        if self._rc_current in ids:
            self._rc_refresh_detail()
        self.rc_status.setText(f"Uninstalled {len(ids)} recomp{'s' if len(ids) != 1 else ''}.")

    # ---- the Recomps folder, and recomps you already have ---------------------------------------------------
    def _rc_start_dir(self) -> str:
        return self.rc_root_edit.text() or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation)

    def _rc_choose_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose your Recomps folder", self._rc_start_dir())
        if not path:
            return
        rc.set_recomps_root(self.rc_store, path)
        self.rc_root_edit.setText(path)
        self._rc_scan(quiet=False)

    def _rc_scan_clicked(self) -> None:
        if rc.recomps_root(self.rc_store) is None:
            self._rc_choose_root()  # nothing to look in yet: ask where, then look
        else:
            self._rc_scan(quiet=False)

    def _rc_scan(self, quiet: bool = False) -> None:
        """Look in the Recomps folder for recomps already there, in a worker thread."""
        if self._rc_scanning or rc.recomps_root(self.rc_store) is None:
            return
        self._rc_scanning = True
        self.rc_scan_btn.setEnabled(False)
        if not quiet:
            self.rc_status.setText("Looking for recomps you already have...")
        catalog, store = list(self._rc_catalog), self.rc_store

        def work() -> None:
            try:
                found = rc.scan_all(store, catalog)
            except Exception as exc:
                self.ui_q.put(("recomp_scan", None, quiet, f"Search failed: {exc}"))
                return
            self.ui_q.put(("recomp_scan", found, quiet, ""))
        threading.Thread(target=work, daemon=True).start()

    def _rc_on_scan(self, found, quiet: bool, error: str) -> None:
        self._rc_scanning = False
        self.rc_scan_btn.setEnabled(True)
        if found is None:
            self.rc_status.setText(error)
            return
        new = rc.apply_scan(self.rc_store, found)
        self._rc_fill()
        if new:
            names = ", ".join(self._rc_by_id[i].name for i in new if i in self._rc_by_id)
            self.rc_status.setText(f"Found {len(new)} recomp{'s' if len(new) != 1 else ''} you already have: {names}.")
        elif not quiet:
            self.rc_status.setText("No new recomps found. Put them in your Recomps folder, or open one and press \"I already have it\".")
        self._rc_check_updates(quiet=True)
        if self._rc_current:
            self._rc_refresh_detail()

    def _rc_locate_folder(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None:
            return
        path = QFileDialog.getExistingDirectory(self, f"Choose the folder {r.name} is in", self._rc_start_dir())
        if path:
            self._rc_link(r, Path(path))

    def _rc_locate_file(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None:
            return
        path, _f = QFileDialog.getOpenFileName(self, f"Choose {r.name}'s program file", self._rc_start_dir())
        if path:
            self._rc_link(r, Path(path))

    def _rc_link(self, r: rc.Recomp, path: Path) -> None:
        try:
            found = rc.link(self.rc_store, r, path)
        except rc.RecompError as exc:
            self.rcd_msg.setText(str(exc))
            return
        shared = " It shares a folder with other programs, so Distill will start it but won't update it." if found.linked == "file" else ""
        names = [self._rc_by_id[i].name if i in self._rc_by_id else i for i in found.released]
        let_go = f" {' and '.join(names)} was pointing at it and no longer is." if names else ""
        self.rcd_msg.setText(f"Linked {r.name}" + (f" {found.version}" if found.version else "") + f".{shared}{let_go}")
        self._rc_refresh_detail()
        for rid in (r.id, *found.released):
            self._rc_refresh_item(rid)

    # ---- library check --------------------------------------------------------------------------------------
    def _rc_library_entries(self) -> list:
        st = self.org.get("report")
        return [e for f in (st.findings if st else []) for e in f.data]

    def _rc_check_library(self, quiet: bool = False) -> None:
        """Compare what each project needs with the Library Report and with the Games library (its games on this computer, and the ones its
        sources list that are not downloaded yet). `quiet` is for the check made when the page opens: it says nothing if there is nothing to check."""
        entries = [e for e in self._rc_library_entries() if getattr(e, "path", "")]
        try:
            games = [g for g in self.gm_store.games() if g.path]
        except Exception:  # noqa: BLE001 - a Games database that can't be read must not stop the check of the report
            games = []
        if not entries and not games:
            if not quiet:
                self.rc_status.setText("Nothing to check yet: scan your games in Games, or run the Library Report (Organise Library > Library Report), then come back.")
            return
        self.rc_check_btn.setEnabled(False)
        self._rc_check_stop.clear()
        self._rc_check_quiet = quiet
        catalog, stop = list(self._rc_catalog), self._rc_check_stop

        def work() -> None:
            try:
                note = lambda t: self.ui_q.put(("recomp_note", t))  # noqa: E731
                found = rc.merge_matches(rc.match_library(catalog, entries, stop, note) if entries else {},
                                         rc.match_games(catalog, games, stop, note, game_sources.label))
                picks = recompmatch.confirmed(self.rc_store)
                found = recompmatch.apply_confirmed(found, picks, games, game_sources.label)  # (the player's word wins)
                auto = recompmatch.auto_picks(catalog, games, found, picks, lambda rid: recompmatch.dismissed(self.rc_store, rid))
                found = recompmatch.apply_auto(found, auto, games, game_sources.label)  # (then the game Distill is certain of)
            except Exception as exc:
                self.ui_q.put(("recomp_owned", None, "" if quiet else f"Check failed: {exc}"))
                return
            self.ui_q.put(("recomp_owned", found, ""))
        threading.Thread(target=work, daemon=True).start()
        if not quiet:
            self.rc_status.setText("Checking your library...")

    # ---- the Game card ------------------------------------------------------------------------------------------
    def _rc_library_games(self) -> list:
        """The Games library's games that have a file (or a place one would go). Read from the database at most once a minute: the page asks
        for it often, and a big library takes a moment to list."""
        when, games = self._rc_games_cache
        if games and time.time() - when < 60:
            return games
        try:
            games = [g for g in self.gm_store.games() if g.path]
        except Exception:  # noqa: BLE001 - a Games database that can't be read leaves the list empty
            games = []
        self._rc_games_cache = (time.time(), games)
        return games

    def _rc_card_poster(self, game, title: str) -> QPixmap:
        """The Game card's cover: the library game's own picture when it has one, else a poster made from the title's letters."""
        key = game.id if game is not None else "t:" + title
        pix = self._rc_card_art.get(key)
        if pix is None:
            dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
            path = None
            if game is not None:
                try:
                    path = library_games.cover_path(game)
                except Exception:  # noqa: BLE001 - a picture that can't be found is a poster made from the letters
                    path = None
            shown = cover_pixmap(path, POSTER_CARD.width(), POSTER_CARD.height(), dpr)
            shown = poster_fill(shown, POSTER_CARD.width(), POSTER_CARD.height()) if shown is not None else None  # the same shape as the grid's
            pix = rounded_pixmap(shown if shown is not None else placeholder_pixmap(title, POSTER_CARD.width(), POSTER_CARD.height(), dpr), 10)
            self._rc_card_art[key] = pix
        return pix

    def _rc_paint_card(self, r: rc.Recomp, inst, own, held: list, addon_game, addons: list, addon_notes: list, animate: bool = False) -> None:
        """Fill in the Game card from what the library check found, what is downloading or copying, and what is in the project's folder."""
        show = self._rc_needs_game(r)  # (an engine remake builds the game from scratch: no card)
        motion.set_visible(self.rcd_card, show, axis="height", animate=animate)
        if not show:
            return
        gid = own.game_id if own is not None and own.game_id else ""
        downloading = bool(own is not None and own.remote and gid and gid in self._gm_installs)
        ph = cc.phase(own, downloading)
        game = self.gm_store.get(gid) if gid else None
        wants = needs.for_recomp(r)
        want = wants.games[0] if wants is not None and wants.games else None
        title = (game.name if game is not None else Path(own.path).stem if own is not None and own.path else "") or (want.title if want else r.game)
        v = CardView(phase=ph, title=title, status=cc.status_text(ph, own), poster=self._rc_card_poster(game, title))
        v.chips, v.chips_tip = cc.need_chips(want), cc.need_tip(want)
        v.matched = bool(gid) and recompmatch.confirmed(self.rc_store).get(r.id) == gid
        v.auto = bool(own is not None and getattr(own, "auto", False)) and not v.matched
        v.can_confirm = cc.can_confirm(own)
        v.marked = bool(own is not None and own.confirmed and own.status != "verified" and not v.matched and recompmatch.marks(self.rc_store).get(r.id) is not None)
        if v.auto and game is not None and game.installed and library_games.cover_path(game) is None:
            self._gm_ensure_art(game)  # matched by itself: find its cover too (the card redraws when it arrives)
        if own is not None and own.path:
            v.place = (own.source or "a source") if own.remote else str(Path(own.path).parent)
            v.place_tip = own.path
        copying = r.id in self._rc_copying
        if ph == cc.NONE:
            v.action, v.action_text, v.action_icon = "match", "Match game", "search"
            v.extras.append(("muted", "Not found in your library yet." if self._rc_owned or self._rc_checked else "Your library hasn't been checked yet."))
        elif ph == cc.REMOTE:
            v.action, v.action_text, v.action_icon = "download", "Download", "download"
        elif ph == cc.DOWNLOADING:
            v.action, v.action_text = "cancel", "Cancel"
            v.progress = float(self._gm_installs.get(gid, 0.0))
            v.progress_text = f"Downloading... {int(v.progress * 100)}%"
        else:
            v.can_show = True
            target = self._rc_copy_target(r, inst, own)
            if copying:
                frac, text = self._rc_copy_frac.get(r.id, (-1.0, ""))
                v.action, v.action_text = "cancel_copy", "Cancel"
                v.progress, v.progress_text = frac, text
            elif target:
                kind = target[2]
                v.action, v.action_text, v.action_icon = "copy", "Make copy" if kind == "same" else f"Make copy as {kind.upper()}", "copy"
            elif inst is None:
                v.extras.append(("muted", "Install the project to put the game where it looks for it."))
        if held:
            names = ", ".join(Path(n).name for n, _s in held[:2]) + (f" +{len(held) - 2}" if len(held) > 2 else "")
            v.extras.append(("ok", f"Already in its folder: {names}"))
        for kind, text in addon_notes:
            v.extras.insert(0, (kind, text))
        if addons and not copying:
            kinds = {a.kind for a in addons}
            v.addons_text = "Update / DLC" if len(kinds) > 1 else "DLC" if kinds == {recompaddons.DLC} else "Update"
        self._rc_fill_addon_menu(inst, held, addon_game, addons)
        self.rcd_card.paint(v, animate)

    def _rc_card_action(self, key: str) -> None:
        own = self._rc_owned.get(self._rc_current)
        if key == "match":
            self._rc_open_match()
        elif key == "download":
            self._rc_get_game()
        elif key == "cancel" and own is not None and own.game_id:
            self._gm_cancel_install(own.game_id)
            self.rcd_msg.setText("Cancelling the download...")
        elif key in ("copy", "cancel_copy"):
            self._rc_make_copy()

    # ---- telling Distill which game it is ---------------------------------------------------------------------
    def _rc_after_match(self) -> None:
        self._rc_check_library(quiet=True)
        self._rc_refresh_detail()

    def _rc_pick_game(self, gid: str) -> None:
        rid = self._rc_current
        recompmatch.confirm(self.rc_store, rid, gid)
        games = self._rc_library_games()
        if any(g.id == gid for g in games):
            # the pick overrides whatever the check found for this one project, so only it is updated: no re-check of the whole catalog
            self._rc_owned = recompmatch.apply_confirmed(self._rc_owned, {rid: gid}, games, game_sources.label)
            self._rc_owned_changed(rid)
        else:
            self._rc_after_match()

    def _rc_owned_changed(self, rid: str) -> None:
        """One project's match changed: save it and redraw that poster and the detail, not the whole grid."""
        owned = dict(self._rc_owned)
        threading.Thread(target=self.rc_store.set_owned, args=(owned,), daemon=True).start()  # (a disk write: off the UI thread)
        self._rc_card_art.clear()
        self._rc_refresh_item(rid)
        self._rc_refresh_detail()

    def _rc_toggle_confirmed(self, rid: str) -> None:
        """"Mark as correct\": the player knows the game on this PC is the right one, so the chip turns green. Pressed again it takes that back."""
        own = self._rc_owned.get(rid)
        if own is None or own.remote:
            return
        if recompmatch.marks(self.rc_store).get(rid) is not None:
            recompmatch.unmark_ok(self.rc_store, rid)
            self._rc_owned[rid] = dataclasses.replace(own, confirmed=False)
        elif cc.can_confirm(own):
            recompmatch.mark_ok(self.rc_store, rid, own.path)
            self._rc_owned[rid] = dataclasses.replace(own, confirmed=True)
        else:
            return
        self._rc_owned_changed(rid)

    def _rc_forget_match(self) -> None:
        rid = self._rc_current
        recompmatch.forget(self.rc_store, rid)
        r = self._rc_by_id.get(rid)
        if r is None:
            self._rc_after_match()
            return
        entries = [e for e in self._rc_library_entries() if getattr(e, "path", "")]
        games = self._rc_library_games()
        picks = recompmatch.confirmed(self.rc_store)

        def work() -> None:  # only this project is matched again, on a worker
            try:
                found = rc.merge_matches(rc.match_library([r], entries) if entries else {}, rc.match_games([r], games, None, lambda t: None, game_sources.label))
                found = recompmatch.apply_confirmed(found, {rid: picks[rid]} if rid in picks else {}, games, game_sources.label)
                auto = recompmatch.auto_picks([r], games, found, picks, lambda x: recompmatch.dismissed(self.rc_store, x))
                found = recompmatch.apply_auto(found, auto, games, game_sources.label)
            except Exception:  # noqa: BLE001 - fall back to the full check
                self.ui_q.put(("recomp_one", rid, None, True))
                return
            self.ui_q.put(("recomp_one", rid, found.get(rid), False))
        threading.Thread(target=work, daemon=True).start()

    def _rc_open_match(self) -> None:
        """The Match game window: the games Distill thinks it is, a search box for the whole library, click one and press OK."""
        r = self._rc_by_id.get(self._rc_current)
        if r is None:
            return
        games = self._rc_library_games()
        no = recompmatch.dismissed(self.rc_store, r.id)
        picked = recompmatch.confirmed(self.rc_store).get(r.id, "")
        guesses = recompmatch.suggest(r, games, no, limit=4)
        own = self._rc_owned.get(r.id)  # what the check found by itself is the first guess
        if own is not None and own.game_id and own.game_id not in no and all(g.id != own.game_id for g in guesses):
            if cur := next((g for g in games if g.id == own.game_id), None):
                guesses.insert(0, cur)
        dlg = MatchGameDialog(self, r.name, r, games, guesses, picked, bool(no), game_sources.label)
        dlg.exec()
        if dlg.cleared:
            self._rc_forget_match()
            return
        for gid in dlg.rejected:
            recompmatch.dismiss(self.rc_store, r.id, gid)
        if dlg.chosen:
            self._rc_pick_game(dlg.chosen)
        elif dlg.rejected:
            self._rc_refresh_detail()

    # ---- what the installed project says and holds --------------------------------------------------------------
    def _rc_inspect(self, r: rc.Recomp, inst) -> tuple[list, list, list]:
        """(READMEs, the sentences in the first that are about the game's files, game files already in its folder) for an installed project.
        Never waits for the disk: it gives what was found last time (nothing at first) and, when that is over a minute old, starts looking
        again on a worker thread; the page is redrawn when that is done (a big folder or a slow drive must not freeze the page)."""
        if inst is None:
            return [], [], []
        old = self._rc_inspected.get(r.id)
        if old is None or time.time() - old[0] >= 60:
            self._rc_scan_disk(r, inst)
        return (old[1], old[2], old[3]) if old else ([], [], [])

    def _rc_scan_disk(self, r: rc.Recomp, inst) -> None:
        """Look through the project's folder (READMEs, game files) and, where it takes an update or DLC, for those next to the game and in the
        library. All on one worker thread: the answer arrives as a 'recomp_disk' event."""
        rid = r.id
        if rid in self._rc_disk_busy:
            return
        self._rc_disk_busy.add(rid)
        own = self._rc_owned.get(rid)
        wants = needs.for_recomp(r)
        game = wants.games[0] if wants is not None and wants.games else None
        takes = bool(game is not None and (game.update in ("merge", "beside") or game.dlc))
        file = own.path if own is not None and not own.remote and own.path else ""
        library = [g.path for g in self._rc_library_games() if not g.remote and rc._same_system(g.system, r.system)] if takes else []  # (read here: the database is this thread's)
        folder, q = inst.folder, self.ui_q

        def work() -> None:
            try:
                readmes = recompstate.find_readmes(folder)
                said = recompstate.game_lines(recompstate.read_text(readmes[0])) if readmes else []
                held = recompstate.in_folder(folder)
                found = []
                if takes and held:
                    found = recompaddons.find(file or None, [game.title, *game.alt, Path(file).stem if file else ""], game.title_ids or game.serials, library)
            except Exception:  # noqa: BLE001 - a folder that can't be read is an empty answer, not a frozen page
                readmes, said, held, found = [], [], [], []
            q.put(("recomp_disk", rid, readmes, said, held, file, found))
        threading.Thread(target=work, daemon=True).start()

    def _rc_disk_done(self, ev: tuple) -> None:
        _n, rid, readmes, said, held, file, found = ev
        self._rc_disk_busy.discard(rid)
        now = time.time()
        self._rc_inspected[rid] = (now, readmes, said, held)
        self._rc_addon_cache[rid] = (now, file, found)
        if rid == self._rc_current:
            self._rc_refresh_detail()

    def _rc_disk_stale(self) -> None:
        """What is on disk may be different now (the game was matched again, or a copy was made): look again the next time the page is drawn,
        though what was found before is still shown meanwhile."""
        self._rc_inspected = {k: (0.0, *v[1:]) for k, v in self._rc_inspected.items()}
        self._rc_addon_cache = {k: (0.0, *v[1:]) for k, v in self._rc_addon_cache.items()}

    def _rc_toggle_setup(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        inst = self.rc_store.installed(r.id) if r else None
        if r is None or inst is None:
            return
        sig = recompstate.signature(inst.version, needs.for_recomp(r))
        if recompstate.state(self.rc_store, r.id, sig) == "set":
            recompstate.unmark(self.rc_store, r.id)
        else:  # not marked, or marked and changed ("Still set up"): marked against what it is now
            recompstate.mark(self.rc_store, r.id, sig)
        self._rc_refresh_item(r.id)  # (its poster's badge)
        self._rc_refresh_detail()

    def _rc_read_readme(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        inst = self.rc_store.installed(r.id) if r else None
        readmes = self._rc_inspect(r, inst)[0] if r and inst else []
        if not readmes:
            return
        from PySide6.QtWidgets import QDialog, QPlainTextEdit, QVBoxLayout  # noqa: PLC0415
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{r.name}: {readmes[0].name}")
        dlg.resize(720, 560)
        box = QVBoxLayout(dlg)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(recompstate.read_text(readmes[0]) or "The file could not be read.")
        box.addWidget(view)
        dlg.exec()

    # ---- making a copy of the game for the project ------------------------------------------------------------
    def _rc_copy_target(self, r: rc.Recomp, inst, own) -> tuple[Path, needs.Game, str] | None:
        """(the folder the copy goes in, what the project asks for, the kind to make) when a copy can be made now, else None."""
        wants = needs.for_recomp(r)
        if wants is None or not wants.games or inst is None or own is None or own.remote or not own.path or not Path(own.path).exists():
            return None
        game = wants.games[0]
        folder = Path(inst.folder) / game.dest if game.dest else Path(inst.folder)
        if not folder.parent.exists() and not game.dest_new:
            return None
        return folder, game, recompcopy.wanted_kind(Path(own.path), game.kinds)

    def _rc_make_copy(self) -> None:
        r = self._rc_by_id.get(self._rc_current)
        if r is None:
            return
        if stop := self._rc_copying.get(r.id):  # a second press while it runs cancels it
            stop.set()
            return
        inst, own = self.rc_store.installed(r.id), self._rc_owned.get(r.id)
        target = self._rc_copy_target(r, inst, own)
        if target is None:
            return
        folder, _game, kind = target
        tools = self._resolved_tools() if hasattr(self, "_resolved_tools") else {}
        try:
            plan = recompcopy.plan(Path(own.path), kind, tools)
        except recompcopy.CopyError as exc:
            self.rcd_msg.setText(str(exc))
            return
        stop = threading.Event()
        self._rc_copying[r.id] = stop
        rid = r.id

        def work() -> None:
            try:
                made = recompcopy.run(plan, folder, stop, lambda f: self.ui_q.put(("recomp_copy", rid, plan.label, f, "", "")),
                                      lambda t: self.ui_q.put(("recomp_copy", rid, t, -1.0, "", "")))
                self.ui_q.put(("recomp_copy", rid, "", 1.0, "", str(made)))
            except recompcopy.CopyError as exc:
                self.ui_q.put(("recomp_copy", rid, "", 0.0, str(exc), ""))
            except OSError as exc:
                self.ui_q.put(("recomp_copy", rid, "", 0.0, f"The copy failed: {exc}", ""))

        threading.Thread(target=work, daemon=True).start()
        self.rcd_msg.setText(f"{plan.label}: {plan.src.name}...")
        self._rc_refresh_detail()

    def _rc_copy_event(self, ev: tuple) -> None:
        _n, rid, text, frac, error, made = ev
        if error or made:  # finished
            self._rc_copying.pop(rid, None)
            self._rc_copy_frac.pop(rid, None)
            self._rc_disk_stale()  # (what is in its folder has changed)
            done = self._rc_copy_done.pop(rid, "")
            if rid == self._rc_current:
                self.rcd_msg.setText(error or done or f"Copy made: {Path(made).name}. Your own file was not touched.")
                self._rc_refresh_detail()
            return
        if text or frac >= 0:
            self._rc_copy_frac[rid] = (frac, text or self._rc_copy_frac.get(rid, (0.0, ""))[1])
        if rid == self._rc_current:
            self.rcd_card.set_progress(frac, text or self._rc_copy_frac.get(rid, (0.0, ""))[1])

    # ---- updates and DLC, only where the project says it takes them ---------------------------------------------
    def _rc_addon_state(self, r: rc.Recomp, inst, own, held: list) -> tuple[needs.Game | None, list, list[tuple[str, str]]]:
        """(what the project asks for, the updates and DLC found that it takes, short notes for the Game card). Nothing is offered unless the
        project's list says it takes an update or DLC, and the game is already in its folder. What was found comes from the worker thread's
        last look (`_rc_scan_disk`); this only sorts it."""
        wants = needs.for_recomp(r)
        game = wants.games[0] if wants is not None and wants.games else None
        if game is None or inst is None or not held or not (game.update in ("merge", "beside") or game.dlc):
            return None, [], []
        old = self._rc_addon_cache.get(r.id)
        found = old[2] if old else []
        addons = [a for a in found if (a.kind == recompaddons.UPDATE and game.update) or (a.kind == recompaddons.DLC and game.dlc)]
        notes: list[tuple[str, str]] = []
        updates = [a for a in addons if a.kind == recompaddons.UPDATE]
        need = ", ".join(game.update_need)
        if old is None:  # not looked for yet: say nothing rather than "none found"
            return game, addons, notes
        if game.update and not updates:
            notes.append(("muted", f"{'Optional update' if game.update_optional else 'Update'}{f' {need}' if need else ''}: none found."))
        elif game.update and need and not any(recompaddons.meets(a, game.update_need) is not False for a in updates):
            notes.append(("warn", f"Updates found are older than {need}."))
        if game.dlc == "needed" and not any(a.kind == recompaddons.DLC for a in addons):
            notes.append(("warn", "DLC needed: none found."))
        return game, addons, notes

    def _rc_fill_addon_menu(self, inst, held: list, game: needs.Game | None, addons: list) -> None:
        """The menu behind the card's + Update / DLC button."""
        menu = self.rcd_addons_menu
        menu.clear()
        for a in addons:
            mode = game.update if a.kind == recompaddons.UPDATE and game else "beside"
            ok = recompaddons.meets(a, game.update_need) if game and a.kind == recompaddons.UPDATE else None
            tail = "  (older than needed)" if ok is False else "  ✓" if ok else ""
            dest = recompaddons.drop_folder(inst.folder, held, mode) if inst else None
            act = menu.addAction(a.label + tail, lambda _checked=False, a=a, mode=mode: self._rc_add_addon(a, mode))  # (a menu click may pass 'checked' first)
            act.setToolTip(f"{'Laid over the game in' if mode == 'merge' else 'Copied into'} {dest}. Your own file is never changed." if dest
                           else "The game has to be in the project's folder as extracted files first." if mode == "merge" else "")

    def _rc_add_addon(self, addon, mode: str) -> None:
        r = self._rc_by_id.get(self._rc_current)
        inst = self.rc_store.installed(r.id) if r else None
        if r is None or inst is None:
            return
        if r.id in self._rc_copying:
            self.rcd_msg.setText("Wait for the copy that is running, or cancel it first.")
            return
        held = self._rc_inspect(r, inst)[2]
        dest = recompaddons.drop_folder(inst.folder, held, mode)
        try:
            if dest is None:
                raise recompcopy.CopyError("Merging needs the game as a folder of extracted files in the project's folder. Make a copy of the game that way first."
                                           if mode == "merge" else "The game isn't in the project's folder yet. Make a copy first.")
            plan = recompaddons.plan(addon, mode, dest)
            clash = recompaddons.conflicts(plan)
        except recompcopy.CopyError as exc:
            self.rcd_msg.setText(str(exc))
            return
        overwrite = False
        if clash and mode == "merge":
            shown = "\n".join(clash[:6]) + (f"\n...and {len(clash) - 6} more" if len(clash) > 6 else "")
            if msgbox.question(self, "Replace files?", f"Merging {addon.name} replaces {len(clash)} file{'s' if len(clash) != 1 else ''} in {dest}:\n\n{shown}\n\n"
                               "They are in the project's own copy of the game; your original files are not touched. Replace them?") != QMessageBox.StandardButton.Yes:
                return
            overwrite = True
        elif clash:
            self.rcd_msg.setText(f"{clash[0]} is already in {dest}, so nothing was added.")
            return
        stop = threading.Event()
        self._rc_copying[r.id] = stop
        self._rc_copy_done[r.id] = f"{'Update' if addon.kind == recompaddons.UPDATE else 'DLC'} added: {addon.name}. Your own file was not touched."
        rid = r.id

        def work() -> None:
            try:
                made = recompaddons.run(plan, stop, lambda f: self.ui_q.put(("recomp_copy", rid, plan.label, f, "", "")), overwrite)
                self.ui_q.put(("recomp_copy", rid, "", 1.0, "", str(made)))
            except recompcopy.CopyError as exc:
                self.ui_q.put(("recomp_copy", rid, "", 0.0, str(exc), ""))
            except OSError as exc:
                self.ui_q.put(("recomp_copy", rid, "", 0.0, f"It could not be added: {exc}", ""))

        threading.Thread(target=work, daemon=True).start()
        self.rcd_msg.setText(f"{plan.label}: {addon.name}...")
        self._rc_refresh_detail()

    def _rc_get_game(self) -> None:
        """Download the game the open project needs from the source that lists it (the Games page's own install, which resumes and can be
        cancelled there). It is not started in an emulator, and when it is in the project's page says so."""
        own = self._rc_owned.get(self._rc_current)
        if own is None or not own.remote or not own.game_id or own.game_id in self._gm_installs:
            return
        g = self.gm_store.get(own.game_id)
        if g is None or not g.remote:
            self.rcd_msg.setText("That game isn't in your library any more. Check your library again.")
            return
        if g.installed:  # it arrived some other way since the check
            self._rc_game_installed(g.id, "")
            return
        self._gm_no_launch.add(g.id)
        self._gm_install(g.id)
        if g.id not in self._gm_installs:  # it could not start (the source is gone): the Games page has said why
            self._gm_no_launch.discard(g.id)
            return
        self.rcd_msg.setText(f"Downloading {g.name} from {game_sources.label(g.source)}...")
        self._rc_refresh_detail()

    def _rc_game_progress(self, gid: str) -> None:
        """A download that this page asked for moved on: only the card's bar moves (nothing else on the page is redrawn)."""
        if (own := self._rc_owned.get(self._rc_current)) and own.game_id == gid and gid in self._gm_installs:
            frac = float(self._gm_installs[gid])
            self.rcd_card.set_progress(frac, f"Downloading... {int(frac * 100)}%")

    def _rc_game_installed(self, gid: str, error: str) -> None:
        """A game this page asked the Games page to download is in (or the download failed). Projects that wanted it are checked again against
        the file that is there now, so a hashed match can become 'verified'."""
        self._gm_no_launch.discard(gid)
        fresh = self.gm_store.get(gid)
        if error or fresh is None or not fresh.installed:
            if self._rc_owned.get(self._rc_current) and self._rc_owned[self._rc_current].game_id == gid:
                self.rcd_msg.setText(error or "The download didn't finish.")
                self._rc_refresh_detail()
            return
        affected = [r for r in self._rc_catalog if (m := self._rc_owned.get(r.id)) and m.game_id == gid]
        owned = dict(self._rc_owned)

        def work() -> None:
            found = rc.match_games(affected, [fresh], None, lambda t: None, game_sources.label)
            for r in affected:  # the file is here now whatever the check says about it
                if r.id not in found:
                    found[r.id] = rc.RomMatch("likely", fresh.path, "", fresh.id)
            self.ui_q.put(("recomp_owned", {**owned, **found}, ""))
        threading.Thread(target=work, daemon=True).start()
        if affected and any(r.id == self._rc_current for r in affected):
            self.rcd_msg.setText(f"{fresh.name} is downloaded. You can install {self._rc_by_id[self._rc_current].name} now.")

    # ---- events from the worker threads ---------------------------------------------------------------------
    def _rc_event(self, ev: tuple) -> None:
        name = ev[0]
        if name == "recomp_catalog":
            if ev[1] is None:
                self.rc_status.setText(ev[2])
            else:
                self._rc_apply_catalog(ev[1])
            return
        if name == "recomp_scan":
            self._rc_on_scan(ev[1], ev[2], ev[3])
            return
        if name == "recomp_about":
            self._rc_about[ev[1]] = ev[2]
            if ev[1] == self._rc_current:
                self._rc_set_about(ev[2] or "The developers haven't written a description.")
            return
        if name == "recomp_copy":
            self._rc_copy_event(ev)
            return
        if name == "recomp_disk":
            self._rc_disk_done(ev)
            return
        if name == "recomp_game":
            self._rc_game[ev[1]] = ev[2]
            if ev[1] == self._rc_current:
                self._rc_set_game(ev[2])
            return
        if name == "recomp_banner":
            _n, key, path = ev
            self._rc_banner_busy.discard(key)
            if path and key == self._rc_banner_key and self._rc_current:  # only for the game whose page is open
                self._rc_set_banner(QPixmap(path), True)
            return
        if name == "recomp_art":
            self._rc_set_art(ev[1], ev[2])
        elif name == "recomp_latest":
            self._rc_latest[ev[1]] = ev[2]
            if isinstance(ev[2], tuple):
                rc.note_release(self.rc_store, ev[1], ev[2][0].tag)
            if ev[1] == self._rc_current:
                self._rc_refresh_detail()
            self._rc_refresh_item(ev[1])
        elif name == "recomp_prog":
            _n, rid, text, done, total = ev
            if rid == self._rc_current:
                self.rcd_msg.setText(text)
                self.rcd_bar.setRange(0, total if total else 0)
                self.rcd_bar.setValue(done if total else 0)
        elif name == "recomp_done":
            _n, rid, inst, error = ev
            self._rc_busy.pop(rid, None)
            if rid == self._rc_current:
                self.rcd_msg.setText(error or f"Installed {inst.version}. Press Play to start it.")
                self._rc_refresh_detail()
            self._rc_refresh_item(rid)
            if not error and rid not in {r.id for r in self._rc_catalog}:
                self._rc_fill()  # (it was folded behind another project: now it is installed it is a card of its own)
        elif name == "recomp_note":
            self.rc_status.setText(ev[1])
        elif name == "recomp_one":
            _n, rid, match, redo = ev
            if redo:
                self._rc_after_match()
                return
            if match is None:
                self._rc_owned.pop(rid, None)
            else:
                self._rc_owned[rid] = recompmatch.apply_marks({rid: match}, recompmatch.marks(self.rc_store))[rid]
            self._rc_owned_changed(rid)
        elif name == "recomp_owned":
            self.rc_check_btn.setEnabled(True)
            quiet = getattr(self, "_rc_check_quiet", False)
            if ev[1] is None:
                if ev[2]:
                    self.rc_status.setText(ev[2])
                return
            self._rc_owned = recompmatch.apply_marks(ev[1], recompmatch.marks(self.rc_store))  # (what the player marked as correct stays so)
            self._rc_games_cache = (0.0, [])  # (the library may have changed under the check)
            self._rc_card_art.clear()  # (a cover may have arrived)
            self._rc_disk_stale()
            self.rc_store.set_owned(self._rc_owned)
            self._rc_fill()
            self._rc_refresh_detail()
            if not ev[1] and not quiet:
                self.rc_status.setText("No game in your library matches a project in the catalog.")
            elif ev[1] and not quiet:
                ready = sum(1 for m in ev[1].values() if not m.remote)
                waiting = len(ev[1]) - ready
                self.rc_status.setText(f"Your library can run {ready} project{'s' if ready != 1 else ''}" + (f", and {waiting} more once you download the game from a source." if waiting else "."))
            self._rc_check_quiet = False

    def _rc_refresh_item(self, rid: str) -> None:
        r = self._rc_by_id.get(rid)
        if r is None:
            return
        for i in range(self.rc_list.count()):
            it = self.rc_list.item(i)
            if it.data(ID_ROLE) == rid:
                it.setData(STATE_ROLE, self._rc_state(r))
        self.rc_list.viewport().update()
