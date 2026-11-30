"""Matching recomps against the Games library, including games a source lists that are not downloaded yet. No Qt, no network."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests import helpers  # noqa: F401  (puts the project on sys.path)
from distill import games as gm
from distill import recomps as rc


def project(**kw) -> rc.Recomp:
    base = dict(id="oot", name="Ship", game="The Legend of Zelda: Ocarina of Time", system="Nintendo 64", repo="o/ship",
                rom=rc.RomSpec(names=(("zelda", "ocarina", "time"),)))
    base.update(kw)
    return rc.Recomp(**base)


class MatchGamesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def game(self, title, *, source="", present=True, system="Nintendo 64", gid="g1"):
        path = self.dir / f"{title}.z64"
        if present:
            path.write_bytes(b"x" * 64)
        return gm.Game(gid, title, system, str(path), kind="Z64", size=64, source=source, remote_id="1" if source else "")

    def test_a_game_on_this_computer_is_found(self):
        g = self.game("The Legend of Zelda - Ocarina of Time (USA)")
        found = rc.match_games([project()], [g])
        self.assertEqual((found["oot"].status, found["oot"].remote, found["oot"].game_id), ("likely", False, "g1"))

    def test_a_game_on_a_source_that_is_not_downloaded_is_found_and_marked(self):
        g = self.game("The Legend of Zelda - Ocarina of Time (USA)", source="src-1", present=False)
        found = rc.match_games([project()], [g], label=lambda sid: "Garage RomM")
        m = found["oot"]
        self.assertEqual((m.status, m.remote, m.game_id, m.source, m.path), ("likely", True, "g1", "Garage RomM", g.path))
        self.assertTrue(m.note)

    def test_a_copy_on_this_computer_beats_one_still_on_the_source(self):
        far = self.game("The Legend of Zelda - Ocarina of Time (USA)", source="src-1", present=False, gid="far")
        near = self.game("The Legend of Zelda - Ocarina of Time (Europe)", gid="near")
        for games in ([far, near], [near, far]):
            self.assertEqual(rc.match_games([project()], games)["oot"].game_id, "near")

    def test_another_console_or_name_is_not_a_match(self):
        other = self.game("The Legend of Zelda - Ocarina of Time (USA)", system="Nintendo GameCube", source="s", present=False)
        wrong = self.game("Super Mario 64", gid="g2")
        self.assertEqual(rc.match_games([project()], [other, wrong]), {})

    def test_a_remote_game_is_never_read_for_a_checksum(self):
        spec = rc.RomSpec(sha1=("0" * 40,), names=(("zelda", "ocarina"),))
        g = self.game("Zelda Ocarina of Time", source="s", present=False)
        found = rc.match_games([project(rom=spec)], [g])
        self.assertEqual(found["oot"].status, "likely")  # not 'mismatch': nothing was hashed

    def test_the_merge_keeps_the_better_status(self):
        a = {"x": rc.RomMatch("likely", "a", remote=True), "y": rc.RomMatch("mismatch", "b")}
        b = {"x": rc.RomMatch("verified", "c"), "y": rc.RomMatch("likely", "d", remote=True)}
        merged = rc.merge_matches(a, b)
        self.assertEqual((merged["x"].path, merged["y"].path), ("c", "d"))


class OwnedStoreTests(unittest.TestCase):
    def test_a_match_keeps_its_game_and_source_across_a_restart(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "recomps.json"
            store = rc.Store(path)
            store.set_owned({"oot": rc.RomMatch("likely", "p.z64", "n", "g9", True, "RomM"), "old": rc.RomMatch("verified", "q")})
            again = rc.Store(path).owned()
            self.assertEqual((again["oot"].game_id, again["oot"].remote, again["oot"].source), ("g9", True, "RomM"))
            self.assertEqual((again["old"].game_id, again["old"].remote), ("", False))


if __name__ == "__main__":
    unittest.main()
