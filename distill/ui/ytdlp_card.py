"""Settings > Downloads: the quality yt-dlp downloads video and audio sites at. (yt-dlp and ffmpeg themselves are
downloaded and updated automatically: Settings > Tools > Download tools.)"""
from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QWidget

from .. import ytdlp
from .settings_rows import SettingRow, SettingsSection


class YtdlpCard(SettingsSection):
    def __init__(self, parent: QWidget | None = None):
        super().__init__("Video and audio sites (yt-dlp)", "terminal",
                         note_tip="yt-dlp and ffmpeg (needed to merge video and audio, and for MP3) are downloaded and kept up to date "
                                  "for you under Settings > Tools > Download tools. The dots at the bottom right of Files & torrents show their state.")
        self.preset = QComboBox()
        self.preset.addItems(list(ytdlp.PRESETS))
        self.preset.setCurrentText(ytdlp.SETTINGS.preset)
        self.preset.currentTextChanged.connect(self._preset_changed)
        self.add(SettingRow("Quality", "For YouTube, Vimeo, SoundCloud, Bandcamp and Twitch links, or yt:<any link>. "
                                       "Playlists become one row per video.", controls=(self.preset,)))

    def _preset_changed(self, text: str) -> None:
        ytdlp.SETTINGS.preset = text
        ytdlp.save_settings()
