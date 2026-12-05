import json
import tempfile
import unittest
from pathlib import Path

from distill import musicbrainz as mb
from distill.mediastore import MediaStore
from distill.soundtracks import LinkError

DATA = {"release-groups": [
    {"id": "low", "score": 60, "title": "DECIDE"},
    {"id": "other", "score": 100, "title": "Something Else Entirely"},
    {"id": "good", "score": 100, "title": "DECIDE"}]}


class MusicBrainzTests(unittest.TestCase):
    def test_pick_group_needs_score_and_title(self):
        self.assertEqual(mb.pick_group(DATA, "DECIDE"), "good")
        self.assertEqual(mb.pick_group({"release-groups": [{"id": "x", "score": 100, "title": "Nope"}]}, "DECIDE"), "")
        self.assertEqual(mb.pick_group({}, "DECIDE"), "")

    def test_cover_for_asks_by_artist_and_album(self):
        seen = []

        def get(url):
            seen.append(url)
            return json.dumps(DATA)
        self.assertEqual(mb.cover_for('Dj"o', "DECIDE", get), "https://coverartarchive.org/release-group/good/front-500")
        self.assertIn("fmt=json", seen[0])
        self.assertIn("DECIDE", seen[0])
        self.assertIn("%5C%22", seen[0])  # the quote in the name is escaped

    def test_tries_each_artist_name_until_one_is_known(self):
        asked = []

        def get(url):
            asked.append(url)
            return json.dumps(DATA if "C418" in url else {"release-groups": []})
        got = mb.cover_for(["Daniel Rosenfeld", "C418"], "DECIDE", get, sleep=lambda _s: None)
        self.assertEqual(got, "https://coverartarchive.org/release-group/good/front-500")
        self.assertEqual(len(asked), 2)

    def test_a_group_with_no_picture_is_skipped_for_the_next_one(self):
        data = {"release-groups": [{"id": "bare", "score": 100, "title": "DECIDE"}, {"id": "pic", "score": 99, "title": "DECIDE"}]}
        got = mb.cover_for("Djo", "DECIDE", lambda _u: json.dumps(data), exists=lambda u: "pic" in u)
        self.assertTrue(got.endswith("/pic/front-500"))
        self.assertEqual(mb.cover_for("Djo", "DECIDE", lambda _u: json.dumps(data), exists=lambda u: False), "")

    def test_title_without_brackets_is_tried_too(self):
        self.assertEqual(mb.title_variants("DECIDE (Deluxe Edition)"), ["DECIDE (Deluxe Edition)", "DECIDE"])
        self.assertEqual(mb.title_variants("DECIDE"), ["DECIDE"])

    def test_artist_is_read_from_a_detail_line(self):
        self.assertEqual(mb.artists_in("Album \u00b7 C418 \u00b7 24 tracks"), ["C418"])
        self.assertEqual(mb.artists_in("Album \u00b7 13 tracks"), [])
        self.assertEqual(mb.artists_in("Song \u00b7 C418 \u00b7 3:45"), ["C418"])

    def test_unreadable_answer_is_an_error(self):
        with self.assertRaises(LinkError):
            mb.cover_for("a", "b", lambda _u: "<html>")

    def test_cover_url_remembers_hits_and_misses(self):
        with tempfile.TemporaryDirectory() as d:
            store = MediaStore(Path(d) / "m.db")
            self.addCleanup(store.close)
            calls = []
            clock = {"t": 1000.0}

            def get(url):
                calls.append(url)
                return json.dumps(DATA if "DECIDE" in url else {"release-groups": []})
            now = lambda: clock["t"]
            self.assertEqual(mb.cover_url(store, "Djo", "DECIDE", get, now), ("https://coverartarchive.org/release-group/good/front-500", True))
            self.assertEqual(mb.cover_url(store, "Djo", "DECIDE", get, now)[1], False)  # remembered
            self.assertEqual(mb.cover_url(store, "Djo", "Unknown", get, now), ("", True))
            self.assertEqual(mb.cover_url(store, "Djo", "Unknown", get, now), ("", False))  # a miss is remembered too
            clock["t"] += 8 * 86400
            self.assertEqual(mb.cover_url(store, "Djo", "Unknown", get, now), ("", True))  # ...for a week
            self.assertEqual(len(calls), 3)

    def test_a_network_failure_is_not_remembered(self):
        with tempfile.TemporaryDirectory() as d:
            store = MediaStore(Path(d) / "m.db")
            self.addCleanup(store.close)

            def boom(_u):
                raise LinkError("down")
            self.assertEqual(mb.cover_url(store, "a", "b", boom), ("", True))
            self.assertEqual(mb.cover_url(store, "a", "b", lambda _u: json.dumps(DATA))[1], True)


if __name__ == "__main__":
    unittest.main()
