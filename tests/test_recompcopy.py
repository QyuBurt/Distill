"""Make copy (recompcopy.py): the plan, the byte swap, zip handling and the rule that nothing already there is replaced. No tools are run."""
import tempfile
import unittest
import zipfile
from pathlib import Path

from distill import recompcopy as cc


class CopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def f(self, name, data=b"x" * 100):
        p = self.root / name
        p.write_bytes(data)
        return p

    def test_plans(self):
        self.assertEqual(cc.plan(self.f("a.iso"), "iso", {}).how, "copy")
        self.assertEqual(cc.plan(self.f("a.chd"), "iso", {"chdman": "chdman"}).name, "a.iso")
        with self.assertRaisesRegex(cc.CopyError, "needs chdman"):
            cc.plan(self.f("b.chd"), "iso", {})
        with self.assertRaisesRegex(cc.CopyError, "no way"):
            cc.plan(self.f("c.iso"), "chd", {})
        self.assertEqual(cc.plan(self.f("d.v64"), "z64", {}).how, "swap")

    def test_wanted_kind(self):
        self.assertEqual(cc.wanted_kind(self.f("a.iso"), ("iso", "chd")), "same")
        self.assertEqual(cc.wanted_kind(self.f("b.chd"), ("iso",)), "iso")  # a way exists; chdman is only missing
        self.assertEqual(cc.wanted_kind(self.f("c.v64"), ("z64",)), "z64")

    def test_copy_never_replaces(self):
        src = self.f("g.iso", b"abc")
        dest = self.root / "game"
        made = cc.run(cc.plan(src, "same", {}), dest)
        self.assertEqual(made.read_bytes(), b"abc")
        self.assertEqual([p.name for p in dest.iterdir()], ["g.iso"])  # the hidden work folder is gone
        with self.assertRaisesRegex(cc.CopyError, "already there"):
            cc.run(cc.plan(src, "same", {}), dest)
        self.assertEqual(src.read_bytes(), b"abc")

    def test_swap_v64_and_n64(self):
        z64 = bytes.fromhex("80371240") + bytes(range(8))
        v64 = bytearray(z64)
        v64[0::2], v64[1::2] = z64[1::2], z64[0::2]
        n64 = bytearray(z64)
        n64[0::4], n64[1::4], n64[2::4], n64[3::4] = z64[3::4], z64[2::4], z64[1::4], z64[0::4]
        for name, data in (("a.v64", bytes(v64)), ("b.n64", bytes(n64))):
            src = self.f(name, data)
            made = cc.run(cc.plan(src, "z64", {}), self.root / "out")
            self.assertEqual(made.read_bytes(), z64, name)

    def test_zip_of_one_file_and_unsafe_zip(self):
        z = self.root / "one.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("Game.z64", b"rom")
        made = cc.run(cc.plan(z, "z64", {}), self.root / "o")
        self.assertEqual((made.name, made.read_bytes()), ("Game.z64", b"rom"))
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../evil.txt", b"x")
        with self.assertRaisesRegex(cc.CopyError, "outside"):
            cc.run(cc.plan(bad, "folder", {}), self.root / "o2")
        self.assertFalse((self.root / "evil.txt").exists())

    def test_stop(self):
        import threading
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(cc.CopyError, "Stopped"):
            cc.run(cc.plan(self.f("s.iso"), "same", {}), self.root / "s", stop)
        self.assertEqual(list((self.root / "s").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
