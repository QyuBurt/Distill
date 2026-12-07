"""The speed-ups that use the local LaunchBox database: box art from the index, prefix search by range, matching a whole library at once,
the background taken from the index, throttle escalation and 'refused' never recorded as 'nothing found'. No network."""
from __future__ import annotations

import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from distill import gamemedia as mm
from distill import games as gm
from distill import lbdump, lbmatch, lbthrottle
from distill import recomps as rc

XML = """<?xml version="1.0"?><LaunchBox>
<Game><DatabaseID>1</DatabaseID><Name>Super Metroid</Name><Platform>Super Nintendo Entertainment System</Platform><ReleaseDate>1994-03-19T00:00:00-05:00</ReleaseDate></Game>
<Game><DatabaseID>2</DatabaseID><Name>Super Metroid Returns</Name><Platform>Nintendo Switch</Platform></Game>
<Game><DatabaseID>3</DatabaseID><Name>Zelda</Name><Platform>Nintendo Switch</Platform></Game>
<GameImage><DatabaseID>1</DatabaseID><FileName>poster.jpg</FileName><Type>Poster</Type><Region>World</Region></GameImage>
<GameImage><DatabaseID>1</DatabaseID><FileName>eu.jpg</FileName><Type>Box - Front</Type><Region>Europe</Region></GameImage>
<GameImage><DatabaseID>1</DatabaseID><FileName>us.jpg</FileName><Type>Box - Front</Type><Region>North America</Region></GameImage>
<GameImage><DatabaseID>1</DatabaseID><FileName>back.jpg</FileName><Type>Box - Back</Type><Region>North America</Region></GameImage>
<GameImage><DatabaseID>1</DatabaseID><FileName>fan.jpg</FileName><Type>Fanart - Box - Front</Type></GameImage>
<GameImage><DatabaseID>1</DatabaseID><FileName>bg.jpg</FileName><Type>Fanart - Background</Type></GameImage>
<GameImage><DatabaseID>1</DatabaseID><FileName>logo.png</FileName><Type>Clear Logo</Type></GameImage>
</LaunchBox>"""


class Indexed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(lbdump.close)
        self.dir = Path(tmp.name)
        for p in (mock.patch.object(lbdump, "DB_FILE", self.dir / "lb_meta.db"), mock.patch.object(mm, "MEDIA_DIR", self.dir / "media")):
            p.start()
            self.addCleanup(p.stop)
        lbdump.close()
        (self.dir / "media").mkdir()
        import zipfile
        z = self.dir / "m.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("Metadata.xml", XML)
        lbdump.import_zip(z)

    def test_covers_come_from_the_index_in_the_web_pages_order(self):
        got = lbdump.covers("1")
        names = [u.rsplit("/", 1)[1] for u in got]
        self.assertEqual(names[-1], "poster.jpg")  # box fronts first, the poster after
        self.assertEqual(set(names), {"eu.jpg", "us.jpg", "poster.jpg"})  # no back, fan art or logo
        self.assertEqual(lbdump.covers("3"), [])  # known, no box art
        self.assertIsNone(lbdump.covers("999"))  # not known

    def test_a_recomp_poster_needs_no_page(self):
        with mock.patch.object(rc, "_get", side_effect=AssertionError("no page")):
            self.assertTrue(rc._local_covers(mock.Mock(launchbox_id="1", game="x"), "Super Nintendo Entertainment System"))
            got = rc._local_covers(mock.Mock(launchbox_id="", game="Super Metroid"), "Super Nintendo Entertainment System")
            self.assertTrue(got)
            # a title found on another strict console is not used
            self.assertEqual(rc._local_covers(mock.Mock(launchbox_id="", game="Zelda"), "Microsoft Xbox 360"), [])

    def test_prefix_search_uses_a_range_and_still_finds_longer_titles(self):
        ids, _ = lbdump.search("Super Metroid", "Nintendo Switch")
        self.assertEqual(ids, ["1", "2"])  # (the exact title first, then the longer one)
        self.assertEqual(set(ids), {"1", "2"})
        self.assertEqual(lbdump.search("Super Metr")[0], [])  # (a prefix is a whole word: 'super metr' is not 'super metroid')

    def test_the_background_comes_from_the_index_without_a_search(self):
        calls = []
        with mock.patch.object(mm, "_download", side_effect=lambda url, dest: calls.append(url) or True), \
                mock.patch.object(rc, "sgdb_games", side_effect=AssertionError("SteamGridDB must not be asked first")), \
                mock.patch.object(rc, "_get", side_effect=AssertionError("no page")):
            out = mm.fetch_backdrop("g1", "Super Metroid", "Super Nintendo Entertainment System", sgdb_key="k")
        self.assertIsNotNone(out)
        self.assertTrue(calls[0].endswith("bg.jpg"))

    def test_a_whole_library_is_matched_at_once_with_no_network(self):
        class Store:
            def __init__(self): self.saved = []
            def set_match(self, gid, lb_id, state, tried=None): self.saved.append((gid, lb_id, state))
            def update_details(self, gid, **kw): pass
        games = [gm.Game(id="a", title="Super Metroid", system="SNES", path="a.sfc"),
                 gm.Game(id="b", title="No Such Thing", system="SNES", path="b.sfc"),
                 gm.Game(id="c", title="Zelda", system="Switch", path="c.nsp")]
        store = Store()
        with mock.patch.object(rc, "_get", side_effect=AssertionError("no page")):
            n = lbmatch.match_all(games, store)
        self.assertEqual(n, 3)
        self.assertEqual({s[0]: (s[1], s[2]) for s in store.saved}, {"a": ("1", "auto"), "b": ("", "none"), "c": ("3", "auto")})
        self.assertEqual(lbmatch.match_all(games, store), 0)  # (nothing left to do)

    def test_match_all_does_nothing_without_the_database(self):
        lbdump.close()
        with mock.patch.object(lbdump, "ENABLED", False):
            self.assertEqual(lbmatch.match_all([gm.Game(id="a", title="X", system="SNES", path="a")], mock.Mock()), 0)


class Throttle(unittest.TestCase):
    def test_slowdowns_that_keep_coming_wait_longer(self):
        t = lbthrottle.Throttle(clock=lambda: self.now, sleep=lambda s: None)
        self.now = 0.0
        waits = []
        for _ in range(5):
            waits.append(t.busy())
            self.now += waits[-1] + 1
        self.assertEqual(waits, [4.0, 8.0, 16.0, 30.0, 30.0])
        t.good()
        self.assertEqual(t.busy(), 4.0)

    def test_what_counts_as_a_slowdown(self):
        for code in (408, 429, 502, 503, 504, 522):
            self.assertTrue(lbthrottle.is_slowdown(code))
        self.assertTrue(lbthrottle.is_slowdown(403))
        self.assertFalse(lbthrottle.is_slowdown(403, image=True))
        self.assertFalse(lbthrottle.is_slowdown(404))
        self.assertTrue(lbthrottle.is_block_page(b"<html><title>Just a moment...</title>"))
        self.assertFalse(lbthrottle.is_block_page(b"<html>Super Metroid</html>"))

    def test_troubled_since_sees_a_slowdown(self):
        mark = lbthrottle.mark()
        self.assertFalse(lbthrottle.troubled_since(mark))
        lbthrottle.Throttle().busy()
        self.assertTrue(lbthrottle.troubled_since(mark))

    def test_get_retries_a_block_page_and_a_403_then_raises_busy(self):
        lbthrottle._shared.clear()
        pages = lbthrottle.pages()
        calls = []

        class Resp:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake(req, timeout=0):
            calls.append(req.full_url)
            return Resp(b"<title>Just a moment...</title>")

        with mock.patch.object(rc.urllib.request, "urlopen", fake), mock.patch.object(pages, "busy", return_value=0) as busy:
            with self.assertRaises(lbthrottle.Busy):
                rc._get("https://gamesdb.launchbox-app.com/games/details/1")
        self.assertEqual(len(calls), 3)
        self.assertEqual(busy.call_count, 3)
        self.assertTrue(issubclass(lbthrottle.Busy, urllib.error.URLError))

    def test_a_refused_lookup_is_not_remembered_as_nothing(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mm, "MEDIA_DIR", Path(d)), mock.patch.object(lbdump, "ENABLED", False):
            def refused(_id):
                lbthrottle.Throttle().busy()
                return {"screenshots": [], "fanart": [], "disc": [], "cart": []}
            with mock.patch.object(mm, "lb_game_id", return_value="5"), mock.patch.object(mm, "launchbox_images", side_effect=refused):
                self.assertIsNone(mm.fetch_media_art("g", "disc", "T", "Windows"))
            self.assertFalse(mm._missed(Path(d) / "disc_g.miss"))
            with mock.patch.object(mm, "lb_game_id", return_value="5"), mock.patch.object(mm, "launchbox_images", return_value={"screenshots": [], "fanart": []}):
                self.assertIsNone(mm.fetch_media_art("g", "disc", "T", "Windows"))
            self.assertTrue(mm._missed(Path(d) / "disc_g.miss"))


class RecompLookups(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(lbdump.close)
        self.dir = Path(tmp.name)
        for p in (mock.patch.object(lbdump, "DB_FILE", self.dir / "lb_meta.db"), mock.patch.object(mm, "MEDIA_DIR", self.dir / "media"),
                  mock.patch.object(rc, "ART_DIR", self.dir / "art", create=True)):
            p.start()
            self.addCleanup(p.stop)
        lbdump.close()
        (self.dir / "media").mkdir()
        import zipfile
        xml = XML.replace("</LaunchBox>", '<Game><DatabaseID>7</DatabaseID><Name>Gothic 2</Name><Platform>Windows</Platform><Overview>Night of the Raven.</Overview></Game></LaunchBox>')
        z = self.dir / "m.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("Metadata.xml", xml)
        lbdump.import_zip(z)

    def recomp(self, **kw):
        base = dict(id="r1", name="N", repo="a/b", game="Gothic 2: Night of the Raven", system="PC")
        base.update(kw)
        return rc.Recomp(**base)

    def test_the_id_is_found_without_a_page_with_and_without_the_subtitle(self):
        with mock.patch.object(rc, "_get", side_effect=AssertionError("no page")):
            self.assertEqual(rc.local_lb_id(self.recomp()), "7")
            self.assertEqual(rc.local_lb_id(self.recomp(launchbox_id="99")), "99")  # (the catalog's own id wins)
            self.assertEqual(rc.local_lb_id(self.recomp(game="Nothing Like It")), "")

    def test_the_id_is_remembered_until_the_database_is_replaced(self):
        r = self.recomp()
        rc.local_lb_id(r)
        gen = lbdump.generation()
        self.assertTrue(any(k[0] == gen for k in rc._ID_MEMO))
        lbdump.close()
        self.assertNotEqual(lbdump.generation(), gen)

    def test_the_overview_comes_from_the_index(self):
        with mock.patch.object(rc, "_get", side_effect=AssertionError("no page")):
            self.assertEqual(rc.launchbox_overview(self.recomp()), "Night of the Raven.")

    def test_banner_from_the_index_before_steamgriddb(self):
        r = self.recomp(game="Super Metroid", system="SNES")
        with mock.patch.object(mm, "_download", return_value=True), \
                mock.patch.object(rc, "sgdb_games", side_effect=AssertionError("SteamGridDB must not be asked")), \
                mock.patch.object(rc, "_get", side_effect=AssertionError("no page")):
            self.assertIsNotNone(mm.fetch_recomp_banner(r, "key"))

    def test_the_poster_shows_from_the_index_first_and_steamgriddb_replaces_it(self):
        r = self.recomp(game="Super Metroid", system="SNES")
        art = self.dir / "art"
        art.mkdir()
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 2000
        order = []
        stored = {}

        def store(rec, source, data):
            stored["source"] = source
            order.append(source)
            return art / "r1.png"

        def sgdb(rec, key):
            order.append("sgdb")
            return []
        with mock.patch.object(rc, "_image", return_value=png), mock.patch.object(rc, "_store_cover", side_effect=store), \
                mock.patch.object(rc, "cached_cover", side_effect=[None, art / "r1.png"]), mock.patch.object(rc, "cover_source", return_value="other"), \
                mock.patch.object(rc, "cover_settled", return_value=False), mock.patch.object(rc, "sgdb_posters", side_effect=sgdb), \
                mock.patch.object(rc, "art_dir", return_value=art), mock.patch.object(rc, "_src_file", return_value=art / "r1.src"):
            first = []
            out = rc.fetch_cover(r, "", False, "key", on_first=first.append)
        self.assertEqual(order[:2], ["other", "sgdb"])  # the local poster was stored and announced before SteamGridDB was asked
        self.assertEqual(first, [art / "r1.png"])
        self.assertEqual(out, art / "r1.png")  # (SteamGridDB had none: the local one stays)

    def test_artqueue_can_be_given_more_workers(self):
        from distill.artqueue import ArtQueue
        q = ArtQueue(lambda i: i, lambda i, f: None, workers=2)
        q.set_workers(12)
        self.assertEqual(q._workers, 12)


if __name__ == "__main__":
    unittest.main()
