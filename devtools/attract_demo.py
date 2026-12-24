"""Single-purpose Windows Attract demo. Uses the same replay and presenter as Distill."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import render_check


def main():
    if "--renderer" not in sys.argv:
        sys.argv.extend(["--renderer", "quick"])
    if "--out" in sys.argv:
        return render_check.main()  # the automation contract, including fallback exit codes

    from PySide6.QtWidgets import QApplication, QMessageBox

    with tempfile.TemporaryDirectory(prefix="distill_demo_") as folder:
        sys.argv.extend(["--out", folder])
        if "--seconds" not in sys.argv:
            sys.argv.extend(["--seconds", "30"])
        code = render_check.main()
        result = json.loads((Path(folder) / "run.json").read_bytes())
    backend = result["backend"]
    fallback = result["requested"] == "quick" and backend == "Widgets"
    if not backend:
        message = "The demo ended before the graphics adapter could be confirmed."
    elif fallback:
        message = "Qt Quick was unavailable. Distill continued with the original Widgets renderer."
    elif backend == "Widgets":
        message = "The demo ran with the original Widgets renderer."
    else:
        message = "Qt Quick ran on " + " / ".join(backend.split(" / ")[:2]) + "."
    app = QApplication.instance()
    if app is not None:
        QMessageBox.information(None, "Distill | Attract", message + "\n\nNo library or settings were changed.")
    # Escape, moving the mouse and a click are normal ways to end an interactive demo.
    return 0 if result["interrupted"] and not fallback else code


if __name__ == "__main__":
    raise SystemExit(main())
