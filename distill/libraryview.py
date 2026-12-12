"""The one Library page: the same collection seen as Albums, Artists, Songs or Playlists, whether an item is streamed or
saved on this computer. Plain functions over what the media store holds: no Qt, so each rule is tested.

  Albums     every album, one tile per release: a copy saved on disk and the same release kept for streaming are one tile
  Artists    artists you follow, and the artists of the albums and songs you keep
  Songs      liked tracks, and songs kept on their own
  Playlists  your own lists and the favourites list
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import homefeed
from . import soundtracks as st
from .mediastore import LibraryEntry

FILTERS = (("albums", "Albums"), ("artists", "Artists"), ("songs", "Songs"), ("playlists", "Playlists"))
SONG_PREFIX = "v:"


def sort_key(name: str) -> tuple[str, str]:
    """A name's place in an alphabetical list: case never matters and a leading 'The ' is ignored ('The O'Jays' sits under O)."""
    low = (name or "").strip().casefold()
    return (low[4:] if low.startswith("the ") and len(low) > 4 else low, low)


def is_song(entry: LibraryEntry) -> bool:
    return entry.ident.startswith(SONG_PREFIX)


def release_key_of(title: str) -> str:
    """Titles that name one release ('Celeste' and 'Celeste Original Soundtrack') share a key."""
    return st.album_merge_key(title) or title.casefold()


def release_key(entry: LibraryEntry) -> str:
    return release_key_of(entry.title)


@dataclass
class AlbumItem:
    """One tile of the Albums filter."""
    entry: LibraryEntry  # what the tile shows: the copy on disk when there is one
    saved: bool  # a copy is on this computer
    remotes: list[LibraryEntry] = field(default_factory=list)  # the streamed copies of the same release

    @property
    def streamed(self) -> bool:
        return bool(self.remotes)

    @property
    def badge(self) -> str:
        if self.saved:
            return "Saved + streaming" if self.streamed else "Saved on disk"
        return "Streaming"

    @property
    def downloadable(self) -> bool:
        """Worth offering a Download: it is streamed only (nothing saved yet). Whether a source has it is asked separately."""
        return self.streamed and not self.saved


def album_items(entries: list[LibraryEntry]) -> list[AlbumItem]:
    """One item per release, in the order of `entries`. Songs kept on their own are not albums (see song_items)."""
    albums = [e for e in entries if not is_song(e)]
    saved = {release_key(e): e for e in albums if e.source == st.LOCAL_SOURCE}
    streamed: dict[str, list[LibraryEntry]] = {}
    for e in albums:
        if e.source != st.LOCAL_SOURCE:
            streamed.setdefault(release_key(e), []).append(e)
    out, done = [], set()
    for e in albums:
        key = release_key(e)
        if e.source == st.LOCAL_SOURCE:
            out.append(AlbumItem(e, True, streamed.get(key, [])))
        elif key in saved:
            continue  # the same release is saved on disk: the tile of the saved copy stands for both
        elif key not in done:
            done.add(key)  # two streamed copies of one release (YouTube and YouTube Music) are one tile too
            out.append(AlbumItem(e, False, streamed[key]))
    return out


@dataclass
class ArtistItem:
    name: str
    record: st.Album | None = None  # the followed artist's own record (None: known only by name, from an album)
    albums: int = 0  # albums and songs kept by this artist

    @property
    def followed(self) -> bool:
        return self.record is not None


def artist_items(entries: list[LibraryEntry], followed: list[st.Album]) -> list[ArtistItem]:
    """Every artist you follow and every artist of what is kept, alphabetically (followed or not: the tile says which)."""
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    for e in entries:
        name = homefeed.artist_of(e.album())
        if name:
            counts[name.casefold()] = counts.get(name.casefold(), 0) + 1
            names.setdefault(name.casefold(), name)
    out, taken = [], set()
    for rec in followed:
        key = rec.title.casefold()
        taken.add(key)
        out.append(ArtistItem(rec.title, rec, counts.get(key, 0)))
    out += [ArtistItem(names[k], None, counts[k]) for k in counts if k not in taken]
    return sorted(out, key=lambda a: sort_key(a.name))


def song_items(entries: list[LibraryEntry]) -> list[LibraryEntry]:
    """Songs kept on their own (an album of one track), alphabetically."""
    return sorted((e for e in entries if is_song(e)), key=lambda e: sort_key(e.title))


def matches(entry_title: str, text: str) -> bool:
    return not text.strip() or text.strip().casefold() in entry_title.casefold()
