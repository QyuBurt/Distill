"""Exercise the real Attract controller on a live desktop with disposable artwork."""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import tempfile
import weakref
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    import psutil
    from PySide6.QtCore import QEventLoop, QTimer, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget
    from tests.test_attract_ui import FakeProvider
    from distill.ui import attract_ctl
    from distill.ui.attract_quick import QuickShow
    from distill import attractmath as am

    class Host(QWidget, attract_ctl.AttractMixin):
        gm_store = None

    def wait(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=20)
    args = parser.parse_args()
    if args.count <= 0:
        parser.error("Use a positive number of cycles")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    host = Host()
    host._attract_setup()
    host.show()
    process = psutil.Process()
    stats = []
    references, controllers = [], []
    done = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        for n, width, height in (("b", 1920, 1080), ("c", 450, 600), ("s", 300, 240)):
            img = QImage(width, height, QImage.Format.Format_RGB32)
            img.fill(0x335577)
            assert img.save(str(path / (n + ".png")))
        provider = FakeProvider(art=path)
        provider.save = lambda: None
        for i in range(args.count):
            pad = [(0, 0)]
            with patch.object(attract_ctl, "Provider", return_value=provider), patch.dict(os.environ, DISTILL_RENDERER="quick"):
                host._attract_start(manual=True)
            win = host._attract_win
            assert not host.updatesEnabled() and host._attract_watch._paused
            win.finished.connect(lambda *a: done.append(a))
            win._pad = lambda: pad[0]
            win._pad_prev = (0, 0)
            wait(270)
            view = win._quick
            assert view and view.backend
            references.append(weakref.ref(view))
            controllers.append(weakref.ref(win))
            pad[0] = (am.XI_RIGHT, 0)
            win._poll_pad()
            assert win._show.index == 1
            wait(230)
            key = (win._cur, "back")
            first = view._layers[key][0].property("source")
            wait(90)
            assert first == view._layers[key][0].property("source")
            assert len(win._views) <= 3
            if not i:
                print(view.backend, flush=True)
            if i % 4 == 0:
                QTest.mouseClick(view, Qt.MouseButton.LeftButton)
            elif i % 4 == 1:
                QTest.keyClick(view, Qt.Key.Key_Escape)
            elif i % 4 == 2:
                win._advance(-1)
                pad[0] = (am.XI_B, 0)
                win._poll_pad()
            else:
                win._screen_removed(win.screen())
            win.finish()
            assert host.updatesEnabled() and not host._attract_watch._paused and host._attract_win is None
            assert host.isVisible() and len(done) == i + 1
            del view, win, key
            wait(340)
            gc.collect()
            wait(50)
            stats.append(dict(cycle=i + 1, rss=round(process.memory_info().rss / 1048576, 2),
                              handles=process.num_handles() if sys.platform == "win32" else process.num_fds(),
                              views=sum(isinstance(w, QuickShow) for w in app.allWindows()),
                              wrappers=sum(r() is not None for r in references),
                              controllers=sum(r() is not None for r in controllers),
                              threads=process.num_threads(),
                              private_mib=round(getattr(process.memory_info(), "private", 0) / 1048576, 2)))
            print(json.dumps(stats[-1]), flush=True)
            assert not any(stats[-1][k] for k in ("views", "wrappers", "controllers"))
    host._attract_stop()
    host.close()


if __name__ == "__main__":
    main()
