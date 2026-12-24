"""Verify fresh copies of both strict Windows packages on a hardware-backed desktop.

The parent only needs standard Python. No Python or Qt installation is put
on the tested processes' search paths. The full window, settings and input
journeys still need manual acceptance in the target environment.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def check(source, folder, clip, output):
    if source.is_dir():
        shutil.copytree(source, folder)
    else:
        folder.mkdir()
        shutil.copyfile(source, folder / "Distill.exe")
    if (folder / "data").exists():
        raise ValueError("Use a pristine build without a profile")
    exe = folder / "Distill.exe"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
        ("PYTHON", "QT_", "QML", "QSG_", "VIRTUAL_ENV", "DISTILL_", "_PYI_"))}
    env.update(PATH=os.pathsep.join([str(Path(os.environ["SystemRoot"]) / "System32"), os.environ["SystemRoot"]]),
               LOCALAPPDATA=str(folder / "local"), APPDATA=str(folder / "roaming"), PIP_NO_INDEX="1")

    def run(label, *args, extra=None, expected=0):
        status = subprocess.run([str(exe), *map(str, args)], cwd=folder,
                                env={**env, **(extra or {})}, timeout=100).returncode
        if status != expected:
            raise RuntimeError(f"{folder.name} {label} exited {status}, expected {expected}")
        print(folder.name, label, "exit", status, flush=True)

    report = output / "self-test.txt"
    run("self-test", "--self-test", report)
    text = report.read_text(encoding="utf-8")
    if "RESULT: passed" not in text or "FAIL " in text:
        raise RuntimeError("Full self-test did not pass")
    for label, mode in (("quick", "quick"), ("widgets", "widgets"), ("software", "quick"), ("video", "quick")):
        out = output / label
        software = label == "software"
        args = ["--seconds", 15, "--video", clip] if label == "video" else ["--captures"]
        run(label, "--render-check", "--renderer", mode, "--out", out, *args,
            extra={"QSG_RHI_PREFER_SOFTWARE": "1"} if software else {}, expected=int(software))
        result = json.loads((out / "run.json").read_bytes())
        widgets = label in ("software", "widgets")
        if (result["backend"] == "Widgets") != widgets or not result["backend"]:
            raise RuntimeError(f"Unexpected backend for {label}")
        if result["interrupted"] or len(result["completions"]) != 1:
            raise RuntimeError(f"Incomplete replay for {label}")
        if label == "video":
            if not result["video_output"] or "RhiTextureHandle" not in result["media_handles"]:
                raise RuntimeError("Missing hardware video texture")
        elif len(list(out.glob("*.png"))) != 4:
            raise RuntimeError("Missing frames")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", type=Path, required=True, help="Folder containing Distill.exe and _internal")
    parser.add_argument("--onefile", type=Path, required=True, help="Single-file Distill.exe")
    parser.add_argument("--video", type=Path, required=True, help="Local H.264/AAC test clip")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "nt" or not (args.portable / "Distill.exe").is_file() or not args.onefile.is_file() or not args.video.is_file():
        parser.error("Provide Windows builds and a local test file on Windows")
    with tempfile.TemporaryDirectory(prefix="distill-build-check-") as temp:
        for label, source in (("portable", args.portable), ("onefile", args.onefile)):
            output = args.out.resolve() / label
            output.mkdir(exist_ok=False, parents=True)
            check(source.resolve(), Path(temp) / label, args.video.resolve(), output)


if __name__ == "__main__":
    main()
