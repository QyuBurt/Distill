"""Two windows for after a Fetch media run: settle the games LaunchBox could not be sure of, and look over the pictures that arrived."""
from __future__ import annotations

import threading

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout

from .. import gamemedia as mm
from .. import lbdump
from .. import games as gm
from .. import lbmatch as lbm
from .. import mediareplace
from .. import recomps as rc
from . import icons
from .frameless import FramelessDialog, hairline
from .theme import T
from .widgets import accent_button, hint, symbolize

USER = Qt.ItemDataRole.UserRole


def _button(row: QHBoxLayout, icon: str, tip: str, slot, accent: bool = False) -> QPushButton:
    b = symbolize(accent_button(tip) if accent else QPushButton(tip), icon, tip, width=48 if accent else 44)
    b.setAutoDefault(False)
    b.clicked.connect(lambda _c=False: slot())
    row.addWidget(b)
    return b


def _shell(dlg: FramelessDialog, title: str, note: str) -> tuple[QVBoxLayout, QHBoxLayout, QLabel]:
    """The same frame as the Fetch media wizard: heading and explanation, the body, a hairline, then a footer with a status line."""
    head = QVBoxLayout()
    head.setContentsMargins(24, 18, 24, 6)
    head.setSpacing(4)
    heading = QLabel(title)
    T.bind_css(heading, lambda: f"color: {T.title.name()}; font-size: 17px; font-weight: 700; background: transparent;")
    head.addWidget(heading)
    words = hint(note, live=True)
    words.setWordWrap(True)
    head.addWidget(words)
    body = QVBoxLayout()
    body.setContentsMargins(24, 8, 24, 12)
    foot = QHBoxLayout()
    foot.setContentsMargins(24, 14, 24, 20)
    foot.setSpacing(10)
    status = hint("", live=True)
    foot.addWidget(status, 1)
    dlg.content.addLayout(head)
    dlg.content.addLayout(body, 1)
    dlg.content.addWidget(hairline())
    dlg.content.addLayout(foot)
    return body, foot, status


def _cards(view: QListWidget) -> QListWidget:
    """Rows or tiles drawn as the app's cards, with the accent edge on the chosen one."""
    view.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    T.bind_css(view, lambda: (
        "QListWidget { background: transparent; border: none; outline: 0; }"
        f"QListWidget::item {{ background: {T.card.name()}; color: {T.title.name()}; border: 1px solid {T.card_border.name()};"
        " border-radius: 12px; padding: 9px 12px; margin: 0 6px 8px 0; }"
        f"QListWidget::item:hover {{ border-color: {T.fg3.name()}; }}"
        f"QListWidget::item:selected {{ background: {T.card.name()}; color: {T.title.name()}; border-color: {QColor(T.accent_text).name()}; }}"))
    return view


def _icon_list(size: QSize) -> QListWidget:
    out = QListWidget()
    out.setViewMode(QListView.ViewMode.IconMode)
    out.setResizeMode(QListView.ResizeMode.Adjust)
    out.setMovement(QListView.Movement.Static)
    out.setIconSize(size)
    out.setWordWrap(True)
    out.setSpacing(2)
    return _cards(out)


class MatchReview(FramelessDialog):
    """The games marked 'review' on the left, the LaunchBox entries that could be each on the right."""
    _found = Signal(str, object)
    _art = Signal(str, str, object)  # (game, entry, box art)

    def __init__(self, parent, store, sgdb_key: str):
        super().__init__(parent, "Review uncertain matches", "search", (820, 560), (640, 420))
        self.store, self.sgdb_key, self.changed = store, sgdb_key, False
        self.games = {g.id: g for g in store.games() if g.lb_match == lbm.REVIEW}
        body, foot, self.note = _shell(self, "Which game is this?", "Several LaunchBox entries could fit. Pick the right one and its pictures are fetched again.")
        self.left, self.right = _cards(QListWidget()), _cards(QListWidget())
        self.right.setWordWrap(True)
        self.right.setIconSize(QSize(56, 78))
        for g in sorted(self.games.values(), key=lambda g: g.name.casefold()):
            item = QListWidgetItem(f"{g.name}\n{g.system}")
            item.setData(USER, g.id)
            self.left.addItem(item)
        row = QHBoxLayout()
        row.addWidget(self.left, 2)
        row.addWidget(self.right, 3)
        row.setSpacing(12)
        body.addLayout(row)
        _button(foot, "skip-forward", "None of these (stop asking)", self._none)
        _button(foot, "check", "Use this entry", self._use, accent=True)
        self._found.connect(self._show)
        self._art.connect(self._show_art)
        self.left.currentItemChanged.connect(lambda *_: self._load())
        self.right.itemDoubleClicked.connect(lambda _i: self._use())
        self.left.setCurrentRow(0)

    def _game(self):
        item = self.left.currentItem()
        return self.games.get(item.data(USER)) if item else None

    def _load(self) -> None:
        self.right.clear()
        g = self._game()
        if g is None:
            self.note.setText("Nothing left to review.")
            return
        self.note.setText("Looking up the possible entries...")

        def work(gid=g.id, name=g.name, system="" if g.system == gm.UNKNOWN else g.system) -> None:
            out = []
            try:
                ids, slugs = lbm._search_any(name, system)
                out = [m for i in ids[:8] if (m := lbm._read_any(i, slugs.get(i, ""))) is not None]
            except Exception:  # noqa: BLE001 - offline: the list stays empty and says so
                pass
            try:
                self._found.emit(gid, out)
                for m in out:  # (the words are up at once; the box art follows)
                    try:
                        urls = lbdump.covers(m.lb_id) or rc._lb_posters_for([m.lb_id])
                        if urls and (data := rc._image(urls[0])):
                            self._art.emit(gid, m.lb_id, data)
                    except Exception:  # noqa: BLE001 - an entry without art keeps the placeholder
                        continue
            except RuntimeError:  # closed meanwhile
                pass

        threading.Thread(target=work, daemon=True).start()

    def _show(self, gid: str, matches) -> None:
        g = self._game()
        if g is None or g.id != gid:
            return
        self.right.clear()
        for m in matches:
            facts = "  -  ".join(x for x in (m.system, m.year, m.developer) if x)
            overview = (m.overview or "")[:220]
            item = QListWidgetItem(f"{m.title}\n{facts}\n{overview}")
            item.setData(USER, m)
            item.setIcon(QIcon(icons.pixmap("image", T.fg3, 40)))
            self.right.addItem(item)
        self.note.setText("" if matches else "No entries could be read. Check the connection and try again.")

    def _show_art(self, gid: str, lb_id: str, data) -> None:
        g, pix = self._game(), QPixmap()
        if g is None or g.id != gid or not pix.loadFromData(data):
            return
        for i in range(self.right.count()):
            if self.right.item(i).data(USER).lb_id == lb_id:
                self.right.item(i).setIcon(QIcon(pix))

    def _use(self) -> None:
        g, pick = self._game(), self.right.currentItem()
        if g is None or pick is None:
            return
        lbm.confirm(g, self.store, pick.data(USER))
        self._refetch(g)
        self._drop()

    def _none(self) -> None:
        if (g := self._game()) is not None:
            self.store.set_match(g.id, "", lbm.CONFIRMED)
            self._drop()

    def _drop(self) -> None:
        self.changed = True
        self.left.takeItem(self.left.currentRow())
        self._load()

    def _refetch(self, game) -> None:
        """Pictures taken on a guess are fetched again from the entry just picked (the old ones stay if it has none)."""
        owner = getattr(self.parent(), "parent", lambda: None)()
        key = getattr(owner, "_gm_group_of", {}).get(game.id, game.id)
        platform, sgdb = gm.shim(game).system, self.sgdb_key

        def work() -> None:
            def cover() -> bool:
                return gm.fetch_cover(game, sgdb, True) is not None

            jobs = [("cover", cover),
                    ("back", lambda: mm.fetch_backdrop(key, game.name, platform, sgdb, retry=True) is not None),
                    ("shots", lambda: bool(mm.fetch_screenshots(key, game.name, platform, retry=True)))]
            jobs.append(("logo", lambda: mm.fetch_logo(key, game.name, platform, sgdb, retry=True) is not None))
            if media := mm.media_kind(game.system):
                jobs.append(("disc", lambda: mm.fetch_media_art(key, media, game.name, platform, retry=True) is not None))
            for kind, fetch in jobs:
                try:
                    mediareplace.replacing(key, game.system, kind, game.id, fetch)
                except Exception:  # noqa: BLE001 - one picture failing leaves the rest
                    continue

        threading.Thread(target=work, daemon=True).start()


def _files(job, kind: str) -> list:
    if kind == "cover":
        p = rc.cached_cover(rc_shim(job))
        return [p] if p else []
    if kind == "shots":
        return [p for p in mm.cached_screenshots(job.key) if not mm._is_custom_shot(p)]
    stem = mm.media_kind(job.system) if kind == "disc" else kind
    path = mm._dir() / f"{stem}_{job.key}.{mm.ART_EXT[stem]}"
    return [path] if path.is_file() else []


def rc_shim(job):
    return gm.GameShim(job.gid, job.name, job.platform)


class ResultsGallery(FramelessDialog):
    """What a run found, as thumbnails. A wrong one can be swapped for another (or removed)."""

    def __init__(self, parent, items, sgdb_key: str):
        super().__init__(parent, "What arrived", "grid", (860, 620), (640, 420))
        self.sgdb_key = sgdb_key
        body, foot, self.note = _shell(self, "What arrived", "Double-click a wrong picture to pick another.")
        self.list = _icon_list(QSize(150, 150))
        body.addWidget(self.list)
        _button(foot, "refresh", "Pick another", self._pick)
        self.list.itemDoubleClicked.connect(lambda _i: self._pick())
        self._pending = list(items)
        self.note.setText(f"{len(self._pending):,} found")
        self.list.verticalScrollBar().valueChanged.connect(lambda v: self._more() if v >= self.list.verticalScrollBar().maximum() - 40 else None)
        self._more()

    def _more(self, count: int = 60) -> None:  # (a big run is read a screenful or two at a time)
        batch, self._pending = self._pending[:count], self._pending[count:]
        for job, kind in batch:
            item = QListWidgetItem(f"{job.name}\n{job.label(kind)}")
            item.setData(USER, (job, kind))
            self._paint(item)
            self.list.addItem(item)

    def _paint(self, item) -> None:
        files = _files(*item.data(USER))
        pix = QPixmap(str(files[0])) if files else QPixmap()
        item.setIcon(QIcon(pix.scaled(150, 150, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                     if not pix.isNull() else QIcon())

    def _pick(self) -> None:
        if (item := self.list.currentItem()) is not None:
            PickAnother(self, *item.data(USER), self.sgdb_key).exec()
            self._paint(item)


class PickAnother(FramelessDialog):
    """Other pictures for one game. For screenshots: the ones fetched, to take the wrong ones out."""
    _got = Signal(object)

    def __init__(self, parent, job, kind: str, sgdb_key: str):
        super().__init__(parent, job.name, "image", (760, 560), (560, 420))
        self.job, self.kind, self.sgdb_key, self._alive = job, kind, sgdb_key, True
        shots = kind == "shots"
        body, foot, self.note = _shell(self, "Screenshots" if shots else "Pick another",
                                       "Select a screenshot that does not belong and remove it." if shots else "Double-click the picture you want.")
        self.list = _icon_list(QSize(200, 200))
        body.addWidget(self.list)
        if kind == "shots":
            _button(foot, "close", "Remove this screenshot", self._remove_shot)
        else:
            _button(foot, "check", "Use this picture", self._use, accent=True)
            self.list.itemDoubleClicked.connect(lambda _i: self._use())
        self._got.connect(self._add)
        if kind == "shots":
            for path in _files(job, kind):
                item = QListWidgetItem(QIcon(str(path)), "")
                item.setData(USER, path)
                self.list.addItem(item)
        else:
            self.note.setText("Looking...")
            threading.Thread(target=self._search, daemon=True).start()

    def _search(self) -> None:
        job = self.job
        try:
            if self.kind == "cover":
                urls = gm.launchbox_cover_urls(job.name, job.platform)[:8] + gm.fallback_cover_urls(job.name, job.system, 8)
            else:
                art = mm.media_kind(job.system) if self.kind == "disc" else self.kind
                urls = [u for u, _s in mm.art_candidates(art, job.name, job.platform, self.sgdb_key)]
        except Exception:  # noqa: BLE001
            urls = []
        for url in urls[:16]:
            if not self._alive:
                return
            try:
                data = mm.fetch_image(url)
                self._got.emit(data)
            except mm.MediaError:
                continue
            except RuntimeError:
                return
        try:
            self._got.emit(None)
        except RuntimeError:
            pass

    def _add(self, data) -> None:
        if data is None:
            self.note.setText("" if self.list.count() else "Nothing else found.")
            return
        pix = QPixmap()
        if pix.loadFromData(data):
            item = QListWidgetItem(QIcon(pix), "")
            item.setData(USER, data)
            self.list.addItem(item)

    def _use(self) -> None:
        if (item := self.list.currentItem()) is None:
            return
        try:
            if self.kind == "cover":
                rc.set_cover(self.job.gid, item.data(USER))
            else:
                art = mm.media_kind(self.job.system) if self.kind == "disc" else self.kind
                mm.set_art(self.job.key, art, item.data(USER))
        except (mm.MediaError, rc.RecompError) as exc:
            self.note.setText(str(exc))
            return
        self.accept()

    def _remove_shot(self) -> None:
        if (item := self.list.currentItem()) is not None:
            mm.remove_screenshot(self.job.key, item.data(USER))
            self.list.takeItem(self.list.row(item))

    def done(self, result: int) -> None:
        self._alive = False
        super().done(result)
