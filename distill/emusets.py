"""EmuMovies' art sets and manuals, taken a platform at a time. No Qt here.

Art is not on the server game by game: each platform has ONE zip for each kind of picture (as the real folders show), e.g.
    /Official/Artwork/Sega Dreamcast/Sega Dreamcast (Boxes-2D)(ReDump)(EM 2.1).zip            275 MB, every box
    /Official/Artwork/Sega Dreamcast/Sega Dreamcast - Europe (Discs)(Robin55 1.0).zip          94 MB, the European discs
so a set is downloaded whole (resuming if it was cut short), the player's games are matched against the names inside it, only the matches are
taken out and kept, and the rest is never extracted. The zip itself is then deleted, or kept (the `keep` choice) so that games added later are
matched against it without downloading again. Manuals are the other way round: one PDF per game, in folders of the platform's regions
    /Official/Game Manuals/Sega Dreamcast (Game Manuals)(ReDump)(EM 2.1)/Sega Dreamcast - Europe (Game Manuals)(ReDump)(EM 2.1)/AeroWings (Europe) (En,Fr,De).pdf
so the platform's folders are read once, the games matched, and just those PDFs downloaded.

Names inside the zips are matched the way video names are (emumovies.NameIndex): the game's own file name first, then its title with the
(Region) and [tags] set aside, then a very close one. Network access is passed in so all of this is tested without the network.
"""
from __future__ import annotations

import re
import shutil
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import emumovies as em
from . import ftpclient
from . import gamemedia as mm

ART_ROOT = "/Official/Artwork"
MANUAL_ROOT = "/Official/Game Manuals"
SET_KINDS = {"boxes-2d": "cover", "disc": "disc", "discs": "disc", "cartridge": "cart", "cartridges": "cart", "cart": "cart", "carts": "cart", "logos": "logo", "logo": "logo", "clear logos": "logo", "game logos": "logo", "game logos-clear": "logo"}  # the (Tag) in a zip's name -> what it holds
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
MAX_IMAGE = 12 * 1024 * 1024  # a picture bigger than this inside a set is left alone
CHUNK = 256 * 1024
KIND_WORDS = {"cover": "boxes", "disc": "discs", "cart": "cartridges", "logo": "logos"}
_TAG = re.compile(r"\(([^)]*)\)")


class Stopped(Exception):
    """The run was stopped while a download was going; what was fetched so far is kept, to carry on from next time."""


@dataclass(slots=True)
class SetFile:
    kind: str  # 'cover' | 'disc' | 'cart'
    name: str
    path: str  # on the server
    size: int
    region: str = ""  # '' for a set of every region


@dataclass(slots=True)
class SetItem:
    kind: str  # what is wanted: 'cover' | 'disc' | 'cart' (manuals: 'manual')
    key: str  # what the game's pictures are kept under
    gid: str
    name: str
    system: str
    region: str = ""
    stem: str = ""  # the game's own file name without its extension
    job: Any = None  # whatever the caller wants handed back


# ---- what is on the server ----------------------------------------------------------------------------------------------
def parse_set_name(name: str) -> tuple[str, str] | None:
    """(kind, region) for a set's zip name, or None when it isn't one of the kinds used here (logos, 3D boxes... are left alone)."""
    if not name.lower().endswith(".zip"):
        return None
    stem = name[:-4]
    kind = next((SET_KINDS[t.strip().casefold()] for t in _TAG.findall(stem) if t.strip().casefold() in SET_KINDS), None)
    if kind is None:
        return None
    head = _TAG.sub(" ", stem)
    region = head.split(" - ", 1)[1].strip() if " - " in head else ""
    return kind, region


def _region_rank(region: str) -> int:
    if not region:
        return -1  # a set of every region goes first
    r = region.casefold()
    return em.REGION_ORDER.index(r) if r in em.REGION_ORDER else len(em.REGION_ORDER)


def art_sets(session: em.Session, system: str) -> list[SetFile]:
    """The art zips EmuMovies has for a platform (boxes, discs, cartridges), the best regions first."""
    platforms = [n for n, is_dir, _s in session.listing(ART_ROOT) if is_dir]
    folder = em.system_folder(system, platforms)
    if not folder:
        return []
    out = []
    for name, is_dir, size in session.listing(f"{ART_ROOT}/{folder}"):
        parsed = None if is_dir else parse_set_name(name)
        if parsed:
            out.append(SetFile(parsed[0], name, f"{ART_ROOT}/{folder}/{name}", size or 0, parsed[1]))
    return sorted(out, key=lambda f: (_region_rank(f.region), f.name.casefold()))


# ---- the sets kept on this computer ------------------------------------------------------------------------------------
def cache_dir() -> Path:
    d = mm._dir().parent / "emusets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(text: str) -> str:
    return re.sub(r"[^\w.() -]+", "_", text).strip() or "_"


def cache_path(system: str, name: str) -> Path:
    return cache_dir() / _slug(system) / _slug(name)


def cached_sets(system: str) -> list[tuple[SetFile, Path]]:
    """The finished zips kept for a platform (a download that was cut short is not one: it has no .ok beside it)."""
    folder = cache_dir() / _slug(system)
    out = []
    if folder.is_dir():
        for zp in sorted(folder.glob("*.zip"), key=lambda p: p.name.casefold()):
            parsed = parse_set_name(zp.name)
            if parsed and zp.with_name(zp.name + ".ok").is_file():
                out.append((SetFile(parsed[0], zp.name, "", zp.stat().st_size, parsed[1]), zp))
    return sorted(out, key=lambda t: (_region_rank(t[0].region), t[0].name.casefold()))


def forget(zip_path: Path) -> None:
    zip_path.unlink(missing_ok=True)
    zip_path.with_name(zip_path.name + ".ok").unlink(missing_ok=True)
    zip_path.with_name(zip_path.name + ".part").unlink(missing_ok=True)


# ---- downloading --------------------------------------------------------------------------------------------------------
def download(path: str, dest: Path, size: int, progress: Callable[[int, int], None], stop: Callable[[], bool],
             creds: tuple[str, str] | None = None, wait: Callable[[], None] | None = None) -> Path:
    """A file from the server into `dest`, carrying on from a half-finished download when there is one. Raises Stopped when `stop()` (the part is
    kept), ftpclient.FtpError when the server can't be reached or sends it short."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    if size and have > size:
        part.unlink(missing_ok=True)
        have = 0
    url = em.url_for(path)
    try:
        stream = ftpclient.FtpStream(url, rest=have, creds=creds)
    except ftpclient.FtpError as exc:
        if not have or exc.permanent:
            raise
        part.unlink(missing_ok=True)  # (this server can't resume: from the start)
        have = 0
        stream = ftpclient.FtpStream(url, creds=creds)
    with stream:
        if have and getattr(stream, "status", 206) != 206:
            have = 0
        total = size or getattr(stream, "size", 0) or 0
        done, last = have, 0.0
        with open(part, "ab" if have else "wb") as out:
            while chunk := stream.read(CHUNK):
                if wait is not None:
                    wait()
                if stop():
                    raise Stopped()
                out.write(chunk)
                done += len(chunk)
                if time.monotonic() - last > 0.25:
                    last = time.monotonic()
                    progress(done, total)
    if total and done < total:
        raise ftpclient.FtpError("the download was cut short")
    part.replace(dest)
    return dest


# ---- art sets -----------------------------------------------------------------------------------------------------------
def store_art(key: str, stem: str, data: bytes) -> bool:
    """Keep a disc or cartridge picture for a game as a fetched one (not the player's own: it can be replaced by a later fetch). Never over a picture
    already there, or one the player turned off."""
    if stem not in ("disc", "cart", "logo") or mm.art_state(key, stem) != "none":
        return False
    try:
        mm.check_image(data)
        mm._write_picture(mm._art_marker(key, stem, mm.ART_EXT[stem]), data)
    except mm.MediaError:
        return False
    return True


def import_zip(zip_path: Path, items: list[SetItem], store: Callable[[SetItem, bytes], bool], stop: Callable[[], bool]) -> list[SetItem]:
    """Match the games against the pictures in a zip and keep those that match; returns the games that got one. Raises zipfile.BadZipFile for a damaged zip."""
    found: list[SetItem] = []
    with zipfile.ZipFile(zip_path) as zf:
        members: dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            base = info.filename.rsplit("/", 1)[-1]
            if not info.is_dir() and base.lower().endswith(IMAGE_EXT) and 0 < info.file_size <= MAX_IMAGE:
                members.setdefault(base, info)
        index = em.NameIndex([(n, None) for n in members], IMAGE_EXT)
        for item in items:
            if stop():
                break
            hit = index.choose(item.name, item.region, item.stem)
            if hit is not None and store(item, zf.read(members[hit[0]])):
                found.append(item)
    return found


def fetch_art_sets(items: list[SetItem], keep: bool, stop: Callable[[], bool], store: Callable[[SetItem, bytes], bool],
                   on_found: Callable[[SetItem], None], on_phase: Callable[[str], None] = lambda text: None,
                   wait: Callable[[], None] | None = None, creds: tuple[str, str] | None = None, connect=None,
                   on_transfer: Callable[[str, str, str], None] = lambda system, kind, text: None) -> None:
    """Take what the sets have for the games. Platform by platform: first the zips already kept here, then (for what is still missing) the zips on
    EmuMovies that are not kept yet, downloaded whole, matched, and deleted again unless `keep`. `on_found(item)` is told of each game given a
    picture; games it has none for are simply left (the caller looks for them another way). `on_transfer(platform, kind, words)` says how a download or
    match is going, for the window that lists what is happening where ('' when it is over). A platform whose set can't be fetched is skipped."""
    creds = creds or em.credentials()
    by_system: dict[str, list[SetItem]] = {}
    for item in items:
        by_system.setdefault(item.system, []).append(item)
    for system in sorted(by_system, key=str.casefold):
        if stop():
            return
        pending: dict[str, list[SetItem]] = {}
        for item in by_system[system]:
            pending.setdefault(item.kind, []).append(item)
        done_zips: set[str] = set()

        def use(zip_path: Path, kind: str) -> None:
            got = import_zip(zip_path, pending[kind], store, stop)
            for item in got:
                on_found(item)
            gone = {id(i) for i in got}
            pending[kind] = [i for i in pending[kind] if id(i) not in gone]

        for sf, zp in cached_sets(system):  # (kept from an earlier run: nothing to download)
            if stop():
                return
            if pending.get(sf.kind):
                try:
                    use(zp, sf.kind)
                except (zipfile.BadZipFile, OSError):
                    forget(zp)  # damaged: it is fetched again below
                    continue
            done_zips.add(sf.name)
        if not creds or not any(pending.values()):
            continue
        on_phase(f"Reading the EmuMovies art list for {system or 'games without a platform'}...")
        try:
            with em.Session(creds, connect) as session:
                available = art_sets(session, system)
        except OSError:
            on_phase("")
            continue
        for sf in available:
            if stop():
                return
            if sf.name in done_zips or not pending.get(sf.kind):
                continue
            dest = cache_path(system, sf.name)
            words = f"{system} {KIND_WORDS.get(sf.kind, sf.kind)}" + (f" ({sf.region})" if sf.region else "")

            shown = sf.kind if sf.kind in ("cover", "logo") else "disc"  # (a cartridge set is listed with the discs)

            def progress(done: int, total: int, words=words, shown=shown) -> None:
                on_phase(f"Downloading {words}: {done >> 20} of {total >> 20} MB" if total else f"Downloading {words}: {done >> 20} MB")
                on_transfer(system, shown, f"Downloading the set: {done >> 20} of {total >> 20} MB" if total else f"Downloading the set: {done >> 20} MB")

            try:
                on_transfer(system, shown, "Starting the download...")
                download(sf.path, dest, sf.size, progress, stop, creds, wait)
                dest.with_name(dest.name + ".ok").write_text("ok", encoding="utf-8")
                on_phase(f"Matching {words}...")
                on_transfer(system, shown, "Matching your games against it...")
                use(dest, sf.kind)
            except Stopped:
                return
            except zipfile.BadZipFile:
                forget(dest)
            except OSError:
                continue  # (cut short or unreachable: what was downloaded is kept to carry on from next time)
            finally:
                on_transfer(system, shown, "")
                if not keep and dest.with_name(dest.name + ".ok").is_file():
                    forget(dest)
            done_zips.add(sf.name)
        on_phase("")


def kept_logo(key: str, system: str, name: str) -> bool:
    """Take a game's logo from a logo set kept on this computer. Nothing is downloaded."""
    for sf, zp in cached_sets(system):
        if sf.kind != "logo":
            continue
        try:
            if import_zip(zp, [SetItem("logo", key, key, name, system)], lambda item, data: store_art(item.key, "logo", data), lambda: False):
                return True
        except (zipfile.BadZipFile, OSError):
            continue
    return False


# ---- manuals ------------------------------------------------------------------------------------------------------------
def note_miss(stem: str, key: str) -> None:
    """Remember (for a week) that nothing was found for the game, so it isn't looked for again at once."""
    try:
        (mm._dir() / f"{stem}_{key}.miss").write_text(mm.MISS_MARK, encoding="utf-8")
    except OSError:
        pass


def manual_files(session: em.Session, system: str) -> dict[str, tuple[str, int | None]]:
    """{file name: (path, size)} for every manual EmuMovies has for a platform, from its folder and the folders of its regions inside it."""
    platforms = [n for n, is_dir, _s in session.listing(MANUAL_ROOT) if is_dir]
    folder = em.system_folder(system, platforms)
    if not folder:
        return {}
    base = f"{MANUAL_ROOT}/{folder}"
    out: dict[str, tuple[str, int | None]] = {}
    entries = session.listing(base)
    subs = sorted((n for n, is_dir, _s in entries if is_dir), key=lambda n: (_region_rank(n.split(" - ", 1)[1].split("(")[0].strip() if " - " in n else ""), n.casefold()))
    for n, is_dir, size in entries:
        if not is_dir and n.lower().endswith(".pdf"):
            out.setdefault(n, (f"{base}/{n}", size))
    for sub in subs:
        for n, is_dir, size in session.listing(f"{base}/{sub}"):
            if not is_dir and n.lower().endswith(".pdf"):
                out.setdefault(n, (f"{base}/{sub}/{n}", size))
    return out


def fetch_manuals(items: list[SetItem], stop: Callable[[], bool], on_result: Callable[[SetItem, str], None], *,
                  on_begin: Callable[[SetItem], None] = lambda item: None, on_phase: Callable[[str], None] = lambda text: None,
                  wait: Callable[[], None] | None = None, workers: int = 2, creds: tuple[str, str] | None = None, connect=None,
                  fetch_file: Callable[..., Path] | None = None) -> None:
    """Manuals for the games, a platform at a time: its folders are read once, the games matched, and just those PDFs downloaded.
    `on_result(item, outcome)` with 'found', 'missed' (EmuMovies has none: not asked again for a week) or 'error' (could not be fetched: asked again)."""
    creds = creds or em.credentials()
    fetch_file = fetch_file or download
    by_system: dict[str, list[SetItem]] = {}
    for item in items:
        by_system.setdefault(item.system, []).append(item)
    for system in sorted(by_system, key=str.casefold):
        group = by_system[system]
        if stop():
            return
        if not creds:
            for item in group:
                on_result(item, "error")
            continue
        on_phase(f"Reading the EmuMovies manuals list for {system or 'games without a platform'}...")
        try:
            with em.Session(creds, connect) as session:
                files = manual_files(session, system)
        except OSError:
            for item in group:
                on_result(item, "error")
            continue
        on_phase("")
        index = em.NameIndex([(n, size) for n, (_p, size) in files.items()], (".pdf",))
        matched: list[tuple[SetItem, str, int | None]] = []
        for item in group:
            hit = index.choose(item.name, item.region, item.stem)
            if hit is None:
                note_miss("manual", item.gid)
                on_result(item, "missed")
            else:
                matched.append((item, files[hit[0]][0], hit[1]))

        def one(entry: tuple[SetItem, str, int | None]) -> None:
            item, path, size = entry
            if wait is not None:
                wait()
            if stop():
                return
            on_begin(item)
            folder = Path(tempfile.mkdtemp(prefix="distill-manual-"))
            try:
                got = fetch_file(path, folder / "manual.pdf", size or 0, lambda d, t: None, stop, creds)
                on_result(item, "found" if mm.set_manual(item.gid, got) else "error")
            except Stopped:
                return
            except OSError:
                on_result(item, "error")
            finally:
                shutil.rmtree(folder, ignore_errors=True)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(one, matched))
