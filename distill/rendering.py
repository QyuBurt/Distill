"""Which way the windows are put on screen: through the graphics card, or by the CPU alone.

Qt Widgets draws every widget into a plain in-memory picture (the raster engine) and then hands that picture to the system. By
default the hand-over is the old one: a copy through GDI, which is not tied to the screen's refresh, so frames land when they land.
Qt can instead composite and present the window on the GPU (QRhi: Direct3D 11 on Windows) through a swap chain that waits for the
refresh. That is what this module switches on, for every window of the app at once, without touching a single paintEvent:

    QT_WIDGETS_RHI=1                    the top-level windows are flushed through QRhi
    QT_WIDGETS_RHI_BACKEND=d3d11        ... on Direct3D 11 (the safest backend on Windows; no OpenGL driver involved)

Both are read when the first window is made, so `apply()` has to run before the QApplication exists. That is also why this file does
not import Qt, and why it reads the saved choice straight from the settings file instead of through the settings page.

A graphics driver that cannot do this must never lock anyone out of the program. So the GPU path is a trial: `begin_trial()` leaves a
marker file, `confirm()` removes it once the window has been up for a few seconds (or the program is closed cleanly). A start that
finds the marker still there knows the last GPU start crashed or hung; it runs in software, saves "software" as the choice and keeps
a note saying why, which the Settings page shows. Picking Automatic or GPU again there clears the note and tries once more.

Choice, strongest first: the environment variable DISTILL_RENDER (auto / gpu / software), the saved setting (Settings > General >
Graphics), then Automatic: the GPU path on Windows, software everywhere else and whenever there is no real screen (tests, CI).
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field

from .layout import CONFIG_DIR

MODES = ("auto", "gpu", "software")
SETTING_KEY = "render_mode"  # the key under "values" in the settings file (ui/persist.py stores every option there)
ENV_VAR = "DISTILL_RENDER"
SETTINGS_FILE = CONFIG_DIR / "distill_settings.json"  # the same file as ui/persist.SETTINGS_FILE (tests/test_rendering.py checks the name)
TRIAL_FILE = CONFIG_DIR / ".gpu-trial"  # present while a GPU start has not yet proved itself
FAILED_FILE = CONFIG_DIR / ".gpu-failed"  # present after one did not: holds the reason for the Settings page
CONFIRM_AFTER_MS = 5000  # a window that has been up this long without crashing has proved the GPU path

BACKENDS = {"win32": "d3d11"}  # the backend QRhi is asked for, per platform; others stay on software unless GPU is chosen by hand
HEADLESS_PLATFORMS = ("offscreen", "minimal", "minimalegl", "vnc", "linuxfb")  # no real screen: nothing to present to


@dataclass(frozen=True)
class Plan:
    use_gpu: bool
    backend: str  # "" = Qt's own default for the platform
    reason: str  # one plain sentence, for the log and the Settings page
    requested: str = "auto"  # what was asked for (it differs from use_gpu when a fallback happened)
    env: dict[str, str] = field(default_factory=dict)  # what apply() sets

    @property
    def label(self) -> str:
        if not self.use_gpu:
            return "software (CPU)"
        return {"d3d11": "GPU (Direct3D 11)", "d3d12": "GPU (Direct3D 12)", "opengl": "GPU (OpenGL)", "metal": "GPU (Metal)",
                "vulkan": "GPU (Vulkan)"}.get(self.backend, "GPU")


def _setting_from_file() -> str:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        value = data.get("values", {}).get(SETTING_KEY, "auto") if isinstance(data, dict) else "auto"
    except (OSError, ValueError, AttributeError):
        return "auto"
    return value if value in MODES else "auto"


def saved_mode() -> str:
    return _setting_from_file()


def _save_mode(mode: str) -> None:
    """Write the choice back (only ever used to demote to software after a failed start). Everything else in the file is left as it is."""
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8")) if SETTINGS_FILE.exists() else {}
        if not isinstance(data, dict):
            return
        values = data.get("values")
        if not isinstance(values, dict):
            values = data["values"] = {}
        values[SETTING_KEY] = mode
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
    except (OSError, ValueError):
        pass


def decide(requested: str, platform: str, headless: bool, failed: bool, forced: bool = False) -> Plan:
    """The plan for this start. Pure: every input is an argument, so every case can be tested.

    `requested`  the setting ("auto", "gpu", "software"); `forced` says it came from DISTILL_RENDER, which also overrides a past failure.
    `failed`     the last GPU start did not finish (see begin_trial).
    """
    requested = requested if requested in MODES else "auto"
    if headless:
        return Plan(False, "", "There is no screen to present to (offscreen platform).", requested)
    if failed and not forced:  # before the "chosen" case: a failure demotes the saved choice to software, and the reason should still be the failure
        return Plan(False, "", "GPU rendering did not start last time, so Distill is using software rendering. Pick Automatic or GPU to try again.", requested)
    if requested == "software":
        return Plan(False, "", "Software rendering was chosen." if not forced else f"Software rendering was chosen with {ENV_VAR}.", requested)
    backend = BACKENDS.get(platform, "")
    if requested == "auto" and not backend:
        return Plan(False, "", "Automatic uses software rendering on this system.", requested)
    env = {"QT_WIDGETS_RHI": "1"}
    if backend:
        env["QT_WIDGETS_RHI_BACKEND"] = backend
    why = "GPU rendering was chosen." if requested == "gpu" else "Automatic: windows are presented through the graphics card."
    return Plan(True, backend, why, requested, env)


def _read_failure() -> str:
    try:
        return FAILED_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def failure_note() -> str:
    """Why the last GPU start was given up on, or "" (for the Settings page)."""
    return _read_failure()


def clear_failure() -> None:
    """The person picked a mode again: forget the old failure so the GPU path is tried afresh."""
    try:
        FAILED_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _settle_unfinished_trial() -> bool:
    """A trial marker left over from the last start means that start never proved itself: turn it into a failure note and demote the
    saved choice to software. Returns True when the last GPU start failed (now or earlier and not yet cleared)."""
    if TRIAL_FILE.exists():
        try:
            detail = TRIAL_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            detail = ""
        try:
            FAILED_FILE.write_text(f"The last start with {detail or 'GPU rendering'} did not finish.", encoding="utf-8")
            TRIAL_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        _save_mode("software")  # the Settings page then shows what is really in use, and picking GPU again is the retry
        return True
    return FAILED_FILE.exists()


def plan_for_start(environ=os.environ, platform: str | None = None) -> Plan:
    """Work out this start's plan from the environment and the files. Call once, before QApplication is created."""
    platform = platform or sys.platform
    qpa = environ.get("QT_QPA_PLATFORM", "").split(":")[0].lower()
    headless = qpa in HEADLESS_PLATFORMS
    override = environ.get(ENV_VAR, "").strip().lower()
    forced = override in MODES
    failed = _settle_unfinished_trial() if not headless else False
    requested = override if forced else _setting_from_file()
    return decide(requested, platform, headless, failed, forced)


def apply(plan: Plan, environ=os.environ) -> None:
    """Put the plan into the environment (before QApplication). Software clears the switches so a stray variable cannot turn the GPU path on."""
    if plan.use_gpu:
        for key, value in plan.env.items():
            environ[key] = value
    else:
        environ.pop("QT_WIDGETS_RHI", None)
        environ.pop("QT_WIDGETS_RHI_BACKEND", None)


def begin_trial(plan: Plan) -> bool:
    """Leave the marker for a GPU start (call once the program is sure to build its window). True when there is a trial to confirm."""
    if not plan.use_gpu:
        return False
    try:
        TRIAL_FILE.parent.mkdir(parents=True, exist_ok=True)
        TRIAL_FILE.write_text(plan.label, encoding="utf-8")
        return True
    except OSError:
        return False  # cannot record it, so cannot recover from it either: run without the marker rather than not at all


def confirm() -> None:
    """The window has proved itself: take the marker away."""
    try:
        TRIAL_FILE.unlink(missing_ok=True)
    except OSError:
        pass


_current: Plan | None = None


def current() -> Plan | None:
    """The plan this session started with (None before start-up)."""
    return _current


def start(environ=os.environ, platform: str | None = None) -> Plan:
    """plan_for_start + apply, remembered for current(). The one call app.main() makes before the QApplication."""
    global _current
    _current = plan = plan_for_start(environ, platform)
    apply(plan, environ)
    return plan


def session_text() -> str:
    """'This session: GPU (Direct3D 11).' for the Settings page."""
    plan = _current
    return f"This session: {plan.label}." if plan else ""
