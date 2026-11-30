"""Open/extract pkg Payload and Scripts archives (cpio wrapped in gzip, bzip2,
xz, pbzx, or bare). Replaces `ditto -x -z` / `aa extract` for supported
formats."""
import bz2
import collections
import gzip
import io
import lzma
import struct
from typing import BinaryIO

from . import _parallel
from .cpio import CpioError, extract_cpio


class PayloadError(Exception):
    pass


# One pbzx chunk is at most this big when decompressed (Apple uses 16 MiB); the sizes in the stream are untrusted.
_MAX_CHUNK = 256 << 20


def _inflate_pbzx_chunk(data: bytes, usize: int) -> bytes:
    """Decode one xz chunk, checked against its declared size and never allowed to grow past it."""
    if data[:6] != b"\xfd7zXZ\x00":
        raise PayloadError("pbzx chunk is neither stored raw nor an xz stream")
    d = lzma.LZMADecompressor()
    try:
        out = d.decompress(data, max_length=usize + 1)
    except lzma.LZMAError as e:
        raise PayloadError(f"bad pbzx chunk: {e}")
    if len(out) != usize or not d.eof:
        raise PayloadError("pbzx chunk does not match its declared size")
    return out


class _PbzxReader(io.RawIOBase):
    """Stream-decode pbzx: 'pbzx', u64 chunk-size, then chunks of
    (u64 uncompressed_size, u64 compressed_length) + data. A chunk is stored raw
    when the two sizes are equal, otherwise xz. (Verified against a real Chrome
    pkg: the first-cut rule of "bit 24 means xz" was wrong.)

    Chunks are independent, so up to `workers` of them are decoded at once on the shared thread pool; they are still
    consumed in order, with a bounded window so memory stays at a few chunks."""

    def __init__(self, fh: BinaryIO):
        if fh.read(4) != b"pbzx":
            raise PayloadError("not a pbzx stream")
        self._fh = fh
        struct.unpack(">Q", self._read(8))  # initial flags (chunk size)
        self._buf = b""
        self._pos = 0
        self._eof = False
        self._pending = collections.deque()   # futures (or ready values) of chunks not consumed yet
        self._window = _parallel.workers() + 2

    def _read(self, n):
        b = self._fh.read(n)
        if len(b) != n:
            raise PayloadError("truncated pbzx stream")
        return b

    def readable(self):
        return True

    def close(self):
        for f in self._pending:
            if hasattr(f, "cancel"):
                f.cancel()
        self._pending.clear()
        super().close()

    def _submit_next(self) -> bool:
        hdr = self._fh.read(16)
        if not hdr:
            return False
        if len(hdr) != 16:
            raise PayloadError("truncated pbzx chunk header")
        usize, length = struct.unpack(">QQ", hdr)
        if usize > _MAX_CHUNK or length > _MAX_CHUNK:
            raise PayloadError("pbzx chunk is implausibly large")
        data = self._read(length)
        pool = _parallel.pool()
        if usize == length or pool is None:
            # raw chunks need no work; without a pool decode right here
            self._pending.append(_inflate_pbzx_chunk(data, usize) if usize != length else data)
        else:
            self._pending.append(pool.submit(_inflate_pbzx_chunk, data, usize))
        return True

    def _fill(self):
        more = True
        while more and len(self._pending) < self._window:
            more = self._submit_next()
        if not self._pending:
            self._eof = True
            return
        head = self._pending.popleft()
        data = head.result() if hasattr(head, "result") else head
        self._buf, self._pos = data, 0

    def readinto(self, b):
        while self._pos >= len(self._buf) and not self._eof:
            self._fill()
        n = min(len(b), len(self._buf) - self._pos)
        b[:n] = self._buf[self._pos:self._pos + n]
        self._pos += n
        return n


def open_payload(fh: BinaryIO) -> BinaryIO:
    """Return a readable binary stream of the raw cpio, auto-detecting wrapper."""
    head = fh.read(6)
    fh.seek(-len(head), 1) if head else None
    if head[:2] == b"\x1f\x8b":
        return gzip.GzipFile(fileobj=fh)
    if head[:3] == b"BZh":
        return bz2.BZ2File(fh)
    if head[:6] == b"\xfd7zXZ\x00":
        return lzma.LZMAFile(fh)
    if head[:4] == b"pbzx":
        return io.BufferedReader(_PbzxReader(fh))
    if head in (b"070701", b"070702", b"070707"):
        return fh
    if head[:4] in (b"AA01", b"yaa1", b"pbze"):
        raise PayloadError(
            "Apple Archive (AA01/yaa1) payloads are not supported on this "
            "platform yet; extract on macOS with `aa extract`")
    raise PayloadError(f"unrecognised payload format (magic {head!r})")


def extract_payload(src_path: str, dest: str) -> int:
    """Extract a Payload/Scripts file into dest directory. Returns entry count."""
    with open(src_path, "rb") as fh:
        stream = open_payload(fh)
        try:
            return extract_cpio(stream, dest)
        except (OSError, EOFError, lzma.LZMAError) as e:
            raise PayloadError(f"extracting {src_path}: {e}")
        except CpioError as e:
            raise PayloadError(f"extracting {src_path}: {e}")
