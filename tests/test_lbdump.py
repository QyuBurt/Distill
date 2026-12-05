"""The local LaunchBox database (Metadata.zip): building the index, searching it, and the matcher, details and pictures that use it.
No network: the zip is made here."""
from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from distill import gamemedia as mm
from distill import games as gm
from distill import lbdump
from distill import lbmatch as lb

XML = """<?xml version="1.0" standalone="yes"?>
<LaunchBox>
  <Game><DatabaseID>1</DatabaseID><Name>Super Metroid</Name><Platform>Super Nintendo Entertainment System</Platform>
    <ReleaseDate>1994-03-19T00:00:00-05:00</ReleaseDate><Developer>Nintendo R&amp;D1</Developer><Publisher>Nintendo</Publisher>
    <Genres>Action;Adventure</Genres><Overview>Samus returns.</Overview></Game>
  <Game><DatabaseID>2</DatabaseID><Name>Super Metroid</Name><Platform>Nintendo Switch</Platform><ReleaseYear>2019</ReleaseYear></Game>
  <Game><DatabaseID>3</DatabaseID><Name>Rockman X</Name><Platform>Super Nintendo Entertainment System</Platform></Game>
  <GameAlternateName><DatabaseID>3</DatabaseID><AlternateName>Mega Man X</AlternateName></GameAlternateName>
  <GameImage><DatabaseID>1</DatabaseID><FileName>a-shot.png</FileName><Type>Screenshot - Gameplay</Type><Region>North America</Region></GameImage>
  <GameImage><DatabaseID>1</DatabaseID><FileName>a-bg.jpg</FileName><Type>Fanart - Background</Type></GameImage>
  <GameImage><DatabaseID>1</DatabaseID><FileName>a-cart.png</FileName><Type>Cart - Front</Type><Region>World</Region></GameImage>
  <GameImage><DatabaseID>1</DatabaseID><FileName>a-box.png</FileName><Type>Box - Front</Type></GameImage>
</LaunchBox>"""


def make_zip(path: Path, xml: str = XML) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Metadata.xml", xml)
    return path


class LocalDatabase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(lbdump.close)  # (closed before the folder goes: Windows will not delete an open file)
        self.dir = Path(tmp.name)
        patcher = mock.patch.object(lbdump, "DB_FILE", self.dir / "lb_meta.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        lbdump.close()

    def build(self, xml: str = XML) -> int:
        return lbdump.import_zip(make_zip(self.dir / "Metadata.zip", xml))

    def test_nothing_is_answered_without_an_index(self):
        self.assertFalse(lbdump.available())
        self.assertIsNone(lbdump.search("Super Metroid"))
        self.assertIsNone(lbdump.entry("1"))
        self.assertIsNone(lbdump.images("1"))
        self.assertEqual(lbdump.best("Super Metroid", "Nintendo Switch"), "")

    def test_the_index_holds_the_games(self):
        self.assertEqual(self.build(), 3)
        self.assertTrue(lbdump.available())
        self.assertEqual(lbdump.count(), 3)
        e = lbdump.entry("1")
        self.assertEqual((e["name"], e["year"], e["developer"], e["genres"]), ("Super Metroid", "1994", "Nintendo R&D1", "Action, Adventure"))
        self.assertEqual(lbdump.entry("2")["year"], "2019")  # (no release date: its release year)

    def test_search_puts_the_games_platform_first_and_finds_alternate_names(self):
        self.build()
        ids, slugs = lbdump.search("Super Metroid (USA)", "Nintendo Switch")
        self.assertEqual(ids, ["2", "1"])
        self.assertEqual(slugs["1"], "Super-Metroid")
        self.assertEqual(lbdump.search("Mega Man X", "Super Nintendo Entertainment System")[0], ["3"])
        self.assertEqual(lbdump.search("No Such Game")[0], [])
        self.assertEqual(lbdump.best("Super Metroid", "Super Nintendo Entertainment System"), "1")

    def test_the_pictures_are_sorted_like_the_pages_were(self):
        self.build()
        got = lbdump.images("1")
        self.assertEqual(got["screenshots"], [lbdump.IMAGE_BASE + "a-shot.png"])
        self.assertEqual(got["fanart"], [lbdump.IMAGE_BASE + "a-bg.jpg"])
        self.assertEqual(got["cart"], [lbdump.IMAGE_BASE + "a-cart.png"])
        self.assertNotIn("disc", got)  # (box art is not wanted)
        self.assertEqual(mm.launchbox_images("1")["fanart"], got["fanart"])  # no page is read for it

    def test_a_bad_zip_keeps_the_old_index(self):
        self.build()
        with zipfile.ZipFile(self.dir / "bad.zip", "w") as z:
            z.writestr("Other.txt", "x")
        with self.assertRaises(ValueError):
            lbdump.import_zip(self.dir / "bad.zip")
        with self.assertRaises(ValueError):
            self.build("<LaunchBox></LaunchBox>")
        self.assertEqual(lbdump.count(), 3)
        self.assertFalse((self.dir / "lb_meta.db.part").exists())

    def test_a_rebuild_replaces_the_index_while_it_is_open(self):
        self.build()
        self.assertEqual(lbdump.count(), 3)
        self.build(XML.replace("<Game><DatabaseID>3</DatabaseID>", "<Game><DatabaseID>9</DatabaseID>"))
        self.assertIsNotNone(lbdump.entry("9"))
        self.assertIsNone(lbdump.entry("3"))

    def test_staleness(self):
        self.assertTrue(lbdump.stale())
        self.build()
        self.assertFalse(lbdump.stale())
        self.assertTrue(lbdump.stale(lbdump.built_at() + lbdump.STALE_AFTER + 1))

    def test_the_matcher_and_the_details_use_it_with_no_network(self):
        self.build()
        with mock.patch.object(gm.rc, "_get", side_effect=AssertionError("no page should be read")):
            ids, _slugs = lb._search_any("Super Metroid", "SNES")
            self.assertEqual(ids[0], "1")
            m = lb._read_any("1", "")
            self.assertEqual((m.title, m.system, m.year, m.developer), ("Super Metroid", "SNES", "1994", "Nintendo R&D1"))
            game = gm.Game(id="g", title="Super Metroid", system="SNES", path="x.sfc", lb_id="1")
            d = gm.launchbox_details(game)
            self.assertEqual((d.overview, d.publishers, d.released), ("Samus returns.", "Nintendo", "1994-03-19"))


if __name__ == "__main__":
    unittest.main()
