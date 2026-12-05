"""The web links / folder listings source (linksource.py): reading the lines, crawling, grouping into games, installing. Local HTTP only."""
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from distill import games as gm
from distill import linksource as ls
from distill import sources as src

from tests.helpers import web_server


def listing(*names: str) -> str:
    return "<html><body><a href='?C=N;O=D'>Name</a><a href='../'>Parent Directory</a>" + "".join(f"<a href=\"{n}\">{n}</a>" for n in names) + "</body></html>"


def q(path: str) -> str:
    return urllib.parse.quote(path)


class ParseTests(unittest.TestCase):
    def test_lines(self):
        text = """
        # my games
        https://h/a/Ico (Europe).iso
        folder https://h/games/PS1/
        crawl: https://h/more/
        [ps2]
        https://h/b/Game.iso
        romm http://h:8080
        magnet:?xt=urn:btih:abc
        torrent https://h/x.torrent
        [auto]
        https://h/c/Game.gba
        https://h/a/Ico (Europe).iso
        not a link
        """
        got = [(x.kind, x.url, x.system) for x in ls.parse_lines(text)]
        self.assertEqual(got, [("file", "https://h/a/Ico (Europe).iso", ""), ("folder", "https://h/games/PS1/", ""), ("folder", "https://h/more/", ""),
                               ("file", "https://h/b/Game.iso", "PlayStation 2"), ("file", "https://h/c/Game.gba", "")])

    def test_an_unknown_header_is_kept_as_written(self):
        (x,) = ls.parse_lines("[Zeebo]\nhttps://h/a.bin")
        self.assertEqual(x.system, "Zeebo")


class ReadTextTests(unittest.TestCase):
    def test_what_an_address_can_be(self):
        self.assertEqual(ls.read_text("https://h/games/PS1/"), "folder https://h/games/PS1/")
        self.assertEqual(ls.read_text("https://h/games/PS1"), "folder https://h/games/PS1")
        self.assertEqual(ls.read_text("https://h/a/Game.iso"), "https://h/a/Game.iso")  # one file
        self.assertEqual(ls.read_text("folder https://h/x/"), "folder https://h/x/")
        self.assertEqual(ls.read_text("[ps1]\nhttps://h/a.bin"), "[ps1]\nhttps://h/a.bin")
        for bad in ("", "   ", "just words"):
            with self.assertRaises(src.SourceError):
                ls.read_text(bad)

    def test_a_file_on_this_computer(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "links.txt"
            p.write_text("https://h/a.iso\n", encoding="utf-8")
            self.assertEqual(ls.read_text(str(p)), "https://h/a.iso\n")

    def test_a_text_file_on_the_web(self):
        with web_server(files={"/lists/mine.txt": b"https://h/a.iso\nfolder https://h/b/\n"}) as (base, _):
            self.assertEqual(ls.read_text(f"{base}/lists/mine.txt"), "https://h/a.iso\nfolder https://h/b/\n")
            with self.assertRaises(src.SourceError) as cm:
                ls.read_text(f"{base}/lists/missing.txt")
            self.assertIn("not found", str(cm.exception))


class AddressTests(unittest.TestCase):
    def test_what_can_be_saved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "links.txt"
            p.write_text("https://h/a.iso", encoding="utf-8")
            for ok in ("https://h/games/", "http://h/lists/mine.txt", "folder https://h/x/", "[ps1]\nhttps://h/a.bin", "https://h/a.iso\nhttps://h/b.iso", str(p)):
                self.assertEqual(ls.address_problem(ok), "", ok)
        for bad in ("", "  ", "hello", "C:\\no\\such\\links.txt", "# only a comment\n# another", "[ps1]\n\nnot a link"):
            self.assertNotEqual(ls.address_problem(bad), "", bad)

    def test_the_summary_for_a_list(self):
        self.assertEqual(ls.summary("https://h/games/PS1/"), "https://h/games/PS1/")
        self.assertEqual(ls.summary("# mine\nhttps://h/a.iso\nfolder https://h/b/\n[ps2]\nhttps://h/c.iso"), "3 links and folders")
        long = "https://example.com/" + "a" * 100 + "/end.iso"
        self.assertLessEqual(len(ls.summary(long)), 70)
        self.assertTrue(ls.summary(long).endswith("/end.iso"))


class CrawlTests(unittest.TestCase):
    def test_walks_subfolders_and_stays_inside(self):
        pages = {
            "/g/": listing("PS1/", "GBA/", "readme.txt", "https://elsewhere.example/x.iso", "/other/y.iso"),
            "/g/PS1/": listing("Ico%20(Europe).cue", "Ico%20(Europe)%20(Track%201).bin", "Sub/"),
            "/g/PS1/Sub/": listing("Deep.iso"),
            "/g/GBA/": listing("Game.gba"),
        }
        with web_server(pages=pages) as (base, handler):
            found = ls.crawl(f"{base}/g/")
        self.assertEqual(sorted(u.removeprefix(base) for u in found), sorted([
            "/g/readme.txt", "/g/PS1/Ico%20(Europe).cue", "/g/PS1/Ico%20(Europe)%20(Track%201).bin", "/g/PS1/Sub/Deep.iso", "/g/GBA/Game.gba"]))

    def test_an_unreadable_subfolder_does_not_spoil_the_rest_but_a_bad_root_is_said(self):
        with web_server(pages={"/g/": listing("Gone/", "a.iso")}) as (base, _):
            self.assertEqual([u.removeprefix(base) for u in ls.crawl(f"{base}/g/")], ["/g/a.iso"])
            with self.assertRaises(src.SourceError):
                ls.crawl(f"{base}/nope/")

    def test_depth_and_stop(self):
        pages = {"/g/": listing("a/"), "/g/a/": listing("b/"), "/g/a/b/": listing("deep.iso"), }
        with web_server(pages=pages) as (base, _):
            self.assertEqual(ls.crawl(f"{base}/g/", max_depth=1), [])
            stop = threading.Event()
            stop.set()
            self.assertEqual(ls.crawl(f"{base}/g/", stop=stop), [])


class RealWorldListingTests(unittest.TestCase):
    """The things real servers do that a tidy test page doesn't."""

    def test_an_address_typed_with_spaces_is_made_safe(self):
        with web_server(pages={"/Nintendo%20-%20GB/": listing("Game%20(USA).zip")}) as (base, _):
            self.assertEqual([u.removeprefix(base) for u in ls.crawl(f"{base}/Nintendo - GB/")], ["/Nintendo%20-%20GB/Game%20(USA).zip"])
        self.assertEqual(ls.tidy_url("https://h/Nintendo - GB/"), "https://h/Nintendo%20-%20GB/")
        self.assertEqual(ls.tidy_url("https://h/a%20b/"), "https://h/a%20b/")  # not encoded twice

    def test_an_archive_org_item_is_read_from_its_file_list(self):
        import io
        import json
        from unittest import mock
        meta = {"files": [{"name": "Ico (Europe).7z", "source": "original"}, {"name": "Sly 2 (USA).7z", "source": "original"},
                          {"name": "item_meta.xml", "source": "metadata"}, {"name": "item_archive.torrent", "source": "metadata"},
                          {"name": "Sub/Gran Turismo 4 (USA).iso", "source": "original"}, {"name": "__ia_thumb.jpg", "source": "original"}]}
        asked = []

        def fake_open(url, *a, **k):
            asked.append(url)
            return io.BytesIO(json.dumps(meta).encode())

        with mock.patch.object(ls, "_open", fake_open):
            urls = ls.archive_files("https://archive.org/download/PS2-Redump/")
            entries = ls.build_entries([(u, "") for u in urls], Path("dl"))
            self.assertEqual(asked, ["https://archive.org/metadata/PS2-Redump"])
            self.assertEqual(sorted(e.title for e in entries), ["Gran Turismo 4", "Ico", "Sly 2"])
            self.assertEqual(ls.archive_files("https://archive.org/download/PS2-Redump/Sub/"),
                             ["https://archive.org/download/PS2-Redump/Sub/Gran%20Turismo%204%20%28USA%29.iso"])
        self.assertIsNone(ls.archive_files("https://example.org/download/x/"))

    def test_an_empty_read_names_some_of_the_files_it_saw(self):
        report = ls.CrawlReport(pages=1, anchors=3, links=3, files=3, names=["a.bin1234", "b.dat", "c.txt"])
        text = ls.explain_empty(report)
        self.assertIn("3 files (for example a.bin1234, b.dat, c.txt)", text)

    def test_an_archive_org_item_page_means_its_files(self):
        self.assertEqual(ls.tidy_url("https://archive.org/details/some-item"), "https://archive.org/download/some-item/")
        self.assertEqual(ls.tidy_url("https://archive.org/details/some-item/"), "https://archive.org/download/some-item/")
        self.assertEqual(ls.tidy_url("https://example.org/details/x"), "https://example.org/details/x")  # only archive.org

    def test_sorting_links_are_not_files_but_a_download_link_with_a_query_is(self):
        pages = {"/g/": listing("?C=N;O=D", "x.php?id=3", "dl.zip?download=1", "Game.zip")}
        with web_server(pages=pages) as (base, _):
            self.assertEqual(sorted(u.removeprefix(base) for u in ls.crawl(f"{base}/g/")), ["/g/Game.zip", "/g/dl.zip?download=1"])

    def test_a_listing_sent_from_another_address_is_followed(self):
        class Page:
            def __init__(self, text, final):
                self.text, self.final = text.encode(), final

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self, _n=-1):
                return self.text

            def geturl(self):
                return self.final

        # asked at http://old.example/games/, answered from https://new.example/files/ whose links are written out in full
        body = listing("https://new.example/files/Game%20(USA).zip", "https://new.example/files/")
        with mock.patch.object(ls, "_open", return_value=Page(body, "https://new.example/files/")):
            self.assertEqual(ls.crawl("http://old.example/games/"), ["https://new.example/files/Game%20(USA).zip"])

    def test_the_report_says_why_nothing_was_found(self):
        cases = {
            "": ("a script page", "no links to read"),
            listing("../", "/other/a.zip", "https://cdn.example/b.zip"): ("links elsewhere", "lead somewhere else"),
            listing("../", "readme.txt", "cover.jpg"): ("no games among the files", "none look like games"),
            listing("../"): ("an empty folder", "is empty"),
        }
        for body, (what, expect) in cases.items():
            with web_server(pages={"/g/": body or "<html><script>app()</script></html>"}) as (base, _):
                report = ls.CrawlReport()
                ls.crawl(f"{base}/g/", report=report)
                self.assertIn(expect, ls.explain_empty(report), what)


class EmptySourceTests(unittest.TestCase):
    """A source that lists no games is nearly always a wrong address, so reading it says so instead of quietly finding nothing."""

    def test_reading_says_why(self):
        with web_server(pages={"/g/": listing("../", "/elsewhere/a.zip")}) as (base, _):
            with self.assertRaises(src.SourceError) as cm:
                ls.fetch_library(f"{base}/g/", "", Path("/dl"))
        self.assertIn("lead somewhere else", str(cm.exception))
        with self.assertRaises(src.SourceError) as cm:
            ls.fetch_library("https://h/readme.txt\nhttps://h/cover.jpg", "", Path("/dl"))
        self.assertIn("game file", str(cm.exception))

    def test_the_source_name_is_in_the_message(self):
        s = src.Source("x", "links", "Garage", "")
        with web_server(pages={"/g/": listing("../")}) as (base, _):
            s.url = f"{base}/g/"
            with self.assertRaises(src.SourceError) as cm:
                src.fetch(s, Path("/dl"))
        self.assertTrue(str(cm.exception).startswith("Garage: "))

    def test_probe_counts_what_it_finds(self):
        pages = {"/g/": listing("PS1/", "Zelda%20(USA).sfc"), "/g/PS1/": listing("Ico%20(Europe).iso")}
        with web_server(pages=pages) as (base, _):
            self.assertEqual(ls.probe(f"{base}/g/"), ("", "Found 2 games in a quick look."))
            problem, found = ls.probe(f"{base}/nope/")
        self.assertIn("not found", problem)
        self.assertEqual(found, "")
        with web_server(pages={"/g/": listing("readme.txt")}) as (base, _):
            self.assertIn("none look like games", ls.probe(f"{base}/g/")[0])
        self.assertEqual(ls.check("hello") != "", True)


class BuildTests(unittest.TestCase):
    def build(self, *urls, forced=""):
        return ls.build_entries([(u, forced) for u in urls], Path("/dl"))

    def test_a_single_file_game(self):
        (e,) = self.build("https://h/Sony - PlayStation 2/Ico (Europe).iso")
        self.assertEqual((e.title, e.system, e.region, e.kind, e.remote_files, e.discs), ("Ico", "PlayStation 2", "Europe", "ISO", 1, 0))
        self.assertEqual(Path(e.path), Path("/dl/PlayStation 2/Ico (Europe).iso"))
        self.assertEqual(e.remote_name, "Ico (Europe).iso")
        self.assertEqual(e.remote_id, "https://h/Sony - PlayStation 2/Ico (Europe).iso")

    def test_cue_and_tracks_are_one_game_started_from_the_cue(self):
        (e,) = self.build("https://h/psx/Game (USA) (Track 1).bin", "https://h/psx/Game (USA).cue", "https://h/psx/Game (USA) (Track 2).bin")
        self.assertEqual((e.system, e.kind, e.remote_files, e.remote_name), ("PlayStation", "CUE", 3, "Game (USA).cue"))
        self.assertEqual(Path(e.path), Path("/dl/PlayStation/Game (USA)/Game (USA).cue"))  # a folder of its own
        self.assertEqual(Path(e.folder), Path("/dl/PlayStation/Game (USA)"))
        self.assertEqual(len(e.remote_id.split("\n")), 3)

    def test_discs_are_one_game_and_a_playlist_starts_it(self):
        (e,) = self.build("https://h/ps1/Final (USA) (Disc 1).cue", "https://h/ps1/Final (USA) (Disc 2).cue", "https://h/ps1/Final (USA).m3u")
        self.assertEqual((e.remote_name, e.discs, e.title), ("Final (USA).m3u", 2, "Final"))
        (e,) = self.build("https://h/ps1/Final (USA) (Disc 2).chd", "https://h/ps1/Final (USA) (Disc 1).chd")
        self.assertEqual((e.remote_name, e.discs), ("Final (USA) (Disc 1).chd", 2))  # no playlist: disc 1 starts it

    def test_other_regions_and_revisions_are_other_games_the_page_groups_as_versions(self):
        got = self.build("https://h/snes/Zelda (USA).sfc", "https://h/snes/Zelda (Europe).sfc", "https://h/snes/Zelda (USA) (Rev 1).sfc")
        self.assertEqual(len(got), 3)
        self.assertEqual({e.title for e in got}, {"Zelda"})
        self.assertEqual({e.region for e in got}, {"USA", "Europe"})

    def test_the_same_file_on_two_servers_is_one_game(self):
        (e,) = self.build("https://a/psx/Game (USA).iso", "https://b/psx/Game (USA).iso")
        self.assertEqual(e.remote_files, 1)
        self.assertEqual(e.remote_id, "https://a/psx/Game (USA).iso\thttps://b/psx/Game (USA).iso")  # (both servers are kept)
        self.assertEqual(ls.servers_of(e.remote_id), ["a", "b"])

    def test_platform_from_folder_then_header_then_extension(self):
        self.assertEqual(self.build("https://h/Dreamcast/Game.cdi")[0].system, "Dreamcast")
        self.assertEqual(self.build("https://h/stuff/Game.iso", forced="GameCube")[0].system, "GameCube")
        self.assertEqual(self.build("https://h/stuff/Game.gba")[0].system, "Game Boy Advance")
        self.assertEqual(self.build("https://h/stuff/Game.iso.7z")[0].system, "")  # nothing says which
        self.assertEqual(Path(self.build("https://h/stuff/Game.iso.7z")[0].path), Path("/dl/Other/Game.iso.7z"))

    def test_a_region_folder(self):
        self.assertEqual(self.build("https://h/Xbox/Europe/Halo.iso")[0].region, "Europe")

    def test_what_is_not_a_game_is_left_out(self):
        self.assertEqual(self.build("https://h/g/readme.txt", "https://h/g/cover.jpg", "https://h/g/", "https://h/g/noext"), [])

    def test_names_are_made_safe_to_save(self):
        (e,) = self.build("https://h/psx/What%3F%20Game%20(USA).iso")
        self.assertEqual(Path(e.path).name, "What_ Game (USA).iso")


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.stop = threading.Event()
        self.ticks = []

    def go(self, remote_id, dest):
        return ls.download(remote_id, dest, lambda a, b: self.ticks.append((a, b)), self.stop)

    def test_one_file(self):
        with web_server(files={"/a/Game.iso": b"x" * 5000}) as (base, _):
            dest = self.dir / "PS" / "Game.iso"
            self.assertEqual(self.go(f"{base}/a/Game.iso", dest), dest)
        self.assertEqual(dest.read_bytes(), b"x" * 5000)
        self.assertFalse(list(dest.parent.glob("*.part")))
        self.assertEqual(self.ticks[-1][0], self.ticks[-1][1] if self.ticks[-1][0] == 1000 else 1000)

    def test_several_files_land_in_the_games_folder(self):
        files = {"/a/G.cue": b"CUE", "/a/G%20(Track%201).bin": b"1" * 100, "/a/G%20(Track%202).bin": b"2" * 100}
        with web_server(files=files) as (base, _):
            dest = self.dir / "PS" / "G" / "G.cue"
            self.go("\n".join(f"{base}{p}" for p in files), dest)
        self.assertEqual(sorted(p.name for p in dest.parent.iterdir()), ["G (Track 1).bin", "G (Track 2).bin", "G.cue"])
        self.assertEqual(self.ticks[-1], (3000, 3000))

    def test_a_part_is_carried_on_where_it_stopped(self):
        data = bytes(range(256)) * 40
        dest = self.dir / "Game.iso"
        (self.dir / "Game.iso.part").write_bytes(data[:3000])
        with web_server(files={"/a/Game.iso": data}) as (base, handler):
            self.go(f"{base}/a/Game.iso", dest)
            self.assertIn(("/a/Game.iso", "bytes=3000-"), handler.hits)
        self.assertEqual(dest.read_bytes(), data)

    def test_a_server_that_ignores_ranges_starts_over(self):
        data = b"abcdefgh" * 100
        dest = self.dir / "Game.iso"
        (self.dir / "Game.iso.part").write_bytes(b"junk" * 10)
        real = ls._open

        def no_range(url, headers=None, method="GET", timeout=30):  # a server that doesn't know Range answers with the whole file
            return real(url, None, method, timeout)

        with web_server(files={"/a/Game.iso": data}) as (base, _), mock.patch.object(ls, "_open", no_range):
            self.go(f"{base}/a/Game.iso", dest)
        self.assertEqual(dest.read_bytes(), data)

    def test_finished_files_are_not_fetched_again(self):
        dest = self.dir / "G" / "G.cue"
        dest.parent.mkdir()
        dest.write_bytes(b"CUE")
        with web_server(files={"/a/G.cue": b"NEW", "/a/G.bin": b"B"}) as (base, handler):
            self.go(f"{base}/a/G.cue\n{base}/a/G.bin", dest)
            self.assertNotIn("/a/G.cue", [h[0] for h in handler.hits])
        self.assertEqual((dest.read_bytes(), (dest.parent / "G.bin").read_bytes()), (b"CUE", b"B"))

    def test_cancel_keeps_the_part_and_leaves_no_game(self):
        self.stop.set()
        dest = self.dir / "Game.iso"
        with web_server(files={"/a/Game.iso": b"x" * 100}) as (base, _):
            with self.assertRaises(src.SourceError) as cm:
                self.go(f"{base}/a/Game.iso", dest)
        self.assertEqual(str(cm.exception), "Cancelled.")
        self.assertFalse(dest.exists())

    def test_a_missing_file_is_said_in_words_and_nothing_is_left(self):
        dest = self.dir / "Game.iso"
        with web_server(files={}) as (base, _):
            with self.assertRaises(src.SourceError) as cm:
                self.go(f"{base}/a/Game.iso", dest)
        self.assertIn("not found", str(cm.exception))
        self.assertFalse(dest.exists())

    def test_an_empty_file_is_refused(self):
        with web_server(files={"/a/Game.iso": b""}) as (base, _):
            with self.assertRaises(src.SourceError):
                self.go(f"{base}/a/Game.iso", self.dir / "Game.iso")
        self.assertFalse((self.dir / "Game.iso").exists())


class WholeTests(unittest.TestCase):
    """A links source, from adding it to installing a game from it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        keys = mock.patch.object(src, "_keys", lambda: mock.Mock(get=lambda n: "", set=lambda n, v: None))
        keys.start()
        self.addCleanup(keys.stop)
        self.store = gm.GameStore(self.dir / "games.db")
        self.pages = {"/g/": listing("PS1/", "Zelda%20(USA).sfc"), "/g/PS1/": listing("Ico%20(Europe).cue", "Ico%20(Europe)%20(Track%201).bin")}
        self.files = {"/g/Zelda%20(USA).sfc": b"Z" * 300, "/g/PS1/Ico%20(Europe).cue": b"CUE", "/g/PS1/Ico%20(Europe)%20(Track%201).bin": b"B" * 300}

    def test_add_read_list_install(self):
        with web_server(files=self.files, pages=self.pages) as (base, _):
            source = src.add("links", "My server", f"{base}/g/")
            self.assertEqual((source.kind, src.configured(source), src.test(source)), ("links", True, ""))
            entries = src.fetch(source, self.dir / "dl")
            self.assertEqual(self.store.sync_remote(entries, src.root_key(source), source.id), (2, 0))
            games = {g.title: g for g in self.store.games()}
            self.assertEqual({g.source for g in games.values()}, {source.id})
            self.assertEqual((games["Zelda"].system, games["Ico"].system, games["Ico"].remote_files), ("SNES", "PlayStation", 2))
            self.assertFalse(games["Ico"].installed)
            got = src.download(source, games["Ico"], Path(games["Ico"].path), lambda a, b: None, threading.Event())
            self.assertEqual(got.read_bytes(), b"CUE")
            self.assertTrue((got.parent / "Ico (Europe) (Track 1).bin").is_file())
            self.assertTrue(self.store.games()[0].installed or any(g.installed for g in self.store.games()))
            self.assertIsNone(src.cover(source, ""))  # a list of links has no pictures

    def test_a_second_read_changes_nothing_and_a_removed_link_goes(self):
        with web_server(files=self.files, pages=self.pages) as (base, _):
            source = src.add("links", "S", f"{base}/g/")
            root = src.root_key(source)
            self.assertEqual(self.store.sync_remote(src.fetch(source, self.dir / "dl"), root, source.id), (2, 0))
            self.assertEqual(self.store.sync_remote(src.fetch(source, self.dir / "dl"), root, source.id), (0, 0))
        with web_server(files=self.files, pages={"/g/": listing("Zelda%20(USA).sfc")}) as (base2, _):
            src.update(source.id, url=f"{base2}/g/")
            moved = src.find(source.id)
            self.assertEqual(self.store.sync_remote(src.fetch(moved, self.dir / "dl"), root, source.id), (1, 2))  # new addresses are new games

    def test_test_says_what_is_wrong(self):
        with web_server(files={}, pages={}) as (base, _):
            self.assertIn("not found", src.test(src.Source("x", "links", "S", f"{base}/nope/")))
        self.assertIn("No web links", ls.check("[ps1]\n# nothing"))
        self.assertIn("isn't a web address", ls.check("hello"))


if __name__ == "__main__":
    unittest.main()
