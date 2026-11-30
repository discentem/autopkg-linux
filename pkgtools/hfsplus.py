"""Read-only HFS+/HFSX extractor over a random-access partition. Stdlib only.

Not supported (raise or skip, never silently corrupt): HFS+ transparent
compression (decmpfs), resource forks / xattrs, journal replay.
"""
import bisect
import os
from fnmatch import fnmatchcase
import stat
import struct
from typing import Dict, List, Tuple

from ._paths import safe_join

HFS_EPOCH_DELTA = 2082844800
ROOT_ID = 2
UF_COMPRESSED = 0x20
SKIP, ANCESTOR, INCLUDE = 0, 1, 2


class HfsError(Exception):
    pass


def _fork(b: bytes):
    logical, _clump, total = struct.unpack(">QII", b[:16])
    ext = [struct.unpack(">II", b[16 + 8 * i:24 + 8 * i]) for i in range(8)]
    return logical, total, [(s, c) for s, c in ext if c]


class _Fork:
    def __init__(self, vol, logical, extents):
        self.vol = vol
        self.logical = logical
        self.extents = extents
        # cumulative start (in blocks) of each extent within the fork
        self._cum = []
        t = 0
        for _s, c in extents:
            self._cum.append(t)
            t += c

    def first_block(self) -> int:
        """Allocation block where the fork's data starts (-1 for an empty fork, which sorts first)."""
        return self.extents[0][0] if self.extents else -1

    def read(self, offset, n):
        bs = self.vol.block_size
        n = max(0, min(n, self.logical - offset))
        out = []
        while n > 0:
            blk = offset // bs
            i = bisect.bisect_right(self._cum, blk) - 1
            if i < 0 or i >= len(self.extents):
                raise HfsError("fork read beyond extents")
            s, c = self.extents[i]
            within = offset - self._cum[i] * bs
            avail = c * bs - within
            if avail <= 0:
                raise HfsError("fork read beyond extents")
            take = min(avail, n)
            out.append(self.vol.part.read(s * bs + within, take))
            offset += take
            n -= take
        return b"".join(out)


class _BTree:
    def __init__(self, fork: _Fork):
        self.fork = fork
        h = fork.read(0, 512)
        (_depth, _root, _recs, first_leaf, _last, node_size, _maxkey, _total) = struct.unpack(
            ">HIIIIHHI", h[14:14 + 26])
        self.node_size = node_size
        self.first_leaf = first_leaf

    def leaf_records(self):
        node = self.first_leaf
        seen = 0
        while node:
            data = self.fork.read(node * self.node_size, self.node_size)
            flink, _blink, kind, _h, nrec = struct.unpack(">IIbbH", data[:12])
            if kind != -1:
                raise HfsError("btree leaf chain corrupt")
            offs = [struct.unpack(">H", data[self.node_size - 2 * (i + 1):self.node_size - 2 * i])[0]
                    for i in range(nrec)]
            for o in offs:
                klen = struct.unpack(">H", data[o:o + 2])[0]
                key = data[o + 2:o + 2 + klen]
                roff = o + 2 + klen
                roff += roff % 2  # keys are 2-byte aligned
                yield key, data[roff:self._rec_end(data, o, offs)]
            node = flink
            seen += 1
            if seen > 10_000_000:
                raise HfsError("btree loop")

    def _rec_end(self, data, o, offs):
        # record data runs to the next record offset (or free-space offset)
        later = [x for x in offs if x > o]
        end = min(later) if later else None
        if end is None:
            fs = struct.unpack(">H", data[self.node_size - 2 * (len(offs) + 1):self.node_size - 2 * len(offs)])[0]
            end = fs
        return end


class HfsPlusVolume:
    def __init__(self, partition):
        self.part = partition
        vh = partition.read(1024, 512)
        sig = vh[:2]
        if sig not in (b"H+", b"HX"):
            raise HfsError("not an HFS+/HFSX volume")
        self.block_size = struct.unpack(">I", vh[40:44])[0]
        if self.block_size < 512 or self.block_size & (self.block_size - 1):
            raise HfsError("bad HFS+ block size")
        self._ext_fork = _fork(vh[192:272])
        self._cat_fork = _fork(vh[272:352])
        self._overflow = None
        cat_logical, cat_total, cat_ext = self._cat_fork
        if sum(c for _, c in cat_ext) < cat_total:
            cat_ext = self._full_extents(4, 0, cat_ext, cat_total)
        self._catalog = _BTree(_Fork(self, cat_logical, cat_ext))

    def _load_overflow(self):
        if self._overflow is not None:
            return
        logical, _t, ext = self._ext_fork
        self._overflow = {}
        if not ext:
            return
        tree = _BTree(_Fork(self, logical, ext))
        for key, rec in tree.leaf_records():
            ftype, _pad, fid, start = struct.unpack(">BBII", key[:10])
            # the key's start block belongs to the record's FIRST extent; each later one starts after the previous
            for i in range(8):
                s, c = struct.unpack(">II", rec[8 * i:8 * i + 8])
                if not c:
                    break
                self._overflow.setdefault((fid, ftype), []).append((start, s, c))
                start += c

    def _full_extents(self, fid, ftype, first, total_blocks):
        self._load_overflow()
        ext = list(first)
        have = sum(c for _, c in ext)
        for start, s, c in sorted(self._overflow.get((fid, ftype), [])):
            if start == have:
                ext.append((s, c)); have += c
        if have < total_blocks:
            raise HfsError("fork extents incomplete (overflow record missing)")
        return ext

    def _data_fork(self, fid, fork_bytes):
        logical, total, ext = _fork(fork_bytes)
        if sum(c for _, c in ext) < total:
            ext = self._full_extents(fid, 0, ext, total)
        return _Fork(self, logical, ext)

    # ---- catalog ----
    def _scan_catalog(self):
        children: Dict[int, List[Tuple[str, bytes]]] = {}
        for key, rec in self._catalog.leaf_records():
            parent = struct.unpack(">I", key[:4])[0]
            nlen = struct.unpack(">H", key[4:6])[0]
            name = key[6:6 + nlen * 2].decode("utf-16-be", "replace")
            rtype = struct.unpack(">h", rec[:2])[0]
            if rtype in (1, 2):
                children.setdefault(parent, []).append((name, rec))
        return children

    # ---- selective, resumable extraction ----
    def _prepare(self):
        if getattr(self, "_kids", None) is not None:
            return
        self._kids = self._scan_catalog()
        self._written = set()
        self._inodes = {}
        private = None
        for name, rec in self._kids.get(ROOT_ID, []):
            if name.startswith("\0\0\0\0HFS+ Private"):
                private = struct.unpack(">I", rec[8:12])[0]
        if private:
            for name, rec in self._kids.get(private, []):
                if name.startswith("iNode") and struct.unpack(">h", rec[:2])[0] == 2:
                    self._inodes[int(name[5:])] = rec

    @staticmethod
    def compile_patterns(only):
        """Turn glob-style in-image paths into lower-cased component lists; None means everything."""
        if only is None:
            return None
        pats = []
        for p in only:
            comps = [c.lower() for c in p.replace("\\", "/").split("/") if c not in ("", ".")]
            if not comps or "**" in comps or any(c == ".." for c in comps):
                return None
            pats.append(comps)
        return pats or None

    @staticmethod
    def _status(pats, comps):
        """INCLUDE (extract subtree), ANCESTOR (only a directory on the way), or SKIP."""
        n = len(comps)
        best = SKIP
        for p in pats:
            k = min(n, len(p))
            if all(fnmatchcase(comps[i], p[i]) for i in range(k)):
                if n >= len(p):
                    return INCLUDE
                best = ANCESTOR
        return best

    def extract(self, dest: str, only=None) -> int:
        """Extract the volume (or only paths matching glob patterns in `only`) into dest.

        Safe to call repeatedly with more patterns: files already written are not rewritten.
        Matching is per path component and case-insensitive, like the volume itself.
        """
        os.makedirs(dest, exist_ok=True)
        self._prepare()
        kids, inodes = self._kids, self._inodes
        pats = self.compile_patterns(only)
        count = [0]
        dirs = []
        jobs = []          # files to write: collected first, then written in on-disk order

        def walk(folder_id, path, comps, include_all):
            for name, rec in kids.get(folder_id, []):
                if folder_id == ROOT_ID and (name.startswith("\0\0\0\0HFS+ Private")
                        or name in (".journal", ".journal_info_block", ".HFS+ Private Directory Data\r")):
                    continue
                safe = name.replace("/", ":")
                if not safe or safe in (".", "..") or "\0" in safe:
                    raise HfsError(f"illegal file name {name!r}")
                child = comps + [safe.lower()]
                status = INCLUDE if (include_all or pats is None) else self._status(pats, child)
                if status == SKIP:
                    continue
                out = safe_join(path, safe)
                rtype = struct.unpack(">h", rec[:2])[0]
                mode_raw = struct.unpack(">H", rec[42:44])[0]
                owner_flags = rec[41]
                if rtype == 1:
                    os.makedirs(out, exist_ok=True)
                    dirs.append((out, mode_raw & 0o777))
                    count[0] += 1
                    walk(struct.unpack(">I", rec[8:12])[0], out, child, status == INCLUDE)
                    continue
                if status != INCLUDE or out in self._written:
                    continue
                fid = struct.unpack(">I", rec[8:12])[0]
                src = rec
                if rec[48:52] == b"hlnk" and rec[52:56] == b"hfs+":
                    inode = struct.unpack(">I", rec[44:48])[0]
                    if inode not in inodes:
                        raise HfsError(f"hard link target iNode{inode} missing for {name!r}")
                    src = inodes[inode]
                    mode_raw = struct.unpack(">H", src[42:44])[0]
                    owner_flags = src[41]
                    fid = struct.unpack(">I", src[8:12])[0]
                if owner_flags & UF_COMPRESSED:
                    raise HfsError(f"{name!r} uses HFS+ transparent compression (decmpfs), not supported")
                jobs.append((out, self._data_fork(fid, src[88:168]), stat.S_IFMT(mode_raw), mode_raw,
                             struct.unpack(">I", src[16:20])[0] - HFS_EPOCH_DELTA))

        walk(ROOT_ID, dest, [], False)

        # Write files in the order their data sits in the image, not in catalog (name) order: a compressed image is
        # stored in chunks, and jumping around it decodes the same chunk again and again (VLC's: 2.2 times each).
        # Walking it in order decodes each chunk once, and lets the next chunks be decoded ahead on other threads.
        jobs.sort(key=lambda j: j[1].first_block())
        for out, fork, fmt, mode_raw, mtime in jobs:
            if os.path.lexists(out):
                os.unlink(out)
            if os.path.islink(os.path.dirname(out)):
                raise HfsError("refusing to write through symlink")
            self.part.prefetch(fork.first_block() * self.block_size)
            if fmt == stat.S_IFLNK:
                os.symlink(fork.read(0, fork.logical).decode("utf-8", "surrogateescape"), out)
            elif fmt in (stat.S_IFREG, 0):
                with open(out, "wb") as fh:
                    off = 0
                    while off < fork.logical:
                        b = fork.read(off, 16 << 20)   # several chunks per read, decoded in parallel
                        fh.write(b); off += len(b)
                os.chmod(out, (mode_raw & 0o777) or 0o644)
                if mtime > 0:
                    os.utime(out, (mtime, mtime))
            self._written.add(out)
            count[0] += 1
        for d, perm in reversed(dirs):
            os.chmod(d, perm | 0o700)
        return count[0]
