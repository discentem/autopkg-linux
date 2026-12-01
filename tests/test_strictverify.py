import glob, os, shutil, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
from linuxpkgtools.strictverify import strict_verify
import fixtures as F

RC = os.environ.get("AUTOPKG_RCODESIGN") or os.path.join(ROOT, "work/rust/target3/release/rcodesign")
CHROME = os.path.join(ROOT, "work/cache/com.github.autopkg.pkg.googlechromepkg/downloads/GoogleChrome.pkg")
FIREFOX = os.path.join(ROOT, "work/apps/ff/Firefox.app")
have_rc = os.path.exists(RC)


class T(unittest.TestCase):
    @unittest.skipUnless(have_rc and os.path.exists(CHROME), "needs fork binary and Chrome pkg")
    def test_pkg_valid_with_pkgutil_style_chain(self):
        r = strict_verify(CHROME, rcodesign=RC)
        self.assertTrue(r.valid, r.reason)
        self.assertEqual(r.kind, "pkg")
        self.assertEqual(r.chain, ["Developer ID Installer: Google LLC (EQHXZ8M8AV)",
                                   "Developer ID Certification Authority", "Apple Root CA"])

    @unittest.skipUnless(have_rc and os.path.exists(CHROME), "needs fork binary and Chrome pkg")
    def test_pkg_header_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as d, open(CHROME, "rb") as f:
            head = bytearray(f.read(16384)); head[4538] ^= 1
            p = os.path.join(d, "t.pkg")
            with open(p, "wb") as o:
                o.write(head)
            self.assertFalse(strict_verify(p, rcodesign=RC).valid)

    @unittest.skipUnless(have_rc, "needs fork binary")
    def test_unsigned_xar_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "u.pkg")
            with open(p, "wb") as f:
                f.write(F.xar({"a": b"x"}))
            self.assertFalse(strict_verify(p, rcodesign=RC).valid)

    @unittest.skipUnless(have_rc and os.path.isdir(FIREFOX), "needs fork binary and Firefox.app")
    def test_app_requirement(self):
        ok = 'anchor apple generic and certificate leaf[subject.OU] = "43AQ936H96"'
        self.assertTrue(strict_verify(FIREFOX, ok, rcodesign=RC).valid)
        self.assertFalse(strict_verify(FIREFOX, ok.replace("43AQ936H96", "AAAAAAAAAA"), rcodesign=RC).valid)
        self.assertFalse(strict_verify(FIREFOX, "anchor apple", rcodesign=RC).valid)  # unsupported => closed

    ACROBAT = os.path.join(ROOT, "work/apps/dl/AcrobatUpd.pkg")

    @unittest.skipUnless(have_rc and os.path.exists(ACROBAT), "needs fork binary and the Acrobat 10.1.16 updater")
    def test_old_pkg_without_signed_attributes_and_expired_cert(self):
        """A 2017 Adobe pkg: CMS signature has no signed attributes (OpenSSL accepts it) and its certificate has
        expired, so it is only valid via its trusted RFC 3161 timestamp. Both used to be false rejections."""
        r = strict_verify(self.ACROBAT, rcodesign=RC)
        self.assertTrue(r.valid, r.reason)
        self.assertTrue(any("trusted timestamp" in f for f in r.findings), r.findings)
        self.assertFalse(strict_verify(self.ACROBAT, rcodesign=RC, at="2030-01-01T00:00:00Z").valid)  # explicit time: no fallback

    def test_missing_binary_fails_closed(self):
        r = strict_verify(__file__, rcodesign="/nonexistent/rcodesign")
        self.assertFalse(r.valid)

    @unittest.skipUnless(have_rc, "needs fork binary")
    def test_stock_rcodesign_without_verify_strict_fails_closed(self):
        stock = glob.glob(os.path.join(ROOT, "work/tools/rcodesign-dl/*/rcodesign"))
        if not stock:
            self.skipTest("stock rcodesign not downloaded")
        self.assertFalse(strict_verify(__file__, rcodesign=stock[0]).valid)


if __name__ == "__main__":
    unittest.main()
