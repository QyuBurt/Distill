"""Build the self-contained Attract demonstration, independently of the full Distill application."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    dest = args.out.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    if (root / "distill/local_keys.py").exists():
        raise SystemExit("Use a clean source folder without private configuration")
    import psutil  # noqa: F401
    from PySide6 import QtMultimedia, QtQml, QtQuick, QtWidgets  # noqa: F401

    cmd = [sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--windowed", "--clean",
           "--noupx", "--noconfirm", "--name", "Attract Demo", "--icon", str(root / "distill.ico"),
           "--distpath", str(dest), "--workpath", str(dest / "work"), "--specpath", str(dest / "spec"),
           "--paths", str(root), "--additional-hooks-dir", str(root / "devtools/hooks"),
           "--add-data", f"{root / 'distill/assets'}:distill/assets",
           "--add-data", f"{root / 'distill/ui/*.qml'}:distill/ui",
           str(root / "devtools/attract_demo.py")]
    subprocess.run(cmd, cwd=root, check=True)


if __name__ == "__main__":
    main()
