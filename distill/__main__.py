"""Run with:  python -m distill   (or double-click Distill.pyw)."""
from __future__ import annotations

import sys


def run() -> int:
    if "--render-check" in sys.argv[1:]:
        # Use a disposable fixture before migration, tool installation or user data access.
        sys.argv.remove("--render-check")
        from devtools.render_check import main as render_check
        return render_check()

    from . import layout

    layout.migrate()  # first of all, for every way of starting: tidy an older layout into data/ and make the folders the program writes to
    if "--launch" in sys.argv[1:]:  # `Distill --launch game:<id>`: what a Sunshine entry runs. No window, no Qt, no first-start installs
        from .launcher import main as launch_main
        return launch_main(sys.argv[1:])
    from .bootstrap import ensure_dependencies, fatal, missing_qt_message
    from .layout import DATA_DIR

    if layout.PORTABLE and "--self-test" not in sys.argv and not layout.can_write(DATA_DIR):  # portable: there is nowhere else to save, so say so instead of losing things
        fatal(f"Distill can't save anything in its data folder:\n\n{DATA_DIR}\n\nEverything Distill keeps lives there, so changes made "
              "now would be lost. Move the Distill folder somewhere your account can write to (not Program Files), or, if Windows Security "
              "blocked it, allow Distill.exe under Controlled folder access.")
    ensure_dependencies()  # the first start of a source checkout installs PySide6 and py7zr
    try:
        from .app import main
    except ImportError as exc:
        if (exc.name or "").split(".")[0] != "PySide6":
            raise  # a real bug, not a missing dependency
        fatal(missing_qt_message(exc))
        return 1
    return main()


if __name__ == "__main__":
    sys.exit(run())
