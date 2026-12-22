"""The Fetch media wizard's engine: what is missing found from ONE read of the media folder (and the same answers as the old per-game
way), the details and video kinds, EmuMovies videos fetched a platform at a time, and a run that can be paused and stopped while the bar
reads its progress. No Qt, no network."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from distill import artprogress as ap
from distill import emumovies as em
from distill import fetchjob as fj
from distill import gamemedia as mm
from distill import mediascrape as ms
from distill import trailer
from distill import videofetch as vf

PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)
JPG = b"\xff\xd8\xff\xe0" + bytes(64)
CREDS = ("someone", "secret")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.media = Path(tmp.name) / "media"
        p = mock.patch.object(mm, "MEDIA_DIR", self.media)
        p.start()
        self.addCleanup(p.stop)
        self.creds = mock.patch.object(em, "credentials", lambda: CREDS)
        self.creds.start()
        self.addCleanup(self.creds.stop)

    def touch(self, name: str, data: bytes = JPG, age: float = 0.0):
        mm._dir()
        path = self.media / name
        path.write_bytes(data)
        if age:
            import os
            old = time.time() - age
            os.utime(path, (old, old))


class IndexMatchesTheOldAnswers(Base):
    """The index must say what asking the folder game by game said, for every state a game's pictures can be in."""

    def test_every_state_gives_the_same_answer_both_ways(self):
        self.touch("back_has.jpg")
        self.touch("cart_has.png", PNG)
        self.touch("disc_has.png", PNG)
        self.touch("back_off.off", b"off")
        self.touch("cart_off.off", b"off")
        self.touch("shot_off.off", b"off")
        self.touch("shot_found_00.jpg")
        self.touch("shot_thumbonly_00_t.jpg")
        self.touch("shot_mine_50.jpg")  # (only the player's own: does not count as found)
        self.touch("back_fresh.miss", mm.MISS_MARK.encode())
        self.touch("cart_fresh.miss", mm.MISS_MARK.encode())
        self.touch("shot_fresh.miss", mm.MISS_MARK.encode())
        self.touch("back_stale.miss", mm.MISS_MARK.encode(), age=9 * 86400)
        self.touch("back_oldformat.miss", b"miss")
        index = ms.MediaIndex.scan()
        keys = ["has", "off", "found", "thumbonly", "mine", "fresh", "stale", "oldformat", "nothing"]
        for system in ("SNES", "PlayStation", "Arcade"):
            for kind in ("back", "disc", "shots"):
                for retry in (False, True):
                    for key in keys:
                        old = ms.lacks(key, system, kind, retry)
                        new = ms.lacks(key, system, kind, retry, index=index)
                        self.assertEqual(old, new, (key, system, kind, retry))

    def test_videos_the_off_marker_and_a_missing_login(self):
        self.touch("video_has.mp4", b"v")
        self.touch("video_gone.off", b"off")
        self.touch("video_fresh.miss", mm.MISS_MARK.encode())
        index = ms.MediaIndex.scan()
        index.video_ok = True
        self.assertFalse(ms.lacks("has", "SNES", "video", False, index=index))
        self.assertFalse(ms.lacks("gone", "SNES", "video", True, index=index))
        self.assertFalse(ms.lacks("fresh", "SNES", "video", False, index=index))
        self.assertTrue(ms.lacks("fresh", "SNES", "video", True, index=index))
        self.assertTrue(ms.lacks("new", "SNES", "video", False, index=index))
        index.video_ok = False  # no EmuMovies login: there is nothing to look for
        self.assertFalse(ms.lacks("new", "SNES", "video", False, index=index))

    def test_a_big_library_reads_the_folder_once_and_never_globs_it_per_game(self):
        for i in range(0, 3000, 3):
            self.touch(f"shot_k{i}_00.jpg")
        entries = [(f"k{i}", f"Game {i}", "SNES", f"g{i}") for i in range(3000)]
        boom = mock.Mock(side_effect=AssertionError("the folder was read per game"))
        started = time.monotonic()
        with mock.patch.object(mm, "cached_screenshots", boom), mock.patch.object(mm, "art_state", boom), mock.patch.object(mm, "recently_missed", boom):
            jobs = ms.build_jobs(entries, ms.ALL_KINDS, False, None)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(len(jobs), 3000)  # (nothing here has a cover hook, so each lacks its background, cartridge and video)
        self.assertEqual(sum("shots" in j.wants for j in jobs), 2000)

    def test_scanning_can_be_cancelled(self):
        entries = [(f"k{i}", f"Game {i}", "SNES", f"g{i}") for i in range(2000)]
        jobs = ms.build_jobs(entries, ["back"], False, None, cancelled=lambda: True)
        self.assertEqual(jobs, [])


class Choosing(Base):
    def jobs(self):
        hooks = ms.CoverHooks(lambda gid, retry: gid != "g3", lambda gid, retry: True, lambda gid, retry: gid in ("g1", "g2"), lambda gid, retry: True)
        entries = [("k1", "Metroid", "SNES", "g1"), ("k2", "Zelda", "SNES", "g2"), ("k3", "Gran Turismo", "PlayStation", "g3"), ("k4", "Pong", "Arcade", "g4")]
        return ms.build_jobs(entries, ms.ALL_KINDS, False, hooks)

    def test_details_are_asked_of_the_page_and_come_first(self):
        by = {j.gid: j.wants for j in self.jobs()}
        self.assertEqual(by["g1"][:3], ["details", "cover", "back"])
        self.assertNotIn("details", by["g3"])  # (the page said it has them)
        self.assertNotIn("cover", by["g3"])
        self.assertIn("video", by["g1"])  # (a login is saved)
        self.assertNotIn("disc", by["g4"])  # (arcade has neither a disc nor a cartridge)

    def test_without_a_page_hook_there_are_no_details_to_fetch(self):
        jobs = ms.build_jobs([("k1", "Metroid", "SNES", "g1")], ms.ALL_KINDS, False, ms.CoverHooks(lambda g, r: False, lambda g, r: False))
        self.assertNotIn("details", jobs[0].wants)

    def test_counts_by_platform_and_choosing_what_to_fetch(self):
        jobs = self.jobs()
        counts = ms.count_by_system(jobs)
        self.assertEqual(counts["SNES"]["games"], 2)
        self.assertEqual(counts["SNES"]["details"], 2)
        self.assertEqual(counts["PlayStation"]["games"], 1)
        only_snes_covers = ms.select(jobs, {"SNES"}, ["cover"])
        self.assertEqual([(j.gid, j.wants) for j in only_snes_covers], [("g1", ["cover"]), ("g2", ["cover"])])
        self.assertEqual(ms.select(jobs, {"PlayStation"}, ["cover"]), [])  # (it has its cover: nothing left to do, so no job)
        self.assertEqual([j.gid for j in ms.select(jobs, None, ["back"], only={"k2", "k4"})], ["g2", "g4"])
        self.assertEqual(len(ms.select(jobs)), len(jobs))
        self.assertIn("video", jobs[0].wants)  # (selecting never changed the jobs themselves)


class FakeLane:
    """Stands in for videofetch.fetch_set: says what the lane would do for each item."""

    def __init__(self, outcome="found"):
        self.outcome, self.items, self.quality = outcome, [], ""

    def __call__(self, items, want, retry, stop, on_result, *, on_begin=lambda i: None, on_phase=lambda t: None, **_k):
        self.items, self.quality = list(items), want
        on_phase("Reading the EmuMovies list for SNES...")
        for item in items:
            on_begin(item)
            on_result(item, self.outcome)


class Running(Base):
    def hooks(self, log):
        def fetch(gid, retry):
            log.append(("cover", gid))
            return True

        def details(gid, retry):
            log.append(("details", gid))
            return gid != "g2"

        return ms.CoverHooks(lambda gid, retry: True, fetch, lambda gid, retry: True, details, lambda gid: ("USA", f"stem-{gid}"))

    def test_a_run_fetches_details_first_then_the_rest_and_counts_every_item(self):
        log = []
        hooks = self.hooks(log)
        jobs = ms.build_jobs([("k1", "Metroid", "SNES", "g1"), ("k2", "Zelda", "SNES", "g2")], ["details", "cover", "back", "video"], False, hooks)
        tracker = ap.JobProgress()
        tracker.start(sum(len(j.wants) for j in jobs), len(jobs))
        lane = FakeLane("found")
        with mock.patch.object(ms, "fetch_one", return_value=False), mock.patch.object(vf, "fetch_set", lane):
            tally = ms.scrape(jobs, "", False, lambda p: None, lambda: False, workers=1, pause=0, covers=hooks, tracker=tracker, quality="HQ")
        self.assertEqual([k for k, g in log if g == "g1"], ["details", "cover"])  # details before the cover: the cover comes from the matched entry
        self.assertEqual((tally.found["details"], tally.found["cover"], tally.found["video"], tally.missed["back"], tally.missed["details"]), (1, 2, 2, 2, 1))
        self.assertEqual(lane.quality, "HQ")
        self.assertEqual([(i.region, i.stem) for i in lane.items], [("USA", "stem-g1"), ("USA", "stem-g2")])  # the game's own file name finds its video
        snap = tracker.snapshot()
        self.assertEqual((snap.total, snap.done), (8, 8))
        self.assertEqual(snap.fraction, 1.0)
        self.assertEqual(snap.found, {"details": 1, "cover": 2, "video": 2})

    def test_a_run_counts_every_platform_and_kind_separately(self):
        hooks = ms.CoverHooks(lambda g, r: True, lambda g, r: True)
        jobs = ms.build_jobs([("k1", "Metroid", "SNES", "g1"), ("k2", "Zelda", "SNES", "g2"), ("k3", "Sonic", "Genesis", "g3")], ["cover", "back"], False, hooks)
        job = fj.FetchJob(jobs, "", False, hooks)
        done = threading.Event()
        job.on_done = lambda tally, stopped: done.set()
        with mock.patch.object(ms, "fetch_one", return_value=False):
            job.start()
            self.assertTrue(done.wait(10))
        rows = job.progress.snapshot().rows
        self.assertEqual({s: {k: (b.total, b.done) for k, b in kinds.items()} for s, kinds in rows.items()},
                         {"SNES": {"cover": (2, 2), "back": (2, 2)}, "Genesis": {"cover": (1, 1), "back": (1, 1)}})
        self.assertEqual(rows["SNES"]["cover"].found, 2)
        self.assertEqual(rows["SNES"]["back"].missed, 2)

    def test_an_emumovies_that_cannot_be_reached_does_not_stop_the_pictures(self):
        hooks = self.hooks([])
        jobs = ms.build_jobs([("k1", "Metroid", "SNES", "g1")], ["cover", "video"], False, hooks)
        with mock.patch.object(vf, "fetch_set", side_effect=OSError("down")):
            tally = ms.scrape(jobs, "", False, lambda p: None, lambda: False, workers=1, pause=0, covers=hooks)
        self.assertEqual(tally.found["cover"], 1)

    def test_pause_holds_the_workers_and_stop_ends_the_run(self):
        log = []
        first = threading.Event()
        box = {}

        def fetch(gid, retry):
            log.append(gid)
            if not first.is_set():
                first.set()
                box["job"].pause()  # (the player pressed Pause while the first one was being fetched)
            time.sleep(0.05)  # (slow enough that Stop comes before the end)
            return True

        hooks = ms.CoverHooks(lambda g, r: True, fetch)
        entries = [(f"k{i}", f"Game {i}", "SNES", f"g{i}") for i in range(40)]
        jobs = ms.build_jobs(entries, ["cover"], False, hooks)
        job = box["job"] = fj.FetchJob(jobs, "", False, hooks)
        self.addCleanup(job.stop)  # (a failing test must not leave paused workers behind to hold the process open)
        with mock.patch.object(ms, "PAUSE", 0.0), mock.patch.object(ms.lbdump, "available", lambda: False):
            job.start()
            self.assertTrue(first.wait(5))
            time.sleep(0.6)
            held = len(log)
            self.assertLessEqual(held, 2)  # (the other worker may have been mid-fetch; nothing new begins)
            time.sleep(0.5)
            self.assertEqual(len(log), held)
            self.assertTrue(job.progress.snapshot().paused)
            self.assertTrue(job.running)
            job.resume()
            deadline = time.monotonic() + 5
            while len(log) <= held and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreater(len(log), held)
            self.assertFalse(job.progress.snapshot().paused)
            job.stop()
            deadline = time.monotonic() + 10
            while job.running and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertFalse(job.running)
        self.assertTrue(job.stopped)
        self.assertLess(len(log), 40)  # (it did not carry on to the end)
        self.assertFalse(job.progress.running())

    def test_the_done_callback_gets_the_tally(self):
        hooks = ms.CoverHooks(lambda g, r: True, lambda g, r: True)
        jobs = ms.build_jobs([("k1", "Metroid", "SNES", "g1")], ["cover"], False, hooks)
        got = []
        done = threading.Event()
        job = fj.FetchJob(jobs, "", False, hooks, on_done=lambda tally, stopped: (got.append((tally.found["cover"], stopped)), done.set()))
        job.start()
        self.assertTrue(done.wait(10))
        self.assertEqual(got, [(1, False)])


class FakeSession:
    opened: list[str] = []

    def __init__(self, creds, connect=None):
        FakeSession.opened.append("open")

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        pass


class VideoSet(Base):
    def setUp(self):
        super().setUp()
        FakeSession.opened = []
        self.downloaded: list[str] = []

        def fake_download(url, dest, progress=None, stop=None, **_k):
            self.downloaded.append(url)
            out = Path(dest) / "snap.mp4"
            out.write_bytes(b"v" * 5000)
            return out

        for p in (mock.patch.object(trailer, "download", fake_download), mock.patch.object(em, "Session", FakeSession)):
            p.start()
            self.addCleanup(p.stop)

    def hit(self, name):
        return em.Hit("SQ", "Official", f"/Official/Video Snaps (SQ)/Sega Dreamcast/{name}.mp4", 1)

    def items(self):
        return [vf.VideoItem("a", "Sonic Adventure", "Dreamcast"), vf.VideoItem("b", "Shenmue", "Dreamcast"), vf.VideoItem("c", "Rayman", "Dreamcast"),
                vf.VideoItem("d", "Metroid", "SNES")]

    def test_one_connection_for_each_platform_and_every_outcome_told(self):
        def find(title, system, region="", stem="", creds=None, session=None):
            if title == "Shenmue":
                return []
            if title == "Rayman":
                raise em.ftpclient.FtpError("dropped")
            return [self.hit(title)]

        results = {}
        with mock.patch.object(em, "find", find):
            vf.fetch_set(self.items(), "SQ", False, lambda: False, lambda item, outcome: results.__setitem__(item.key, outcome), workers=2)
        self.assertEqual(results, {"a": "found", "b": "missed", "c": "error", "d": "found"})
        self.assertEqual(len(FakeSession.opened), 2)  # (Dreamcast, then SNES: not one sign-in per game)
        self.assertIsNotNone(mm.cached_video("a"))
        self.assertTrue(mm.recently_missed("b", "video"))  # (not asked again for a week)
        self.assertFalse(mm.recently_missed("c", "video"))  # (an unreachable server is not "none")

    def test_nothing_is_fetched_without_a_login_or_after_a_stop(self):
        results = []
        with mock.patch.object(em, "credentials", lambda: None):
            vf.fetch_set(self.items(), "SQ", False, lambda: False, lambda i, o: results.append(o))
        self.assertEqual(results, ["error"] * 4)
        results.clear()
        with mock.patch.object(em, "find", lambda *a, **k: [self.hit("x")]):
            vf.fetch_set(self.items(), "SQ", False, lambda: True, lambda i, o: results.append(o))
        self.assertEqual((results, self.downloaded), ([], []))

    def test_a_video_that_turned_up_meanwhile_is_left_alone(self):
        self.touch("video_a.mp4", b"mine")
        skipped, results = [], []
        with mock.patch.object(em, "find", lambda *a, **k: [self.hit("x")]):
            vf.fetch_set(self.items()[:1], "SQ", False, lambda: False, lambda i, o: results.append(o), on_skip=lambda i: skipped.append(i.key))
        self.assertEqual((skipped, results, self.downloaded), (["a"], [], []))
        self.assertEqual(mm.cached_video("a").read_bytes(), b"mine")


class Progress(unittest.TestCase):
    def setUp(self):
        self.t = [100.0]
        self.p = ap.JobProgress(lambda: self.t[0])

    def test_counts_names_and_the_bars_words(self):
        self.p.start(5120, 1340)
        a, b, c = self.p.begin("Sonic", "cover"), self.p.begin("Zelda", "video"), self.p.begin("Mario", "shots")
        self.p.finish(a, "cover", "found")
        snap = self.p.snapshot()
        self.assertEqual((snap.total, snap.done, len(snap.active)), (5120, 1, 2))
        line = ap.job_line(snap)
        self.assertTrue(line.startswith("Fetching media  |  1 / 5,120  |  Zelda (video), Mario (screenshots)"), line)
        self.p.finish(b, "video", "missed")
        self.p.finish(c, "shots", "error")
        snap = self.p.snapshot()
        self.assertEqual((snap.found, snap.missed, snap.errors), ({"cover": 1}, 1, 1))
        self.assertIn("1 covers", ap.job_tooltip(snap))

    def test_the_estimate_does_not_count_time_spent_paused(self):
        self.p.start(100, 10)
        for _ in range(10):
            self.p.finish(self.p.begin("g", "cover"), "cover", "found")
        self.t[0] += 10
        self.assertAlmostEqual(self.p.snapshot().eta, 90.0)  # 1s an item, 90 to go
        self.p.set_paused(True)
        self.t[0] += 600
        snap = self.p.snapshot()
        self.assertTrue(snap.paused)
        self.assertIn("Paused", ap.job_line(snap))
        self.p.set_paused(False)
        self.assertAlmostEqual(self.p.snapshot().eta, 90.0)

    def test_each_platform_and_kind_is_counted_with_what_is_being_fetched(self):
        self.p.start(4, 3, {("SNES", "cover"): 2, ("SNES", "video"): 1, ("Dreamcast", "cover"): 1})
        t = self.p.begin("Metroid", "cover", "SNES")
        self.p.set_note("SNES", "video", "Downloading the set: 5 of 90 MB")
        rows = self.p.snapshot().rows
        self.assertEqual((rows["SNES"]["cover"].total, rows["SNES"]["cover"].done, rows["SNES"]["cover"].active), (2, 0, ("Metroid",)))
        self.assertEqual(rows["SNES"]["video"].note, "Downloading the set: 5 of 90 MB")
        self.assertEqual((rows["Dreamcast"]["cover"].total, rows["Dreamcast"]["cover"].active), (1, ()))  # (listed from the start, waiting)
        self.p.finish(t, "cover", "found")
        self.p.finish(self.p.begin("Zelda", "cover", "SNES"), "cover", "missed")
        self.p.set_note("SNES", "video", "")
        rows = self.p.snapshot().rows
        cover = rows["SNES"]["cover"]
        self.assertEqual((cover.done, cover.found, cover.missed, cover.active), (2, 1, 1, ()))
        self.assertEqual(rows["SNES"]["video"].note, "")
        self.assertEqual(self.p.snapshot().done, 2)

    def test_the_end_clears_what_is_running_but_keeps_the_counts(self):
        self.p.start(2, 1)
        self.p.finish(self.p.begin("g", "cover"), "cover", "found")
        self.p.end()
        snap = self.p.snapshot()
        self.assertFalse(snap.running)
        self.assertEqual((snap.done, snap.found), (1, {"cover": 1}))

    def test_a_phase_stands_in_for_names_while_nothing_is_active(self):
        self.p.start(10, 3)
        self.p.set_phase("Reading the EmuMovies list for SNES...")
        self.assertIn("Reading the EmuMovies list for SNES", ap.job_line(self.p.snapshot()))


if __name__ == "__main__":
    unittest.main()
