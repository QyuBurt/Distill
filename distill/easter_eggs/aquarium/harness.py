"""A standalone window to try the aquarium without the rest of Distill:   python -m distill.easter_eggs.aquarium.harness

It is a stand-in for the app (some tiles, a list and a few buttons to prove clicks go through the water; the squid hides under one of its squares), with the aquarium laid over it,
already unlocked, and a row of switches for looking at things: pixel or vector drawing, free currency, a new fish, calling the squid out, the shop. Its save goes
to the temp folder, never to the real one."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel, QListWidget, QMainWindow, QPushButton, QVBoxLayout, QWidget)

from . import catalog as C
from .controller import AquariumController

SAVE = Path(tempfile.gettempdir()) / "distill_aquarium_harness.json"


def build_host() -> tuple[QMainWindow, QLabel]:
    host = QMainWindow()
    host.setWindowTitle("Aquarium harness: the app underneath")
    host.resize(1240, 800)
    centre = QWidget()
    host.setCentralWidget(centre)
    outer = QVBoxLayout(centre)
    status = QLabel("Click a tile: if the water is in the way of nothing, it counts. (Shift + click does nothing here: it is already unlocked.)")
    outer.addWidget(status)
    grid = QGridLayout()
    clicks = {"n": 0}
    for i in range(16):
        b = QPushButton(f"Tile {i + 1}")
        b.setMinimumHeight(64)

        def hit(_=False, name=b.text()):
            clicks["n"] += 1
            status.setText(f"{name} clicked ({clicks['n']} clicks reached the app)")

        b.clicked.connect(hit)
        grid.addWidget(b, i // 4, i % 4)
    outer.addLayout(grid)
    outer.addWidget(QListWidget())
    return host, status


def main(argv: list[str] | None = None) -> int:
    app = QApplication.instance() or QApplication(argv or sys.argv)
    host, _status = build_host()
    host.show()
    ctl = AquariumController(host, SAVE)
    ctl.on_secret() if not ctl.unlocked else ctl.set_shown(True)

    bar = QHBoxLayout()
    holder = QWidget(host)
    holder.setLayout(bar)

    def add(text, fn):
        b = QPushButton(text)
        b.clicked.connect(lambda: fn())
        bar.addWidget(b)

    def style():
        C.RENDER_STYLE = "vector" if C.RENDER_STYLE == "pixel" else "pixel"
        ctl.overlay.show_toast(f"Drawing style: {C.RENDER_STYLE}", 2.5)

    def rich():
        ctl.tank.seaweed += 200
        ctl.tank.pearls += 200

    def another():
        f = ctl.tank.add_fish(ctl.tank.roll_species())
        if f is not None:
            f.growth = 1.0

    add("Pixel / vector", style)
    add("+200 each", rich)
    add("Another fish", another)
    add("Feed Mode", lambda: ctl.set_feed(not ctl.feed))
    add("Summon squid", lambda: ctl.tank.squid.peek_out(ctl.tank.w, ctl.tank.h, ctl.tank.nogo))
    add("Open / close shop", lambda: ctl.tank.toggle_shop())
    holder.adjustSize()
    holder.move(12, 12)
    holder.show()
    holder.raise_()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
