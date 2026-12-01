"""Apple BOM (bill of materials) reader and writer, stdlib only.

A BOM lists every path in a package payload with its mode, owner, mtime, size and checksum; the
macOS Installer uses it to set permissions. Layout reverse-engineered from real Apple-built BOMs and
cross-checked against rcodesign's `apple-bom` crate and `odumpbom`.

Checksum: POSIX `cksum` CRC-32 (not zlib's CRC-32) of file contents, or of the link target for symlinks.
"""
import stat
import struct
import zlib
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

TYPE_FILE, TYPE_DIR, TYPE_LINK, TYPE_DEV = 1, 2, 3, 4

_REV = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


def cksum_update(reg: int, data: bytes) -> int:
    """Feed data into the running POSIX-cksum register (see cksum_finish)."""
    return zlib.crc32(data.translate(_REV), reg)


CKSUM_INIT = 0xFFFFFFFF  # zlib start value whose internal register is 0


def cksum_finish(reg: int, total_len: int) -> int:
    n, lb = total_len, bytearray()
    while n:
        lb.append(n & 0xFF)
        n >>= 8
    reg = zlib.crc32(bytes(lb).translate(_REV), reg)
    raw = reg ^ 0xFFFFFFFF
    reflected = int(f"{raw:032b}"[::-1], 2)
    return (~reflected) & 0xFFFFFFFF


def cksum(data: bytes) -> int:
    return cksum_finish(cksum_update(CKSUM_INIT, data), len(data))


@dataclass
class BomEntry:
    path: str            # "./Applications/Foo.app"; the root is "."
    type: int            # TYPE_*
    mode: int            # includes file-type bits, e.g. 0o100644
    uid: int = 0
    gid: int = 0
    mtime: int = 0
    size: int = 0
    crc: int = 0
    link: Optional[str] = None


class BomError(Exception):
    pass


# ----------------------------------------------------------------------------------------- reader
def read_bom(data: bytes) -> List[BomEntry]:
    if data[:8] != b"BOMStore":
        raise BomError("not a BOM")
    nblocks, bi_off, bi_len, vi_off, vi_len = struct.unpack(">IIIII", data[12:32])
    (count,) = struct.unpack(">I", data[bi_off:bi_off + 4])
    blocks = [struct.unpack(">II", data[bi_off + 4 + 8 * i: bi_off + 12 + 8 * i]) for i in range(count)]

    def blk(i):
        off, ln = blocks[i]
        return data[off:off + ln]

    (nvars,) = struct.unpack(">I", data[vi_off:vi_off + 4])
    pos, variables = vi_off + 4, {}
    for _ in range(nvars):
        idx, nl = struct.unpack(">IB", data[pos:pos + 5])
        variables[data[pos + 5:pos + 5 + nl].rstrip(b"\0").decode()] = idx
        pos += 5 + nl
    tree = blk(variables["Paths"])
    if tree[:4] != b"tree":
        raise BomError("Paths is not a tree")
    cur = struct.unpack(">I", tree[8:12])[0]
    # the root Paths block may point (is_path_info == 0) at the first real leaf
    b = blk(cur)
    is_info, cnt = struct.unpack(">HH", b[:4])
    while is_info == 0:
        cur = struct.unpack(">I", b[12:16])[0]
        b = blk(cur)
        is_info, cnt = struct.unpack(">HH", b[:4])
    entries: Dict[int, tuple] = {}
    while True:
        nxt = struct.unpack(">I", b[4:8])[0]
        for i in range(cnt):
            info_idx, file_idx = struct.unpack(">II", b[12 + 8 * i:20 + 8 * i])
            path_id, rec_idx = struct.unpack(">II", blk(info_idx))
            fb = blk(file_idx)
            parent = struct.unpack(">I", fb[:4])[0]
            name = fb[4:].split(b"\0")[0].decode()
            r = blk(rec_idx)
            ptype, _a, _arch, mode, uid, gid, mtime, size, _b, crc, linklen = struct.unpack(">BBHHIIIIBII", r[:31])
            link = r[31:31 + linklen].rstrip(b"\0").decode() if (ptype == TYPE_LINK and linklen) else None
            entries[path_id] = (parent, name, BomEntry("", ptype, mode, uid, gid, mtime, size, crc, link))
        if not nxt:
            break
        b = blk(nxt)
        is_info, cnt = struct.unpack(">HH", b[:4])
    out = []
    for pid, (parent, name, e) in entries.items():
        parts, cur_id, cur_name = [name], parent, None
        while cur_id:
            p, n, _ = entries[cur_id]
            parts.append(n)
            cur_id = p
        e.path = "/".join(reversed(parts))
        out.append(e)
    return sorted(out, key=lambda e: e.path)


# ----------------------------------------------------------------------------------------- writer
def build_bom(entries: Iterable[BomEntry], arch_sizes=(0, 0, 0)) -> bytes:
    """Serialize a BOM laid out like Apple's: fixed early blocks for BomInfo and the Paths/HLIndex/VIndex/Size64
    trees, then one (record, file, path-info) triple per path, a (tree, paths, pointer, pointer) quad per path, then
    the Paths leaf chain and its root. Tree leaf blocks are padded to the tree's block size, as in real BOMs.
    `entries` must include every parent directory and the root "." entry."""
    ents = sorted(entries, key=lambda e: e.path)
    if not ents or ents[0].path != ".":
        raise BomError("BOM needs a root '.' entry")
    ids = {e.path: i + 1 for i, e in enumerate(ents)}
    PB, LEAF_MAX = 4096, 288

    def tree(paths_index, size, count):
        return b"tree" + struct.pack(">IIIIB", 1, paths_index, size, count, 0)

    def paths_block(is_info, count, nxt, prev, items, size):
        raw = struct.pack(">HHII", is_info, count, nxt, prev) + b"".join(struct.pack(">II", a, c) for a, c in items)
        if len(raw) > size:
            raise BomError("paths block overflow")
        return raw + b"\0" * (size - len(raw))

    blocks: List[bytes] = [b"" for _ in range(11)]   # 0 empty; 1..10 reserved, filled below
    # 1: BomInfo
    blocks[1] = struct.pack(">III", 1, len(ents) + 1, 3) + b"".join(struct.pack(">IIII", *e) for e in (
        (0, 0, arch_sizes[0] & 0xFFFFFFFF, 0), (16777223, 0, arch_sizes[1] & 0xFFFFFFFF, 0), (16777228, 0, arch_sizes[2] & 0xFFFFFFFF, 0)))
    # 4,5: HLIndex  6,7,8: VIndex  9,10: Size64 (all empty)
    blocks[4], blocks[5] = tree(5, PB, 0), paths_block(1, 0, 0, 0, [], PB)
    blocks[6], blocks[7], blocks[8] = struct.pack(">IIIB", 1, 7, 0, 0), tree(8, 128, 0), paths_block(1, 0, 0, 0, [], 128)
    blocks[9], blocks[10] = tree(10, PB, 0), paths_block(1, 0, 0, 0, [], PB)

    recs = []
    for e in ents:
        link = (e.link.encode() + b"\0") if (e.type == TYPE_LINK and e.link) else b""
        rec = struct.pack(">BBHHIIIIBII", e.type, 1, 15, e.mode & 0xFFFF, e.uid, e.gid, e.mtime & 0xFFFFFFFF,
                          e.size & 0xFFFFFFFF, 1, e.crc & 0xFFFFFFFF, len(link)) + link
        name = e.path.rsplit("/", 1)[-1] if e.path != "." else "."
        parent = ids[e.path.rsplit("/", 1)[0]] if e.path != "." else 0
        rec_i = len(blocks); blocks.append(rec)
        file_i = len(blocks); blocks.append(struct.pack(">I", parent) + name.encode() + b"\0")
        info_i = len(blocks); blocks.append(struct.pack(">II", ids[e.path], rec_i))
        recs.append((rec_i, file_i, info_i))
    for rec_i, _f, _i in recs:   # per-path auxiliary quad that Apple's tools write
        t = len(blocks)
        blocks += [tree(t + 1, 64, 0), paths_block(1, 0, 0, 0, [], 64), struct.pack(">I", rec_i), struct.pack(">I", t)]

    # The Paths tree is keyed by (parent path id, name), not by full path: that is the order Apple's tools walk it in.
    order = sorted(range(len(ents)), key=lambda i: (ids[ents[i].path.rsplit("/", 1)[0]] if ents[i].path != "." else 0,
                                                    (ents[i].path.rsplit("/", 1)[-1] if ents[i].path != "." else ".").encode()))
    recs = [recs[i] for i in order]
    LEAF_CAP = (PB - 12) // 8
    chunks = [recs[i:i + LEAF_MAX] for i in range(0, len(recs), LEAF_MAX)] or [[]]
    if len(chunks) > LEAF_CAP:
        raise BomError("too many paths for a two-level Paths tree")
    # leaf 0 is reserved block 3, the rest follow. One leaf is the tree root itself; several hang off a root node
    # holding (leaf, last file block in that leaf) pairs, the final pair keyed 0.
    leaf_idx = [3] + [len(blocks) + k for k in range(len(chunks) - 1)]
    for k, chunk in enumerate(chunks):
        items = [(info_i, file_i) for (_r, file_i, info_i) in chunk]
        blk = paths_block(1, len(items), leaf_idx[k + 1] if k + 1 < len(chunks) else 0, leaf_idx[k - 1] if k else 0, items, PB)
        if k == 0:
            blocks[3] = blk
        else:
            blocks.append(blk)
    if len(chunks) == 1:
        root = 3
    else:
        root = len(blocks)
        pairs = [(leaf_idx[k], chunks[k][-1][1] if k + 1 < len(chunks) else 0) for k in range(len(chunks))]
        blocks.append(paths_block(0, len(chunks) - 1, 0, 0, pairs, PB))
    blocks[2] = tree(root, PB, len(recs))

    BLOCK_OFF, VARS_OFF = 512, 128
    VAR = {"BomInfo": 1, "Paths": 2, "HLIndex": 4, "VIndex": 6, "Size64": 9}
    # Apple stores the name length without a terminator
    vars_blob = struct.pack(">I", len(VAR)) + b"".join(struct.pack(">IB", i, len(n)) + n.encode() for n, i in VAR.items())
    body, index, off = bytearray(), [], BLOCK_OFF
    for b in blocks:
        index.append((off, len(b))); body += b; off += len(b)
    bi_off = BLOCK_OFF + len(body) + (64 - len(body) % 64)
    index[0] = (0, 0)   # block 0 is the null block
    idx_blob = struct.pack(">I", len(index)) + b"".join(struct.pack(">II", o, l) for o, l in index)
    # Apple's index ends with a free-block list: a count, (offset, length) pairs for unused gaps, and spare slots.
    # Our layout has no gaps worth listing, so the count is 0; omitting the list makes Apple's parser overrun.
    idx_blob += struct.pack(">I", 0) + b"\0" * 16
    out = bytearray(b"BOMStore" + struct.pack(">IIIIII", 1, len(blocks), bi_off, len(idx_blob), VARS_OFF, len(vars_blob)))
    out += b"\0" * (VARS_OFF - len(out)) + vars_blob
    out += b"\0" * (BLOCK_OFF - len(out)) + body
    out += b"\0" * (bi_off - len(out)) + idx_blob
    return bytes(out)
