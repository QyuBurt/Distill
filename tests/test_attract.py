"""What attract mode gathers: candidates, a game's facts, words on a scene, shown history, platform info and the video file functions."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import helpers  # noqa: F401
from distill import attract as at
from distill import attractmath as am
from distill import gamemedia as media
from distill import games as gm


class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="distill_attract_")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        for target, value in ((media, "MEDIA_DIR"),):
            p = mock.patch.object(target, value, self.root / "media")
            p.start()
            self.addCleanup(p.stop)
        self.covers = set()
        p = mock.patch.object(gm, "cover_path", lambda g: self.root / "c.jpg" if g.id in self.covers else None)
        p.start()
        self.addCleanup(p.stop)
        self.store = gm.GameStore(self.root / "games.db")

    def add(self, *names, system="Sega Saturn"):
        entries = [SimpleNamespace(name=n, system=system, kind="CHD", region="", size=5, modified=1.0, folder="", path=str(self.root / n)) for n in names]
        self.store.sync(entries, str(self.root))
        return [self.store.get(gm.game_id(str(self.root / n))) for n in names]


class Candidates(Base):
    def test_art_and_video_flags(self):
        a, b = self.add("A.chd", "B.chd")
        self.covers.add(a.id)
        media.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        (media.MEDIA_DIR / f"back_{b.id}.jpg").write_bytes(b"x")
        (media.MEDIA_DIR / f"video_{b.id}.mp4").write_bytes(b"x")
        got = {c.id: c for c in at.candidates(self.store.games(), {})}
        self.assertTrue(got[a.id].has_cover and not got[a.id].has_backdrop and not got[a.id].has_video)
        self.assertTrue(got[b.id].has_backdrop and got[b.id].has_video and not got[b.id].has_cover)

    def test_versions_merged_on_the_page_use_the_leads_art_and_appear_once(self):
        a, b = self.add("A (USA).chd", "A (Europe).chd")
        self.covers.update({a.id, b.id})
        media.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        (media.MEDIA_DIR / f"back_{a.id}.jpg").write_bytes(b"x")
        got = at.candidates(self.store.games(), {}, key_of=lambda gid: a.id)
        self.assertEqual([c.id for c in got], [a.id])
        self.assertTrue(got[0].has_backdrop)
        f = at.facts_for(b, None, key=a.id)
        self.assertIsNotNone(f.backdrop)

    def test_shown_time_released_and_missing(self):
        (a,) = self.add("A.chd")
        c = at.candidates([a], {a.id: 123.0}, released_of=lambda i: "July 5, 1996", missing={a.id})[0]
        self.assertEqual((c.last_shown, c.released, c.missing), (123.0, "July 5, 1996", True))

    def test_a_hidden_tag_keeps_a_game_out_of_the_draw(self):
        (a,) = self.add("A.chd")
        self.covers.add(a.id)
        a.tags = "co-op|hide"
        c = at.candidates([a], {})[0]
        self.assertFalse(am.eligible(c))


class Shown(Base):
    def test_round_trip(self):
        shown = {}
        at.remember_shown(shown, "g1", 10.0)
        at.remember_shown(shown, "g2", 20.0)
        at.save_shown(self.store, shown)
        self.assertEqual(at.load_shown(self.store), {"g1": 10.0, "g2": 20.0})

    def test_only_the_newest_are_kept(self):
        shown = {}
        for i in range(10):
            at.remember_shown(shown, f"g{i}", float(i), limit=4)
        self.assertEqual(sorted(shown), ["g6", "g7", "g8", "g9"])

    def test_recent_ids_are_newest_first(self):
        self.assertEqual(at.recent_ids({"a": 1.0, "b": 3.0, "c": 2.0}, 2), ("b", "c"))

    def test_bad_stored_data_is_ignored(self):
        self.store.set_setting(at.SHOWN_KEY, "not json")
        self.assertEqual(at.load_shown(self.store), {})
        self.store.set_setting(at.SHOWN_KEY, "[1,2]")
        self.assertEqual(at.load_shown(self.store), {})


class Facts(Base):
    def test_facts_use_details_without_fetching(self):
        (a,) = self.add("A.chd")
        d = gm.Details(overview="Fly.", developers="Sonic Team, Other", publishers="Sega", genres="Platformer, Action", released="July 5, 1996")
        f = at.facts_for(a, d)
        self.assertEqual((f.developer, f.publisher, f.genre, f.released, f.overview), ("Sonic Team", "Sega", "Platformer", "July 5, 1996", "Fly."))

    def test_the_players_own_details_win(self):
        (a,) = self.add("A.chd")
        a.developer, a.genre = "Mine", "RPG"
        f = at.facts_for(a, gm.Details(developers="Theirs", genres="Other"))
        self.assertEqual((f.developer, f.genre), ("Mine", "RPG"))

    def test_no_details_is_fine(self):
        (a,) = self.add("A.chd")
        f = at.facts_for(a, None)
        self.assertEqual((f.overview, f.cover, f.backdrop, f.video, f.album, f.shots), ("", None, None, None, None, []))

    def test_saved_details_are_read_without_a_fetch_whatever_their_age(self):
        (a,) = self.add("A.chd")
        store = mock.Mock()
        store.cache_stale.return_value = {"overview": "Fly fast.", "developers": "Sonic Team", "publishers": "", "genres": "", "released": ""}
        d = gm.saved_details(a.id, store)
        self.assertEqual(d.overview, "Fly fast.")
        store.cache_stale.assert_called_once_with(f"lbg1:{a.id}")

    def test_nothing_saved_or_an_empty_entry_is_no_details(self):
        store = mock.Mock()
        store.cache_stale.return_value = None
        self.assertIsNone(gm.saved_details("x", store))
        store.cache_stale.return_value = {"overview": "", "developers": ""}
        self.assertIsNone(gm.saved_details("x", store))
        store.cache_stale.side_effect = OSError("unreadable")
        self.assertIsNone(gm.saved_details("x", store))
        self.assertIsNone(gm.saved_details("x", None))

    def test_the_local_database_gives_details_at_once_and_means_nothing_is_missing(self):
        (a,) = self.add("A.chd")
        entry = {"overview": "From the database.", "developer": "Team", "publisher": "Pub", "genres": "RPG", "released": "1997", "year": "1997"}
        with mock.patch.object(gm.lbdump, "available", return_value=True), mock.patch.object(gm.lbdump, "best", return_value="42"), \
                mock.patch.object(gm.lbdump, "entry", return_value=entry):
            d = gm.local_details(a)
            self.assertEqual((d.overview, d.developers), ("From the database.", "Team"))
            self.assertFalse(gm.details_missing(a, mock.Mock(cache_stale=mock.Mock(return_value=None))))
        with mock.patch.object(gm.lbdump, "available", return_value=False):
            self.assertIsNone(gm.local_details(a))

    def test_details_are_missing_until_saved_or_tried_this_week(self):
        (a,) = self.add("A.chd")
        store = mock.Mock()
        with mock.patch.object(gm.lbdump, "available", return_value=False):
            store.cache_stale.return_value, store.cache_get.return_value = None, None
            self.assertTrue(gm.details_missing(a, store))  # never looked up
            store.cache_get.return_value = {}  # looked up this week, nothing found: not asked again...
            self.assertFalse(gm.details_missing(a, store))
            self.assertTrue(gm.details_missing(a, store, retry=True))  # ...unless the player asks to look again
            store.cache_stale.return_value = {"overview": "Saved."}
            self.assertFalse(gm.details_missing(a, store, retry=True))

    def test_the_idle_show_provider_reads_saved_details_for_games_never_opened(self):
        from distill.ui.attract_ctl import Provider
        calls = []

        def saved(gid, local):
            calls.append((gid, local))
            return gm.Details(overview="Saved.") if gid == "a" else None

        p = Provider(self.store, {}, None, {}, saved=saved)
        self.assertEqual(p.details_of("a").overview, "Saved.")
        p.details_of("a")
        self.assertEqual(calls, [("a", True)])  # read once
        self.assertIsNone(p.details_of("b", local=False))
        p.details.update({"c": gm.Details(overview="Open page.")})
        self.assertEqual(p.details_of("c").overview, "Open page.")  # the page's own wins

    def test_album_comes_from_the_store(self):
        (a,) = self.add("A.chd")
        store = mock.Mock()
        store.game_album.return_value = "ALBUM"
        self.assertEqual(at.facts_for(a, None, store).album, "ALBUM")
        store.game_album.side_effect = RuntimeError
        self.assertIsNone(at.facts_for(a, None, store).album)

    def test_screenshots_are_limited(self):
        (a,) = self.add("A.chd")
        media.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        for i in range(6):
            (media.MEDIA_DIR / f"shot_{a.id}_{i:02d}.jpg").write_bytes(b"x" * 10)
        self.assertEqual(len(at.facts_for(a, None, shots=3).shots), 3)


class Words(unittest.TestCase):
    def facts(self, **kw):
        return at.Facts("g", "NiGHTS", "Sega Saturn", **kw)

    def test_chips(self):
        f = self.facts(genre="Platformer", developer="Sonic Team", rating=5, play_seconds=6 * 3600, discs=4, on_server=True)
        self.assertEqual(at.chips(f), ["Platformer", "Sonic Team", "★★★★★", "Played 6 h", "4 discs"])  # the fifth is the last that fits

    def test_chips_skip_what_is_not_known(self):
        self.assertEqual(at.chips(self.facts()), [])
        self.assertEqual(at.chips(self.facts(on_server=True)), ["On server"])

    def test_hours(self):
        self.assertEqual(at.hours_text(30), "")
        self.assertEqual(at.hours_text(600), "Played 10 min")
        self.assertEqual(at.hours_text(5400), "Played 1.5 h")
        self.assertEqual(at.hours_text(7200), "Played 2 h")
        self.assertEqual(at.hours_text(40 * 3600), "Played 40 h")

    def test_eyebrow(self):
        f = self.facts(year="1996")
        self.assertEqual(at.eyebrow(am.Scene("game", "x", "g"), f), "Sega Saturn · 1996")
        self.assertEqual(at.eyebrow(am.Scene("today", "x", "g", "On this day · 1996"), f), "On this day · 1996 · Sega Saturn")
        self.assertEqual(at.eyebrow(am.Scene("recent", "x", "g", "Recently added"), f), "Recently added · Sega Saturn")
        self.assertEqual(at.eyebrow(am.Scene("game", "x", "g"), at.Facts("g", "t", "")), "")

    def test_blurb_cuts_at_a_sentence(self):
        text = "A fairly long first sentence here. " + "word " * 80
        self.assertEqual(at.blurb(text, 60), "A fairly long first sentence here.")
        self.assertTrue(at.blurb("Tiny. " + "word " * 80, 60).endswith("…"))  # a sentence end too early is not worth stopping at
        self.assertEqual(at.blurb("short", 60), "short")

    def test_blurb_never_cuts_a_word(self):
        out = at.blurb("alpha " * 100, 50)
        self.assertTrue(out.endswith("…"))
        self.assertTrue(all(w in ("alpha", "alpha…") for w in out.split()))


class Platforms(unittest.TestCase):
    def test_known_and_unknown(self):
        self.assertEqual(at.platform_info("sega saturn")["maker"], "Sega")
        self.assertEqual(at.platform_info("Nowhere Box"), {})

    def test_every_entry_is_complete(self):
        for name, row in at._load_info().items():
            self.assertTrue(row["maker"] and row["blurb"] and 1970 <= row["year"] <= 2030, name)

    def test_every_library_platform_name_the_app_knows_has_a_line(self):
        for name in ("NES", "SNES", "Sega Saturn", "Dreamcast", "PlayStation", "PSP", "Nintendo 64", "Switch", "Xbox 360", "3DO"):
            self.assertTrue(at.platform_info(name), name)

    def test_platform_facts(self):
        c = [am.Cand("a", "Sega Saturn", year="1998", play_seconds=7200), am.Cand("b", "Sega Saturn", year="1996")]
        f = at.platform_facts(c, "Sega Saturn")
        self.assertEqual((f["games"], f["hours"], f["newest"], f["year"], f["maker"]), (2, 2, 1998, 1994, "Sega"))


class Videos(Base):
    def make(self, name, data=b"video"):
        p = self.root / name
        p.write_bytes(data)
        return p

    def test_keep_a_copy(self):
        src = self.make("clip.MP4")
        got = media.set_video("g1", src)
        self.assertEqual(got.name, "video_g1.mp4")
        src.unlink()  # the original may go
        self.assertEqual(media.cached_video("g1"), got)
        self.assertEqual(got.read_bytes(), b"video")

    def test_a_new_one_replaces_the_old(self):
        media.set_video("g1", self.make("a.mp4"))
        media.set_video("g1", self.make("b.webm", b"newer"))
        self.assertEqual(media.cached_video("g1").name, "video_g1.webm")
        self.assertEqual(len(list(media.MEDIA_DIR.glob("video_g1.*"))), 1)

    def test_not_a_video(self):
        self.assertIsNone(media.set_video("g1", self.make("a.txt")))
        self.assertIsNone(media.set_video("g1", self.root / "nope.mp4"))
        self.assertIsNone(media.cached_video("g1"))

    def test_clear(self):
        media.set_video("g1", self.make("a.mp4"))
        media.clear_video("g1")
        self.assertIsNone(media.cached_video("g1"))

    def test_one_games_video_is_not_anothers(self):
        media.set_video("g1", self.make("a.mp4"))
        self.assertIsNone(media.cached_video("g10"))
        self.assertIsNone(media.cached_video("g"))


if __name__ == "__main__":
    unittest.main()
