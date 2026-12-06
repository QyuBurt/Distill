import unittest

from distill import gapless
from distill.gapless import Gapless
from distill.mediaqueue import PlayQueue, QueueItem, REPEAT_ALL, REPEAT_ONE


def items(n):
    return [QueueItem(f"t{i}", "A", f"u{i}", "", "khinsider", "x", i) for i in range(n)]


def queue(n=5, at=0):
    q = PlayQueue()
    q.set(items(n), at)
    return q


class TestHandoff(unittest.TestCase):
    def test_due_only_near_the_end_of_a_track_of_known_length(self):
        self.assertFalse(gapless.handoff_due(1000, 0))  # length unknown
        self.assertFalse(gapless.handoff_due(100, 1000))  # a very short track is left to end by itself
        self.assertFalse(gapless.handoff_due(100_000, 200_000))
        self.assertTrue(gapless.handoff_due(200_000 - gapless.HANDOFF_LEAD_MS, 200_000))
        self.assertTrue(gapless.handoff_due(200_000, 200_000))

    def test_not_due_at_position_zero(self):
        self.assertFalse(gapless.handoff_due(0, gapless.MIN_TRACK_MS))


class TestWarmTargets(unittest.TestCase):
    def test_next_tracks_in_play_order(self):
        self.assertEqual(gapless.warm_targets(queue(5, 1)), [2, 3])

    def test_nothing_past_the_end_without_repeat(self):
        self.assertEqual(gapless.warm_targets(queue(5, 4)), [])
        self.assertEqual(gapless.warm_targets(queue(5, 3)), [4])

    def test_repeat_all_wraps_around_without_repeating_the_playing_track(self):
        q = queue(3, 2)
        q.repeat = REPEAT_ALL
        self.assertEqual(gapless.warm_targets(q, 3), [0, 1])

    def test_repeat_one_warms_the_playing_track_itself(self):
        q = queue(3, 1)
        q.repeat = REPEAT_ONE
        self.assertEqual(gapless.warm_targets(q), [1])

    def test_nothing_playing_means_nothing_to_warm(self):
        q = PlayQueue()
        q.set(items(3), 0)
        q.stop()
        self.assertEqual(gapless.warm_targets(q), [])

    def test_follows_the_shuffled_order(self):
        import random
        q = PlayQueue(random.Random(1))
        q.shuffle = True
        q.set(items(6), 0)
        self.assertEqual(gapless.warm_targets(q), q.order[1:3])


class TestGapless(unittest.TestCase):
    def test_a_track_is_warmed_once(self):
        g, q = Gapless(), queue(5, 0)
        self.assertEqual(g.to_warm(q), [(1, "u1"), (2, "u2")])
        self.assertEqual(g.to_warm(q), [])  # already being warmed
        g.warmed("u1", "C:/a.mp3", True)
        self.assertEqual(g.to_warm(q), [])  # warm now
        g.failed("u2")
        self.assertEqual(g.to_warm(q), [(2, "u2")])  # a failure may be tried again

    def test_preload_follows_the_next_track_and_is_asked_for_once(self):
        g, q = Gapless(), queue(4, 0)
        self.assertIsNone(g.want_preload(q))  # nothing warm yet
        g.warmed("u1", "C:/b.mp3", True)
        self.assertEqual(g.want_preload(q), (1, "u1", "C:/b.mp3", True))
        g.loading(1, "u1", "C:/b.mp3", True)
        self.assertIsNone(g.want_preload(q))  # the idle player already has it

    def test_take_needs_a_loaded_preload_for_that_very_track(self):
        g, q = Gapless(), queue(4, 0)
        g.warmed("u1", "C:/b.mp3", True)
        g.loading(1, "u1", "C:/b.mp3", True)
        self.assertIsNone(g.take(q, 1))  # not loaded yet
        g.loaded()
        self.assertIsNone(g.take(q, 2))  # another track was chosen
        got = g.take(q, 1)
        self.assertEqual((got.index, got.source, got.local), (1, "C:/b.mp3", True))
        self.assertIsNone(g.take(q, 1))  # used up

    def test_a_queue_edit_makes_a_stale_preload_useless(self):
        g, q = Gapless(), queue(4, 0)
        g.warmed("u1", "C:/b.mp3", True)
        g.loading(1, "u1", "C:/b.mp3", True)
        g.loaded()
        q.insert_next([QueueItem("new", "A", "unew", "", "khinsider", "x", 9)])
        self.assertIsNone(g.take(q, 1))  # index 1 is a different track now
        g.invalidate()
        self.assertIsNone(g.preload)

    def test_the_address_memory_is_bounded(self):
        g = Gapless()
        for i in range(40):
            g.warmed(f"u{i}", f"f{i}", True)
        self.assertLessEqual(len(g.warm), 16)
        self.assertIsNone(g.source_for("u0"))
        self.assertEqual(g.source_for("u39"), ("f39", True))


if __name__ == "__main__":
    unittest.main()
