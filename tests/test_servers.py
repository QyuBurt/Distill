"""Games on several servers: the player's server order, failing over to the next server, and one file fetched from several servers at once."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from distill import linksource as ls
from distill import serverorder as so
from distill import sources as src
from distill import splitfetch as sf

from tests.helpers import web_server


class OrderTests(unittest.TestCase):
    def setUp(self):
        so.configure(order=[], split=False, skip=[], conns={})
        self.addCleanup(so.configure, order=[], split=False, skip=[], conns={})

    def test_hosts(self):
        self.assertEqual(so.host_of("https://User:pw@Files.Example:8080/a/b"), "files.example:8080")
        self.assertEqual(so.parse_hosts("A.example, https://b.example/x/  c.example:81 a.example"), ["a.example", "b.example", "c.example:81"])

    def test_ranked_by_pick_then_order_then_as_listed(self):
        urls = ["https://a/x", "https://b/x", "https://c/x", "https://b/x"]
        self.assertEqual(so.ranked(urls), ["https://a/x", "https://b/x", "https://c/x"])
        so.configure(order="c, b")
        self.assertEqual(so.ranked(urls), ["https://c/x", "https://b/x", "https://a/x"])
        self.assertEqual(so.ranked(urls, prefer="a"), ["https://a/x", "https://c/x", "https://b/x"])
        self.assertEqual(so.hosts(urls, prefer="B"), ["b", "c", "a"])

    def test_a_name_without_a_port_stands_for_any_port(self):
        so.configure(order="fast.example")
        self.assertEqual(so.ranked(["http://slow/x", "http://fast.example:9000/x"])[0], "http://fast.example:9000/x")

    def test_connections_are_kept_in_range(self):
        so.configure(conns={"a": 99, "b": 0, "c": "x"})
        self.assertEqual((so.conns_for("a"), so.conns_for("b"), so.conns_for("c")), (so.MAX_CONNS, 1, so.DEFAULT_CONNS))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.stop = threading.Event()
        self.ticks: list[float] = []
        so.configure(order=[], split=False, skip=[], conns={})
        self.addCleanup(so.configure, order=[], split=False, skip=[], conns={})
        for name, val in (("BLOCK", 1000), ("SPLIT_MIN", 3000)):  # small files, small blocks
            p = mock.patch.object(sf, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.data = bytes(range(256)) * 40  # 10,240 bytes


class SplitTests(Base):
    def test_two_servers_share_one_file(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, ha), web_server(files={"/g/G.iso": self.data}) as (b, hb):
            so.configure(split=True)
            dest = self.dir / "G.iso"
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)
            self.assertTrue(any(r for _p, r in ha.hits if r != "bytes=0-0") and any(r for _p, r in hb.hits if r != "bytes=0-0"))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["G.iso"])  # no part, no sidecar left
        self.assertEqual(self.ticks[-1], 1.0)

    def test_split_off_is_one_server(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, ha), web_server(files={"/g/G.iso": self.data}) as (b, hb):
            dest = self.dir / "G.iso"
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)
            self.assertEqual(hb.hits, [])  # (the first server had it all)

    def test_a_server_the_player_never_splits_is_left_out(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, ha), web_server(files={"/g/G.iso": self.data}) as (b, hb):
            so.configure(split=True, skip=[so.host_of(b)])
            self.assertIsNone(sf.plan([f"{a}/g/G.iso", f"{b}/g/G.iso"], ls._open))

    def test_servers_that_disagree_on_size_and_small_files_are_not_split(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, _), web_server(files={"/g/G.iso": self.data[:5000]}) as (b, _):
            self.assertIsNone(sf.plan([f"{a}/g/G.iso", f"{b}/g/G.iso"], ls._open))
        with web_server(files={"/g/G.iso": b"x" * 500}) as (a, _), web_server(files={"/g/G.iso": b"x" * 500}) as (b, _):
            self.assertIsNone(sf.plan([f"{a}/g/G.iso", f"{b}/g/G.iso"], ls._open))

    def test_a_dead_server_leaves_its_blocks_to_the_other(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, _), web_server(files={"/g/G.iso": self.data}) as (b, _):
            so.configure(split=True)
            real = ls._open
            calls = {"n": 0}

            def flaky(url, headers=None, method="GET", timeout=30):
                if url.startswith(b) and headers and headers.get("Range") != "bytes=0-0":
                    calls["n"] += 1
                    raise OSError("connection reset")
                return real(url, headers, method, timeout)

            dest = self.dir / "G.iso"
            with mock.patch.object(ls, "_open", flaky):
                ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)
            self.assertGreaterEqual(calls["n"], 1)

    def test_a_split_that_cannot_finish_says_so_and_keeps_its_progress(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, _), web_server(files={"/g/G.iso": self.data}) as (b, _):
            so.configure(split=True)
            real = ls._open

            def broken(url, headers=None, method="GET", timeout=30):
                if headers and headers.get("Range") not in (None, "bytes=0-0") and headers["Range"] != "bytes=0-999":
                    raise OSError("gone")
                return real(url, headers, method, timeout)

            dest = self.dir / "G.iso"
            with mock.patch.object(ls, "_open", broken), self.assertRaises(src.SourceError) as cm:
                ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertIn("Couldn't finish", str(cm.exception))
            self.assertFalse(dest.exists())
            self.assertTrue((self.dir / "G.iso.part.split").exists())
            # the next try carries on from the blocks that are done
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)

    def test_cancel(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, _), web_server(files={"/g/G.iso": self.data}) as (b, _):
            so.configure(split=True)
            self.stop.set()
            with self.assertRaises(src.SourceError):
                ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], self.dir / "G.iso", self.ticks.append, self.stop)
            self.assertFalse((self.dir / "G.iso").exists())


class FailoverTests(Base):
    def test_the_next_server_is_tried_when_one_fails(self):
        with web_server(files={}) as (a, _), web_server(files={"/g/G.iso": self.data}) as (b, hb):
            dest = self.dir / "G.iso"
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)
            self.assertEqual(len(hb.hits), 1)

    def test_every_server_failing_gives_the_last_reason(self):
        with web_server(files={}) as (a, _), web_server(files={}) as (b, _):
            with self.assertRaises(src.SourceError):
                ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], self.dir / "G.iso", self.ticks.append, self.stop)

    def test_server_order_and_the_games_pick_decide_who_is_asked_first(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, ha), web_server(files={"/g/G.iso": self.data}) as (b, hb):
            so.configure(order=so.host_of(b))
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], self.dir / "one.iso", self.ticks.append, self.stop)
            self.assertEqual((len(ha.hits), len(hb.hits)), (0, 1))
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], self.dir / "two.iso", self.ticks.append, self.stop, prefer=so.host_of(a))
            self.assertEqual(len(ha.hits), 1)

    def test_a_part_from_another_server_is_not_carried_on(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, _), web_server(files={"/g/G.iso": self.data}) as (b, hb):
            dest = self.dir / "G.iso"
            part = self.dir / "G.iso.part"
            part.write_bytes(b"junk" * 100)
            (self.dir / "G.iso.part.from").write_text(so.host_of(a), encoding="utf-8")
            so.configure(order=so.host_of(b))
            ls._fetch_from([f"{a}/g/G.iso", f"{b}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)
            self.assertEqual([r for _p, r in hb.hits], [""])  # (from the start, not from byte 400)

    def test_a_split_leftover_is_not_resumed_by_a_single_stream(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, ha):
            dest = self.dir / "G.iso"
            (self.dir / "G.iso.part").write_bytes(b"\0" * len(self.data))  # (preallocated, holes)
            (self.dir / "G.iso.part.split").write_text("{}", encoding="utf-8")
            ls._fetch_from([f"{a}/g/G.iso"], dest, self.ticks.append, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)


class DownloadTests(Base):
    def test_download_takes_the_games_pick_and_every_file(self):
        with web_server(files={"/g/G.cue": b"CUE", "/g/G.bin": self.data}) as (a, ha), web_server(files={"/g/G.cue": b"CUE", "/g/G.bin": self.data}) as (b, hb):
            rid = f"{a}/g/G.cue\t{b}/g/G.cue\n{a}/g/G.bin\t{b}/g/G.bin"
            self.assertEqual(ls.servers_of(rid), [so.host_of(a), so.host_of(b)])
            dest = self.dir / "G" / "G.cue"
            ls.download(rid, dest, lambda d, t: self.ticks.append(d / t), self.stop, prefer=so.host_of(b))
            self.assertEqual((dest.read_bytes(), (dest.parent / "G.bin").read_bytes()), (b"CUE", self.data))
            self.assertEqual(len(ha.hits), 0)

    def test_old_ids_with_one_server_per_file_still_work(self):
        with web_server(files={"/g/G.iso": self.data}) as (a, _):
            dest = self.dir / "G.iso"
            ls.download(f"{a}/g/G.iso", dest, lambda d, t: None, self.stop)
            self.assertEqual(dest.read_bytes(), self.data)


if __name__ == "__main__":
    unittest.main()
