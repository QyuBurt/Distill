"""Clear logos (EmuMovies sets, then LaunchBox, then SteamGridDB) and where attract mode puts a game's disc or cartridge."""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from distill import attractmath as am
from distill import emusets
from distill import gamemedia as mm

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class Logos(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name) / "media"
        self.dir.mkdir()
        patch = mock.patch.object(mm, "_dir", lambda: self.dir)
        patch.start()
        self.addCleanup(patch.stop)

    def test_set_names(self):
        for name in ("Sega Saturn (Logos)(Redump)(EM 2.2).zip", "Atari ST (Game Logos-Clear)(EM 2.0).zip"):
            self.assertEqual(emusets.parse_set_name(name), ("logo", ""))

    def test_launchbox_clear_logo_is_collected(self):
        self.assertEqual(mm._kind_of("clear logo")[0], "logo")

    def test_order(self):
        asked = []
        with mock.patch.object(emusets, "kept_logo", lambda *a: asked.append("emumovies")), \
             mock.patch.object(mm, "lb_game_id", lambda *a: "1"), \
             mock.patch.object(mm, "launchbox_images", lambda i: asked.append("launchbox") or {}), \
             mock.patch.object(mm, "_sgdb_picture", lambda *a: asked.append("steamgriddb") and False):
            self.assertIsNone(mm.fetch_logo("g", "Game", "Sega Saturn", "key"))
        self.assertEqual(asked, ["emumovies", "launchbox", "steamgriddb"])

    def test_a_kept_emumovies_set_is_enough(self):
        zp = Path(self.dir) / "Sega Saturn (Logos)(EM 2.2).zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("Game (USA).png", PNG)
        with mock.patch.object(emusets, "cached_sets", lambda s: [(emusets.SetFile("logo", zp.name, "", 1), zp)]), \
             mock.patch.object(mm, "launchbox_images", side_effect=AssertionError("not needed")):
            got = mm.fetch_logo("g", "Game", "Sega Saturn")
        self.assertEqual(got.read_bytes(), PNG)

    def test_turned_off_stays_off(self):
        mm.turn_art_off("g", "logo")
        self.assertIsNone(mm.fetch_logo("g", "Game", "Sega Saturn"))


class Placing(unittest.TestCase):
    def test_disc_is_centred_on_the_covers_right_edge(self):
        x, y, w, h = am.media_rect((100, 50, 200, 300), "disc", "disc", 1.0, 1.0, 10)
        self.assertEqual((x + w / 2, y + h / 2, w), (300, 200, 280))

    def test_cartridge_is_half_above_the_cover(self):
        x, y, w, h = am.media_rect((100, 50, 200, 300), "cart", "cart", 0.5, 0.8, 10)
        self.assertEqual((x + w / 2, y + h / 2), (200, 50))


if __name__ == "__main__":
    unittest.main()
