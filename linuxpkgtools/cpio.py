"""cpio reader for odc (070707) and newc/crc (070701/070702) archives."""
import os
import stat
from typing import BinaryIO

from ._paths import safe_join


class CpioError(Exception):
    pass


def _touch(path, mtime, link=False):
    try:
        os.utime(path, (mtime, mtime), follow_symlinks=not link)
    except (OSError, NotImplementedError):
        pass


def _read_exact(fh, n):
    b = fh.read(n)
    if len(b) != n:
        raise CpioError("truncated cpio archive")
    return b


def _skip(fh, n):
    while n:
        b = fh.read(min(n, 1 << 20))
        if not b:
            raise CpioError("truncated cpio archive")
        n -= len(b)


def iter_cpio(fh: BinaryIO):
    """Yield (name, mode, link_target_or_None, nlink, ino, size, reader) where
    reader(n) consumes file data. Caller MUST consume exactly `size` bytes via
    the provided read/skip helper (extract_cpio does)."""
    while True:
        magic = fh.read(6)
        if not magic:
            return
        if len(magic) < 6:
            raise CpioError("truncated header")
        if magic == b"070707":  # odc
            h = _read_exact(fh, 70)
            # layout after magic: dev6 ino6 mode6 uid6 gid6 nlink6 rdev6 mtime11 namesize6 filesize11
            ino = int(h[6:12], 8); mode = int(h[12:18], 8); nlink = int(h[30:36], 8); mtime = int(h[42:53], 8)
            namesize = int(h[53:59], 8); size = int(h[59:70], 8)
            name = _read_exact(fh, namesize)[:-1].decode("utf-8", "surrogateescape")
            pad_data = 0
        elif magic in (b"070701", b"070702"):
            h = _read_exact(fh, 104)
            v = [int(h[i * 8:(i + 1) * 8], 16) for i in range(13)]
            ino, mode, _u, _g, nlink, mtime, size = v[0], v[1], v[2], v[3], v[4], v[5], v[6]
            namesize = v[11]
            name = _read_exact(fh, namesize)[:-1].decode("utf-8", "surrogateescape")
            _skip(fh, (-(110 + namesize)) % 4)
            pad_data = (-size) % 4
        else:
            raise CpioError(f"unknown cpio magic {magic!r}")
        if name == "TRAILER!!!":
            return
        yield name, mode, nlink, ino, size, mtime
        # the consumer has read `size` bytes; skip alignment
        if pad_data:
            _skip(fh, pad_data)


def extract_cpio(fh: BinaryIO, dest: str) -> int:
    """Extract archive into dest. Returns number of entries. Hardlinks (newc,
    nlink>1 with zero-size follow-ups) are materialised as copies of the first
    occurrence's data."""
    os.makedirs(dest, exist_ok=True)
    count = 0
    seen = {}  # ino -> path holding data
    dirs = []
    for name, mode, nlink, ino, size, mtime in iter_cpio(fh):
        rel = name[2:] if name.startswith("./") else name
        if rel in (".", ""):
            _skip(fh, size)
            continue
        out = safe_join(dest, rel)
        parent = os.path.dirname(out)
        if os.path.islink(parent):
            raise CpioError(f"refusing to write through symlink: {parent}")
        os.makedirs(parent, exist_ok=True)
        fmt = stat.S_IFMT(mode)
        perm = stat.S_IMODE(mode)
        if fmt == stat.S_IFDIR:
            _skip(fh, size)
            os.makedirs(out, exist_ok=True)
            dirs.append((out, perm, mtime))
        elif fmt == stat.S_IFLNK:
            target = _read_exact(fh, size).decode("utf-8", "surrogateescape")
            if os.path.lexists(out):
                os.unlink(out)
            os.symlink(target, out)
            _touch(out, mtime, link=True)
        elif fmt == stat.S_IFREG:
            if os.path.lexists(out):
                os.unlink(out)
            if size == 0 and nlink > 1 and ino in seen:
                with open(seen[ino], "rb") as src, open(out, "wb") as dst:
                    dst.write(src.read())
            else:
                with open(out, "wb") as dst:
                    left = size
                    while left:
                        b = fh.read(min(left, 1 << 20))
                        if not b:
                            raise CpioError("truncated file data")
                        dst.write(b)
                        left -= len(b)
                if nlink > 1:
                    seen[ino] = out
            os.chmod(out, perm & 0o777)  # drop setuid/setgid: not root, not wanted
            _touch(out, mtime)
        else:
            _skip(fh, size)  # devices, fifos, sockets: ignore
        count += 1
    for d, perm, mtime in reversed(dirs):
        os.chmod(d, (perm & 0o777) | 0o700)  # keep it traversable/removable
        _touch(d, mtime)
    return count
