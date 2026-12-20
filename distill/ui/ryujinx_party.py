"""Ryubing's "Play together" card on the Emulators page: host a party, or join one from an invite.

The rules (invite code, the comparison of two players' files, the settings change) are in ldnparty.py. This is the window around
them: pick a game, read the files on a worker thread, show what differs, then set Ryubing up and start the game through the same
launcher as the Games page. The settings are put back when the game closes (and at the next start, if Distill was closed first).
"""
from __future__ import annotations

from .widgets import symbolize

import html
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout)

from .. import games as gm
from .. import ldn, ldnparty as lp
from ..models import fmt_size
from .emu_cards import section_header
from .frameless import FramelessDialog
from .theme import T
from .widgets import Card, accent_button, cancel_button, hint

PENDING_KEY = "ldn_party_pending"  # what a running party changed in Ryubing's settings (ldnparty.Pending as JSON)
STALE_INVITE_SECONDS = 24 * 3600


@dataclass(frozen=True)
class Choice:
    id: str
    title: str
    path: str


def _findings_html(findings: list[lp.Finding]) -> str:
    glyph = {"ok": ("\u2713", T.ok.name()), "info": ("\u00b7", T.fg3.name()), "warn": ("!", T.warn.name()), "bad": ("\u2715", T.bad.name())}
    rows = []
    for f in findings:
        mark, colour = glyph[f.level]
        rows.append(f'<p style="margin:3px 0"><b style="color:{colour}">{mark}</b>&nbsp; {html.escape(f.text)}</p>')
    return "".join(rows)


def _facts_html(m: lp.Manifest) -> str:
    rows = [f"<b>{html.escape(m.title)}</b>"]
    rows.append(f"Title id {m.title_id}" if m.title_id else "Title id: not readable from the file (guests are matched by name)")
    rows.append(f"Version v{m.version}" if m.version else "Version: not readable from the file name")
    if m.game:
        rows.append(f"File: {html.escape(m.game.name)} ({fmt_size(m.game.size)})")
    rows.append(f"Update: {html.escape(m.update.name)}" if m.update else "Update: none selected in Ryubing")
    rows.append(f"DLC: {len(m.dlc)}" + ("" if m.dlc else " (none)") + f"  \u00b7  Mods and cheats: {len(m.mods)}"
                + (f"  \u00b7  Ryubing {html.escape(m.build)}" if m.build else ""))
    return "<br>".join(rows)


class PartyDialog(FramelessDialog):
    """Host: pick the game, copy the invite. Join: paste the invite, pick your copy, see what differs. Accepting sets `choice` and `passphrase`."""
    built = Signal(int, object, str)  # token, Manifest or None, error: from the worker thread to this one

    def __init__(self, parent, host: bool, games: list[Choice], data: Path | None, build: str) -> None:
        super().__init__(parent, "Host a party" if host else "Join a party", "gamepad", (700, 680), (560, 500))
        self.host, self.games, self.data, self.build = host, games, data, build
        self.choice: Choice | None = None
        self.passphrase = lp.new_passphrase() if host else ""
        self._token = 0
        self._manifest: lp.Manifest | None = None  # host: the host's own files; join: the files of the copy picked
        self._invite: lp.Invite | None = None
        self._code = ""
        body = QVBoxLayout()
        body.setContentsMargins(22, 8, 22, 8)
        body.setSpacing(8)
        self.content.addLayout(body, 1)
        self.combo = QComboBox()
        self.facts = QLabel()
        self.facts.setWordWrap(True)
        self.facts.setTextFormat(Qt.TextFormat.RichText)
        self.facts.setStyleSheet(f"color:{T.fg2.name()};")
        self.go = accent_button("Set up and launch")
        self.go.setEnabled(False)
        self.go.clicked.connect(self._accept)
        if host:
            self._build_host(body)
        else:
            self._build_join(body)
        foot = QHBoxLayout()
        foot.setContentsMargins(22, 6, 22, 16)
        foot.addStretch(1)
        foot.addWidget(cancel_button(self))
        if host:
            self.copy_btn = QPushButton("Copy invite")
            self.copy_btn.setEnabled(False)
            self.copy_btn.clicked.connect(self._copy)
            foot.addWidget(self.copy_btn)
        foot.addWidget(self.go)
        self.content.addLayout(foot)
        self.built.connect(self._on_built)
        if host and games:
            self._pick(0)

    # ---- layout ----------------------------------------------------------------------------------------------------
    def _build_host(self, body: QVBoxLayout) -> None:
        body.addWidget(hint("Pick the game, copy the invite, send it to your friends. Distill puts Ryubing on a private room for you and starts the game; "
                            "then you create the room in the game's own local play menu."))
        for c in self.games:
            self.combo.addItem(c.title)
        self.combo.currentIndexChanged.connect(self._pick)
        body.addWidget(self.combo)
        body.addWidget(self.facts)
        row = QHBoxLayout()
        row.addWidget(QLabel("Passphrase"))
        self.pass_edit = QLineEdit(self.passphrase)
        self.pass_edit.setReadOnly(True)
        row.addWidget(self.pass_edit, 1)
        new = symbolize(QPushButton("New passphrase"), "refresh", "New passphrase", width=44)
        new.clicked.connect(self._new_passphrase)
        row.addWidget(new)
        body.addLayout(row)
        self.code_view = QPlainTextEdit()
        self.code_view.setReadOnly(True)
        self.code_view.setPlaceholderText("Your invite appears here")
        self.code_view.setFixedHeight(96)
        body.addWidget(self.code_view)
        body.addWidget(hint("The invite holds the passphrase: only send it to the people you want in the room. It lists your game, update, DLC and mods "
                            "so each friend's Distill can check theirs before anything starts."))
        body.addStretch(1)

    def _build_join(self, body: QVBoxLayout) -> None:
        body.addWidget(hint("Paste the invite your host sent. Distill finds your copy of the game, compares it with the host's, and starts it on the "
                            "host's private room."))
        self.code_in = QPlainTextEdit()
        self.code_in.setPlaceholderText("Paste the invite here (it starts with DPARTY1.)")
        self.code_in.setFixedHeight(84)
        self.code_in.textChanged.connect(self._read_invite)
        body.addWidget(self.code_in)
        paste = QPushButton("Paste from clipboard")
        paste.clicked.connect(lambda: self.code_in.setPlainText(QApplication.clipboard().text()))
        body.addWidget(paste)
        self.invite_note = QLabel()
        self.invite_note.setWordWrap(True)
        self.invite_note.setTextFormat(Qt.TextFormat.RichText)
        body.addWidget(self.invite_note)
        body.addWidget(QLabel("Your copy of the game"))
        self.combo.setEnabled(False)
        self.combo.currentIndexChanged.connect(self._pick)
        body.addWidget(self.combo)
        body.addWidget(self.facts)
        body.addStretch(1)

    # ---- reading files (worker thread) -------------------------------------------------------------------------------
    def _start_build(self, c: Choice) -> None:
        self._token += 1
        token, self._manifest = self._token, None
        self.go.setEnabled(False)
        self.facts.setText("Reading the game's files...")

        def work() -> None:
            try:
                m, err = lp.build_manifest(Path(c.path), c.title, self.data, self.build), ""
            except lp.PartyError as exc:
                m, err = None, str(exc)
            except Exception as exc:  # a worker must always answer, or the window waits forever
                m, err = None, f"{type(exc).__name__}: {exc}"
            try:
                self.built.emit(token, m, err)
            except RuntimeError:
                pass  # the window was closed meanwhile

        threading.Thread(target=work, daemon=True).start()

    def _on_built(self, token: int, manifest, error: str) -> None:
        if token != self._token:
            return  # an answer for a game that is no longer the one picked
        self._manifest = manifest
        if manifest is None:
            self.facts.setText(f'<span style="color:{T.bad.name()}">{html.escape(error)}</span>')
            return
        if self.host:
            self.facts.setText(_facts_html(manifest))
            self._refresh_code()
        else:
            self._show_comparison()

    # ---- host ------------------------------------------------------------------------------------------------------
    def _pick(self, index: int) -> None:
        if not self.host and (index < 0 or self.combo.itemData(index) is None):
            return self._no_copy()
        c = self.games[index] if self.host else self.games[self.combo.itemData(index)]
        self.choice = c
        self._start_build(c)

    def _new_passphrase(self) -> None:
        self.passphrase = lp.new_passphrase()
        self.pass_edit.setText(self.passphrase)
        self._refresh_code()

    def _refresh_code(self) -> None:
        if self._manifest is None:
            return
        self._code = lp.encode_invite(lp.Invite(self.passphrase, self._manifest, time.time()))
        self.code_view.setPlainText(self._code)
        self.copy_btn.setEnabled(True)
        self.go.setEnabled(True)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self._code)
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1800, lambda: self.copy_btn.setText("Copy invite"))

    # ---- join ------------------------------------------------------------------------------------------------------
    def _read_invite(self) -> None:
        text = self.code_in.toPlainText()
        if not text.strip():
            self._invite = None
            self.invite_note.setText("")
            return self._no_copy(reset=True)
        try:
            invite = lp.decode_invite(text)
        except lp.PartyError as exc:
            self._invite = None
            self.invite_note.setText(f'<span style="color:{T.bad.name()}">{html.escape(str(exc))}</span>')
            return self._no_copy(reset=True)
        if invite == self._invite:
            return
        self._invite = invite
        m = invite.manifest
        age = time.time() - invite.created if invite.created else 0
        stale = "  This invite is more than a day old: ask for a fresh one if the room isn't there." if age > STALE_INVITE_SECONDS else ""
        self.invite_note.setText(f"Invite for <b>{html.escape(m.title)}</b>" + (f" (v{m.version})" if m.version else "") + "." + html.escape(stale))
        ranked = lp.rank_games([(c.path, c.title) for c in self.games], m)
        self.combo.blockSignals(True)
        self.combo.clear()
        if not ranked:
            self.combo.addItem("Pick your copy...", None)
        for i in ranked + [i for i in range(len(self.games)) if i not in ranked]:
            self.combo.addItem(self.games[i].title, i)
        self.combo.setEnabled(True)
        self.combo.blockSignals(False)
        self.combo.setCurrentIndex(0)
        self._pick(0)

    def _no_copy(self, reset: bool = False) -> None:
        self.choice, self._manifest = None, None
        self._token += 1  # an answer still on its way is for a copy no longer picked
        self.go.setEnabled(False)
        if reset:
            self.combo.blockSignals(True)
            self.combo.clear()
            self.combo.setEnabled(False)
            self.combo.blockSignals(False)
            self.facts.setText("")
        elif self._invite is not None:
            self.facts.setText(_findings_html(lp.compare(self._invite.manifest, None)))

    def _show_comparison(self) -> None:
        if self._invite is None or self._manifest is None:
            return
        findings = lp.compare(self._invite.manifest, self._manifest)
        self.facts.setText(_findings_html(findings))
        ok = lp.ready(findings)
        self.go.setText("Set up and launch" if ok else "Launch anyway")
        self.go.setEnabled(True)
        self.passphrase = self._invite.passphrase

    def _accept(self) -> None:
        if self.choice is None or self._manifest is None:
            return
        if self.host:
            QApplication.clipboard().setText(self._code)  # so the invite is on the clipboard when the game opens
        self.accept()


class PartyMixin:
    """The Play together card, and the launch it leads to. Needs the emulator page's em_store / gm_store / ui_q and the games page's _gm_launch."""

    def _party_init(self) -> None:
        self._party_pending: lp.Pending | None = None
        QTimer.singleShot(0, self._party_recover)  # after the window is built: the store is not ready yet while the pages are

    def _party_build_card(self) -> Card:
        card = Card()
        card.lay.setContentsMargins(20, 16, 20, 16)
        card.lay.setSpacing(10)
        card.add(section_header("Play together", "gamepad"))
        card.add(hint("Local wireless games with friends, set up for you. The host makes an invite; friends paste it. Distill checks that everyone has "
                           "the same game, update, DLC and mods, sets Ryubing to the same private room, and starts the game. You then make or join the room "
                           "in the game's local play menu."))
        row = QHBoxLayout()
        host = accent_button("Host a party...")
        host.clicked.connect(lambda: self._party_open(True))
        join = QPushButton("Join a party...")
        join.clicked.connect(lambda: self._party_open(False))
        self.emd_party_restore = QPushButton("Put my Ryubing settings back")
        self.emd_party_restore.clicked.connect(lambda: self._party_restore("Your Ryubing settings are back as they were."))
        for b in (host, join, self.emd_party_restore):
            b.setMinimumHeight(38)  # one height: the accent button is 38 and the plain ones were shorter, so the row looked uneven
            row.addWidget(b)
        row.addStretch(1)
        card.add(row)
        self.emd_party_msg = hint("", live=True)
        card.add(self.emd_party_msg)
        return card

    def _party_sync(self, show: bool) -> None:
        self.emd_party_card.setVisible(show)
        self.emd_party_restore.setVisible(self._party_pending is not None)

    # ---- setup -----------------------------------------------------------------------------------------------------
    def _party_context(self):
        inst = self.em_store.installed(ldn.EMULATOR_ID)
        exe = inst.exe_path() if inst is not None else None
        if exe is None or not exe.exists():
            raise lp.PartyError("Install Ryubing on this page first.")
        data = lp.data_dir(exe)
        cfg = lp.find_config(data)
        if cfg is None:
            raise lp.PartyError("Ryubing hasn't written its settings yet. Start it once from here, close it, and try again.")
        return inst, data, cfg

    def _party_choices(self) -> list[Choice]:
        games = [g for g in self.gm_store.games(system="Switch") if g.installed and g.path]
        return [Choice(g.id, label, g.path) for g, label in gm.switch_choices(games)]  # each game once, not its updates and DLC

    def _party_open(self, host: bool) -> None:
        try:
            inst, data, _cfg = self._party_context()
        except lp.PartyError as exc:
            self.emd_party_msg.setText(str(exc))
            return
        games = self._party_choices()
        if not games:
            self.emd_party_msg.setText("There are no Switch games in your library yet. Add your games folder on the Games page and scan it.")
            return
        dlg = PartyDialog(self, host, games, data, inst.version or "")
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.choice is not None:
            self._party_launch(dlg.choice, dlg.passphrase, copied=host)

    # ---- launch and put back -----------------------------------------------------------------------------------------
    def _party_launch(self, choice: Choice, passphrase: str, copied: bool = False) -> None:
        try:
            _inst, _data, cfg = self._party_context()
            if self._party_pending is not None:
                self._party_restore()  # a party from before first, so its old values are what gets kept
            pending = lp.apply_party(cfg, passphrase)
        except lp.PartyError as exc:
            self.emd_party_msg.setText(str(exc))
            return
        self._party_pending = pending
        self.gm_store.set_setting(PENDING_KEY, pending.to_json())
        game = self.gm_store.get(choice.id)
        try:
            if game is None:
                raise gm.GameError("That game is no longer in your library.")
            label = self._gm_launch(game, ldn.EMULATOR_ID, after=self._party_after)
        except gm.GameError as exc:
            self._party_restore()
            self.emd_party_msg.setText(str(exc))
            return
        self.emd_party_msg.setText(f"Started {game.name} with {label} on your private room." + (" The invite is on your clipboard." if copied else "")
                                   + " In the game, open the local play (wireless) menu: the host creates the room, everyone else joins it. "
                                     "Distill puts your Ryubing settings back when the game closes.")
        self._party_sync(True)

    def _party_after(self) -> None:
        """The game has closed (the session watcher's thread): put the settings back and tell the page."""
        try:
            self._party_restore(quiet=True)
        finally:
            self.ui_q.put(("emu_party", "restored"))

    def _party_restore(self, message: str = "", quiet: bool = False) -> None:
        pending, self._party_pending = self._party_pending, None
        try:
            if pending is not None:
                lp.restore(pending)
        except lp.PartyError as exc:
            if not quiet:
                self.emd_party_msg.setText(f"Couldn't put your Ryubing settings back: {exc}")
            self._party_pending = pending  # keep it, so it can be tried again
            return
        self.gm_store.set_setting(PENDING_KEY, "")
        if not quiet:
            if message:
                self.emd_party_msg.setText(message)
            self._party_sync(True)

    def _party_recover(self) -> None:
        """At start: settings a party changed and Distill never put back (it was closed first) are put back now."""
        try:
            pending = lp.Pending.from_json(self.gm_store.setting(PENDING_KEY) or "")
            if pending is not None:
                self._party_pending = pending
                self._party_restore()
        except Exception:
            pass  # the card's own button is still there if this did not work

    def _party_event(self, what: str) -> None:
        if what == "restored":
            self.emd_party_msg.setText("The game closed. Your Ryubing settings are back as they were.")
            self._party_sync(True)
