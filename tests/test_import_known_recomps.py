"""devtools/import_known_recomps.py: the export's shape becomes recomp_needs.json's compact shape."""
import importlib.util
import json
import unittest
from pathlib import Path

if not (Path(__file__).resolve().parents[1] / "devtools" / "import_known_recomps.py").is_file():
    raise unittest.SkipTest("devtools/import_known_recomps.py is not in this checkout")
SPEC = importlib.util.spec_from_file_location("import_known_recomps", Path(__file__).resolve().parents[1] / "devtools" / "import_known_recomps.py")
imp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(imp)


def game(**kw):
    base = {"title": "G", "alt_titles": [], "serials": [], "title_ids": [], "regions": [], "kinds": [], "dest": ".", "dest_new": False,
            "update": {"mode": None, "need": [], "only": None}, "notes": ""}
    base.update(kw)
    return base


class ImportTests(unittest.TestCase):
    def test_empty_fields_are_dropped_and_dot_dest_is_the_top(self):
        self.assertEqual(imp.convert_game(game()), {"title": "G"})
        self.assertEqual(imp.convert_game(game(dest="assets", dest_new=True))["new"], True)
        self.assertNotIn("dest", imp.convert_game(game(dest=".")))

    def test_dlc_and_update_flags(self):
        self.assertEqual(imp.convert_game(game(dlc={"need": True, "optional": True}))["dlc"], "needed")
        self.assertEqual(imp.convert_game(game(dlc={"need": False, "optional": True}))["dlc"], "optional")
        self.assertNotIn("dlc", imp.convert_game(game(dlc={"need": False, "optional": False})))
        u = imp.convert_game(game(update={"mode": "beside", "need": ["3"], "optional": True, "named": ["TU3"], "only": None}))["update"]
        self.assertEqual(u, {"mode": "beside", "need": ["3"], "optional": True, "named": ["TU3"]})
        self.assertEqual(imp.convert_game(game(update={"mode": None, "need": [], "only": "1.0.0"}))["update"], {"only": "1.0.0"})

    def test_keys(self):
        self.assertEqual(imp.key_for({"repo": "Owner/Name"}), "owner/name")
        self.assertEqual(imp.key_for({"repo": "", "project": "My Port!", "name": "x"}), "name:myport")
        self.assertEqual(imp.key_for({"repo": "", "project": "", "name": "Crackdown"}), "name:crackdown")

    def test_two_projects_on_one_repo_share_a_key(self):
        out = imp.convert({"recomps": [{"repo": "a/b", "project": "One", "platform": "n64", "games": [game()]},
                                       {"repo": "A/B", "project": "Two", "platform": None, "games": [game()]}]})
        self.assertEqual([e["project"] for e in out["needs"]["a/b"]], ["One", "Two"])
        self.assertEqual(out["needs"]["a/b"][1]["platform"], "")
        json.dumps(out)


class BundledListTests(unittest.TestCase):
    def test_bundled_list_parses_into_games(self):
        from distill import needs
        needs.reset()
        data = needs._data()
        self.assertGreater(len(data), 1000)
        for entries in data.values():
            for e in entries:
                for g in e["games"]:
                    needs._game(g)


if __name__ == "__main__":
    unittest.main()
