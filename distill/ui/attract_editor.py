"""Arrange attract mode by dragging: move and resize the boxes, tick what shows, drag the list to set the order."""
from __future__ import annotations

import copy
import random

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .. import attract as at
from .. import attractlayout as al
from .. import games as gm
from . import icons
from .settings_rows import icon_button


def pick_example(provider):
    """(facts, system) of a random game with all the art the pages use (cover, picture, logo, disc or cartridge), else the fullest."""
    games, best = list(provider.store.games()), (None, "", -1)
    for g in random.sample(games, min(len(games), 400)):
        f = provider.facts(g.id)
        if f is None:
            continue
        score = sum(map(bool, (f.cover, f.backdrop or f.shots, f.logo, f.media)))
        if score > best[2]:
            best = (f, g.system, score)
        if score == 4:
            break
    return best[0], best[1]


class _Canvas(QWidget):
    def __init__(self, editor):
        super().__init__()
        self.editor, self.drag = editor, None
        self.setMinimumSize(960, 540)

    def screen_rect(self) -> QRectF:
        w = min(self.width(), self.height() * 16 / 9)
        return QRectF((self.width() - w) / 2, (self.height() - w * 9 / 16) / 2, w, w * 9 / 16)

    def box(self, key) -> QRectF:
        s, (x, y, w, h) = self.screen_rect(), self.editor.item(key)["rect"]
        return QRectF(s.x() + x * s.width(), s.y() + y * s.height(), w * s.width(), h * s.height())

    def paintEvent(self, _e):
        ed, p = self.editor, QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.screen_rect(), QColor(35, 30, 45))
        for key, (name, _n) in al.ELEMENTS[ed.kind].items():
            if not ed.item(key)["on"]:
                continue
            r, pm = self.box(key), ed.art.get(key)
            if pm is not None and not pm.isNull():
                mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if key == "panel" else Qt.AspectRatioMode.KeepAspectRatio
                fit = pm.scaled(r.size().toSize(), mode, Qt.TransformationMode.SmoothTransformation)
                p.save()
                p.setClipRect(r)
                p.drawPixmap(QPointF(r.center().x() - fit.width() / 2, r.center().y() - fit.height() / 2), fit)
                p.restore()
            p.setPen(QPen(QColor("#5bc0de" if key == ed.sel else "#8a8a99"), 2 if key == ed.sel else 1,
                          Qt.PenStyle.SolidLine if key == ed.sel else Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, 6, 6)
            p.setPen(QColor("white"))
            words = ed.words.get(key) if pm is None else ""
            p.drawText(r.adjusted(6, 4, -6, -4), int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), words or ("" if pm else name))
            if key == ed.sel:
                p.fillRect(QRectF(r.right() - 8, r.bottom() - 8, 10, 10), QColor("#5bc0de"))

    def mousePressEvent(self, e):
        ed, at_ = self.editor, e.position()
        keys = [ed.sel] + list(reversed(list(al.ELEMENTS[ed.kind])))  # the selected one first, the trailer last
        for key in keys:
            if key in al.ELEMENTS[ed.kind] and ed.item(key)["on"] and self.box(key).adjusted(0, 0, 4, 4).contains(at_):
                r = self.box(key)
                resize = at_.x() > r.right() - 14 and at_.y() > r.bottom() - 14
                ed.remember()
                ed.select(key)
                self.drag = (at_, list(ed.item(key)["rect"]), resize)
                return

    def mouseMoveEvent(self, e):
        if not self.drag:
            return
        start, (x, y, w, h), resize = self.drag
        s = self.screen_rect()
        dx, dy = (e.position().x() - start.x()) / s.width(), (e.position().y() - start.y()) / s.height()
        snap = lambda v, n: round(v * n) / n  # noqa: E731
        if resize:
            w, h = max(0.04, min(1 - x, snap(w + dx, 160))), max(0.03, min(1 - y, snap(h + dy, 90)))
        else:
            x, y = max(0.0, min(1 - w, snap(x + dx, 160))), max(0.0, min(1 - h, snap(y + dy, 90)))
        self.editor.item(self.editor.sel)["rect"] = [x, y, w, h]
        self.update()

    def mouseReleaseEvent(self, _e):
        self.drag = None


class AttractEditor(QDialog):
    def __init__(self, parent, provider, preview=None):
        super().__init__(parent)
        self.setWindowTitle("Attract mode layout")
        self.provider, self.preview = provider, preview
        self.data, self.past, self.kind, self.sel = al.load(), [], "game", "title"
        self.art, self.words, self.facts, self.system = {}, {}, None, ""
        root, bar, body = QVBoxLayout(self), QHBoxLayout(), QHBoxLayout()
        for name, tip, go in (("gamepad", "Arrange game page", lambda: self.show_kind("game")),
                              ("cube", "Arrange platform page", lambda: self.show_kind("platform")),
                              ("shuffle", "Another example game", self.shuffle), ("undo", "Undo", self.undo),
                              ("refresh", "Restore standard layout", self.reset),
                              ("save", "Save", self.save), ("play", "Save and preview", self.run_preview)):
            button = icon_button(name, tip)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, f=go: f())
            bar.addWidget(button)
        bar.addStretch(1)
        self.list = QListWidget()
        self.list.setFixedWidth(300)
        self.list.setSpacing(3)
        self.list.setStyleSheet("QListWidget { background: transparent; border: none; }"
                                "QListWidget::item { background: rgba(128, 132, 150, 28); border-radius: 10px; }"
                                "QListWidget::item:selected { background: rgba(91, 192, 222, 60); }")
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setToolTip("Drag to change load order. Trailer always loads first.")
        self.list.currentItemChanged.connect(lambda cur, _old: cur and self.select(cur.data(Qt.ItemDataRole.UserRole)))
        self.list.model().rowsMoved.connect(self.reordered)
        self.canvas = _Canvas(self)
        self.heading, self.note = QLabel(), QLabel()
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(self.heading)
        left.addWidget(self.list, 1)
        right.addWidget(self.canvas, 1)
        right.addWidget(self.note)
        body.addLayout(left)
        body.addLayout(right, 1)
        root.addLayout(bar)
        root.addLayout(body, 1)
        self.shuffle()

    def page(self) -> dict:
        page = self.data.setdefault(self.kind, {})
        page.setdefault("elements", {})
        return page

    def item(self, key) -> dict:
        """The element's saved box, or the standard one (not saved until it is changed)."""
        saved = self.page()["elements"].get(key)
        if saved is None:
            saved = {"rect": al.default_rects(self.kind)[key], "on": True}
            if self._touching:
                self.page()["elements"][key] = saved
        return saved

    _touching = False

    def remember(self):
        self.past.append(copy.deepcopy(self.data))
        del self.past[:-50]

    def select(self, key):
        self.sel, self._touching = key, True
        self.item(key)
        self._touching = False
        self.mark()
        self.canvas.update()

    def mark(self):
        """Show the selected element in the list and under the canvas."""
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.ItemDataRole.UserRole) == self.sel:
                self.list.setCurrentRow(i)
        self.list.blockSignals(False)
        name = al.ELEMENTS[self.kind].get(self.sel, ("none",))[0]
        self.note.setText(f"Drag box to move, corner to resize. Selected: {name}")

    def fill(self):
        order = self.page().get("order") or []
        keys = sorted(al.ELEMENTS[self.kind], key=lambda k: order.index(k) if k in order else al.ELEMENTS[self.kind][k][1])
        self.list.blockSignals(True)
        self.list.clear()
        self.heading.setText(f"Load order · {self.kind.title()} page")
        for n, key in enumerate(keys, 1):
            self.add_row(n, key)
        self.list.blockSignals(False)
        self.mark()
        self.canvas.update()

    def add_row(self, number: int, key: str):
        """One element: grip, place in the order, name, load earlier, show or hide."""
        name, on = al.ELEMENTS[self.kind][key][0], self.item(key)["on"]
        entry, row = QListWidgetItem(), QWidget()
        entry.setData(Qt.ItemDataRole.UserRole, key)
        entry.setData(Qt.ItemDataRole.AccessibleTextRole, name)
        if key == "panel":  # the trailer stays first
            entry.setFlags(entry.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        line = QHBoxLayout(row)
        line.setContentsMargins(8, 3, 6, 3)
        grip = QLabel()
        grip.setPixmap(icons.pixmap("grip", "#77798a", 14))
        place = QLabel(str(number))
        place.setStyleSheet("color: #5bc0de; font-weight: 600;")
        place.setFixedWidth(18)
        words = QLabel(name)
        words.setStyleSheet("" if on else "color: #77798a;")
        line.addWidget(grip)
        line.addWidget(place)
        line.addWidget(words, 1)
        up = icon_button("chevron-up", "Load earlier", width=30)
        up.setEnabled(key != "panel" and number > (2 if self.kind == "game" else 1))
        up.clicked.connect(lambda _=False, k=key: self.earlier(k))
        eye = icon_button("eye" if on else "eye-off", "Hide" if on else "Show", width=30)
        eye.clicked.connect(lambda _=False, k=key: self.toggle(k))
        for button in (up, eye):
            button.setAutoDefault(False)
            line.addWidget(button)
        entry.setSizeHint(row.sizeHint())
        self.list.addItem(entry)
        self.list.setItemWidget(entry, row)

    def keys(self) -> list:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]

    def toggle(self, key):
        self.remember()
        self.select(key)
        self.item(key)["on"] = not self.item(key)["on"]
        QTimer.singleShot(0, self.fill)  # after the click: filling the list replaces the button that was pressed

    def earlier(self, key):
        keys = self.keys()
        i = keys.index(key)
        keys[i - 1], keys[i] = keys[i], keys[i - 1]
        self.remember()
        self.page()["order"], self.sel = keys, key
        QTimer.singleShot(0, self.fill)

    def reordered(self, *_):
        self.remember()
        self.page()["order"] = sorted(self.keys(), key=lambda k: k != "panel")  # the trailer back to the top
        QTimer.singleShot(0, self.fill)  # rows are remade: a moved row loses its widgets

    def show_kind(self, kind):
        self.kind, self.sel = kind, "logo"
        self.load_art()
        self.fill()

    def shuffle(self):
        self.facts, self.system = pick_example(self.provider)
        self.load_art()
        self.fill()

    def load_art(self):
        from .games_widgets import platform_logo
        f, self.art, self.words = self.facts, {}, {}
        logo = platform_logo(self.system, True, 1.0) if self.system else None
        if logo is not None:
            self.art["logo"] = logo
        if f is None:
            return
        if self.kind == "game":
            for key, path in (("panel", f.backdrop or next(iter(f.shots), None)), ("cover", f.cover), ("title", f.logo)):
                if path:
                    self.art[key] = QPixmap(str(path))
            self.words = {"text": f.overview[:420], "card": f"{f.year}   {f.developer}", "title": f.title}
        else:
            hardware = at.hardware_image(gm.LB_PLATFORM_NAMES.get(self.system, ""), self.system)
            if hardware:
                self.art["cover"] = QPixmap(str(hardware))

    def undo(self):
        if self.past:
            self.data = self.past.pop()
            self.fill()

    def reset(self):
        self.remember()
        self.data.pop(self.kind, None)
        self.fill()

    def save(self):
        al.save({k: v for k, v in self.data.items() if v.get("elements") or v.get("order")})

    def run_preview(self):
        self.save()
        if self.preview:
            self.accept()
            self.preview()
