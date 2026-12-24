"""Exercise actual warm page changes on a temporary, offline application profile."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

from render_check import stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    sys.path.insert(0, str(args.source.resolve()))
    import tests  # noqa: F401  redirect application data to a clean profile before importing the UI
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from distill.app import _hard_exit, collect_garbage_on_gui_thread, freeze_startup_objects, prepare
    from tests.test_ui_smoke import WindowSmokeTests

    app = QApplication([])
    prepare(app)
    timer = collect_garbage_on_gui_thread()
    host = WindowSmokeTests()
    host.setUp()
    with patch("threading.Thread.start", lambda self: None), patch("distill.app._hard_exit"):
        win = host.make_window()
        win.resize(1600, 1040)
        win.show()
        QTest.qWait(600)
        keys = ["games", "convert", "dl", "sound"]
        times = {k: [] for k in keys}
        for i in range(14):
            if i == 2:
                freeze_startup_objects()
            for key in keys:
                t0 = time.perf_counter()
                win._show_page(key)
                app.processEvents()
                dt = (time.perf_counter() - t0) * 1000
                assert win.stack.currentWidget() == win.pages[key]
                if i >= 2:
                    times[key].append(dt)
                QTest.qWait(260)
        result = dict(dpr=win.devicePixelRatioF(), platform=app.platformName(), size=[win.width(), win.height()],
                      switch_ms=stats(sum(times.values(), [])), by_page={k: stats(v) for k, v in times.items()})
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result), flush=True)
        timer.stop()
        win.close()
        host.doCleanups()
        _hard_exit(0)  # same Qt shutdown path as the application


if __name__ == "__main__":
    main()
