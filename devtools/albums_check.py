"""Refresh and reorder the saved-album shelf without touching any music files."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from render_check import stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    args = p.parse_args()
    sys.path.insert(0, str(args.source.resolve()))
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit
    from distill import soundtracks as st
    from distill.mediastore import LibraryEntry
    from distill.ui.albumview import AlbumGrid
    from distill.ui.assets import load_fonts
    from distill.ui.resonance import ResonanceMixin
    from distill.ui.theme import T

    app = QApplication([])
    T.text_font, T.display_font, T.mono_font = load_fonts()
    T.dark = True
    app.setStyle("Fusion")
    app.setStyleSheet(T.qss())
    entries = [LibraryEntry(i, st.LOCAL_SOURCE, str(i), f"Album {i}", "", "Saturn", 1997, "", 12, 100., 0., 0, False)
               for i in range(100)]

    class Shelf(ResonanceMixin):
        def library(self, *args, **kwargs):
            return entries

        def _lib_ask_sources(self, items):
            assert not items

        def __init__(self):
            self.lib_platform = QComboBox()
            self.lib_filter = QLineEdit()
            self.lib_sort = QComboBox()
            self.lib_empty = QLabel()
            self.media_store = self
            self.lib_grid = AlbumGrid()
            self.lib_grid.resize(1130, 700)

    shelf = Shelf()
    shelf._lib_refresh_albums(True)
    times = []
    for i in range(21):
        if i % 2:
            entries.reverse()
        t = time.perf_counter()
        shelf._lib_refresh_albums(True)
        times.append(1000 * (time.perf_counter() - t))
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert [tile._title for tile in shelf.lib_grid.tiles()] == [e.title for e in entries]
    entries[12].title = "Updated"
    entries.pop(20)
    shelf._lib_refresh_albums(True)
    assert [tile._title for tile in shelf.lib_grid.tiles()] == [e.title for e in entries]
    print(json.dumps(stats(times)))


if __name__ == "__main__":
    main()
