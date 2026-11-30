import json, os, plistlib, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "ci", "compare_runs.py")


def make_run(directory, results, pkginfo=None):
    os.makedirs(directory, exist_ok=True)
    json.dump(results, open(os.path.join(directory, "results.json"), "w"))
    for recipe, files in (pkginfo or {}).items():
        os.makedirs(os.path.join(directory, "pkginfo", recipe), exist_ok=True)
        for name, content in files.items():
            plistlib.dump(content, open(os.path.join(directory, "pkginfo", recipe, name), "wb"))


def ok(downloads=None):
    return {"status": "pass", "downloads": downloads if downloads is not None else {"App.dmg": "aaa"}}


class CompareRuns(unittest.TestCase):
    def run_compare(self, a, b):
        with tempfile.TemporaryDirectory() as d:
            make_run(os.path.join(d, "a"), *a)
            make_run(os.path.join(d, "b"), *b)
            p = subprocess.run([sys.executable, SCRIPT, "--a", os.path.join(d, "a"), "--b", os.path.join(d, "b")],
                               capture_output=True, text=True)
        return p.returncode, p.stdout

    PKGINFO = {"R.munki": {"x.plist": {"name": "X", "version": "1", "_metadata": {"created_by": "mac"}}}}

    def test_same_downloads_and_same_pkginfo_match_ignoring_metadata(self):
        other = {"R.munki": {"x.plist": {"name": "X", "version": "1", "_metadata": {"created_by": "linux"}}}}
        code, out = self.run_compare(({"R.munki": ok()}, self.PKGINFO), ({"R.munki": ok()}, other))
        self.assertEqual(code, 0, out)
        self.assertIn("MATCH           R.munki", out)

    def test_a_different_pkginfo_from_the_same_downloads_is_a_failure(self):
        other = {"R.munki": {"x.plist": {"name": "X", "version": "2", "_metadata": {}}}}
        code, out = self.run_compare(({"R.munki": ok(), "S.munki": ok()}, {**self.PKGINFO, "S.munki": {"s.plist": {"a": 1}}}),
                                     ({"R.munki": ok(), "S.munki": ok()}, {**other, "S.munki": {"s.plist": {"a": 1}}}))
        self.assertEqual(code, 1)
        self.assertIn("DIFFERS         R.munki", out)
        self.assertIn("macOS=", out)

    def test_linux_passing_where_macos_fails_is_flagged_as_too_permissive(self):
        code, out = self.run_compare(({"R.download": {"status": "fail", "reason": "signature mismatch"}, "S": ok()}, {}),
                                     ({"R.download": ok(), "S": ok()}, {}))
        self.assertEqual(code, 1)
        self.assertIn("TOO-PERMISSIVE  R.download", out)

    def test_linux_failing_where_macos_passes_is_a_gap(self):
        code, out = self.run_compare(({"R": ok(), "S": ok()}, {}), ({"R": {"status": "fail", "reason": "boom"}, "S": ok()}, {}))
        self.assertEqual(code, 1)
        self.assertIn("MISSING         R", out)

    def test_different_downloads_are_inconclusive_not_failures(self):
        code, out = self.run_compare(({"R": ok({"a.dmg": "1"}), "S": ok()}, {}), ({"R": ok({"a.dmg": "2"}), "S": ok()}, {}))
        self.assertEqual(code, 0, out)
        self.assertIn("INCONCLUSIVE    R", out)

    def test_a_network_failure_on_either_side_is_inconclusive_in_both_directions(self):
        for a, b in (({"status": "network"}, ok()), (ok(), {"status": "network"})):
            code, out = self.run_compare(({"R": a, "S": ok()}, {}), ({"R": b, "S": ok()}, {}))
            self.assertEqual(code, 0, out)
            self.assertIn("INCONCLUSIVE    R", out)
            self.assertNotIn("TOO-PERMISSIVE", out)

    def test_both_failing_is_reported_but_not_a_failure(self):
        code, out = self.run_compare(({"R": {"status": "fail"}, "S": ok()}, {}), ({"R": {"status": "fail"}, "S": ok()}, {}))
        self.assertEqual(code, 0)
        self.assertIn("BOTH-FAIL       R", out)

    def test_nothing_comparable_is_an_error_not_a_pass(self):
        code, out = self.run_compare(({"R": ok({"a": "1"})}, {}), ({"R": ok({"a": "2"})}, {}))
        self.assertEqual(code, 1)
        self.assertIn("nothing matched", out)

    def test_a_recipe_missing_from_one_side_is_a_failure(self):
        code, out = self.run_compare(({"R": ok(), "S": ok()}, {}), ({"R": ok()}, {}))
        self.assertEqual(code, 1)
        self.assertIn("MISSING         S", out)


if __name__ == "__main__":
    unittest.main()
