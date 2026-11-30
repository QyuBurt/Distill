"""Installed games from a source (RomM, ...): how much room they take on this computer and a way to take them off again (the card itself is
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
    """`games` are the installed games that came from a source; `root_of` gives the folder a game's source installs into (a game is only ever
    sized or deleted inside it); `what` is the source's name ('RomM'), or 'source' when there are several; `pixmap_of` gives a game's cover
    (or None); `on_removed` is told the ids of the games that were uninstalled, so the library can show them as not installed."""

    def __init__(self, parent: QWidget, games: list[gm.Game], root_of: Callable[[gm.Game], Path], what: str,
                 pixmap_of: Callable[[gm.Game], QPixmap | None], on_removed: Callable[[list[str]], None]) -> None:
        entries = []
        for g in games:
            fp = romm.footprint(g.path, max(1, g.remote_files), root_of(g))
            if fp is not None:
                entries.append(Entry(g.id, g.name, g.system, fp.size, g))

        def remove(e: Entry) -> int:
            g = e.payload
            try:
                return romm.uninstall(g.path, max(1, g.remote_files), root_of(g))
            except romm.RommError as exc:
                raise RemoveError(str(exc)) from exc

        shown = root_of(entries[0].payload) if entries else (root_of(games[0]) if games else Path.home())  # the folder the bar's drive comes from
        super().__init__(parent, f"Installed {what} games", entries, shown, lambda e: pixmap_of(e.payload), remove, on_removed,
                         noun=("game", "games"), groups="Platform", tip="Uninstall this game", empty=f"No {what} games are installed on this computer.",
                         warn="This deletes the game's files and frees {size}. The game stays in your library and can be installed again. "
                              "Save files are not touched.")
