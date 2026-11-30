"""README reading, game files in a recomp's folder, and the 'already set up' mark (recompstate.py). No Qt."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from distill import needs, recompstate as st


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def put(self, rel, data=b"x"):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def test_readmes_top_first_and_font_folder_skipped(self):
        self.put("fonts/README.txt")
        self.put("docs/x/README.md")
        deep = self.put("sub/LEIAME.txt")
        top = self.put("README.txt")
        found = st.find_readmes(self.root)
        self.assertEqual(found[0], top)
        self.assertIn(deep, found)
        self.assertFalse(any("fonts" in str(p) for p in found))

    def test_game_lines(self):
        text = "# Game\n\nNo game files are included.\n\nPut your USA ISO in the game folder. It must be region USA.\n\nThanks to everyone who helped."
        lines = st.game_lines(text)
        self.assertEqual(len(lines), 2)  # (two sentences about the game; "No game files are included" and the thanks are not)
        self.assertIn("USA ISO", lines[0])
        self.assertFalse(any("No game files" in x or "Thanks" in x for x in lines))

    def test_cp1252_readme(self):
        p = self.put("LEEME.txt", "Necesita la versión original del juego, en una imagen ISO.".encode("cp1252"))
        self.assertIn("versión", st.read_text(p))

    def test_in_folder(self):
        self.put("game/default.xex")
        self.put("small.iso", b"x" * 10)
        self.put("big.iso", b"x" * (2 << 20))
        self.put(".hidden/huge.iso", b"x" * (2 << 20))
        names = [n for n, _s in st.in_folder(self.root)]
        self.assertEqual(sorted(names), sorted(["big.iso", str(Path("game") / "default.xex")]))

    def test_mark_changes_when_version_or_needs_change(self):
        store = SimpleNamespace(data={}, _lock=__import__("threading").RLock(), save=lambda: None)
        w1 = needs.Needs("P", "n64", True, (needs.Game("G", kinds=("z64",)),))
        w2 = needs.Needs("P", "n64", True, (needs.Game("G", kinds=("iso",)),))
        self.assertEqual(st.state(store, "p", st.signature("1.0", w1)), "")
        st.mark(store, "p", st.signature("1.0", w1))
        self.assertEqual(st.state(store, "p", st.signature("1.0", w1)), "set")
        self.assertEqual(st.state(store, "p", st.signature("1.1", w1)), "changed")
        self.assertEqual(st.state(store, "p", st.signature("1.0", w2)), "changed")
        st.unmark(store, "p")
        self.assertEqual(st.state(store, "p", st.signature("1.0", w1)), "")


if __name__ == "__main__":
    unittest.main()
