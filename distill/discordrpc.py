"""Discord Rich Presence ("Listening to Distill"), spoken straight to the Discord desktop app over its local pipe. No bot, no login, no
extra package: Discord must be running on this computer, and the app needs an Application ID (a free page at discord.com/developers).

Parts that need no Discord (tested): `encode_join` / `decode_join` (what a "Join" click carries, at most 128 bytes), `build_activity`
(the presence payload), `frame` / `read_frames` (the pipe's message format). `Presence` is the worker that connects, sends and listens;
it never raises into the app and quietly retries when Discord is not open.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

OP_HANDSHAKE, OP_FRAME, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 3, 4
LISTENING = 2  # the activity type that reads "Listening to <app>" and draws a progress bar
SECRET_MAX = 128  # bytes: Discord's limit for a join secret
MIN_GAP = 5.0  # seconds between two presence updates (Discord allows about one per 15 s per burst of five)
RETRY_SECONDS = 20.0  # how often to look for Discord when it is not open


# ---- what a click on "Join" carries --------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Join:
    kind: str       # "y" a YouTube track, "k" a khinsider page
    ref: str        # the video id, or the khinsider address without "https://downloads.khinsider.com"
    start_ms: int   # when position 0 was (wall clock, ms) for a track that was playing; 0 when it was paused
    pos_ms: int     # where a paused track was (0 when it was playing)
    title: str = ""
    artist: str = ""

    def position(self, now_ms: int | None = None) -> int:
        """Where the track is now, in ms."""
        if self.start_ms:
            return max(0, int(now_ms if now_ms is not None else time.time() * 1000) - self.start_ms)
        return max(0, self.pos_ms)

    @property
    def url(self) -> str:
        if self.kind == "y":
            return "ytstream:" + self.ref
        return "https://downloads.khinsider.com" + self.ref


KHI = "https://downloads.khinsider.com"


def _clip(text: str, room: int) -> str:
    """`text` cut to at most `room` bytes of UTF-8 (never in the middle of a character), with '|' (our separator) taken out."""
    text = text.replace("|", "/").replace("\n", " ").strip()
    return text.encode("utf-8")[:max(0, room)].decode("utf-8", "ignore")


def encode_join(url: str, title: str, artist: str, position_ms: int, playing: bool, now_ms: int | None = None) -> str:
    """The secret for a track, or '' when it cannot be shared (a file on this computer, an address too long to fit)."""
    if url.startswith("ytstream:"):
        kind, ref = "y", url[len("ytstream:"):]
    elif url.startswith(KHI + "/"):
        kind, ref = "k", url[len(KHI):]
    else:
        return ""
    if not ref or "|" in ref:
        return ""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    when = str(now - max(0, int(position_ms))) if playing else "=" + str(max(0, int(position_ms)))
    head = f"{kind}|{ref}|{when}|"
    room = SECRET_MAX - len(head.encode("utf-8")) - 1  # one byte for the '|' between title and artist
    if room < 0:
        return ""
    t = _clip(title, min(room, 70))
    a = _clip(artist, room - len(t.encode("utf-8")))
    return head + t + "|" + a


def decode_join(secret: str) -> Join | None:
    """What encode_join made, or None for anything else (a stranger's secret is never trusted beyond its shape)."""
    parts = str(secret or "").split("|", 4)
    if len(parts) != 5 or len(secret.encode("utf-8", "ignore")) > SECRET_MAX:
        return None
    kind, ref, when, title, artist = parts
    if kind == "y":
        if not (6 <= len(ref) <= 20) or not all(c.isalnum() or c in "-_" for c in ref):
            return None
    elif kind == "k":
        if not ref.startswith("/game-soundtracks/album/") or ".." in ref or "\\" in ref or " " in ref:
            return None
    else:
        return None
    try:
        if when.startswith("="):
            start, pos = 0, int(when[1:])
        else:
            start, pos = int(when), 0
    except ValueError:
        return None
    if start < 0 or pos < 0:
        return None
    return Join(kind, ref, start, pos, title, artist)


# ---- the presence ----------------------------------------------------------------------------------------------------------------------
def _two(text: str, fallback: str) -> str:
    """Discord wants 2 to 128 characters in a line."""
    text = (text or "").strip() or fallback
    return (text if len(text) >= 2 else text + " ")[:128]


def build_activity(title: str, artist: str, album: str, art_url: str, position_ms: int, duration_ms: int, playing: bool,
                   secret: str = "", party_id: str = "", now_ms: int | None = None) -> dict:
    """The SET_ACTIVITY payload: track as the first line, artist (else album) as the second, the cover when it has a public address,
    a progress bar while playing, and a Join button when `secret` is given."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    act: dict = {"type": LISTENING, "details": _two(title, "Unknown track"), "state": _two(artist or album, "Distill")}
    assets: dict = {}
    if art_url.startswith("https://") and len(art_url) <= 256:
        assets["large_image"] = art_url
    if album:
        assets["large_text"] = _two(album, "Distill")
    if not playing:
        assets["small_text"] = "Paused"
    if assets:
        act["assets"] = assets
    if playing:
        start = (now - max(0, position_ms)) // 1000
        stamps = {"start": start}
        if duration_ms > 0:
            stamps["end"] = start + duration_ms // 1000
        act["timestamps"] = stamps
    if secret:
        act["party"] = {"id": party_id or "distill", "size": [1, 10]}
        act["secrets"] = {"join": secret}
    return act


# ---- the pipe --------------------------------------------------------------------------------------------------------------------------
def frame(op: int, payload: dict) -> bytes:
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return struct.pack("<II", op, len(data)) + data


def read_frames(buffer: bytearray) -> list[tuple[int, dict]]:
    """Every whole message at the front of `buffer` (which loses them); a partial one stays for the next read."""
    out: list[tuple[int, dict]] = []
    while len(buffer) >= 8:
        op, size = struct.unpack("<II", bytes(buffer[:8]))
        if size > 1 << 20:  # nonsense: drop everything rather than wait for a megabyte that never comes
            buffer.clear()
            break
        if len(buffer) < 8 + size:
            break
        body = bytes(buffer[8:8 + size])
        del buffer[:8 + size]
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except ValueError:
            data = {}
        out.append((op, data if isinstance(data, dict) else {}))
    return out


class _Pipe:
    """One connection to Discord: a named pipe on Windows, a unix socket elsewhere."""

    def __init__(self) -> None:
        self._f = None
        self._s: socket.socket | None = None

    def open(self) -> bool:
        for n in range(10):
            try:
                if os.name == "nt":
                    self._f = open(rf"\\?\pipe\discord-ipc-{n}", "r+b", buffering=0)
                    return True
                for base in (os.environ.get("XDG_RUNTIME_DIR"), os.environ.get("TMPDIR"), "/tmp"):
                    if not base:
                        continue
                    for sub in ("", "app/com.discordapp.Discord/", "snap.discord/"):
                        path = f"{base}/{sub}discord-ipc-{n}"
                        if os.path.exists(path):
                            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                            s.settimeout(0.3)
                            s.connect(path)
                            self._s = s
                            return True
            except OSError:
                continue
        return False

    def send(self, data: bytes) -> None:
        if self._f is not None:
            self._f.write(data)
        elif self._s is not None:
            self._s.settimeout(5)
            self._s.sendall(data)
        else:
            raise OSError("not connected")

    def recv(self) -> bytes:
        """Whatever has arrived (b'' when nothing has yet). Raises OSError when Discord has gone."""
        if self._f is not None:
            import ctypes
            from ctypes import wintypes
            import msvcrt
            avail = wintypes.DWORD(0)
            handle = msvcrt.get_osfhandle(self._f.fileno())
            if not ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                raise OSError("pipe closed")  # (a read would block the writer on the same handle: so it only reads what is there)
            return self._f.read(avail.value) if avail.value else b""
        if self._s is not None:
            self._s.settimeout(0.2)
            try:
                data = self._s.recv(65536)
            except socket.timeout:
                return b""
            if not data:
                raise OSError("socket closed")
            return data
        raise OSError("not connected")

    def close(self) -> None:
        for c in (self._f, self._s):
            try:
                if c is not None:
                    c.close()
            except OSError:
                pass
        self._f = self._s = None


def register_launch(client_id: str, command: str) -> bool:
    """Tell Windows what to run for discord-<id>:// so a friend's Join can start Distill when it is closed. True when it was written
    (or already was). Other systems: False (Discord's own launch from a running app still works)."""
    if os.name != "nt" or not client_id.isdigit():
        return False
    try:
        import winreg
        key = rf"Software\Classes\discord-{client_id}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, f"URL:Run game {client_id} protocol")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + r"\DefaultIcon") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, command.split('" ')[0].strip('"'))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + r"\shell\open\command") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, command)
        return True
    except OSError:
        return False


def launch_command(app_dir: Path) -> str:
    """What starts Distill: the program itself when it is the built one, else pythonw and Distill.pyw."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.is_file() else exe}" "{app_dir / "Distill.pyw"}"'


class Presence:
    """Keeps one presence on Discord. `set(activity)` / `clear()` are cheap and may be called often: the worker sends only the newest,
    no faster than MIN_GAP. Joins arrive through `take_joins()`. `status` says in words how it is going."""

    def __init__(self) -> None:
        self.client_id = ""
        self.status = "Off"
        self._lock = threading.Lock()
        self._want: dict | None = None
        self._dirty = False
        self._joins: list[str] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._last_sent = 0.0

    def start(self, client_id: str) -> None:
        client_id = (client_id or "").strip()
        if not client_id.isdigit():
            self.stop()
            self.status = "Needs a Discord Application ID (numbers only)."
            return
        if self._thread is not None and self._thread.is_alive() and client_id == self.client_id:
            return
        self.stop()
        self.client_id = client_id
        self._stop.clear()
        self.status = "Looking for Discord..."
        self._thread = threading.Thread(target=self._run, name="discord-presence", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        t, self._thread = self._thread, None
        if t is not None and t.is_alive():
            t.join(timeout=2)
        self.status = "Off"

    def set(self, activity: dict | None) -> None:
        with self._lock:
            self._want, self._dirty = activity, True
        self._wake.set()

    def clear(self) -> None:
        self.set(None)

    def take_joins(self) -> list[str]:
        with self._lock:
            out, self._joins = self._joins, []
        return out

    # ---- worker -----------------------------------------------------------------------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            pipe = _Pipe()
            try:
                if not pipe.open():
                    self.status = "Discord is not open."
                    self._stop.wait(RETRY_SECONDS)
                    continue
                self._session(pipe)
            except OSError:
                self.status = "Lost Discord. Trying again."
            except Exception as exc:  # nothing here may ever reach the app
                self.status = f"Discord presence stopped: {exc}"
            finally:
                pipe.close()
            self._stop.wait(5)

    def _session(self, pipe: _Pipe) -> None:
        pipe.send(frame(OP_HANDSHAKE, {"v": 1, "client_id": self.client_id}))
        buf = bytearray()
        ready = False
        deadline = time.monotonic() + 10
        while not self._stop.is_set():
            data = pipe.recv()
            if data:
                buf.extend(data)
            for op, msg in read_frames(buf):
                if op == OP_PING:
                    pipe.send(frame(OP_PONG, msg))
                elif op == OP_CLOSE:
                    raise OSError(str(msg.get("message") or "Discord closed the connection"))
                elif msg.get("evt") == "READY":
                    ready = True
                    self.status = "Connected to Discord."
                    pipe.send(frame(OP_FRAME, {"cmd": "SUBSCRIBE", "evt": "ACTIVITY_JOIN", "nonce": uuid.uuid4().hex}))
                    with self._lock:
                        self._dirty = True  # whatever is playing goes up now
                elif msg.get("evt") == "ACTIVITY_JOIN":
                    secret = (msg.get("data") or {}).get("secret")
                    if isinstance(secret, str):
                        with self._lock:
                            self._joins.append(secret)
                elif msg.get("evt") == "ERROR" or (msg.get("data") or {}).get("code"):
                    self.status = f"Discord said: {(msg.get('data') or {}).get('message', 'an error')}"
            if not ready:
                if time.monotonic() > deadline:
                    raise OSError("Discord did not answer")
                time.sleep(0.1)
                continue
            self._send_if_due(pipe)
            self._wake.wait(0.25)
            self._wake.clear()

    def _send_if_due(self, pipe: _Pipe) -> None:
        with self._lock:
            if not self._dirty or time.monotonic() - self._last_sent < MIN_GAP:
                return
            want, self._dirty = self._want, False
        self._last_sent = time.monotonic()
        pipe.send(frame(OP_FRAME, {"cmd": "SET_ACTIVITY", "nonce": uuid.uuid4().hex,
                                   "args": {"pid": os.getpid(), "activity": want}}))
        if want is None:
            self.status = "Connected to Discord."
        else:
            self.status = "Showing what you're playing."


def new_party_id() -> str:
    return "distill-" + uuid.uuid4().hex[:12]
