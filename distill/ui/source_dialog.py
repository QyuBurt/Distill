"""Which repository a project is installed and updated from: the one it was listed with, any the app knows another way to get it from,
or an address the person types (GitHub, GitLab or a Forgejo/Gitea server). Nothing is checked over the network here: the page that opens
this asks for the new repository's releases as soon as the choice is made."""
from __future__ import annotations

import urllib.parse

from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from .. import recomps as rc
from .frameless import FramelessDialog
from .theme import T
from .widgets import AnimRadio, accent_button, hint


class SourceDialog(FramelessDialog):
    """`choices` are the repositories to pick from (see recomps.alternatives_for); `current` is the (host, repo) in use now. After it is
    accepted, `choice` is the (host, repo) picked, or None when `use_recommended` is set: the person asked to go back to the
    recommended one."""

    def __init__(self, parent: QWidget, name: str, choices: list[rc.SourceChoice], current: tuple[str, str]) -> None:
        super().__init__(parent, "Install from...", "branch", (640, 560), (500, 420))
        self.choice: tuple[str, str] | None = None
        self.use_recommended = False
        self._choices = choices
        outer = self.content
        body = QVBoxLayout()
        body.setContentsMargins(20, 14, 20, 0)
        body.setSpacing(10)
        body.addWidget(hint(f"Choose which repository {name} is installed and updated from. A project's releases are read from there, "
                            "and only public https:// sites work."))
        self.radios: list[AnimRadio] = []
        here = (current[0], current[1].lower())
        for c in choices:
            radio = AnimRadio(c.label + ("   (recommended)" if c.recommended else ""))
            radio.setChecked((c.host, c.repo.lower()) == here)
            self.radios.append(radio)
            body.addWidget(radio)
            where = QLabel(f"{c.repo}  ·  {urllib.parse.urlsplit(c.host).hostname if c.host else 'GitHub'}")
            where.setObjectName("muted")
            where.setContentsMargins(28, 0, 0, 0)
            body.addWidget(where)
            if c.note:
                note = QLabel(c.note)
                note.setWordWrap(True)
                note.setObjectName("muted")
                note.setContentsMargins(28, 0, 0, 4)
                body.addWidget(note)
        self.custom_radio = AnimRadio("A different address")
        self.custom = QLineEdit()
        self.custom.setPlaceholderText("github.com/owner/name  or  https://git.example.com/owner/name")
        self.custom.setContentsMargins(28, 0, 0, 0)
        in_list = any(radio.isChecked() for radio in self.radios)
        if not in_list:  # (a repository the person typed before: shown again)
            self.custom_radio.setChecked(True)
            self.custom.setText(rc.repo_url(rc.Recomp("x", "x", "x", "x", current[1], host=current[0])) if current[0] else current[1])
        self.custom.textEdited.connect(lambda _t: self.custom_radio.setChecked(True))
        body.addWidget(self.custom_radio)
        row = QHBoxLayout()
        row.setContentsMargins(28, 0, 0, 0)
        row.addWidget(self.custom)
        body.addLayout(row)
        body.addStretch(1)
        outer.addLayout(body, 1)
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setContentsMargins(20, 8, 20, 0)
        self.problem.setVisible(False)
        outer.addWidget(self.problem)
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(8)
        if any(c.recommended for c in choices):
            reset = QPushButton("Use the recommended one")
            reset.setAutoDefault(False)
            reset.clicked.connect(self._reset)
            foot.addWidget(reset)
        foot.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.use_btn = accent_button("Use this repository")
        self.use_btn.setAutoDefault(False)
        self.use_btn.clicked.connect(self._accept)
        foot.addWidget(cancel)
        foot.addWidget(self.use_btn)
        outer.addLayout(foot)

    def _reset(self) -> None:
        self.use_recommended = True
        self.accept()

    def _accept(self) -> None:
        if self.custom_radio.isChecked():
            try:
                self.choice = rc.parse_project(self.custom.text())
            except rc.RecompError as exc:
                self.problem.setText(f'<span style="color:{T.bad.name()}">{exc}</span>')
                self.problem.setVisible(True)
                return
        else:
            picked = next((c for radio, c in zip(self.radios, self._choices) if radio.isChecked()), None)
            if picked is None:
                return
            self.choice = (picked.host, picked.repo)
        self.accept()
