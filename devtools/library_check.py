"""Measure the real Games view on a throwaway library after debounce, without network or disk scans."""
from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path

from render_check import stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--count", type=int, default=5000)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--captures", type=Path, help="Also capture the grid and table at the same scroll position")
    p.add_argument("--navigation-only", action="store_true", help="Long scroll and switch samples without refilling tables")
    args = p.parse_args()
    if args.navigation_only and args.captures:
        p.error("Capture the grid and table in a normal run")
    if args.count < 100:
        p.error("The selection and search fixture needs at least 100 rows")
    sys.path.insert(0, str(args.source.resolve()))
    from PySide6.QtCore import QSignalBlocker
    from PySide6.QtGui import QColor, QPixmap
    from PySide6.QtWidgets import QApplication, QScrollArea, QWidget
    from distill import games as gm
    from distill.ui.assets import load_fonts
    from distill.ui.games_page import GamesMixin, ZOOM_STEPS
    from distill.ui.theme import T
    from distill.ui.widgets import SizedStack

    class Harness(QWidget, GamesMixin):
        def _gm_check_missing(self, games):
            pass

    app = QApplication([])
    app.setStyle("Fusion")
    T.text_font, T.display_font, T.mono_font = load_fonts()
    T.dark = True
    app.setPalette(T.palette())
    app.setStyleSheet(T.qss())
    win = Harness()
    win._gm_init()
    win._gm_store = gm.GameStore(Path(":memory:"))
    with win.gm_store._db() as db:
        db.executemany("INSERT INTO games(id,path,title,system,added) VALUES(?,?,?,?,?)",
                       ((str(i), f"Fixture/{i}.bin", f"Game {i:05d}" + (" Match" if i < 11 else ""),
                         "Sega Saturn", 1000.) for i in range(args.count)))
    win.settings_scroll = QScrollArea()
    win.gm_rail_frame = QWidget()
    page = win._gm_page = win._gm_build_grid()
    stack = SizedStack()
    other = QWidget()
    stack.addWidget(page)
    stack.addWidget(other)
    stack.resize(1290, 1000)
    cover = QPixmap(240, 360)
    cover.fill(QColor("#365e82"))
    rows = win.gm_store.games()
    win._gm_art.update((g.id, cover) for g in rows)
    win._gm_fill()
    stack.show()
    app.processEvents()
    win.gm_list.setFixedSize(1290, 840)
    app.processEvents()
    gc.disable()
    out = dict(count=args.count, dpr=page.devicePixelRatioF(), platform=app.platformName(),
               viewport=[win.gm_list.viewport().width(), win.gm_list.viewport().height()])

    def measure(label, count, fn, paint=True):
        times = []
        for i in range(count + 4):
            t0 = time.perf_counter()
            fn(i)
            if paint:
                app.processEvents()
            if i >= 4:
                times.append((time.perf_counter() - t0) * 1000)
        out[label] = stats(times)
        if args.navigation_only:
            out[label + "_samples"] = times

    bar = win.gm_list.verticalScrollBar()
    measure("scroll_ms", 360 if args.navigation_only else 120, lambda i: bar.setValue(24 * i))
    assert bar.value() > 0
    bar.setValue(0)
    measure("zoom_ms", 40, lambda i: win._gm_zoom_changed(ZOOM_STEPS.index(115 if i % 2 == 0 else 100)))
    def switch(i):
        stack.setCurrentWidget(other if i % 2 == 0 else page)
        app.processEvents()
        stack._end_veil()

    measure("switch_ms", 320 if args.navigation_only else 80, switch, False)
    if args.navigation_only:
        stack.close()
        win.gm_store.close()
        args.out.write_text(json.dumps(out, indent=2), encoding="utf-8")
        return
    measure("read_ms", 24, lambda i: win.gm_store.games(), False)
    measure("group_ms", 24, lambda i: gm.group_versions(rows), False)
    measure("refill_ms", 24, lambda i: win._gm_fill(), False)
    app.processEvents()
    with QSignalBlocker(win.gm_search):
        def search(i):
            win.gm_search.setText("Match" if i % 2 else "Game 00020")
            win._gm_fill()
            ids = list(win._gm_shown_ids())
            assert set(ids) == ({str(j) for j in range(11)} if i % 2 else {"20"})

        measure("search_ms", 24, search)
        assert len(win._gm_shown_ids()) == 11
        win.gm_search.clear()
        measure("full_ms", 24, lambda i: win._gm_fill())
    if args.captures:
        args.captures.mkdir(exist_ok=True, parents=True)
        win._gm_selected, win._gm_missing = {"1", "4", "80"}, {"2"}
        win._gm_fill()
        app.processEvents()
        win.gm_list.grab().save(str(args.captures / "grid.png"))
    win._gm_view = "list"
    win._gm_show_view()
    win._gm_selected = {"1", "4", "80"}
    win._gm_missing = {"2"}
    measure("table_ms", 16, lambda i: win._gm_fill_table(rows), False)
    assert len(win._gm_shown_ids()) == args.count
    assert {win._gm_row_id(index.row()) for index in win.gm_table.selectionModel().selectedRows()} == win._gm_selected
    app.processEvents()
    measure("table_paint_ms", 12, lambda i: win._gm_fill_table(rows))
    if args.captures:
        win.gm_table.verticalScrollBar().setValue(0)
        app.processEvents()
        win.gm_table.grab().save(str(args.captures / "table.png"))
    stack.close()
    win.gm_store.close()
    args.out.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
