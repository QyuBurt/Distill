"""Collect three matched PresentMon replays on an unlocked Windows desktop.

Choose the physical target display as primary first. Use a separate output
folder per resolution and refresh rate. No elevation or display changes.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
import sys
from pathlib import Path

from render_check import interactive_desktop, stats


def displayed(path, report):
    """Accept only attributable displayed intervals with full timed coverage."""
    if report.get("trace_exit") != 0 or report.get("interrupted") or report.get("platform") != "windows":
        raise ValueError("Trace unavailable or replay interrupted")
    if not report.get("interactive") or not report.get("foreground"):
        raise ValueError("Replay lost focus or was not in the foreground")
    requested = report.get("requested")
    backend = report.get("backend", "")
    if (requested not in ("widgets", "quick") or not backend or (backend == "Widgets") != (requested == "widgets")
            or (requested == "quick" and " / " not in backend)):
        raise ValueError("Renderer mismatch or missing graphics adapter")
    if not 59.5 <= report.get("elapsed", 0) <= 61 or not report.get("gui_lateness_ms"):
        raise ValueError("Missing complete GUI timing")
    intervals, chains = [], set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            row = {str(key).strip().lower(): (value or "").strip() for key, value in row.items()}
            if row.get("processid") != str(report["pid"]) or row.get("dropped", "0") != "0":
                continue
            chain = row.get("swapchainaddress")
            if not chain or chain.lower().strip("0x") == "" or "msbetweendisplaychange" not in row:
                raise ValueError("Need PresentMon v1 display tracking and swap-chain attribution")
            value = row["msbetweendisplaychange"]
            if value in ("", "NA", "N/A", "0", "0.0000") and not intervals:
                continue
            dt = float(value)
            if not math.isfinite(dt) or dt <= 0:
                raise ValueError("Missing or invalid display timing")
            chains.add(chain)
            intervals.append(dt)
    if len(chains) != 1 or not 58000 <= sum(intervals) <= 61000:
        raise ValueError("No single attributable 60-second displayed stream. Check compositor tracing for raster.")
    hz = report["hz"]
    if not math.isfinite(hz) or hz <= 0:
        raise ValueError("No valid screen refresh rate")
    late = sum(dt > 1500 / hz for dt in intervals)
    return dict(**stats(intervals), late=late, on_time_percent=round(100 * (1 - late / len(intervals)), 4))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--presentmon", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not (args.original / "distill/ui/attract.py").is_file() or not args.presentmon.is_file():
        parser.error("Provide the original source directory and PresentMon executable")
    if not interactive_desktop():
        parser.error("Use an unlocked local Windows input desktop. No qualifying trace was started.")
    args.out.mkdir(exist_ok=True, parents=True)
    if any(args.out.iterdir()):
        parser.error("Use a new empty directory for this set of runs")
    device = None
    runs = {"quick": [], "widgets": []}
    for i in range(3):
        for mode in (("quick", "widgets") if i != 1 else ("widgets", "quick")):
            directory = args.out / f"{mode}-{i + 1}"
            cmd = [sys.executable, "-B", str(Path(__file__).with_name("render_check.py")),
                   "--renderer", mode, "--out", str(directory), "--presentmon", str(args.presentmon.resolve())]
            if mode == "widgets":
                cmd += ["--source", str(args.original.resolve())]
            code = subprocess.call(cmd)
            if code:
                raise SystemExit(f"Unqualified replay in {directory}. Check graphics, foreground and trace access.")
            report = json.loads((directory / "run.json").read_text(encoding="utf-8"))
            target = (report["size"], report["dpr"], report["hz"])
            if device is not None and target != device:
                raise SystemExit("The display configuration changed")
            device = target
            try:
                result = displayed(directory / "present.csv", report)
            except (OSError, ValueError) as error:
                raise SystemExit(f"Unqualified replay in {directory}. {error}") from error
            result["gui_over50"] = report["gui_lateness_ms"]["over50"]
            runs[mode].append(result)
            print(mode, result, flush=True)
            (args.out / "display.json").write_text(json.dumps(runs, indent=2), encoding="utf-8")
    quick, raster = runs["quick"], runs["widgets"]
    stable = all(x["late"] <= .02 * x["n"] for x in quick)
    improved = all(x["late"] <= .02 * x["n"] for x in raster) or (
        2 * sum(x["late"] for x in quick) <= sum(x["late"] for x in raster))
    stalls = sum(bool(x["gui_over50"]) for x in quick)
    verdict = stable and improved and stalls < 2
    print(f"Display timing gates met = {verdict}. Check raw traces, device, visuals and application latency separately.")
    return int(not verdict)


if __name__ == "__main__":
    raise SystemExit(main())
