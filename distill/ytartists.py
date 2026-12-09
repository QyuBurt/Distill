"""Anonymous YouTube Music artist and release metadata."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from itertools import chain
from typing import Callable

from .downloads import LinkError, describe_error
from .soundtracks import Album, _albums_from_json, _albums_to_json, files_for


RELEASES_PER_SECTION = 100
ARTIST_PROVIDER = "youtube-artist"  # the Album.provider of an artist shown as a tile (the same as ytmusic.ARTIST)
SONG_PROVIDER = "youtube"  # a song is an album of one track, played through yt-dlp (see ytmusic.SONG)
SONG_PREFIX = "v:"
SEARCH_TTL = 3 * 86400  # a search is remembered this long (Shift ignores that)
PAGE_TTL = 6 * 3600  # an artist's page, chart or mood list
MOODS_TTL = 7 * 86400
SONGS_SHOWN = 20
DEFAULT_REGION = "US"  # the charts' country ("ZZ" is global, and often has no song chart)


@dataclass(frozen=True)
class Artist:
    ident: str
    name: str
    art: str = ""
    subtitle: str = ""


@dataclass
class Discography:
    albums: list[Album]
    singles: list[Album]
    skipped: int
    limits: dict[str, int] = field(default_factory=dict)
    failed_sections: set[str] = field(default_factory=set)


_SIZED = re.compile(r"=w\d+-h\d+")
_SQUARE = re.compile(r"=s\d+(?=-|$)")


def sharper(url: str, side: int = 544) -> str:
    """YouTube Music's covers are asked for at a size in the address (`=w60-h60-l90-rj`); a song's is 60 or 120 pixels,
    far too small for a tile. The same picture at a bigger size is one edit of the address away."""
    if "googleusercontent.com" not in url and "ggpht.com" not in url:
        return url
    return _SQUARE.sub(f"=s{side}", _SIZED.sub(f"=w{side}-h{side}", url, count=1), count=1)


def _art(row: dict) -> str:
    # ytmusicapi lists thumbnails from smallest to largest.
    return sharper(next((img["url"] for img in reversed(row.get("thumbnails") or []) if img.get("url")), ""))


def parse_artists(rows: list[dict]) -> list[Artist]:
    return [Artist(row["browseId"], row["artist"], _art(row), row.get("subscribers") or "")
            for row in rows if row.get("browseId") and row.get("artist")]


def parse_albums(rows: list[dict]) -> list[Album]:
    """Albums, EPs and singles from a YouTube Music album search, as 'Artist  ·  Album  ·  2019' (only ones that can be played)."""
    out, seen = [], set()
    for row in rows:
        ident, title, kind = row.get("playlistId") or row.get("audioPlaylistId"), row.get("title"), row.get("type") or "Album"
        if not (isinstance(ident, str) and ident.startswith("OLAK") and title) or ident in seen or kind not in ("Album", "Single", "EP"):
            continue
        seen.add(ident)
        by = ", ".join(a["name"] for a in row.get("artists") or [] if isinstance(a, dict) and a.get("name"))
        detail = "  \u00b7  ".join(str(bit) for bit in (by, kind, row.get("year")) if bit)
        out.append(Album("ytmusic", ident, title, detail, art=_art(row)))
    return out


def parse_releases(rows: list[dict], *, album_previews: list[dict] | None = None) -> Discography:
    albums, singles = [], []
    playlists, releases = set(), set()
    skipped = 0
    for row, is_album_preview in chain(((row, True) for row in album_previews or ()), ((row, False) for row in rows)):
        ident = row.get("playlistId") or row.get("audioPlaylistId")
        browse_id = row.get("browseId")
        kind = row.get("type")
        if kind is None and is_album_preview and row.get("audioPlaylistId") and row.get("year"):
            kind = "Album"  # parse_album omits the type when the subtitle contains only a year
        title = row.get("title")
        if ident in playlists or browse_id in releases:
            continue
        if not isinstance(ident, str) or not ident.startswith("OLAK") or not title or kind not in ("Album", "Single", "EP"):
            skipped += 1
            continue
        playlists.add(ident)
        if browse_id:
            releases.add(browse_id)
        detail = f"{kind}  ·  {row['year']}" if row.get("year") else kind
        section = albums if kind == "Album" else singles
        section.append(Album("ytmusic", ident, title, detail, art=_art(row)))
    return Discography(albums, singles, skipped)


def artist_album(artist: Artist) -> Album:
    """An artist as the tile / follow record the rest of the page uses (an Album whose provider is ARTIST_PROVIDER)."""
    return Album(ARTIST_PROVIDER, artist.ident, artist.name, "Artist" + (f"  \u00b7  {artist.subtitle}" if artist.subtitle else ""),
                 1.0, artist.art)


def as_artist(album: Album) -> Artist:
    """The other way: a followed artist's record as an Artist."""
    sub = album.detail.partition("\u00b7")[2].strip() if "\u00b7" in album.detail else ""
    return Artist(album.ident, album.title, album.art, sub)


def _names(row: dict) -> str:
    return ", ".join(a["name"] for a in row.get("artists") or [] if isinstance(a, dict) and a.get("name"))


def _clock(row: dict) -> str:
    text = row.get("duration")
    if isinstance(text, str) and text.strip():
        return text.strip()
    seconds = row.get("duration_seconds")
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}" if isinstance(seconds, (int, float)) and seconds > 0 else ""


def parse_songs(rows: list[dict], limit: int = SONGS_SHOWN) -> list[Album]:
    """Songs from a YouTube Music song search (or an artist's top songs), each shown as an album of one track:
    'Song  ·  Artist  ·  3:20'. Rows with no video id (an unavailable song) are left out."""
    out, seen = [], set()
    for row in rows or ():
        vid, title = row.get("videoId"), row.get("title")
        if not (isinstance(vid, str) and vid and isinstance(title, str) and title.strip()) or vid in seen:
            continue
        if row.get("isAvailable") is False:
            continue
        seen.add(vid)
        detail = "  \u00b7  ".join(x for x in ("Song", _names(row), _clock(row)) if x)
        out.append(Album(SONG_PROVIDER, SONG_PREFIX + vid, title.strip(), detail, 1.0, _art(row), 1))
        if len(out) >= limit:
            break
    return out


def parse_related(data, limit: int = SONGS_SHOWN * 2) -> list[Album]:
    """The songs of a radio (ytmusicapi's get_watch_playlist): its `tracks` are named a little differently from a song
    search's rows (`thumbnail`, `length`), so they are renamed here and read the way every other song list is."""
    rows = []
    for track in (data or {}).get("tracks") or [] if isinstance(data, dict) else []:
        if isinstance(track, dict):
            rows.append({**track, "thumbnails": track.get("thumbnail") or track.get("thumbnails"),
                         "duration": track.get("length") or track.get("duration")})
    return parse_songs(rows, limit)


def song_artist(album: Album) -> str:
    """The artist of a song shown as an album ('Song  ·  Artist  ·  3:20'), '' for anything else."""
    if not album.ident.startswith(SONG_PREFIX):
        return ""
    bits = [b.strip() for b in album.detail.split("\u00b7")]
    return bits[1] if len(bits) >= 2 and bits[0] == "Song" and not re.fullmatch(r"\d+:\d\d", bits[1]) else ""


@dataclass(frozen=True)
class TopResult:
    """What YouTube Music thinks the search is for: an artist, a song or an album."""
    kind: str  # "artist" | "song" | "album"
    artist: Artist | None = None
    album: Album | None = None


def parse_top_result(rows: list[dict]) -> TopResult | None:
    """The 'Top result' of an unfiltered search. Only artists, songs (and videos, which YouTube files music under) and
    albums are used; a playlist or a podcast as the top result is left out."""
    row = next((r for r in rows or () if str(r.get("category") or "").casefold() == "top result"), None)
    if row is None:
        return None
    kind = str(row.get("resultType") or "").casefold()
    if kind == "artist":
        found = parse_artists([row])
        return TopResult("artist", artist=found[0]) if found else None
    if kind in ("song", "video"):
        found = parse_songs([row], 1)
        return TopResult("song", album=found[0]) if found else None
    if kind == "album":
        found = parse_albums([row])
        return TopResult("album", album=found[0]) if found else None
    return None


@dataclass
class ArtistPage:
    """Everything the artist page shows: the header (name, picture, words) and every shelf."""
    ident: str
    name: str
    description: str = ""
    subscribers: str = ""
    views: str = ""
    art: str = ""  # the wide header picture (also the round one on a tile)
    songs: list[Album] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)
    singles: list[Album] = field(default_factory=list)
    similar: list[Artist] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what could not be loaded (the page still shows the rest)


def parse_similar(section) -> list[Artist]:
    rows = (section or {}).get("results") if isinstance(section, dict) else None
    return [Artist(r["browseId"], r["title"], _art(r), r.get("subscribers") or "")
            for r in rows or () if isinstance(r, dict) and r.get("browseId") and r.get("title")]


def parse_artist_page(data: dict, ident: str, disco: Discography | None = None) -> ArtistPage:
    """The artist page from ytmusicapi's get_artist(): header, top songs and similar artists; `disco` carries the albums."""
    page = ArtistPage(ident, str(data.get("name") or ""), str(data.get("description") or "").strip(),
                      str(data.get("subscribers") or ""), str(data.get("views") or ""), _art(data))
    page.songs = parse_songs((data.get("songs") or {}).get("results") or [], 10)
    page.similar = parse_similar(data.get("related"))
    if disco is not None:
        page.albums, page.singles = disco.albums, disco.singles
        if disco.failed_sections:
            page.notes.append("Couldn't load the full album list")
    return page


# ---- Explore: charts and moods --------------------------------------------------------------------------
@dataclass
class Charts:
    songs: list[Album] = field(default_factory=list)
    artists: list[Artist] = field(default_factory=list)
    lists: list[Album] = field(default_factory=list)  # genre playlists the chart page offers
    playlist_id: str = ""  # the songs chart's own playlist, read when the chart came with no rows


def _playlist_id(value) -> str:
    return value[2:] if isinstance(value, str) and value.startswith("VL") else (value if isinstance(value, str) else "")


def parse_playlists(rows: list[dict]) -> list[Album]:
    """Playlists YouTube Music made (mood and genre lists, chart lists): streamed through yt-dlp like any playlist."""
    out, seen = [], set()
    for row in rows or ():
        ident, title = _playlist_id(row.get("playlistId") or row.get("browseId")), str(row.get("title") or "").strip()
        if not ident or not title or ident in seen or ident.startswith(("MPRE", "UC")):
            continue
        seen.add(ident)
        out.append(Album(SONG_PROVIDER, ident, title, str(row.get("description") or "").strip()[:80] or "Playlist", 1.0, _art(row)))
    return out


def _video_rows(node):
    """Every dict with a video id inside a nested answer."""
    if isinstance(node, dict):
        if node.get("videoId"):
            yield node
        else:
            for value in node.values():
                yield from _video_rows(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _video_rows(value)


def parse_charts(data: dict) -> Charts:
    """ytmusicapi's get_charts(). Its shape differs by country and version, so every section is read only if it is there:
    chart lists of songs or videos (anything with a video id is a song), the artists chart, and genre playlists."""
    out = Charts()
    data = data if isinstance(data, dict) else {}
    seen: set[str] = set()
    for key in ("songs", "videos", "daily", "weekly"):
        section = data.get(key)
        items = section.get("items") if isinstance(section, dict) else section if isinstance(section, list) else None
        for album in parse_songs([i for i in items or () if isinstance(i, dict)], 50):
            if album.ident not in seen:
                seen.add(album.ident)
                out.songs.append(album)
    if not out.songs:  # the chart's shape changes: take any song or video row found anywhere outside the artists list
        rows = list(_video_rows({k: v for k, v in data.items() if k not in ("artists", "genres", "countries")}))
        for album in parse_songs(rows, 50):
            if album.ident not in seen:
                seen.add(album.ident)
                out.songs.append(album)
    out.playlist_id = next((str(sec["playlist"]) for key in ("songs", "videos", "daily", "weekly")
                            if isinstance(sec := data.get(key), dict) and sec.get("playlist")), "")
    section = data.get("artists")
    items = section.get("items") if isinstance(section, dict) else section if isinstance(section, list) else None
    out.artists = [Artist(i["browseId"], i["title"], _art(i), i.get("subscribers") or "")
                   for i in items or () if isinstance(i, dict) and i.get("browseId") and i.get("title")]
    genres = data.get("genres")
    out.lists = parse_playlists([g for g in genres or () if isinstance(g, dict)]) if isinstance(genres, list) else []
    return out


def parse_moods(data: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """ytmusicapi's get_mood_categories(): [(section, [(title, params)])], e.g. ('Moods & moments', [('Chill', '...')])."""
    out = []
    for section, rows in (data or {}).items() if isinstance(data, dict) else ():
        picks = [(str(r["title"]), str(r["params"])) for r in rows or () if isinstance(r, dict) and r.get("title") and r.get("params")]
        if picks:
            out.append((str(section), picks))
    return out


def _discography(client, artist: dict) -> Discography:
    """An artist's albums and singles from a get_artist() answer: the full lists when YouTube Music offers them, else the
    few shown on the artist's page."""
    rows = []
    album_previews = []
    limits = {}
    failed_sections = set()
    for key in ("albums", "singles"):
        section = artist.get(key) or {}
        previews = section.get("results") or []
        releases = previews
        using_previews = True
        if section.get("browseId") and section.get("params"):
            try:
                releases = client.get_artist_albums(section["browseId"], section["params"], limit=RELEASES_PER_SECTION)
            except Exception:
                failed_sections.add(key)
            else:
                using_previews = False
        if len(releases) >= RELEASES_PER_SECTION:
            limits[key] = RELEASES_PER_SECTION
        bounded = releases[:RELEASES_PER_SECTION]
        if key == "albums" and using_previews:
            album_previews = bounded
        elif key == "albums":
            # Recover missing playback IDs for entries within the full-list bound.
            previews_by_id = {row["browseId"]: row for row in previews[:RELEASES_PER_SECTION]
                              if row.get("browseId") and row.get("audioPlaylistId")}
            for row in bounded:
                preview = previews_by_id.get(row.get("browseId"))
                if preview and not (row.get("playlistId") or row.get("audioPlaylistId")):
                    album_previews.append(preview)
                else:
                    rows.append(row)
        else:
            rows.extend(bounded)
    result = parse_releases(rows, album_previews=album_previews)
    result.limits = limits
    result.failed_sections = failed_sections
    return result


class ArtistProvider:
    def __init__(self, client=None):
        self._client = client

    def _get_client(self):
        if self._client is None:
            try:
                from ytmusicapi import YTMusic
            except ImportError as exc:
                raise LinkError("Artist search needs ytmusicapi (pip install ytmusicapi)") from exc
            self._client = YTMusic()
        return self._client

    def search(self, query: str, limit: int = 30) -> list[Artist]:
        try:
            return parse_artists(self._get_client().search(query, filter="artists", limit=limit))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music artist search failed: {describe_error(exc)}") from exc

    def search_albums(self, query: str, limit: int = 20) -> list[Album]:
        try:
            return parse_albums(self._get_client().search(query, filter="albums", limit=limit))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music album search failed: {describe_error(exc)}") from exc

    def releases(self, artist_id: str) -> Discography:
        try:
            client = self._get_client()
            return _discography(client, client.get_artist(artist_id))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music could not load releases: {describe_error(exc)}") from exc

    def search_songs(self, query: str, limit: int = SONGS_SHOWN) -> list[Album]:
        try:
            return parse_songs(self._get_client().search(query, filter="songs", limit=limit), limit)
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music song search failed: {describe_error(exc)}") from exc

    def related(self, video_id: str, limit: int = 25) -> list[Album]:
        """The songs YouTube Music's radio plays after this one (its 'Up next'), the first being the song itself."""
        try:
            return parse_related(self._get_client().get_watch_playlist(videoId=video_id, radio=True, limit=limit))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music radio failed: {describe_error(exc)}") from exc

    def top_result(self, query: str) -> TopResult | None:
        try:
            return parse_top_result(self._get_client().search(query, limit=10))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music search failed: {describe_error(exc)}") from exc

    def artist_page(self, artist_id: str) -> ArtistPage:
        """The whole artist page in one go: header, top songs, albums, singles and similar artists."""
        try:
            client = self._get_client()
            data = client.get_artist(artist_id)
            return parse_artist_page(data, artist_id, _discography(client, data))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music could not load that artist: {describe_error(exc)}") from exc

    def charts(self, country: str = DEFAULT_REGION) -> Charts:
        try:
            client = self._get_client()
            charts = parse_charts(client.get_charts(country))
            if not charts.songs:  # the chart came with no rows: read its playlist, else YouTube Music's own search
                try:
                    if charts.playlist_id:
                        rows = client.get_playlist(charts.playlist_id, limit=50).get("tracks") or []
                        charts.songs = parse_songs(rows, 50)
                except Exception:
                    pass
                if not charts.songs:
                    try:
                        charts.songs = parse_songs(client.search("top songs", filter="songs", limit=30), 30)
                    except Exception:
                        pass
            return charts
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music charts failed: {describe_error(exc)}") from exc

    def moods(self) -> list[tuple[str, list[tuple[str, str]]]]:
        try:
            return parse_moods(self._get_client().get_mood_categories())
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music moods failed: {describe_error(exc)}") from exc

    def mood_playlists(self, params: str) -> list[Album]:
        try:
            return parse_playlists(self._get_client().get_mood_playlists(params))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music mood playlists failed: {describe_error(exc)}") from exc


# ---- remembering answers --------------------------------------------------------------------------------
def remembered(store, key: str, ttl: float, compute: Callable[[], object], dump: Callable[[object], object],
               load: Callable[[object], object], bypass: bool = False):
    """`compute()`, kept in the store for `ttl` seconds. `bypass` (Shift) asks again and replaces what was kept. A damaged
    or empty remembered answer is asked for again; an empty new answer is not kept."""
    if store is not None and not bypass:
        kept = store.web_get(key, ttl)
        if kept is not None:
            try:
                value = load(kept)
            except (KeyError, TypeError, ValueError):
                value = None
            if value:
                return value
    value = compute()
    if store is not None and value:
        store.web_put(key, dump(value))
    return value


def _dump_artists(artists: list[Artist]) -> list[dict]:
    return [{"ident": a.ident, "name": a.name, "art": a.art, "subtitle": a.subtitle} for a in artists]


def _load_artists(rows) -> list[Artist]:
    return [Artist(r["ident"], r["name"], r.get("art", ""), r.get("subtitle", "")) for r in rows]


def _dump_top(top: TopResult | None) -> dict | None:
    if top is None:
        return None
    return {"kind": top.kind, "artist": _dump_artists([top.artist])[0] if top.artist else None,
            "album": _albums_to_json([top.album])[0] if top.album else None}


def _load_top(data) -> TopResult | None:
    if not data:
        return None
    return TopResult(data["kind"], _load_artists([data["artist"]])[0] if data.get("artist") else None,
                     _albums_from_json([data["album"]])[0] if data.get("album") else None)


def _dump_page(page: ArtistPage) -> dict:
    return {"ident": page.ident, "name": page.name, "description": page.description, "subscribers": page.subscribers,
            "views": page.views, "art": page.art, "songs": _albums_to_json(page.songs), "albums": _albums_to_json(page.albums),
            "singles": _albums_to_json(page.singles), "similar": _dump_artists(page.similar), "notes": page.notes}


def _load_page(d) -> ArtistPage:
    return ArtistPage(d["ident"], d["name"], d.get("description", ""), d.get("subscribers", ""), d.get("views", ""), d.get("art", ""),
                      _albums_from_json(d.get("songs", [])), _albums_from_json(d.get("albums", [])),
                      _albums_from_json(d.get("singles", [])), _load_artists(d.get("similar", [])), list(d.get("notes", [])))


def _dump_charts(c: Charts) -> dict:
    return {"songs": _albums_to_json(c.songs), "artists": _dump_artists(c.artists), "lists": _albums_to_json(c.lists)}


def _load_charts(d) -> Charts:
    return Charts(_albums_from_json(d.get("songs", [])), _load_artists(d.get("artists", [])), _albums_from_json(d.get("lists", [])))


def _dump_moods(moods) -> list:
    return [[section, [list(p) for p in picks]] for section, picks in moods]


def _load_moods(rows) -> list:
    return [(section, [(t, p) for t, p in picks]) for section, picks in rows]


def _ask(kind: str, args: tuple, store, bypass: bool):
    """One lookup, answered from the store when it was asked for recently. Each kind has its own key and lifetime."""
    provider = ArtistProvider()
    text = (args[0] if args else "").strip().casefold()
    if kind == "artists":
        return remembered(store, f"yt:artists:{text}", SEARCH_TTL, lambda: provider.search(*args), _dump_artists, _load_artists, bypass)
    if kind == "albums":
        return remembered(store, f"yt:albums:{text}", SEARCH_TTL, lambda: provider.search_albums(*args), _albums_to_json,
                          _albums_from_json, bypass)
    if kind == "songs":
        return remembered(store, f"yt:songs:{text}", SEARCH_TTL, lambda: provider.search_songs(*args), _albums_to_json,
                          _albums_from_json, bypass)
    if kind == "top":
        top = remembered(store, f"yt:top:{text}", SEARCH_TTL, lambda: provider.top_result(*args) or "none",
                         lambda v: _dump_top(v) if isinstance(v, TopResult) else v, lambda d: _load_top(d) if isinstance(d, dict) else d,
                         bypass)
        return top if isinstance(top, TopResult) else None
    if kind == "releases":
        return provider.releases(*args)
    if kind == "page":
        return remembered(store, f"yt:page:{args[0]}", PAGE_TTL, lambda: provider.artist_page(*args), _dump_page, _load_page, bypass)
    if kind == "charts":
        return remembered(store, f"yt:charts:{text or DEFAULT_REGION.casefold()}", PAGE_TTL, lambda: provider.charts(*args), _dump_charts, _load_charts,
                          bypass)
    if kind == "moods":
        return remembered(store, "yt:moods", MOODS_TTL, provider.moods, _dump_moods, _load_moods, bypass)
    if kind == "mood_playlists":
        return remembered(store, f"yt:mood:{args[0]}", PAGE_TTL, lambda: provider.mood_playlists(*args), _albums_to_json,
                          _albums_from_json, bypass)
    ident, title = args
    return files_for(title, Album("ytmusic", ident, title))


def fetch(post, token: int, kind: str, *args: str, store=None, bypass: bool = False) -> None:
    """Fetch using a worker-owned client or album, then post to the UI queue. With a `store` (the media store) answers are
    remembered for a while, so a search typed again or a page opened again is there at once; `bypass` asks again."""
    try:
        result = _ask(kind, args, store, bypass)
    except Exception as exc:
        post((f"ar_{kind}", token, None, describe_error(exc)))
    else:
        post((f"ar_{kind}", token, result, ""))
