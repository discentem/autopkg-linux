"""Minimal xar reader (flat .pkg container). Stdlib only."""
import bz2
import hashlib
import lzma
import os
import struct
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional

from ._paths import safe_join

MAGIC = b"xar!"
_HDR = struct.Struct(">4sHHQQI")
_CKSUM = {0: None, 1: "sha1", 2: "md5", 3: "sha256", 4: "sha512"}
CHUNK = 1 << 20


class XarError(Exception):
    pass


@dataclass
class XarEntry:
    path: str
    type: str  # file | directory | symlink | other
    offset: int = 0
    length: int = 0
    size: int = 0
    encoding: str = "application/octet-stream"
    link: Optional[str] = None
    mode: int = 0o644
    archived_sum: Optional[tuple] = None  # (algo, hexdigest)
    extracted_sum: Optional[tuple] = None


class XarArchive:
    def __init__(self, path: str):
        self.path = path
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
        raw = self._fh.read(_HDR.size)
        if len(raw) < _HDR.size:
            raise XarError("file too short to be a xar archive")
        magic, hsize, _ver, clen, ulen, alg = _HDR.unpack(raw)
        if magic != MAGIC:
            raise XarError("not a xar archive (bad magic)")
        self.cksum_alg = _CKSUM.get(alg, "unknown")
        self._fh.seek(hsize)
        comp = self._fh.read(clen)
        if len(comp) != clen:
            raise XarError("truncated TOC")
        try:
            toc = zlib.decompress(comp)
        except zlib.error as e:
            raise XarError(f"bad TOC compression: {e}")
        if len(toc) != ulen:
            raise XarError("TOC length mismatch")
        self.toc_xml = toc
        self.toc_compressed = comp
        self.heap_start = hsize + clen
        root = ET.fromstring(toc)
        toc_el = root.find("toc")
        if toc_el is None:
            raise XarError("no <toc> element")
        self.toc_element = toc_el
        self.entries: List[XarEntry] = []
        self._walk(toc_el, "")

    def _walk(self, parent, prefix):
        # Entries are listed in file-id order, as `xar -tf` does. Some tools (productbuild) store the <file> elements
        # in the TOC in reverse, so document order would list a product archive's components backwards, and
        # Munki's makepkginfo builds its receipts array in this order.
        def file_id(f):
            try:
                return int(f.get("id", ""))
            except ValueError:
                return 1 << 62

        for f in sorted(parent.findall("file"), key=file_id):   # sorted() is stable: ties keep document order
            name = f.findtext("name") or ""
            if not name or name in (".", "..") or "/" in name:
                raise XarError(f"illegal entry name {name!r}")
            rel = f"{prefix}{name}"
            typ = f.findtext("type") or "file"
            e = XarEntry(path=rel, type=typ if typ in ("file", "directory", "symlink") else "other")
            m = f.findtext("mode")
            if m:
                try:
                    e.mode = int(m, 8)
                except ValueError:
                    pass
            if typ == "symlink":
                e.link = f.findtext("link")
            d = f.find("data")
            if d is not None:
                e.offset = int(d.findtext("offset") or 0)
                e.length = int(d.findtext("length") or 0)
                e.size = int(d.findtext("size") or 0)
                enc = d.find("encoding")
                if enc is not None:
                    e.encoding = enc.get("style", e.encoding)
                for tag, attr in (("archived-checksum", "archived_sum"),
                                  ("extracted-checksum", "extracted_sum")):
                    c = d.find(tag)
                    if c is not None and c.text:
                        setattr(e, attr, (c.get("style", "").lower(), c.text.strip().lower()))
            self.entries.append(e)
            if typ == "directory":
                self._walk(f, rel + "/")

    def __iter__(self) -> Iterator[XarEntry]:
        return iter(self.entries)

    def names(self) -> List[str]:
        return [e.path for e in self.entries]

    def get(self, path: str) -> XarEntry:
        for e in self.entries:
            if e.path == path:
                return e
        raise KeyError(path)

    def _raw_chunks(self, e: XarEntry):
        self._fh.seek(self.heap_start + e.offset)
        left = e.length
        while left:
            b = self._fh.read(min(CHUNK, left))
            if not b:
                raise XarError(f"truncated data for {e.path}")
            left -= len(b)
            yield b

    def read_chunks(self, e: XarEntry, verify: bool = True) -> Iterator[bytes]:
        """Yield decoded file data, verifying checksums."""
        enc = e.encoding
        if "gzip" in enc or "zlib" in enc:
            dec = zlib.decompressobj(zlib.MAX_WBITS | 32)
        elif "bzip2" in enc:
            dec = bz2.BZ2Decompressor()
        elif "lzma" in enc or "xz" in enc:
            dec = lzma.LZMADecompressor()
        elif "octet-stream" in enc:
            dec = None
        else:
            raise XarError(f"unsupported encoding {enc!r} for {e.path}")
        a = hashlib.new(e.archived_sum[0]) if verify and e.archived_sum and e.archived_sum[0] in hashlib.algorithms_available else None
        x = hashlib.new(e.extracted_sum[0]) if verify and e.extracted_sum and e.extracted_sum[0] in hashlib.algorithms_available else None
        total = 0
        for raw in self._raw_chunks(e):
            if a:
                a.update(raw)
            out = dec.decompress(raw) if dec else raw
            if out:
                if x:
                    x.update(out)
                total += len(out)
                yield out
        if dec is not None and hasattr(dec, "flush"):
            tail = dec.flush()
            if tail:
                if x:
                    x.update(tail)
                total += len(tail)
                yield tail
        if verify:
            if a and a.hexdigest() != e.archived_sum[1]:
                raise XarError(f"archived checksum mismatch for {e.path}")
            if x and x.hexdigest() != e.extracted_sum[1]:
                raise XarError(f"extracted checksum mismatch for {e.path}")
            if e.size and total != e.size:
                raise XarError(f"size mismatch for {e.path}")

    def read(self, path: str) -> bytes:
        return b"".join(self.read_chunks(self.get(path)))

    def extract(self, dest: str, exclude=lambda path: False) -> None:
        """Extract everything (like `xar -x -C dest`). Never follows symlinks
        already present in dest, and rejects traversal."""
        os.makedirs(dest, exist_ok=True)
        for e in self.entries:
            if exclude(e.path):
                continue
            out = safe_join(dest, e.path)
            parent = os.path.dirname(out)
            if os.path.islink(parent):
                raise XarError(f"refusing to write through symlink: {parent}")
            if e.type == "directory":
                os.makedirs(out, exist_ok=True)
            elif e.type == "symlink":
                if os.path.lexists(out):
                    os.unlink(out)
                os.symlink(e.link or "", out)
            elif e.type == "file":
                if os.path.lexists(out):
                    os.unlink(out)
                with open(out, "wb") as fh:
                    for c in self.read_chunks(e):
                        fh.write(c)
                os.chmod(out, e.mode & 0o777 or 0o644)
