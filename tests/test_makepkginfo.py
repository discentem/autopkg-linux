import hashlib, io, os, plistlib, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
from pkgtools import makepkginfo as mk
from pkgtools import pkginfo as pi
from pkgtools.pkgbuild import build_component_pkg


def run(*argv):
    out, err = io.BytesIO(), io.StringIO()
    rc = mk.run(list(argv), out, err)
    return rc, (plistlib.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()


class Versions(unittest.TestCase):
    def test_ordering(self):
        c = pi.version_cmp
        self.assertEqual(c("1.0", "1.0.0"), 0)            # padded
        self.assertEqual(c("10.9", "10.10"), -1)          # numeric, not lexical
        self.assertEqual(c("2.0", "1.99.99"), 1)
        self.assertEqual(c("1.0b1", "1.0"), 1)
        self.assertEqual(pi.max_version(["1.2", "1.10", "1.9"]), "1.10")

    def test_name_and_version(self):
        self.assertEqual(pi.name_and_version("Firefox-161.0"), ("Firefox", "161.0"))
        self.assertEqual(pi.name_and_version("My-App-2.1"), ("My-App", "2.1"))
        self.assertEqual(pi.name_and_version("Foo--1.2"), ("Foo", "1.2"))
        self.assertEqual(pi.name_and_version("NoVersion"), ("NoVersion", ""))
        self.assertEqual(pi.name_and_version("Thing-beta"), ("Thing-beta", ""))


class InstallsItems(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def app(self, name, plist, exe=True):
        root = os.path.join(self.d, name)
        os.makedirs(os.path.join(root, "Contents", "MacOS"))
        with open(os.path.join(root, "Contents", "Info.plist"), "wb") as f:
            plistlib.dump(plist, f)
        return root

    def test_application(self):
        p = self.app("Foo.app", {"CFBundleName": "Foo", "CFBundleIdentifier": "com.x.foo",
                                 "CFBundleShortVersionString": "2.5", "CFBundleVersion": "250",
                                 "LSMinimumSystemVersion": "11.0"})
        i = pi.create_installs_item(p)
        self.assertEqual(i["type"], "application")
        self.assertEqual(i["version_comparison_key"], "CFBundleShortVersionString")
        self.assertEqual((i["CFBundleIdentifier"], i["minosversion"], i["path"]), ("com.x.foo", "11.0", p))

    def test_min_os_by_architecture_takes_highest(self):
        p = self.app("A.app", {"CFBundleShortVersionString": "1.0",
                               "LSMinimumSystemVersionByArchitecture": {"x86_64": "10.15", "arm64": "11.0"}})
        self.assertEqual(pi.create_installs_item(p)["minosversion"], "11.0")

    def test_odd_short_version_switches_to_bundle_version(self):
        p = self.app("B.app", {"CFBundleShortVersionString": "v1", "CFBundleVersion": "77"})
        self.assertEqual(pi.create_installs_item(p)["version_comparison_key"], "CFBundleVersion")

    def test_plist_file_and_plain_file(self):
        pl = os.path.join(self.d, "x.plist")
        with open(pl, "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": "3.1"}, f)
        self.assertEqual(pi.create_installs_item(pl)["type"], "plist")
        plain = os.path.join(self.d, "data.bin")
        with open(plain, "wb") as f:
            f.write(b"hello")
        i = pi.create_installs_item(plain)
        self.assertEqual((i["type"], i["md5checksum"]), ("file", hashlib.md5(b"hello").hexdigest()))

    def test_missing_files_are_skipped_with_a_warning(self):
        rc, info, err = run("-f", os.path.join(self.d, "nope"))
        self.assertEqual(rc, 0)
        self.assertIn("doesn't exist. Skipping", err)
        self.assertNotIn("installs", info)


class FlatPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        root = os.path.join(cls.d, "root", "Applications", "Foo.app", "Contents")
        os.makedirs(root)
        with open(os.path.join(root, "Info.plist"), "w") as f:
            f.write("x" * 5000)
        cls.pkg = os.path.join(cls.d, "Foo-1.4.2.pkg")
        build_component_pkg(os.path.join(cls.d, "root"), cls.pkg, "com.example.foo", "1.4.2", min_os_version="12.0")

    def test_receipts_version_name_hash(self):
        rc, info, _ = run(self.pkg)
        self.assertEqual(rc, 0)
        self.assertEqual((info["name"], info["version"]), ("Foo", "1.4.2"))
        self.assertEqual([(r["packageid"], r["version"]) for r in info["receipts"]], [("com.example.foo", "1.4.2")])
        self.assertEqual(info["installer_item_hash"], hashlib.sha256(open(self.pkg, "rb").read()).hexdigest())
        self.assertEqual(info["installer_item_size"], os.path.getsize(self.pkg) // 1024)
        self.assertEqual((info["uninstall_method"], info["uninstallable"]), ("removepackages", True))
        self.assertEqual(info["installer_item_location"], "Foo-1.4.2.pkg")
        self.assertIs(info["autoremove"], False)
        self.assertEqual(info["catalogs"], ["testing"])
        self.assertIn("_metadata", info)
        self.assertEqual(info["installed_size"], sum(r["installed_size"] for r in info["receipts"]))

    def test_overrides(self):
        rc, info, _ = run(self.pkg, "--name=Bar", "--displayname=The Bar", "-c", "production", "--pkgvers=9",
                          "--unattended_install", "--arch=arm64", "--minimum_os_version=14.0")
        self.assertEqual(rc, 0)
        self.assertEqual((info["name"], info["display_name"], info["version"]), ("Bar", "The Bar", "9"))
        self.assertEqual((info["catalogs"], info["supported_architectures"]), (["production"], ["arm64"]))
        self.assertIs(info["unattended_install"], True)
        self.assertEqual(info["minimum_os_version"], "14.0")

    def test_uninstaller_item(self):
        rc, info, _ = run(self.pkg, "--uninstallerpkg", self.pkg)
        self.assertEqual((info["uninstall_method"], info["uninstaller_item_hash"]),
                         ("uninstall_package", hashlib.sha256(open(self.pkg, "rb").read()).hexdigest()))

    def test_unsupported_and_bad_input_fail_loudly(self):
        self.assertEqual(run(self.pkg, "--installer-choices-xml")[0], 1)
        self.assertEqual(run("/no/such/file.pkg")[0], 1)
        self.assertEqual(run(os.path.join(self.d, "root"))[0], 1)       # not an installer item
        self.assertEqual(run(self.pkg, "--not-a-real-option")[0], 1)


class XarOrder(unittest.TestCase):
    def test_entries_listed_in_id_order_even_if_the_toc_is_stored_reversed(self):
        """`xar -tf` lists by file id; Munki builds the receipts array in that order (found by comparing with Munki 7.4.2)."""
        from fixtures import xar
        from pkgtools import XarArchive
        tree = {"core.pkg": {"Bom": b"b", "PackageInfo": b"<pkg-info/>"}, "admin.pkg": {"PackageInfo": b"<pkg-info/>"},
                "Distribution": b"<installer-gui-script/>"}
        want = ["core.pkg", "core.pkg/Bom", "core.pkg/PackageInfo", "admin.pkg", "admin.pkg/PackageInfo", "Distribution"]
        for reverse in (False, True):
            with tempfile.NamedTemporaryFile(suffix=".pkg") as f:
                f.write(xar(tree, reverse_toc=reverse)); f.flush()
                with XarArchive(f.name) as x:
                    self.assertEqual(x.names(), want, f"reverse_toc={reverse}")


class CommandSelection(unittest.TestCase):
    """Which makepkginfo runs is chosen explicitly (AUTOPKG_MAKEPKGINFO); there is no silent fallback."""

    MUNKI = "/usr/local/munki/makepkginfo"

    def setUp(self):
        self._saved = os.environ.pop("AUTOPKG_MAKEPKGINFO", None)

    def tearDown(self):
        os.environ.pop("AUTOPKG_MAKEPKGINFO", None)
        if self._saved is not None:
            os.environ["AUTOPKG_MAKEPKGINFO"] = self._saved

    def test_default_is_munkis_tool_unchanged(self):
        self.assertEqual(mk.command([self.MUNKI, "-f", "/x"]), [self.MUNKI, "-f", "/x"])

    def test_munki_can_be_requested_explicitly(self):
        os.environ["AUTOPKG_MAKEPKGINFO"] = "munki"
        self.assertEqual(mk.command([self.MUNKI, "-f", "/x"]), [self.MUNKI, "-f", "/x"])

    def test_pkgtools_is_an_explicit_opt_in_and_the_command_really_runs(self):
        import subprocess
        os.environ["AUTOPKG_MAKEPKGINFO"] = "pkgtools"
        cmd = mk.command([self.MUNKI, "--version"])
        self.assertEqual(cmd[0], sys.executable)
        self.assertNotIn(self.MUNKI, cmd)
        p = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=""))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("pkgtools-makepkginfo", p.stdout)
        self.assertIn("using the pkgtools Python implementation", p.stderr)     # it says so

    def test_the_selected_command_produces_a_pkginfo(self):
        import subprocess
        os.environ["AUTOPKG_MAKEPKGINFO"] = "pkgtools"
        cmd = mk.command([self.MUNKI, "-f", "/etc/hosts"])
        p = subprocess.run(cmd, capture_output=True, env=dict(os.environ, PYTHONPATH=""))
        self.assertEqual(plistlib.loads(p.stdout)["installs"][0]["path"], "/etc/hosts")

    def test_unknown_value_is_rejected(self):
        os.environ["AUTOPKG_MAKEPKGINFO"] = "python"
        with self.assertRaises(OSError):
            mk.command([self.MUNKI])


class DmgExtractionStaysSelective(unittest.TestCase):
    """makepkginfo reads one Info.plist from a drag-and-drop image. It once extracted the whole app (580 MB for
    Firefox, 20 s) to do so; this guards against that coming back."""
    DMG = os.path.join(ROOT, "work/apps/dl/Adium.dmg")

    @unittest.skipUnless(os.path.exists(DMG), "needs work/apps/dl/Adium.dmg")
    def test_only_a_handful_of_items_are_extracted(self):
        from pkgtools import hfsplus
        counts = []
        original = hfsplus.HfsPlusVolume.extract

        def counting(self, dest, only=None):
            n = original(self, dest, only)
            counts.append(n)
            return n

        hfsplus.HfsPlusVolume.extract = counting
        try:
            rc, info, _ = run(self.DMG)
        finally:
            hfsplus.HfsPlusVolume.extract = original
        self.assertEqual(rc, 0)
        self.assertEqual(info["installs"][0]["CFBundleIdentifier"], "com.adiumX.adiumX")
        self.assertLess(sum(counts), 20, f"extracted {sum(counts)} items; the whole app has thousands")
