import gzip, os, stat, sys, tempfile, unittest, zlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixtures as F
from linuxpkgtools import XarArchive, XarError, expand_flat_pkg, extract_payload, PayloadError
from linuxpkgtools.cpio import extract_cpio, CpioError
import io


class T(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); self.d = self._t.name
    def tearDown(self):
        self._t.cleanup()
    def w(self, name, data):
        p = os.path.join(self.d, name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def test_cpio_newc_and_odc(self):
        for blob in (F.payload_cpio(),):
            out = os.path.join(self.d, "o1"); extract_cpio(io.BytesIO(blob), out)
            run = os.path.join(out, "Applications/Foo.app/run")
            self.assertEqual(open(run, "rb").read(), b"#!/bin/sh\necho hi\n")
            self.assertEqual(stat.S_IMODE(os.stat(run).st_mode), 0o755)  # setuid dropped
            self.assertEqual(os.readlink(os.path.join(out, "Applications/link")), "Foo.app/run")
        o = os.path.join(self.d, "o2")
        extract_cpio(io.BytesIO(F.odc([("a", stat.S_IFREG | 0o600, b"x"), ("d", stat.S_IFDIR | 0o755, b"")])), o)
        self.assertEqual(open(os.path.join(o, "a"), "rb").read(), b"x")

    def test_cpio_hardlink(self):
        blob = F.newc([("a", stat.S_IFREG | 0o644, b"data", 2, 7), ("b", stat.S_IFREG | 0o644, b"", 2, 7)])
        o = os.path.join(self.d, "h"); extract_cpio(io.BytesIO(blob), o)
        self.assertEqual(open(os.path.join(o, "b"), "rb").read(), b"data")

    def test_cpio_traversal_rejected(self):
        blob = F.newc([("../evil", stat.S_IFREG | 0o644, b"x")])
        with self.assertRaises(ValueError):
            extract_cpio(io.BytesIO(blob), os.path.join(self.d, "t"))
        self.assertFalse(os.path.exists(os.path.join(self.d, "evil")))

    def test_cpio_no_write_through_symlink(self):
        outside = os.path.join(self.d, "outside"); os.mkdir(outside)
        blob = F.newc([("l", stat.S_IFLNK | 0o777, outside.encode()),
                       ("l/pwn", stat.S_IFREG | 0o644, b"x")])
        with self.assertRaises(CpioError):
            extract_cpio(io.BytesIO(blob), os.path.join(self.d, "t"))
        self.assertEqual(os.listdir(outside), [])

    def test_payload_wrappers(self):
        raw = F.payload_cpio()
        import bz2, lzma
        variants = {"gz": gzip.compress(raw), "bz": bz2.compress(raw), "xz": lzma.compress(raw),
                    "pbzx": F.pbzx(raw), "pbzx_raw": F.pbzx(raw, compress=False), "bare": raw}
        for k, blob in variants.items():
            o = os.path.join(self.d, k)
            extract_payload(self.w(k + ".bin", blob), o)
            self.assertTrue(os.path.exists(os.path.join(o, "Applications/Foo.app/run")), k)

    def test_payload_apple_archive_clear_error(self):
        with self.assertRaisesRegex(PayloadError, "Apple Archive"):
            extract_payload(self.w("aa", b"AA01" + b"\0" * 64), os.path.join(self.d, "x"))

    def test_xar_roundtrip_and_checksum(self):
        p = self.w("a.xar", F.xar({"dir": {"f": b"hello"}, "l": ("link", "dir/f")}))
        with XarArchive(p) as x:
            self.assertEqual(x.names(), ["dir", "dir/f", "l"])
            self.assertEqual(x.read("dir/f"), b"hello")
        bad = self.w("b.xar", F.xar({"f": b"hello"}, bad_checksum=True))
        with XarArchive(bad) as x, self.assertRaises(XarError):
            x.read("f")

    def test_xar_bad_magic(self):
        with self.assertRaises(XarError):
            XarArchive(self.w("n", b"notxar" * 10))

    def test_xar_traversal_rejected(self):
        # name with slash is refused at parse time
        with self.assertRaises(XarError):
            XarArchive(self.w("t.xar", F.xar({"a/b": b"x"})))

    def test_expand_flat_pkg(self):
        pkg = F.xar({"Distribution": b"<installer-gui-script/>",
                     "App.pkg": {"PackageInfo": b"<pkg-info/>", "Bom": b"BOM",
                                 "Payload": gzip.compress(F.payload_cpio()),
                                 "Scripts": gzip.compress(F.newc([("./postinstall", stat.S_IFREG | 0o755, b"#!/bin/sh\n")]))}})
        p = self.w("x.pkg", pkg); dest = os.path.join(self.d, "exp")
        expand_flat_pkg(p, dest)
        self.assertTrue(os.path.isfile(os.path.join(dest, "App.pkg/Payload")))  # plain --expand
        expand_flat_pkg(p, dest, purge=True, full=True)
        self.assertTrue(os.path.isfile(os.path.join(dest, "App.pkg/Payload/Applications/Foo.app/run")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "App.pkg/Scripts/postinstall")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "App.pkg/Bom")))
        with self.assertRaises(FileExistsError):
            expand_flat_pkg(p, dest)
        expand_flat_pkg(p, dest, purge=True)
        # skip_payload leaves other files, drops Payload
        d2 = os.path.join(self.d, "sk"); expand_flat_pkg(p, d2, skip_payload=True)
        self.assertFalse(os.path.exists(os.path.join(d2, "App.pkg/Payload")))
        self.assertTrue(os.path.isfile(os.path.join(d2, "App.pkg/Scripts")))



class XarOrder(unittest.TestCase):
    def test_entries_listed_in_id_order_even_if_the_toc_is_stored_reversed(self):
        """`xar -tf` lists by file id (productbuild stores the TOC reversed); found by comparing with Munki 7.4.2."""
        tree = {"core.pkg": {"Bom": b"b", "PackageInfo": b"<pkg-info/>"}, "admin.pkg": {"PackageInfo": b"<pkg-info/>"},
                "Distribution": b"<installer-gui-script/>"}
        want = ["core.pkg", "core.pkg/Bom", "core.pkg/PackageInfo", "admin.pkg", "admin.pkg/PackageInfo", "Distribution"]
        for reverse in (False, True):
            with tempfile.NamedTemporaryFile(suffix=".pkg") as f:
                f.write(F.xar(tree, reverse_toc=reverse)); f.flush()
                with XarArchive(f.name) as x:
                    self.assertEqual(x.names(), want, f"reverse_toc={reverse}")

if __name__ == "__main__":
    unittest.main()
