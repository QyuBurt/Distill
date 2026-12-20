"""The parts of `Distill.exe --self-test` that need no Qt: bundled data files, bundled packages and the report itself.

CI launches the freshly built program with --self-test, because a packaged build can compile fine and still be missing a
data file or a package that only a launch reveals. A windowed .exe has no console, so the verdict is written to a file.
The window checks live in app.py (they need Qt)."""
from __future__ import annotations

import importlib
import json
import sys

from . import constants

BUNDLED_PACKAGES = ("py7zr", "libtorrent", "mutagen", "ytmusicapi")  # PyInstaller can't see all these need: a packaged build without one is broken
SEVENZIP_BACKENDS = ("bcj", "pyppmd", "pyzstd", "inflate64", "brotli", "Cryptodome", "multivolumefile", "texttable", "psutil")
CATALOGS = ("emulators.json", "recomps.json", "recomp_sources.json")


class Report:
    """Lines of `ok` / `WARN` / `FAIL`. A warning never fails the run; any FAIL does."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failed = False

    def note(self, ok: bool, text: str, *, warn: bool = False) -> None:
        """`ok` says whether the check passed; `warn` downgrades a failed check from FAIL to WARN."""
        label = "ok" if ok else "WARN" if warn else "FAIL"
        self.failed = self.failed or label == "FAIL"
        self.lines.append(f"{label:<6}{text}")

    def text(self) -> str:
        return "\n".join([*self.lines, "RESULT: " + ("FAILED" if self.failed else "passed")]) + "\n"

    def exit_code(self) -> int:
        return 1 if self.failed else 0


def check_assets(report: Report) -> None:
    assets = constants.ASSETS_DIR
    report.note(assets.is_dir(), f"assets folder {assets}")
    for name in CATALOGS:
        try:
            entries = json.loads((assets / name).read_text(encoding="utf-8"))
            report.note(bool(entries), f"{name}: {len(entries)} entries")
        except (OSError, ValueError) as exc:
            report.note(False, f"{name}: {exc}")


def _exercise(name, module):
    """Catch missing native extensions and package data without using the network."""
    import tempfile
    from pathlib import Path

    if name == "py7zr":
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sample = root / "sample.txt"
            sample.write_bytes(b"Distill archive check")
            with module.SevenZipFile(root / "check.7z", "w") as archive:
                archive.write(sample, arcname=sample.name)
            with module.SevenZipFile(root / "check.7z", "r") as archive:
                archive.extractall(path=root / "out")
            if (root / "out" / sample.name).read_bytes() != sample.read_bytes():
                raise RuntimeError("7z round trip changed the file")
    elif name == "libtorrent":
        if module.bdecode(module.bencode([7, 11])) != [7, 11]:
            raise RuntimeError("libtorrent bencode check failed")
    elif name == "mutagen":
        import wave
        with tempfile.TemporaryDirectory() as folder:
            sample = Path(folder) / "tone.wav"
            with wave.open(str(sample), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", ""))
                stream.writeframes(bytes(1600))
            if module.File(str(sample)).info.sample_rate != 8000:
                raise RuntimeError("mutagen could not read the WAV fixture")
    elif name == "ytmusicapi":
        module.YTMusic(language="en")  # loads the translation catalog, without a search


def check_packages(report: Report, frozen: bool) -> None:
    """A source run may lack a bundled package (the app degrades without it); a packaged build may not."""
    for name in BUNDLED_PACKAGES:
        try:
            module = importlib.import_module(name)
            _exercise(name, module)
            report.note(True, f"import {name} {getattr(module, '__version__', '')}".rstrip())
        except Exception as exc:  # a broken native library raises more than ImportError
            report.note(False, f"import {name}: {exc}", warn=not frozen)
    for name in SEVENZIP_BACKENDS:  # which of py7zr's optional compressors came along: informational
        try:
            importlib.import_module(name)
            report.note(True, f"7z back-end {name}")
        except Exception:
            report.note(False, f"7z back-end '{name}' is missing (some .7z archives won't unpack)", warn=True)

    if frozen:
        # Exercise the optional native libraries without contacting a service.
        try:
            from .platformlogos import vectorize_svg
            png = (constants.ASSETS_DIR / "icons" / "distill-bright-128.png").read_bytes()
            report.note("<path" in vectorize_svg(png), "vtracer PNG to SVG", warn=True)
        except Exception as exc:
            report.note(False, f"vtracer: {exc}", warn=True)
        try:
            from curl_cffi import Curl
            Curl().close()
            report.note(True, "curl_cffi native handle")
        except Exception as exc:
            report.note(False, f"curl_cffi: {exc}", warn=True)


def describe_runtime() -> str:
    from .constants import APP_NAME, APP_VERSION

    kind = "packaged build" if getattr(sys, "frozen", False) else "source run"
    return f"{APP_NAME} {APP_VERSION}: {kind}, Python {sys.version.split()[0]}"
