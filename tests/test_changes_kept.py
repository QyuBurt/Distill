"""A tripwire for the YouTube Music import / Library / album-tile work (changes/CHANGES_YOUTUBE_IMPORT.txt).

If an older copy of a file is copied over a newer one, a feature quietly disappears and nothing else fails. These tests look for one
telltale piece of each feature in the file that holds it, so the failure names the feature and the file to put back.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (what the person sees, file, a piece of code that only exists while it is there)
FEATURES = [
    ("Import from YouTube Music: the importer", "distill/ytimport.py", "def run_import"),
    ("Import from YouTube Music: button and background worker", "distill/ui/soundtrack_page.py", "def _yti_worker"),
    ("Import from YouTube Music: its progress events are handled", "distill/ui/resonance.py", 'kind == "ar_import"'),
    ("Import from YouTube Music: a job the bottom bar can show", "distill/runview.py", "IMPORT"),
    ("Import from YouTube Music: what the bottom bar says", "distill/ui/run_panel.py", "def _import_target"),
    ("Import from YouTube Music: the bottom bar is told", "distill/ui/main_window.py", "self._import_target()"),
    ("Library is alphabetical: names ignore case and a leading 'The'", "distill/libraryview.py", "def sort_key"),
    ("Library is alphabetical: artists A to Z", "distill/libraryview.py", "sorted(out, key=lambda a: sort_key"),
    ("Library is alphabetical: songs A to Z", "distill/libraryview.py", "key=lambda e: sort_key(e.title)"),
    ("Library is alphabetical: albums open sorted by Title", "distill/ui/resonance.py", 'findData("title")'),
    ("Library is alphabetical: kept and liked songs in one list", "distill/ui/resonance.py", "merged = ["),
    ("Library is alphabetical: playlist picker", "distill/ui/soundtrack_page.py", "libraryview.sort_key(p[1])"),
    ("Library filter buttons keep one weight (no clipped 'Artists')", "distill/ui/resonance.py", "padding: 6px 18px; font-weight: 600"),
    ("Artist name under an album is a link", "distill/ui/albumview.py", "def _over_artist"),
    ("Artist link opens the artist (opener is set)", "distill/ui/resonance.py", "AlbumTile.artist_opener = "),
    ("Artist link on Library album tiles", "distill/ui/resonance.py", "artist=homefeed.artist_of(album)"),
    ("Artist link on browse tiles", "distill/ui/soundtrack_page.py", "AUDIO_OK, artist=homefeed.artist_of(album))"),
    ("Artist link on search result tiles", "distill/ui/soundtrack_page.py", "artist=homefeed.artist_of(album))"),
    ("Library artist tiles: just picture and a centred name", "distill/ui/resonance.py", "round_cover=True, center=True"),
    ("Play on an album tile plays it without opening it", "distill/ui/resonance.py", "def _rs_play_album"),
    ("Play without opening: the tracks start the queue", "distill/ui/resonance.py", 'play_next == "play"'),
    ("Play without opening: the album's right-click Play", "distill/ui/soundtrack_page.py", "play.triggered.connect(lambda: self._rs_play_album(album))"),
    ("Play without opening: browse tiles", "distill/ui/soundtrack_page.py", "tile.played.connect(lambda a=album: self._rs_play_album(a))"),
    ("Album page: star, download and more buttons have no square background", "distill/ui/albumview.py", 'IconButton("more", "More", 40, 20)'),
    ("Album page: slim pause bars", "distill/ui/albumview.py", "(-6.0, -8.0)"),
]


class ChangesKept(unittest.TestCase):
    def test_every_feature_is_still_in_the_code(self):
        lost = []
        for what, name, marker in FEATURES:
            path = ROOT / name
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            if marker not in text:
                lost.append(f"  - {what}  (put back {name})")
        self.assertEqual(lost, [], "\nThese changes are missing, probably from an older copy of a file:\n" + "\n".join(lost))

    def test_nothing_still_opens_an_album_just_to_play_it_from_a_play_button(self):
        left = []
        for name in ("distill/ui/resonance.py", "distill/ui/soundtrack_page.py", "distill/ui/artists_tab.py"):
            for n, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1):
                if ".played.connect" in line and "_st_open_album" in line:
                    left.append(f"  - {name}:{n}")
        self.assertEqual(left, [], "\nA play button opens the album again at:\n" + "\n".join(left))


if __name__ == "__main__":
    unittest.main()
