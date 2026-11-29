"""The aquarium's few sound effects, made from maths (nothing recorded, nothing to ship). Off unless switched on in the Squid's shop.
`render` and `write_all` need no Qt; `Sfx` plays them through QSoundEffect when Qt Multimedia is there, and does nothing when it isn't."""
from __future__ import annotations

import math
import tempfile
import wave
from array import array
from pathlib import Path

RATE = 22050
TAU = 2 * math.pi
KEYS = ("snip", "pearl", "food", "hatch", "buy")
SOUND_DIR = Path(tempfile.gettempdir()) / "distill-aquarium-sfx-v1"


def _tone(freqs: list[tuple[float, float]], decay: float, vol: float = 0.5) -> list[float]:
    """Notes one after another: (frequency, seconds) each, a soft blip with an exponential tail."""
    out: list[float] = []
    for f, secs in freqs:
        n = int(RATE * secs)
        for i in range(n):
            t = i / RATE
            env = min(1.0, t / 0.003) * math.exp(-t / decay)
            out.append((math.sin(TAU * f * t) + 0.25 * math.sin(2 * TAU * f * t)) * env * vol)
    return out


def render(key: str) -> list[float]:
    if key == "snip":
        return _tone([(880.0, 0.03), (1320.0, 0.05)], 0.03, 0.4)
    if key == "pearl":
        return _tone([(1046.5, 0.06), (1568.0, 0.14)], 0.07, 0.45)
    if key == "food":
        return _tone([(330.0, 0.05)], 0.03, 0.35)
    if key == "hatch":
        return _tone([(523.3, 0.07), (659.3, 0.07), (784.0, 0.14)], 0.09, 0.45)
    if key == "buy":
        return _tone([(784.0, 0.06), (988.0, 0.06), (1318.5, 0.16)], 0.1, 0.45)
    raise KeyError(key)


def write_all(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for key in KEYS:
        pcm = array("h", (int(max(-1.0, min(1.0, v)) * 32000) for v in render(key)))
        with wave.open(str(folder / f"{key}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(pcm.tobytes())


class Sfx:
    """Plays the effects. Muted by default; the files are only written the first time sound is switched on."""

    def __init__(self) -> None:
        self.enabled = False
        self._fx: dict = {}
        self._ready = False

    def _load(self) -> bool:
        if self._ready:
            return bool(self._fx)
        self._ready = True
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtMultimedia import QSoundEffect

            write_all(SOUND_DIR)
            for key in KEYS:
                fx = QSoundEffect()
                fx.setSource(QUrl.fromLocalFile(str(SOUND_DIR / f"{key}.wav")))
                fx.setVolume(0.35)
                self._fx[key] = fx
        except Exception:  # no Qt Multimedia, or nowhere to write: the tank is only to look at
            self._fx.clear()
        return bool(self._fx)

    def play(self, key: str) -> None:
        if self.enabled and self._load():
            fx = self._fx.get(key)
            if fx is not None:
                fx.play()
