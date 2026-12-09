"""The emulator catalog audit script (devtools/emulator_audit.py): its matching and filtering, with no network."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

if not (Path(__file__).resolve().parent.parent / "devtools" / "emulator_audit.py").is_file():
    raise unittest.SkipTest("devtools/emulator_audit.py is not in this checkout")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "devtools"))
import emulator_audit as ea  # noqa: E402


class AuditTests(unittest.TestCase):
    def test_the_catalog_matches_by_name_alias_and_repo(self):
        keys = ea.catalog_keys(ea.load_catalog())
        self.assertTrue(ea.is_known("DuckStation", "stenzek/duckstation", keys))
        self.assertTrue(ea.is_known("whatever", "dolphin-emu/dolphin", keys) or ea.is_known("Dolphin", "x/y", keys))
        self.assertFalse(ea.is_known("NewStation", "example/NewStation", keys))

    def test_withdrawn_projects_and_their_forks_are_recognised(self):
        self.assertTrue(ea.dead_reason("Sudachi", "emuplace/sudachi"))
        self.assertTrue(ea.dead_reason("Sudachi-fork", "x/Sudachi-fork"))
        self.assertFalse(ea.dead_reason("DuckStation", "stenzek/duckstation"))

    def test_cloud_emulators_and_lists_are_not_candidates(self):
        self.assertFalse(ea.usable_candidate({"name": "firebase-emu", "description": "Firebase emulator"}))
        self.assertFalse(ea.usable_candidate({"name": "awesome-emulators", "description": "A list of emulators"}))
        self.assertTrue(ea.usable_candidate({"name": "NewStation", "description": "A PlayStation 6 emulator"}))

    def test_names_are_found_in_an_unknown_json_shape(self):
        self.assertEqual(ea.names_in([{"name": "Stella"}, {"id": 1, "name": "Mednafen"}]), {"Stella", "Mednafen"})

    def test_no_catalog_entry_is_on_the_dead_list(self):
        self.assertEqual([e["id"] for e in ea.load_catalog() if ea.dead_reason(e["name"], e.get("repo") or e["id"])], [])


if __name__ == "__main__":
    unittest.main()
