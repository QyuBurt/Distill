"""The PC Recomps engine: catalog, release file choice, install from a local server, update check, ROM matching, covers."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest import mock

from tests import helpers  # noqa: F401  (puts the project on sys.path)
from distill import recomps as rc


def asset(name: str, size: int = 10, digest: str = "") -> dict:
    return {"name": name, "url": f"https://x/{name}", "size": size, "digest": digest}


def recomp(**kw) -> rc.Recomp:
    base = dict(id="g", name="Game Port", game="The Game", system="Nintendo 64", repo="o/game")
    base.update(kw)
    return rc.Recomp(**base)


class Isolated(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory(prefix="distill_rc_")
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        p = mock.patch.object(rc, "ROOT", self.tmp / "recomps")
        p.start()
        self.addCleanup(p.stop)
        (self.tmp / "recomps").mkdir()
        from distill import apikeys  # saved API keys stay out of the real app folder
        p = mock.patch.object(apikeys, "FILE", self.tmp / "apikeys.json")
        p.start()
        self.addCleanup(p.stop)
        apikeys._cache = None


class CatalogTests(Isolated):
    def test_bundled_catalog_loads_and_is_sane(self):
        cat = rc.load_catalog([rc.bundled_catalog()])
        self.assertGreaterEqual(len(cat), 5)
        self.assertEqual(len({r.id for r in cat}), len(cat))
        for r in cat:
            self.assertRegex(r.repo, r"^[\w.-]+/[\w.-]+$")
            self.assertTrue(r.system and r.game)

    def test_user_file_overrides_and_adds_and_bad_files_are_skipped(self):
        a, b = self.tmp / "a.json", self.tmp / "b.json"
        a.write_text(json.dumps({"recomps": [{"id": "x", "name": "X", "system": "SNES", "repo": "o/x"}]}))
        b.write_text(json.dumps([{"id": "x", "name": "X2", "system": "SNES", "repo": "o/x"}, {"id": "y", "name": "Y", "system": "NES", "repo": "o/y"},
                                 {"name": "no id"}]))
        cat = {r.id: r for r in rc.load_catalog([a, b, self.tmp / "missing.json"])}
        self.assertEqual(set(cat), {"x", "y"})
        self.assertEqual(cat["x"].name, "X2")
        (self.tmp / "bad.json").write_text("{not json")
        self.assertEqual(rc.load_catalog([self.tmp / "bad.json"]), [])


class AssetPickTests(unittest.TestCase):
    NAMES = ["Game-Windows.zip", "Game-Linux.zip", "Game-Mac.zip", "Game.AppImage", "Game-source.zip", "Game-Windows-arm64.zip",
             "Game-Windows.zip.sha256", "Game-installer.msi", "Game-macos-universal.dmg"]

    def pick(self, plat: str, machine: str = "x64", rcp: rc.Recomp | None = None):
        got = rc.pick_asset([asset(n) for n in self.NAMES], rcp, plat, machine)
        return got["name"] if got else None

    def test_each_platform(self):
        self.assertEqual(self.pick("windows"), "Game-Windows.zip")
        self.assertEqual(self.pick("linux"), "Game-Linux.zip")
        self.assertEqual(self.pick("macos"), "Game-Mac.zip")

    def test_arm_only_on_arm(self):
        self.assertEqual(self.pick("windows", "arm64"), "Game-Windows-arm64.zip")
        self.assertEqual(self.pick("windows", "x64"), "Game-Windows.zip")

    def test_nothing_for_this_system(self):
        self.assertIsNone(rc.pick_asset([asset("Game-Windows.zip")], None, "linux", "x64"))
        self.assertIsNone(rc.pick_asset([asset("Game-source.zip"), asset("a.sha256")], None, "windows", "x64"))

    def test_catalog_regex_wins(self):
        r = recomp(asset={"windows": r"special"})
        self.assertEqual(rc.pick_asset([asset("Game-Windows.zip"), asset("special-build.zip")], r, "windows", "x64")["name"], "special-build.zip")
        self.assertIsNone(rc.pick_asset([asset("Game-Windows.zip")], r, "windows", "x64"))

    def test_stable_release_preferred_over_newer_prerelease(self):
        mk = lambda tag, pre, names: rc.Release(tag, tag, "", "", pre, "", tuple(asset(n) for n in names))  # noqa: E731
        rels = [mk("nightly", True, ["Game-Windows.zip"]), mk("v1", False, ["Game-Windows.zip"]), mk("v0", False, [])]
        rel, a = rc.choose_release(rels, recomp(), "windows", "x64")
        self.assertEqual(rel.tag, "v1")
        rel, _a = rc.choose_release([mk("nightly", True, ["Game-Windows.zip"])], recomp(), "windows", "x64")
        self.assertEqual(rel.tag, "nightly")
        self.assertIsNone(rc.choose_release([mk("v2", False, ["Game-Linux.zip"])], recomp(), "windows", "x64"))

    def test_versions(self):
        self.assertTrue(rc.is_newer("v1.2.0", "v1.10.0"))
        self.assertFalse(rc.is_newer("v2.0.3", "v2.0.3"))
        self.assertFalse(rc.is_newer("v2.0.3", "v2.0.2"))
        self.assertTrue(rc.is_newer("nightly-a", "nightly-b"))


def make_zip(files: dict[str, bytes], top: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(f"{top}{name}", data)
    return buf.getvalue()


class InstallTests(Isolated):
    def run_install(self, payload: bytes, rcp: rc.Recomp, digest: str = "", tag: str = "v1", plat: str = "windows"):
        store = rc.Store(self.tmp / "state.json")
        a = asset("Game-Windows.zip", len(payload), digest)
        rel = rc.Release(tag, tag, "", "", False, "", (a,))

        class Resp(io.BytesIO):
            headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        seen = []
        with mock.patch.object(rc.urllib.request, "urlopen", lambda *a, **k: Resp(payload)), \
                mock.patch.object(rc, "platform_key", lambda: plat):
            inst = rc.Installer(store, lambda *a: seen.append(a)).install(rcp, rel, a)
        return store, inst, seen

    def test_install_peels_top_folder_finds_exe_and_records_it(self):
        payload = make_zip({"Game.exe": b"MZ" + b"0" * 50, "unins000.exe": b"MZ", "data/x.bin": b"1"}, top="Game-1.0/")
        store, inst, seen = self.run_install(payload, recomp())
        self.assertEqual(inst.exe, "Game.exe")
        self.assertTrue(inst.exe_path().is_file())
        self.assertEqual(store.installed("g").version, "v1")
        self.assertTrue(seen and seen[-1][0] == "Installed.")
        self.assertEqual(rc.Store(self.tmp / "state.json").installed("g").exe, "Game.exe")  # survives a restart

    def test_update_keeps_files_the_game_made(self):
        _s, inst, _ = self.run_install(make_zip({"Game.exe": b"MZ-v1"}), recomp())
        (Path(inst.folder) / "saves").mkdir()
        (Path(inst.folder) / "saves" / "slot1.sav").write_bytes(b"progress")
        _s, inst2, _ = self.run_install(make_zip({"Game.exe": b"MZ-v2"}), recomp(), tag="v2")
        self.assertEqual(inst2.folder, inst.folder)
        self.assertEqual(inst2.exe_path().read_bytes(), b"MZ-v2")
        self.assertEqual((Path(inst.folder) / "saves" / "slot1.sav").read_bytes(), b"progress")

    def test_checksum_mismatch_is_refused_and_leaves_nothing(self):
        payload = make_zip({"Game.exe": b"MZ"})
        with self.assertRaises(rc.RecompError):
            self.run_install(payload, recomp(), digest="sha256:" + "0" * 64)
        self.assertIsNone(rc.Store(self.tmp / "state.json").installed("g"))
        good = "sha256:" + hashlib.sha256(payload).hexdigest()
        self.run_install(payload, recomp(), digest=good)

    def test_zip_with_path_traversal_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../evil.exe", b"x")
        with self.assertRaises(rc.RecompError):
            self.run_install(buf.getvalue(), recomp())
        self.assertFalse((self.tmp / "recomps" / "games" / "evil.exe").exists())

    def test_nothing_to_run_is_a_clear_error(self):
        with self.assertRaises(rc.RecompError):
            self.run_install(make_zip({"readme.txt": b"hi"}), recomp())

    def test_exe_regex_and_name_preference(self):
        d = self.tmp / "pkg"
        (d / "sub").mkdir(parents=True)
        for n in ("sub/Other.exe", "GamePort.exe", "vc_redist.x64.exe"):
            (d / n).write_bytes(b"MZ")
        self.assertEqual(rc.find_executable(d, recomp(), "windows").name, "GamePort.exe")
        self.assertEqual(rc.find_executable(d, recomp(exe=r"sub/Other\.exe"), "windows").name, "Other.exe")

    def test_uninstall_removes_folder_and_record(self):
        store, inst, _ = self.run_install(make_zip({"Game.exe": b"MZ"}), recomp())
        rc.uninstall(store, recomp())
        self.assertFalse(Path(inst.folder).exists())
        self.assertIsNone(store.installed("g"))

    def test_a_default_install_is_sized_with_everything_beside_it_and_counted_once(self):
        store, inst, _ = self.run_install(make_zip({"Game.exe": b"MZ", "data/a.bin": b"x" * 100}), recomp())
        app = sum(p.stat().st_size for p in Path(inst.folder).rglob("*") if p.is_file())
        self.assertGreaterEqual(app, 102)
        home = rc.root() / "games" / "g"
        self.assertIn(home, Path(inst.folder).parents)  # the install sits inside the project's own folder
        self.assertEqual(rc.install_size(store, "g"), app)  # counted once, not once for each of the two folders
        (home / "settings.cfg").write_bytes(b"z" * 7)  # something the game keeps beside the install: uninstalling deletes it too
        self.assertEqual(rc.install_size(store, "g"), app + 7)
        self.assertIsNone(rc.install_size(store, "not-installed"))
        rc.uninstall(store, recomp())
        self.assertFalse(home.exists())
        self.assertIsNone(rc.install_size(store, "g"))

    def test_an_install_in_the_recomps_folder_is_sized_with_the_projects_data_folder(self):
        store = rc.Store(self.tmp / "state.json")
        lib = self.tmp / "lib"
        (lib / "Game").mkdir(parents=True)
        (lib / "Game" / "Game.exe").write_bytes(b"x" * 100)
        rc.set_recomps_root(store, lib)
        store.set_installed(rc.Installed("h", "v1", str(lib / "Game"), "Game.exe"))
        saves = rc.root() / "games" / "h"
        saves.mkdir(parents=True)
        (saves / "save.dat").write_bytes(b"y" * 50)
        self.assertEqual(rc.install_size(store, "h"), 150)  # the folder and the data folder, which are two places here
        rc.uninstall(store, recomp(id="h"))
        self.assertFalse((lib / "Game").exists())
        self.assertFalse(saves.exists())  # what the size counted is what the uninstall deletes
        self.assertTrue(lib.exists())  # the Recomps folder itself stays

    def test_a_linked_copy_or_one_outside_our_folders_has_no_size_and_is_never_deleted(self):
        store, inst, _ = self.run_install(make_zip({"Game.exe": b"MZ"}), recomp())
        store.set_installed(rc.Installed("g", "v1", inst.folder, inst.exe, linked="folder"))
        self.assertIsNone(rc.install_size(store, "g"))  # the person's own: forgotten, not deleted
        rc.uninstall(store, recomp())
        self.assertTrue(Path(inst.folder).exists())
        self.assertIsNone(store.installed("g"))
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "Other.exe").write_bytes(b"MZ")
        store.set_installed(rc.Installed("o", "v1", str(elsewhere), "Other.exe"))  # not linked, but not in a folder Distill installs into
        self.assertIsNone(rc.deletable_folder(store, store.installed("o")))
        self.assertIsNone(rc.install_size(store, "o"))
        rc.uninstall(store, recomp(id="o"))
        self.assertTrue(elsewhere.exists())
        self.assertIsNone(store.installed("o"))

    def test_the_folder_distill_installs_into_is_never_itself_deleted(self):
        store = rc.Store(self.tmp / "state.json")
        store.set_installed(rc.Installed("g", "v1", str(rc.root()), "Game.exe"))
        self.assertIsNone(rc.deletable_folder(store, store.installed("g")))
        self.assertIsNone(rc.deletable_folder(store, None))


class BookmarkTests(Isolated):
    def store(self) -> rc.Store:
        return rc.Store(self.tmp / "state.json")

    def test_bookmarks_round_trip_and_survive_a_reload(self):
        store = self.store()
        self.assertEqual(store.bookmarks(), {})
        store.set_bookmarked("a", True, "v1")
        store.set_bookmarked("b", True)
        self.assertEqual(self.store().bookmarks(), {"a": "v1", "b": ""})
        store.set_bookmarked("a", True, "v9")  # bookmarking again changes nothing
        self.assertEqual(store.bookmarks()["a"], "v1")
        store.set_bookmarked("a", False)
        self.assertFalse(store.is_bookmarked("a"))
        self.assertTrue(store.is_bookmarked("b"))
        store.set_bookmarked("zzz", False)  # removing a bookmark that was never made is harmless

    def test_a_damaged_bookmark_list_is_ignored_and_mended_by_the_next_bookmark(self):
        store = self.store()
        store.put("bookmarks", ["x"])
        self.assertEqual(store.bookmarks(), {})
        store.mark_seen("x", "v1")  # (must not raise)
        store.set_bookmarked("a", True)
        self.assertEqual(store.bookmarks(), {"a": ""})

    def test_news_is_a_release_newer_than_the_one_last_seen(self):
        self.assertTrue(rc.bookmark_news("v1.0", "v1.1"))
        self.assertFalse(rc.bookmark_news("v1.1", "v1.1"))
        self.assertFalse(rc.bookmark_news("v1.1", "v1.0"))
        self.assertFalse(rc.bookmark_news(None, "v2"))  # not bookmarked
        self.assertFalse(rc.bookmark_news("", "v2"))  # bookmarked before any release was known: nothing to compare with
        self.assertFalse(rc.bookmark_news("v1", ""))

    def test_the_first_release_seen_is_the_starting_point_not_news(self):
        store = self.store()
        store.set_bookmarked("a", True)
        rc.note_release(store, "a", "v1")
        self.assertEqual(store.bookmarks()["a"], "v1")
        rc.note_release(store, "a", "v2")  # only a project with nothing seen takes the first one
        self.assertEqual(store.bookmarks()["a"], "v1")
        self.assertTrue(rc.bookmark_news(store.bookmarks()["a"], "v2"))
        rc.note_release(store, "never-bookmarked", "v3")
        self.assertNotIn("never-bookmarked", store.bookmarks())

    def test_mark_seen_clears_the_news_and_only_touches_bookmarked_projects(self):
        store = self.store()
        store.set_bookmarked("a", True, "v1")
        store.mark_seen("a", "v2")
        self.assertFalse(rc.bookmark_news(store.bookmarks()["a"], "v2"))
        store.mark_seen("b", "v2")
        self.assertNotIn("b", store.bookmarks())
        self.assertEqual(self.store().bookmarks(), {"a": "v2"})  # and it was saved


BUDDY = json.loads((Path(__file__).parent / "fixtures" / "decomp_buddy_sample.json").read_text(encoding="utf-8"))  # real entries, trimmed


def buddy_entry(repo: str) -> dict:
    return next(g for g in BUDDY["games"] if g["repo"] == repo)


class DecompBuddyTests(Isolated):
    def parsed(self) -> dict[str, rc.Recomp]:
        return {r.repo: r for r in rc.parse_catalog(BUDDY, "Decomp Buddy")}

    def test_it_is_told_apart_from_the_other_lists_that_also_say_games(self):
        self.assertTrue(rc.is_decomp_buddy(BUDDY))
        self.assertFalse(rc.is_decomp_buddy(DECOMP))
        self.assertFalse(rc.is_decomp_buddy(QUIVER))
        self.assertFalse(rc.is_decomp_buddy(None))
        self.assertFalse(rc.is_decomp_buddy({"sources": {}, "games": [{"repo": "a/b"}]}))
        self.assertIn("HarbourMasters/2ship2harkinian", self.parsed())  # parse_catalog sends it to the right reader...
        self.assertEqual(len(rc.parse_catalog(DECOMP)), len(rc.parse_decomp_games(DECOMP)))  # ...and the other list still goes to its own

    def test_only_what_can_be_installed_and_run_here_is_listed(self):
        got = self.parsed()
        self.assertNotIn("zwaetschge/ACGC-Android-Port", got)  # an Android-only port
        self.assertNotIn("lemon32767/ccleste", got)  # archived
        self.assertNotIn("BlackAndBlue95/Strikers-WiiCompiled", got)  # no release: nothing to install
        for must in ("HarbourMasters/2ship2harkinian", "BanjoRecomp/BanjoRecomp", "danielgomesvieira2000/burnout3-pc", "bryanthaboi/gen1recomp"):
            self.assertIn(must, got)
        for r in got.values():
            self.assertTrue(set(r.platforms) <= {"windows", "linux", "macos"} and r.platforms)
            self.assertEqual(r.source, "Decomp Buddy")
        self.assertEqual(len({r.id for r in got.values()}), len(got))

    def test_a_projects_details_are_read(self):
        r = self.parsed()["HarbourMasters/2ship2harkinian"]
        self.assertEqual((r.name, r.system, r.latest, r.latest_at), ("2 Ship 2 Harkinian", "Nintendo 64", "5.0.1", "2026-08-25"))
        self.assertTrue(r.game.startswith("The Legend of Zelda: Majora"))
        self.assertGreater(r.stars, 1000)
        self.assertEqual(r.updated, buddy_entry("HarbourMasters/2ship2harkinian")["facts"]["pushedAt"][:10])  # the last commit, not the last release
        self.assertTrue(r.website.startswith("https://"))
        self.assertEqual(r.score, 0.0)  # the feed has no score: curation ranks it by stars

    def test_consoles_the_system_list_doesnt_know_are_named(self):
        got = self.parsed()
        self.assertEqual(got["ToolAssisted-run/Open4DBoxing"].system, "DOS")
        pc = rc.parse_decomp_buddy({"sources": {}, "games": [dict(buddy_entry("HarbourMasters/2ship2harkinian"), console="PC (Windows)")]})
        self.assertEqual(pc[0].system, "PC")
        other = rc.parse_decomp_buddy({"sources": {}, "games": [dict(buddy_entry("HarbourMasters/2ship2harkinian"), console="Others")]})
        self.assertEqual(other[0].system, rc.UNKNOWN_SYSTEM)
        odd = rc.parse_decomp_buddy({"sources": {}, "games": [dict(buddy_entry("HarbourMasters/2ship2harkinian"), console="Amiga")]})
        self.assertEqual(odd[0].system, "Amiga")  # not in systems.py: the feed's own name is kept

    def test_a_repository_with_several_games_is_one_project_that_says_so(self):
        games = [g for g in BUDDY["games"] if g["repo"] == "bryanthaboi/gen1recomp"]
        self.assertGreater(len(games), 1)
        listed = [r for r in rc.parse_catalog(BUDDY) if r.repo == "bryanthaboi/gen1recomp"]
        self.assertEqual(len(listed), 1)
        self.assertIn("Also plays:", listed[0].description)
        self.assertIn(games[1]["title"].split(" and ")[0], listed[0].description)
        self.assertEqual(listed[0].platforms, ("windows", "linux", "macos"))  # (its Android, iOS and Switch builds aren't ours to run)

    def test_what_a_project_says_about_ai_is_kept_in_its_own_words(self):
        got = self.parsed()
        self.assertEqual(got["danielgomesvieira2000/burnout3-pc"].ai, "generated")
        self.assertIn("Claude", got["danielgomesvieira2000/burnout3-pc"].ai_note)
        self.assertEqual(got["BanjoRecomp/BanjoRecomp"].ai, "none")
        self.assertIn("generative AI", got["BanjoRecomp/BanjoRecomp"].ai_note)
        self.assertEqual(got["HarbourMasters/2ship2harkinian"].ai, "")  # silence is not a claim
        self.assertEqual(got["HarbourMasters/2ship2harkinian"].ai_note, "")
        self.assertEqual(set(rc.AI_MADE), {"assisted", "generated"})  # "hide AI-made" never hides a project that says it uses none
        long = dict(buddy_entry("HarbourMasters/2ship2harkinian"), facts={"aiUse": "assisted", "aiQuote": "word  \n" * 200})
        note = rc.parse_decomp_buddy({"sources": {}, "games": [long]})[0].ai_note
        self.assertLessEqual(len(note), rc.AI_NOTE_MAX)
        self.assertTrue(note.endswith("..."))
        self.assertNotIn("\n", note)
        junk = dict(buddy_entry("HarbourMasters/2ship2harkinian"), facts={"aiUse": "something new", "aiQuote": "x"})
        self.assertEqual(rc.parse_decomp_buddy({"sources": {}, "games": [junk]})[0].ai, "")  # an unknown label is ignored, not shown

    def test_only_a_stable_release_is_offered_as_the_latest(self):
        got = self.parsed()
        self.assertEqual(got["danielgomesvieira2000/burnout3-pc"].latest, "")  # a pre-release: not what Distill would install
        self.assertEqual(got["BanjoRecomp/BanjoRecomp"].latest, "v1.0.2")

    def test_version_hints_are_strict(self):
        yes = [("v1.0.0", "v1.0.1"), ("1.2", "1.3.0"), ("windows-v1.9.8.6", "v1.9.9"), ("v1.2", "v1.10"), ("2.0", "10.0")]
        no = [("v1.0.0", "v1.0.0"), ("1.2", "1.2.0"), ("v5.0.1", "v5.0.1-android.3"), ("v1.1.1", "rolling-pre-release"), ("rolling-pre-release", "v1.0"),
              ("v1.10", "v1.9"), ("nightly-2026-10-01", "nightly-2026-10-25"), ("", "v1"), ("v1", "")]
        for a, b in yes:
            self.assertTrue(rc.newer_by_number(a, b), (a, b))
        for a, b in no:
            self.assertFalse(rc.newer_by_number(a, b), (a, b))
        self.assertEqual(rc.release_core("v5.0.1-android.3"), (5, 0, 1))
        self.assertEqual(rc.release_core("rolling-pre-release"), ())

    def test_the_hint_drives_update_and_news_but_never_a_mere_difference(self):
        inst = rc.Installed("g", "v1.0.0", "/x", "x.exe")
        self.assertTrue(rc.update_hinted(inst, recomp(latest="v1.1.0")))
        self.assertFalse(rc.update_hinted(inst, recomp(latest="v1.0.0")))
        self.assertFalse(rc.update_hinted(inst, recomp(latest="rolling-pre-release")))
        self.assertFalse(rc.update_hinted(inst, recomp(latest="")))
        self.assertFalse(rc.update_hinted(None, recomp(latest="v9")))
        self.assertFalse(rc.update_hinted(rc.Installed("g", "", "/x", "x.exe"), recomp(latest="v9")))  # a version nobody knows: nothing to compare
        self.assertTrue(rc.news_hinted("v1.0.0", recomp(latest="v1.2.0")))
        self.assertFalse(rc.news_hinted("v1.2.0", recomp(latest="v1.2.0")))
        self.assertFalse(rc.news_hinted(None, recomp(latest="v9")))  # not bookmarked
        self.assertFalse(rc.news_hinted("", recomp(latest="v9")))  # bookmarked before anything was known

    def test_what_it_knows_is_laid_over_projects_from_any_list(self):
        facts = rc.buddy_facts(BUDDY)
        self.assertEqual(facts["|banjorecomp/banjorecomp"]["ai"], "none")  # (keyed by host and lower-case repo: a GitHub project has no host)
        self.assertIn("https://git.magicbean.dev|magicbeandev/longshot", facts)
        mine = [recomp(id="a", repo="BanjoRecomp/BanjoRecomp"), recomp(id="b", repo="o/unknown"),
                recomp(id="c", repo="harbourmasters/2SHIP2HARKINIAN", latest="9.9", ai="assisted", ai_note="theirs")]
        a, b, c = rc.apply_buddy_facts(mine, facts)
        self.assertEqual((a.ai, a.latest), ("none", "v1.0.2"))
        self.assertEqual(b, mine[1])  # nothing known: untouched
        self.assertEqual((c.latest, c.ai, c.ai_note), ("9.9", "assisted", "theirs"))  # what a list already says is kept
        self.assertEqual(rc.buddy_facts(DECOMP), {})
        self.assertEqual(rc.buddy_facts(None), {})

    def test_the_catalog_gets_its_ai_and_release_information_without_listing_its_projects(self):
        data = json.loads(json.dumps(BUDDY))
        for g in data["games"]:
            if g["repo"] == "HarbourMasters/2ship2harkinian":
                g["facts"]["aiUse"], g["facts"]["aiQuote"] = "assisted", "Some of it was written with an assistant."
        feeds = {rc.DECOMP_GAMES_URL: DECOMP, rc.DECOMP_BUDDY_URL: data}
        with mock.patch.object(rc, "_get", lambda url, *a, **k: json.dumps(feeds[url]).encode()):
            cat = {r.id: r for r in rc.build_catalog([], curation="all")}
        two = cat["2ship2harkinian"]  # a bundled project the feed knows by its repository
        self.assertEqual((two.ai, two.latest, two.source), ("assisted", "5.0.1", ""))
        self.assertIn("assistant", two.ai_note)
        self.assertNotIn("danielgomesvieira2000-burnout3-pc", cat)  # its GitHub projects are not listed unless asked
        self.assertTrue(all(r.host for r in cat.values() if r.source == rc.DECOMP_BUDDY_LABEL))  # (what it does list are the ones on other sites)

    def test_its_own_figures_win_over_the_built_in_lists_but_not_over_a_checked_entry(self):
        data = json.loads(json.dumps(BUDDY))
        for g in data["games"]:
            if g["repo"] == "BanjoRecomp/BanjoRecomp":
                g["platforms"] = ["Windows"]
        facts = rc.buddy_facts(data)
        copied = recomp(id="a", repo="BanjoRecomp/BanjoRecomp", source=rc.DECOMP_GAMES_LABEL, stars=5, updated="2020-01-01")
        checked = recomp(id="b", repo="BanjoRecomp/BanjoRecomp", source="", stars=5, updated="2020-01-01")
        a, b = rc.apply_buddy_facts([copied, checked], facts)
        self.assertEqual((a.stars, a.platforms), (buddy_entry("BanjoRecomp/BanjoRecomp")["stars"], ("windows",)))  # what it measured replaces the copy
        self.assertRegex(a.updated, r"^2026-")
        self.assertEqual((b.stars, b.updated, b.platforms), (5, "2020-01-01", checked.platforms))  # a checked entry's own figures stay
        self.assertEqual(a.ai, b.ai)  # (and both get what only it knows)

    def test_a_project_it_describes_fills_a_blank_description_and_never_replaces_one(self):
        facts = rc.buddy_facts(BUDDY)
        blank, written = rc.apply_buddy_facts([recomp(id="a", repo="BanjoRecomp/BanjoRecomp", description=""),
                                               recomp(id="b", repo="BanjoRecomp/BanjoRecomp", description="Mine.")], facts)
        self.assertEqual(blank.description, facts["|banjorecomp/banjorecomp"]["description"])
        self.assertEqual(written.description, "Mine.")

    def test_among_rivals_for_a_game_the_one_it_knows_comes_first(self):
        known, unknown = recomp(listed="2026-01-01", score=1.0, stars=1), recomp(score=4.8, stars=2000)
        self.assertGreater(rc._rank(known), rc._rank(unknown))
        self.assertFalse(rc.known_to_buddy(unknown))
        self.assertGreater(rc._rank(recomp(listed="2026-01-01", score=4.0)), rc._rank(recomp(listed="2026-01-01", score=3.0)))  # (then by the list's own score)

    def test_the_catalog_lists_the_built_in_projects_with_its_figures(self):
        bundled = {rc.repo_key(r) for r in rc.load_catalog([rc.bundled_catalog()])}
        known = {f"|{g['repo']}".lower() for g in BUDDY["games"]}
        mine = next(r for r in rc.parse_decomp_games(DECOMP) if rc.repo_key(r) not in bundled and rc.repo_key(r) not in known)
        data = json.loads(json.dumps(BUDDY))
        g = dict(data["games"][0], repo=mine.repo, host="github", stars=mine.stars + 777, platforms=["Windows"], project="x",
                 facts={**data["games"][0]["facts"], "pushedAt": "2026-10-01T00:00:00Z", "archived": False, "takedown": False})
        data["games"].append(g)
        feeds = {rc.DECOMP_GAMES_URL: DECOMP, rc.DECOMP_BUDDY_URL: data}
        with mock.patch.object(rc, "_get", lambda url, *a, **k: json.dumps(feeds[url]).encode()):
            cat = {r.repo: r for r in rc.build_catalog([], curation="all")}
        got = cat[mine.repo]
        self.assertEqual((got.source, got.stars, got.platforms, got.updated), (rc.DECOMP_GAMES_LABEL, mine.stars + 777, ("windows",), "2026-10-01"))

    def test_its_own_projects_are_listed_when_asked_and_after_the_other_lists(self):
        feeds = {rc.DECOMP_GAMES_URL: DECOMP, rc.DECOMP_BUDDY_URL: BUDDY}
        with mock.patch.object(rc, "_get", lambda url, *a, **k: json.dumps(feeds[url]).encode()):
            cat = {r.repo: r for r in rc.build_catalog([], curation="all", buddy_list=True)}
        self.assertEqual(cat["danielgomesvieira2000/burnout3-pc"].source, "Decomp Buddy")
        self.assertEqual(cat["danielgomesvieira2000/burnout3-pc"].ai, "generated")
        self.assertEqual(cat["HarbourMasters/2ship2harkinian"].source, "")  # already bundled: listed once, by the checked entry
        self.assertEqual(len([r for r in cat.values() if r.repo.lower() == "harbourmasters/2ship2harkinian"]), 1)

    def test_nothing_is_fetched_when_the_built_in_lists_are_off_or_it_cannot_be_reached(self):
        with mock.patch.object(rc, "_get", side_effect=AssertionError("no network")), mock.patch.object(rc, "fetch_source", return_value=[]):
            rc.build_catalog(builtin=False)
        def down(url, *a, **k):
            if url == rc.DECOMP_BUDDY_URL:
                raise OSError("offline")
            return json.dumps(DECOMP).encode()
        with mock.patch.object(rc, "_get", down):
            cat = rc.build_catalog([], curation="all", buddy_list=True)  # unreachable: the catalog is simply without it
        self.assertTrue(cat)
        self.assertTrue(all(r.source != rc.DECOMP_BUDDY_LABEL and not r.ai for r in cat))

    def test_it_can_also_be_a_source_the_person_adds(self):
        path = self.tmp / "buddy.json"
        path.write_text(json.dumps(BUDDY), encoding="utf-8")
        got = rc.fetch_source(str(path))
        self.assertTrue(got)
        self.assertTrue(all(r.source == "Decomp Buddy" for r in got))

    def test_the_standing_choices_are_remembered(self):
        s = rc.Store(self.tmp / "s.json")
        self.assertFalse(s.buddy_list())
        self.assertFalse(s.hide_ai())
        s.set_buddy_list(True)
        s.set_hide_ai(True)
        again = rc.Store(self.tmp / "s.json")
        self.assertTrue(again.buddy_list())
        self.assertTrue(again.hide_ai())
        again.set_hide_ai(False)
        self.assertFalse(rc.Store(self.tmp / "s.json").hide_ai())


def gitea_release(tag: str, files: list[tuple[str, int]], pre: bool = False, draft: bool = False) -> dict:
    """A release as Forgejo and Gitea answer /api/v1/repos/{owner}/{repo}/releases (the shape documented for that API)."""
    return {"id": 1, "tag_name": tag, "name": tag, "body": f"Notes for {tag}", "draft": draft, "prerelease": pre, "published_at": "2026-11-22T02:52:37Z",
            "html_url": f"https://git.magicbean.dev/MagicBeanDev/Longshot/releases/tag/{tag}",
            "assets": [{"id": n, "name": name, "size": size, "browser_download_url": f"https://git.magicbean.dev/attachments/uuid-{n}"}
                       for n, (name, size) in enumerate(files)]}


class FakeResponse(io.BytesIO):
    headers: dict = {}


class ForgeTests(Isolated):
    def store(self) -> rc.Store:
        s = rc.Store(self.tmp / "forge.json")
        s.put("github_token", "SECRET-TOKEN")
        return s

    def serve(self, payload, seen: list):
        def fake(req, timeout=None):
            seen.append(req)
            return FakeResponse(json.dumps(payload).encode())
        return mock.patch.object(rc.urllib.request, "urlopen", fake)

    def test_only_plain_public_https_sites_are_ever_contacted(self):
        ok = {"https://git.magicbean.dev/a/b": "https://git.magicbean.dev", "https://GitLab.com/a/b": "https://gitlab.com",
              "https://git.x.dev:443/a": "https://git.x.dev"}
        for url, base in ok.items():
            self.assertEqual(rc.forge_base(url), base, url)
        for bad in ("http://git.magicbean.dev/a/b", "https://127.0.0.1/a", "https://10.0.0.2/a", "https://192.168.1.5/x", "https://[::1]/a",
                    "https://localhost/x", "https://nas.local/x", "https://box.internal/x", "https://user:pw@git.x.dev/a", "https://git.x.dev:8443/a",
                    "https://intranet/a", "https://exämple.com/x", "ftp://git.x.dev/a", "git.x.dev/a", "", None):
            self.assertEqual(rc.forge_base(bad), "", bad)

    def test_how_a_project_is_named_and_linked_depends_on_where_it_lives(self):
        gh = recomp(repo="owner/name")
        self.assertEqual(rc.source_name(gh), "GitHub")
        self.assertEqual(rc.repo_links(gh), [("GitHub", "https://github.com/owner/name"), ("All releases", "https://github.com/owner/name/releases"),
                                            ("Report an issue", "https://github.com/owner/name/issues")])
        forge = recomp(repo="MagicBeanDev/Longshot", host="https://git.magicbean.dev")
        self.assertEqual((rc.source_name(forge), rc.forge_kind(forge.host)), ("git.magicbean.dev", "gitea"))
        self.assertEqual(rc.repo_links(forge)[1], ("All releases", "https://git.magicbean.dev/MagicBeanDev/Longshot/releases"))
        lab = recomp(repo="sonicdcer/Starfox64Recomp", host="https://gitlab.com")
        self.assertEqual((rc.source_name(lab), rc.forge_kind(lab.host)), ("GitLab", "gitlab"))
        self.assertEqual(rc.repo_links(lab)[1][1], "https://gitlab.com/sonicdcer/Starfox64Recomp/-/releases")
        self.assertEqual(rc.repo_links(lab)[2][1], "https://gitlab.com/sonicdcer/Starfox64Recomp/-/issues")

    def test_a_forgejo_projects_releases_are_read_and_never_sent_a_login(self):
        store, seen = self.store(), []
        payload = [gitea_release("v3.1.1", [("Longshot-v3.1.1-x86_64.AppImage", 102304248)]),
                   gitea_release("nightly-9", [("Longshot-win.zip", 5)], pre=True),
                   gitea_release("draft-1", [("x.zip", 1)], draft=True)]
        with self.serve(payload, seen):
            got = rc.forge_releases("https://git.magicbean.dev", "MagicBeanDev/Longshot", store)
        self.assertEqual([r.tag for r in got], ["v3.1.1", "nightly-9"])  # (the draft is left out)
        self.assertTrue(got[1].prerelease and not got[0].prerelease)
        self.assertEqual(got[0].assets[0]["name"], "Longshot-v3.1.1-x86_64.AppImage")
        self.assertEqual(got[0].assets[0]["size"], 102304248)
        self.assertEqual(got[0].assets[0]["url"], "https://git.magicbean.dev/attachments/uuid-0")
        self.assertEqual(seen[0].full_url, "https://git.magicbean.dev/api/v1/repos/MagicBeanDev/Longshot/releases?limit=15")
        self.assertFalse({k.lower() for k in seen[0].headers} & {"authorization", "private-token"})  # the GitHub key stays at GitHub
        picked = rc.pick_asset(got[0].assets, None, "linux", "x86_64")
        self.assertEqual(picked["name"], "Longshot-v3.1.1-x86_64.AppImage")

    def test_a_release_file_at_an_unsafe_address_is_not_offered(self):
        payload = [gitea_release("v1", [("good.zip", 1)])]
        payload[0]["assets"] += [{"name": "a.zip", "size": 1, "browser_download_url": "http://git.magicbean.dev/attachments/a"},
                                 {"name": "b.zip", "size": 1, "browser_download_url": "https://192.168.0.9/b.zip"},
                                 {"name": "c.zip", "size": 1, "browser_download_url": ""}]
        with self.serve(payload, []):
            got = rc.forge_releases("https://git.magicbean.dev", "MagicBeanDev/Longshot", self.store())
        self.assertEqual([a["name"] for a in got[0].assets], ["good.zip"])

    def test_forge_releases_are_cached_and_survive_the_site_being_down(self):
        store, seen = self.store(), []
        with self.serve([gitea_release("v1", [("a.zip", 1)])], seen):
            rc.forge_releases("https://git.magicbean.dev", "O/R", store)
            rc.forge_releases("https://git.magicbean.dev", "O/R", store)
        self.assertEqual(len(seen), 1)  # the second came from the cache
        def down(req, timeout=None):
            raise urllib.error.URLError("offline")
        with mock.patch.object(rc.urllib.request, "urlopen", down):
            self.assertEqual(rc.forge_releases("https://git.magicbean.dev", "O/R", store, force=True)[0].tag, "v1")  # the last listing, not an error
            with self.assertRaises(rc.RecompError) as cm:
                rc.forge_releases("https://git.magicbean.dev", "O/other", store)
        self.assertIn("git.magicbean.dev", str(cm.exception))

    def test_a_missing_or_refused_listing_says_so_in_words(self):
        def refuse(code):
            def fake(req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
            return mock.patch.object(rc.urllib.request, "urlopen", fake)
        for code, words in ((404, "no public releases on git.magicbean.dev"), (429, "rate-limiting"), (500, "answered 500")):
            with refuse(code), self.assertRaises(rc.RecompError) as cm:
                rc.forge_releases("https://git.magicbean.dev", "O/R", self.store())
            self.assertIn(words, str(cm.exception))
        with self.assertRaises(rc.RecompError):
            rc.forge_releases("http://git.magicbean.dev", "O/R", self.store())  # not https: never contacted

    def test_a_gitlab_projects_releases_are_read_from_its_own_api(self):
        payload = [{"tag_name": "v1.0.3", "name": "v1.0.3", "description": "Fixes", "released_at": "2026-08-11T10:00:00Z", "upcoming_release": False,
                    "_links": {"self": "https://gitlab.com/sonicdcer/Starfox64Recomp/-/releases/v1.0.3"},
                    "assets": {"links": [
                        {"name": "Windows build", "direct_asset_url": "https://gitlab.com/sonicdcer/Starfox64Recomp/-/releases/v1.0.3/downloads/Starfox64Recomp-windows.zip"},
                        {"name": "Linux.AppImage", "url": "https://gitlab.com/sonicdcer/Starfox64Recomp/-/package_files/7/download"},
                        {"name": "elsewhere.zip", "url": "http://example.org/elsewhere.zip"}],
                        "sources": [{"format": "zip", "url": "https://gitlab.com/x/-/archive/v1.0.3/x-v1.0.3.zip"}]}},
                   {"tag_name": "v1.1.0-rc1", "name": "rc", "description": "", "released_at": "2026-09-01T00:00:00Z", "upcoming_release": True,
                    "assets": {"links": []}}]
        seen = []
        with self.serve(payload, seen):
            got = rc.forge_releases("https://gitlab.com", "sonicdcer/Starfox64Recomp", self.store())
        self.assertEqual(seen[0].full_url, "https://gitlab.com/api/v4/projects/sonicdcer%2FStarfox64Recomp/releases?per_page=15")
        self.assertEqual([r.tag for r in got], ["v1.0.3", "v1.1.0-rc1"])
        self.assertTrue(got[1].prerelease)
        self.assertEqual(got[0].published, "2026-08-11")
        self.assertEqual(got[0].url, "https://gitlab.com/sonicdcer/Starfox64Recomp/-/releases/v1.0.3")
        self.assertEqual([a["name"] for a in got[0].assets], ["Starfox64Recomp-windows.zip", "Linux.AppImage"])  # a name with no extension is read from the address
        self.assertEqual(rc.pick_asset(got[0].assets, None, "windows", "x86_64")["name"], "Starfox64Recomp-windows.zip")

    def test_releases_come_from_wherever_the_project_lives(self):
        with mock.patch.object(rc, "releases", return_value=["gh"]) as gh, mock.patch.object(rc, "forge_releases", return_value=["forge"]) as fg:
            self.assertEqual(rc.releases_for(recomp(repo="o/n")), ["gh"])
            self.assertEqual(rc.releases_for(recomp(repo="o/n", host="https://git.magicbean.dev")), ["forge"])
        gh.assert_called_once()
        fg.assert_called_once()
        self.assertEqual(fg.call_args.args[:2], ("https://git.magicbean.dev", "o/n"))

    def test_a_project_elsewhere_is_never_looked_up_on_github(self):
        with mock.patch.object(rc, "_get", side_effect=AssertionError("GitHub was asked")):
            self.assertEqual(rc.project_about("MagicBeanDev/Longshot", None, True, "its own words", host="https://git.magicbean.dev"), "its own words")

    def test_the_same_name_on_two_sites_is_two_projects(self):
        gh = recomp(id="a", repo="Owner/Name", game="Game", system="PC", stars=500, updated="2026-11-01")
        forge = recomp(id="b", repo="owner/name", game="Other", system="PC", stars=0, updated="2026-11-01", host="https://git.x.dev")
        self.assertNotEqual(rc.repo_key(gh), rc.repo_key(forge))
        self.assertEqual(rc.repo_key(gh), rc.repo_key(recomp(repo="owner/NAME")))  # (case never tells projects apart)

    def test_a_site_that_gives_no_star_count_is_not_judged_unpopular(self):
        clock = time.mktime(time.strptime("2026-11-23", "%Y-%m-%d"))
        fresh = recomp(id="f", host="https://git.x.dev", stars=0, updated="2026-11-17")
        old = recomp(id="o", host="https://git.x.dev", stars=0, updated="2024-01-01")
        github = recomp(id="g", stars=0, updated="2026-11-17")
        kept = {r.id for r in rc.curate([fresh, old, github], clock)}
        self.assertEqual(kept, {"f"})  # recent and unrated: kept. Old: not. A GitHub project with a real count of nothing: not.

    def test_projects_on_other_sites_are_listed_from_decomp_buddy_by_default(self):
        feeds = {rc.DECOMP_GAMES_URL: DECOMP, rc.DECOMP_BUDDY_URL: BUDDY}
        with mock.patch.object(rc, "_get", lambda url, *a, **k: json.dumps(feeds[url]).encode()):
            cat = {r.repo: r for r in rc.build_catalog([], curation="all")}
            both = {r.repo: r for r in rc.build_catalog([], curation="all", buddy_list=True, force=True)}
        longshot = cat["MagicBeanDev/Longshot"]
        self.assertEqual((longshot.host, longshot.source, longshot.name), ("https://git.magicbean.dev", "Decomp Buddy", "Longshot"))
        self.assertEqual(longshot.game, "The Legend of Zelda: Ocarina of Time Switch 2 Edition")  # ("(Longshot)" is the project, named beside it already)
        self.assertIn("Hookshot/Hookshot", cat)
        self.assertIn("ethan4love/psx-recomp-port", cat)
        self.assertNotIn("danielgomesvieira2000/burnout3-pc", cat)  # a GitHub project of its: only when asked
        self.assertIn("danielgomesvieira2000/burnout3-pc", both)

    def test_a_project_on_another_site_is_not_folded_under_a_github_one_for_the_same_game(self):
        today = time.strftime("%Y-%m-%d")
        gh = recomp(id="gh", name="Ports", repo="a/ports", game="Imaginary Racer", system="Nintendo 64", stars=900, updated=today)
        gh2 = recomp(id="gh2", name="Lesser", repo="b/lesser", game="Imaginary Racer", system="Nintendo 64", stars=40, updated=today)
        lab = recomp(id="lab", name="Recomp", repo="c/recomp", game="Imaginary Racer", system="Nintendo 64", updated=today, host="https://gitlab.com")
        mine = recomp(id="mine", name="Longshot", repo="m/longshot", game="Imaginary Quest", system="Switch 2", updated=today, host="https://git.magicbean.dev")
        rival = recomp(id="rival", name="Hookshot", repo="h/hookshot", game="Imaginary Quest", system="Switch 2", updated=today, host="https://git.notrexed.dev")
        with mock.patch.object(rc, "fetch_source", return_value=[gh, gh2, lab, mine, rival]):
            cat = {r.id: r for r in rc.build_catalog(["x"], builtin=False)}
        self.assertEqual({"gh", "gh2", "lab", "mine", "rival"} & set(cat), {"gh", "lab", "mine", "rival"})  # one of each site's: a different site is a different slot
        self.assertEqual([o[0] for o in cat["gh"].others], ["Lesser"])  # two on GitHub still fold, as they always did
        self.assertEqual(cat["lab"].others, ())

    def test_a_project_address_is_understood_wherever_it_lives(self):
        mb, gl = "https://git.magicbean.dev", "https://gitlab.com"
        cases = {
            "github.com/o/n": ("", "o/n"), "o/n": ("", "o/n"), "foo.bar/baz": ("", "foo.bar/baz"),  # (an owner with a dot is not a site)
            "https://www.github.com/o/n/releases/tag/v1": ("", "o/n"), "https://github.com/o/n.git": ("", "o/n"),
            "https://git.magicbean.dev/MagicBeanDev/Longshot": (mb, "MagicBeanDev/Longshot"),
            "https://git.magicbean.dev/MagicBeanDev/Longshot/releases/tag/v3.1.1": (mb, "MagicBeanDev/Longshot"),
            "https://git.magicbean.dev/MagicBeanDev/Longshot.git": (mb, "MagicBeanDev/Longshot"),
            "https://git.magicbean.dev/MagicBeanDev/Longshot/src/branch/main?x=1#top": (mb, "MagicBeanDev/Longshot"),
            "  git.magicbean.dev/MagicBeanDev/Longshot  ": (mb, "MagicBeanDev/Longshot"),  # (typed without the https://)
            "https://gitlab.com/sonicdcer/Starfox64Recomp/-/releases/v1.0.3": (gl, "sonicdcer/Starfox64Recomp"),
            "https://gitlab.com/group/sub/proj": (gl, "group/sub/proj"),  # (GitLab has sub-groups)
            "https://gitlab.com/group/sub/proj/-/issues": (gl, "group/sub/proj"),
            "https://gitlab.com/a/b/releases": (gl, "a/b"),
        }
        for text, want in cases.items():
            self.assertEqual(rc.parse_project(text), want, text)

    def test_a_project_address_that_cannot_be_used_says_why(self):
        for text, words in (("http://git.x.dev/o/n", "Only https"), ("ftp://git.x.dev/o/n", "Only https"), ("https://192.168.1.2/o/n", "public https"),
                            ("https://localhost/o/n", "public https"), ("https://git.x.dev/onlyowner", "owner/name"), ("https://git.x.dev/", "owner/name"),
                            ("", "GitHub"), ("not a project", "GitHub"), ("a b/c", "GitHub")):
            with self.assertRaises(rc.RecompError, msg=text) as cm:
                rc.parse_project(text)
            self.assertIn(words, str(cm.exception), text)

    def test_a_project_on_another_site_is_saved_with_its_site_and_read_back(self):
        entry = rc.custom_entry("https://git.magicbean.dev/MagicBeanDev/Longshot/releases", "Longshot", "Ocarina of Time Switch 2", "Nintendo Switch 2")
        self.assertEqual((entry["host"], entry["repo"]), ("https://git.magicbean.dev", "MagicBeanDev/Longshot"))
        self.assertEqual(entry["id"], "custom-git-magicbean-dev-magicbeandev-longshot")  # (the site is in the id: owner/name can exist on two sites)
        same = rc.custom_entry("MagicBeanDev/Longshot", "Longshot", "G", "S", host="https://git.magicbean.dev/")
        self.assertEqual((same["host"], same["repo"], same["id"]), (entry["host"], entry["repo"], entry["id"]))
        github = rc.custom_entry("github.com/MagicBeanDev/Longshot", "Longshot", "G", "S")
        self.assertNotIn("host", github)  # a GitHub project is saved exactly as before
        self.assertEqual(github["id"], "custom-magicbeandev-longshot")
        rc.save_user_entry(entry)
        back = {r.id: r for r in rc.load_catalog([rc.user_catalog()])}[entry["id"]]
        self.assertEqual((back.host, back.repo, rc.source_name(back)), ("https://git.magicbean.dev", "MagicBeanDev/Longshot", "git.magicbean.dev"))
        with self.assertRaises(rc.RecompError):
            rc.custom_entry("MagicBeanDev/Longshot", "Longshot", "G", "S", host="http://git.magicbean.dev")

    def test_a_hand_edited_entry_with_an_unsafe_site_is_skipped_not_read_as_github(self):
        good = rc.custom_entry("github.com/o/n", "Good", "G", "S")
        bad = dict(good, id="bad", name="Bad", host="http://127.0.0.1:8080")
        local = dict(good, id="local", name="Local", host="https://192.168.0.2")
        rc.user_catalog().write_text(json.dumps({"recomps": [good, bad, local]}), encoding="utf-8")
        self.assertEqual([r.id for r in rc.load_catalog([rc.user_catalog()])], [good["id"]])
        self.assertEqual([r.name for r in rc.parse_catalog({"recomps": [good, bad]})], ["Good"])

    def test_checking_a_project_on_another_site_asks_that_sites_own_api(self):
        seen = []
        def serve(req, timeout=None):
            seen.append(req.full_url)
            if "/api/v1/repos/MagicBeanDev/Longshot/releases" in req.full_url:
                body = [gitea_release("v3.1.1", [("Longshot-v3.1.1-x86_64.AppImage", 102304248)])]
            else:
                body = {"name": "Longshot", "description": "A native PC port of Ocarina of Time", "website": "https://switch2e.com/tools/longshot/",
                        "stars_count": 7, "archived": False, "updated_at": "2026-11-17T09:00:00Z", "topics": ["recompilation", "n64"]}
            return FakeResponse(json.dumps(body).encode())
        with mock.patch.object(rc.urllib.request, "urlopen", serve):
            rep = rc.inspect_repo("https://git.magicbean.dev/MagicBeanDev/Longshot", rc.Store(self.tmp / "s.json"))
        self.assertEqual(seen[0], "https://git.magicbean.dev/api/v1/repos/MagicBeanDev/Longshot")
        self.assertTrue(rep.ok, rep.error)
        self.assertEqual((rep.host, rep.repo, rep.name, rep.kind, rep.system), ("https://git.magicbean.dev", "MagicBeanDev/Longshot", "Longshot",
                                                                           "Static recompilation", "Nintendo 64"))
        self.assertEqual((rep.stars, rep.pushed, rep.release), (7, "2026-11-17", "v3.1.1"))
        self.assertEqual(rep.website, "https://switch2e.com/tools/longshot/")
        self.assertEqual(rep.downloads["linux"][0], "Longshot-v3.1.1-x86_64.AppImage")
        self.assertNotIn("windows", rep.downloads)  # (the only file is a Linux AppImage)
        self.assertFalse(any("github.com" in u for u in seen))

    def test_checking_a_gitlab_project_reads_gitlabs_fields(self):
        def serve(req, timeout=None):
            if req.full_url.endswith("/releases?per_page=15"):
                body = [{"tag_name": "v1.0.3", "name": "v1.0.3", "description": "", "released_at": "2026-08-11T10:00:00Z", "upcoming_release": False,
                         "assets": {"links": [{"name": "Windows", "direct_asset_url": "https://gitlab.com/x/-/releases/v1.0.3/downloads/Starfox64Recomp-windows.zip"}]}}]
            else:
                body = {"name": "Starfox64Recomp", "description": "Star Fox 64 static recompilation", "web_url": "https://gitlab.com/sonicdcer/Starfox64Recomp",
                        "star_count": 12, "archived": False, "last_activity_at": "2026-08-12T00:00:00Z", "topics": ["n64"]}
            return FakeResponse(json.dumps(body).encode())
        with mock.patch.object(rc.urllib.request, "urlopen", serve):
            rep = rc.inspect_repo("https://gitlab.com/sonicdcer/Starfox64Recomp", rc.Store(self.tmp / "s.json"))
        self.assertTrue(rep.ok, rep.error)
        self.assertEqual((rep.stars, rep.pushed, rep.website, rep.release), (12, "2026-08-12", "", "v1.0.3"))  # (the project's own page is not a homepage)
        self.assertIn("windows", rep.downloads)

    def test_checking_a_project_on_another_site_that_fails_says_so_in_words(self):
        def refuse(code):
            def fake(req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
            return mock.patch.object(rc.urllib.request, "urlopen", fake)
        for code, words in ((404, "doesn't exist on git.magicbean.dev"), (429, "rate-limiting"), (500, "answered 500")):
            with refuse(code):
                rep = rc.inspect_repo("https://git.magicbean.dev/o/n")
            self.assertIn(words, rep.error)
        def down(req, timeout=None):
            raise urllib.error.URLError("offline")
        with mock.patch.object(rc.urllib.request, "urlopen", down):
            self.assertEqual(rc.inspect_repo("https://git.magicbean.dev/o/n").error, "Couldn't reach git.magicbean.dev.")
        self.assertIn("public https", rc.inspect_repo("https://10.0.0.1/o/n").error)  # never even asked

    def test_a_list_cannot_point_distill_at_the_local_network(self):
        evil = dict(buddy_entry("HarbourMasters/2ship2harkinian"), host="evil", repo="a/b", repoUrl="https://192.168.0.5/a/b")
        plain = dict(evil, repoUrl="http://git.example.com/a/b")
        deep = dict(evil, repoUrl="https://git.example.com/a")  # (no project in the address)
        for entry in (evil, plain, deep):
            self.assertEqual(rc.parse_decomp_buddy({"sources": {}, "games": [entry]}), [], entry["repoUrl"])
        self.assertEqual(rc.buddy_facts({"sources": {}, "games": [evil]}), {})
        fine = dict(evil, repoUrl="https://git.example.com/a/b.git")
        got = rc.parse_decomp_buddy({"sources": {}, "games": [fine]})
        self.assertEqual((got[0].host, got[0].repo), ("https://git.example.com", "a/b"))


class BuddyDetailTests(Isolated):
    def by_repo(self) -> dict[str, rc.Recomp]:
        return {r.repo: r for r in rc.parse_catalog(BUDDY, "Decomp Buddy")}

    def test_how_far_along_and_the_steam_deck_are_read_with_the_projects_words(self):
        r = self.by_repo()["TeamGDB/Yakumo"]
        self.assertEqual((r.completeness, r.deck), ("playable", "verified"))
        self.assertTrue(r.completeness_note and r.deck_note)
        self.assertLessEqual(len(r.completeness_note), rc.NOTE_MAX)
        wip = self.by_repo()["crowded-street/3sx"]
        self.assertEqual((wip.completeness, wip.deck, wip.deck_note), ("wip", "", ""))  # no Deck word: no note either

    def test_what_a_project_offers_comes_in_a_fixed_order_with_its_own_words(self):
        r = self.by_repo()["HarbourMasters/2ship2harkinian"]
        self.assertEqual([k for k, _ in r.features], ["mods"])
        self.assertIn("mods folder", r.features[0][1])
        entry = dict(buddy_entry("HarbourMasters/2ship2harkinian"), facts={"features": {"mods": "m", "hd": "h", "fps60": "f", "widescreen": "w", "unknown": "x", "hdr": ""}})
        got = rc.parse_decomp_buddy({"sources": {}, "games": [entry]})[0]
        self.assertEqual([k for k, _ in got.features], ["fps60", "widescreen", "hd", "mods"])  # (not the feed's order, and nothing it doesn't name)

    def test_junk_in_the_feed_is_dropped_and_long_words_are_held(self):
        entry = dict(buddy_entry("HarbourMasters/2ship2harkinian"), downloads=True, trust={"uploadedBy": "stranger", "uploaders": ["a", 7, "b", "c", "d"], "license": "L" * 200},
                     scan="no", facts={"completeness": "done", "completenessQuote": "q", "steamDeck": "yes", "features": "none"})
        r = rc.parse_decomp_buddy({"sources": {}, "games": [entry]})[0]
        self.assertEqual((r.completeness, r.completeness_note, r.deck, r.features, r.uploaded_by, r.scanned_at, r.downloads), ("", "", "", (), "", "", 0))
        self.assertEqual(r.uploaders, ("a", "b", "c"))  # (three at most, and only names)
        self.assertLessEqual(len(r.license), 60)
        quoted = dict(buddy_entry("HarbourMasters/2ship2harkinian"), facts={"completeness": "mostly", "completenessQuote": "word \n  " * 100})
        note = rc.parse_decomp_buddy({"sources": {}, "games": [quoted]})[0].completeness_note
        self.assertTrue(note.endswith("...") and len(note) <= rc.NOTE_MAX and "\n" not in note)

    def test_chips_say_how_far_along_it_is_and_what_it_offers(self):
        yak = rc.fact_chips(self.by_repo()["TeamGDB/Yakumo"])
        self.assertEqual([c[0] for c in yak[:2]], ["Playable start to finish", "Steam Deck verified"])
        self.assertEqual([c[1] for c in yak[:2]], ["ok", "ok"])
        self.assertTrue(all(tip for _text, _tone, tip in yak[:2]))  # each carries the project's own sentence
        tones = {k: rc.fact_chips(rc.Recomp("x", "x", "x", "x", "x", completeness=k))[0][1] for k in rc.COMPLETENESS_LABELS}
        self.assertEqual(tones, {"playable": "ok", "mostly": "accent", "partial": "warn", "wip": "bad"})
        self.assertEqual(rc.fact_chips(rc.Recomp("x", "x", "x", "x", "x", deck="mentioned"))[0][:2], ("Steam Deck: mentioned", "muted"))  # said, not claimed
        self.assertEqual(rc.fact_chips(recomp()), [])
        both = rc.fact_chips(rc.Recomp("x", "x", "x", "x", "x", features=(("hd", "q"), ("mods", "r"))))
        self.assertEqual([(c[0], c[1]) for c in both], [("HD", "muted"), ("Mods", "muted")])

    def test_trust_says_who_uploaded_the_files_and_flags_only_what_deserves_a_look(self):
        today = datetime(2026, 11, 24, tzinfo=timezone.utc)
        rows = lambda **kw: {label: (text, level) for label, text, level in rc.trust_rows(rc.Recomp("x", "x", "x", "x", "x", **kw), today)}  # noqa: E731
        self.assertEqual(rows(uploaded_by="owner")["Release files"], ("Uploaded by the project's owner", ""))
        self.assertEqual(rows(uploaded_by="bot")["Release files"], ("Uploaded by an automated build", ""))
        self.assertEqual(rows(uploaded_by="regular", uploaders=("Eblo",))["Release files"], ("Uploaded by Eblo (a regular contributor)", ""))
        text, level = rows(uploaded_by="other", uploaders=("siahisaforker",))["Release files"]
        self.assertEqual(level, "warn")
        self.assertIn("siahisaforker", text)
        self.assertIn("isn't the owner", text)
        self.assertEqual(rows(owner_since="2026-11-10")["Owner account"], ("Created 2026-11-10 (2 weeks ago)", "warn"))  # under a month old
        self.assertEqual(rows(owner_since="2026-03-25")["Owner account"], ("Created 2026-03-25 (8 months ago)", ""))
        self.assertEqual(rows(license="MIT License", downloads=1234567, scanned_at="2026-10-18")["Downloads"], ("1,234,567", ""))
        self.assertIn("2026-10-18", rows(scanned_at="2026-10-18")["Malware scan"][0])
        self.assertEqual(rc.trust_rows(recomp(), today), [])  # nothing known: nothing said
        self.assertNotIn("Owner account", rows(owner_since="garbage"))

    def test_how_long_ago_reads_naturally(self):
        today = datetime(2026, 11, 24, tzinfo=timezone.utc)
        for date, want in (("2026-11-24", "today"), ("2026-11-23", "1 day ago"), ("2026-11-11", "13 days ago"), ("2026-11-10", "2 weeks ago"), ("2026-10-27", "4 weeks ago"),
                           ("2026-03-25", "8 months ago"), ("2023-11-01", "3 years ago"), ("2027-01-01", ""), ("soon", "")):
            self.assertEqual(rc._ago(date, today), want, date)

    def test_the_new_facts_are_laid_over_projects_from_any_list(self):
        facts = rc.buddy_facts(BUDDY)
        mine = rc.apply_buddy_facts([recomp(id="a", repo="TeamGDB/Yakumo"), recomp(id="b", repo="TeamGDB/Yakumo", completeness="partial", downloads=5)], facts)
        self.assertEqual((mine[0].completeness, mine[0].deck), ("playable", "verified"))
        self.assertGreater(mine[0].downloads, 0)
        self.assertEqual((mine[1].completeness, mine[1].downloads), ("partial", 5))  # what a list already says is kept

    def test_the_catalog_ranks_by_downloads_when_stars_and_score_tie(self):
        few, many = recomp(id="few", stars=0, downloads=10, updated="2026-01-01"), recomp(id="many", stars=0, downloads=9000, updated="2025-01-01")
        self.assertGreater(rc._rank(many), rc._rank(few))
        self.assertGreater(rc._rank(recomp(stars=5, downloads=0)), rc._rank(recomp(stars=4, downloads=10 ** 6)))  # stars still come first


class InstallSourceTests(Isolated):
    def longshot(self) -> rc.Recomp:
        return recomp(id="longshot", name="Longshot", repo="MagicBeanDev/Longshot", host="https://git.magicbean.dev", latest="v3.1.1", latest_at="2026-11-22")

    def store(self) -> rc.Store:
        return rc.Store(self.tmp / "choice.json")

    def test_the_bundled_table_recommends_the_launcher_for_longshot(self):
        choices = rc.alternatives_for(self.longshot())
        self.assertEqual([(c.label, c.repo, c.recommended, c.original) for c in choices],
                         [("Longshot Launcher", "MagicBeanDev/LongshotLauncher", True, False), ("Longshot Builder (command line)", "MagicBeanDev/Longshot", False, True)])
        self.assertTrue(all(c.host == "https://git.magicbean.dev" and c.note for c in choices))
        self.assertEqual([(c.label, c.original) for c in rc.alternatives_for(recomp(name="Plain", repo="o/n"))], [("Plain as listed", True)])  # always at least its own

    def test_until_the_person_chooses_a_project_installs_from_the_recommended_repository(self):
        store, r = self.store(), self.longshot()
        got = rc.with_chosen_source(r, store)
        self.assertEqual((got.repo, got.host, got.id, got.name), ("MagicBeanDev/LongshotLauncher", "https://git.magicbean.dev", "longshot", "Longshot"))
        self.assertEqual((got.latest, got.latest_at), ("", ""))  # the catalog's newest-release word was about the other repository
        store.set_install_from("longshot", "https://git.magicbean.dev", "MagicBeanDev/Longshot")  # choosing the original is a choice too
        self.assertEqual(rc.with_chosen_source(r, store).repo, "MagicBeanDev/Longshot")
        self.assertEqual(rc.with_chosen_source(r, store).latest, "v3.1.1")  # (nothing changed, so nothing is dropped)
        store.clear_install_from("longshot")
        self.assertEqual(rc.with_chosen_source(r, store).repo, "MagicBeanDev/LongshotLauncher")  # back to the recommendation
        plain = recomp(id="plain", repo="o/n")
        self.assertIs(rc.with_chosen_source(plain, store), plain)

    def test_the_person_can_choose_any_repository_and_it_is_remembered(self):
        store, r = self.store(), recomp(id="g", repo="o/n", latest="v1")
        store.set_install_from("g", "", "other/fork")
        self.assertEqual(self.store().install_from("g"), ("", "other/fork"))  # a GitHub repository: no host
        got = rc.with_chosen_source(r, self.store())
        self.assertEqual((got.repo, got.host, got.latest), ("other/fork", "", ""))
        store.set_install_from("g", "https://gitlab.com", "group/sub/proj")
        self.assertEqual(rc.with_chosen_source(r, self.store()).host, "https://gitlab.com")

    def test_a_hand_edited_choice_that_cannot_be_used_is_ignored(self):
        store = self.store()
        for bad in ({"host": "http://git.x.dev", "repo": "o/n"}, {"host": "https://192.168.0.2", "repo": "o/n"}, {"repo": "not a repo"}, "text", None, {"host": "https://git.x.dev"}):
            store.put("install_from", {"g": bad})
            self.assertIsNone(self.store().install_from("g"), bad)
        store.put("install_from", ["g"])
        self.assertIsNone(self.store().install_from("g"))
        recommended = rc.with_chosen_source(self.longshot(), self.store())
        self.assertEqual(recommended.repo, "MagicBeanDev/LongshotLauncher")  # (so a damaged choice leaves the recommendation)

    def test_every_address_in_the_bundled_table_is_one_distill_will_use(self):
        table = rc._alternative_table()
        self.assertTrue(table)
        for entry in table:
            self.assertTrue(rc.forge_base(entry["for"]["host"]), entry)
            options = entry["options"]
            self.assertEqual(sum(1 for o in options if o.get("recommended")), 1, entry)  # exactly one to use until chosen
            for o in options:
                host, repo = rc.parse_project(f"{o['host']}/{o['repo']}" if o.get("host") else o["repo"])
                self.assertEqual((host, repo), (o.get("host", ""), o["repo"]))
                self.assertTrue(o["label"] and o["note"])

    def test_the_table_is_read_once_but_a_change_to_the_file_is_noticed(self):
        folder = self.tmp / "assets"
        folder.mkdir()
        path = folder / "recomp_sources.json"
        path.write_text(json.dumps({"alternatives": [{"for": {"repo": "a/b"}, "options": []}]}), encoding="utf-8")
        with mock.patch.object(rc, "ASSETS_DIR", folder):
            first = rc._alternative_table()
            with mock.patch.object(Path, "read_text", side_effect=AssertionError("read again")):
                self.assertIs(rc._alternative_table(), first)  # (the same list, from memory: no second read)
            path.write_text(json.dumps({"alternatives": []}), encoding="utf-8")
            os.utime(path, ns=(10 ** 18, 10 ** 18))
            self.assertEqual(rc._alternative_table(), [])  # (edited: read again)
            path.unlink()
            self.assertEqual(rc._alternative_table(), [])  # (gone: nothing, not an error)

    def test_the_launchers_documented_files_pick_the_right_download_per_system(self):
        names = ["LongshotLauncher-v1.0.0-rc.9-windows-x64-setup.exe", "LongshotLauncher-v1.0.0-rc.9-windows-x64-portable.zip",
                 "LongshotLauncher-v1.0.0-rc.9-x86_64.AppImage", "SHA256SUMS", "SHA256SUMS.sig"]
        assets = [{"name": n, "size": 1000, "url": f"https://git.magicbean.dev/attachments/{i}", "digest": ""} for i, n in enumerate(names)]
        self.assertEqual(rc.pick_asset(assets, None, "windows", "x64")["name"], "LongshotLauncher-v1.0.0-rc.9-windows-x64-portable.zip")  # a folder, not an installer
        self.assertEqual(rc.pick_asset(assets, None, "linux", "x64")["name"], "LongshotLauncher-v1.0.0-rc.9-x86_64.AppImage")


class RollbackTests(Isolated):
    """An update is merged over the project's folder; the files it replaces are kept aside so it can be taken back."""

    def put(self, store: rc.Store, files: dict, tag: str, rid: str = "g") -> rc.Installed:
        payload = make_zip(files)
        a = asset("Game-Windows.zip", len(payload), "")
        rel = rc.Release(tag, tag, "", "", False, "", (a,))

        class Resp(io.BytesIO):
            headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        with mock.patch.object(rc.urllib.request, "urlopen", lambda *a, **k: Resp(payload)), mock.patch.object(rc, "platform_key", lambda: "windows"):
            return rc.Installer(store).install(recomp(id=rid), rel, a)

    def two_versions(self):
        store = rc.Store(self.tmp / "state.json")
        v1 = self.put(store, {"Game.exe": b"MZ-v1", "data/a.bin": b"A1", "data/keep.bin": b"K"}, "v1")
        live = Path(v1.folder)
        (live / "saves").mkdir()
        (live / "saves" / "slot1.sav").write_bytes(b"my progress")
        v2 = self.put(store, {"Game.exe": b"MZ-v2", "data/a.bin": b"A2", "data/keep.bin": b"K", "new/b.bin": b"B2"}, "v2")
        return store, live, v1, v2

    def test_a_first_install_has_nothing_to_take_back(self):
        store = rc.Store(self.tmp / "state.json")
        inst = self.put(store, {"Game.exe": b"MZ"}, "v1")
        self.assertIsNone(rc.rollback_info(store, "g"))
        self.assertFalse(rc._undo_dir("g").exists())
        self.assertTrue(inst.exe_path().is_file())
        with self.assertRaises(rc.RecompError):
            rc.rollback(store, "g")

    def test_an_update_keeps_only_what_it_changes_and_says_how_many_files(self):
        store, live, _v1, _v2 = self.two_versions()
        info = rc.rollback_info(store, "g")
        self.assertEqual(info, {"version": "v1", "from": "v2", "files": 3})  # Game.exe and a.bin replaced, b.bin added; keep.bin untouched
        kept = sorted(p.relative_to(rc._undo_dir("g") / "files").as_posix() for p in (rc._undo_dir("g") / "files").rglob("*") if p.is_file())
        self.assertEqual(kept, ["Game.exe", "data/a.bin"])  # (a file the update leaves as it was is not copied)

    def test_rolling_back_puts_every_file_and_the_version_back(self):
        store, live, v1, _v2 = self.two_versions()
        (live / "config.ini").write_text("made by the game after the update")  # (not part of any update)
        self.assertEqual((live / "Game.exe").read_bytes(), b"MZ-v2")
        message = rc.rollback(store, "g")
        self.assertEqual(message, "Rolled back to v1.")
        self.assertEqual((live / "Game.exe").read_bytes(), b"MZ-v1")
        self.assertEqual((live / "data" / "a.bin").read_bytes(), b"A1")
        self.assertEqual((live / "data" / "keep.bin").read_bytes(), b"K")
        self.assertFalse((live / "new" / "b.bin").exists())
        self.assertFalse((live / "new").exists())  # (a folder that held only what the update added goes too)
        self.assertEqual((live / "saves" / "slot1.sav").read_bytes(), b"my progress")  # the player's own data is never touched
        self.assertEqual((live / "config.ini").read_text(), "made by the game after the update")
        now = store.installed("g")
        self.assertEqual((now.version, now.folder, now.exe), (v1.version, v1.folder, v1.exe))
        self.assertFalse(rc._undo_dir("g").exists())  # used up
        self.assertIsNone(rc.rollback_info(store, "g"))
        with self.assertRaises(rc.RecompError):
            rc.rollback(store, "g")  # (once, not over and over)

    def test_only_the_last_update_can_be_taken_back(self):
        store, live, _v1, _v2 = self.two_versions()
        self.put(store, {"Game.exe": b"MZ-v3", "data/a.bin": b"A3", "data/keep.bin": b"K"}, "v3")
        self.assertEqual(rc.rollback_info(store, "g")["version"], "v2")  # not v1: a new update starts a new journal
        rc.rollback(store, "g")
        self.assertEqual((live / "Game.exe").read_bytes(), b"MZ-v2")
        self.assertEqual(store.installed("g").version, "v2")
        self.assertTrue((live / "new" / "b.bin").exists())  # (v2 had added it: it stays, as in v2)
        self.assertIsNone(rc.rollback_info(store, "g"))

    def test_a_journal_that_no_longer_matches_the_install_is_not_offered(self):
        store, live, v1, v2 = self.two_versions()
        store.set_installed(rc.Installed("g", "v9", v2.folder, v2.exe))  # changed since (a reinstall by hand, say)
        self.assertIsNone(rc.rollback_info(store, "g"))
        store.set_installed(v2)
        self.assertIsNotNone(rc.rollback_info(store, "g"))
        store.set_installed(rc.Installed("g", v2.version, str(self.tmp / "elsewhere"), v2.exe))  # moved
        self.assertIsNone(rc.rollback_info(store, "g"))
        store.set_installed(v2)
        manifest = rc._undo_dir("g") / rc.UNDO_MANIFEST
        data = json.loads(manifest.read_text())
        manifest.write_text(json.dumps(dict(data, status="pending")))  # an update that never finished
        self.assertIsNone(rc.rollback_info(store, "g"))
        manifest.write_text("{ not json")
        self.assertIsNone(rc.rollback_info(store, "g"))
        store.set_installed(None, "g")
        self.assertIsNone(rc.rollback_info(store, "g"))

    def test_a_locked_file_stops_it_with_a_reason_and_keeps_the_way_back(self):
        store, live, _v1, _v2 = self.two_versions()
        with mock.patch.object(rc.shutil, "copy2", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(rc.RecompError) as cm:
                rc.rollback(store, "g")
        self.assertIn("still running", str(cm.exception))
        self.assertIsNotNone(rc.rollback_info(store, "g"))  # nothing was used up: try again once it is closed
        self.assertEqual(store.installed("g").version, "v2")
        self.assertEqual(rc.rollback(store, "g"), "Rolled back to v1.")

    def test_a_damaged_journal_is_refused_before_anything_is_touched(self):
        for bad in ("../outside.txt", "/etc/passwd", "a\\b", "C:/x", "", "a/../b", "./x", "a//b", "a/", 7, None):
            self.assertIsNone(rc._safe_relative(bad), bad)
        self.assertEqual(rc._safe_relative("data/a.bin"), PurePosixPath("data/a.bin"))
        store, live, _v1, _v2 = self.two_versions()
        outside = self.tmp / "outside.txt"
        outside.write_text("keep me")
        manifest = rc._undo_dir("g") / rc.UNDO_MANIFEST
        data = json.loads(manifest.read_text())
        manifest.write_text(json.dumps(dict(data, added=["../../outside.txt"])))
        with self.assertRaises(rc.RecompError) as cm:
            rc.rollback(store, "g")
        self.assertIn("damaged", str(cm.exception))
        self.assertEqual(outside.read_text(), "keep me")
        self.assertEqual((live / "Game.exe").read_bytes(), b"MZ-v2")  # (nothing was changed)
        manifest.write_text(json.dumps(dict(data, replaced=["data/a.bin", "gone.bin"])))
        with self.assertRaises(rc.RecompError) as cm:
            rc.rollback(store, "g")
        self.assertIn("incomplete", str(cm.exception))
        self.assertEqual((live / "data" / "a.bin").read_bytes(), b"A2")  # (not even the first file was put back)

    def test_an_update_goes_ahead_when_the_way_back_cannot_be_kept(self):
        store = rc.Store(self.tmp / "state.json")
        self.put(store, {"Game.exe": b"MZ-v1", "data/a.bin": b"A1"}, "v1")
        with mock.patch.object(rc.filecmp, "cmp", side_effect=OSError("disk is full")):
            self.put(store, {"Game.exe": b"MZ-v2", "data/a.bin": b"A2"}, "v2")
        self.assertEqual(store.installed("g").version, "v2")
        self.assertEqual(Path(store.installed("g").folder, "Game.exe").read_bytes(), b"MZ-v2")
        self.assertIsNone(rc.rollback_info(store, "g"))  # no way back, and no half-journal left behind
        self.assertFalse(rc._undo_dir("g").exists())

    def test_uninstalling_takes_the_journal_too_and_its_room_is_counted(self):
        store, live, _v1, _v2 = self.two_versions()
        self.assertGreater(rc.install_size(store, "g"), rc.dir_size(live))  # (the copies kept aside take room, and the Installed card says so)
        rc.uninstall(store, recomp(id="g"))
        self.assertFalse(rc._undo_dir("g").exists())
        store, live, _v1, v2 = self.two_versions()
        store.set_installed(rc.Installed("g", v2.version, v2.folder, v2.exe, linked="folder"))  # a copy that is the player's own
        rc.uninstall(store, recomp(id="g"))
        self.assertFalse(rc._undo_dir("g").exists())  # the journal goes with it...
        self.assertTrue((live / "Game.exe").is_file())  # ...the player's files do not

    def test_only_recomps_keep_a_way_back(self):
        import distill.emulators as em

        self.assertTrue(rc.Installer.keep_undo)
        self.assertFalse(em.EmulatorInstaller.keep_undo)


class FakeHeaders(dict):
    """What a response's headers are for these tests: a dict that is asked with .get."""


class ConditionalDownloadTests(Isolated):
    URL = "https://example.org/list.json"

    def serve(self, calls: list, answers: list):
        """Fake _get: each call is recorded and answered by the next item in `answers`: bytes (with headers set as the real one does), or an exception."""
        def fake(url, token="", accept="", timeout=20, **kw):
            calls.append(kw)
            rc._LAST.headers = None
            answer = answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            body, headers = answer
            rc._LAST.headers = FakeHeaders(headers)
            return body
        return mock.patch.object(rc, "_get", fake)

    def not_modified(self):
        return urllib.error.HTTPError(self.URL, 304, "Not Modified", {}, None)

    def test_an_unchanged_list_is_confirmed_not_downloaded_again(self):
        calls: list = []
        with self.serve(calls, [(b'{"a": 1}', {"ETag": '"v1"', "Last-Modified": "Mon, 23 Nov 2026 10:00:00 GMT"}), self.not_modified()]):
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 1})
            cache = rc._source_cache(self.URL)
            os.utime(cache, (1, 1))  # (long out of date)
            self.assertEqual(rc._read_source(self.URL, force=False), {"a": 1})  # still got it, from the copy held
        self.assertEqual(calls, [{}, {"headers": {"If-None-Match": '"v1"'}}])  # (the first had nothing to ask with; the ETag is what is asked with)
        self.assertGreater(cache.stat().st_mtime, time.time() - 60)  # and the copy is current for another few hours

    def test_without_an_etag_the_modified_date_is_used_and_without_either_nothing_is_asked(self):
        calls: list = []
        with self.serve(calls, [(b'{"a": 1}', {"Last-Modified": "Mon, 23 Nov 2026 10:00:00 GMT"}), self.not_modified(), (b'{"a": 2}', {}), (b'{"a": 3}', {})]):
            rc._read_source(self.URL, force=True)
            rc._read_source(self.URL, force=True)
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 2})  # (it had changed after all)
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 3})  # (the server then said nothing: so nothing was asked)
        self.assertEqual(calls[1], {"headers": {"If-Modified-Since": "Mon, 23 Nov 2026 10:00:00 GMT"}})
        self.assertEqual(calls[2], {"headers": {"If-Modified-Since": "Mon, 23 Nov 2026 10:00:00 GMT"}})
        self.assertEqual(calls[3], {})  # no validators were kept for the third copy

    def test_a_changed_list_replaces_the_copy_and_its_validators(self):
        calls: list = []
        with self.serve(calls, [(b'{"a": 1}', {"ETag": '"v1"'}), (b'{"a": 2}', {"ETag": '"v2"'}), self.not_modified()]):
            rc._read_source(self.URL, force=True)
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 2})
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 2})
        self.assertEqual(calls[2], {"headers": {"If-None-Match": '"v2"'}})  # (asking about the newest copy, not the first)

    def test_a_fresh_copy_is_used_without_asking_anyone(self):
        calls: list = []
        with self.serve(calls, [(b'{"a": 1}', {"ETag": '"v1"'})]):
            rc._read_source(self.URL, force=True)
            self.assertEqual(rc._read_source(self.URL, force=False), {"a": 1})
        self.assertEqual(len(calls), 1)

    def test_when_the_site_cannot_be_reached_the_copy_held_is_used(self):
        calls: list = []
        with self.serve(calls, [(b'{"a": 1}', {"ETag": '"v1"'}), urllib.error.URLError("offline"), urllib.error.HTTPError(self.URL, 500, "x", {}, None)]):
            rc._read_source(self.URL, force=True)
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 1})
            self.assertEqual(rc._read_source(self.URL, force=True), {"a": 1})

    def test_a_not_modified_answer_with_no_usable_copy_is_not_taken_for_data(self):
        calls: list = []
        with self.serve(calls, [(b'{"a": 1}', {"ETag": '"v1"'}), self.not_modified()]):
            rc._read_source(self.URL, force=True)
            rc._source_cache(self.URL).write_text("{ broken")
            self.assertIsNone(rc._read_source(self.URL, force=True))


class KeepInstalledTests(Isolated):
    def store(self) -> rc.Store:
        return rc.Store(self.tmp / "keep.json")

    def build(self, store, listed, **kw):
        with mock.patch.object(rc, "fetch_source", return_value=listed):
            return {r.id: r for r in rc.build_catalog(["x"], builtin=False, store=store, **kw)}

    def entries(self):
        """The best project for a game, an active rival for the same game (curation folds it behind the best), and one nobody has touched in
        years (curation drops it)."""
        today = time.strftime("%Y-%m-%d")
        best = recomp(id="best", name="Best", repo="a/best", game="Imaginary Racer", system="Nintendo 64", stars=900, updated=today)
        rival = recomp(id="rival", name="Rival", repo="b/rival", game="Imaginary Racer", system="Nintendo 64", stars=40, updated=today)
        ancient = recomp(id="ancient", name="Ancient", repo="c/ancient", game="Imaginary Quest", system="Nintendo 64", stars=1, updated="2020-01-01")
        return best, rival, ancient

    def install(self, store, *ids):
        for rid in ids:
            store.set_installed(rc.Installed(rid, "v1", str(self.tmp / rid), "x.exe"))

    def test_without_being_installed_curation_folds_and_drops(self):
        best, rival, ancient = self.entries()
        control = self.build(self.store(), [best, rival, ancient])
        self.assertEqual(set(control) & {"best", "rival", "ancient"}, {"best"})  # (the rival is behind it, the ancient one is gone)
        self.assertEqual([o[0] for o in control["best"].others], ["Rival"])

    def test_an_installed_project_is_never_folded_away_or_aged_out(self):
        best, rival, ancient = self.entries()
        store = self.store()
        self.install(store, "rival", "ancient")
        got = self.build(store, [best, rival, ancient])
        self.assertEqual(set(got) & {"best", "rival", "ancient"}, {"best", "rival", "ancient"})  # installed: both stay, in their own right
        self.assertEqual(got["best"].others, ())  # and the rival is not also named behind the best
        self.assertEqual(got["best"].folded, ())

    def test_the_projects_folded_behind_another_are_carried_in_full(self):
        best, rival, ancient = self.entries()
        folded = self.build(self.store(), [best, rival, ancient])["best"].folded
        self.assertEqual([f.id for f in folded], ["rival"])
        self.assertEqual((folded[0].name, folded[0].repo, folded[0].stars), ("Rival", "b/rival", 40))  # (all of it: it can be opened, installed, bookmarked)
        self.assertEqual(folded[0].folded, ())

    def test_a_project_no_list_mentions_is_listed_from_what_was_remembered(self):
        best, rival, _ancient = self.entries()
        rich = rc.replace(best, description="Fast", tags=("Recomp",), website="https://x.example", rom=rc.RomSpec(sha1=("ab" * 20,), names=(("star", "fox"),), exts=(".z64",), note="USA"),
                          platforms=("windows", "linux"), source="Some list")
        store = self.store()
        self.install(store, "best")
        first = self.build(store, [rich, rival])
        self.assertFalse(first["best"].delisted)
        self.assertEqual(store.known("best")["name"], "Best")  # (remembered while it was still listed)
        gone = self.build(self.store(), [rival])["best"]  # the list no longer has it, but did load
        self.assertTrue(gone.delisted)
        for field in ("name", "game", "system", "repo", "description", "tags", "website", "rom", "platforms", "source"):
            self.assertEqual(getattr(gone, field), getattr(rich, field), field)
        self.assertEqual(rc.repo_links(gone)[0][1], "https://github.com/a/best")

    def test_what_is_remembered_is_only_saved_when_it_changes(self):
        best, _rival, _ancient = self.entries()
        store = self.store()
        self.install(store, "best")
        with mock.patch.object(rc.Store, "save") as save:
            store.remember([best])
            store.remember([best])
            store.remember([rc.replace(best, name="Renamed")])
        self.assertEqual(save.call_count, 2)  # (the second was identical)
        self.assertEqual(store.known("best")["name"], "Renamed")

    def test_an_offline_catalog_never_claims_a_project_was_delisted(self):
        best, _rival, _ancient = self.entries()
        store = self.store()
        self.install(store, "best")
        self.build(store, [best])
        with mock.patch.object(rc, "fetch_source", return_value=[]):  # nothing could be downloaded
            got = {r.id: r for r in rc.build_catalog(["x"], builtin=False, store=rc.Store(self.tmp / "keep.json"))}
        self.assertIn("best", got)  # still listed...
        self.assertFalse(got["best"].delisted)  # ...and nothing is said about it

    def test_a_project_that_moved_to_another_id_is_not_called_delisted(self):
        best, _rival, _ancient = self.entries()
        store = self.store()
        self.install(store, "former-id")
        store.remember([rc.replace(best, id="former-id")])
        got = self.build(rc.Store(self.tmp / "keep.json"), [best])  # (the same repository, listed under a new id)
        self.assertFalse(got["former-id"].delisted)

    def test_a_project_remembered_with_nothing_still_shows_and_has_no_address(self):
        store = self.store()
        self.install(store, "some-old-port")
        best, _rival, _ancient = self.entries()
        lost = self.build(store, [best])["some-old-port"]
        self.assertEqual((lost.name, lost.repo, lost.delisted), ("Some Old Port", "", True))
        self.assertEqual(rc.repo_links(lost), [])  # (there is nothing to link to)

    def test_a_snapshot_lists_the_project_again_exactly(self):
        r = rc.replace(recomp(id="g", repo="o/n"), host="https://git.magicbean.dev", discord="d", cover="https://c/x.png", cover_path="a/b.png", launchbox_id="12",
                       setup="Put the ROM here", source="S", rom=rc.RomSpec(sha1=("cd" * 20,), crc32=("0000abcd",), names=(("a", "b"), ("c",)), exts=(".z64", ".n64"), note="n"))
        back = rc.from_snapshot("g", json.loads(json.dumps(rc.snapshot(r))))  # (through the file, as it is kept)
        for field in ("id", "name", "game", "system", "repo", "host", "description", "tags", "website", "discord", "cover", "cover_path", "launchbox_id", "platforms", "setup", "source", "rom"):
            self.assertEqual(getattr(back, field), getattr(r, field), field)
        self.assertIsNone(rc.Store(self.tmp / "x.json").known("nothing"))

    def test_takedown_archived_and_listed_come_from_decomp_buddy(self):
        facts = rc.buddy_facts(BUDDY)
        taken = facts["|hezkore/hez-gta-re3"]
        self.assertTrue(taken["takedown"])
        self.assertRegex(taken["listed"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertNotIn("Hezkore/hez-gta-re3", {r.repo for r in rc.parse_catalog(BUDDY)})  # (not listed: nothing to install)
        over = rc.apply_buddy_facts([recomp(repo="Hezkore/hez-gta-re3"), recomp(repo="lemon32767/ccleste")], facts)
        self.assertTrue(over[0].takedown)  # (laid over a project from any list: and over a remembered one)
        self.assertTrue(over[1].archived)
        self.assertFalse(over[1].takedown)

    def test_new_within_counts_the_days_since_it_was_listed(self):
        today = datetime(2026, 11, 25, tzinfo=timezone.utc)
        mk = lambda listed: recomp(listed=listed)  # noqa: E731
        self.assertTrue(rc.new_within(mk("2026-11-25"), 7, today))
        self.assertTrue(rc.new_within(mk("2026-11-19"), 7, today))  # six days ago
        self.assertFalse(rc.new_within(mk("2026-11-18"), 7, today))  # seven days ago is not "within 7"
        self.assertFalse(rc.new_within(mk("2026-11-26"), 7, today))  # (not from the future)
        self.assertFalse(rc.new_within(mk(""), 7, today))  # no date: not new
        self.assertFalse(rc.new_within(mk("garbage"), 7, today))
        self.assertTrue(rc.new_within(mk("2026-10-27"), 30, today))


class ReleaseFetchTests(Isolated):
    def api(self, body):
        return mock.patch.object(rc, "_get", lambda *a, **k: json.dumps(body).encode())

    def test_drafts_dropped_and_listing_cached(self):
        store = rc.Store(self.tmp / "s.json")
        body = [{"tag_name": "v2", "draft": True}, {"tag_name": "v1", "prerelease": False, "published_at": "2026-09-30T10:00:00Z",
                                                    "assets": [{"name": "a.zip", "size": 3, "browser_download_url": "https://x/a.zip",
                                                                "digest": "sha256:ab"}]}]
        with self.api(body):
            got = rc.releases("o/g", store)
        self.assertEqual([r.tag for r in got], ["v1"])
        self.assertEqual(got[0].published, "2026-09-30")
        with mock.patch.object(rc, "_get", side_effect=AssertionError("cache should answer")):
            self.assertEqual(rc.releases("o/g", store)[0].assets[0]["digest"], "sha256:ab")

    def test_rate_limit_falls_back_to_stale_cache_else_explains(self):
        store = rc.Store(self.tmp / "s.json")
        err = rc.urllib.error.HTTPError("u", 403, "limit", {}, None)
        with mock.patch.object(rc, "_get", side_effect=err):
            with self.assertRaises(rc.RecompError) as cm:
                rc.releases("o/g", store)
            self.assertIn("rate", str(cm.exception).lower())
        store.cache_put("rel:o/g", [{"tag_name": "old", "assets": []}])
        store.data["cache"]["rel:o/g"]["t"] = 0  # long expired
        with mock.patch.object(rc, "_get", side_effect=err):
            self.assertEqual(rc.releases("o/g", store)[0].tag, "old")


def lib(name: str, system: str, path: Path, kind: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, system=system, kind=kind or path.suffix.lstrip(".").upper(), size=path.stat().st_size if path.exists() else 0,
                           path=str(path))


class MatchTests(Isolated):
    def rom(self, name: str, data: bytes) -> Path:
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def test_a_folder_game_matches_by_name_and_says_so_when_the_project_wants_a_dump(self):
        xex = self.rom("default.xex", b"x" * 10)
        entry = lib("Halo Wars", "Xbox 360", xex, kind="FOLDER")
        entry.size = 10 ** 9  # (a whole folder: far over what is hashed)
        folder_ok = recomp(system="Xbox 360", rom=rc.RomSpec(names=(("halo", "wars"),), exts=(".xex", ".folder")))
        self.assertEqual(rc.match_library([folder_ok], [entry])["g"].note, "")
        wants_dump = recomp(system="Xbox 360", rom=rc.RomSpec(names=(("halo", "wars"),), exts=(".iso",)))
        m = rc.match_library([wants_dump], [entry])["g"]
        self.assertEqual(m.status, "likely")
        self.assertIn("folder of extracted files", m.note)

    def test_name_match_is_likely_and_other_systems_ignored(self):
        r = recomp(rom=rc.RomSpec(names=(("ocarina", "time"),), exts=(".z64",)))
        p = self.rom("Legend of Zelda, The - Ocarina of Time (USA).z64", b"x" * 100)
        q = self.rom("Ocarina of Time.gba", b"x")
        out = rc.match_library([r], [lib(p.name, "Nintendo 64", p), lib(q.name, "Game Boy Advance", q)])
        self.assertEqual(out["g"].status, "likely")
        self.assertEqual(out["g"].path, str(p))
        self.assertEqual(rc.match_library([r], [lib(q.name, "Game Boy Advance", q)]), {})

    def test_compressed_dump_is_likely_with_a_note(self):
        r = recomp(system="GameCube", rom=rc.RomSpec(names=(("twilight", "princess"),), exts=(".iso",)))
        p = self.rom("Twilight Princess (USA).rvz", b"x")
        m = rc.match_library([r], [lib(p.name, "GameCube", p)])["g"]
        self.assertEqual(m.status, "likely")
        self.assertIn("RVZ", m.note)

    def test_checksum_verifies_even_when_renamed(self):
        data = bytes(range(256)) * 40
        sha = hashlib.sha1(data).hexdigest()
        r = recomp(rom=rc.RomSpec(sha1=(sha,), names=(("the", "game"),), exts=(".z64",)))
        p = self.rom("totally renamed.z64", data)
        self.assertEqual(rc.match_library([r], [lib(p.name, "Nintendo 64", p)])["g"].status, "verified")

    def test_wrong_checksum_with_right_name_is_mismatch(self):
        r = recomp(rom=rc.RomSpec(sha1=("0" * 40,), names=(("the", "game"),), exts=(".z64",)))
        p = self.rom("The Game (Europe).z64", b"abc" * 100)
        m = rc.match_library([r], [lib(p.name, "Nintendo 64", p)])["g"]
        self.assertEqual(m.status, "mismatch")

    def test_best_candidate_wins(self):
        data = b"good" * 100
        r = recomp(rom=rc.RomSpec(sha1=(hashlib.sha1(data).hexdigest(),), names=(("the", "game"),), exts=(".z64",)))
        bad, good = self.rom("The Game (E).z64", b"bad" * 100), self.rom("The Game (U).z64", data)
        out = rc.match_library([r], [lib(bad.name, "Nintendo 64", bad), lib(good.name, "Nintendo 64", good)])
        self.assertEqual((out["g"].status, out["g"].path), ("verified", str(good)))

    def test_n64_byte_orders_hash_the_same(self):
        z64 = bytes([0x80, 0x37, 0x12, 0x40]) + bytes(range(252)) * 8
        v64 = bytearray(z64)
        v64[0::2], v64[1::2] = z64[1::2][:len(v64[0::2])], z64[0::2][:len(v64[1::2])]
        n64 = bytearray(z64)
        for i in range(4):
            n64[i::4] = z64[3 - i::4]
        paths = [self.rom(f"r.{e}", bytes(d)) for e, d in (("z64", z64), ("v64", v64), ("n64", n64))]
        hashes = {rc.rom_hashes(p) for p in paths}
        self.assertEqual(len(hashes), 1)
        self.assertEqual(hashes.pop(), (hashlib.sha1(z64).hexdigest(), f"{zlib.crc32(z64) & 0xFFFFFFFF:08x}"))

    def test_stop_event_ends_the_check_early(self):
        import threading
        stop = threading.Event()
        stop.set()
        r = recomp(rom=rc.RomSpec(names=(("a",),)))
        p = self.rom("a.z64", b"x")
        self.assertEqual(rc.match_library([r], [lib("a.z64", "Nintendo 64", p)], stop), {})

    def test_store_round_trips_owned(self):
        s = rc.Store(self.tmp / "s.json")
        s.set_owned({"g": rc.RomMatch("verified", "/a/b.z64", "n")})
        self.assertEqual(rc.Store(self.tmp / "s.json").owned()["g"], rc.RomMatch("verified", "/a/b.z64", "n"))


QUIVER = {"name": "N64 Recomps", "apps": [
    {"name": "Majora's Mask", "project": "2 Ship 2 Harkinian", "repository": "HarbourMasters/2ship2harkinian", "folderName": "MajorasMask-2Ship2Harkinian",
     "tags": ["n64", "decomp", "harbour-masters"], "appIconUrl": None},
    {"name": "Exit 1", "repository": "someone/exits", "folderName": "Exit1", "releaseAssetFilter": "EXIT1", "tags": ["gamecube"]},
    {"name": "Manual", "project": "Itch drop", "folderName": "ManualExample", "tags": ["manual"]},
    {"name": "On GitLab", "repository": "ns/proj", "repositorySource": "gitlab", "folderName": "G"},
    {"name": "No Tags", "repository": "a/b", "folderName": "NoTags"},
    "garbage", {"name": "Bad repo", "repository": "not a repo", "folderName": "X"}]}


class SourceTests(Isolated):
    def test_quiver_list_parsed(self):
        got = {r.id: r for r in rc.parse_catalog(QUIVER, "N64 Recomps")}
        self.assertEqual(set(got), {"majorasmask-2ship2harkinian", "exit1", "notags"})  # manual, gitlab, junk skipped
        m = got["majorasmask-2ship2harkinian"]
        self.assertEqual((m.name, m.game, m.system, m.repo, m.source), ("2 Ship 2 Harkinian", "Majora's Mask", "Nintendo 64", "HarbourMasters/2ship2harkinian", "N64 Recomps"))
        self.assertIn("Decomp", m.tags)
        self.assertEqual(got["exit1"].system, "GameCube")
        self.assertEqual(got["exit1"].asset["windows"], "EXIT1")
        self.assertEqual(got["notags"].system, rc.UNKNOWN_SYSTEM)
        self.assertEqual(rc.pick_asset([asset("EXIT2-Windows.zip"), asset("EXIT1-Windows.zip")], got["exit1"], "windows", "x64")["name"], "EXIT1-Windows.zip")

    def test_native_format_and_bare_list_also_accepted(self):
        d = {"id": "x", "name": "X", "system": "SNES", "repo": "o/x"}
        self.assertEqual(rc.parse_catalog({"recomps": [d]}, "mine")[0].source, "mine")
        self.assertEqual(rc.parse_catalog([d, {"nope": 1}])[0].id, "x")
        self.assertEqual(rc.parse_catalog("junk"), [])

    def test_unknown_console_matches_by_name_alone(self):
        r = rc.parse_catalog({"apps": [{"name": "Banjo Kazooie", "repository": "a/b", "folderName": "BK"}]})[0]
        p = self.tmp / "Banjo-Kazooie (USA).z64"
        p.write_bytes(b"x")
        m = rc.match_library([r], [lib(p.name, "Nintendo 64", p)])
        self.assertEqual(m[r.id].status, "likely")

    def test_local_file_source_and_index_followed_one_level(self):
        a = self.tmp / "list.json"
        a.write_text(json.dumps(QUIVER))
        self.assertEqual(len(rc.fetch_source(str(a))), 3)
        self.assertEqual(rc.fetch_source(str(self.tmp / "missing.json")), [])
        index = {"version": 2, "lists": [{"id": "1", "remoteLocation": "https://x/n64.json"}, {"remoteLocation": "http://insecure/x.json"}]}
        pages = {"https://x/index.json": index, "https://x/n64.json": QUIVER}
        with mock.patch.object(rc, "_get", lambda url, *a, **k: json.dumps(pages[url]).encode()):
            got = rc.fetch_source("https://x/index.json")
        self.assertEqual(len(got), 3)  # the http:// list was ignored

    def test_remote_source_cached_and_falls_back_when_offline(self):
        calls = []

        def fake(url, *a, **k):
            calls.append(url)
            return json.dumps(QUIVER).encode()
        with mock.patch.object(rc, "_get", fake):
            rc.fetch_source("https://x/l.json")
            rc.fetch_source("https://x/l.json")
        self.assertEqual(len(calls), 1)  # second answered from disk
        with mock.patch.object(rc, "_get", side_effect=rc.urllib.error.URLError("down")):
            self.assertEqual(len(rc.fetch_source("https://x/l.json", force=True)), 3)

    def test_build_catalog_keeps_checked_entries_and_user_file_wins(self):
        a = self.tmp / "list.json"
        a.write_text(json.dumps(QUIVER))
        user = self.tmp / "user.json"
        user.write_text(json.dumps([{"id": "notags", "name": "Mine", "system": "SNES", "repo": "a/b"}]))
        with mock.patch.object(rc, "user_catalog", lambda: user):
            cat = {r.id: r for r in rc.build_catalog([str(a)], builtin=False, curation="all")}
        bundled = cat["2ship2harkinian"]
        self.assertEqual(bundled.source, "")  # the curated entry stayed; the source's duplicate repo was dropped
        self.assertNotIn("majorasmask-2ship2harkinian", cat)
        self.assertIn("exit1", cat)
        self.assertEqual(cat["notags"].name, "Mine")

    def test_discover_filters_and_marks_unverified(self):
        items = [{"full_name": "o/Cool-Recomp", "name": "Cool-Recomp", "description": "d", "topics": ["n64", "recomp"], "homepage": "https://h"},
                 {"full_name": "o/forked", "fork": True}, {"full_name": "o/old", "archived": True},
                 {"full_name": "o/Cool-Recomp", "name": "Cool-Recomp", "topics": []}]
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps({"items": items}).encode()):
            got = rc.discover()
        self.assertEqual([r.repo for r in got], ["o/Cool-Recomp"])
        self.assertEqual((got[0].system, got[0].tags, got[0].source), ("Nintendo 64", ("Unverified",), "GitHub search"))
        with mock.patch.object(rc, "_get", side_effect=rc.urllib.error.URLError("down")):
            self.assertEqual(len(rc.discover()), 1)  # cached
            self.assertEqual(len(rc.discover(force=True)), 1)  # offline: last results

    def test_store_keeps_sources(self):
        s = rc.Store(self.tmp / "s.json")
        s.set_sources([" https://a ", "https://a", "/b.json", ""], True)
        s2 = rc.Store(self.tmp / "s.json")
        self.assertEqual((s2.sources(), s2.find_new()), (["https://a", "/b.json"], True))


class AboutTests(Isolated):
    def test_repo_description_cached_and_falls_back(self):
        store = rc.Store(self.tmp / "s.json")
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps({"description": "  A native\n port.  "}).encode()):
            self.assertEqual(rc.project_about("o/p", store), "A native port.")
        with mock.patch.object(rc, "_get", side_effect=AssertionError("cached")):
            self.assertEqual(rc.project_about("o/p", store), "A native port.")
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps({"description": None}).encode()):
            self.assertEqual(rc.project_about("o/q", store, fallback="Catalog text."), "Catalog text.")
        with mock.patch.object(rc, "_get", side_effect=rc.urllib.error.URLError("down")):
            self.assertEqual(rc.project_about("o/p", store, force=True), "A native port.")  # offline: last copy


DECOMP = {"generated_at": "2026-10-31T09:57:12Z", "total": 9, "games": [
    {"id": "zelda64recomp-zelda64recomp", "title": "The Legend of Zelda: Majora's Mask (Zelda64Recomp)", "platform": "N64", "type": "static-recomp",
     "repo": "Zelda64Recomp/Zelda64Recomp", "description": "Static recompilation", "release": "v1.2.2", "releases": 7, "homepage": None,
     "note": "N64: Recompiled port with ultrawide. Needs your US ROM."},
    {"id": "harbourmasters-shipwright", "title": "The Legend of Zelda: Ocarina of Time (Ship of Harkinian)", "platform": "N64 / GameCube",
     "type": "decompilation", "repo": "HarbourMasters/Shipwright", "release": "9.3.1", "releases": 53, "homepage": "https://shipofharkinian.com"},
    {"id": "tgp482-black", "title": "Black", "platform": "og xbox", "type": "static-recomp", "repo": "TGP482/BLACK-XBERecomp", "release": "V3",
     "releases": 3, "homepage": "https://discord.gg/8dAn4ZSsap"},
    {"id": "o-prerelease", "title": "Only Prereleases", "platform": "Switch", "type": "static-recomp", "repo": "o/pre", "release": None, "releases": 61},
    {"id": "o-norelease", "title": "Nothing Yet", "platform": "Switch", "type": "static-recomp", "repo": "o/none", "release": None, "releases": 0},
    {"id": "o-browser", "title": "In a Tab", "platform": "PC", "type": "browser-port", "repo": None, "release": None, "releases": 0},
    {"id": "o-disasm", "title": "Pokemon Red", "platform": "Game Boy", "type": "disassembly", "repo": "o/pokered", "release": "v1", "releases": 1},
    {"id": "o-old", "title": "Archived One", "platform": "PC", "type": "engine-remake", "repo": "o/old", "release": "v1", "releases": 1, "archived": True},
    {"id": "o-pc", "title": "RollerCoaster Tycoon 2 (OpenRCT2)", "platform": "PC", "type": "engine-remake", "repo": "OpenRCT2/OpenRCT2", "release": "v0.5.6",
     "releases": 67}]}


class DecompGamesTests(Isolated):
    def test_parsed_and_filtered(self):
        got = {r.id: r for r in rc.parse_catalog(DECOMP, "src")}
        self.assertEqual(set(got), {"zelda64recomp-zelda64recomp", "harbourmasters-shipwright", "tgp482-black", "o-prerelease", "o-pc"})
        z = got["zelda64recomp-zelda64recomp"]
        self.assertEqual((z.name, z.game, z.system, z.repo, z.source), ("Zelda64Recomp", "The Legend of Zelda: Majora's Mask", "Nintendo 64", "Zelda64Recomp/Zelda64Recomp", "src"))
        self.assertEqual(z.tags, ("Recomp",))
        self.assertIn("ultrawide", z.description)  # the curator's note beats the repo blurb
        self.assertEqual(got["harbourmasters-shipwright"].system, "Nintendo 64")  # first of "N64 / GameCube"
        self.assertEqual(got["harbourmasters-shipwright"].website, "https://shipofharkinian.com")
        b = got["tgp482-black"]
        self.assertEqual((b.name, b.game, b.system, b.discord, b.website), ("BLACK XBERecomp", "Black", "Xbox", "https://discord.gg/8dAn4ZSsap", ""))
        self.assertEqual(got["o-pc"].system, "PC")

    def test_community_list_is_not_a_managed_source_and_curation_defaults_on(self):
        s = rc.Store(self.tmp / "s.json")
        self.assertEqual(s.sources(), [])  # the community list is built in, not a source the person manages
        self.assertEqual(s.curation(), "curated")
        s.set_curation("all")
        self.assertEqual(rc.Store(self.tmp / "s.json").curation(), "all")
        s.set_curation("nonsense")
        self.assertEqual(s.curation(), "curated")

    def test_loaded_through_the_source_and_curated_entries_win(self):
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps(DECOMP).encode()):
            cat = {r.id: r for r in rc.build_catalog([], curation="all")}  # the list is built in: no source needed
        self.assertEqual(cat["2ship2harkinian"].source, "")
        self.assertIn("ship-of-harkinian", cat)  # bundled, same repo as the list's entry
        self.assertNotIn("harbourmasters-shipwright", cat)
        self.assertEqual(cat["tgp482-black"].source, rc.DECOMP_GAMES_LABEL)

    def test_apostrophes_and_small_words_do_not_stop_a_library_match(self):
        r = rc.parse_catalog(DECOMP)[0]
        p = self.tmp / "Legend of Zelda, The - Majoras Mask (USA).z64"
        p.write_bytes(b"x")
        self.assertEqual(rc.match_library([r], [lib(p.name, "Nintendo 64", p)])[r.id].status, "likely")
        q = self.tmp / "Zelda - Ocarina of Time.z64"
        q.write_bytes(b"x")
        self.assertEqual(rc.match_library([r], [lib(q.name, "Nintendo 64", q)]), {})


NOW = 1793600000.0  # a fixed "today" (2026-11-01) so the tests don't age


def entry(i, game, system="Xbox 360", stars=100, updated="2026-10-01", score=4.0, **kw):
    return {"id": i, "title": game + (" (" + kw.pop("proj") + ")" if "proj" in kw else ""), "platform": system, "type": "static-recomp",
            "repo": f"o/{i}", "release": "v1", "releases": 1, "stars": stars, "last_commit": updated + "T00:00:00Z", "score": score}


class CurationTests(Isolated):
    def parse(self, *games):
        return rc.parse_catalog({"games": list(games)}, "list")

    def test_active_or_popular_kept_the_rest_dropped_and_stale_popular_tagged(self):
        rs = self.parse(entry("fresh", "A", stars=40, updated="2026-09-01"),
                        entry("tiny", "B", stars=5, updated="2026-10-30"),  # active but nobody's looked at it
                        entry("stale", "C", stars=200, updated="2025-01-01"),  # quiet and not popular
                        entry("legend", "D", stars=5000, updated="2023-01-01"))  # quiet but popular
        got = {r.id: r for r in rc.curate(rs, NOW)}
        self.assertEqual(set(got), {"fresh", "legend"})
        self.assertNotIn("Inactive", got["fresh"].tags)
        self.assertIn("Inactive", got["legend"].tags)

    def test_entries_without_activity_data_are_left_alone(self):
        q = rc.parse_catalog(QUIVER)
        self.assertEqual(len(rc.curate(q, NOW)), len(q))

    def test_one_project_per_game_best_first_others_named(self):
        data = {"games": [entry("a", "Army of Two", stars=136, score=4.15), entry("b", "Army of Two", stars=99, score=4.15),
                          entry("c", "Army of Two", stars=500, score=4.30), entry("x", "Army of Two", system="PS3", stars=300, score=4.0),
                          entry("m", "Burnout Revenge", stars=300)]}
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps(data).encode()), mock.patch.object(rc.time, "time", lambda: NOW):
            cat = {r.id: r for r in rc.build_catalog([])}
        self.assertEqual({"c", "x", "m"} - set(cat), set())
        self.assertNotIn("a", cat)
        self.assertNotIn("b", cat)  # same game and console as c: folded in
        self.assertEqual(sorted(n for n, _repo in cat["c"].others), ["a", "b"])
        self.assertIn("x", cat)  # the same game on another console is a different project
        self.assertEqual(cat["c"].others[0][1].split("/")[0], "o")

    def test_bundled_entries_always_kept_and_absorb_duplicates_of_their_game(self):
        same = entry("harbourmasters-shipwright", "The Legend of Zelda: Ocarina of Time", system="N64")
        same["repo"] = "HarbourMasters/Shipwright"  # the bundled project itself, as the list knows it
        data = {"games": [entry("other-oot", "The Legend of Zelda: Ocarina of Time", system="N64", stars=3000, score=4.9), same]}
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps(data).encode()), mock.patch.object(rc.time, "time", lambda: NOW):
            cat = {r.id: r for r in rc.build_catalog([])}
        self.assertIn("ship-of-harkinian", cat)
        self.assertNotIn("other-oot", cat)
        self.assertEqual([n for n, _r in cat["ship-of-harkinian"].others], ["other oot"])  # its own listing is not "another project"
        self.assertIn("2ship2harkinian", cat)
        self.assertIn("zelda64recomp", cat)  # two bundled projects for one game both stay

    def test_all_mode_lists_everything(self):
        data = {"games": [entry("a", "Army of Two", stars=2), entry("b", "Army of Two", stars=1, updated="2019-01-01")]}
        with mock.patch.object(rc, "_get", lambda *a, **k: json.dumps(data).encode()):
            cat = {r.id for r in rc.build_catalog([], curation="all")}
        self.assertTrue({"a", "b"} <= cat)


PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (300).to_bytes(4, "big") + (420).to_bytes(4, "big") + b"0" * 2000  # a portrait 300x420


class LaunchBoxParseTests(unittest.TestCase):
    GUID = lambda self, c: "-".join(c * n for n in (8, 4, 4, 4, 12))  # noqa: E731

    def test_search_checks_the_title_then_console_then_fewest_extra_words(self):
        gap = "." * 900
        page = (f'<a href="/games/details/1-the-legend-of-zelda-twilight-princess">Z</a> Nintendo Wii {gap}'
                f'<a href="/games/details/2-the-legend-of-zelda-twilight-princess-multiplayer">Z</a> Nintendo GameCube {gap}'
                f'<a href="/games/details/3-the-legend-of-zelda-twilight-princess">Z</a> Nintendo GameCube {gap}'
                f'<a href="/games/details/4-shadows-of-eldoria">S</a> Nintendo GameCube')
        self.assertEqual(rc._lb_game_ids(page, "The Legend of Zelda: Twilight Princess", "Nintendo GameCube"), ["3", "2", "1"])  # 4: a different game
        self.assertEqual(rc._lb_game_ids(page, "The Legend of Zelda: Twilight Princess", "Atari 2600"), ["1", "3", "2"])

    def test_apostrophes_and_hyphens_do_not_break_title_match(self):
        page = '<a href="/games/details/9-the-legend-of-zelda-majoras-mask">x</a> Nintendo 64'
        self.assertEqual(rc._lb_game_ids(page, "The Legend of Zelda: Majora's Mask", "Nintendo 64"), ["9"])
        page = '<a href="/games/details/7-banjo-kazooie">x</a>'
        self.assertEqual(rc._lb_game_ids(page, "Banjo-Kazooie", "Nintendo 64"), ["7"])
        self.assertEqual(rc._lb_game_ids("nothing", "Banjo-Kazooie", "Nintendo 64"), [])

    def test_posters_ranked_box_front_then_poster_and_others_ignored(self):
        a, b, c = self.GUID("a"), self.GUID("b"), self.GUID("c")
        gap = "." * 900
        page = (f'<img src="https://images.launchbox-app.com/{a}.jpg"> Screenshot - Gameplay {gap}'
                f'<img src="https://images.launchbox-app.com/{b}.png"> Box - Front {gap}'
                f'<img src="https://images.launchbox-app.com/{c}.jpg"> Poster')
        self.assertEqual(rc._lb_posters(page), [f"https://images.launchbox-app.com/{b}.png", f"https://images.launchbox-app.com/{c}.jpg"])
        self.assertEqual(rc._lb_posters("<img> Clear Logo"), [])

    def test_box_then_reconstructed_box_then_flyer_and_regions_in_the_chosen_order(self):
        g = lambda c: f"https://images.launchbox-app.com/{self.GUID(c)}.jpg"  # noqa: E731
        img = lambda c, alt: f'<img src="{g(c)}" alt="G - {alt}">'  # noqa: E731
        page = (img("a", "Advertisement Flyer - Front (Europe) - 900x1400") + img("b", "Box - Front (North America) - 1000x1000")
                + img("c", "Box - Front (Europe) - 1000x1000") + img("d", "Box - Front - Reconstructed (Japan) - 1000x1000")
                + img("e", "Box - Front (Japan) - 1000x1000"))
        try:
            rc.set_cover_regions(["Europe", "North America", "Japan", "Asia"])
            self.assertEqual(rc._lb_posters(page), [g(x) for x in "cbeda"])
            rc.set_cover_regions(["Japan", "Asia", "North America", "Europe"])
            self.assertEqual(rc._lb_posters(page), [g(x) for x in "ebcda"])
        finally:
            rc.set_cover_regions(rc.COVER_REGIONS)

    def test_fan_made_boxes_spines_and_backs_are_never_covers(self):
        g = lambda c: f"https://images.launchbox-app.com/{self.GUID(c)}.jpg"  # noqa: E731
        alt = lambda c, a: f'<img src="{g(c)}" alt="G - {a}">'  # noqa: E731
        page = (alt("a", "Fanart - Box - Front (Europe) - 1000x1000") + alt("b", "Box - Spine (Europe) - 100x1000")
                + alt("d", "Box - Back (Europe) - 1000x1000") + alt("c", "Box - Front (Japan) - 1000x1000"))
        self.assertEqual(rc._lb_posters(page), [g("c")])
        head = lambda c, n: f'<h3>{n}</h3><img src="{g(c)}">'  # noqa: E731  (no alt text: the heading names the picture)
        self.assertEqual(rc._lb_posters(head("a", "Fanart - Box - Front") + head("b", "Box - Spine") + head("c", "Box - Front")), [g("c")])

    def test_a_region_left_out_of_the_order_follows_the_others(self):
        try:
            rc.set_cover_regions(["Japan"])
            self.assertEqual(rc.cover_regions(), ["Japan", "Europe", "North America", "Asia"])
        finally:
            rc.set_cover_regions(rc.COVER_REGIONS)


    def test_image_size_and_portrait(self):
        import struct
        png = lambda w, h: b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"0" * 2000  # noqa: E731
        self.assertEqual(rc.image_size(png(300, 420)), (300, 420))
        self.assertTrue(rc.is_portrait(png(300, 420)))
        self.assertFalse(rc.is_portrait(png(420, 300)))
        self.assertFalse(rc.is_portrait(png(300, 300)))
        jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"0" * 14 + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 500, 350) + b"0" * 50
        self.assertEqual(rc.image_size(jpg), (350, 500))
        self.assertTrue(rc.is_portrait(b"RIFF" + b"0" * 100))  # unreadable shape: benefit of the doubt

    def test_console_names_map_to_launchbox_names(self):
        self.assertEqual(rc.LB_PLATFORMS["GameCube"], "Nintendo GameCube")


class CoverTests(Isolated):
    def test_a_box_front_beats_a_poster_whatever_its_shape_and_the_poster_is_the_fallback(self):
        import struct
        png = lambda w, h: b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"0" * 2000  # noqa: E731
        guid = lambda c: "-".join(c * n for n in (8, 4, 4, 4, 12))  # noqa: E731
        box, poster = f"https://images.launchbox-app.com/{guid('b')}.jpg", f"https://images.launchbox-app.com/{guid('c')}.jpg"
        pages = {rc._LB_SEARCH + "The%20Game": b'<a href="/games/details/5-the-game">x</a> Nintendo 64',
                 rc._LB_IMAGES + "5": f'<img src="{box}"> Box - Front {"." * 900}<img src="{poster}"> Poster'.encode(),
                 rc._LB_DETAIL + "5": b"<html></html>"}
        shapes = {box: png(420, 300), poster: png(300, 420)}

        def fake(url, *a, **k):
            if url in pages:
                return pages[url]
            if url in shapes:
                return shapes[url]
            raise rc.urllib.error.URLError("nope")
        with mock.patch.object(rc, "_get", fake):
            got = rc.fetch_cover(recomp(id="p1"))
        self.assertEqual(rc.image_size(got.read_bytes()), (420, 300))  # the landscape box front wins: boxes are wide on some consoles
        shapes[box] = b"junk"  # no box front scan that loads: the poster is the fallback
        with mock.patch.object(rc, "_get", fake):
            got = rc.fetch_cover(recomp(id="p2"))
        self.assertEqual(rc.image_size(got.read_bytes()), (300, 420))

    def test_first_working_source_wins_and_is_cached(self):
        r = recomp(cover="https://x/cover.png")
        calls = []

        def fake(url, *a, **k):
            calls.append(url)
            return PNG
        with mock.patch.object(rc, "_get", fake):
            p = rc.fetch_cover(r)
        self.assertEqual(p.suffix, ".png")
        self.assertEqual(calls[-1], "https://x/cover.png")  # LaunchBox was asked first, found nothing usable
        with mock.patch.object(rc, "_get", side_effect=AssertionError):
            self.assertEqual(rc.fetch_cover(r), p)  # served from disk

    def test_launchbox_search_images_then_details_picture(self):
        r = recomp()
        pages = {
            rc._LB_SEARCH + "The%20Game": b'<a href="/games/details/99-other-thing">Other</a> Nintendo 64 ' + b"." * 900
                                          + b'<a href="/games/details/123-the-game">x</a> Nintendo 64',
            rc._LB_IMAGES + "123": b"<html>no pictures</html>",
            rc._LB_DETAIL + "123": b'<meta property="og:image" content="https://images.launchbox-app.com/abc.jpg">',
            "https://images.launchbox-app.com/abc.jpg": PNG,
        }

        def fake(url, *a, **k):
            if url in pages:
                return pages[url]
            raise rc.urllib.error.URLError("nope")
        with mock.patch.object(rc, "_get", fake):
            self.assertIsNotNone(rc.fetch_cover(r))

    def _console_pages(self, entries: dict[str, str]) -> dict:
        """A search for 'The Game' that finds one entry per id (id -> its console's LaunchBox name), each with a picture of its own."""
        links = b"".join(b'<a href="/games/details/%s-the-game">x</a> ' % gid.encode() + b"." * 700 for gid in entries)
        pages = {rc._LB_SEARCH + "The%20Game": links}
        for gid, plat in entries.items():
            slug = plat.lower().replace(" ", "-")
            pages[rc._LB_IMAGES + gid] = b"<html>no pictures</html>"
            pages[rc._LB_DETAIL + gid] = (f'<h1>The Game</h1><a href="/platforms/games/9-{slug}">{plat}</a>'
                                          f'<meta property="og:image" content="https://images.launchbox-app.com/{gid}.jpg">').encode()
        return pages

    @staticmethod
    def _serve(pages: dict):
        def fake(url, *a, **k):
            if url in pages:
                return pages[url]
            raise rc.urllib.error.URLError("nope")
        return fake

    def test_a_box_from_another_console_is_never_the_poster(self):
        pages = self._console_pages({"1": "Sony Playstation 3"})
        with mock.patch.object(rc, "_get", self._serve(pages)):
            self.assertEqual(rc.launchbox_covers(recomp(system="Xbox 360")), [])  # only the PS3 entry exists: no PS3 case on the Xbox 360 version
            self.assertEqual(rc.launchbox_covers(recomp(system="PC")), [])  # nor on the PC one
            self.assertEqual(rc.launchbox_covers(recomp(system="PlayStation 3")), ["https://images.launchbox-app.com/1.jpg"])

    def test_the_entry_on_the_right_console_is_found_among_several(self):
        pages = self._console_pages({"1": "Sony Playstation 3", "2": "Microsoft Xbox 360", "3": "Windows"})
        with mock.patch.object(rc, "_get", self._serve(pages)):
            self.assertEqual(rc.launchbox_covers(recomp(system="Xbox 360")), ["https://images.launchbox-app.com/2.jpg"])
            self.assertEqual(rc.launchbox_covers(recomp(system="PC")), ["https://images.launchbox-app.com/3.jpg"])
            self.assertEqual(rc.launchbox_covers(recomp(system="PlayStation 3")), ["https://images.launchbox-app.com/1.jpg"])

    def test_an_entry_that_was_picked_is_trusted_whatever_console_it_says(self):
        pages = self._console_pages({"1": "Sony Playstation 3"})
        with mock.patch.object(rc, "_get", self._serve(pages)):
            self.assertEqual(rc.launchbox_covers(recomp(system="Xbox 360", launchbox_id="1")), ["https://images.launchbox-app.com/1.jpg"])

    def test_pc_and_dos_have_launchbox_names_and_an_unknown_system_has_none(self):
        self.assertEqual((rc.lb_platform("PC"), rc.lb_platform("DOS"), rc.lb_platform("Xbox 360")), ("Windows", "MS-DOS", "Microsoft Xbox 360"))
        self.assertEqual((rc.lb_platform(rc.UNKNOWN_SYSTEM), rc.lb_platform("")), ("", ""))
        self.assertEqual(rc.lb_platform("Atari 2600"), "Atari 2600")  # (no entry: as it is)

    def test_posters_found_before_boxes_were_chosen_by_console_are_looked_for_again_once(self):
        d = rc.root() / "posters-v3"
        d.mkdir(parents=True)
        for name, src in (("found", "other"), ("mine", "custom"), ("sgdb", "steamgriddb"), ("server", "romm"), ("kept", "steamgriddb-miss")):
            (d / f"{name}.jpg").write_bytes(b"x")
            (d / f"{name}.src").write_text(src)
        rc.art_dir()
        self.assertEqual(sorted(p.name for p in d.glob("*.jpg")), ["mine.jpg", "server.jpg", "sgdb.jpg"])  # the ones that were found by themselves are gone
        (d / "later.jpg").write_bytes(b"x")
        (d / "later.src").write_text("other")
        rc.art_dir()
        self.assertTrue((d / "later.jpg").exists())  # and it is only done once

    def test_no_readme_or_avatar_fallback_a_missing_poster_means_placeholder(self):
        r = recomp(id="h")
        asked = []

        def fake(url, *a, **k):
            asked.append(url)
            raise rc.urllib.error.URLError("nope")
        with mock.patch.object(rc, "_get", fake):
            self.assertIsNone(rc.fetch_cover(r))
        self.assertFalse([u for u in asked if "readme" in u or u.endswith(".png?size=400")])

    def test_nothing_found_is_remembered_for_a_week(self):
        r = recomp(id="z")
        with mock.patch.object(rc, "_get", side_effect=rc.urllib.error.URLError("down")):
            self.assertIsNone(rc.fetch_cover(r))
        with mock.patch.object(rc, "_get", side_effect=AssertionError("should not search again")):
            self.assertIsNone(rc.fetch_cover(r))

    def test_non_images_are_rejected(self):
        r = recomp(id="n", cover="https://x/c")
        with mock.patch.object(rc, "_get", lambda *a, **k: b"<html>" + b"x" * 3000):
            self.assertIsNone(rc.fetch_cover(r))


class SteamGridDBTests(Isolated):
    def png(self, w, h):
        return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"0" * 2000

    def api(self, grids_by_id=None, calls=None):
        grids_by_id = grids_by_id if grids_by_id is not None else {7: [{"url": "https://cdn.sgdb/low.png", "score": 1}, {"url": "https://cdn.sgdb/top.png", "score": 9}]}

        def fake(url, token="", accept="", timeout=20):
            if calls is not None:
                calls.append((url, token))
            if "/search/autocomplete/" in url:
                return json.dumps({"success": True, "data": [
                    {"id": 8, "name": "The Game Deluxe Edition Remastered", "verified": True},
                    {"id": 7, "name": "The Game", "verified": True},
                    {"id": 6, "name": "Other Thing", "verified": True}]}).encode()
            if "/grids/game/" in url:
                gid = int(url.split("/grids/game/")[1].split("?")[0])
                return json.dumps({"success": True, "data": grids_by_id.get(gid, [])}).encode()
            if url == "https://cdn.sgdb/top.png":
                return self.png(600, 900)
            if url == "https://cdn.sgdb/low.png":
                return self.png(600, 900)
            if url.startswith(rc._LB_SEARCH):
                return b"<html>nothing</html>"
            raise rc.urllib.error.URLError("nope")
        return fake

    def test_title_checked_plainest_game_best_score_and_key_sent(self):
        calls = []
        with mock.patch.object(rc, "_get", self.api(calls=calls)):
            urls = rc.sgdb_posters(recomp(), "KEY")
        self.assertEqual(urls, ["https://cdn.sgdb/top.png", "https://cdn.sgdb/low.png"])
        grid_call = next(u for u, _t in calls if "/grids/game/" in u)
        self.assertIn("/grids/game/7?", grid_call)  # "The Game", not "...Deluxe Edition", not "Other Thing"
        self.assertIn("dimensions=600x900", grid_call)
        self.assertTrue(all(t == "KEY" for u, t in calls if "steamgriddb" in u))

    def test_fetch_cover_prefers_steamgriddb_and_skips_launchbox(self):
        calls = []
        with mock.patch.object(rc, "_get", self.api(calls=calls)):
            p = rc.fetch_cover(recomp(), sgdb_key="KEY")
        self.assertEqual(rc.image_size(p.read_bytes()), (600, 900))
        self.assertEqual(rc.cover_source(recomp()), "steamgriddb")
        self.assertFalse([u for u, _t in calls if "launchbox" in u])

    def test_no_key_never_calls_steamgriddb(self):
        calls = []
        with mock.patch.object(rc, "_get", self.api(calls=calls)):
            rc.fetch_cover(recomp(id="nokey"))
        self.assertFalse([u for u, _t in calls if "steamgriddb.com" in u])

    def test_adding_a_key_upgrades_an_older_poster_and_a_miss_keeps_it(self):
        r = recomp(id="up")
        with mock.patch.object(rc, "_get", self.api(grids_by_id={})):
            old = rc.art_dir() / "up.png"
            old.write_bytes(self.png(300, 420))
            rc._src_file(r).write_text("other")
            self.assertFalse(rc.cover_settled(r, "KEY"))
            self.assertTrue(rc.cover_settled(r, ""))
            self.assertEqual(rc.fetch_cover(r, sgdb_key="KEY"), old)  # SteamGridDB has nothing: keep the old one
            self.assertEqual(rc.cover_source(r), "steamgriddb-miss")
            self.assertTrue(rc.cover_settled(r, "KEY"))  # and it isn't asked again
        r2 = recomp(id="up2")
        (rc.art_dir() / "up2.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 2000)
        with mock.patch.object(rc, "_get", self.api()):
            new = rc.fetch_cover(r2, sgdb_key="KEY")
        self.assertEqual(rc.image_size(new.read_bytes()), (600, 900))
        self.assertEqual([p.suffix for p in rc.art_dir().glob("up2.*") if p.suffix != ".src"], [".png"])  # old file replaced

    def test_key_test_messages(self):
        with mock.patch.object(rc, "_get", lambda *a, **k: b'{"success": true, "data": []}'):
            self.assertEqual(rc.sgdb_test("k"), "")
        with mock.patch.object(rc, "_get", side_effect=rc.urllib.error.HTTPError("u", 401, "x", {}, None)):
            self.assertIn("rejected", rc.sgdb_test("bad"))
        with mock.patch.object(rc, "_get", side_effect=rc.urllib.error.URLError("down")):
            self.assertIn("reach", rc.sgdb_test("k"))

    def test_store_keeps_key(self):
        s = rc.Store(self.tmp / "s.json")
        s.set_sgdb_key("  abc ")
        self.assertEqual(rc.Store(self.tmp / "s.json").sgdb_key(), "abc")


class ChosenCoverTests(Isolated):
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 2000

    def test_a_picture_is_checked_before_it_is_kept(self):
        self.assertEqual(rc.check_cover_bytes(self.PNG), self.PNG)
        for bad in (b"not a picture" * 200, b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 2000, self.PNG + b"\x00" * rc.MAX_ART_BYTES):
            with self.assertRaises(rc.RecompError):
                rc.check_cover_bytes(bad)

    def test_a_chosen_cover_is_final_and_a_removed_one_stays_away(self):
        r = recomp(id="mine")
        path = rc.set_cover("mine", self.PNG)
        self.assertEqual(rc.cached_cover(r), path)
        self.assertEqual(rc.cover_source(r), "custom")
        self.assertTrue(rc.cover_settled(r, "KEY"))  # a SteamGridDB key does not swap it for another poster
        with mock.patch.object(rc, "_image", side_effect=AssertionError("must not look anything up")):
            self.assertEqual(rc.fetch_cover(r, sgdb_key="KEY"), path)
        rc.clear_cover("mine")
        self.assertIsNone(rc.cached_cover(r))
        self.assertTrue(rc.cover_settled(r, "KEY"))
        with mock.patch.object(rc, "_image", side_effect=AssertionError("must not look anything up")):
            self.assertIsNone(rc.fetch_cover(r, sgdb_key="KEY"))
        rc.set_cover("mine", self.PNG)  # choosing again brings it back
        self.assertIsNotNone(rc.cached_cover(r))

    def test_sgdb_search_lists_games_and_posters_best_first(self):
        def fake(path, key):
            if path.startswith("/search/autocomplete/"):
                return [{"id": 7, "name": "Zelda", "verified": True}, {"id": "x", "name": "odd"}]
            return [{"url": "https://cdn/low.png", "thumb": "https://cdn/low_t.png", "score": 1}, {"url": "https://cdn/top.png", "score": 9, "author": {"name": "Ann"}}]

        with mock.patch.object(rc, "_sgdb", fake):
            self.assertEqual(rc.sgdb_games("zelda", "K"), [{"id": 7, "name": "Zelda", "verified": True}])
            self.assertEqual(rc.sgdb_games("  ", "K"), [])
            grids = rc.sgdb_grids(7, "K")
        self.assertEqual([g["url"] for g in grids], ["https://cdn/top.png", "https://cdn/low.png"])
        self.assertEqual((grids[0]["thumb"], grids[0]["author"], grids[1]["thumb"]), ("https://cdn/top.png", "Ann", "https://cdn/low_t.png"))


class RecompsFolderTests(InstallTests):
    """The Recomps folder, finding installs the person already has, and linking one by hand."""

    def setUp(self) -> None:
        super().setUp()
        self.store = rc.Store(self.tmp / "state.json")
        self.lib = self.tmp / "My Recomps"
        self.lib.mkdir()

    def program(self, *parts: str) -> Path:
        p = self.lib.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"MZ")
        return p

    def test_the_folder_is_remembered(self):
        self.assertIsNone(rc.recomps_root(self.store))
        rc.set_recomps_root(self.store, self.lib)
        self.assertEqual(rc.recomps_root(rc.Store(self.tmp / "state.json")), self.lib)  # survives a restart
        rc.set_recomps_root(self.store, None)
        self.assertIsNone(rc.recomps_root(self.store))

    def test_a_fresh_install_goes_into_the_chosen_folder_and_an_update_stays_there(self):
        rc.set_recomps_root(self.store, self.lib)
        _s, inst, _ = self.run_install(make_zip({"Game.exe": b"MZ-v1"}), recomp())
        self.assertEqual(Path(inst.folder), self.lib / "Game Port")
        self.store.load()  # (run_install used a store of its own)
        rc.set_recomps_root(self.store, self.tmp / "elsewhere")  # choosing another folder doesn't move what is installed
        _s, inst2, _ = self.run_install(make_zip({"Game.exe": b"MZ-v2"}), recomp(), tag="v2")
        self.assertEqual(inst2.folder, inst.folder)

    def test_uninstall_removes_a_managed_install_even_after_the_folder_changed(self):
        rc.set_recomps_root(self.store, self.lib)
        _s, inst, _ = self.run_install(make_zip({"Game.exe": b"MZ"}), recomp())
        self.store.load()  # (run_install used a store of its own)
        rc.set_recomps_root(self.store, self.tmp / "elsewhere")
        store = rc.Store(self.tmp / "state.json")
        self.assertEqual(rc.uninstall(store, recomp()), "Uninstalled.")
        self.assertFalse(Path(inst.folder).exists())
        self.assertTrue(self.lib.is_dir())  # the folder itself is never removed
        self.assertIsNone(store.installed("g"))

    def test_uninstall_never_deletes_the_folder_it_was_pointed_at(self):
        rc.set_recomps_root(self.store, self.lib)
        self.store.set_installed(rc.Installed("g", "v1", str(self.lib), "Game.exe"))
        self.program("Game.exe")
        rc.uninstall(self.store, recomp())
        self.assertTrue((self.lib / "Game.exe").exists())

    def test_scan_finds_folders_and_loose_programs_named_like_a_project(self):
        self.program("Game Port-v1.2.0", "GamePort.exe")
        other = recomp(id="other", name="Other Thing", repo="o/other")
        self.program("OtherThing.exe")
        self.program("Unrelated", "Tool.exe")
        rc.set_recomps_root(self.store, self.lib)
        found = rc.scan_all(self.store, [recomp(), other], "windows")
        self.assertEqual(set(found), {"g", "other"})
        self.assertEqual((found["g"].linked, found["g"].exe, found["g"].version), ("folder", "GamePort.exe", "1.2.0"))
        self.assertEqual((found["other"].linked, found["other"].exe), ("file", "OtherThing.exe"))

    def test_scan_does_nothing_without_a_folder_and_skips_other_platforms(self):
        self.program("Game Port", "GamePort.exe")
        self.assertEqual(rc.scan_all(self.store, [recomp()], "windows"), {})
        rc.set_recomps_root(self.store, self.lib)
        self.assertEqual(rc.scan_all(self.store, [recomp(platforms=("linux",))], "windows"), {})

    def test_apply_scan_links_new_finds_and_keeps_what_is_already_installed(self):
        self.program("Game Port", "GamePort.exe")
        rc.set_recomps_root(self.store, self.lib)
        found = rc.scan_all(self.store, [recomp()], "windows")
        self.assertEqual(rc.apply_scan(self.store, found), ["g"])
        inst = self.store.installed("g")
        self.assertEqual((inst.linked, inst.folder), ("folder", str(self.lib / "Game Port")))
        self.assertEqual(rc.apply_scan(self.store, found), [])  # nothing new the second time
        self.store.set_installed(rc.Installed("g", "v9", str(self.tmp / "managed"), "G.exe", linked=""))
        self.assertEqual(rc.apply_scan(self.store, found), ["g"])  # its files are gone, so the find replaces it

    def test_link_a_folder_or_a_program_by_hand(self):
        exe = self.program("Mine", "GamePort.exe")
        got = rc.link(self.store, recomp(), exe.parent, "windows")
        self.assertEqual((got.linked, got.exe), ("folder", "GamePort.exe"))
        self.assertEqual(self.store.installed("g").linked, "folder")
        got = rc.link(self.store, recomp(), exe, "windows")  # the program itself
        self.assertEqual((got.folder, got.exe), (str(exe.parent), "GamePort.exe"))
        with self.assertRaises(rc.RecompError):
            rc.link(self.store, recomp(), self.lib / "nope", "windows")
        (self.lib / "Empty").mkdir()
        with self.assertRaises(rc.RecompError):
            rc.link(self.store, recomp(), self.lib / "Empty", "windows")

    def test_a_program_loose_in_the_shared_folder_is_linked_as_a_file(self):
        rc.set_recomps_root(self.store, self.lib)
        exe = self.program("GamePort.exe")
        self.assertEqual(rc.link(self.store, recomp(), exe, "windows").linked, "file")

    def test_one_program_is_one_project(self):
        exe = self.program("Mine", "GamePort.exe")
        rc.link(self.store, recomp(), exe, "windows")
        got = rc.link(self.store, recomp(id="h", name="Other Port", repo="o/h"), exe, "windows")
        self.assertEqual(got.released, ("g",))  # the first let go: the person said what it is
        self.assertIsNone(self.store.installed("g"))
        self.store.set_installed(rc.Installed("m", "v1", str(self.lib / "Managed"), "M.exe"))  # Distill's own copy is never taken over
        with self.assertRaises(rc.RecompError):
            rc.link(self.store, recomp(id="z", name="Zed", repo="o/z"), self.program("Managed", "M.exe"), "windows")

    def test_removing_a_linked_project_leaves_its_files(self):
        exe = self.program("Mine", "GamePort.exe")
        rc.link(self.store, recomp(), exe.parent, "windows")
        self.assertIn("left where they are", rc.uninstall(self.store, recomp()))
        self.assertTrue(exe.exists())
        self.assertIsNone(self.store.installed("g"))

    def test_updating_a_linked_folder_installs_in_place_and_keeps_the_players_files(self):
        exe = self.program("Mine", "GamePort.exe")
        (exe.parent / "saves").mkdir()
        (exe.parent / "saves" / "a.sav").write_bytes(b"progress")
        rc.link(self.store, recomp(), exe.parent, "windows")
        _s, inst, _ = self.run_install(make_zip({"GamePort.exe": b"MZ-new"}), recomp(), tag="v2")
        self.assertEqual(Path(inst.folder), exe.parent)
        self.assertEqual(exe.read_bytes(), b"MZ-new")
        self.assertEqual((exe.parent / "saves" / "a.sav").read_bytes(), b"progress")

    def test_a_program_sharing_a_folder_is_not_updated_and_nothing_is_downloaded(self):
        rc.set_recomps_root(self.store, self.lib)
        exe = self.program("GamePort.exe")
        rc.link(self.store, recomp(), exe, "windows")
        with mock.patch.object(rc.urllib.request, "urlopen", side_effect=AssertionError("downloaded")):
            with self.assertRaises(rc.RecompError):
                rc.Installer(self.store).install(recomp(), rc.Release("v2", "v2", "", "", False, "", (asset("a.zip"),)), asset("a.zip"))
        self.assertEqual(exe.read_bytes(), b"MZ")

    def test_an_unknown_version_is_never_called_out_of_date(self):
        known = rc.Installed("g", "v1.0", "f", "g.exe")
        self.assertTrue(rc.update_available(known, "v1.1"))
        self.assertFalse(rc.update_available(rc.Installed("g", "", "f", "g.exe"), "v1.1"))
        self.assertFalse(rc.update_available(None, "v1.1"))


if __name__ == "__main__":
    unittest.main()


class WeightedScoreTests(unittest.TestCase):
    def mk(self, i, score, stars):
        return rc.Recomp(id=i, name=i, game=i, system="PC", repo=f"o/{i}", score=score, stars=stars)

    def test_same_score_more_stars_ranks_higher(self):
        cat = [self.mk("few", 4.8, 5), self.mk("many", 4.8, 2000), self.mk("avg", 4.0, 500)]
        w = rc.weighted_scores(cat)
        self.assertGreater(w["many"], w["few"])

    def test_many_stars_stays_near_own_score_and_few_pulled_to_average(self):
        cat = [self.mk("few", 4.8, 5), self.mk("many", 4.8, 5000)] + [self.mk(f"m{i}", 3.0, 300) for i in range(8)]
        w = rc.weighted_scores(cat)
        mean = sum(r.score for r in cat) / len(cat)
        self.assertAlmostEqual(w["many"], 4.8, delta=0.05)
        self.assertLess(abs(w["few"] - mean), abs(w["few"] - 4.8))  # nearer the average than its own score

    def test_unscored_is_zero_and_empty_is_safe(self):
        self.assertEqual(rc.weighted_scores([self.mk("x", 0.0, 900)])["x"], 0.0)
        self.assertEqual(rc.weighted_scores([]), {})


class GameFromDescriptionTests(unittest.TestCase):
    def test_titles_found_after_or_before_the_usual_words(self):
        for text, want in [("Open source re-implementation of SimCity 2000 in JavaScript", "SimCity 2000"),
                           ("An open-source Sim City 2000 clone", "Sim City 2000"),
                           ("Unofficial port of Transport Tycoon Deluxe to Linux", "Transport Tycoon Deluxe"),
                           ("Remake of the classic game Prince of Persia (1989)", "Prince of Persia"),
                           ("A Rust engine for Elder Scrolls: Daggerfall", "Elder Scrolls: Daggerfall"),
                           ("reimplementation of Rollercoaster Tycoon 2 written in C++", "Rollercoaster Tycoon 2")]:
            self.assertEqual(rc.game_from_description(text), want, text)

    def test_no_title_or_not_a_game_gives_nothing(self):
        for text in ("", "Written in C++ with SDL2", "port of Linux", "Based on Nintendo's decomp of the engine", "A port for the Switch"):
            self.assertEqual(rc.game_from_description(text), "", text)

    def test_resolve_only_replaces_a_name_that_is_not_a_game(self):
        self.assertEqual(rc.resolve_game("OpenSC2K", "Open source remake of SimCity 2000"), "SimCity 2000")
        self.assertEqual(rc.resolve_game("Super Mario 64", "port of Quake"), "Super Mario 64")  # a real, multi-word title stays
        self.assertEqual(rc.resolve_game("Doom", "source port of Doom"), "Doom")  # the description says the same game
        self.assertEqual(rc.resolve_game("Some Tool", "clone of Minesweeper", always=True), "Minesweeper")

    def test_catalog_entry_gets_the_game_and_keeps_the_project_name(self):
        data = {"games": [dict(entry("a", "OpenSC2K", system="PC"), type="source-port", note="Open source SimCity 2000 clone in JavaScript")]}
        (r,) = rc.parse_decomp_games(data)
        self.assertEqual((r.game, r.name), ("SimCity 2000", "OpenSC2K"))
        self.assertEqual(r.rom.names, (tuple(sorted(rc._sig_words("SimCity 2000"))),))  # the library check now looks for the right game too

    def test_search_result_with_the_letters_run_together_still_matches(self):
        page = '<a href="/games/details/55-simcity-2000">SimCity 2000</a><a href="/games/details/9-simcity-3000">x</a>'
        self.assertEqual(rc._lb_game_ids(page, "Sim City 2000", "windows"), ["55"])
        self.assertTrue(rc._names_game("Sim City 2000", "SimCity 2000"))
        self.assertFalse(rc._names_game("Doom", "Doomsday Machine"))


class TidyAndKindTests(unittest.TestCase):
    def test_platform_on_the_end_of_a_title_is_dropped(self):
        for text, want in [("Bloodborne for Windows", "Bloodborne"), ("Bloodborne on PC", "Bloodborne"), ("Resident Evil for the PC", "Resident Evil"),
                           ("Doom - Linux", "Doom"), ("Hunt for Red October", "Hunt for Red October"), ("Windows", "Windows"),
                           ("Mario Kart for Wii", "Mario Kart for Wii")]:
            self.assertEqual(rc.tidy_game(text), want, text)

    def test_catalog_title_is_tidied_but_project_name_kept(self):
        (r,) = rc.parse_decomp_games({"games": [dict(entry("b", "Bloodborne for Windows", system="PS4", proj="shadPS4"), type="static-recomp")]})
        self.assertEqual((r.game, r.name), ("Bloodborne", "shadPS4"))

    def test_kinds_come_from_the_tags(self):
        mk = lambda *tags: rc.Recomp(id="x", name="x", game="x", system="PC", repo="o/x", tags=tags)  # noqa: E731
        self.assertEqual(rc.kinds_of(mk("Recomp")), ("Static recompilation",))
        self.assertEqual(rc.kinds_of(mk("Decomp", "Source port")), ("Decompilation", "Source port"))
        self.assertEqual(rc.kinds_of(mk("Engine remake")), ("Engine remake",))
        self.assertEqual(rc.kinds_of(mk("Unverified")), ("Other",))
        self.assertEqual(rc.kinds_in([mk("Decomp"), mk("Unverified"), mk("Recomp")]), ["Static recompilation", "Decompilation", "Other"])

    def test_every_kind_the_list_gives_is_recognised(self):
        data = {"games": [dict(entry(k, "G" + k, system="PC"), type=k) for k in ("static-recomp", "source-port", "engine-remake", "decompilation")]}
        got = rc.parse_decomp_games(data)
        self.assertEqual({k for r in got for k in rc.kinds_of(r)}, {"Static recompilation", "Source port", "Engine remake", "Decompilation"})


class ProjectNamedTitleTests(unittest.TestCase):
    TOTK = "Static recompilation of The Legend of Zelda: Tears of the Kingdom to native Windows x86-64, with a Vulkan renderer. Game files not included."

    def test_the_game_keeps_its_leading_the(self):
        self.assertEqual(rc.game_from_description(self.TOTK), "The Legend of Zelda: Tears of the Kingdom")

    def test_a_title_that_says_recomp_is_a_project_name_not_a_game(self):
        self.assertEqual(rc.resolve_game("TotK PC Recomp", self.TOTK), "The Legend of Zelda: Tears of the Kingdom")
        self.assertEqual(rc.resolve_game("Super Mario 64", self.TOTK), "Super Mario 64")  # a real title with no project words stays

    def test_catalog_entry(self):
        data = {"games": [dict(entry("t", "TotK Recomp", system="Switch"), note=self.TOTK)]}
        (r,) = rc.parse_decomp_games(data)
        self.assertEqual((r.game, r.name), ("The Legend of Zelda: Tears of the Kingdom", "TotK Recomp"))


class BuiltinKeyTests(Isolated):
    def test_key_order_is_saved_then_built_in_then_environment(self):
        store = rc.Store(self.tmp / "k.json")
        with mock.patch.dict("os.environ", {"SGDB_API_KEY": "env"}), mock.patch.object(rc, "BUILTIN_SGDB_KEY", ""):
            self.assertEqual(store.sgdb_key(), "env")
            with mock.patch.object(rc, "BUILTIN_SGDB_KEY", "built-in"):
                self.assertEqual(store.sgdb_key(), "built-in")
                store.set_sgdb_key("  saved ")
                self.assertEqual(store.sgdb_key(), "saved")
                store.set_sgdb_key("")
                self.assertEqual(store.sgdb_key(), "built-in")


class OlderSavedKeyTests(Isolated):
    def test_a_key_an_older_version_saved_in_the_store_moves_to_the_api_keys_file(self):
        from distill import apikeys
        path = self.tmp / "old.json"
        path.write_text(json.dumps({"sgdb_key": " old "}))
        with mock.patch.object(rc, "BUILTIN_SGDB_KEY", ""), mock.patch.dict("os.environ", {}, clear=True):
            store = rc.Store(path)
            self.assertEqual(store.sgdb_key(), "old")
            self.assertEqual(apikeys.get("sgdb"), "old")
            self.assertNotIn("sgdb_key", json.loads(path.read_text()))
            store.set_sgdb_key("")  # clearing it really clears it: the old copy must not come back
            self.assertEqual(rc.Store(path).sgdb_key(), "")


class SgdbRateLimitTests(Isolated):
    def http(self, code, retry_after=None):
        hdrs = {"Retry-After": retry_after} if retry_after else {}
        return rc.urllib.error.HTTPError("u", code, "x", hdrs, None)

    def test_a_429_is_waited_out_then_succeeds(self):
        answers = [self.http(429, "1"), b'{"data": [{"id": 1}]}']

        def fake(*a, **k):
            r = answers.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch.object(rc, "_get", fake), mock.patch.object(rc.time, "sleep") as sl:
            self.assertEqual(rc._sgdb("/x", "K"), [{"id": 1}])
        sl.assert_called_once_with(1.0)

    def test_a_429_that_never_clears_is_busy_not_a_miss(self):
        with mock.patch.object(rc, "_get", side_effect=self.http(429)), mock.patch.object(rc.time, "sleep"):
            with self.assertRaises(rc.SgdbBusy):
                rc._sgdb("/x", "K")
            r = recomp(id="busy")
            with self.assertRaises(rc.SgdbBusy):
                rc.fetch_cover(r, sgdb_key="K")
        self.assertFalse((rc.art_dir() / "busy.none").exists())  # nothing remembered: it is asked about again
        self.assertNotEqual(rc.cover_source(r), "steamgriddb-miss")

    def test_other_errors_still_pass_through(self):
        with mock.patch.object(rc, "_get", side_effect=self.http(401)):
            with self.assertRaises(rc.urllib.error.HTTPError):
                rc._sgdb("/x", "K")
            self.assertIn("rejected", rc.sgdb_test("K"))


class PortedDescriptionTests(unittest.TestCase):
    def test_a_title_followed_by_ported_or_recompiled_is_the_game(self):
        for text, game in (("Halo: Combat Evolved ported to Windows", "Halo: Combat Evolved"),
                           ("Super Mario 64 recompiled for PC", "Super Mario 64"),
                           ("Ocarina of Time decompiled and ported to PC", "Ocarina of Time"),
                           ("Doom reimplemented in Rust", "Doom"),
                           ("A faithful PC port of Halo: Combat Evolved", "Halo: Combat Evolved"),
                           ("Halo: Combat Evolved (for original Xbox) ported to Windows, Linux and Android", "Halo: Combat Evolved"),
                           ("Wipeout [PS1] decompiled", "Wipeout")):
            self.assertEqual(rc.game_from_description(text), game, text)

    def test_the_project_name_is_replaced_by_that_game(self):
        self.assertEqual(rc.resolve_game("OpenCE", "Halo: Combat Evolved ported to Windows", always=True), "Halo: Combat Evolved")

    def test_things_that_are_not_games_are_not_taken_for_one(self):
        for text in ("Tools ported to Windows", "Fast native renderer written in Rust"):
            self.assertEqual(rc.game_from_description(text), "", text)


class CustomRecompTests(unittest.TestCase):
    """The player's own projects: checked, saved beside the app, listed with the rest, and editable."""

    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory(prefix="distill_custom_")
        self.addCleanup(td.cleanup)
        self.file = Path(td.name) / "mine.json"
        p = mock.patch.object(rc, "user_catalog", lambda: self.file)
        p.start()
        self.addCleanup(p.stop)

    def entry(self, **kw) -> dict:
        args = dict(repo="https://github.com/Someone/Cool-Recomp.git", name="Cool Recomp", game="Cool Game", system="Nintendo 64")
        return rc.custom_entry(**{**args, **kw})

    def test_a_minimal_entry_is_valid_and_loads_as_a_recomp(self):
        e = self.entry()
        self.assertEqual((e["id"], e["repo"], e["tags"]), ("custom-someone-cool-recomp", "Someone/Cool-Recomp", ["Recomp"]))
        self.assertNotIn("platforms", e)  # all three is the default: nothing written
        rc.save_user_entry(e)
        (got,) = rc.load_catalog([self.file])
        self.assertEqual((got.name, got.game, got.system, got.repo), ("Cool Recomp", "Cool Game", "Nintendo 64", "Someone/Cool-Recomp"))
        self.assertEqual(rc.kinds_of(got), ("Static recompilation",))

    def test_every_field_survives_the_round_trip(self):
        e = self.entry(kind="Source port", description="A port.", website="https://x.example", platforms=["windows", "linux"], setup="Needs a ROM.",
                       asset={"windows": r".*win.*\.zip", "macos": ""}, exe=r"Cool\.exe$", rom_names="cool game; cool game usa", rom_exts="z64 .N64",
                       rom_sha1="A" * 40, rom_note="Any region.", cover="https://x.example/c.png", rid="custom-keep")
        rc.save_user_entry(e)
        (got,) = rc.load_catalog([self.file])
        self.assertEqual((got.id, got.platforms, got.setup, got.exe), ("custom-keep", ("windows", "linux"), "Needs a ROM.", r"Cool\.exe$"))
        self.assertEqual(got.asset, {"windows": r".*win.*\.zip"})
        self.assertEqual((got.rom.names, got.rom.exts, got.rom.sha1), ((("cool", "game"), ("cool", "game", "usa")), (".z64", ".n64"), ("a" * 40,)))
        self.assertEqual(rc.kinds_of(got), ("Source port",))

    def test_bad_input_is_refused_in_plain_words(self):
        for kw, word in ((dict(repo="not a repo"), "GitHub"), (dict(name=" "), "name"), (dict(game=""), "game"), (dict(system=""), "console"),
                         (dict(website="ftp://x"), "website"), (dict(exe="("), "program"), (dict(asset={"windows": "["}), "Windows"),
                         (dict(rom_sha1="123"), "SHA-1")):
            with self.assertRaises(rc.RecompError, msg=kw) as cm:
                self.entry(**kw)
            self.assertIn(word, str(cm.exception))

    def test_saving_replaces_the_same_id_and_keeps_everything_else(self):
        self.file.write_text(json.dumps({"recomps": [{"id": "ship-of-harkinian", "name": "My override", "system": "Nintendo 64", "repo": "a/b"}]}))
        rc.save_user_entry(self.entry())
        rc.save_user_entry(self.entry(name="Renamed"))
        ids = {d["id"]: d["name"] for d in rc.read_user_entries()}
        self.assertEqual(ids, {"ship-of-harkinian": "My override", "custom-someone-cool-recomp": "Renamed"})

    def test_removing_only_removes_that_entry(self):
        rc.save_user_entry(self.entry())
        rc.save_user_entry(self.entry(repo="Other/Thing", name="Thing"))
        self.assertTrue(rc.remove_user_entry("custom-someone-cool-recomp"))
        self.assertFalse(rc.remove_user_entry("custom-someone-cool-recomp"))
        self.assertEqual([d["id"] for d in rc.read_user_entries()], ["custom-other-thing"])

    def test_the_page_catalog_lists_it_and_says_whose_it_is(self):
        rc.save_user_entry(self.entry())
        with mock.patch.object(rc, "fetch_source", return_value=[]):
            built = rc.build_catalog(builtin=False)
        mine = next(r for r in built if r.id == "custom-someone-cool-recomp")
        self.assertTrue(rc.is_custom(mine))
        self.assertEqual(mine.source, rc.CUSTOM_SOURCE)
        self.assertFalse(any(rc.is_custom(r) for r in built if r.id != mine.id))

    def test_a_broken_user_file_is_survivable(self):
        self.file.write_text("{not json")
        self.assertEqual(rc.read_user_entries(), [])
        rc.save_user_entry(self.entry())  # replaces it with a good one
        self.assertEqual(len(rc.read_user_entries()), 1)

    def facts(self, **kw) -> bytes:
        base = {"full_name": "Someone/Cool-Recomp", "name": "Cool-Recomp", "description": "Static recompilation of Cool Game for N64",
                "homepage": "https://cool.example", "stargazers_count": 321, "archived": False, "pushed_at": "2026-10-01T00:00:00Z",
                "topics": ["n64", "static-recompilation"]}
        return json.dumps({**base, **kw}).encode()

    def release(self, tag: str, *names: str, pre: bool = False) -> rc.Release:
        return rc.Release(tag, tag, "", "2026-10-02", pre, "https://x", tuple({"name": n, "size": 10, "url": f"https://x/{n}", "digest": ""} for n in names))

    def test_checking_a_repository_suggests_the_details_and_shows_the_downloads(self):
        rels = [self.release("v1.0", "CoolRecomp-windows-x64.zip", "CoolRecomp-linux-x64.tar.gz")]
        with mock.patch.object(rc, "_get", return_value=self.facts()), mock.patch.object(rc, "releases", return_value=rels):
            rep = rc.inspect_repo("github.com/someone/cool-recomp")
        self.assertTrue(rep.ok)
        self.assertEqual((rep.repo, rep.name, rep.kind, rep.system, rep.stars), ("Someone/Cool-Recomp", "Cool Recomp", "Static recompilation", "Nintendo 64", 321))
        self.assertEqual(set(rep.downloads), {"windows", "linux"})  # nothing for macOS: said, not hidden
        self.assertEqual(rep.release, "v1.0")

    def test_a_project_with_no_release_yet_can_still_be_added(self):
        with mock.patch.object(rc, "_get", return_value=self.facts()), \
                mock.patch.object(rc, "releases", side_effect=rc.RecompError("someone/cool-recomp has no public releases.")):
            rep = rc.inspect_repo("someone/cool-recomp")
        self.assertTrue(rep.ok)
        self.assertEqual(rep.downloads, {})

    def test_repository_problems_come_back_as_sentences(self):
        import urllib.error
        for err, word in ((urllib.error.HTTPError("u", 404, "x", {}, None), "doesn't exist"), (urllib.error.HTTPError("u", 403, "x", {}, None), "rate-limiting"),
                          (urllib.error.URLError("down"), "reach")):
            with mock.patch.object(rc, "_get", side_effect=err):
                rep = rc.inspect_repo("a/b")
            self.assertFalse(rep.ok)
            self.assertIn(word, rep.error)
        self.assertIn("GitHub", rc.inspect_repo("nonsense").error)

    def test_kind_and_system_are_read_from_topics_then_the_description(self):
        self.assertEqual(rc.guess_kind(["decompilation"], ""), "Decompilation")
        self.assertEqual(rc.guess_kind([], "A source port of X"), "Source port")
        self.assertEqual(rc.guess_kind(["lua"], "something"), "")
        self.assertEqual(rc.guess_system(["gamecube"], ""), "GameCube")
        self.assertEqual(rc.guess_system([], "Recompilation of a PSP game"), "PSP")


def fake_pe(subsystem: int, plus: bool = True) -> bytes:
    """Just enough of a Windows program: DOS header pointing at a PE header with the given subsystem."""
    opt = (b"\x0b\x02" if plus else b"\x0b\x01") + b"\0" * 66 + subsystem.to_bytes(2, "little") + b"\0" * 30
    return b"MZ" + b"\0" * 58 + (0x80).to_bytes(4, "little") + b"\0" * 64 + b"PE\0\0" + b"\0" * 20 + opt


class LaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory(prefix="distill_launch_")
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def exe(self, data: bytes) -> Path:
        p = self.dir / "Ryujinx.exe"
        p.write_bytes(data)
        return p

    def test_console_programs_are_told_apart_from_window_programs(self):
        self.assertTrue(rc._is_console_exe(self.exe(fake_pe(3))))
        self.assertTrue(rc._is_console_exe(self.exe(fake_pe(3, plus=False))))
        self.assertFalse(rc._is_console_exe(self.exe(fake_pe(2))))
        self.assertFalse(rc._is_console_exe(self.exe(b"not a program")))
        self.assertFalse(rc._is_console_exe(self.dir / "missing.exe"))

    def started(self, data: bytes) -> dict:
        inst = rc.Installed("g", "1", str(self.dir), "Ryujinx.exe")
        self.exe(data)
        with mock.patch.object(rc.sys, "platform", "win32"), mock.patch.object(rc.subprocess, "Popen") as popen, \
                mock.patch.object(rc.subprocess, "CREATE_NEW_CONSOLE", 0x10, create=True), \
                mock.patch.object(rc.subprocess, "DETACHED_PROCESS", 0x8, create=True), \
                mock.patch.object(rc.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True):
            rc.launch(inst)
        return popen.call_args.kwargs

    def test_a_console_program_gets_a_console_and_its_own_streams(self):
        kw = self.started(fake_pe(3))
        self.assertEqual(kw["creationflags"], 0x10)
        self.assertNotIn("stdout", kw)

    def test_a_window_program_is_still_detached_and_silenced(self):
        kw = self.started(fake_pe(2))
        self.assertEqual(kw["creationflags"], 0x8 | 0x200)
        self.assertEqual(kw["stdout"], rc.subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
