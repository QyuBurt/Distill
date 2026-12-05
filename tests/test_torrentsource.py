"""The torrent source (torrentsource.py): reading a .torrent, listing its games, installing one through a (fake) engine."""
import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from distill import sources as src
from distill import torrents
from distill import torrentsource as ts


def benc(v) -> bytes:
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, str):
        v = v.encode()
    if isinstance(v, bytes):
        return b"%d:%s" % (len(v), v)
    if isinstance(v, list):
        return b"l" + b"".join(benc(x) for x in v) + b"e"
    return b"d" + b"".join(benc(k) + benc(val) for k, val in sorted((k if isinstance(k, bytes) else k.encode(), val) for k, val in v.items())) + b"e"


def make_torrent(name: str, files: dict[str, bytes] | None = None, single: bytes | None = None) -> tuple[bytes, str]:
    info = {"name": name, "piece length": 16384, "pieces": b"\0" * 20}
    if single is not None:
        info["length"] = len(single)
    else:
        info["files"] = [{"length": len(d), "path": p.split("/")} for p, d in (files or {}).items()]
    raw = benc({"announce": "http://t/", "info": info})
    return raw, hashlib.sha1(benc(info)).hexdigest()  # noqa: S324


class ParseTests(unittest.TestCase):
    def test_lines(self):
        text = """
        # my torrents
        magnet:?xt=urn:btih:abc
        torrent /games/a.torrent
        [ps2]
        https://h/b.torrent
        /games/a.torrent
        not a torrent
        https://h/c.iso
        """
        self.assertEqual([(x.ref, x.system) for x in ts.parse_lines(text)],
                         [("magnet:?xt=urn:btih:abc", ""), ("/games/a.torrent", ""), ("https://h/b.torrent", "PlayStation 2")])

    def test_address_problem(self):
        self.assertIn("Give", ts.address_problem(""))
        self.assertIn("No torrent", ts.address_problem("https://h/a.iso"))
        self.assertEqual(ts.address_problem("magnet:?xt=urn:btih:abc"), "")

    def test_a_list_in_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "list.txt"
            p.write_text("magnet:?xt=urn:btih:abc\n/x/b.torrent", encoding="utf-8")
            self.assertEqual(len(ts.parse_lines(ts.read_text(str(p)))), 2)
            self.assertEqual(ts.address_problem(str(p)), "")
            self.assertEqual(ts.summary(str(p)), "2 torrents")


class TorrentFileTests(unittest.TestCase):
    def test_multi_file(self):
        raw, ih = make_torrent("PS1 Pack", {"Ico (Europe)/Ico.cue": b"c", "Ico (Europe)/Ico.bin": b"b" * 10, "readme.txt": b"r"})
        t = ts.parse_torrent(raw)
        self.assertEqual((t.name, t.info_hash), ("PS1 Pack", ih))
        self.assertEqual(t.files, [("PS1 Pack/Ico (Europe)/Ico.cue", 1), ("PS1 Pack/Ico (Europe)/Ico.bin", 10), ("PS1 Pack/readme.txt", 1)])

    def test_single_file(self):
        raw, _ = make_torrent("Game (USA).iso", single=b"x" * 50)
        self.assertEqual(ts.parse_torrent(raw).files, [("Game (USA).iso", 50)])

    def test_paths_that_leave_the_folder_are_dropped(self):
        raw, _ = make_torrent("Pack", {"../evil.iso": b"x", "a/ok.iso": b"y", "C:/x.iso": b"z"})
        self.assertEqual([p for p, _s in ts.parse_torrent(raw).files], ["Pack/a/ok.iso"])

    def test_garbage_is_said_so(self):
        for bad in (b"", b"not a torrent", b"d4:infod4:name1:xee", benc({"info": {"name": "x", "pieces": b"", "files": []}})):
            with self.assertRaises(src.SourceError):
                ts.parse_torrent(bad)


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        p = mock.patch.object(torrents, "TORRENT_DIR", self.dir / "t")
        p.start()
        self.addCleanup(p.stop)


class ListTests(Setup):
    def test_games_from_a_torrent_file(self):
        raw, ih = make_torrent("PS1 Pack", {"Ico (Europe)/Ico (Europe).cue": b"c", "Ico (Europe)/Ico (Europe).bin": b"b" * 10, "Other (USA).iso": b"o" * 5})
        path = self.dir / "pack.torrent"
        path.write_bytes(raw)
        entries = ts.fetch_library(str(path), "", self.dir / "lib")
        self.assertEqual(sorted((e.title, e.size, e.remote_files) for e in entries), [("Ico", 11, 2), ("Other", 5, 1)])
        ico = next(e for e in entries if e.title == "Ico")
        self.assertTrue(all(line.startswith(f"torrent://{ih}/") for line in ico.remote_id.split("\n")))
        self.assertTrue((torrents.TORRENT_DIR / f"{ih}.torrent").is_file())  # (kept for the install)

    def test_header_sets_the_console(self):
        raw, _ = make_torrent("Pack", {"x/Game.iso": b"g"})
        path = self.dir / "p.torrent"
        path.write_bytes(raw)
        (e,) = ts.fetch_library(f"[Dreamcast]\n{path}", "", self.dir)
        self.assertEqual(e.system, "Dreamcast")

    def test_nothing_that_looks_like_a_game(self):
        raw, _ = make_torrent("Docs", {"a.txt": b"t"})
        path = self.dir / "d.torrent"
        path.write_bytes(raw)
        with self.assertRaises(src.SourceError):
            ts.fetch_library(str(path), "", self.dir)

    def test_a_missing_file_and_probe(self):
        with self.assertRaises(src.SourceError):
            ts.fetch_library(str(self.dir / "none.torrent"), "", self.dir)
        raw, _ = make_torrent("Pack", {"Game.iso": b"g"})
        path = self.dir / "p.torrent"
        path.write_bytes(raw)
        self.assertEqual(ts.probe(str(path)), ("", "Found 1 game in 1 torrent."))
        self.assertIn("magnet", ts.probe("magnet:?xt=urn:btih:abc")[1])

    def test_a_magnet_without_the_engine_says_why(self):
        engine = SimpleNamespace(ensure=mock.Mock(side_effect=torrents.TorrentSafetyError("Choose your VPN adapter first.")), note=None)
        with mock.patch.object(torrents, "ENGINE", engine), self.assertRaises(src.SourceError) as cm:
            ts.fetch_library("magnet:?xt=urn:btih:abc", "", self.dir)
        self.assertIn("VPN", str(cm.exception))


class FakeHandle:
    def __init__(self, params, data, steps):
        self.params, self.data, self.steps, self.polls = params, data, steps, 0
        self.removed = False
        self.peers = 3

    def file_progress(self):
        self.polls += 1
        sizes = [len(self.data[p]) for p in self.params.paths]
        full = self.polls >= self.steps
        out = []
        for i, p in enumerate(self.params.paths):
            wanted = self.params.file_priorities[i] > 0
            if wanted and full:
                path = Path(self.params.save_path) / p
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(self.data[p])
            out.append(sizes[i] if wanted and full else sizes[i] // 2 if wanted else 0)
        return out

    def status(self):
        return SimpleNamespace(num_peers=self.peers)


class FakeLT:
    def __init__(self, data):
        self.data = data

    def bdecode(self, raw):
        return raw

    def torrent_info(self, raw):
        t = ts.parse_torrent(raw)
        return SimpleNamespace(num_files=lambda: len(t.files), paths=[p for p, _s in t.files])

    class add_torrent_params:  # noqa: N801
        pass


class DownloadTests(Setup):
    def engine(self, data, steps=2, ip=""):
        added = []

        class Ses:
            def add_torrent(s, params):
                params.paths = params.ti.paths
                h = FakeHandle(params, data, steps)
                added.append(h)
                return h

            def remove_torrent(s, h):
                h.removed = True

        lt = FakeLT(data)
        eng = SimpleNamespace(ensure=lambda settings: None, lt=lt, ses=Ses(), bound_ip=ip, note=None, added=added)
        for patch in (mock.patch.object(torrents, "ENGINE", eng), mock.patch.object(torrents, "load_torrent_settings", lambda: {})):
            patch.start()
            self.addCleanup(patch.stop)
        return eng

    def listed(self, files):
        raw, ih = make_torrent("Pack", files)
        path = self.dir / "pack.torrent"
        path.write_bytes(raw)
        entries = ts.fetch_library(str(path), "", self.dir / "lib")
        return entries, ih

    def test_only_this_games_files_are_asked_for_and_land_in_its_folder(self):
        data = {"Pack/Ico (Europe)/Ico (Europe).cue": b"CUE", "Pack/Ico (Europe)/Ico (Europe).bin": b"B" * 40, "Pack/Other (USA).iso": b"O" * 30}
        entries, _ih = self.listed({p.split("/", 1)[1]: d for p, d in data.items()})
        eng = self.engine(data)
        ico = next(e for e in entries if e.title == "Ico")
        dest = self.dir / "games" / "PlayStation" / "Ico" / "Ico (Europe).cue"
        ticks = []
        got = ts.download(ico.remote_id, dest, lambda d, t: ticks.append(d / t), threading.Event())
        self.assertEqual(got, dest)
        self.assertEqual(dest.read_bytes(), b"CUE")
        self.assertEqual((dest.parent / "Ico (Europe).bin").read_bytes(), b"B" * 40)
        self.assertFalse((dest.parent / "Other (USA).iso").exists())
        handle = eng.added[0]
        self.assertEqual(sorted(handle.params.file_priorities), [0, 4, 4])  # (the other game's file is not asked for)
        self.assertTrue(handle.removed)  # (left the swarm)
        self.assertEqual([p.name for p in dest.parent.parent.iterdir()], ["Ico"])  # (work folder gone)
        self.assertEqual(ticks[-1], 1.0)

    def test_single_file_torrent(self):
        raw, ih = make_torrent("Game (USA).iso", single=b"G" * 20)
        path = self.dir / "g.torrent"
        path.write_bytes(raw)
        (e,) = ts.fetch_library(str(path), "", self.dir / "lib")
        self.engine({"Game (USA).iso": b"G" * 20})
        dest = self.dir / "out" / "Game (USA).iso"
        ts.download(e.remote_id, dest, lambda d, t: None, threading.Event())
        self.assertEqual(dest.read_bytes(), b"G" * 20)

    def test_cancel_leaves_no_game_and_keeps_the_work_folder(self):
        data = {"Pack/G.iso": b"G" * 20}
        entries, _ = self.listed({"G.iso": b"G" * 20})
        eng = self.engine(data, steps=10 ** 6)
        stop = threading.Event()
        stop.set()
        dest = self.dir / "out" / "G.iso"
        with self.assertRaises(src.SourceError):
            ts.download(entries[0].remote_id, dest, lambda d, t: None, stop)
        self.assertFalse(dest.exists())
        self.assertTrue(eng.added[0].removed)

    def test_a_dropped_vpn_stops_it(self):
        data = {"Pack/G.iso": b"G" * 20}
        entries, _ = self.listed({"G.iso": b"G" * 20})
        self.engine(data, steps=10 ** 6, ip="10.8.0.2")
        with mock.patch.object(torrents, "ip_is_local", return_value=False), self.assertRaises(src.SourceError) as cm:
            ts.download(entries[0].remote_id, self.dir / "out" / "G.iso", lambda d, t: None, threading.Event())
        self.assertIn("VPN", str(cm.exception))

    def test_a_missing_engine_and_missing_details_say_so(self):
        entries, ih = self.listed({"G.iso": b"G" * 20})
        eng = SimpleNamespace(ensure=mock.Mock(side_effect=torrents.TorrentSafetyError("needs libtorrent")), lt=None, ses=None, bound_ip="", note=None)
        with mock.patch.object(torrents, "ENGINE", eng), self.assertRaises(src.SourceError) as cm:
            ts.download(entries[0].remote_id, self.dir / "o" / "G.iso", lambda d, t: None, threading.Event())
        self.assertIn("libtorrent", str(cm.exception))
        (torrents.TORRENT_DIR / f"{ih}.torrent").unlink()
        with self.assertRaises(src.SourceError) as cm:
            ts.download(entries[0].remote_id, self.dir / "o" / "G.iso", lambda d, t: None, threading.Event())
        self.assertIn("Read the source again", str(cm.exception))

    def test_a_finished_file_is_not_fetched_again(self):
        entries, _ = self.listed({"G.iso": b"G" * 20})
        eng = self.engine({"Pack/G.iso": b"G" * 20})
        dest = self.dir / "o" / "G.iso"
        dest.parent.mkdir()
        dest.write_bytes(b"already")
        ts.download(entries[0].remote_id, dest, lambda d, t: None, threading.Event())
        self.assertEqual((dest.read_bytes(), eng.added), (b"already", []))

    def test_not_a_torrent_game(self):
        with self.assertRaises(src.SourceError):
            ts.download("https://h/a.iso", self.dir / "a.iso", lambda d, t: None, threading.Event())


class SourceKindTests(unittest.TestCase):
    def test_kind_is_known(self):
        self.assertEqual(src.KINDS["torrent"], "Torrent")
        self.assertIs(src._backend(src.Source("x", "torrent", "T", "magnet:?xt=urn:btih:a")), src._Torrent)


if __name__ == "__main__":
    unittest.main()
