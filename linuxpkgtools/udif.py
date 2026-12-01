"""Random-access reader for Apple UDIF (.dmg) images. Stdlib only.

Supports raw, zero, zlib (UDZO), bzip2 (UDBZ) and LZMA (ULMO) chunks. ADC and LZFSE (ULFO/ULMO)
chunks raise DmgError with a clear message.
"""
import bisect
import bz2
import lzma
import plistlib
import struct
import zlib
from collections import OrderedDict

from . import _parallel

_CACHE_CHUNKS = 24

SECTOR = 512


class DmgError(Exception):
    pass


CT_ZERO, CT_RAW, CT_IGNORE = 0, 1, 2
CT_ADC, CT_ZLIB, CT_BZ2, CT_LZFSE, CT_LZMA = 0x80000004, 0x80000005, 0x80000006, 0x80000007, 0x80000008
CT_COMMENT, CT_TERM = 0x7FFFFFFE, 0xFFFFFFFF


class Partition:
    """One blkx table: a run of sectors, readable at byte granularity."""

    def __init__(self, dmg, name, first_sector, sector_count, data_offset, chunks):
        self.dmg = dmg
        self.name = name
        self.first_sector = first_sector
        self.sector_count = sector_count
        self.size = sector_count * SECTOR
        self._data_offset = data_offset
        self._chunks = chunks  # (start_sector_rel, count, type, off, len)
        self._starts = [c[0] for c in chunks]
        self._cache = OrderedDict()

    def _raw_chunk(self, idx):
        """The stored bytes of a chunk (file I/O, so only ever called from one thread)."""
        start, count, typ, off, length = self._chunks[idx]
        fh = self.dmg._fh
        fh.seek(self._data_offset + off)
        raw = fh.read(length)
        if len(raw) != length:
            raise DmgError("truncated DMG data")
        return raw

    @staticmethod
    def _decode(typ, raw, want):
        """Turn stored bytes into the chunk's contents. Pure, so independent chunks can run on several threads
        (zlib, bz2 and lzma release the interpreter lock while they work)."""
        if typ == CT_RAW:
            data = raw
        elif typ == CT_ZLIB:
            try:
                data = zlib.decompress(raw)
            except zlib.error as e:
                raise DmgError(f"corrupt zlib chunk: {e}")
        elif typ == CT_BZ2:
            try:
                data = bz2.decompress(raw)
            except (OSError, ValueError) as e:
                raise DmgError(f"corrupt bzip2 chunk: {e}")
        elif typ == CT_LZMA:
            try:
                data = lzma.decompress(raw)
            except lzma.LZMAError as e:
                raise DmgError(f"corrupt lzma chunk: {e}")
        elif typ == CT_LZFSE:
            try:
                import lzfse
            except ImportError:
                raise DmgError("this DMG uses LZFSE compression; install the 'lzfse' Python package (pip install lzfse)")
            try:
                data = lzfse.decompress(raw)
            except lzfse.error as e:
                raise DmgError(f"corrupt LZFSE chunk: {e}")
        elif typ == CT_ADC:
            raise DmgError("this DMG uses ADC compression (UDCO), which is not supported")
        else:
            raise DmgError(f"unknown DMG chunk type {typ:#x}")
        if len(data) != want:
            raise DmgError("decompressed chunk has wrong size")
        return data

    def _remember(self, idx, data):
        self._cache[idx] = data
        self._cache.move_to_end(idx)
        while len(self._cache) > _CACHE_CHUNKS:
            self._cache.popitem(last=False)

    def _chunk_bytes(self, idx):
        if idx in self._cache:
            self._cache.move_to_end(idx)
            return self._cache[idx]
        start, count, typ, off, length = self._chunks[idx]
        want = count * SECTOR
        data = bytes(want) if typ in (CT_ZERO, CT_IGNORE) else self._decode(typ, self._raw_chunk(idx), want)
        self._remember(idx, data)
        return data

    def prefetch(self, offset: int, chunks: int = 10):
        """Start decoding the chunks from byte `offset` onwards ahead of time (a hint; never an error)."""
        if offset < 0 or offset >= self.size:
            return
        first = max(0, bisect.bisect_right(self._starts, offset // SECTOR) - 1)
        try:
            self._prefetch(range(first, min(first + chunks, len(self._chunks))))
        except DmgError:
            pass          # a corrupt chunk is reported when the data is actually read

    def _prefetch(self, indices):
        """Decode several uncached chunks at once. Raw bytes are read here, one after another; the decoding runs on
        the shared pool. Results are stored in the cache for `_chunk_bytes` to find."""
        pool = _parallel.pool()
        todo = [i for i in dict.fromkeys(indices)
                if i not in self._cache and self._chunks[i][2] not in (CT_ZERO, CT_IGNORE, CT_RAW)]
        if pool is None or len(todo) < 2:
            return
        todo = todo[:_CACHE_CHUNKS - 2]          # never prefetch more than the cache can hold
        jobs = [(i, pool.submit(self._decode, self._chunks[i][2], self._raw_chunk(i), self._chunks[i][1] * SECTOR))
                for i in todo]
        for i, fut in jobs:
            self._remember(i, fut.result())

    def read(self, offset: int, n: int) -> bytes:
        if offset < 0 or n < 0:
            raise DmgError("bad read")
        end = min(offset + n, self.size)
        if end - offset > SECTOR * 2048:       # a read spanning several chunks: decode the missing ones together
            first = max(0, bisect.bisect_right(self._starts, offset // SECTOR) - 1)
            last = bisect.bisect_right(self._starts, (end - 1) // SECTOR)
            self._prefetch(range(first, min(last, len(self._chunks))))
        out = []
        pos = offset
        while pos < end:
            sec = pos // SECTOR
            i = bisect.bisect_right(self._starts, sec) - 1
            if i < 0:
                raise DmgError("read before first chunk")
            start, count, *_ = self._chunks[i]
            if sec >= start + count:
                # gap between chunks: treat as zeros up to next chunk
                nxt = self._chunks[i + 1][0] * SECTOR if i + 1 < len(self._chunks) else end
                take = min(nxt, end) - pos
                out.append(bytes(take)); pos += take
                continue
            data = self._chunk_bytes(i)
            rel = pos - start * SECTOR
            take = min(len(data) - rel, end - pos)
            out.append(data[rel:rel + take]); pos += take
        return b"".join(out)


class UdifImage:
    def __init__(self, path: str):
        self._fh = open(path, "rb")
        try:
            self._parse()
        except Exception:
            self._fh.close()
            raise

    def close(self):
        self._fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _parse(self):
        fh = self._fh
        fh.seek(0, 2)
        size = fh.tell()
        if size < 512:
            raise DmgError("file too small for a DMG")
        fh.seek(size - 512)
        k = fh.read(512)
        if k[:4] != b"koly":
            raise DmgError("no UDIF trailer ('koly'); not a compressed/UDIF dmg "
                           "(raw HFS/ISO images are not handled here)")
        xoff, xlen = struct.unpack(">QQ", k[216:232])
        if xlen == 0 or xoff + xlen > size:
            raise DmgError("bad XML plist location in UDIF trailer")
        fh.seek(xoff)
        try:
            pl = plistlib.loads(fh.read(xlen))
            blkx = pl["resource-fork"]["blkx"]
        except Exception as e:
            raise DmgError(f"bad UDIF plist: {e}")
        self.partitions = []
        for b in blkx:
            d = b["Data"]
            if d[:4] != b"mish":
                raise DmgError("bad blkx table")
            first, count, doff = struct.unpack(">QQQ", d[8:32])
            n = struct.unpack(">I", d[200:204])[0]
            chunks = []
            for i in range(n):
                t, _c, s, c, o, l = struct.unpack(">IIQQQQ", d[204 + 40 * i:244 + 40 * i])
                if t == CT_TERM:
                    break
                if t == CT_COMMENT:
                    continue
                chunks.append((s, c, t, o, l))
            self.partitions.append(Partition(self, b.get("Name", ""), first, count, doff, chunks))
