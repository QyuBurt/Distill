"""Replay two deterministic scenes. Reports GUI work only, never infers presentation.

python devtools/render_check.py --renderer quick --out results --seconds 60
Use --source PATH to replay an unmodified checkout or --captures for fixed frames.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path


def stats(samples):
    if not samples:
        return None
    samples = sorted(samples)
    return dict(n=len(samples), median=round(statistics.median(samples), 3),
                p95=round(samples[int(.95 * len(samples))], 3), max=round(samples[-1], 3),
                over50=sum(v > 50 for v in samples))


def interactive_desktop(hwnd=None):
    """Only a visible foreground window on the local Windows input desktop qualifies."""
    if sys.platform != "win32":
        return False
    import ctypes as ct
    from ctypes import wintypes as wt

    user = ct.WinDLL("user32")
    user.GetThreadDesktop.restype = user.OpenInputDesktop.restype = user.GetForegroundWindow.restype = wt.HANDLE
    if user.GetSystemMetrics(0x1000):  # SM_REMOTESESSION
        return False
    thread = user.GetThreadDesktop(ct.windll.kernel32.GetCurrentThreadId())
    active = user.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not active or not thread:
        if active:
            user.CloseDesktop(wt.HANDLE(active))
        return False

    def name(handle):
        buf = ct.create_unicode_buffer(512)
        return buf.value if user.GetUserObjectInformationW(wt.HANDLE(handle), 2, buf, ct.sizeof(buf), None) else ""

    try:
        current = name(thread)
        if not current or current != name(active):
            return False
    finally:
        user.CloseDesktop(wt.HANDLE(active))
    if hwnd is None:
        return True
    return (hwnd == user.GetForegroundWindow() and bool(user.IsWindowVisible(wt.HWND(hwnd)))
            and not user.IsIconic(wt.HWND(hwnd)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--renderer", choices=["widgets", "quick"], default="widgets")
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--video", type=Path)
    p.add_argument("--captures", action="store_true")
    p.add_argument("--presentmon", type=Path)
    p.add_argument("--reduce", action="store_true")
    args = p.parse_args()
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(args.source.resolve()))
    if args.presentmon and (not args.presentmon.is_file() or args.captures):
        p.error("--presentmon requires a PresentMon executable and a timed run")
    if args.video:
        args.video = args.video.resolve()
        if not args.video.is_file():
            p.error("local video does not exist")
    os.environ["DISTILL_RENDERER"] = args.renderer
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="distill_render_") as work:
        from distill import constants
        constants.APP_DIR = Path(work)
        return replay(args, Path(work))


def replay(args, path):
    from PySide6.QtCore import QTimer, Qt, qVersion
    from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter
    from PySide6.QtWidgets import QApplication
    from distill import attract as at, attractmath as am
    from distill.ui import attract, perfprobe
    from distill.ui.assets import load_fonts
    from distill.ui.theme import T
    from distill.app import collect_garbage_on_gui_thread

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    T.dark = True
    T.text_font, T.display_font, T.mono_font = load_fonts()
    app.setPalette(T.palette())
    T.refresh()
    gc_timer = collect_garbage_on_gui_thread()
    perfprobe.ENABLED = True
    from collections import defaultdict
    perfprobe._samples = defaultdict(list)
    try:
        import psutil
        process = psutil.Process()
    except ImportError:
        process = None

    for i, title in enumerate(("ORBITAL", "HORIZON")):
        for kind, w, h in (("poster", 620, 860), ("landscape", 2560, 1440), ("shot", 560, 320)):
            img = QImage(w, h, QImage.Format.Format_RGB32)
            with QPainter(img) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                g = QLinearGradient(0, 0, w * .8, h)
                g.setColorAt(0, QColor("#061834" if not i else "#310e2d"))
                g.setColorAt(.66, QColor("#2588ac" if not i else "#be4356"))
                g.setColorAt(1, QColor("#7ae5d4" if not i else "#ffbb65"))
                painter.fillRect(img.rect(), g)
                painter.setPen(Qt.PenStyle.NoPen)
                for n in range(16, 0, -1):
                    painter.setBrush(QColor(255, 255, 255, 10 + n))
                    r = int(w * (.013 + n * .021))
                    painter.drawEllipse(int(w * (.32 if i else .68)) - r, int(h * .4) - r, r * 2, r * 2)
                if kind == "poster":
                    f = QFont(T.display_font)
                    f.setPixelSize(86)
                    f.setBold(True)
                    painter.setFont(f)
                    painter.setPen(QColor("white"))
                    painter.drawText(img.rect().adjusted(0, 0, 0, -65), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter, title)
            if not img.save(str(path / f"{kind}{i}.png")):
                raise OSError("Cannot save the local replay fixture")

    class Provider:
        def build_loop(self, last):
            result = [am.Scene("game", "Sega Saturn", "0"), am.Scene("today", "Sega Saturn", "1", "On this day · 1998")]
            if args.captures:
                result.append(am.Scene("platform", "Sega Saturn"))
            return result if args.captures else result * 4

        def facts(self, gid):
            return at.Facts(gid, ("Orbital Drift", "Beyond the Horizon")[int(gid)], "Sega Saturn",
                            year="1996", genre="Adventure", developer="Northlight", rating=4, play_seconds=7300,
                            overview="Explore a chain of distant islands. Chart a route through the clouds and bring the crew home.",
                            cover=path / f"poster{gid}.png", backdrop=path / f"landscape{gid}.png",
                            shots=[path / f"shot{i}.png" for i in (0, 1, 0)], video=args.video)

        def platform(self, system):
            return dict(system=system, year=1994, maker="Sega", games=42, hours=70, newest=1998)

        def shown(self, gid):
            pass

    now = [100.]
    if args.captures:
        class Fixed(datetime):
            @classmethod
            def now(cls):
                return cls(2026, 1, 1, 14, 36)
        attract.datetime = Fixed
    done = []
    origin = time.perf_counter()
    window = attract.AttractWindow(Provider(), attract.AttractOptions(reduce_motion=args.reduce),
                                   clock=(lambda: now[0]) if args.captures else time.monotonic,
                                   power=lambda: False, pad=lambda: (0, 0))
    window.finished.connect(lambda *a: done.append(a))
    screen = window.screen()
    result = dict(requested=args.renderer, platform=app.platformName(), qt=qVersion(), hz=screen.refreshRate(),
                  dpr=screen.devicePixelRatio(), size=[screen.size().width(), screen.size().height()], pid=os.getpid())
    (args.out / "pid.txt").write_text(str(os.getpid()))
    if not window.begin():
        raise RuntimeError("Empty replay")
    result["begin_ms"] = (time.perf_counter() - origin) * 1000
    perf = {}
    beat = []
    frames = []
    video_types = set()
    quick = getattr(window, "_quick", None)
    if quick:
        quick.frameSwapped.connect(lambda: frames.append(time.perf_counter()), Qt.ConnectionType.QueuedConnection)
    if window._video:
        window._video[2].videoFrameChanged.connect(
            lambda frame: video_types.add(frame.handleType().name) if frame.isValid() else None)
    monitor = []
    deadline = QTimer()
    deadline.setSingleShot(True)
    deadline.setTimerType(Qt.TimerType.PreciseTimer)
    sample = QTimer()
    sample.setTimerType(Qt.TimerType.PreciseTimer)
    sample.timeout.connect(lambda: beat.append(time.perf_counter()))

    def finish():
        if "interrupted" in result:
            return
        deadline.stop()
        sample.stop()
        if "visibility" in perf:
            perf["visibility"].stop()
        q = getattr(window, "_quick", None)
        result["backend"] = q.backend if q else getattr(window, "final_backend", "Widgets")
        result["media_handles"] = sorted(video_types)
        result["video_output"] = bool(q and window._video and q.video_sink is window._video[2])
        if q:
            result["image_requests"] = q._images.requests
            result["layers"] = len(q._layers)
            if "tracked" in perf:
                result["static_texture_changes"] = perf["tracked"]
        if "start" in perf:
            elapsed = time.perf_counter() - perf["start"]
            result["elapsed"] = elapsed
            result["cpu_core_percent"] = round((time.process_time() - perf["cpu"]) * 100 / elapsed, 2)
            result["work_ms"] = {k: stats([v * 1000 for v in vals]) for k, vals in perfprobe._samples.items()}
            result["gui_lateness_ms"] = stats([max(0., (b - a) * 1000 - 4) for a, b in zip(beat, beat[1:])])
            result["swap_signal_gaps_ms"] = stats([(b - a) * 1000 for a, b in zip(frames, frames[1:])])
            if process:
                result["rss_end_mib"] = round(process.memory_info().rss / 1048576, 2)
        result["interrupted"] = bool(done)
        window.finish()
        result["completions"] = done
        gc_timer.stop()
        QTimer.singleShot(120, app.quit)

    def capture():
        if done:
            finish()
            return
        if any(i not in window._views or window._views[i].images is None for i in (0, 1)):
            window._tick()
            if time.perf_counter() - origin < 8:
                QTimer.singleShot(40, capture)
                return
            result["save_error"] = "artwork did not arrive"
            finish()
            return
        for label, t, change in (("steady", 105., False), ("fade", 105.8, True),
                                  ("second", 111., False), ("platform", 116., True)):
            if change:
                window._advance()
            now[0] = t
            window._tick()
            app.processEvents()
            if done:
                break
            q = getattr(window, "_quick", None)
            img = q.grabWindow() if q else window.grab().toImage()
            if not img.save(str(args.out / (label + ".png"))):
                result["save_error"] = label
        finish()

    def measure():
        if done:
            finish()
            return
        perfprobe._samples.clear()
        frames.clear()
        perf.update(start=time.perf_counter(), cpu=time.process_time())
        if process:
            result["rss_start_mib"] = round(process.memory_info().rss / 1048576, 2)
        if quick and quick is getattr(window, "_quick", None):
            # Check source stability on static layers while the same scene is active.
            observed = {}
            tracked = perf["tracked"] = dict(checks=0, changes=0)

            def observe():
                if quick is not getattr(window, "_quick", None):
                    return
                scene = window._cur
                if scene and scene.images and (layer := quick._layers.get((scene, "back"))):
                    identity = (id(scene), id(scene.images))
                    if observed.get("identity") == identity:
                        tracked["checks"] += 1
                        if observed["source"] != layer[0].property("source"):
                            tracked["changes"] += 1
                    observed.update(identity=identity, source=layer[0].property("source"))

            check = perf["check"] = QTimer(window)
            check.timeout.connect(observe)
            check.start(250)
        if args.presentmon:
            surface = quick or window
            hwnd = int(surface.winId())
            result["foreground"] = app.applicationState() == Qt.ApplicationState.ApplicationActive
            result["interactive"] = interactive_desktop(hwnd)
            target = (screen.size(), screen.devicePixelRatio(), screen.refreshRate())

            def verify_surface():
                if (done or (quick is not None and quick is not getattr(window, "_quick", None))
                        or not interactive_desktop(hwnd) or surface.screen() != screen or not surface.isVisible()
                        or (screen.size(), screen.devicePixelRatio(), screen.refreshRate()) != target):
                    result["interactive"] = False

            visibility = perf["visibility"] = QTimer(window)
            visibility.timeout.connect(verify_surface)
            visibility.start(250)

            def check_state(state):
                if state != Qt.ApplicationState.ApplicationActive and sample.isActive():
                    result["foreground"] = False

            app.applicationStateChanged.connect(check_state)
            monitor.append(subprocess.Popen([str(args.presentmon), "--session_name", f"Distill{os.getpid()}",
                "--process_id", str(os.getpid()), "--v1_metrics", "--exclude_dropped", "--timed", str(args.seconds),
                "--terminate_after_timed", "--no_console_stats", "--output_file", str(args.out / "present.csv")]))
        sample.start(4)
        deadline.timeout.connect(finish)
        deadline.start(args.seconds * 1000)

    # A user exit during warm-up must not wait for the measurement deadline.
    window.finished.connect(lambda *_: QTimer.singleShot(0, finish))
    QTimer.singleShot(450 if args.captures else 5000, capture if args.captures else measure)
    app.exec()
    if monitor:
        try:
            result["trace_exit"] = monitor[0].wait(timeout=15)
        except subprocess.TimeoutExpired:
            result["trace_exit"] = "timeout"
    (args.out / "run.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result), flush=True)
    return int(result["interrupted"] or len(done) != 1 or (args.renderer == "quick" and result["backend"] == "Widgets")
               or (args.video is not None and not result["media_handles"])
               or bool(result.get("trace_exit")) or bool(result.get("save_error")))


if __name__ == "__main__":
    raise SystemExit(main())
