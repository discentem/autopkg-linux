import bz2, glob, os, plistlib, struct, sys, tempfile, unittest, zlib
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT]
from pkgtools.udif import UdifImage, DmgError, SECTOR
from pkgtools import extract_dmg


def build_udif(chunks_spec):
    """chunks_spec: list of (type, raw_sector_bytes). Returns dmg bytes (one partition)."""
    body = b""; table = []; sec = 0
    for typ, data in chunks_spec:
        nsec = len(data) // SECTOR
        if typ == 1: comp = data
        elif typ == 0x80000005: comp = zlib.compress(data)
        elif typ == 0x80000006: comp = bz2.compress(data)
        elif typ == 0: comp = b""
        table.append((typ, sec, nsec, len(body), len(comp))); body += comp; sec += nsec
    mish = bytearray(204)
    mish[:4] = b"mish"; struct.pack_into(">IQQQ", mish, 4, 1, 0, sec, 0)
    struct.pack_into(">I", mish, 200, len(table) + 1)
    for t, s, n, o, l in table:
        mish += struct.pack(">IIQQQQ", t, 0, s, n, o, l)
    mish += struct.pack(">IIQQQQ", 0xFFFFFFFF, 0, sec, 0, len(body), 0)
    pl = plistlib.dumps({"resource-fork": {"blkx": [{"Name": "p (Apple_HFS : 0)", "Data": bytes(mish)}]}})
    koly = bytearray(512); koly[:4] = b"koly"
    struct.pack_into(">QQ", koly, 216, len(body), len(pl))
    return body + pl + bytes(koly)


class T(unittest.TestCase):
    def test_chunk_types_and_boundaries(self):
        a = os.urandom(SECTOR * 2); b = bytes([7]) * SECTOR * 3; c = os.urandom(SECTOR)
        blob = build_udif([(1, a), (0x80000005, b), (0x80000006, c), (0, bytes(SECTOR * 2))])
        with tempfile.NamedTemporaryFile(suffix=".dmg") as f:
            f.write(blob); f.flush()
            with UdifImage(f.name) as img:
                p = img.partitions[0]
                want = a + b + c + bytes(SECTOR * 2)
                self.assertEqual(p.read(0, len(want)), want)
                self.assertEqual(p.read(SECTOR * 2 - 5, 20), want[SECTOR * 2 - 5:SECTOR * 2 + 15])  # crosses chunks
                self.assertEqual(p.read(len(want) - 10, 100), want[-10:])  # clamped at end

    def test_lzfse_clear_error(self):
        blob = build_udif([(1, bytes(SECTOR))])
        # patch chunk type to LZFSE
        i = blob.index(b"mish") + 204
        blob = blob[:i] + struct.pack(">I", 0x80000007) + blob[i + 4:]
        with tempfile.NamedTemporaryFile() as f:
            f.write(blob); f.flush()
            with UdifImage(f.name) as img, self.assertRaisesRegex(DmgError, "LZFSE"):
                img.partitions[0].read(0, 10)

    def test_not_a_dmg(self):
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"x" * 2000); f.flush()
            with self.assertRaises(DmgError):
                UdifImage(f.name)

    @unittest.skipUnless(glob.glob(os.path.join(ROOT, "work/cache/*/downloads/*.dmg")), "no downloaded real DMGs")
    def test_real_dmgs_extract_and_inner_pkgs_self_verify(self):
        from pkgtools import XarArchive
        for dmg in glob.glob(os.path.join(ROOT, "work/cache/*/downloads/*.dmg")):
            with tempfile.TemporaryDirectory() as d:
                self.assertGreater(extract_dmg(dmg, d), 0)
                for pkg in glob.glob(d + "/*.pkg"):
                    with XarArchive(pkg) as x:
                        for e in x:
                            if e.type == "file":
                                for _ in x.read_chunks(e):  # raises on checksum mismatch
                                    pass


if __name__ == "__main__":
    unittest.main()
