"""Installed RomM games: how much room they take on this computer and a way to take them off again (the card itself is
`uninstall_dialog.UninstallDialog`, shared with the PC recomps page). Uninstalling deletes the game's files only: it stays in the library,
listed as not installed, ready to install again."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QWidget

from .. import games as gm
from .. import romm
from .uninstall_dialog import Entry, RemoveError, UninstallDialog


class InstalledRommDialog(UninstallDialog):
    """`games` are the installed RomM games; `root` is the folder RomM games are installed into; `pixmap_of` gives a game's cover (or None);
    `on_removed` is told the ids of the games that were uninstalled, so the library can show them as not installed."""

    def __init__(self, parent: QWidget, games: list[gm.Game], root: Path, pixmap_of: Callable[[gm.Game], QPixmap | None],
                 on_removed: Callable[[list[str]], None]) -> None:
        entries = []
        for g in games:
            fp = romm.footprint(g.path, max(1, g.remote_files), root)
            if fp is not None:
                entries.append(Entry(g.id, g.name, g.system, fp.size, g))

        def remove(e: Entry) -> int:
            g = e.payload
            try:
                return romm.uninstall(g.path, max(1, g.remote_files), root)
            except romm.RommError as exc:
                raise RemoveError(str(exc)) from exc

        super().__init__(parent, "Installed RomM games", entries, root, lambda e: pixmap_of(e.payload), remove, on_removed,
                         noun=("game", "games"), groups="Platform", tip="Uninstall this game", empty="No RomM games are installed on this computer.",
                         warn="This deletes the game's files and frees {size}. The game stays in your library and can be installed from RomM again. "
                              "Save files are not touched.")
