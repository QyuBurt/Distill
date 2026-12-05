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

    def test_new_fields_are_read_and_described(self):
        data = {"needs": {"o/p": [{"project": "P", "platform": "switch2", "verified": True, "games": [
            {"title": "Donkey Kong Bananza", "versions": ["1.0.0"], "update": {"mode": "beside", "optional": True, "named": ["3.2.0"]}},
            {"title": "Other", "platform": "ps3", "update": {"only": "01.00"}, "xiso_patched": True}]}]}}
        self.tmp_path = Path(self.tmp.name) / "n2.json"
        self.tmp_path.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.object(needs, "PATH", self.tmp_path):
            needs.reset()
            n = needs.for_recomp(SimpleNamespace(repo="o/p", name=""))
        a, b = n.games
        self.assertTrue(a.update_optional)
        self.assertEqual((a.update_named, a.versions, b.update_only, b.platform, b.xiso_patched), (("3.2.0",), ("1.0.0",), "01.00", "ps3", True))
        text = " ".join(needs.describe(n))
        self.assertIn("optional update beside the game (3.2.0)", text)
        self.assertIn("Console: PlayStation 3", text)
        self.assertIn("01.00 only, no update", text)
        self.assertIn("media patch", text)

    def test_name_words_skip_one_word_titles(self):

        self.assertIn(("halo", "3"), needs.name_words(SimpleNamespace(repo="owner/halo-port", name="")))
        self.assertEqual(needs.name_words(SimpleNamespace(repo="x/y", name="OneWordGame")), ())

    def test_bundled_list_loads(self):
        needs.reset()
        with mock.patch.object(needs, "PATH", needs.PATH.parents[0] / "missing.json"):
            self.assertIsNone(needs.for_recomp(SimpleNamespace(repo="a/b", name="c")))  # a missing file is an empty list, not an error


if __name__ == "__main__":
    unittest.main()
