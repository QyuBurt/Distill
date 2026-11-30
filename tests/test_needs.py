"""What recomps ask for (needs.py): lookup by repository or name, the lines the page shows, and game words for the library check. No Qt, no network."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from distill import needs

DATA = {"needs": {
    "owner/halo-port": [{"project": "Halo Port", "platform": "xbox360", "verified": True, "games": [
        {"title": "Halo 3", "alt": ["Halo Three"], "ids": ["4D5307E6"], "regions": ["USA"], "kinds": ["xex", "folder", "iso"], "dest": "game", "new": True,
         "update": {"mode": "merge", "need": ["TU4"]}, "dlc": "optional"}]}],
    "name:onewordgame": [{"project": "OneWordGame", "platform": "", "verified": False, "games": [{"title": "Doom"}]}],
}}


class NeedsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "n.json"
        path.write_text(json.dumps(DATA), encoding="utf-8")
        p = mock.patch.object(needs, "PATH", path)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        needs.reset()
        self.addCleanup(needs.reset)

    def test_found_by_repo_ignoring_case_and_by_name(self):
        self.assertEqual(needs.for_recomp(SimpleNamespace(repo="Owner/Halo-Port", name="x")).project, "Halo Port")
        self.assertEqual(needs.for_recomp(SimpleNamespace(repo="a/b", name="One Word Game")).project, "OneWordGame")
        self.assertIsNone(needs.for_recomp(SimpleNamespace(repo="a/b", name="Nope")))

    def test_describe(self):
        n = needs.for_recomp(SimpleNamespace(repo="owner/halo-port", name="Halo Port"))
        text = " ".join(needs.describe(n))
        self.assertIn("extracted files (default.xex) or ISO", text)  # "a folder" is not said twice
        self.assertIn("Title ID: 4D5307E6", text)
        self.assertIn('"game" folder (made for you)', text)
        self.assertIn("merged over the game", text)
        self.assertIn("DLC: taken, but not needed", text)
        self.assertEqual(n.games[0].dlc, "optional")
        self.assertEqual(n.console, "Xbox 360")

    def test_name_words_skip_one_word_titles(self):

        self.assertIn(("halo", "3"), needs.name_words(SimpleNamespace(repo="owner/halo-port", name="")))
        self.assertEqual(needs.name_words(SimpleNamespace(repo="x/y", name="OneWordGame")), ())

    def test_bundled_list_loads(self):
        needs.reset()
        with mock.patch.object(needs, "PATH", needs.PATH.parents[0] / "missing.json"):
            self.assertIsNone(needs.for_recomp(SimpleNamespace(repo="a/b", name="c")))  # a missing file is an empty list, not an error


if __name__ == "__main__":
    unittest.main()
