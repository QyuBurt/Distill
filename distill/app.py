"""Application start-up."""
from __future__ import annotations

import contextlib
import gc
import ctypes
import os
import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from .constants import APP_NAME
from . import crashlog, magnet, selftest
from .selftest import Report
from .ui import motion, perfprobe
from .ui.boot_splash import BootSplash
from .ui.assets import DISPLAY_FONT, MONO_FONT, TEXT_FONT, load_fonts
from .ui.popup import install_soft_popups
from .ui.icon import make_app_icon
from .ui.main_window import DistillWindow
from .ui.theme import T

SELF_TEST_FLAG = "--self-test"
_keep_alive: list = []  # the self-test's app and window: freeing them on return is what crashes (0xC0000005) after a pass


def _tell_about_crash(saved, error: BaseException) -> None:
    """Said once per run: a bug that fires in a loop must not bury the window in dialogs."""
    if getattr(_tell_about_crash, "shown", False):
        return
    _tell_about_crash.shown = True
    where = f"Details were saved to:\n{saved}" if saved else "The details could not be saved."
    QMessageBox.warning(None, APP_NAME, f"Something unexpected went wrong ({type(error).__name__}: {error}).\n\n"
                        f"Distill is still running, but if things look off, restart it.\n\n{where}")


def prepare(app: QApplication) -> tuple[str, str, str]:
    """Everything between creating the QApplication and building the window: style, theme, fonts, palette and the
    app-wide behaviours. Returns the (text, display, mono) font families that were registered."""
    app.setStyle("Fusion")  # one predictable base for the custom look (the native Windows style ignores parts of it)
    from .ui.persist import read_settings
    T.dark = read_settings().get("theme", "dark") != "light"  # the look chosen last time (the Distill logo switches it)
    T.text_font, T.display_font, T.mono_font = load_fonts()  # Inter / Outfit / JetBrains Mono, or system fallbacks if missing
    font = QFont(T.text_font)
    font.setPointSizeF(9.5)
    app.setFont(font)
    app.setPalette(T.palette())
    install_soft_popups(app)  # every drop-down list is rounded all the way out, with no square frame behind it
    motion.install_dialog_fade(app)  # dialogs fade in instead of blinking into view
    motion.install_smooth_scroll(app)  # every list, table and page glides under the wheel and gives a little at its ends
    T.refresh()
    app.setWindowIcon(make_app_icon())  # every window and dialog, not just the main one, so none falls back to a blank or Python icon
    return T.text_font, T.display_font, T.mono_font


# ---- `Distill.exe --self-test report.txt` --------------------------------------------------------------------------
# CI runs this on the freshly built program (see selftest.py for why). The checks that need Qt are here.
def self_test(report_path: Path | None) -> int:
    """Start up as far as the real thing does (without going online), write what was found, and return 0 or 1."""
    frozen = bool(getattr(sys, "frozen", False))
    report = Report()
    report.note(True, selftest.describe_runtime())
    try:
        selftest.check_assets(report)
        selftest.check_packages(report, frozen)
        app = QApplication.instance() or QApplication([APP_NAME])
        families = prepare(app)  # the same call main() makes
        # Validate both imports even when Widgets is the requested renderer.
        # Loading these local components needs no GPU or media file.
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtQml import QQmlComponent, QQmlEngine
            from PySide6 import QtQuick, QtQuickWidgets, QtMultimedia  # noqa: F401
            engine = QQmlEngine()
            for filename in ("Attract.qml", "Trailer.qml"):
                url = QUrl.fromLocalFile(str(Path(__file__).with_name("ui") / filename))
                component = QQmlComponent(engine, url)
                error = " ".join(e.description() for e in component.errors())
                report.note(component.isReady(), f"{filename} {error}".rstrip(), warn=not frozen)
        except Exception as exc:
            report.note(False, f"Qt Quick and Multimedia: {exc}", warn=not frozen)
        report.note(families == (TEXT_FONT, DISPLAY_FONT, MONO_FONT), f"fonts registered: {' / '.join(families)}")
        real_start = threading.Thread.start
        threading.Thread.start = lambda self: None  # the window starts tool-update threads that would go online
        try:
            window = DistillWindow()
        finally:
            threading.Thread.start = real_start
        _keep_alive.extend((app, window))
        report.note(window.stack.count() > 5, f"window built with {window.stack.count()} pages")
    except BaseException:  # a crash is a failed test; keep the details
        report.note(False, "unexpected error:\n" + traceback.format_exc())
    if report_path is not None:
        with contextlib.suppress(OSError):
            report_path.write_text(report.text(), encoding="utf-8")
    elif sys.stdout is not None:  # a windowed .exe has none
        print(report.text(), flush=True)
    return report.exit_code()


FULL_GC_TICKS = 300  # seconds between full collections (young objects go every second, the middle generation every 5 s)


def freeze_startup_objects() -> None:
    """Move everything alive now (the window, its pages, the theme, the caches built at start-up) into the collector's permanent generation:
    full passes then skip it. Those objects are there until the program ends, so there is nothing to collect; it is what makes a full pass short."""
    gc.collect()
    gc.freeze()


def collect_garbage_on_gui_thread() -> QTimer:
    """Run Python's cyclic garbage collector only from the GUI thread.

    The crash log shows a Windows access violation while a cover-fetching worker thread was "Garbage-collecting": Python ran a collection
    inside whichever thread happened to allocate next, and that collection freed Qt objects (pixmaps, widgets kept alive in cycles) outside
    the thread they belong to. So automatic collection is switched off and a timer on the GUI thread does it instead: a quick young-object
    pass every second, a middle one every 5 s, a full one every FULL_GC_TICKS seconds. Memory use is the same; only the thread it is freed on changes.

    A full pass walks every tracked object (a window this size holds hundreds of thousands) and stops the GUI thread for all of it, so it is the
    one that shows as a hitch: it runs rarely, and `freeze_startup_objects` takes the objects that live as long as the program out of its reach."""
    gc.disable()
    ticks = [0]

    def tick() -> None:
        ticks[0] += 1
        gc.collect(2 if ticks[0] % FULL_GC_TICKS == 0 else 1 if ticks[0] % 5 == 0 else 0)

    timer = QTimer()
    timer.setInterval(1000)
    timer.timeout.connect(tick)
    timer.start()
    return timer


def _hard_exit(code: int) -> None:
    """End the process at once. os._exit still runs ExitProcess, which lets Qt's and libtorrent's DLLs run their shutdown
    code (the 0xC0000005 seen after a pass); TerminateProcess skips all of it."""
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            kernel32 = ctypes.windll.kernel32
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            kernel32.TerminateProcess(ctypes.c_void_p(kernel32.GetCurrentProcess()), code)
    os._exit(code)


def main() -> int:
    if SELF_TEST_FLAG in sys.argv[1:]:  # before the crash handler below: its dialog would hang a headless run
        after = sys.argv[sys.argv.index(SELF_TEST_FLAG) + 1:]
        code = self_test(Path(after[0]) if after else None)
        if sys.platform == "win32" or getattr(sys, "frozen", False):
            # This CLI check never enters app.exec(). Windows Qt teardown can hang
            # even from source. Return the completed report's exit code as in the build.
            _hard_exit(code)
        return code
    crashlog.install(_tell_about_crash)
    if sys.platform == "win32":
        with contextlib.suppress(Exception):  # a taskbar identity of its own, not "python"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_NAME)  # (no version in it: a taskbar pin must still belong to the program after an update)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    links = magnet.links_from_args(sys.argv[1:])  # a magnet: link opened from a browser or another program
    if links and magnet.send_to_running(links):
        return 0  # an open Distill took it
    prepare(app)
    perfprobe.install(app)  # (does nothing unless DISTILL_PERF=1)
    _keep_alive.append(collect_garbage_on_gui_thread())  # (kept in a list: a timer nobody holds is freed and stops)
    beat = QTimer()  # the watchdog's pulse: if the GUI thread stops answering for 12 s, the stacks go to the crash file
    beat.setInterval(1000)
    beat.timeout.connect(crashlog.heartbeat)
    _keep_alive.append(beat)
    splash = BootSplash.start()  # the logo, filling while the window is built; nothing else is on screen until it is ready
    window = DistillWindow()
    splash.allow(window)
    splash.finish(window)  # the logo finishes filling, then the window appears under it as it fades
    magnet.serve(window)
    crashlog.heartbeat()
    beat.start()  # (started once the window is up: the build is one long call and would trip it)
    QTimer.singleShot(4000, freeze_startup_objects)  # once the start-up work has settled
    if links:
        QTimer.singleShot(0, lambda: window.open_magnets(links))
    return app.exec()
