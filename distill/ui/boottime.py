"""DISTILL_BOOT_TIMING=1: a stopwatch for start-up. mark("what") at each step; report() writes logs/boot_timing.txt."""
from __future__ import annotations

import os
import time

ENABLED = bool(os.environ.get("DISTILL_BOOT_TIMING"))
_marks: list[tuple[str, float]] = [("boottime imported", time.perf_counter())]


def mark(name: str) -> None:
    if ENABLED:
        _marks.append((name, time.perf_counter()))


def mark_widgets(name: str, widget) -> None:
    """mark() with how many widgets `widget` holds right now (only counted when the stopwatch is on)."""
    if ENABLED:
        from PySide6.QtWidgets import QWidget
        mark(f"{name} [{len(widget.findChildren(QWidget))} widgets]")


def report(extra: str = "") -> None:
    if not ENABLED:
        return
    from ..layout import LOGS_DIR
    lines = [time.strftime("%H:%M:%S") + "  start-up (ms: step, since the step before, since the first mark)"]
    first = _marks[0][1]
    for (_n, before), (name, t) in zip(_marks, _marks[1:]):
        lines.append(f"  {1000 * (t - before):7.0f} {1000 * (t - first):7.0f}  {name}")
    try:
        import psutil
        lines.append(f"  process age at report: {time.time() - psutil.Process().create_time():.1f} s (the imports before the first mark are in this)")
    except Exception:  # noqa: BLE001  (psutil is optional)
        pass
    if extra:
        lines.append(extra.rstrip())
    try:
        with open(LOGS_DIR / "boot_timing.txt", "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n\n")
    except OSError:
        pass
