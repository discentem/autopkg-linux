import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from linuxpkgtools.pathutil import glob_ci


class T(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); self.d = self._t.name
        os.makedirs(f"{self.d}/Cyberduck/Cyberduck.app/Contents")
        open(f"{self.d}/Cyberduck/Cyberduck.app/Contents/Info.plist", "w").close()
        os.makedirs(f"{self.d}/Foo.app"); os.makedirs(f"{self.d}/foo.app2")

    def tearDown(self):
        self._t.cleanup()

    def test_literal_case_difference(self):
        self.assertEqual(glob_ci(f"{self.d}/Cyberduck/CyberDuck.app"), [f"{self.d}/Cyberduck/Cyberduck.app"])

    def test_wildcards_and_deep_paths(self):
        self.assertEqual(glob_ci(f"{self.d}/cyberduck/*.APP/contents/info.plist"),
                         [f"{self.d}/Cyberduck/Cyberduck.app/Contents/Info.plist"])

    def test_exact_case_wins_and_no_match_is_empty(self):
        self.assertEqual(glob_ci(f"{self.d}/Foo.app"), [f"{self.d}/Foo.app"])
        self.assertEqual(glob_ci(f"{self.d}/nope*"), [])


if __name__ == "__main__":
    unittest.main()
