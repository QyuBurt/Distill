"""Sources of games (sources.py): RomM is one kind, more can be added, and the Games library tells them apart. No Qt, no network."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from distill import apikeys
from distill import games as gm
from distill import romm
from distill import sources as src

from tests.test_romm import ROMS


class FakeKeys:
    """Stands in for apikeys so no key file is touched."""

    def __init__(self, **values):
        self.values = dict(values)

    def get(self, name):
        return self.values.get(name, "")

    def set(self, name, value):
        if value:
            self.values[name] = value
        else:
            self.values.pop(name, None)


class SourcesTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.keys = FakeKeys()
        patch = mock.patch.object(src, "_keys", lambda: self.keys)
        patch.start()
        self.addCleanup(patch.stop)
        self.store = gm.GameStore(self.dir / "games.db")  # opening a store binds the sources to its settings
        self.addCleanup(src.bind.__globals__.update, {"_get_setting": None, "_set_setting": None})


class ListTests(SourcesTestCase):
    def test_no_sources_until_something_is_set_up(self):
        self.assertEqual(src.all_sources(), [])

    def test_the_romm_server_from_old_settings_moves_into_the_sources_once(self):
        self.keys.values.update(romm_url="http://romm.local:8080", romm="rmm_x")
        src.bind(self.store.setting, self.store.set_setting)  # what opening the Games database does
        (s,) = src.all_sources()
        self.assertEqual((s.id, s.kind, s.name, s.legacy, s.url), ("romm", "romm", "RomM", True, "http://romm.local:8080"))
        self.assertEqual(src.credential(s), "rmm_x")
        self.assertTrue(src.configured(s))
        self.assertEqual((self.keys.get("romm_url"), self.keys.get("romm")), ("", ""))  # Settings no longer holds it
        src.bind(self.store.setting, self.store.set_setting)  # a second start changes nothing
        self.assertEqual(len(src.all_sources()), 1)

    def test_a_migrated_romm_can_be_taken_off_and_stays_off(self):
        self.keys.values.update(romm_url="http://romm.local:8080", romm="rmm_x")
        src.bind(self.store.setting, self.store.set_setting)
        self.assertTrue(src.remove("romm"))
        src.bind(self.store.setting, self.store.set_setting)
        self.assertEqual(src.all_sources(), [])

    def test_a_romm_address_without_a_token_is_not_moved(self):
        self.keys.values.update(romm_url="http://romm.local:8080")
        src.bind(self.store.setting, self.store.set_setting)
        self.assertEqual(src.all_sources(), [])

    def test_added_sources_keep_their_sign_in_in_the_keys_file(self):
        added = src.add("romm", "Garage RomM", "http://b:2", "tok2")
        self.assertTrue(added.id.startswith("src-"))
        self.assertEqual([s.name for s in src.all_sources()], ["Garage RomM"])
        self.assertEqual(self.keys.values[f"src_{added.id}"], "tok2")
        self.assertEqual(src.credential(added), "tok2")
        self.assertEqual(src.find(added.id).url, "http://b:2")

    def test_the_list_survives_a_restart(self):
        added = src.add("romm", "Garage", "http://b:2", "t")
        again = gm.GameStore(self.dir / "games.db")  # the same database, opened again
        self.assertEqual([s.id for s in src.all_sources()], [added.id])
        self.assertIsNotNone(again)

    def test_update_and_remove(self):
        s = src.add("romm", "Old", "http://b:2", "t")
        self.assertTrue(src.update(s.id, name="New", url="http://c:3", secret="t2"))
        self.assertEqual((src.find(s.id).name, src.find(s.id).url, self.keys.values[f"src_{s.id}"]), ("New", "http://c:3", "t2"))
        self.assertTrue(src.remove(s.id))
        self.assertIsNone(src.find(s.id))
        self.assertNotIn(f"src_{s.id}", self.keys.values)  # its sign-in is forgotten with it
        self.assertFalse(src.remove(s.id))

    def test_bad_additions_are_refused_in_words(self):
        with self.assertRaises(src.SourceError):
            src.add("nope", "X", "http://b")
        with self.assertRaises(src.SourceError):
            src.add("romm", "X", "  ")

    def test_a_damaged_list_is_ignored_not_fatal(self):
        self.store.set_setting(src.SETTING, "{not json")
        self.assertEqual(src.all_sources(), [])
        self.store.set_setting(src.SETTING, '[{"id": "romm", "kind": "romm"}, {"id": "a", "kind": "zzz"}, 5, {"id": "ok", "kind": "romm", "url": "u"}]')
        self.assertEqual([s.id for s in src.all_sources()], ["romm", "ok"])  # an unknown kind is dropped

    def test_a_sign_in_not_saved_yet_can_be_tried(self):
        s = src.add("romm", "Garage", "http://b:2", "saved")
        seen = []
        with mock.patch.object(romm.Client, "test", autospec=True, side_effect=lambda client: seen.append(client.headers["Authorization"]) or ""):
            self.assertEqual(src.test(s), "")
            self.assertEqual(src.test(s, "typed"), "")
        self.assertEqual(seen, ["Bearer saved", "Bearer typed"])

    def test_romm_errors_are_source_errors(self):
        self.assertTrue(issubclass(romm.RommError, src.SourceError))


class NamingTests(SourcesTestCase):
    def test_labels(self):
        s = src.add("romm", "Garage", "http://b:2", "t")
        self.assertEqual((src.label(""), src.label("romm"), src.label(s.id)), ("", "RomM", "Garage"))
        src.remove(s.id)
        self.assertEqual(src.label(s.id), "Remote")  # its games are still in the library
        self.assertEqual(gm.source_label("romm"), "RomM")

    def test_romm_keeps_its_old_root_key_and_folder_setting(self):
        legacy = src.Source("romm", "romm", "RomM", "http://Romm.local:8080/")
        self.assertEqual(src.root_key(legacy), "romm:romm.local:8080")  # what earlier versions wrote, so existing games match
        self.assertEqual(src.folder_setting(legacy), "romm_folder")
        self.assertEqual(src.synced_setting(legacy), "romm_synced")
        self.assertEqual(src.folder(legacy, self.dir), self.dir / "RomM")
        self.store.set_setting("romm_folder", str(self.dir / "mine"))
        self.assertEqual(src.folder(legacy, self.dir), self.dir / "mine")

    def test_another_source_gets_its_own_root_and_folder(self):
        s = src.add("romm", "Garage: 2/3", "http://b:2", "t")
        self.assertEqual(src.root_key(s), f"romm:{s.id}")
        self.assertEqual(src.folder(s, self.dir), self.dir / "Garage_ 2_3")  # a name is never a path


class LibraryTests(SourcesTestCase):
    def setUp(self):
        super().setUp()
        self.entries = [romm.to_entry(romm.parse_rom(d), "http://h", self.dir / "dl") for d in ROMS]

    def test_two_sources_keep_their_games_apart(self):
        second = src.add("romm", "Garage", "http://b:2", "t")
        self.assertEqual(self.store.sync_remote(self.entries, "romm:h", "romm"), (3, 0))
        self.assertEqual(self.store.sync_remote(self.entries[:2], src.root_key(second), second.id), (2, 0))  # the same ids on another server are other games
        by_source = {}
        for g in self.store.games():
            by_source.setdefault(g.source, []).append(g.name)
        self.assertEqual((len(by_source["romm"]), len(by_source[second.id])), (3, 2))
        self.assertEqual(self.store.sync_remote(self.entries[:1], src.root_key(second), second.id), (0, 1))  # a re-read of one changes only that source
        self.assertEqual(len([g for g in self.store.games() if g.source == "romm"]), 3)

    def test_romm_game_ids_are_what_they_always_were(self):
        self.store.sync_remote(self.entries, "romm:h", "romm")
        expected = {gm.game_id(f"romm://h/{e.remote_id}") for e in self.entries}
        self.assertEqual({g.id for g in self.store.games()}, expected)

    def test_removing_a_source_takes_its_games_and_only_those(self):
        second = src.add("romm", "Garage", "http://b:2", "t")
        self.store.sync_remote(self.entries, "romm:h", "romm")
        self.store.sync_remote(self.entries, src.root_key(second), second.id)
        self.assertEqual(self.store.forget_root(src.root_key(second)), 3)
        self.assertEqual({g.source for g in self.store.games()}, {"romm"})

    def test_the_source_filter(self):
        second = src.add("romm", "Garage", "http://b:2", "t")
        self.store.sync_remote(self.entries[:1], "romm:h", "romm")
        self.store.sync_remote(self.entries[1:2], src.root_key(second), second.id)
        local = mock.Mock(spec=["name", "system", "kind", "region", "size", "modified", "folder", "path"], name="x")
        local.name, local.system, local.kind, local.region, local.size, local.modified = "Local (USA).sfc", "SNES", "SFC", "USA", 1, 1.0
        local.folder, local.path = "", str(self.dir / "Local (USA).sfc")
        self.store.sync([local], str(self.dir))
        games = self.store.games()

        def names(want):
            return sorted(g.name for g in games if gm.matches_filters(g, {"source": want}))

        self.assertEqual(len(names("romm")), 1)
        self.assertEqual(len(names(second.id)), 1)
        self.assertEqual(len(names("remote")), 2)
        self.assertEqual(len(names("local")), 1)
        self.assertEqual(len(names("")), 3)

    def test_a_game_installs_through_its_source(self):
        s = src.add("romm", "Garage", "http://b:2", "tok")
        self.store.sync_remote(self.entries[:1], src.root_key(s), s.id)
        (g,) = self.store.games()
        dest = self.dir / "out.sfc"
        with mock.patch.object(romm.Client, "download", autospec=True, return_value=dest) as dl:
            got = src.download(s, g, dest, lambda a, b: None, threading.Event())
        self.assertEqual(got, dest)
        client, remote_id, remote_name, files, where = dl.call_args.args[:5]
        self.assertEqual((client.base, client.headers["Authorization"], remote_id, where), ("http://b:2", "Bearer tok", g.remote_id, dest))

    def test_fetch_reads_with_the_sources_own_sign_in(self):
        s = src.add("romm", "Garage", "http://b:2", "tok")
        with mock.patch.object(romm, "fetch_library", return_value=self.entries) as fl:
            out = src.fetch(s, self.dir / "dl")
        self.assertEqual(out, self.entries)
        self.assertEqual(fl.call_args.args[:3], ("http://b:2", "tok", self.dir / "dl"))

    def test_a_cover_comes_from_the_games_own_source(self):
        s = src.add("romm", "Garage", "http://b:2", "tok")
        self.store.sync_remote(self.entries[:1], src.root_key(s), s.id)
        (g,) = self.store.games()
        with mock.patch.object(romm.Client, "cover", autospec=True, return_value=b"img") as cv, \
                mock.patch.object(gm.rc, "set_cover", return_value=Path("c.png")) as put:
            self.assertEqual(gm._server_cover(g), Path("c.png"))
        self.assertEqual(cv.call_args.args[0].base, "http://b:2")
        self.assertEqual(put.call_args.args[:2], (g.id, b"img"))

    def test_the_cover_of_a_game_whose_source_is_gone_is_just_not_found(self):
        self.store.sync_remote(self.entries[:1], "romm:h", "romm")
        (g,) = self.store.games()
        self.assertIsNone(gm._server_cover(g))  # no RomM is set up in this test


class KeyTests(unittest.TestCase):
    def test_a_games_source_sign_in_can_be_kept_but_nothing_else_unknown(self):
        self.assertTrue(apikeys._known("romm"))
        self.assertTrue(apikeys._known("src_src-1a2b3c"))
        self.assertFalse(apikeys._known("src_"))
        self.assertFalse(apikeys._known("bogus"))
        self.assertEqual(apikeys._tidy({"src_x": " t ", "bogus": "y", "sgdb": "k"}, {})["keys"], {"src_x": "t", "sgdb": "k"})
        with self.assertRaises(KeyError):
            apikeys.set("bogus", "y")


if __name__ == "__main__":
    unittest.main()
