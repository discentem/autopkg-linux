import os, plistlib, shutil, stat, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT]
from linuxpkgtools import XarArchive, expand_flat_pkg, extract_payload
from linuxpkgtools import bom
from linuxpkgtools.pkgbuild import PkgBuildError, build_component_pkg, build_from_request, flatten_dir, parse_pkgbuild_args

CHROME_PKG = os.path.join(ROOT, "work/pkgb/chrome.pkg")


class Cksum(unittest.TestCase):
    def test_matches_coreutils_cksum(self):
        """BOM checksums are POSIX cksum, not zlib CRC-32; coreutils `cksum` (default CRC) is an independent oracle."""
        if not shutil.which("cksum"):
            self.skipTest("no cksum(1)")
        for data in (b"", b"a", b"hello world\n", os.urandom(5000), os.urandom(3 << 20) + b"x"):
            with tempfile.NamedTemporaryFile() as f:
                f.write(data); f.flush()
                out = subprocess.run(["cksum", "--algorithm=crc", f.name] if False else ["cksum", f.name], capture_output=True, text=True).stdout.split()
            self.assertEqual(bom.cksum(data), int(out[0]), f"len {len(data)}")

    def test_apple_known_vector(self):
        self.assertEqual(bom.cksum(b"Versions/Current/Google Chrome Framework"), 2298319501)   # from a real Apple BOM


class Build(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); self.d = self._t.name
        r = self.root = os.path.join(self.d, "root"); os.makedirs(r + "/Applications/Foo.app/Contents/MacOS")
        with open(r + "/Applications/Foo.app/Contents/MacOS/Foo", "wb") as f:
            f.write(b"#!/bin/sh\n"); os.fchmod(f.fileno(), 0o755)
        with open(r + "/Applications/Foo.app/Contents/Info.plist", "wb") as f:
            plistlib.dump({"CFBundleIdentifier": "com.example.foo", "CFBundleShortVersionString": "1.2", "CFBundleVersion": "12"}, f)
        os.symlink("Foo.app/Contents/MacOS/Foo", r + "/Applications/foo-link")
        with open(r + "/Applications/.DS_Store", "wb") as f:
            f.write(b"junk")
        self.out = os.path.join(self.d, "o.pkg")

    def tearDown(self):
        self._t.cleanup()

    def build(self, **kw):
        kw.setdefault("chown", [{"path": "Applications", "user": "root", "group": "admin"}])
        return build_component_pkg(self.root, self.out, "com.example.foo", "1.2", **kw)

    def read(self):
        with XarArchive(self.out) as x:
            return {e.path: e for e in bom.read_bom(x.read("Bom"))}, x.read("PackageInfo"), x.names()

    def test_structure_ownership_and_filters(self):
        r = self.build()
        entries, pinfo, names = self.read()
        self.assertEqual(sorted(names), ["Bom", "PackageInfo", "Payload"])
        self.assertNotIn("./Applications/.DS_Store", entries)                 # pkgbuild's default filter
        app = entries["./Applications/Foo.app"]
        self.assertEqual((app.uid, app.gid), (0, 80))                          # root:admin from the chown entry
        self.assertEqual(entries["./Applications/foo-link"].mode, 0o120755)    # symlink normalised to macOS 0755
        self.assertEqual(entries["./Applications/foo-link"].crc, bom.cksum(b"Foo.app/Contents/MacOS/Foo"))
        self.assertEqual(entries["./Applications/Foo.app/Contents/MacOS/Foo"].mode, 0o100755)
        self.assertEqual(r["paths_without_chown"], 0)
        self.assertIn(b'identifier="com.example.foo"', pinfo)
        self.assertIn(b'CFBundleShortVersionString="1.2"', pinfo)
        self.assertIn(b'<bundle path="./Applications/Foo.app"', pinfo)

    def test_chown_mode_applies_below_a_directory_not_to_it(self):
        self.build(chown=[{"path": "Applications", "user": "root", "group": "wheel", "mode": "0750"}])
        entries, _p, _n = self.read()
        self.assertEqual(entries["./Applications"].mode & 0o7777, os.stat(self.root + "/Applications").st_mode & 0o7777)  # untouched
        self.assertEqual(entries["./Applications/Foo.app"].mode & 0o7777, 0o750)

    def test_payload_round_trips_through_our_reader(self):
        self.build()
        x = os.path.join(self.d, "x"); expand_flat_pkg(self.out, x)
        p = os.path.join(self.d, "p"); extract_payload(os.path.join(x, "Payload"), p)
        with open(os.path.join(p, "Applications/Foo.app/Contents/MacOS/Foo"), "rb") as f:
            self.assertEqual(f.read(), b"#!/bin/sh\n")
        self.assertEqual(os.readlink(os.path.join(p, "Applications/foo-link")), "Foo.app/Contents/MacOS/Foo")

    def test_scripts_included_and_listed(self):
        sd = os.path.join(self.d, "scripts"); os.makedirs(sd)
        with open(sd + "/postinstall", "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(sd + "/postinstall", 0o755)
        self.build(scripts=sd)
        _e, pinfo, names = self.read()
        self.assertIn("Scripts", names); self.assertIn(b'<postinstall file="./postinstall"', pinfo)
        os.chmod(sd + "/postinstall", 0o644)
        with self.assertRaises(PkgBuildError):
            self.build(scripts=sd)                                              # non-executable script refused

    def test_invalid_input_rejected(self):
        for kw in ({"identifier": "nodots"}, {"identifier": "bad id!.x"}, {"version": "no digits"}):
            args = dict(identifier="com.example.foo", version="1.2"); args.update(kw)
            with self.assertRaises(PkgBuildError):
                build_component_pkg(self.root, self.out, args["identifier"], args["version"])
        with self.assertRaises(PkgBuildError):
            self.build(chown=[{"path": "../etc", "user": "root", "group": "wheel"}])
        with self.assertRaises(PkgBuildError):
            self.build(chown=[{"path": "Applications", "user": "notamacuser", "group": "wheel"}])
        with self.assertRaises(PkgBuildError):
            self.build(chown=[{"path": "Missing", "user": "root", "group": "wheel"}])

    def test_pkgbuild_args(self):
        self.assertEqual(parse_pkgbuild_args(["--install-location", "/Applications"])["install_location"], "/Applications")
        with self.assertRaises(PkgBuildError):
            parse_pkgbuild_args(["--sign", "Developer ID"])                    # unsupported => refuse, never ignore
        self.build(filters=[r"/\.DS_Store$", r"Foo\.app/Contents/MacOS"])
        entries, _p, _n = self.read()
        self.assertNotIn("./Applications/Foo.app/Contents/MacOS/Foo", entries)

    def test_request_interface_like_autopkgserver(self):
        out = build_from_request({"pkgroot": self.root, "pkgdir": self.d, "pkgname": "Foo", "id": "com.example.foo",
                                  "version": "1.2", "pkgtype": "flat", "infofile": "", "scripts": "",
                                  "chown": [{"path": "Applications", "user": "root", "group": "admin"}], "pkgbuild_args": []})
        self.assertEqual(out, os.path.join(self.d, "Foo.pkg")); self.assertTrue(os.path.exists(out))
        with self.assertRaises(PkgBuildError):
            build_from_request({"pkgroot": self.root, "pkgdir": self.d, "pkgname": "Foo.pkg", "id": "com.example.foo",
                                "version": "1.2", "pkgtype": "flat"})           # ".pkg" in the name is refused, like the server

    def test_flatten_dir_round_trip(self):
        self.build()
        x = os.path.join(self.d, "x"); expand_flat_pkg(self.out, x)
        again = os.path.join(self.d, "again.pkg"); flatten_dir(x, again)
        with XarArchive(again) as a, XarArchive(self.out) as b:
            self.assertEqual(sorted(a.names()), sorted(b.names()))
            for n in b.names():
                self.assertEqual(a.read(n), b.read(n))                          # verifies every checksum on the way


class BomRoundTrip(unittest.TestCase):
    def test_writer_reader_roundtrip(self):
        es = [bom.BomEntry(".", bom.TYPE_DIR, 0o40755, 0, 0, 1, 96, 0), bom.BomEntry("./a", bom.TYPE_FILE, 0o100644, 0, 80, 5, 3, 7),
              bom.BomEntry("./l", bom.TYPE_LINK, 0o120755, 0, 0, 5, 1, 9, "a")]
        self.assertEqual(bom.read_bom(bom.build_bom(es)), sorted(es, key=lambda e: e.path))

    def test_many_paths_span_several_leaves(self):
        es = [bom.BomEntry(".", bom.TYPE_DIR, 0o40755)] + [bom.BomEntry(f"./f{i:04d}", bom.TYPE_FILE, 0o100644, size=i, crc=i) for i in range(900)]
        self.assertEqual(len(bom.read_bom(bom.build_bom(es))), 901)

    @unittest.skipUnless(os.path.exists(CHROME_PKG), "needs the downloaded Chrome pkg")
    def test_real_apple_bom_parses_and_rebuilds_identically(self):
        with XarArchive(CHROME_PKG) as x:
            real = bom.read_bom(x.read("GoogleChrome.pkg/Bom"))
        self.assertEqual(len(real), 745)
        self.assertEqual(bom.read_bom(bom.build_bom(real)), real)


if __name__ == "__main__":
    unittest.main()
