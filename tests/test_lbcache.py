import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from distill import lbcache


class Cache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(lbcache, "CACHE_DIR", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.page = b"<html>" + b"a page " * 200

    def test_a_page_comes_back_as_it_went_in(self):
        lbcache.put("https://x/games/details/1", self.page)
        self.assertEqual(lbcache.get("https://x/games/details/1"), self.page)
        self.assertIsNone(lbcache.get("https://x/games/details/2"))

    def test_a_stub_or_error_is_not_kept(self):
        lbcache.put("https://x/games/details/1", b"oops")
        self.assertIsNone(lbcache.get("https://x/games/details/1", stale_ok=True))

    def test_searches_go_stale_sooner_than_game_pages_and_stale_pages_can_still_be_asked_for(self):
        search, detail = "https://x/games/results/mario", "https://x/games/details/1"
        for url in (search, detail):
            lbcache.put(url, self.page)
        old = time.time() - (lbcache.SEARCH_TTL + 60)
        for url in (search, detail):
            os.utime(lbcache._path(url), (old, old))
        self.assertIsNone(lbcache.get(search))
        self.assertEqual(lbcache.get(detail), self.page)
        self.assertEqual(lbcache.get(search, stale_ok=True), self.page)

    def test_the_oldest_pages_go_first_when_the_folder_is_too_big(self):
        urls = [f"https://x/games/details/{i}" for i in range(6)]
        for n, url in enumerate(urls):
            lbcache.put(url, os.urandom(3000))  # (random: does not compress)
            stamp = time.time() - 1000 + n
            os.utime(lbcache._path(url), (stamp, stamp))
        freed = lbcache.prune(limit=3 * 3000)
        self.assertGreater(freed, 0)
        self.assertIsNone(lbcache.get(urls[0], stale_ok=True))
        self.assertIsNotNone(lbcache.get(urls[-1], stale_ok=True))

    def test_switched_off_it_keeps_and_finds_nothing(self):
        with mock.patch.object(lbcache, "ENABLED", False):
            lbcache.put("https://x/games/details/1", self.page)
            self.assertIsNone(lbcache.get("https://x/games/details/1", stale_ok=True))


if __name__ == "__main__":
    unittest.main()
