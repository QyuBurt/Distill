"""Frame-time diagnostics, off unless the environment has DISTILL_PERF=1. They write to distill_perf.txt in the logs folder:

- a stall detector: a 4 ms timer on the GUI thread and a watcher thread that, when the timer is more than 25 ms late, records where the GUI
  thread is at that moment (the top of its stack), so a hitch is attributed to a function;
- every garbage collection that takes 5 ms or more, with its generation;
- named timings (`timed("attract paint")`) summed up every 10 seconds as count / median / 95th percentile / worst.

Nothing here runs, and nothing is imported by the hot paths beyond one cheap check, when the variable is not set."""
from __future__ import annotations

import contextlib
import gc
import os
import sys
import threading
import time
import traceback
from collections import defaultdict, deque
from datetime import datetime

ENABLED = os.environ.get("DISTILL_PERF") == "1"
_samples: dict[str, deque] = defaultdict(lambda: deque(maxlen=2000))
_lock = threading.Lock()
_file = None


def _write(line: str) -> None:
    global _file
    try:
        if _file is None:
            from ..layout import LOGS_DIR
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            _file = open(LOGS_DIR / "distill_perf.txt", "a", encoding="utf-8", buffering=1)
        _file.write(f"{datetime.now():%H:%M:%S.%f}"[:-3] + "  " + line + "\n")
    except OSError:
        pass


class _Timed:
    __slots__ = ("name", "t0")

    def __init__(self, name: str):
        self.name = name

    def __enter__(self):
        self.t0 = time.perf_counter()

    def __exit__(self, *_):
        note(self.name, time.perf_counter() - self.t0)


def note(name: str, seconds: float) -> None:
    if ENABLED:
        with _lock:
            _samples[name].append(seconds)


def timed(name: str):
    """`with perfprobe.timed("x"):` - times the block when DISTILL_PERF=1, and is a no-op otherwise."""
    return _Timed(name) if ENABLED else contextlib.nullcontext()


def _report() -> None:
    with _lock:
        items = {k: sorted(v) for k, v in _samples.items() if v}
        _samples.clear()
    for name, vals in sorted(items.items()):
        n = len(vals)
        _write(f"{name}: n={n} median={vals[n // 2] * 1000:.2f} ms  p95={vals[min(n - 1, int(n * 0.95))] * 1000:.2f} ms  max={vals[-1] * 1000:.2f} ms")


def install(app) -> None:
    """Start the diagnostics (call once, on the GUI thread, after the QApplication exists)."""
    if not ENABLED:
        return
    from PySide6.QtCore import QTimer, Qt
    main_id = threading.get_ident()
    beat = [time.perf_counter()]
    started: dict[float, bool] = {}

    def on_beat() -> None:
        now = time.perf_counter()
        late = now - beat[0] - 0.004
        if late > 0.025:
            note("gui thread late (ms as seconds)", late)
        beat[0] = now

    def watch() -> None:
        reported = 0.0
        while True:
            time.sleep(0.005)
            last = beat[0]
            if time.perf_counter() - last > 0.025 and last != reported:
                reported = last
                frame = sys._current_frames().get(main_id)
                if frame is not None:
                    stack = traceback.extract_stack(frame)[-6:]
                    _write("STALL >25 ms in: " + " <- ".join(f"{f.name}({os.path.basename(f.filename)}:{f.lineno})" for f in reversed(stack)))

    clock = {}

    def gc_note(phase: str, info: dict) -> None:
        if phase == "start":
            clock["t"] = time.perf_counter()
        elif "t" in clock:
            took = time.perf_counter() - clock.pop("t")
            if took >= 0.005:
                _write(f"GC generation {info.get('generation')}: {took * 1000:.1f} ms, collected {info.get('collected')}")

    gc.callbacks.append(gc_note)
    timer = QTimer(app)
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(on_beat)
    timer.start(4)
    report = QTimer(app)
    report.timeout.connect(_report)
    report.start(10000)
    threading.Thread(target=watch, daemon=True, name="perf-watch").start()
    app._perf_timers = (timer, report)
    _write("---- DISTILL_PERF on ----")
