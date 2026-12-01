"""Extract a zip archive the way `unzip`/`ditto` do on a Unix system: symlinks stay symlinks and the Unix permission
bits are applied. Python's zipfile.extractall does neither (a symlink becomes a small file holding its target and
every file gets default permissions), which destroys macOS app bundles: a framework's `Versions/Current` link and
`Resources` link are gone, and executables lose their execute bit.

The archive is untrusted. Entries may not escape the destination, and nothing is ever written *through* a symlink:
every entry's parent directory is resolved and must still be inside the destination, and files are created without
following a link at the final path. Set-uid/set-gid/sticky bits are never applied.
"""
import os
import stat
import zipfile

from ._paths import safe_join

MAX_TOTAL_BYTES = 32 << 30          # sanity limit against zip bombs (declared sizes are checked, then actual writes)
MAX_ENTRIES = 1_000_000


class ZipExtractError(Exception):
    pass


def _inside(dest_real: str, path: str) -> bool:
    real = os.path.realpath(path)
    return real == dest_real or real.startswith(dest_real + os.sep)


def extract_zip(archive_path: str, dest: str) -> int:
    """Extract archive_path into dest (created if needed). Returns the number of entries written."""
    os.makedirs(dest, exist_ok=True)
    dest_real = os.path.realpath(dest)
    written = 0
    total = 0
    pending_dir_modes = []
    with zipfile.ZipFile(archive_path) as z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ZipExtractError(f"archive has too many entries ({len(infos)})")
        total_declared = sum(i.file_size for i in infos)
        if total_declared > MAX_TOTAL_BYTES:
            raise ZipExtractError(f"archive would extract to {total_declared} bytes")
        for info in infos:
            name = info.filename
            if "\0" in name:
                raise ZipExtractError(f"illegal entry name {name!r}")
            try:
                target = safe_join(dest, name)
            except ValueError as e:
                raise ZipExtractError(str(e))
            if target == os.path.normpath(dest):
                continue
            parent = os.path.dirname(target)
            os.makedirs(parent, exist_ok=True)
            if not _inside(dest_real, parent):
                raise ZipExtractError(f"entry {name!r} would be written through a symlink")
            mode = (info.external_attr >> 16) & 0xFFFF
            kind = stat.S_IFMT(mode)
            perm = mode & 0o777
            if info.is_dir():
                if os.path.islink(target):
                    raise ZipExtractError(f"entry {name!r} is a directory but a symlink is in the way")
                os.makedirs(target, exist_ok=True)
                # the real mode is applied after extraction, so a read-only directory can still be filled
                pending_dir_modes.append((target, perm or 0o755))
            elif kind == stat.S_IFLNK:
                link_target = z.read(info).decode("utf-8", "surrogateescape")
                if not link_target or "\0" in link_target or len(link_target) > 4096:
                    raise ZipExtractError(f"entry {name!r} has an invalid symlink target")
                if os.path.lexists(target):
                    if os.path.isdir(target) and not os.path.islink(target):
                        raise ZipExtractError(f"symlink {name!r} would replace a directory")
                    os.unlink(target)
                os.symlink(link_target, target)
            elif kind in (0, stat.S_IFREG):
                if os.path.lexists(target):
                    if os.path.isdir(target) and not os.path.islink(target):
                        raise ZipExtractError(f"file {name!r} would replace a directory")
                    os.unlink(target)        # replace an earlier entry; never write through a link left by one
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
                with os.fdopen(fd, "wb") as out, z.open(info) as src:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_TOTAL_BYTES:
                            raise ZipExtractError("archive extracted to more than the size limit")
                        out.write(chunk)
                os.chmod(target, perm or 0o644)
            else:
                raise ZipExtractError(f"entry {name!r} is a special file (mode {oct(mode)}); not extracting")
            written += 1
    for path, mode in reversed(pending_dir_modes):
        os.chmod(path, mode)
    return written
