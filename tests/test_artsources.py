"""Extra art sources (artsources.py): name matching, libretro / GameTDB / IGDB / Steam / Wikipedia against canned answers, the on/off switches,
laziness, and a busy site being left alone. No network: http() is replaced."""
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from distill import artsources as A
from distill.systems import SYSTEM_NAMES


def listing(*names):
    return "<html>" + "".join(f'<a href="{n.replace(" ", "%20")}.png">x</a>' for n in names) + "</html>"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.keys = {}
        self.calls = []
        self.routes = {}
        patches = [mock.patch.object(A, "FILE", self.dir / "switches.json"), mock.patch.object(A, "cache_dir", lambda: self.dir),
                   mock.patch.object(A, "http", self.fake_http), mock.patch.object(A.apikeys, "get", lambda n: self.keys.get(n, ""))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        A.reset()
        self.addCleanup(A.reset)

    def fake_http(self, url, data=None, headers=None, timeout=20, limit=0):
        self.calls.append(url)
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                body = answer(url, data) if callable(answer) else answer
                return body.encode("utf-8") if isinstance(body, str) else body
        raise urllib.error.HTTPError(url, 404, "no", {}, None)


class SwitchTests(Base):
    def test_defaults_and_keys(self):
        self.assertTrue(A.enabled("libretro"))
        self.assertFalse(A.enabled("steam"))  # off until switched on
        self.assertFalse(A.enabled("igdb"))  # on by default but no key
        self.assertTrue(A.switched_on("igdb"))
        self.keys.update(igdb_id="a", igdb_secret="b")
        self.assertTrue(A.enabled("igdb"))
        self.keys.pop("igdb_secret")
        self.assertFalse(A.enabled("igdb"))  # both are needed
        self.assertFalse(A.enabled("nonsense"))

    def test_switching_persists(self):
        A.set_enabled("libretro", False)
        A.set_enabled("steam", True)
        A.set_enabled("nonsense", True)
        self.assertFalse(A.enabled("libretro"))
        self.assertTrue(A.enabled("steam"))
        self.assertEqual(set(json.loads(A.FILE.read_text())), {"libretro", "steam"})

    def test_every_console_is_known(self):
        self.assertEqual(set(SYSTEM_NAMES) - set(A.CONSOLES), set())


class NameTests(unittest.TestCase):
    def test_norm_and_same_name(self):
        self.assertEqual(A.norm("Legend of Zelda, The (USA)"), A.norm("The Legend of Zelda"))
        self.assertTrue(A.same_name("Super Mario Bros. 3", "Super Mario Bros 3"))
        self.assertFalse(A.same_name("Demo Disc 08", "Demo Disc 18"))
        self.assertFalse(A.same_name("", "anything"))


class LibretroTests(Base):
    def setUp(self):
        super().setUp()
        self.routes[A.LIBRETRO] = listing("Sonic The Hedgehog (USA, Europe)", "Sonic The Hedgehog (Japan)", "Sonic The Hedgehog (Beta)",
                                           "Sonic _ Knuckles (World)", "Mega Man 2 (USA)", "Mega Man 3 (USA)")

    def find(self, **kw):
        return A.libretro_find("Sega - Mega Drive - Genesis", "Named_Boxarts", A.Query(**kw))

    def test_exact_file_name_first(self):
        self.assertTrue(self.find(title="Sonic", system="Mega Drive", stem="Sonic The Hedgehog (Japan)").endswith("Sonic%20The%20Hedgehog%20%28Japan%29.png"))

    def test_region_and_beta(self):
        got = self.find(title="Sonic The Hedgehog", system="Mega Drive", region="Japan")
        self.assertIn("%28Japan%29", got)
        got = self.find(title="Sonic The Hedgehog", system="Mega Drive", region="USA")
        self.assertIn("USA%2C%20Europe", got)
        got = self.find(title="Sonic The Hedgehog", system="Mega Drive")  # no region: never the beta
        self.assertNotIn("Beta", got)

    def test_underscore_stands_for_ampersand_and_numbers_must_match(self):
        self.assertIn("Knuckles", self.find(title="Sonic & Knuckles", system="Mega Drive"))
        self.assertIn("Mega%20Man%203", self.find(title="Mega Man 3", system="Mega Drive"))
        self.assertIsNone(self.find(title="Mega Man 4", system="Mega Drive"))  # close, but a different number

    def test_the_listing_is_kept_and_an_empty_one_is_not(self):
        self.find(title="Mega Man 2", system="Mega Drive")
        n = len(self.calls)
        A.libretro_forget()
        self.find(title="Mega Man 2", system="Mega Drive")  # from the disk copy
        self.assertEqual(len(self.calls), n)
        A.libretro_forget()
        self.routes[A.LIBRETRO] = urllib.error.HTTPError("u", 404, "no", {}, None)
        self.assertIsNone(A.libretro_find("Nowhere - Console", "Named_Boxarts", A.Query("x", "NES")))
        self.assertFalse(list(self.dir.glob("libretro_Nowhere*")))  # nothing saved for a folder that came back empty


class GameTdbTests(Base):
    def test_urls_by_region(self):
        self.routes["https://www.gametdb.com/wii"] = "GameTDB\nRMCE01 = Mario Kart Wii\nRMCP01 = Mario Kart Wii\nRMCJ01 = Mario Kart Wii\nR3OE01 = Other\n"
        urls = A.gametdb_urls(A.Query("Mario Kart Wii", "Wii", region="Europe"))
        self.assertTrue(urls[0].endswith("/wii/cover/EN/RMCP01.png"))
        self.assertTrue(all(u.startswith("https://art.gametdb.com/wii/cover/") for u in urls))
        self.assertEqual(A.gametdb_urls(A.Query("Mario Kart Wii", "NES")), [])  # a console it has no list for
        self.assertEqual(A.gametdb_urls(A.Query("Unknown Game", "Wii")), [])

    def test_switch_cover_is_jpg(self):
        self.routes["https://www.gametdb.com/switch"] = "GameTDB\n0100ABCD = Some Game\n"
        self.assertTrue(A.gametdb_urls(A.Query("Some Game", "Switch"))[0].endswith(".jpg"))


class IgdbTests(Base):
    def setUp(self):
        super().setUp()
        self.keys.update(igdb_id="cid", igdb_secret="sec")
        self.routes[A.TWITCH_TOKEN] = json.dumps({"access_token": "tok", "expires_in": 9999999})
        self.hit = {"name": "Chrono Trigger", "cover": {"image_id": "co1abc"}, "summary": "A time-travelling RPG.", "first_release_date": 797212800,
                    "screenshots": [{"image_id": "sc1"}, {"image_id": "../evil"}, {"image_id": "sc2"}], "videos": [{"video_id": "abcDEF123_-"}, {"video_id": "x"}],
                    "genres": [{"name": "Role-playing (RPG)"}],
                    "involved_companies": [{"company": {"name": "Square"}, "developer": True}, {"company": {"name": "Nintendo"}, "publisher": True}]}
        self.routes[A.IGDB_API + "/games"] = lambda url, data: json.dumps([{"name": "Chrono Cross"}, self.hit])

    def test_facts_and_bad_ids_dropped(self):
        f = A.igdb_find(A.Query("Chrono Trigger", "SNES"))
        self.assertEqual(f.cover, A.IGDB_IMG.format(size="t_cover_big_2x", id="co1abc"))
        self.assertEqual([u.rsplit("/", 1)[1] for u in f.shots], ["sc1.jpg", "sc2.jpg"])  # '../evil' is not an id
        self.assertEqual(f.videos, ["https://www.youtube.com/watch?v=abcDEF123_-"])  # 'x' is too short to be one
        self.assertEqual((f.year, f.developer, f.publisher, f.genres), ("1995", "Square", "Nintendo", "Role-playing (RPG)"))

    def test_asked_for_the_console_and_once(self):
        got = []
        self.routes[A.IGDB_API + "/games"] = lambda url, data: got.append(data.decode()) or json.dumps([self.hit])
        A.igdb_find(A.Query("Chrono Trigger", "SNES"))
        A.igdb_find(A.Query("Chrono Trigger", "SNES"))
        self.assertEqual(len(got), 1)
        self.assertIn("platforms = (19)", got[0])

    def test_no_match_is_none_and_a_refused_key_is_said(self):
        self.assertIsNone(A.igdb_find(A.Query("Totally Different", "SNES")))
        A.reset()
        self.routes[A.TWITCH_TOKEN] = urllib.error.HTTPError("u", 401, "no", {}, None)
        with self.assertRaisesRegex(ValueError, "Twitch refused"):
            A.igdb_check()


class SteamTests(Base):
    def setUp(self):
        super().setUp()
        self.routes[A.STEAM_SEARCH] = json.dumps({"items": [
            {"type": "app", "id": 11, "name": "Half-Life 2: Soundtrack"}, {"type": "app", "id": 22, "name": "Half-Life 2"},
            {"type": "sub", "id": 33, "name": "Half-Life 2"}]})
        self.routes[A.STEAM_DETAILS] = json.dumps({"22": {"success": True, "data": {
            "screenshots": [{"path_full": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/22/ss_a.1920x1080.jpg?t=1"},
                            {"path_full": "https://evil.example.com/x.jpg"}],
            "movies": [{"mp4": {"max": "https://video.akamai.steamstatic.com/store_trailers/22/movie_max.mp4?t=2"}}],
            "price_overview": {"final_formatted": "$9.99"}}}})

    def test_exact_name_and_validated_hosts(self):
        e = A.steam_extras(A.Query("Half-Life 2", "PlayStation 3"))
        self.assertEqual(e.shots, ["https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/22/ss_a.1920x1080.jpg"])  # the other host is refused
        self.assertEqual(len(e.videos), 1)
        self.assertEqual((e.price, e.page), ("$9.99", "https://store.steampowered.com/app/22"))

    def test_only_when_switched_on_and_no_match_is_none(self):
        q = A.Query("Half-Life 2", "Xbox")
        self.assertEqual(A.price(q), ("", ""))  # off by default
        A.set_enabled("steam", True)
        self.assertEqual(A.price(q), ("$9.99", "https://store.steampowered.com/app/22"))
        self.assertIsNone(A.steam_extras(A.Query("Nothing Like It", "Xbox")))


class WikipediaTests(Base):
    def page(self, title, extract, img="https://upload.wikimedia.org/a.png"):
        return {"title": title, "extract": extract, "fullurl": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"), "thumbnail": {"source": img}}

    def test_exact_page_beats_franchise_page(self):
        pages = {"1": self.page("Zelda (video game)", "Zelda is a 1986 action-adventure game by Nintendo."),
                 "2": self.page("Zelda", "Zelda is a video game franchise.")}
        self.routes[A.WIKI_API] = json.dumps({"query": {"pages": pages}})
        text, img, url = A.wikipedia(A.Query("Zelda", "NES"))
        self.assertIn("1986", text)
        self.assertTrue(url.endswith("Zelda_(video_game)"))

    def test_search_hit_must_be_the_same_game_and_pictures_come_from_wikimedia(self):
        def answer(url, data):
            if "generator=search" in url:
                return json.dumps({"query": {"pages": {"9": {**self.page("Sonic the Hedgehog 3", "A 1994 platform game.", "https://tracker.example/x.png"), "index": 1},
                                                       "8": {**self.page("Sonic the Hedgehog (1991 video game)", "A 1991 platform game."), "index": 2}}}})
            return json.dumps({"query": {"pages": {"-1": {"title": "x", "missing": ""}}}})
        self.routes[A.WIKI_API] = answer
        text, img, _ = A.wikipedia(A.Query("Sonic the Hedgehog", "Mega Drive"))
        self.assertIn("1991", text)  # not the sequel
        text, img, _ = A.wikipedia(A.Query("Sonic the Hedgehog 3", "Mega Drive"))
        self.assertEqual(img, "")  # a picture from anywhere but Wikimedia is not used
        self.assertEqual(A.wikipedia(A.Query("Something Else Entirely", "Mega Drive")), ("", "", ""))


class ChainTests(Base):
    def setUp(self):
        super().setUp()
        self.keys.update(igdb_id="cid", igdb_secret="sec")
        self.routes[A.LIBRETRO] = listing("Sonic The Hedgehog (USA, Europe)")
        self.routes[A.TWITCH_TOKEN] = json.dumps({"access_token": "tok", "expires_in": 9999999})
        self.routes[A.IGDB_API + "/games"] = json.dumps([{"name": "Sonic The Hedgehog", "cover": {"image_id": "abc"}}])
        self.q = A.Query("Sonic The Hedgehog", "Mega Drive")

    def test_best_source_first_and_later_ones_not_asked(self):
        it = A.cover_urls(self.q)
        source, url = next(it)
        self.assertEqual(source, "libretro")
        self.assertFalse([c for c in self.calls if "igdb" in c or "twitch" in c])  # not asked while the caller is satisfied
        self.assertEqual([s for s, _ in it][:1], ["igdb"])

    def test_a_switched_off_source_is_skipped(self):
        A.set_enabled("libretro", False)
        self.assertEqual(next(A.cover_urls(self.q))[0], "igdb")
        A.set_enabled("igdb", False)
        A.set_enabled("wikipedia", False)
        self.assertEqual(list(A.cover_urls(self.q)), [])

    def test_unknown_console_gives_nothing(self):
        self.assertEqual(list(A.cover_urls(A.Query("x", "Unknown"))), [])

    def test_busy_site_is_flagged_not_remembered_as_nothing(self):
        self.routes[A.LIBRETRO] = A.SiteBusy("busy")
        st = A.State()
        got = list(A.cover_urls(self.q, st))
        self.assertTrue(st.busy)
        self.assertEqual([s for s, _ in got], ["igdb"])  # the others still get their turn

    def test_a_failing_source_never_raises(self):
        self.routes[A.LIBRETRO] = urllib.error.URLError("down")
        self.routes[A.IGDB_API + "/games"] = "not json"
        st = A.State()
        self.assertEqual(list(A.cover_urls(self.q, st)), [])
        self.assertFalse(st.busy)

    def test_shots_trailers_info(self):
        self.routes[A.LIBRETRO] = listing("Sonic The Hedgehog (USA, Europe)")
        self.routes[A.IGDB_API + "/games"] = json.dumps([{"name": "Sonic The Hedgehog", "summary": "Fast.", "screenshots": [{"image_id": "s1"}],
                                                          "videos": [{"video_id": "vid12345"}]}])
        self.assertEqual([s for s, _ in A.shot_urls(self.q)], ["libretro", "igdb"])
        self.assertEqual(len(list(A.shot_urls(self.q, limit=1))), 1)
        self.assertEqual(A.trailers(self.q), ["https://www.youtube.com/watch?v=vid12345"])
        self.assertEqual(A.info(self.q).summary, "Fast.")


class HttpTests(unittest.TestCase):
    def setUp(self):
        A.reset()
        self.addCleanup(A.reset)

    def test_busy_answer_pauses_the_site(self):
        err = urllib.error.HTTPError("https://busy.example/x", 429, "slow", {"Retry-After": "30"}, None)
        with mock.patch.object(A.urllib.request, "urlopen", side_effect=err) as op:
            with self.assertRaises(A.SiteBusy):
                A.http("https://busy.example/x")
            with self.assertRaises(A.SiteBusy):  # asked again: refused without a request
                A.http("https://busy.example/y")
            self.assertEqual(op.call_count, 1)
        self.assertGreater(A._paused["busy.example"], 0)


if __name__ == "__main__":
    unittest.main()
