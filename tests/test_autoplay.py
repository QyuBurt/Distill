"""Autoplay: when the queue ends, carry on with YouTube Music's radio for the last song. The rules (autoplay.py) and the
ytmusicapi side (ytartists.parse_related / ArtistProvider.related) are tested here with no player and no network."""
from __future__ import annotations

import random
import unittest

from tests import helpers  # noqa: F401

from distill import autoplay as ap
from distill import ytartists as yta
from distill.downloads import LinkError
from distill.mediaqueue import PlayQueue, QueueItem, REPEAT_ALL, REPEAT_ONE
from distill.soundtracks import Album

A, B, C, D = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"  # video ids are 11 characters


def yt(vid, source="youtube", n=0):
    return QueueItem(f"song {vid}", "Album", "ytstream:" + vid, "", source, "v:" + vid, n)


def khi(n=0):
    return QueueItem(f"track {n}", "Album", f"https://example/{n}.mp3", "", "khinsider", "slug", n)


def song(vid):
    return Album("youtube", "v:" + vid, f"song {vid}", "Song", 1.0, "", 1)


def queue(items, at):
    q = PlayQueue(random.Random(1))
    q.set(items, at)
    return q


# what ytmusicapi's get_watch_playlist returns: tracks are named differently from a song search's rows
RADIO = {"tracks": [
    {"videoId": A, "title": "Seed", "artists": [{"name": "Djo"}], "length": "3:20",
     "thumbnail": [{"url": "https://lh3.googleusercontent.com/a=w60-h60", "width": 60, "height": 60}, {"url": "https://lh3.googleusercontent.com/a=w120-h120", "width": 120, "height": 120}]},
    {"videoId": B, "title": "Related one", "artists": [{"name": "Other"}, {"name": "Band"}], "length": "4:01", "thumbnail": []},
    {"videoId": B, "title": "Same again"},
    {"videoId": C, "title": "Gone", "isAvailable": False},
    {"title": "no id"}, "junk",
    {"videoId": D, "title": "Last", "artists": [], "length": None}],
    "lyrics": "MPLY", "related": "MPRE"}


class VideoIdTests(unittest.TestCase):
    def test_reads_the_id_from_a_stream_address(self):
        self.assertEqual(ap.video_id("ytstream:" + A), A)

    def test_anything_else_has_none(self):
        for url in ("https://example/a.mp3", r"C:\music\a.mp3", "ytstream:", "ytstream:short", "ytstream:" + A + "x"):
            self.assertEqual(ap.video_id(url), "", url)

    def test_only_youtube_tracks_seed_a_radio(self):
        self.assertEqual(ap.seed_of(yt(A)), A)
        self.assertEqual(ap.seed_of(yt(A, source="ytmusic")), A)  # a track of a YouTube Music release
        self.assertEqual(ap.seed_of(khi()), "")
        self.assertEqual(ap.seed_of(None), "")
        self.assertEqual(ap.seed_of(QueueItem("t", "a", "ytstream:" + A, "", "khinsider", "x", 0)), "")

    def test_seen_ids_counts_every_youtube_track_in_the_queue(self):
        self.assertEqual(ap.seen_ids([yt(A), khi(), yt(B)]), {A, B})


class WantedSeedTests(unittest.TestCase):
    def test_asks_when_the_last_track_plays(self):
        self.assertEqual(ap.wanted_seed(queue([yt(A), yt(B)], 1), True), B)

    def test_not_while_more_tracks_are_still_to_come(self):
        self.assertEqual(ap.wanted_seed(queue([yt(A), yt(B)], 0), True), "")

    def test_not_when_off_or_nothing_plays(self):
        self.assertEqual(ap.wanted_seed(queue([yt(A)], 0), False), "")
        q = queue([yt(A)], 0)
        q.stop()
        self.assertEqual(ap.wanted_seed(q, True), "")
        self.assertEqual(ap.wanted_seed(PlayQueue(), True), "")

    def test_not_when_repeat_would_loop_the_queue(self):
        for mode in (REPEAT_ALL, REPEAT_ONE):
            q = queue([yt(A)], 0)
            q.repeat = mode
            self.assertEqual(ap.wanted_seed(q, True), "", mode)

    def test_not_after_a_track_from_another_source(self):
        self.assertEqual(ap.wanted_seed(queue([yt(A), khi()], 1), True), "")

    def test_with_shuffle_the_last_in_play_order_counts(self):
        q = PlayQueue(random.Random(3))
        q.set_shuffle(True)
        q.set([yt(A), yt(B), yt(C)], 0)
        while q.step(1):
            pass
        self.assertEqual(ap.wanted_seed(q, True), ap.seed_of(q.current()))
        self.assertNotEqual(ap.wanted_seed(q, True), "")

    def test_can_continue_keeps_the_skip_button_lit_on_the_last_track(self):
        q = queue([yt(A)], 0)
        self.assertFalse(q.can_step(1))
        self.assertTrue(ap.can_continue(q, True))
        self.assertFalse(ap.can_continue(q, False))


class FreshSongsTests(unittest.TestCase):
    def test_leaves_out_what_is_queued_and_repeats(self):
        got = ap.fresh_songs([song(A), song(B), song(B), song(C)], {A})
        self.assertEqual([s.ident for s in got], ["v:" + B, "v:" + C])

    def test_keeps_the_order_and_stops_at_the_limit(self):
        ids = [f"{chr(97 + i)}" * 11 for i in range(10)]
        got = ap.fresh_songs([song(i) for i in ids], set(), limit=4)
        self.assertEqual([s.ident for s in got], ["v:" + i for i in ids[:4]])

    def test_ignores_anything_that_is_not_a_song(self):
        self.assertEqual(ap.fresh_songs([Album("ytmusic", "OLAK5x", "An album", "", 1.0)], set()), [])

    def test_the_queue_end_to_end(self):
        q = queue([yt(A), yt(B)], 1)
        songs = yta.parse_related(RADIO)
        q.append([QueueItem(s.title, s.title, "ytstream:" + s.ident.removeprefix("v:"), "", s.provider, s.ident, 0)
                  for s in ap.fresh_songs(songs, ap.seen_ids(q.items))])
        self.assertTrue(q.step(1, auto=True))  # the radio's first song plays after the last of the queue
        self.assertEqual(ap.seed_of(q.current()), D)  # (A and B were already queued, C is unavailable)
        self.assertEqual(ap.wanted_seed(q, True), D)  # and it is the last again, so the radio is asked about it next


class ParseRelatedTests(unittest.TestCase):
    def test_reads_a_radio_like_a_song_list(self):
        songs = yta.parse_related(RADIO)
        self.assertEqual([s.ident for s in songs], ["v:" + A, "v:" + B, "v:" + D])  # no id, no repeat, no unavailable song
        first = songs[0]
        self.assertEqual(first.provider, "youtube")
        self.assertEqual(first.title, "Seed")
        self.assertEqual(first.detail, "Song  \u00b7  Djo  \u00b7  3:20")
        self.assertEqual(first.art, "https://lh3.googleusercontent.com/a=w544-h544")  # the biggest cover, sharpened like every other tile
        self.assertEqual(songs[1].detail, "Song  \u00b7  Other, Band  \u00b7  4:01")
        self.assertEqual(songs[2].detail, "Song")

    def test_odd_shapes_give_nothing(self):
        for data in (None, {}, {"tracks": None}, {"tracks": "x"}, [], "x"):
            self.assertEqual(yta.parse_related(data), [], repr(data))


class FakeClient:
    def __init__(self, data=None, error=None):
        self.data, self.error, self.calls = data, error, []

    def get_watch_playlist(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.data


class ProviderTests(unittest.TestCase):
    def test_asks_for_the_radio_of_the_song(self):
        client = FakeClient(RADIO)
        songs = yta.ArtistProvider(client).related(A, limit=10)
        self.assertEqual(client.calls, [{"videoId": A, "radio": True, "limit": 10}])
        self.assertEqual(len(songs), 3)

    def test_a_failure_is_a_link_error_with_the_reason(self):
        with self.assertRaises(LinkError) as cm:
            yta.ArtistProvider(FakeClient(error=KeyError("tracks"))).related(A)
        self.assertIn("radio", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
