"""Open/extract pkg Payload and Scripts archives (cpio wrapped in gzip, bzip2,
xz, pbzx, or bare). Replaces `ditto -x -z` / `aa extract` for supported
formats."""
import bz2
import gzip
import io
import lzma
import struct
from typing import BinaryIO

from .cpio import CpioError, extract_cpio


class PayloadError(Exception):
    pass


class _PbzxReader(io.RawIOBase):
    """Stream-decode pbzx: 'pbzx', u64 chunk-size, then chunks of
    (u64 uncompressed_size, u64 compressed_length) + data. A chunk is stored raw
    when the two sizes are equal, otherwise xz. (Verified against a real Chrome
    pkg: the first-cut rule of "bit 24 means xz" was wrong.)"""

    def __init__(self, fh: BinaryIO):
        if fh.read(4) != b"pbzx":
            raise PayloadError("not a pbzx stream")
        self._fh = fh
        struct.unpack(">Q", self._read(8))  # initial flags (chunk size)
        self._buf = b""
        self._eof = False

    def _read(self, n):
        b = self._fh.read(n)
        if len(b) != n:
            raise PayloadError("truncated pbzx stream")
        return b

    def readable(self):
        return True

    def _fill(self):
        hdr = self._fh.read(16)
        if not hdr:
            self._eof = True
            return
        if len(hdr) != 16:
            raise PayloadError("truncated pbzx chunk header")
        usize, length = struct.unpack(">QQ", hdr)
        data = self._read(length)
        if data[:6] == b"\xfd7zXZ\x00":
            try:
                data = lzma.decompress(data)
            except lzma.LZMAError as e:
                raise PayloadError(f"bad pbzx chunk: {e}")
        self._buf += data

    def readinto(self, b):
        while not self._buf and not self._eof:
            self._fill()
        n = min(len(b), len(self._buf))
        b[:n] = self._buf[:n]
        self._buf = self._buf[n:]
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
