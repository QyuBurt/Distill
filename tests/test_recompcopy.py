"""Make copy (recompcopy.py): the plan, the byte swap, zip handling and the rule that nothing already there is replaced. No tools are run."""
import os
import stat
import sys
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

    def fake_chdman(self):
        """A stand-in chdman: extractcd -o X.gdi writes X.gdi, X01.bin, X02.raw, X03.bin; createcd writes the CHD."""
        script = self.root / "chdman"
        script.write_text("#!" + sys.executable + """
import sys
from pathlib import Path
a = sys.argv
out = Path(a[a.index('-o') + 1])
if a[1] == 'extractcd':
    stem = out.with_suffix('')
    out.write_text('3\\n1 0 4 2352 "%s01.bin" 0\\n' % stem.name)
    for n, ext in ((1, 'bin'), (2, 'raw'), (3, 'bin')):
        Path('%s%02d.%s' % (stem, n, ext)).write_bytes(b'd' * 10)
elif a[1] == 'createcd':
    out.write_bytes(b'CHD')
else:
    sys.exit(2)
""")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return str(script)

    def test_chd_to_gdi_is_planned_and_asks_for_chdman(self):
        p = cc.plan(self.f("sa.chd"), "gdi", {"chdman": "chdman"})
        self.assertEqual((p.how, p.name), ("chd", "sa.gdi"))
        with self.assertRaisesRegex(cc.CopyError, "needs chdman"):
            cc.plan(self.f("sb.chd"), "gdi", {})
        self.assertEqual(cc.wanted_kind(self.f("sc.chd"), ("gdi",)), "gdi")  # a way exists; the card says Make copy as GDI
        self.assertEqual(cc.wanted_kind(self.f("sd.gdi"), ("gdi",)), "same")
        self.assertEqual(cc.wanted_kind(self.f("se.chd"), ("gdi", "cue", "chd")), "same")  # it already is one of them
        self.assertEqual(cc.wanted_kind(self.f("sf.cue"), ("chd",)), "chd")

    @unittest.skipIf(os.name == "nt", "the stand-in tool is a script with a shebang line")
    def test_chd_to_gdi_moves_the_sheet_and_every_track(self):
        tool = self.fake_chdman()
        dest = self.root / "recomp"
        made = cc.run(cc.plan(self.f("sa.chd"), "gdi", {"chdman": tool}), dest)
        self.assertEqual(made, dest / "sa.gdi")
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["sa.gdi", "sa01.bin", "sa02.raw", "sa03.bin"])  # no work folder left

    @unittest.skipIf(os.name == "nt", "the stand-in tool is a script with a shebang line")
    def test_gdi_copy_refuses_if_any_file_is_already_there_and_changes_nothing(self):
        tool = self.fake_chdman()
        dest = self.root / "recomp"
        dest.mkdir()
        (dest / "sa02.raw").write_bytes(b"mine")
        with self.assertRaisesRegex(cc.CopyError, "already there"):
            cc.run(cc.plan(self.f("sa.chd"), "gdi", {"chdman": tool}), dest)
        self.assertEqual([p.name for p in dest.iterdir()], ["sa02.raw"])
        self.assertEqual((dest / "sa02.raw").read_bytes(), b"mine")

    @unittest.skipIf(os.name == "nt", "the stand-in tool is a script with a shebang line")
    def test_gdi_to_chd_makes_one_file(self):
        tool = self.fake_chdman()
        made = cc.run(cc.plan(self.f("g.gdi"), "chd", {"chdman": tool}), self.root / "out")
        self.assertEqual((made.name, made.read_bytes()), ("g.chd", b"CHD"))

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
