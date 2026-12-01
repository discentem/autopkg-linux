import glob, os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT]
from linuxpkgtools.dmgcache import MountCache
from linuxpkgtools.hfsplus import HfsPlusVolume

GE = glob.glob(os.path.join(ROOT, "work/cache/com.github.autopkg.pkg.google-earth/downloads/GoogleEarth.dmg"))
FF = os.path.join(ROOT, "work/apps/dl/Firefox.dmg")


class Patterns(unittest.TestCase):
    def test_status(self):
        c = HfsPlusVolume.compile_patterns
        st = HfsPlusVolume._status
        pats = c(["Install Google Earth*.pkg", "Foo.app/Contents"])
        self.assertEqual(st(pats, ["install google earth pro 7.pkg"]), 2)       # include
        self.assertEqual(st(pats, ["foo.app"]), 1)                              # ancestor only
        self.assertEqual(st(pats, ["foo.app", "contents", "info.plist"]), 2)    # under an included dir
        self.assertEqual(st(pats, ["foo.app", "macos"]), 0)                     # skip
        self.assertEqual(st(pats, ["other"]), 0)
        self.assertIsNone(c(["**/x"]))                                           # recursive glob => everything
        self.assertIsNone(c([""]))


@unittest.skipUnless(GE, "needs downloaded Google Earth DMG")
class Cache(unittest.TestCase):
    def setUp(self):
        self.cache = MountCache()

    def tearDown(self):
        self.cache.close_all()

    def test_selective_then_extend_then_full(self):
        d = self.cache.acquire(GE[0], ["Install Google Earth*.pkg"])
        names = os.listdir(d)
        self.assertTrue(any(n.startswith("Install Google Earth") for n in names))
        self.assertNotIn("Google Earth Update Helper.app", names)           # not asked for => not extracted
        self.assertTrue(self.cache.ensure(d, "Google Earth Update Helper.app"))   # extend in place
        self.assertTrue(os.path.isdir(os.path.join(d, "Google Earth Update Helper.app", "Contents")))
        self.assertEqual(self.cache.entry(d).extractions, 2)

    def test_once_per_run(self):
        a = self.cache.acquire(GE[0], ["Install Google Earth*.pkg"])
        b = self.cache.acquire(GE[0], ["Install Google Earth*.pkg"])          # same request: no second extraction
        c = self.cache.acquire(GE[0], None)                                    # full: one more, into the same dir
        self.assertEqual(a, b); self.assertEqual(b, c)
        self.assertEqual(self.cache.entry(a).extractions, 2)
        self.cache.acquire(GE[0], ["anything"])                                # already full: nothing to do
        self.assertEqual(self.cache.entry(a).extractions, 2)
        for _ in range(4):
            self.cache.release(a)

    def test_unreferenced_dropped_when_another_image_acquired(self):
        if not os.path.exists(FF):
            self.skipTest("needs Firefox DMG")
        a = self.cache.acquire(GE[0], ["Install*"]); self.cache.release(a)
        self.cache.acquire(FF, ["Firefox.app"])
        self.assertFalse(os.path.exists(a))                                    # freed

    def test_case_insensitive_like_the_volume(self):
        d = self.cache.acquire(GE[0], ["install google earth*.PKG"])
        self.assertTrue(any(n.startswith("Install Google Earth") for n in os.listdir(d)))

    def test_cleanup(self):
        d = self.cache.acquire(GE[0], ["Install*"])
        self.cache.close_all()
        self.assertFalse(os.path.exists(d))


if __name__ == "__main__":
    unittest.main()
