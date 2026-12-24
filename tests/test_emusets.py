"""EmuMovies art sets (one zip per platform and kind) and manuals (one PDF per game), using the folder and file names of the real server:
the zip is downloaded whole, the games are matched inside it, only the matches are kept, and the zip is deleted or kept for games added later."""
from __future__ import annotations

import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from distill import emumovies as em
from distill import emusets as es
from distill import ftpclient
from distill import gamemedia as mm
from distill import mediascrape as ms

CREDS = ("someone", "secret")
PNG = b"\x89PNG\r\n\x1a\n" + bytes(80)
PDF = b"%PDF-1.4\n" + bytes(200)

BOXES = "Sega Dreamcast (Boxes-2D)(ReDump)(EM 2.1).zip"
DISCS_EU = "Sega Dreamcast - Europe (Discs)(Robin55 1.0).zip"
TREE = {
    "/Official/Artwork": [("Sega Dreamcast", True, None), ("Sony PlayStation", True, None)],
    "/Official/Artwork/Sega Dreamcast": [(BOXES, False, 275), (DISCS_EU, False, 94), ("Sega Dreamcast (Logos)(EM 2.1).zip", False, 10)],
    "/Official/Game Manuals": [("Sega Dreamcast (Game Manuals)(ReDump)(EM 2.1)", True, None)],
    "/Official/Game Manuals/Sega Dreamcast (Game Manuals)(ReDump)(EM 2.1)": [("Sega Dreamcast - Europe (Game Manuals)(ReDump)(EM 2.1)", True, None)],
    "/Official/Game Manuals/Sega Dreamcast (Game Manuals)(ReDump)(EM 2.1)/Sega Dreamcast - Europe (Game Manuals)(ReDump)(EM 2.1)": [
        ("AeroWings (Europe) (En,Fr,De).pdf", False, 11), ("Other Game (Europe).pdf", False, 5)],
}


class FakeSession:
    opened = 0

    def __init__(self, creds, connect=None):
        FakeSession.opened += 1

    def listing(self, folder):
        return TREE.get(folder, [])

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        pass


def make_zip(path: Path, names: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for n in names:
            zf.writestr(f"Sega Dreamcast (Boxes-2D)/{n}", PNG)
        zf.writestr("readme.txt", "not a picture")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for p in (mock.patch.object(mm, "MEDIA_DIR", self.root / "data" / "media"), mock.patch.object(em, "Session", FakeSession),
                  mock.patch.object(em, "credentials", lambda: CREDS)):
            p.start()
            self.addCleanup(p.stop)
        FakeSession.opened = 0
        self.downloads: list[str] = []
        self.source = make_zip(self.root / "src" / BOXES, ["AeroWings (Europe) (En,Fr,De).png", "Shenmue (USA).png", "Leftover Game (USA).png"])

        def fake_download(path, dest, size, progress, stop, creds=None, wait=None):
            self.downloads.append(path.rsplit("/", 1)[-1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(self.source.read_bytes())
            return dest

        p = mock.patch.object(es, "download", fake_download)
        p.start()
        self.addCleanup(p.stop)

    def items(self):
        return [es.SetItem("cover", "k1", "g1", "AeroWings", "Dreamcast", "Europe", "AeroWings (Europe) (En,Fr,De)"),
                es.SetItem("cover", "k2", "g2", "Shenmue", "Dreamcast", "USA"),
                es.SetItem("cover", "k3", "g3", "Not In The Set", "Dreamcast")]


class Names(unittest.TestCase):
    def test_the_real_zip_names_say_what_they_hold(self):
        self.assertEqual(es.parse_set_name(BOXES), ("cover", ""))
        self.assertEqual(es.parse_set_name(DISCS_EU), ("disc", "Europe"))
        self.assertEqual(es.parse_set_name("Nintendo 64 (Cartridges)(EM 1.0).zip"), ("cart", ""))
        self.assertEqual(es.parse_set_name("Sega Dreamcast (Logos)(EM 2.1).zip"), ("logo", ""))
        self.assertIsNone(es.parse_set_name("Sega Dreamcast (Boxes-3D)(EM 2.1).zip"))  # (a kind that is not used here)
        self.assertIsNone(es.parse_set_name("AeroWings (Europe) (En,Fr,De).pdf"))

    def test_a_platform_lists_its_boxes_and_discs_and_leaves_the_rest(self):
        found = es.art_sets(FakeSession(CREDS), "Dreamcast")
        self.assertEqual([(f.kind, f.region) for f in found], [("cover", ""), ("logo", ""), ("disc", "Europe")])  # (every region first)
        self.assertEqual(es.art_sets(FakeSession(CREDS), "Atari 2600"), [])


class ArtSets(Base):
    def run_sets(self, items, keep):
        got = []
        stored = []
        es.fetch_art_sets(items, keep, lambda: False, lambda item, data: (stored.append(item.name), True)[1], got.append)
        return got, stored

    def test_matches_are_kept_the_rest_is_never_taken_out_and_the_zip_goes(self):
        got, stored = self.run_sets(self.items(), keep=False)
        self.assertEqual(sorted(i.name for i in got), ["AeroWings", "Shenmue"])
        self.assertEqual(sorted(stored), ["AeroWings", "Shenmue"])  # (Leftover Game was never taken out of the zip)
        self.assertEqual(self.downloads, [BOXES])  # (the disc set was not wanted: no discs asked for)
        self.assertEqual(es.cached_sets("Dreamcast"), [])
        self.assertFalse(list((self.root / "data" / "emusets").rglob("*.zip")))

    def test_a_kept_set_matches_games_added_later_without_downloading_again(self):
        self.run_sets(self.items()[:1], keep=True)
        self.assertEqual(len(es.cached_sets("Dreamcast")), 1)
        self.downloads.clear()
        later = [es.SetItem("cover", "k9", "g9", "Shenmue", "Dreamcast", "USA")]  # (a game added since)
        got, _stored = self.run_sets(later, keep=True)
        self.assertEqual([i.name for i in got], ["Shenmue"])
        self.assertEqual(self.downloads, [])

    def test_a_damaged_zip_is_dropped_and_the_games_left_for_the_usual_look_up(self):
        self.source.write_bytes(b"this is not a zip")
        got, _s = self.run_sets(self.items(), keep=True)
        self.assertEqual(got, [])
        self.assertEqual(es.cached_sets("Dreamcast"), [])

    def test_stopping_ends_it_at_once(self):
        got = []
        es.fetch_art_sets(self.items(), False, lambda: True, lambda i, d: True, got.append)
        self.assertEqual((got, self.downloads), ([], []))

    def test_cartridge_and_disc_pictures_are_kept_as_fetched_art(self):
        self.assertTrue(es.store_art("k1", "disc", PNG))
        self.assertEqual(mm.art_state("k1", "disc"), "auto")  # (not the player's own: a later fetch may replace it)
        self.assertFalse(es.store_art("k1", "disc", PNG))  # (never over one that is there)
        mm.turn_art_off("k2", "cart")
        self.assertFalse(es.store_art("k2", "cart", PNG))
        self.assertFalse(es.store_art("k3", "disc", b"not a picture"))


class Resuming(unittest.TestCase):
    def test_a_cut_short_download_carries_on_from_where_it_stopped(self):
        data = bytes(range(256)) * 4000  # about 1 MB
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "set.zip"
        starts = []

        class Stream:
            def __init__(self, url, rest=0, creds=None):
                starts.append(rest)
                self.status, self.size, self._pos = (206 if rest else 200), len(data), rest

            def read(self, n=65536):
                chunk = data[self._pos:self._pos + n]
                self._pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                pass

        calls = {"n": 0}

        def stop():
            calls["n"] += 1
            return calls["n"] > 2  # (after a couple of chunks)

        with mock.patch.object(ftpclient, "FtpStream", Stream):
            with self.assertRaises(es.Stopped):
                es.download("/x/set.zip", dest, len(data), lambda d, t: None, stop)
            part = dest.with_name("set.zip.part")
            self.assertTrue(part.is_file())
            have = part.stat().st_size
            self.assertGreater(have, 0)
            es.download("/x/set.zip", dest, len(data), lambda d, t: None, lambda: False)
        self.assertEqual(starts, [0, have])
        self.assertEqual(dest.read_bytes(), data)
        self.assertFalse(part.exists())


class Manuals(Base):
    def test_a_platforms_pdfs_are_matched_by_name_and_only_those_downloaded(self):
        fetched = []

        def fetch_file(path, dest, size, progress, stop, creds=None):
            fetched.append(path.rsplit("/", 1)[-1])
            dest.write_bytes(PDF)
            return dest

        items = [es.SetItem("manual", "k1", "g1", "AeroWings", "Dreamcast", "Europe", "AeroWings (Europe) (En,Fr,De)"),
                 es.SetItem("manual", "k2", "g2", "Shenmue", "Dreamcast", "USA")]
        results = {}
        es.fetch_manuals(items, lambda: False, lambda item, outcome: results.__setitem__(item.gid, outcome), workers=1, fetch_file=fetch_file)
        self.assertEqual(results, {"g1": "found", "g2": "missed"})
        self.assertEqual(fetched, ["AeroWings (Europe) (En,Fr,De).pdf"])  # (Other Game was not downloaded)
        self.assertIsNotNone(mm.cached_manual("g1"))
        self.assertTrue(mm.recently_missed("g2", "manual"))
        self.assertEqual(FakeSession.opened, 1)  # (one sign-in for the platform)

    def test_a_download_that_is_not_a_pdf_is_an_error_not_a_manual(self):
        def fetch_file(path, dest, size, progress, stop, creds=None):
            dest.write_bytes(b"<html>nope</html>")
            return dest

        results = {}
        es.fetch_manuals([es.SetItem("manual", "k1", "g1", "AeroWings", "Dreamcast", "Europe", "AeroWings (Europe) (En,Fr,De)")], lambda: False,
                         lambda item, outcome: results.__setitem__(item.gid, outcome), workers=1, fetch_file=fetch_file)
        self.assertEqual(results, {"g1": "error"})
        self.assertIsNone(mm.cached_manual("g1"))


class InTheRun(Base):
    def test_a_game_with_its_cover_from_a_set_is_not_looked_up_again(self):
        asked = []
        stored = []
        hooks = ms.CoverHooks(lambda gid, retry: True, lambda gid, retry: (asked.append(gid), False)[1], video_meta=lambda gid: ("USA", ""),
                              cover_store=lambda gid, data: (stored.append(gid), True)[1])
        jobs = ms.build_jobs([("k1", "AeroWings", "Dreamcast", "g1"), ("k2", "Shenmue", "Dreamcast", "g2"), ("k3", "Unknown Game", "Dreamcast", "g3")],
                             ["cover"], False, hooks)
        with mock.patch.object(ms, "fetch_one", return_value=False):
            tally = ms.scrape(jobs, "", False, lambda p: None, lambda: False, workers=1, pause=0, covers=hooks, use_sets=True)
        # the sets (a zip with three pictures) gave the two games they have; only the third was looked up the usual way
        self.assertEqual(sorted(stored), ["g1", "g2"])
        self.assertEqual(asked, ["g3"])
        self.assertEqual((tally.found["cover"], tally.missed["cover"], tally.games), (2, 1, 3))

    def test_manuals_are_wanted_only_with_a_login_and_without_one_already(self):
        index = ms.MediaIndex.scan()
        index.video_ok = True
        self.assertTrue(ms.lacks("k1", "Dreamcast", "manual", False, "g1", index=index))
        (mm._dir() / "manual_g1.pdf").write_bytes(PDF)
        have = ms.MediaIndex.scan()  # (read again: the game now has one)
        have.video_ok = True
        self.assertFalse(ms.lacks("k1", "Dreamcast", "manual", False, "g1", index=have))
        no_login = ms.MediaIndex.scan()
        no_login.video_ok = False
        self.assertFalse(ms.lacks("k2", "Dreamcast", "manual", False, "g2", index=no_login))


if __name__ == "__main__":
    unittest.main()
