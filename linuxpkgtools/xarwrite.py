"""Write flat-package (xar) archives, stdlib only. Unsigned; sign with `rcodesign sign` if needed."""
import hashlib
import os
import stat
import struct
import time
import zlib
from dataclasses import dataclass, field
from typing import BinaryIO, Dict, List, Optional
from xml.sax.saxutils import escape

CHUNK = 1 << 20


@dataclass
class Node:
    name: str
    kind: str                      # "file" | "directory" | "symlink"
    path: Optional[str] = None     # source file on disk (kind == "file")
    data: Optional[bytes] = None   # or in-memory content
    link: Optional[str] = None
    mode: int = 0o644
    uid: int = 0
    gid: int = 0
    user: str = "root"
    group: str = "wheel"
    mtime: int = 0
    children: List["Node"] = field(default_factory=list)


def _iso(t: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def tree_from_directory(root: str, owner=lambda rel, st: (0, 0, "root", "wheel")) -> List[Node]:
    """Mirror a directory as xar nodes (what `pkgutil --flatten` / `xar -c` do). Symlinks are stored as symlinks."""
    def walk(base: str, rel: str) -> List[Node]:
        out = []
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            r = f"{rel}/{name}" if rel else name
            st = os.lstat(p)
            uid, gid, user, group = owner(r, st)
            common = dict(name=name, mode=stat.S_IMODE(st.st_mode), uid=uid, gid=gid, user=user, group=group, mtime=int(st.st_mtime))
            if stat.S_ISLNK(st.st_mode):
                out.append(Node(kind="symlink", link=os.readlink(p), **common))
            elif stat.S_ISDIR(st.st_mode):
                out.append(Node(kind="directory", children=walk(p, r), **common))
            elif stat.S_ISREG(st.st_mode):
                out.append(Node(kind="file", path=p, **common))
            else:
                raise ValueError(f"unsupported file type: {p}")
        return out
    return walk(root, "")


def write_xar(dest: str, nodes: List[Node], compress_text: bool = True) -> None:
    """Write `nodes` as a xar archive at `dest` (checksums: SHA-1, like Apple's tools)."""
    heap = bytearray()  # small/in-memory members; big on-disk members are streamed to a temp file
    spill_path = dest + ".heap.tmp"
    spill = open(spill_path, "wb")
    counter = [0]
    offset = [20]   # heap starts with the 20-byte TOC checksum
    now = int(time.time())

    def store(node: Node):
        """Append member data to the heap; return (length, offset, size, encoding, extracted_sha1, archived_sha1)."""
        start = offset[0]
        ex, ar = hashlib.sha1(), hashlib.sha1()
        size = 0
        if node.data is not None:
            chunks = [node.data]
        else:
            def gen():
                with open(node.path, "rb") as f:
                    while True:
                        b = f.read(CHUNK)
                        if not b:
                            return
                        yield b
            chunks = gen()
        length = 0
        gz = None
        encoding = "application/octet-stream"
        if compress_text and node.data is not None and len(node.data) < (1 << 20) and node.name in ("PackageInfo", "Distribution"):
            gz = zlib.compressobj(6)
            encoding = "application/x-gzip"
        for c in chunks:
            ex.update(c); size += len(c)
            out = gz.compress(c) if gz else c
            ar.update(out); spill.write(out); length += len(out)
        if gz:
            tail = gz.flush(); ar.update(tail); spill.write(tail); length += len(tail)
        offset[0] += length
        return length, start, size, encoding, ex.hexdigest(), ar.hexdigest()

    def emit(node: Node, depth: int) -> str:
        counter[0] += 1
        fid = counter[0]
        pad = " " * (depth + 2)
        t = _iso(node.mtime or now)
        parts = [f'{pad}<file id="{fid}">']
        if node.kind == "file":
            length, off, size, enc, exh, arh = store(node)
            parts.append(f'{pad} <data><length>{length}</length><encoding style="{enc}"/><offset>{off}</offset><size>{size}</size>'
                         f'<extracted-checksum style="sha1">{exh}</extracted-checksum><archived-checksum style="sha1">{arh}</archived-checksum></data>')
        parts.append(f"{pad} <ctime>{t}</ctime><mtime>{t}</mtime><atime>{t}</atime>")
        parts.append(f"{pad} <group>{escape(node.group)}</group><gid>{node.gid}</gid><user>{escape(node.user)}</user><uid>{node.uid}</uid>")
        parts.append(f"{pad} <mode>{node.mode & 0o7777:04o}</mode>")
        parts.append(f"{pad} <type>{node.kind}</type>")
        if node.kind == "symlink":
            parts.append(f"{pad} <link>{escape(node.link or '')}</link>")
        parts.append(f"{pad} <name>{escape(node.name)}</name>")
        for ch in node.children:
            parts.append(emit(ch, depth + 1))
        parts.append(f"{pad}</file>")
        return "\n".join(parts)

    try:
        body = "\n".join(emit(n, 0) for n in nodes)
        spill.close()
        toc = ('<?xml version="1.0" encoding="UTF-8"?>\n<xar>\n <toc>\n'
               f"  <creation-time>{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(now))}</creation-time>\n"
               '  <checksum style="sha1"><offset>0</offset><size>20</size></checksum>\n'
               f"{body}\n </toc>\n</xar>\n").encode("utf-8")
        comp = zlib.compress(toc)
        header = struct.pack(">4sHHQQI", b"xar!", 28, 1, len(comp), len(toc), 1)
        checksum = hashlib.sha1(comp).digest()
        with open(dest, "wb") as out:
            out.write(header + comp + checksum)
            with open(spill_path, "rb") as f:
                while True:
                    b = f.read(CHUNK)
                    if not b:
                        break
                    out.write(b)
    finally:
        if not spill.closed:
            spill.close()
        if os.path.exists(spill_path):
            os.unlink(spill_path)
