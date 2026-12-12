"""Keeps the whole test run out of the real app folder.

Distill keeps its state (settings, undo history, run logs, caches ...) in files beside the program. A test that
forgets to redirect one of them would write into - or read from - the developer's own copy, so instead of relying on
every test to remember, importing this package (unittest and pytest both do, before any test module) points every
path the app keeps under its folder at a throw-away folder for the run.

tests/test_isolation.py fails when a path escapes, so a new `SOME_FILE = APP_DIR / ...` can't slip through.
"""
from __future__ import annotations

import atexit
import importlib
import pkgutil
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def app_modules():
    """Every importable distill module. The ones that need Qt are skipped when Qt isn't installed."""
    import distill
    import distill.ui

    for package in (distill, distill.ui):
        for info in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
            if not info.name.rsplit(".", 1)[-1].isidentifier():  # local_keys.example.py is a template, not a module
                continue
            try:
                yield importlib.import_module(info.name)
            except ModuleNotFoundError as exc:
                if (exc.name or "").split(".")[0] != "PySide6":
                    raise


def is_app_data(value: object, app_dir: Path, package_dir: Path) -> bool:
    """A path in the app folder that the program writes to (not its own source or bundled assets)."""
    if not isinstance(value, Path):
        return False
    if package_dir == value or package_dir in value.parents:
        return False
    return value == app_dir or app_dir in value.parents


def isolate_app_folder() -> Path:
    from distill import constants

    app_dir, package_dir = constants.APP_DIR, Path(constants.__file__).resolve().parent
    sandbox = Path(tempfile.mkdtemp(prefix="distill_tests_app_"))
    atexit.register(shutil.rmtree, sandbox, True)
    for module in app_modules():
        if module is constants:  # test_structure checks what APP_DIR is for a source checkout and a packaged build
            continue
        for name, value in list(vars(module).items()):
            if is_app_data(value, app_dir, package_dir):
                mock.patch.object(module, name, sandbox / value.relative_to(app_dir)).start()
    from distill import layout

    layout.ensure_dirs()  # (the folders run() makes at start-up: small-file writers do not make their own parent)
    return sandbox


SANDBOX = isolate_app_folder()


# --- open library databases ----------------------------------------------------------------------------------------
# A GameStore keeps one connection open (WAL mode). Linux lets a test delete the folder under it; Windows refuses
# ("being used by another process"), which turned every test that makes a throw-away store into an error. So every
# store made during the run is remembered, and closed just before its folder is removed or the test's cleanups run.
# (A closed store opens itself again if it is used afterwards, so this never changes what a test sees.)
import threading  # noqa: E402
import unittest  # noqa: E402
import weakref  # noqa: E402

_open_stores: "weakref.WeakSet" = weakref.WeakSet()
_open_stores_lock = threading.Lock()


def close_stores(under: Path | str | None = None) -> None:
    """Close the open game stores - only those whose file is inside `under`, or all of them."""
    with _open_stores_lock:
        stores = list(_open_stores)
    base = Path(under).resolve() if under is not None else None
    for store in stores:
        try:
            if base is None or base in Path(store.path).resolve().parents:
                store.close()
        except Exception:  # (a store that can't be closed must not hide the test's own result)
            pass


def _install_store_closing() -> None:
    from distill import games

    original_init = games.GameStore.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        with _open_stores_lock:
            _open_stores.add(self)

    games.GameStore.__init__ = __init__

    from distill import mediastore

    media_init = mediastore.MediaStore.__init__

    def media_init_tracked(self, *args, **kwargs):
        media_init(self, *args, **kwargs)
        with _open_stores_lock:
            _open_stores.add(self)

    mediastore.MediaStore.__init__ = media_init_tracked

    original_cleanup = tempfile.TemporaryDirectory.cleanup

    def cleanup(self):
        close_stores(self.name)
        original_cleanup(self)

    tempfile.TemporaryDirectory.cleanup = cleanup

    original_do_cleanups = unittest.TestCase.doCleanups

    def doCleanups(self):
        close_stores()
        return original_do_cleanups(self)

    unittest.TestCase.doCleanups = doCleanups


_install_store_closing()
