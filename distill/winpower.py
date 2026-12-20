"""The few Windows calls attract mode needs, each behind a plain function that gives a safe answer anywhere else (and when a call fails):
is the computer on battery, keep the screen awake, is another program using the whole screen, and what a game pad is doing.
No Qt here. Tests replace `_win()` with a fake."""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
AC_OFFLINE = 0  # SYSTEM_POWER_STATUS.ACLineStatus: 0 on battery, 1 plugged in, 255 unknown
BUSY_STATES = (2, 3, 4)  # SHQueryUserNotificationState: QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]


class _PadState(ctypes.Structure):
    _fields_ = [("packet", wintypes.DWORD), ("buttons", wintypes.WORD), ("lt", ctypes.c_ubyte), ("rt", ctypes.c_ubyte),
                ("lx", ctypes.c_short), ("ly", ctypes.c_short), ("rx", ctypes.c_short), ("ry", ctypes.c_short)]


_xinput = None
_xinput_tried = False
_no_pad_until = 0.0  # XInputGetState is slow for empty slots; with no pad found it is not asked again for a while
NO_PAD_BACKOFF_S = 2.0


def _win():
    """ctypes.windll on Windows, None elsewhere."""
    return getattr(ctypes, "windll", None) if sys.platform == "win32" else None


def on_battery() -> bool:
    """True when the computer is running on its battery. Plugged in, a desktop, or not known: False (so the show runs in full)."""
    win = _win()
    if win is None:
        return False
    try:
        status = _PowerStatus()
        if not win.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return False
        return status.ACLineStatus == AC_OFFLINE
    except Exception:
        return False


def keep_awake(on: bool) -> bool:
    """Ask Windows not to sleep the screen (or let it again). Returns whether the call was made."""
    win = _win()
    if win is None:
        return False
    try:
        flags = ES_CONTINUOUS | ((ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else 0)
        win.kernel32.SetThreadExecutionState(flags)
        return True
    except Exception:
        return False


def foreign_fullscreen() -> bool:
    """Is another program using the whole screen (a full-screen game or video, a presentation)? The show then keeps out of the way."""
    win = _win()
    if win is None:
        return False
    try:
        state = ctypes.c_int(0)
        if win.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value in BUSY_STATES
    except Exception:
        return False


def _load_xinput():
    global _xinput, _xinput_tried
    if not _xinput_tried:
        _xinput_tried = True
        for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                _xinput = ctypes.WinDLL(name)
                break
            except Exception:
                continue
    return _xinput


def pad_state() -> tuple[int, int]:
    """(buttons, left stick x) of the first connected pad, or (0, 0) when there is none or this is not Windows. Buttons are the XInput bits."""
    if _win() is None:
        return 0, 0
    lib = _load_xinput()
    if lib is None:
        return 0, 0
    global _no_pad_until
    if time.monotonic() < _no_pad_until:
        return 0, 0
    try:
        for index in range(4):
            state = _PadState()
            if lib.XInputGetState(index, ctypes.byref(state)) == 0:
                return int(state.buttons), int(state.lx)
    except Exception:
        pass
    _no_pad_until = time.monotonic() + NO_PAD_BACKOFF_S
    return 0, 0
