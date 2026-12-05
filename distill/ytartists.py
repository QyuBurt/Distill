"""Anonymous YouTube Music artist and release metadata."""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import chain

from .downloads import LinkError, describe_error
from .soundtracks import Album, files_for


RELEASES_PER_SECTION = 100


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


def _art(row: dict) -> str:
    # ytmusicapi lists thumbnails from smallest to largest.
    return next((img["url"] for img in reversed(row.get("thumbnails") or []) if img.get("url")), "")


def parse_artists(rows: list[dict]) -> list[Artist]:
    return [Artist(row["browseId"], row["artist"], _art(row), row.get("subscribers") or "")
            for row in rows if row.get("browseId") and row.get("artist")]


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

    def releases(self, artist_id: str) -> Discography:
        try:
            client = self._get_client()
            artist = client.get_artist(artist_id)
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
                        releases = client.get_artist_albums(section["browseId"], section["params"],
                                                            limit=RELEASES_PER_SECTION)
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
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(f"YouTube Music could not load releases: {describe_error(exc)}") from exc


def fetch(post, token: int, kind: str, *args: str) -> None:
    """Fetch using a worker-owned client or album, then post to the UI queue."""
    try:
        if kind == "artists":
            result = ArtistProvider().search(*args)
        elif kind == "releases":
            result = ArtistProvider().releases(*args)
        else:
            ident, title = args
            result = files_for(title, Album("ytmusic", ident, title))
    except Exception as exc:
        post((f"ar_{kind}", token, None, describe_error(exc)))
    else:
        post((f"ar_{kind}", token, result, ""))
