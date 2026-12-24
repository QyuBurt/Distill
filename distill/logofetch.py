"""Platform logos from github.com/PRO100BYTE/console-logos (Dan Patrick's set): found, downloaded and kept in the data folder.

The set holds many versions of most logos. The one taken is the lowest-numbered (the plain design) whose shape suits the sidebar, and
that can be seen on the theme it is for. Downloads go to <data folder>/platform_logos/repo/; a logo the user chose or edited is a
different file and always wins over them. Everything here may run on a worker thread (QImage only, no widgets)."""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage

from . import platformlogos as pl
from .github_auth import github_headers

API = "https://api.github.com/repos/PRO100BYTE/console-logos/git/trees/"
RAW = "https://raw.githubusercontent.com/PRO100BYTE/console-logos/HEAD/"
SET = "Normal (1920x1080 max) (Full Set) v2.1"
FOLDERS = ("Dark - Color", "Light - Color")  # both are searched for both themes: which reads better differs from logo to logo
GOOD = (2.6, 5.5)  # width / height that looks right in the sidebar's 112 x 30 box
IDEAL = 112 / 30
SAVE_MAX = (320, 72)
INDEX_DAYS = 7
MAX_TRIES = 8  # versions downloaded at most, per platform and theme


def _get(url: str, headers: dict | None = None, limit: int = pl.MAX_SOURCE_BYTES) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Distill", **(headers or {})})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return reply.read(limit)


def _tree(sha: str, recursive: bool = False) -> list[dict]:
    url = API + sha + ("?recursive=1" if recursive else "")
    headers = {"Accept": "application/vnd.github+json"}
    try:
        data = _get(url, github_headers(headers))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise OSError("GitHub's hourly limit is used up. Try later, or add a GitHub key in Settings.") from exc
        if exc.code != 401:
            raise
        data = _get(url, headers)  # a token that has expired: the listing is public
    reply = json.loads(data)
    if reply.get("truncated"):
        raise OSError("GitHub cut the logo list short")
    return reply["tree"]


def _list_repo() -> list[str]:
    """The paths of every colour logo in the set (four requests to GitHub)."""
    top = next(e["sha"] for e in _tree("HEAD") if e["path"] == SET)
    paths = []
    for entry in _tree(top):
        if entry["path"] in FOLDERS:
            paths += [f"{SET}/{entry['path']}/{e['path']}" for e in _tree(entry["sha"], True) if e["path"].lower().endswith(".png")]
    return paths


def repo_dir() -> Path:
    return pl.custom_dir() / "repo"


def load_index(refresh: bool = False) -> list[str]:
    """The list of logos, from the copy on disk while it is fresh. An old copy is better than none when GitHub can't be reached."""
    cache = repo_dir() / "index.json"
    old: list[str] = []
    try:
        old = json.loads(cache.read_text("utf-8"))
        if not refresh and time.time() - cache.stat().st_mtime < INDEX_DAYS * 86400:
            return old
    except (OSError, ValueError):
        pass
    try:
        paths = _list_repo()
    except (OSError, ValueError, KeyError, StopIteration):
        if old:
            return old
        raise
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(paths), "utf-8")
    return paths


def variants(paths: list[str], names: tuple[str, ...]) -> list[str]:
    """Every version of one platform's logo, lowest number first. Matched as bundled logos are: the whole name, an alias, then the
    name without its maker (only where one platform fits)."""
    groups: dict[str, list[tuple[tuple[int, ...], str]]] = {}
    ends: dict[str, set[str]] = {}
    for path in paths:
        stem = path.rsplit("/", 1)[-1][:-4]
        title = re.sub(r"([\s.,;]*-+\s*\d{1,2}(?!\d))+$", "", stem).strip(" .,;-")  # 'Sega Mega Drive-11' -> 'Sega Mega Drive'
        whole = pl.key(title)
        groups.setdefault(whole, []).append((tuple(int(n) for n in re.findall(r"\d+", stem[len(title):])), path))
        words = title.split()
        for i in range(1, len(words)):
            ends.setdefault(pl.key(" ".join(words[i:])), set()).add(whole)

    def found(k: str) -> list[str]:
        return [path for _number, path in sorted(groups[k])]

    names = tuple(n for n in names if n)
    for name in names:
        if pl.key(name) in groups:
            return found(pl.key(name))
    for name in names:
        alias = pl.ALIASES.get(name.strip().lower())
        if alias and pl.key(alias) in groups:
            return found(pl.key(alias))
    for name in names:
        k = pl.key(name)
        if len(k) >= 3 and name.strip().lower() not in pl._NO_SUFFIX_MATCH and len(ends.get(k, ())) == 1:
            return found(next(iter(ends[k])))
    return []


def _shape(path: str) -> float:
    """Width / height, read from the first bytes of the PNG so the whole file isn't fetched. 0 when it can't be told."""
    try:
        head = _get(RAW + quote(path), {"Range": "bytes=0-23"}, 24)
    except OSError:
        return 0.0
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    return width / height if len(head) == 24 and height else 0.0


def order(shaped: list[tuple[str, float]]) -> list[str]:
    """Versions in the order to try them: the ones that already fit (as numbered), then the others, nearest the box's shape first."""
    good = [p for p, a in shaped if GOOD[0] <= a <= GOOD[1]]
    rest = sorted((abs(math.log(a / IDEAL)), i, p) for i, (p, a) in enumerate(shaped) if a > 0 and p not in good)
    return good + [p for _d, _i, p in rest]


def _cut(data: bytes) -> QImage | None:
    """The picture without its empty margins, at the size bundled logos are kept."""
    image = QImage.fromData(data).convertToFormat(QImage.Format.Format_ARGB32)
    if image.isNull():
        return None
    box = pl.content_box(bytes(image.constBits()), image.width(), image.height(), image.bytesPerLine())
    if box is None:
        return None
    image = image.copy(box[0], box[1], box[2] - box[0], box[3] - box[1])
    if image.width() > SAVE_MAX[0] or image.height() > SAVE_MAX[1]:
        image = image.scaled(*SAVE_MAX, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def _hidden(image: QImage, theme: str) -> float:
    """The share of the logo that is hard to see on the theme's background, 0 to 1."""
    raw, stride = bytes(image.constBits()), image.bytesPerLine()
    total = lost = 0
    for y in range(image.height()):
        for o in range(y * stride, y * stride + image.width() * 4, 4):
            if raw[o + 3] > 128:
                luma = 0.114 * raw[o] + 0.587 * raw[o + 1] + 0.299 * raw[o + 2]
                total += 1
                lost += luma < 85 if theme == "on-dark" else luma > 185
    return lost / total if total else 1.0


def _png(image: QImage) -> bytes:
    data = QByteArray()
    stream = QBuffer(data)
    stream.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(stream, "PNG")
    stream.close()
    return bytes(data.data())


def downloaded(system: str) -> bool:
    return any(pl.repo_path(system, theme).is_file() for theme in pl.THEMES)


def remove(system: str) -> None:
    for theme in pl.THEMES:
        pl.repo_path(system, theme).unlink(missing_ok=True)


def fetch(system: str, names: tuple[str, ...], paths: list[str]) -> bool:
    """Download the platform's logo for both themes. False when the set has none that can be used; raises OSError when the network fails."""
    found = variants(paths, (system, *names))
    if not found:
        return False
    with ThreadPoolExecutor(8) as pool:
        ordered = order(list(zip(found, pool.map(_shape, found))))
    if not ordered:
        raise OSError("The logos could not be downloaded.")
    cache: dict[str, QImage | None] = {}
    saved = False
    for theme in pl.THEMES:
        best: tuple[float, QImage] | None = None
        for path in ordered[:MAX_TRIES]:
            if path not in cache:
                cache[path] = _cut(_get(RAW + quote(path)))
            image = cache[path]
            if image is None:
                continue
            hidden = _hidden(image, theme)
            if best is None or hidden < best[0]:
                best = (hidden, image)
            if hidden <= 0.25:
                break
        if best is not None and best[0] < 0.6:  # a logo that would mostly vanish is worse than the bundled one or the name
            target = pl.repo_path(system, theme)
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_suffix(".tmp")
            part.write_bytes(_png(best[1]))
            part.replace(target)
            saved = True
    return saved
