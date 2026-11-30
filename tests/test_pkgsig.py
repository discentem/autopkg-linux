import glob, os, shutil, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
from pkgtools.pkgsig import check_pkg_signature, find_rcodesign
import fixtures as F

RC = find_rcodesign() or next(iter(glob.glob(os.path.join(ROOT, "work/tools/rcodesign-dl/*/rcodesign"))), None)
CHROME = os.path.join(ROOT, "work/cache/com.github.autopkg.pkg.googlechromepkg/downloads/GoogleChrome.pkg")
needs = unittest.skipUnless(RC and os.path.exists(CHROME) and shutil.which("openssl"),
                            "needs rcodesign, openssl and the downloaded Chrome pkg")


class T(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory(); self.d = self._t.name
    def tearDown(self):
        self._t.cleanup()

    def head(self, n=16384, patch=None):
        """First n bytes of the real pkg (header+TOC+checksum+signatures), optionally patched."""
        with open(CHROME, "rb") as f:
            b = bytearray(f.read(n))
        if patch:
            patch(b)
        p = os.path.join(self.d, "p.pkg")
        with open(p, "wb") as f:
            f.write(b)
        return p

    @needs
    def test_real_pkg_valid_with_pkgutil_style_names(self):
        r = check_pkg_signature(CHROME, rcodesign=RC)
        self.assertTrue(r.valid, r.reason)
        self.assertEqual(r.authority_names, ["Developer ID Installer: Google LLC (EQHXZ8M8AV)",
                                             "Developer ID Certification Authority", "Apple Root CA"])

    @needs
    def test_untouched_truncated_copy_still_verifies_signature(self):
        self.assertTrue(check_pkg_signature(self.head(), rcodesign=RC, verify_contents=False).valid)

    @needs
    def test_tampered_toc_checksum_rejected(self):
        # heap_start for this pkg is 4538; byte 0 of the heap is the TOC checksum
        r = check_pkg_signature(self.head(patch=lambda b: b.__setitem__(4538, b[4538] ^ 1)),
                                rcodesign=RC, verify_contents=False)
        self.assertFalse(r.valid); self.assertIn("checksum", r.reason)

    @needs
    def test_tampered_toc_rejected(self):
        # change a byte of the compressed TOC: either zlib fails or checksum mismatches
        r = check_pkg_signature(self.head(patch=lambda b: b.__setitem__(100, b[100] ^ 1)),
                                rcodesign=RC, verify_contents=False)
        self.assertFalse(r.valid)

    @needs
    def test_tampered_signature_rejected(self):
        r = check_pkg_signature(self.head(patch=lambda b: b.__setitem__(4538 + 276 + 3000, b[4538 + 276 + 3000] ^ 1)),
                                rcodesign=RC, verify_contents=False)
        self.assertFalse(r.valid)

    @needs
    def test_wrong_root_rejected(self):
        fake = os.path.join(self.d, "fake.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", os.devnull,
                        "-subj", "/CN=Apple Root CA", "-days", "1", "-out", fake], capture_output=True, check=True)
        r = check_pkg_signature(CHROME, rcodesign=RC, root_pem=fake, verify_contents=False)
        self.assertFalse(r.valid)

    def test_unsigned_pkg_rejected(self):
        p = os.path.join(self.d, "u.pkg")
        with open(p, "wb") as f:
            f.write(F.xar({"a": b"x"}))
        r = check_pkg_signature(p, rcodesign=RC or "/bin/true")
        self.assertFalse(r.valid)

    def test_missing_rcodesign_fails_closed(self):
        r = check_pkg_signature(CHROME if os.path.exists(CHROME) else __file__, rcodesign="/nonexistent/rcodesign")
        self.assertFalse(r.valid)


if __name__ == "__main__":
    unittest.main()
