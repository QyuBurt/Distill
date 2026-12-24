"""Finding a game's trailer and fetching it to a file (no Qt, so it is tested on its own). Addresses come from artsources.trailers (IGDB's YouTube ones,
then Steam's own videos). A YouTube address goes through yt-dlp, a direct video file is simply downloaded. The result is a temporary file: the Media tab
keeps it for the game (gamemedia.set_video) when Save is pressed, and throws it away if it isn't."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import artsources as art
from . import emumovies, ftpclient
from . import gamemedia as media
from . import ytdlp

MAX_BYTES = 400 * 1024 * 1024  # a trailer larger than this is not fetched
MIN_BYTES = 10 * 1024  # smaller than this is an error page, not a video
TEMP_PREFIX = "distill_trailer_"
Progress = Callable[[float | None, str], None]  # (fraction 0..1 or None when unknown, a line to show)


class TrailerError(Exception):
    """Something the player can read: it is shown as it is."""


def find(title: str, system: str, region: str = "", stem: str = "", state: art.State | None = None) -> list[str]:
    """Addresses of videos for a game, best first (never more than eight): the player's EmuMovies ones when a login is saved, then IGDB's
    trailers and Steam's. A site that can't be reached is left out, not an error."""
    out: list[str] = []
    if emumovies.credentials():
        try:
            out += [h.url for h in emumovies.find(title, system, region, stem)]
        except OSError:
            pass
    out += art.trailers(art.Query(title, system, region, stem), state)
    return list(dict.fromkeys(out))[:8]


def host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def label(url: str, n: int = 0) -> str:
    """A short name for a menu: 'Trailer 1 (YouTube)'."""
    h = host(url)
    if h.endswith("emumovies.com"):
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        tier = re.search(r"Video Snaps \((\w+)\)", path)
        where = "EmuMovies" + (f" {tier.group(1)}" if tier else "") + (", community" if "/Submissions/" in path else "")
        return where
    where = "YouTube" if h.endswith(("youtube.com", "youtu.be")) else "Steam" if "steam" in h else h
    return f"Trailer {n} ({where})" if n else where


def is_direct(url: str) -> bool:
    return Path(urllib.parse.urlsplit(url).path).suffix.lower() in media.VIDEO_SUFFIXES


def format_spec(ffmpeg: bool) -> str:
    """What to ask yt-dlp for: a 1080p-or-less video the player can play. With ffmpeg the best pieces are joined; without, one ready-made file."""
    if ffmpeg:
        return "bv*[height<=1080][vcodec^=avc1]+ba[acodec^=mp4a]/b[height<=1080][ext=mp4]/b[ext=mp4]/b[height<=1080]"
    return "b[height<=1080][ext=mp4]/b[ext=mp4]/b[height<=1080]"


def command(exe: Path, url: str, dest_dir: Path, ffmpeg: bool) -> list[str]:
    template = str(dest_dir / "trailer.%(ext)s")
    return [str(exe), "--newline", "--no-warnings", "--no-playlist", "--progress", "--progress-template",
            "download:dlp|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s",
            "--print", "after_move:dlpath|%(filepath)s", "--max-filesize", str(MAX_BYTES), "-f", format_spec(ffmpeg),
            *(["--merge-output-format", "mp4"] if ffmpeg else []), "-o", template, "--", url]


def make_temp() -> Path:
    return Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))


def is_temp(path: str | Path) -> bool:
    return Path(path).parent.name.startswith(TEMP_PREFIX)


def sweep(older_than_s: float = 86400.0, root: Path | None = None) -> int:
    """Remove fetched trailers that were never saved (left by a window closed without Save). Returns how many folders went."""
    root, gone = root or Path(tempfile.gettempdir()), 0
    try:
        for d in root.glob(TEMP_PREFIX + "*"):
            if d.is_dir() and time.time() - d.stat().st_mtime > older_than_s:
                shutil.rmtree(d, ignore_errors=True)
                gone += 1
    except OSError:
        pass
    return gone


def discard(path: str | Path) -> None:
    """Throw away a fetched trailer that was not kept (only ever a folder this module made)."""
    if is_temp(path):
        shutil.rmtree(Path(path).parent, ignore_errors=True)


def _checked(path: Path) -> Path:
    if path.suffix.lower() not in media.VIDEO_SUFFIXES:
        raise TrailerError(f"The trailer came as a {path.suffix or 'file'} the player can't use.")
    if not path.is_file() or path.stat().st_size < MIN_BYTES:
        raise TrailerError("The trailer didn't download properly.")
    return path


def _direct(url: str, dest_dir: Path, progress: Progress, stop: Callable[[], bool]) -> Path:
    suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    dest = dest_dir / f"trailer{suffix}"
    req = urllib.request.Request(url, headers={"User-Agent": art.rc.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as out:
            total = int(r.headers.get("Content-Length") or 0)
            if total > MAX_BYTES:
                raise TrailerError("That trailer is too large to keep.")
            done, last = 0, 0.0
            while chunk := r.read(256 * 1024):
                if stop():
                    raise TrailerError("Cancelled.")
                out.write(chunk)
                done += len(chunk)
                if done > MAX_BYTES:
                    raise TrailerError("That trailer is too large to keep.")
                if time.monotonic() - last > 0.2:
                    last = time.monotonic()
                    progress(done / total if total else None, f"Downloading the trailer... {done // (1024 * 1024)} MB")
    except TrailerError:
        raise
    except (OSError, ValueError) as exc:
        raise TrailerError(f"The trailer couldn't be downloaded ({exc}).") from None
    return _checked(dest)


def _ftp(url: str, dest_dir: Path, progress: Progress, stop: Callable[[], bool]) -> Path:
    dest = dest_dir / f"trailer{Path(urllib.parse.urlsplit(url).path).suffix.lower()}"
    try:
        with ftpclient.FtpStream(url, creds=emumovies.credentials()) as r, open(dest, "wb") as out:
            total = r.size or 0
            if total > MAX_BYTES:
                raise TrailerError("That video is too large to keep.")
            done, last = 0, 0.0
            while chunk := r.read(256 * 1024):
                if stop():
                    raise TrailerError("Cancelled.")
                out.write(chunk)
                done += len(chunk)
                if done > MAX_BYTES:
                    raise TrailerError("That video is too large to keep.")
                if time.monotonic() - last > 0.2:
                    last = time.monotonic()
                    progress(done / total if total else None, f"Downloading from EmuMovies... {done // (1024 * 1024)} MB")
    except TrailerError:
        raise
    except ftpclient.FtpError as exc:
        raise TrailerError(f"EmuMovies couldn't send it ({exc}).") from None
    except OSError as exc:
        raise TrailerError(f"The video couldn't be downloaded ({exc}).") from None
    return _checked(dest)


def _with_ytdlp(url: str, dest_dir: Path, progress: Progress, stop: Callable[[], bool], exe: Path | None, ffmpeg: bool | None) -> Path:
    exe = exe or ytdlp.find_exe()
    if not exe:
        raise TrailerError("YouTube trailers need yt-dlp. It is downloaded in Settings > Tools > Download tools.")
    cmd = command(exe, url, dest_dir, ytdlp.ffmpeg_found() if ffmpeg is None else ffmpeg)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                errors="replace", creationflags=ytdlp.SUBPROCESS_FLAGS)
    except OSError as exc:
        raise TrailerError(f"yt-dlp couldn't be started ({exc}).") from None
    path, last = None, ""
    for line in proc.stdout:
        if stop():
            proc.terminate()
            proc.wait()
            raise TrailerError("Cancelled.")
        if (p := ytdlp.parse_progress(line)) is not None:
            done, total, _speed = p
            progress(done / total if total else None, f"Downloading the trailer... {done // (1024 * 1024)} MB")
        elif (fp := ytdlp.final_path(line)) is not None:
            path = fp
        elif line.strip():
            last = line.strip()
    if proc.wait() != 0 or path is None:
        why = last.removeprefix("ERROR: ") if last else "yt-dlp found nothing to download"
        raise TrailerError(f"The trailer couldn't be fetched ({why}).")
    return _checked(path)


def download(url: str, dest_dir: Path, progress: Progress = lambda f, t: None, stop: Callable[[], bool] = lambda: False,
             exe: Path | None = None, ffmpeg: bool | None = None) -> Path:
    """Fetch one trailer into `dest_dir` and return its file. Raises TrailerError, with words the player can read, when it can't."""
    progress(None, "Starting the download...")
    if ftpclient.is_ftp(url):
        return _ftp(url, dest_dir, progress, stop)
    if is_direct(url):
        return _direct(url, dest_dir, progress, stop)
    return _with_ytdlp(url, dest_dir, progress, stop, exe, ffmpeg)
