"""A source made of web links and folder listings: games you already serve over plain HTTP. No Qt in here.

The idea (and the way the lines are written) comes from RomShelf. A source's address is any of:

    https://host/games/PS1/                  a folder listing (Apache, nginx autoindex, Caddy, `python -m http.server`...): every
                                             file in it and in its subfolders is read
    https://host/lists/mine.txt              a text file of lines like those below
    C:\\games\\links.txt                      the same, on this computer
    several lines typed in                   one per line, like this:

        https://host/dumps/Ico (Europe).iso            one file (nothing is requested until it is installed)
        folder https://host/games/PS1/                 every file in that folder listing
        [ps2]                                          the platform of the lines below (until the next header)
        [auto]                                         back to working it out from the folder and file names
        # a comment

Lines for RomM, torrents and magnet links are not read here (RomM is a source of its own; torrents go through Downloads).

What it makes of them: the platform from the nearest folder name (PS1, psx, "Sony - PlayStation 2"...), else the file extension, else the
`[platform]` header; the title and region from the file name; files of one game (a .cue and its .bin tracks, Disc 1 / Disc 2) become ONE
game with several files, and the same game in another region or revision is another entry (the Games page already shows those as
versions of one game). The same file name linked twice is one file (a mirror).

Installing fetches the game's files into <install folder>/<platform>/ (a game of several files gets a folder of its own), resuming a
partly fetched file, and goes through Distill's own HTTP rules, so site logins and headers from Settings apply. Packed files (.zip, .7z)
are saved as they are for now.

Every call here blocks, so the page runs them on its own worker threads.
"""
from __future__ import annotations

import html
import json
import re
import threading
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import serverorder, splitfetch
from . import systems as sysmod
from .romm import RemoteEntry, safe_name
from .sources import SourceError, safe_folder

CHUNK = 1 << 20
TIMEOUT = 30
MAX_DEPTH = 8
MAX_FILES = 50000
ARCHIVES = frozenset({".zip", ".7z", ".rar", ".gz", ".tar", ".tgz"})
IGNORED = frozenset({".txt", ".nfo", ".sfv", ".md5", ".sha1", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".html", ".htm", ".xml", ".json", ".dat",
                     ".log", ".url", ".db", ".ini", ".srt", ".torrent", ".par2", ".php", ".asp", ".aspx"})  # never games
ENTRY_FIRST = (".m3u", ".cue", ".gdi", ".ccd")  # the file that starts a game of several files, best first
_HREF = re.compile(r"""href\s*=\s*["']([^"'#]+)["']""", re.I)
_TAG = re.compile(r"[(\[]([^)\]]*)[)\]]")
_DISC = re.compile(r"(?:disc|disk|cd|dvd)\s*([0-9]+|[a-d])(?:\s*of\s*[0-9]+)?", re.I)
_TRACK = re.compile(r"track\s*[0-9]+", re.I)
_DISC_TAGS = re.compile(r"\s*[(\[]\s*(?:(?:disc|disk|cd|dvd)\s*(?:[0-9]+|[a-d])(?:\s*of\s*[0-9]+)?|track\s*[0-9]+)\s*[)\]]", re.I)
_FOLDER_LINE = re.compile(r"(?i)(?:folder|crawl)[:\s]\s*(https?://\S+)")
_HEADER = re.compile(r"\[(.+)\]")
_SKIPPED_LINE = re.compile(r"(?i)(?:romm|torrent)[:\s]|magnet:")


@dataclass(slots=True)
class Line:
    kind: str  # 'file' or 'folder'
    url: str
    system: str = ""  # from a [platform] header; '' = work it out


def _open(url: str, headers: dict[str, str] | None = None, method: str = "GET", timeout: float = TIMEOUT):
    from . import downloads  # noqa: PLC0415 - Distill's own HTTP rules: site logins, headers and proxy rules
    try:
        return downloads.http_open(url, headers, method, timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SourceError(f"Couldn't reach {urllib.parse.urlsplit(url).netloc or url}.") from exc


def _describe(exc: BaseException, url: str) -> str:
    from . import downloads  # noqa: PLC0415
    host = urllib.parse.urlsplit(url).netloc or url
    text = f"{host}: {downloads.describe_error(exc)}"
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()  # the failed reply still holds its connection
    return text


# ---- reading the address / the list ------------------------------------------------------------------------------------
def _looks_like_file(url: str) -> bool:
    last = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return not url.rstrip().endswith("/") and bool(re.search(r"\.[A-Za-z0-9]{1,5}$", last)) and Path(last).suffix.lower() not in IGNORED


def read_text(address: str) -> str:
    """The lines a source's address stands for (see the module's top). Raises SourceError, in words."""
    address = (address or "").strip()
    if not address:
        raise SourceError("Give the source's address: a folder listing, a list of links, or the links themselves.")
    if "\n" in address or address.startswith("[") or re.match(r"(?i)(?:folder|crawl)[:\s]", address):
        return address
    if re.match(r"https?://", address, re.I):
        if urllib.parse.urlsplit(address).path.lower().endswith(".txt"):
            try:
                with _open(address) as resp:
                    return resp.read(8 << 20).decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                raise SourceError(_describe(exc, address)) from exc
        return address if _looks_like_file(address) else f"folder {address}"
    path = Path(address)
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SourceError(f"Couldn't read {path}: {exc.strerror or exc}") from exc
    raise SourceError("That isn't a web address or a file on this computer. Use an https:// address, or the path of a text file of links.")


def address_problem(address: str) -> str:
    """'' when the address can be used, else a sentence saying what is wrong. Looks at nothing on the network (that is `check`)."""
    a = (address or "").strip()
    if not a:
        return "Give the source's address: a folder listing, a list of links, or the links themselves."
    if re.match(r"https?://\S*$", a, re.I):
        return ""
    if "\n" in a or a.startswith("[") or re.match(r"(?i)(?:folder|crawl)[:\s]", a):
        return "" if parse_lines(a) else "No web links found there. Each line should start with https:// (or folder https://)."
    try:
        if Path(a).is_file():
            return ""
    except OSError:
        pass
    return "That isn't a web address or a file on this computer. Use an https:// address, or the path of a text file of links."


def summary(address: str, width: int = 70) -> str:
    """A short line saying what an address stands for, for a list: the address itself, or 'N links' for several lines typed in."""
    a = (address or "").strip()
    lines = [x for x in a.splitlines() if x.strip() and not x.strip().startswith("#")]
    if len(lines) > 1:
        return f"{len(parse_lines(a))} links and folders"
    one = (lines[0] if lines else a).strip()
    return one if len(one) <= width else one[:width - 12] + "..." + one[-9:]


def parse_lines(text: str) -> list[Line]:
    out: list[Line] = []
    forced, seen = "", set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if m := _HEADER.fullmatch(line):
            name = m.group(1).strip()
            forced = "" if name.lower() in ("auto", "") else (sysmod.system_of_name(name) or name)
            continue
        if _SKIPPED_LINE.match(line):
            continue
        if m := _FOLDER_LINE.fullmatch(line):
            item = Line("folder", m.group(1), forced)
        elif re.match(r"https?://", line, re.I):
            item = Line("file", line, forced)
        else:
            continue
        if (item.kind, item.url) not in seen:
            seen.add((item.kind, item.url))
            out.append(item)
    return out


# ---- walking a folder listing ------------------------------------------------------------------------------------------
_URL_SAFE = "/:@!$&'()*+,;=-._~%"


@dataclass(slots=True)
class CrawlReport:
    """What a crawl saw, so that an empty result can say why."""
    pages: int = 0
    anchors: int = 0  # every link on the pages, parent and sorting links included
    links: int = 0
    folders: int = 0
    files: int = 0
    outside: int = 0  # links that lead out of the folder that was asked for
    example_outside: str = ""
    failed: int = 0  # pages that could not be read
    limit: bool = False  # it stopped at a size or depth limit
    games: int = 0  # filled in by the caller
    names: list[str] = field(default_factory=list)  # a few of the file names it saw, to show when none of them look like games


def tidy_url(url: str) -> str:
    """A web address as the server needs it: spaces and the like in the path made safe (typed or copied as 'Nintendo - Game Boy'), and an
    archive.org item page ('/details/<item>') turned into the listing of the item's files ('/download/<item>/')."""
    parts = urllib.parse.urlsplit(url.strip())
    path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe=_URL_SAFE)
    if parts.netloc.lower().endswith("archive.org") and (m := re.fullmatch(r"/details/([^/]+)/?", path)):
        path = f"/download/{m.group(1)}/"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _where(url: str) -> tuple[str, str]:
    p = urllib.parse.urlsplit(url)
    return p.netloc.lower(), urllib.parse.unquote(p.path)


def crawl(root: str, note: Callable[[str], None] | None = None, stop: threading.Event | None = None,
          max_depth: int = MAX_DEPTH, max_files: int = MAX_FILES, report: CrawlReport | None = None) -> list[str]:
    """The URL of every file in a folder listing and the folders under it (never leaving it). A server that sends the listing from another
    address (http -> https, a mirror) is followed: links under either address count."""
    report = report if report is not None else CrawlReport()
    root = tidy_url(root)
    root = root if root.endswith("/") else root + "/"
    roots = [_where(root)]
    found: list[str] = []
    seen: set[str] = set()
    stack = [(root, 0)]
    host = urllib.parse.urlsplit(root).netloc
    while stack and len(found) < max_files:
        if stop is not None and stop.is_set():
            report.limit = True
            break
        url, depth = stack.pop()
        if url in seen:
            continue
        seen.add(url)
        try:
            with _open(url) as resp:
                page = resp.read(16 << 20).decode("utf-8", "replace")
                final = _where(getattr(resp, "geturl", lambda: url)() or url)
        except urllib.error.HTTPError as exc:
            if url == root:
                raise SourceError(_describe(exc, url)) from exc
            report.failed += 1
            continue  # one unreadable subfolder doesn't spoil the rest
        report.pages += 1
        if final[0] and final not in roots and url == root:
            roots.append(final)  # it was sent somewhere else: links there are ours too
        here = len(_where(url)[1])
        for href in _HREF.findall(page):
            href = html.unescape(href).strip()
            report.anchors += 1
            if not href or href.startswith(("?", "mailto:", "javascript:", "tel:", "data:")):
                continue
            full = urllib.parse.urljoin(url, href)
            if not full.lower().startswith(("http://", "https://")):
                continue
            parts = urllib.parse.urlsplit(full)
            name, path = parts.netloc.lower(), urllib.parse.unquote(parts.path)
            if any(name == n and p.startswith(path if path.endswith("/") else path + "/") for n, p in roots):
                continue  # the folder itself or one above it (Parent Directory)
            report.links += 1
            if not any(name == n and path.startswith(p) for n, p in roots):
                report.outside += 1
                report.example_outside = report.example_outside or full
                continue
            if len(path) <= here:  # the page itself or its parent
                continue
            if path.endswith("/"):
                if parts.query:  # a sorting link
                    continue
                if depth < max_depth:
                    stack.append((full, depth + 1))
                else:
                    report.limit = True
                report.folders += 1
            else:
                if parts.query and Path(path).suffix.lower() in ("", *IGNORED):
                    continue  # '?C=N;O=D', '?download=1' on a page: not a file
                if full not in seen:
                    seen.add(full)
                    found.append(full)
                    report.files += 1
        if note:
            note(f"Reading {host}: {len(found)} files...")
    if stack:
        report.limit = True
    return found


_ARCHIVE_ITEM = re.compile(r"/(?:download|details)/([^/]+)/?(.*)")


def archive_files(url: str, note: Callable[[str], None] | None = None, report: CrawlReport | None = None) -> list[str] | None:
    """The URL of every file of an archive.org item (or of one folder in it), from the item's own file list (archive.org/metadata/<item>),
    which is complete and does not depend on how the folder page happens to be built. None when `url` is not an archive.org item, or the
    list could not be read (the caller then reads the folder page instead)."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if host not in ("archive.org", "www.archive.org") or not (m := _ARCHIVE_ITEM.fullmatch(urllib.parse.unquote(parts.path))):
        return None
    item, sub = m.group(1), m.group(2).strip("/")
    prefix = sub + "/" if sub else ""
    if note:
        note(f"Reading {item} on archive.org...")
    try:
        with _open(f"https://archive.org/metadata/{urllib.parse.quote(item, safe='')}") as resp:
            data = json.loads(resp.read(64 << 20).decode("utf-8", "replace"))
    except (OSError, ValueError, SourceError):
        return None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return None
    out = []
    for f in files:
        name = str(f.get("name") or "") if isinstance(f, dict) else ""
        if not name or not name.startswith(prefix) or str(f.get("source")) == "metadata" or name.endswith("/"):
            continue  # archive.org's own bookkeeping files (_meta.xml, _files.xml ...) are not the item's content
        out.append(f"https://archive.org/download/{urllib.parse.quote(item, safe='')}/{urllib.parse.quote(name, safe='/')}")
    if report is not None:
        report.pages += 1
        report.anchors += len(out)
        report.links += len(out)
        report.files += len(out)
    return out


def explain_empty(report: CrawlReport) -> str:
    """Why a read found no games, in words, from what the crawl saw."""
    if report.pages == 0:
        return "Couldn't read the listing."
    if report.anchors == 0:
        return ("That page has no links to read. It may be built by a script (Distill can only read plain file listings), "
                "or it may not be a listing at all.")
    if report.links == 0:
        return "That folder is empty."
    if report.files == 0 and report.outside:
        return (f"That page has {report.links} links, but they all lead somewhere else (for example {report.example_outside}). "
                "Use the address of the folder that holds the files themselves.")
    if report.files == 0:
        return "That page lists folders but no files, even in the folders below it." if report.folders else "That page has no files in it."
    seen = f" (for example {', '.join(report.names[:3])})" if report.names else ""
    return (f"It lists {report.files} file{'s' if report.files != 1 else ''}{seen}, but none look like games (text, pictures and web pages are left out). "
            "Use the address of the folder that holds the game files.")


# ---- from links to games -----------------------------------------------------------------------------------------------
def _split_ext(name: str) -> tuple[str, str, str]:
    """'Game (USA).iso.7z' -> ('Game (USA)', '.7z', '.iso.7z'); 'Game.gba' -> ('Game', '.gba', '.gba')."""
    m = re.match(r"^(.*?)(\.[A-Za-z0-9]{1,5})$", name)
    if not m or not m.group(1):
        return name, "", ""
    base, ext = m.group(1), m.group(2).lower()
    full = ext
    if ext in ARCHIVES and (m2 := re.match(r"^(.*?)(\.[A-Za-z0-9]{1,5})$", base)) and m2.group(1) and " " not in m2.group(2):
        base, full = m2.group(1), m2.group(2).lower() + ext
    return base, ext, full


def _system_of(folders: list[str], ext_chain: str, forced: str) -> str:
    if forced:
        return forced
    for seg in reversed(folders[-4:]):
        if system := sysmod.system_of_name(seg):
            return system
    for ext in reversed(re.findall(r"\.[a-z0-9]+", ext_chain)):
        if system := sysmod.EXT_SYSTEMS.get(ext):
            return system
    return ""


@dataclass(slots=True)
class _File:
    url: str
    name: str
    ext: str  # the last extension ('.7z')
    disc: str
    base: str
    mirrors: list = field(default_factory=list)  # the same file linked on other servers


def build_entries(files: list[tuple[str, str]], folder: Path) -> list[RemoteEntry]:
    """Group links (url, platform from a [header] or '') into games and say where each would be installed under `folder`."""
    from . import games as gm  # noqa: PLC0415 - titles are cleaned the way the library scan cleans them
    groups: dict[tuple[str, str, str], list[_File]] = {}
    meta: dict[tuple[str, str, str], tuple[str, str, str]] = {}  # key -> (title, system, region)
    for url, forced in files:
        segs = [urllib.parse.unquote(s) for s in urllib.parse.urlsplit(url).path.split("/") if s]
        if not segs:
            continue
        name, folders = segs[-1], segs[:-1]
        base, ext, full = _split_ext(name)
        if not ext or ext in IGNORED:
            continue
        tags = [t.strip() for t in _TAG.findall(base)]
        disc = next((m.group(1).upper() for t in tags if (m := _DISC.fullmatch(t))), "")
        vtags = [t.lower() for t in tags if not _DISC.fullmatch(t) and not _TRACK.fullmatch(t)]
        system = _system_of(folders, full, forced)
        title = gm.clean_title(base)
        region = sysmod.region_of(base) or next((r for seg in reversed(folders) if (r := sysmod.region_of(f"({seg})"))), "")
        key = (system, re.sub(r"[^a-z0-9]", "", title.lower().replace("&", "and")), "|".join(vtags))
        meta.setdefault(key, (title, system, region))
        same = next((f for f in groups.get(key, ()) if f.name.lower() == name.lower() and f.disc == disc), None)
        if same is None:
            groups.setdefault(key, []).append(_File(url, name, ext, disc, base))
        elif url != same.url and url not in same.mirrors:
            same.mirrors.append(url)  # (the same file on another server: kept, for the server order, a failing server and split downloads)
    out: list[RemoteEntry] = []
    for key, items in groups.items():
        title, system, region = meta[key]
        items.sort(key=lambda f: (f.disc, 0 if f.ext in ENTRY_FIRST else 1, ENTRY_FIRST.index(f.ext) if f.ext in ENTRY_FIRST else 0, f.name.lower()))
        main = min(items, key=lambda f: (0 if f.ext == ".m3u" else 1, f.disc, 0 if f.ext in ENTRY_FIRST else 1, f.name.lower())) if len(items) > 1 else items[0]
        platform = folder / safe_folder(system or "Other")
        if len(items) > 1:
            dest = platform / safe_name(_DISC_TAGS.sub("", main.base).strip() or title) / safe_name(main.name)
        else:
            dest = platform / safe_name(main.name)
        discs = len({f.disc for f in items if f.disc})
        out.append(RemoteEntry("\n".join("\t".join([f.url, *f.mirrors]) for f in items), title, system, str(dest), main.ext.lstrip(".").upper(), region, 0, str(dest.parent),
                               discs if discs > 1 else 0, "", "", "", "", main.name, len(items)))
    return out


def fetch_library(address: str, credential: str, folder: Path, note: Callable[[str], None] | None = None,
                  stop: threading.Event | None = None) -> list[RemoteEntry]:
    """Every game the source's links and folders lead to. (`credential` is unused: logins live with the site, in Settings > API Keys.)"""
    files: list[tuple[str, str]] = []
    seen: set[str] = set()
    report = CrawlReport()
    lines = parse_lines(read_text(address))
    for line in lines:
        if stop is not None and stop.is_set():
            break
        urls = ((archive_files(line.url, note, report) or crawl(line.url, note, stop, report=report)) if line.kind == "folder" else [line.url])
        for u in urls:
            if u not in seen:
                seen.add(u)
                files.append((u, line.system))
    entries = build_entries(files, folder)
    report.names = [urllib.parse.unquote(u.rsplit("/", 1)[-1]) for u, _s in files[:3]]
    if not entries and not (stop is not None and stop.is_set()):  # a source that lists nothing is almost always a wrong address: say why
        raise SourceError(explain_empty(report) if any(x.kind == "folder" for x in lines) else "None of those links looks like a game file.")
    return entries


def probe(address: str) -> tuple[str, str]:
    """Try an address without installing anything: (what is wrong, '') or ('', 'Found N games in a quick look.'). It reads the first few
    folders a couple of levels deep (and gives up after about 25 seconds), so a big listing is counted in part."""
    if problem := address_problem(address):
        return problem, ""
    stop = threading.Event()
    timer = threading.Timer(25.0, stop.set)
    timer.daemon = True
    timer.start()
    where = address
    try:
        lines = parse_lines(read_text(address))
        report = CrawlReport()
        files: list[tuple[str, str]] = []
        for line in lines[:6]:
            where = line.url
            if line.kind == "folder":
                urls = (archive_files(line.url, None, report) or [])[:400] or crawl(line.url, None, stop, max_depth=2, max_files=400, report=report)
            else:
                with _open(line.url, {"Range": "bytes=0-0"}):
                    urls = [line.url]
            files += [(u, line.system) for u in urls]
        entries = build_entries(files, Path("."))
        report.names = [urllib.parse.unquote(u.rsplit("/", 1)[-1]) for u, _s in files[:3]]
        if not entries:
            return (explain_empty(report) if any(x.kind == "folder" for x in lines[:6]) else "None of those links looks like a game file."), ""
        part = report.limit or len(lines) > 6 or stop.is_set()
        return "", f"Found {len(entries)} game{'s' if len(entries) != 1 else ''} in a quick look" + (" (the full read goes further)." if part else ".")
    except SourceError as exc:
        return str(exc), ""
    except urllib.error.HTTPError as exc:
        return _describe(exc, where), ""
    finally:
        timer.cancel()


def check(address: str) -> str:
    """'' when the address works, else a sentence saying what is wrong."""
    return probe(address)[0]


# ---- installing -------------------------------------------------------------------------------------------------------
def file_servers(remote_id: str) -> list[list[str]]:
    """The files of a game, each as the addresses it can be fetched from ('\\n' between files, a tab between a file's servers)."""
    return [[u for u in line.split("\t") if u.strip()] for line in remote_id.split("\n") if line.strip()]


def servers_of(remote_id: str) -> list[str]:
    """Every server a game's files are on, the player's order first (what the server picker offers)."""
    return serverorder.hosts([u for urls in file_servers(remote_id) for u in urls])


def download(remote_id: str, dest: Path, progress: Callable[[int, int], None], stop: threading.Event, prefer: str = "") -> Path:
    """Fetch every file of a game (the links in `remote_id`, one file per line, its servers split by a tab) next to `dest` and return `dest`.
    A file goes to the server picked for the game (`prefer`), else the player's server order, and moves on to the next server when one fails;
    with split downloads on, a big file on two or more servers comes from all of them at once (splitfetch.py). Each file is written under a
    temporary name and moved into place when whole, and a partly fetched file is carried on from where it stopped, so a failed or cancelled
    install never leaves half a game that looks installed."""
    urls = file_servers(remote_id)
    if not urls:
        raise SourceError("This game has no links to fetch.")
    folder = dest.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SourceError(f"Couldn't make the folder {folder}: {exc}") from exc
    n = len(urls)
    for i, servers in enumerate(urls):
        url = servers[0]
        name = safe_name(urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]))
        target = dest if n == 1 or name == dest.name else folder / name
        if target.is_file() and target.stat().st_size > 0:  # only a finished file has its real name
            progress((i + 1) * 1000, n * 1000)
            continue
        _fetch_from(servers, target, lambda frac, i=i: progress(int((i + frac) * 1000), n * 1000), stop, prefer)
    if not dest.is_file():
        raise SourceError("The download finished but the game's main file isn't there.")
    return dest


def _fetch_from(servers: list[str], target: Path, fraction: Callable[[float], None], stop: threading.Event, prefer: str = "") -> None:
    """One file from its servers: all at once when splitting applies, else the best server first and the next when one fails."""
    ordered = serverorder.ranked(servers, prefer)
    part = target.with_name(target.name + ".part")
    owner = part.with_name(part.name + ".from")  # which server the single-stream part came from (a part is only carried on from the same one)
    split_side = part.with_name(part.name + ".split")
    if len(ordered) > 1 and serverorder.split_enabled():
        found = splitfetch.plan(ordered, _open)
        if found:
            size, hosts = found
            owner.unlink(missing_ok=True)
            splitfetch.fetch(hosts, size, part, _open, fraction, stop)
            part.replace(target)
            return
    if split_side.exists():  # a part left by a split download has holes: it is no use to a single stream
        split_side.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    last: SourceError | None = None
    for url in ordered:
        host = serverorder.host_of(url)
        try:
            if part.is_file() and owner.is_file() and owner.read_text(encoding="utf-8").strip() != host:
                part.unlink(missing_ok=True)
            owner.write_text(host, encoding="utf-8")
        except OSError:
            pass
        try:
            _fetch_one(url, target, fraction, stop)
        except SourceError as exc:
            if stop.is_set():
                raise
            last = exc
            continue
        owner.unlink(missing_ok=True)
        return
    raise last or SourceError("This game has no links to fetch.")


def _fetch_one(url: str, target: Path, fraction: Callable[[float], None], stop: threading.Event) -> None:
    part = target.with_name(target.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    fraction(0.0)
    try:
        for attempt in (0, 1):
            headers = {"Range": f"bytes={have}-"} if have else None
            try:
                resp = _open(url, headers, timeout=60)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and have and attempt == 0:  # what is kept is no use: start again
                    part.unlink(missing_ok=True)
                    have = 0
                    continue
                raise SourceError(_describe(exc, url)) from exc
            break
        with resp:
            resumed = have > 0 and getattr(resp, "status", 200) == 206
            if have and not resumed:  # the server sent the whole file again
                have = 0
            total = (int(resp.headers.get("Content-Length") or 0) + have) or 0
            done = have
            with part.open("ab" if resumed else "wb") as out:
                while chunk := resp.read(CHUNK):
                    if stop.is_set():
                        raise SourceError("Cancelled.")
                    out.write(chunk)
                    done += len(chunk)
                    if total:
                        fraction(min(1.0, done / total))
        if done == 0:
            raise SourceError(f"{urllib.parse.urlsplit(url).netloc} sent an empty file.")
        part.replace(target)
    except OSError as exc:
        raise SourceError(f"Couldn't save {target.name}: {exc.strerror or exc}") from exc
