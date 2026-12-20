"""Fetching a game's trailer: addresses, the yt-dlp command, a direct download from a local server, a fake yt-dlp, cancelling and refusing."""
import http.server
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from distill import trailer as tr


class Words(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(tr.label("https://www.youtube.com/watch?v=abc", 1), "Trailer 1 (YouTube)")
        self.assertEqual(tr.label("https://youtu.be/abc", 2), "Trailer 2 (YouTube)")
        self.assertEqual(tr.label("https://cdn.akamai.steamstatic.com/x/movie_max.mp4", 3), "Trailer 3 (Steam)")
        self.assertEqual(tr.label("https://example.com/a.mp4"), "example.com")

    def test_direct_or_not(self):
        self.assertTrue(tr.is_direct("https://cdn.example.com/a/movie_max.mp4?t=1"))
        self.assertTrue(tr.is_direct("https://x/y.WEBM"))
        self.assertFalse(tr.is_direct("https://www.youtube.com/watch?v=abc"))

    def test_the_format_asks_for_at_most_1080p_and_something_playable(self):
        self.assertIn("height<=1080", tr.format_spec(True))
        self.assertIn("+ba", tr.format_spec(True))
        self.assertNotIn("+", tr.format_spec(False))  # without ffmpeg only one ready-made file will do
        self.assertIn("ext=mp4", tr.format_spec(False))

    def test_command(self):
        cmd = tr.command(Path("/t/yt-dlp"), "https://youtu.be/abc", Path("/tmp/x"), True)
        self.assertEqual(cmd[0], str(Path("/t/yt-dlp")))
        self.assertEqual(cmd[-2:], ["--", "https://youtu.be/abc"])  # the address can never be taken for an option
        self.assertIn("--no-playlist", cmd)
        self.assertIn("--max-filesize", cmd)
        self.assertIn("--merge-output-format", cmd)
        self.assertNotIn("--merge-output-format", tr.command(Path("/t/y"), "u", Path("/tmp"), False))

    def test_find_uses_the_art_sources_and_caps_the_list(self):
        with mock.patch.object(tr.emumovies, "credentials", return_value=None), \
                mock.patch.object(tr.art, "trailers", return_value=[f"https://x/{i}.mp4" for i in range(12)]) as t:
            got = tr.find("NiGHTS", "Sega Saturn", "USA", "NiGHTS (USA)")
        self.assertEqual(len(got), 8)
        q = t.call_args.args[0]
        self.assertEqual((q.title, q.system, q.region, q.stem), ("NiGHTS", "Sega Saturn", "USA", "NiGHTS (USA)"))


class Temp(unittest.TestCase):
    def test_temp_folders_are_recognised_and_removed(self):
        d = tr.make_temp()
        f = d / "trailer.mp4"
        f.write_bytes(b"x")
        self.assertTrue(tr.is_temp(f))
        tr.discard(f)
        self.assertFalse(d.exists())

    def test_discard_never_touches_other_folders(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "keep.mp4"
            f.write_bytes(b"x")
            self.assertFalse(tr.is_temp(f))
            tr.discard(f)
            self.assertTrue(f.exists())


class Serve(unittest.TestCase):
    """A small local web server stands in for Steam's video host."""

    @classmethod
    def setUpClass(cls):
        cls.body = b"v" * 50_000

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(h):
                if h.path.startswith("/small"):
                    data = b"tiny"
                elif h.path.startswith("/page"):
                    data = b"<html>"
                else:
                    data = cls.body
                h.send_response(200)
                h.send_header("Content-Length", str(len(data) if not h.path.startswith("/huge") else tr.MAX_BYTES + 1))
                h.end_headers()
                if not h.path.startswith("/huge"):
                    h.wfile.write(data)

            def log_message(h, *a):
                pass

        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.dir = tr.make_temp()
        self.addCleanup(lambda: tr.discard(self.dir / "x"))

    def test_a_direct_file_is_downloaded(self):
        seen = []
        got = tr.download(self.base + "/movie.mp4", self.dir, lambda f, t: seen.append(t))
        self.assertEqual(got.name, "trailer.mp4")
        self.assertEqual(got.read_bytes(), self.body)
        self.assertTrue(seen)

    def test_a_file_too_small_to_be_a_video_is_refused(self):
        with self.assertRaisesRegex(tr.TrailerError, "properly"):
            tr.download(self.base + "/small.mp4", self.dir)

    def test_too_large_is_refused_before_it_is_fetched(self):
        with self.assertRaisesRegex(tr.TrailerError, "too large"):
            tr.download(self.base + "/huge.mp4", self.dir)

    def test_cancel(self):
        with self.assertRaisesRegex(tr.TrailerError, "Cancelled"):
            tr.download(self.base + "/movie.mp4", self.dir, stop=lambda: True)

    def test_an_unreachable_host_says_so(self):
        with self.assertRaisesRegex(tr.TrailerError, "couldn't be downloaded"):
            tr.download("http://127.0.0.1:1/x.mp4", self.dir)


class FakeYtdlp(unittest.TestCase):
    def setUp(self):
        self.dir = tr.make_temp()
        self.addCleanup(lambda: tr.discard(self.dir / "x"))

    def proc(self, lines, code=0):
        p = mock.Mock()
        p.stdout = iter(lines)
        p.wait.return_value = code
        return p

    def test_progress_and_the_final_path(self):
        out = self.dir / "trailer.mp4"
        out.write_bytes(b"v" * 20_000)
        lines = ["dlp|1048576|4194304|NA|1000\n", "dlp|4194304|4194304|NA|1000\n", f"dlpath|{out}\n"]
        seen = []
        with mock.patch("subprocess.Popen", return_value=self.proc(lines)) as pop:
            got = tr.download("https://youtu.be/abc", self.dir, lambda f, t: seen.append(f), exe=Path("/t/yt-dlp"), ffmpeg=False)
        self.assertEqual(got, out)
        self.assertEqual([f for f in seen if f is not None], [0.25, 1.0])
        self.assertEqual(pop.call_args.args[0][-1], "https://youtu.be/abc")

    def test_a_failure_shows_ytdlps_own_reason(self):
        lines = ["ERROR: Video unavailable\n"]
        with mock.patch("subprocess.Popen", return_value=self.proc(lines, 1)):
            with self.assertRaisesRegex(tr.TrailerError, "Video unavailable"):
                tr.download("https://youtu.be/abc", self.dir, exe=Path("/t/yt-dlp"), ffmpeg=False)

    def test_no_ytdlp_says_where_to_get_it(self):
        with mock.patch.object(tr.ytdlp, "find_exe", return_value=None):
            with self.assertRaisesRegex(tr.TrailerError, "Download Tools"):
                tr.download("https://youtu.be/abc", self.dir)

    def test_a_cancel_stops_the_process(self):
        p = self.proc(["dlp|1|10|NA|1\n"])
        with mock.patch("subprocess.Popen", return_value=p):
            with self.assertRaisesRegex(tr.TrailerError, "Cancelled"):
                tr.download("https://youtu.be/abc", self.dir, stop=lambda: True, exe=Path("/t/yt-dlp"), ffmpeg=False)
        p.terminate.assert_called_once()

    def test_a_file_type_the_player_cannot_use_is_refused(self):
        out = self.dir / "trailer.flv"
        out.write_bytes(b"v" * 20_000)
        with mock.patch("subprocess.Popen", return_value=self.proc([f"dlpath|{out}\n"])):
            with self.assertRaisesRegex(tr.TrailerError, "can't use"):
                tr.download("https://youtu.be/abc", self.dir, exe=Path("/t/yt-dlp"), ffmpeg=False)


if __name__ == "__main__":
    unittest.main()


class Sweep(unittest.TestCase):
    def test_old_unsaved_trailers_are_removed_and_new_ones_kept(self):
        import os
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            old, new, other = root / f"{tr.TEMP_PREFIX}old", root / f"{tr.TEMP_PREFIX}new", root / "keep"
            for d in (old, new, other):
                d.mkdir()
            past = old.stat().st_mtime - 3 * 86400
            os.utime(old, (past, past))
            os.utime(other, (past, past))
            self.assertEqual(tr.sweep(86400, root), 1)
            self.assertFalse(old.exists())
            self.assertTrue(new.exists() and other.exists())
