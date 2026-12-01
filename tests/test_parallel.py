import io, lzma, os, struct, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
import fixtures as F
from linuxpkgtools import _parallel, payload
from linuxpkgtools.payload import PayloadError, open_payload


def pbzx_stream(chunks):
    """chunks: list of (usize, data) written as-is, so tests can lie about sizes."""
    out = io.BytesIO(); out.write(b"pbzx"); out.write(struct.pack(">Q", 1 << 24))
    for usize, data in chunks:
        out.write(struct.pack(">QQ", usize, len(data))); out.write(data)
    return out.getvalue()


def read_all(blob):
    s = open_payload(io.BytesIO(blob))
    try:
        return s.read()
    finally:
        s.close()


class WithThreads:
    """Run the body with LINUXPKGTOOLS_THREADS set, restoring the environment and the shared pool afterwards."""
    def __init__(self, n): self.n = str(n)
    def __enter__(self):
        self.old = os.environ.get("LINUXPKGTOOLS_THREADS"); os.environ["LINUXPKGTOOLS_THREADS"] = self.n; _parallel._pool = None
    def __exit__(self, *a):
        if self.old is None: os.environ.pop("LINUXPKGTOOLS_THREADS", None)
        else: os.environ["LINUXPKGTOOLS_THREADS"] = self.old
        _parallel._pool = None


class Pbzx(unittest.TestCase):
    def test_serial_and_parallel_give_the_same_bytes_in_order(self):
        raws = [os.urandom(300000) + bytes([i]) * 70000 for i in range(20)]       # 20 chunks, more than any pool window
        blob = pbzx_stream([(len(r), lzma.compress(r)) for r in raws])
        want = b"".join(raws)
        for n in (1, 2, 8):
            with WithThreads(n):
                self.assertEqual(read_all(blob), want, f"threads={n}")

    def test_raw_and_xz_chunks_can_be_mixed(self):
        a, b, c = os.urandom(5000), b"x" * 90000, os.urandom(7000)
        blob = pbzx_stream([(len(a), a), (len(b), lzma.compress(b)), (len(c), c)])
        for n in (1, 4):
            with WithThreads(n):
                self.assertEqual(read_all(blob), a + b + c)

    def test_small_reads_do_not_depend_on_chunk_boundaries(self):
        raws = [bytes(range(256)) * 400 for _ in range(5)]
        blob = pbzx_stream([(len(r), lzma.compress(r)) for r in raws])
        with WithThreads(4):
            s = open_payload(io.BytesIO(blob)); got = bytearray()
            while True:
                piece = s.read(777)           # not a divisor of the chunk size
                if not piece: break
                got += piece
        self.assertEqual(bytes(got), b"".join(raws))

    def test_declared_size_must_match(self):
        raw = os.urandom(10000)
        for lie in (len(raw) - 1, len(raw) + 1):
            blob = pbzx_stream([(lie, lzma.compress(raw))])
            for n in (1, 4):
                with WithThreads(n), self.assertRaises(PayloadError):
                    read_all(blob)

    def test_a_chunk_that_expands_far_past_its_declared_size_is_refused_not_buffered(self):
        bomb = lzma.compress(b"\0" * (64 << 20))                # tiny on disk, 64 MiB when expanded
        blob = pbzx_stream([(1000, bomb)])
        with WithThreads(2), self.assertRaises(PayloadError):
            read_all(blob)

    def test_corrupt_and_unrecognised_chunks_are_errors(self):
        good = lzma.compress(os.urandom(4000))
        blob = pbzx_stream([(4000, good[:-20] + b"\xff" * 20)])
        with WithThreads(2), self.assertRaises(PayloadError):
            read_all(blob)
        with WithThreads(2), self.assertRaises(PayloadError):
            read_all(pbzx_stream([(10, b"not xz at all, and not the declared size")]))
        with WithThreads(2), self.assertRaises(PayloadError):
            read_all(pbzx_stream([(1 << 40, b"x")]))             # implausible declared size

    def test_truncated_stream(self):
        raw = os.urandom(50000)
        blob = pbzx_stream([(len(raw), lzma.compress(raw))])
        for cut in (len(blob) - 5, 20, 14):
            with WithThreads(2), self.assertRaises(PayloadError):
                read_all(blob[:cut])


class RealPackage(unittest.TestCase):
    PKG = os.path.join(ROOT, "work/cache/com.github.autopkg.pkg.googlechromepkg/downloads/GoogleChrome.pkg")

    @unittest.skipUnless(os.path.exists(PKG), "needs the Chrome pkg from a recipe run")
    def test_real_apple_built_payload_is_identical_serial_and_parallel(self):
        import hashlib
        from linuxpkgtools import XarArchive
        digests = {}
        for n in (1, 8):
            with WithThreads(n), tempfile.TemporaryDirectory() as d:
                with XarArchive(self.PKG) as x:
                    name = next(e.path for e in x if e.path.endswith("Payload"))
                    open(os.path.join(d, "Payload"), "wb").write(x.read(name))
                h = hashlib.sha256()
                s = open_payload(open(os.path.join(d, "Payload"), "rb"))
                for chunk in iter(lambda: s.read(1 << 20), b""):
                    h.update(chunk)
                digests[n] = h.hexdigest()
        self.assertEqual(digests[1], digests[8])


class RealDiskImage(unittest.TestCase):
    DMG = os.path.join(ROOT, "work/apps/dl/Adium.dmg")      # bzip2 chunks, thousands of small files

    @staticmethod
    def tree_digest(directory):
        import hashlib
        h = hashlib.sha256()
        for r, ds, fs in sorted(os.walk(directory)):
            ds.sort()
            for f in sorted(fs):
                p = os.path.join(r, f)
                h.update(os.path.relpath(p, directory).encode())
                h.update(os.readlink(p).encode() if os.path.islink(p) else open(p, "rb").read())
        return h.hexdigest()

    @unittest.skipUnless(os.path.exists(DMG), "needs work/apps/dl/Adium.dmg")
    def test_extraction_is_identical_at_any_thread_count(self):
        from linuxpkgtools.dmg import DmgImage
        digests = {}
        for n in (1, 8):
            with WithThreads(n), tempfile.TemporaryDirectory() as d, DmgImage(self.DMG) as im:
                im.extract(d)
                digests[n] = self.tree_digest(d)
        self.assertEqual(digests[1], digests[8])

    @unittest.skipUnless(os.path.exists(DMG), "needs work/apps/dl/Adium.dmg")
    def test_each_chunk_is_decoded_about_once(self):
        """Files are written in on-disk order. In catalog order VLC's image decoded every chunk 2.2 times."""
        from linuxpkgtools import udif
        from linuxpkgtools.dmg import DmgImage
        calls = []
        descriptor = udif.Partition.__dict__["_decode"]          # the staticmethod object itself, to restore exactly
        original = descriptor.__func__
        udif.Partition._decode = staticmethod(lambda typ, raw, want: (calls.append(1), original(typ, raw, want))[1])
        try:
            with WithThreads(1), tempfile.TemporaryDirectory() as d, DmgImage(self.DMG) as im:
                im.extract(d)
                stored = [c for c in im.volume.part._chunks if c[2] not in (udif.CT_ZERO, udif.CT_IGNORE)]
        finally:
            udif.Partition._decode = descriptor
        self.assertLessEqual(len(calls), len(stored) * 1.15, f"{len(calls)} decodes for {len(stored)} chunks")


if __name__ == "__main__":
    unittest.main()
