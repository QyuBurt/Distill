"""Discord presence (distill/discordrpc.py): the join secret, the activity payload and the pipe's message format. No Discord needed."""
from __future__ import annotations

import unittest

from distill import discordrpc as d


class JoinTests(unittest.TestCase):
    def test_a_youtube_track_round_trips_and_fits_discords_limit(self):
        s = d.encode_join("ytstream:dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley", 30_000, True, now_ms=1_000_000)
        self.assertTrue(s and len(s.encode()) <= d.SECRET_MAX)
        j = d.decode_join(s)
        self.assertEqual((j.kind, j.ref, j.title, j.artist), ("y", "dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley"))
        self.assertEqual(j.url, "ytstream:dQw4w9WgXcQ")
        self.assertEqual(j.position(now_ms=1_010_000), 40_000)  # 30 s in when sent, and 10 s have passed

    def test_a_paused_track_stays_where_it_was(self):
        j = d.decode_join(d.encode_join("ytstream:dQw4w9WgXcQ", "T", "A", 12_345, False, now_ms=5))
        self.assertEqual(j.position(now_ms=10**12), 12_345)

    def test_khinsider_pages_are_shared_when_they_fit(self):
        url = d.KHI + "/game-soundtracks/album/zelda/01.mp3"
        j = d.decode_join(d.encode_join(url, "Title", "", 0, True, now_ms=10))
        self.assertEqual(j.url, url)
        long = d.KHI + "/game-soundtracks/album/" + "x" * 150 + "/01.mp3"
        self.assertEqual(d.encode_join(long, "T", "A", 0, True), "")

    def test_local_files_cannot_be_shared(self):
        self.assertEqual(d.encode_join(r"C:\Music\a.mp3", "T", "A", 0, True), "")

    def test_long_and_odd_text_is_cut_to_fit_without_breaking_characters(self):
        s = d.encode_join("ytstream:dQw4w9WgXcQ", "é" * 200 + "|x", "ü" * 200, 0, True)
        self.assertLessEqual(len(s.encode()), d.SECRET_MAX)
        self.assertIsNotNone(d.decode_join(s))

    def test_strangers_secrets_are_rejected(self):
        for bad in ("", "x|y", "y|../../etc|1|t|a", "y|ab|1|t|a", "k|/other/path|1|t|a", "k|/game-soundtracks/album/../x|1|t|a",
                    "y|dQw4w9WgXcQ|notanumber|t|a", "y|dQw4w9WgXcQ|-5|t|a", "z|dQw4w9WgXcQ|1|t|a", "y|dQw4w9WgXcQ|1|" + "t" * 200 + "|a"):
            self.assertIsNone(d.decode_join(bad), bad)


class ActivityTests(unittest.TestCase):
    def test_a_playing_track_has_a_progress_bar_and_a_join_button(self):
        a = d.build_activity("Song", "Artist", "Album", "https://x/y.jpg", 60_000, 180_000, True, "secret", "p1", now_ms=1_000_000_000)
        self.assertEqual((a["type"], a["details"], a["state"]), (2, "Song", "Artist"))
        self.assertEqual(a["timestamps"], {"start": 999_940, "end": 1_000_120})
        self.assertEqual(a["assets"]["large_image"], "https://x/y.jpg")
        self.assertEqual(a["secrets"], {"join": "secret"})
        self.assertEqual(a["party"]["id"], "p1")

    def test_paused_has_no_clock_and_a_local_cover_is_left_out(self):
        a = d.build_activity("Song", "", "Album", r"C:\cover.jpg", 1, 2, False)
        self.assertNotIn("timestamps", a)
        self.assertNotIn("large_image", a["assets"])
        self.assertEqual(a["state"], "Album")
        self.assertEqual(a["assets"]["small_text"], "Paused")
        self.assertNotIn("secrets", a)

    def test_lines_are_never_shorter_than_discord_allows(self):
        a = d.build_activity("", "", "", "", 0, 0, True)
        self.assertGreaterEqual(len(a["details"]), 2)
        self.assertGreaterEqual(len(a["state"]), 2)


class FrameTests(unittest.TestCase):
    def test_frames_round_trip_and_partial_ones_wait(self):
        raw = d.frame(1, {"a": 1}) + d.frame(3, {"b": 2})
        buf = bytearray(raw[:-3])
        self.assertEqual(d.read_frames(buf), [(1, {"a": 1})])
        buf.extend(raw[-3:])
        self.assertEqual(d.read_frames(buf), [(3, {"b": 2})])
        self.assertEqual(len(buf), 0)

    def test_a_silly_length_is_dropped(self):
        buf = bytearray(b"\x01\x00\x00\x00\xff\xff\xff\x7f")
        self.assertEqual(d.read_frames(buf), [])
        self.assertEqual(len(buf), 0)


class PresenceTests(unittest.TestCase):
    def test_a_bad_application_id_is_explained_not_started(self):
        p = d.Presence()
        p.start("not a number")
        self.assertIn("Application ID", p.status)
        p.set({"details": "x"})  # harmless
        p.stop()

    def test_joins_are_handed_over_once(self):
        p = d.Presence()
        p._joins.append("s")
        self.assertEqual(p.take_joins(), ["s"])
        self.assertEqual(p.take_joins(), [])


if __name__ == "__main__":
    unittest.main()
