import os, stat, sys, tempfile, unittest, zipfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT]
from linuxpkgtools.zipextract import ZipExtractError, extract_zip


def add(z, name, data=b"", mode=0o100644, symlink=None):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    if symlink is not None:
        data, mode = symlink.encode(), 0o120777
    info.external_attr = (mode & 0xFFFF) << 16
    z.writestr(info, data)


class ZipExtract(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.zip = os.path.join(self.d, "a.zip")
        self.out = os.path.join(self.d, "out")
        self.outside = os.path.join(self.d, "outside")
        os.makedirs(self.outside)

    def build(self, fn):
        with zipfile.ZipFile(self.zip, "w") as z:
            fn(z)

    def test_framework_layout_survives(self):
        def fn(z):
            add(z, "A.app/Contents/Frameworks/F.framework/Versions/A/F", b"bin", 0o100755)
            add(z, "A.app/Contents/Frameworks/F.framework/Versions/A/Resources/Info.plist", b"<plist/>")
            add(z, "A.app/Contents/Frameworks/F.framework/Versions/Current", symlink="A")
            add(z, "A.app/Contents/Frameworks/F.framework/Resources", symlink="Versions/Current/Resources")
            add(z, "A.app/Contents/Frameworks/F.framework/F", symlink="Versions/Current/F")
        self.build(fn)
        extract_zip(self.zip, self.out)
        fw = os.path.join(self.out, "A.app/Contents/Frameworks/F.framework")
        self.assertTrue(os.path.islink(os.path.join(fw, "Versions/Current")))
        self.assertEqual(os.readlink(os.path.join(fw, "Versions/Current")), "A")
        self.assertTrue(os.path.isfile(os.path.join(fw, "Resources/Info.plist")))   # resolves through the links
        self.assertTrue(os.access(os.path.join(fw, "F"), os.X_OK))                  # execute bit kept

    def test_permissions_applied_but_never_setuid(self):
        def fn(z):
            add(z, "tool", b"x", 0o104755)       # set-uid
            add(z, "data", b"x", 0o100600)
            add(z, "dir/", b"", 0o040750)
            add(z, "dir/file", b"x", 0o100444)
        self.build(fn)
        extract_zip(self.zip, self.out)
        m = lambda p: stat.S_IMODE(os.stat(os.path.join(self.out, p)).st_mode)
        self.assertEqual(m("tool"), 0o755)          # no set-uid
        self.assertEqual(m("data"), 0o600)
        self.assertEqual(m("dir"), 0o750)
        self.assertEqual(m("dir/file"), 0o444)      # read-only stays read-only, as with unzip/ditto

    def test_cannot_write_through_a_symlink_to_outside(self):
        def fn(z):
            add(z, "link", symlink=self.outside)
            add(z, "link/pwned", b"gotcha")
        self.build(fn)
        with self.assertRaises(ZipExtractError):
            extract_zip(self.zip, self.out)
        self.assertEqual(os.listdir(self.outside), [])

    def test_cannot_write_through_a_symlink_to_a_file(self):
        victim = os.path.join(self.outside, "victim")
        open(victim, "w").write("original")
        def fn(z):
            add(z, "f", symlink=victim)
            add(z, "f", b"overwritten")
        self.build(fn)
        extract_zip(self.zip, self.out)
        self.assertEqual(open(victim).read(), "original")                 # the file the link pointed at is untouched
        self.assertFalse(os.path.islink(os.path.join(self.out, "f")))      # the later entry replaced the link itself

    def test_traversal_and_absolute_names_refused(self):
        for bad in ("../escape", "a/../../escape", "/abs/path"):
            def fn(z, bad=bad):
                add(z, bad, b"x")
            self.build(fn)
            try:
                extract_zip(self.zip, self.out)
            except ZipExtractError:
                pass
            self.assertFalse(os.path.exists(os.path.join(self.d, "escape")), bad)

    def test_special_files_refused(self):
        def fn(z):
            add(z, "fifo", b"", 0o010644)
        self.build(fn)
        with self.assertRaises(ZipExtractError):
            extract_zip(self.zip, self.out)

    def test_plain_zip_without_unix_attributes(self):
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("a/b.txt", b"hello")
        extract_zip(self.zip, self.out)
        self.assertEqual(open(os.path.join(self.out, "a/b.txt"), "rb").read(), b"hello")


if __name__ == "__main__":
    unittest.main()
