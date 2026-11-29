"""The Squid's shop: a panel that slides out from the right edge of the window, above the tank, and slides back. A drawer inside the main
window, not a dialog. Its rows come from tank.shop_items(), so a new upgrade is a new row in the catalog and nothing here."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QTimer, QVariantAnimation, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ...ui import motion
from . import catalog as C
from .tank import Tank

WIDTH = 310
MARGIN = 10

QSS = """
#squidShop { background-color: rgba(11, 34, 56, 240); border: 1px solid #2f7aa8; border-radius: 12px; }
#squidShop QLabel { color: #d6ecf8; background: transparent; }
#squidShop QLabel#muted { color: #8fb4cc; }
#squidShop QLabel#title { font-size: 15px; font-weight: bold; }
#squidShop QFrame#shopRow { background-color: rgba(255, 255, 255, 18); border-radius: 8px; }
#squidShop QPushButton { background-color: #1f6f9c; color: #ffffff; border: none; border-radius: 6px; padding: 5px 12px; }
#squidShop QPushButton:hover { background-color: #2a86b9; }
#squidShop QPushButton:disabled { background-color: #274157; color: #86a4b8; }
#squidShop QPushButton#close { background: transparent; color: #8fb4cc; padding: 0 6px; font-size: 16px; }
#squidShop QPushButton#close:hover { color: #ffffff; }
"""


class ShopPanel(QFrame):
    bought = Signal(str)  # the item's key, after a purchase went through
    closed = Signal()

    def __init__(self, tank: Tank, host: QWidget) -> None:
        super().__init__(host)
        self.tank = tank
        self.host = host
        self._open = False
        self._x = host.width() + MARGIN
        self._band_top = host.height()
        self.setObjectName("squidShop")
        self.setFixedWidth(WIDTH)
        self.setStyleSheet(QSS)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("The Squid's Shop")
        title.setObjectName("title")
        head.addWidget(title)
        head.addStretch(1)
        self.kelp_label = QLabel("0 kelp")
        head.addWidget(self.kelp_label)
        close = QPushButton("\u00d7")
        close.setObjectName("close")
        close.setToolTip("Close")
        close.clicked.connect(lambda: self.close_panel())
        head.addWidget(close)
        lay.addLayout(head)
        self._rows: dict[str, tuple[QLabel, QLabel, QLabel, QPushButton]] = {}
        for key in C.SHOP_ORDER:
            row = QFrame()
            row.setObjectName("shopRow")
            grid = QGridLayout(row)
            grid.setContentsMargins(10, 8, 10, 8)
            grid.setHorizontalSpacing(8)
            name, status, blurb = QLabel(), QLabel(), QLabel()
            status.setObjectName("muted")
            blurb.setObjectName("muted")
            blurb.setWordWrap(True)
            button = QPushButton()
            button.clicked.connect(lambda _=False, k=key: self._buy(k))
            grid.addWidget(name, 0, 0)
            grid.addWidget(status, 0, 1)
            grid.addWidget(blurb, 1, 0, 1, 2)
            grid.addWidget(button, 2, 0, 1, 2)
            lay.addWidget(row)
            self._rows[key] = (name, status, blurb, button)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self._anim = QVariantAnimation(self, duration=260)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_x)
        self._anim.finished.connect(self._after_slide)
        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.refresh)
        self.refresh()
        self.hide()

    @property
    def is_open(self) -> bool:
        return self._open

    # ---- contents ------------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        self.kelp_label.setText(f"{int(self.tank.kelp)} kelp")
        for item in self.tank.shop_items():
            name, status, blurb, button = self._rows[item.key]
            name.setText(item.name)
            status.setText(item.status)
            blurb.setText(item.blurb)
            if item.available:
                button.setText(f"{item.cost} kelp")
                button.setEnabled(self.tank.kelp + 1e-9 >= item.cost)
            else:
                button.setText(item.note)
                button.setEnabled(False)

    def _buy(self, key: str) -> None:
        ok, message = self.tank.buy(key)
        self.note.setText(message)
        self.refresh()
        if ok:
            self.bought.emit(key)

    # ---- sliding -------------------------------------------------------------------------------------------------
    def place(self, band_top: int) -> None:
        """Where the drawer sits: bottom edge on the top of the tank, whatever height the contents need."""
        self._band_top = band_top
        self.adjustSize()
        if not self._open and self._anim.state() != QVariantAnimation.State.Running:
            self._x = self.host.width() + MARGIN
        elif self._open and self._anim.state() != QVariantAnimation.State.Running:
            self._x = self._x_open()
        self.move(self._x, self._y())

    def _x_open(self) -> int:
        return self.host.width() - WIDTH - MARGIN

    def _y(self) -> int:
        return max(8, self._band_top - self.height() - 6)

    def _set_x(self, value) -> None:
        self._x = int(value)
        self.move(self._x, self._y())

    def _slide_to(self, goal: int) -> None:
        self._anim.stop()
        if not motion.on() or not self.isVisible():
            self._set_x(goal)
            self._after_slide()
            return
        self._anim.setStartValue(self._x)
        self._anim.setEndValue(goal)
        self._anim.start()

    def _after_slide(self) -> None:
        if not self._open:
            self.hide()
            self._timer.stop()

    def open_panel(self) -> None:
        if self._open:
            return
        self._open = True
        self.refresh()
        self.adjustSize()
        if not self.isVisible():
            self._x = self.host.width() + MARGIN
            self.move(self._x, self._y())
            self.show()
        self.raise_()
        self._timer.start()
        self._slide_to(self._x_open())

    def close_panel(self, instant: bool = False) -> None:
        if not self._open:
            return
        self._open = False
        self.closed.emit()
        if instant:
            self._anim.stop()
            self._set_x(self.host.width() + MARGIN)
            self._after_slide()
        else:
            self._slide_to(self.host.width() + MARGIN)

    def toggle(self) -> None:
        self.close_panel() if self._open else self.open_panel()
