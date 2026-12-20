"""EmuMovies video snaps for the Media tab's Video row. EmuMovies has no public web API, but a member signs in to its FTP server (explicit TLS, so ftps:// on port 21) with the same user
name and password as the website (files2.emumovies.com), and that is all this uses: ftpclient does the talking, this finds the right
folder and file. No Qt here.

The server has two top folders, Official and Submissions (community ones), each with folders such as 'Video Snaps (HD)', 'Video Snaps (HQ)' and
'Video Snaps (SQ)'. Under those a folder for each platform holds the videos. A game's video is found by its platform, then by name: the file's own
name (No-Intro / Redump style, as Distill's art lookups use) first, then the title with its (Region) and (Disc) tags set aside."""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass

from . import apikeys, fuzzy, ftpclient

HOST, PORT = "files2.emumovies.com", 21
ROOTS = ("Official", "Submissions")  # the player's own picks of the best are in Official; Submissions is only looked in when Official has none
TIERS = (("HD", "Video Snaps (HD)"), ("HQ", "Video Snaps (HQ)"), ("SQ", "Video Snaps (SQ)"))
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".wmv")
REGION_ORDER = ("usa", "world", "europe", "japan")
MAKERS = {"sony", "nintendo", "sega", "microsoft", "atari", "nec", "snk", "bandai", "commodore", "panasonic", "philips", "mattel", "coleco"}
ALIASES = {  # Distill / LaunchBox name -> other names a folder may carry
    "snes": ["super nintendo entertainment system", "super nintendo", "super famicom"],
    "nes": ["nintendo entertainment system", "famicom"],
    "mega drive": ["sega genesis", "sega mega drive", "genesis"],
    "sega genesis": ["sega mega drive", "mega drive", "genesis"],
    "playstation": ["sony playstation"],
    "sony playstation": ["playstation", "psx"],
    "psp": ["sony psp", "sony playstation portable", "playstation portable"],
    "sony psp": ["psp", "playstation portable"],
    "game boy advance": ["nintendo game boy advance", "gba"],
    "game boy": ["nintendo game boy", "gameboy"],
    "game boy color": ["nintendo game boy color", "gameboy color"],
    "turbografx-16": ["nec turbografx-16", "pc engine", "nec pc engine", "turbografx 16"],
    "pc engine": ["nec pc engine", "turbografx-16", "nec turbografx-16"],
    "mame": ["arcade"],
    "arcade": ["mame"],
}
_BRACKETS = re.compile(r"[\(\[][^)\]]*[\)\]]")
_REGION = re.compile(r"\(([^)]*)\)")
_DISC = re.compile(r"\bdisc\s*(\d+)", re.I)


# ---- the login --------------------------------------------------------------------------------------------------------
def credentials() -> tuple[str, str] | None:
    """The saved EmuMovies user name and password (Settings > API Keys), or None."""
    user, password = apikeys.get("emumovies_user"), apikeys.get("emumovies_pass")
    return (user, password) if user and password else None


def target(creds: tuple[str, str]) -> ftpclient.Target:
    return ftpclient.parse(f"ftps://{HOST}:{PORT}/", creds)


def url_for(path: str) -> str:
    """The address of a file on the server (no login in it: the saved one is given when it is fetched)."""
    return f"ftps://{HOST}:{PORT}" + urllib.parse.quote(path, safe="/()!,'-._~")


def test_login(user: str, password: str, connect=None) -> str:
    """'' when the login works and the account has the files, else a sentence for the player."""
    connect = connect or ftpclient.connect  # (looked up now, so a test can stand in for it)
    try:
        ftp = connect(ftpclient.parse(f"ftps://{HOST}:{PORT}/", (user, password)))
    except ftpclient.FtpError as exc:
        if exc.permanent:
            return "EmuMovies didn't accept that user name and password. (Use the ones from the EmuMovies website. A password with only letters and numbers is the safest.)"
        return f"Couldn't reach EmuMovies ({exc})."
    try:
        names = {n for n, is_dir, _s in ftpclient._entries(ftp, "/") if is_dir}
    except ftpclient.FtpError as exc:
        return f"Signed in, but the folders couldn't be read ({exc})."
    finally:
        ftpclient._quiet_close(ftp)
    if not names & set(ROOTS):
        return "Signed in, but this account has no EmuMovies files. Is the membership active?"
    return ""


# ---- names --------------------------------------------------------------------------------------------------------------
def normalise(title: str) -> str:
    """A name for comparing: no (Region) or [tags], no 'The', '&' as 'and', letters and digits only."""
    text = fuzzy.fold(_BRACKETS.sub(" ", title).replace("&", " and "))
    words = [w for w in text.split() if w != "the"]
    return " ".join(words)


def _regions(name: str) -> list[str]:
    return [r.strip().casefold() for group in _REGION.findall(name) for r in group.split(",")]


def _rank(name: str, region: str, want_disc: str) -> tuple:
    regions = _regions(name)
    want = region.casefold()
    region_rank = 0 if want and want in regions else 1 + min((REGION_ORDER.index(r) for r in regions if r in REGION_ORDER), default=len(REGION_ORDER))
    disc = _DISC.search(name)
    disc_rank = 0 if (disc.group(1) if disc else "") == want_disc or (not want_disc and (not disc or disc.group(1) == "1")) else 1
    return region_rank, disc_rank, len(name)


class NameIndex:
    """A folder's files ready to be matched against many games. Matching a game used to normalise every file name again, so a platform folder of
    thousands of files and a library of thousands of games meant millions of comparisons; here each name is normalised once, and a game is looked up
    by its exact file name, then by its normalised title, then (only among names that start the same way) by a very close one."""

    def __init__(self, files: list[tuple[str, int | None]], exts: tuple[str, ...] = VIDEO_EXT):
        self.items = [(n, s) for n, s in files if n.lower().endswith(exts)]
        self._by_stem: dict[str, tuple[str, int | None]] = {}
        self._by_norm: dict[str, list[tuple[str, int | None]]] = {}
        self._buckets: dict[str, list[tuple[str, str, int | None]]] = {}
        for n, size in self.items:
            stem = n.rsplit(".", 1)[0]
            self._by_stem.setdefault(stem.casefold(), (n, size))
            norm = normalise(stem)
            self._by_norm.setdefault(norm, []).append((n, size))
            self._buckets.setdefault(norm[:3], []).append((norm, n, size))

    def choose(self, title: str, region: str, stem: str) -> tuple[str, int | None] | None:
        if stem and (hit := self._by_stem.get(stem.casefold())) is not None:
            return hit
        want = normalise(stem or title) or normalise(title)
        if not want:
            return None
        disc = _DISC.search(stem or title)
        want_disc = disc.group(1) if disc else ""
        if same := self._by_norm.get(want):
            return min(same, key=lambda f: _rank(f[0], region, want_disc))
        near = [(fuzzy.similarity(want, norm, 0.92), n, size) for norm, n, size in self._buckets.get(want[:3], [])]
        near = [x for x in near if x[0] >= 0.92]
        if near:
            best = max(near, key=lambda x: x[0])
            return best[1], best[2]
        return None


def choose(title: str, region: str, stem: str, files: list[tuple[str, int | None]]) -> tuple[str, int | None] | None:
    """The best video among a folder's files for a game: the file named exactly as the game's own file, else the same title (the best region and
    disc), else one very close in name. None when nothing is close enough."""
    return NameIndex(files, VIDEO_EXT).choose(title, region, stem)


def system_folder(system: str, folders: list[str]) -> str | None:
    """The folder for a platform among a tier's folders: the same name, then the maker left off, then known other names, then a very close one."""
    def key(name: str) -> str:
        words = fuzzy.fold(name).split()
        return " ".join(words)

    def plain(name: str) -> str:  # the real folders read 'Sega Dreamcast (Video Snaps)(SQ)(EM 1.5)': the (tags) are not part of the platform
        return key(_BRACKETS.sub(" ", name)) or key(name)

    def bare(name: str) -> str:
        return " ".join(w for w in plain(name).split() if w not in MAKERS)

    by_key = {key(f): f for f in folders}
    for f in folders:
        by_key.setdefault(plain(f), f)
    by_bare: dict[str, str] = {}
    for f in folders:
        by_bare.setdefault(bare(f), f)
    want = key(system)
    names = [want, *ALIASES.get(want, [])]
    for n in names:
        if n in by_key:
            return by_key[n]
    for n in names:
        if bare(n) and bare(n) in by_bare:
            return by_bare[bare(n)]
    best = max(((fuzzy.similarity(want, _BRACKETS.sub(" ", f), 0.85), f) for f in folders), default=(0.0, ""))
    return best[1] if best[0] >= 0.85 else None


# ---- the server ---------------------------------------------------------------------------------------------------------
class Session:
    """One FTP connection kept for a few lookups, with folder listings remembered (a platform's folder holds thousands of files)."""

    def __init__(self, creds: tuple[str, str], connect=None):
        self._ftp = (connect or ftpclient.connect)(target(creds))
        self._cache: dict[str, list[tuple[str, bool, int | None]]] = {}
        self._indexes: dict[tuple[str, tuple[str, ...]], NameIndex] = {}

    def name_index(self, folder: str, exts: tuple[str, ...] = VIDEO_EXT) -> NameIndex:
        """The folder's files as a NameIndex, built once however many games are matched against it."""
        key = (folder, exts)
        if key not in self._indexes:
            self._indexes[key] = NameIndex([(n, s) for n, is_dir, s in self.listing(folder) if not is_dir], exts)
        return self._indexes[key]

    def listing(self, folder: str) -> list[tuple[str, bool, int | None]]:
        if folder not in self._cache:
            try:
                self._cache[folder] = ftpclient._entries(self._ftp, folder)
            except ftpclient.FtpError as exc:
                if exc.permanent:  # no such folder here
                    self._cache[folder] = []
                else:
                    raise
        return self._cache[folder]

    def close(self) -> None:
        ftpclient._quiet_close(self._ftp)

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class Hit:
    tier: str  # 'HD' | 'HQ' | 'SQ'
    root: str  # 'Official' | 'Submissions'
    path: str
    size: int | None

    @property
    def url(self) -> str:
        return url_for(self.path)


def find(title: str, system: str, region: str = "", stem: str = "", creds: tuple[str, str] | None = None, session: Session | None = None) -> list[Hit]:
    """A video for the game in each quality EmuMovies has (HD, HQ, SQ), from Official, or from Submissions when Official has none. [] when there is
    no login saved, no platform folder, or no video that fits. Raises ftpclient.FtpError when the server can't be reached."""
    creds = creds or credentials()
    if session is None:
        if not creds:
            return []
        with Session(creds) as s:
            return find(title, system, region, stem, creds, s)
    for root in ROOTS:
        hits: list[Hit] = []
        for tier, folder in TIERS:
            base = f"/{root}/{folder}"
            platforms = [n for n, is_dir, _s in session.listing(base) if is_dir]
            sysdir = system_folder(system, platforms)
            if not sysdir:
                continue
            index = session.name_index(f"{base}/{sysdir}", VIDEO_EXT) if hasattr(session, "name_index") else NameIndex(
                [(n, s) for n, is_dir, s in session.listing(f"{base}/{sysdir}") if not is_dir], VIDEO_EXT)
            if (pick := index.choose(title, region, stem)) is not None:
                hits.append(Hit(tier, root, f"{base}/{sysdir}/{pick[0]}", pick[1]))
        if hits:
            return hits
    return []
