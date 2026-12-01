"""Equivalent of `pkgutil --expand` / `xar -x` for flat packages."""
import os
import shutil
from typing import Optional

from .payload import PayloadError, extract_payload
from .xar import XarArchive

_EXPANDED = ("Payload", "Scripts")


def expand_flat_pkg(pkg: str, dest: str, skip_payload: bool = False,
                    purge: bool = False, full: bool = False) -> None:
    """Expand `pkg` into `dest`.

    Default mimics `pkgutil --expand` (as the real recipes assume: they run PkgPayloadUnpacker on Payload afterwards):
    plain xar extraction, Payload/Scripts stay as archive *files*, which the
    recipe then unpacks with PkgPayloadUnpacker. skip_payload=True mimics
    `xar -x --exclude Payload`. full=True mimics `pkgutil --expand-full`,
    turning Payload/Scripts into directories.
    pkgutil requires a nonexistent destination; we are laxer but refuse a
    non-empty one unless purge=True.
    """
    if os.path.lexists(dest):
        if purge:
            for e in os.listdir(dest):
                p = os.path.join(dest, e)
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p)
                else:
                    os.unlink(p)
        elif os.listdir(dest):
            raise FileExistsError(f"destination not empty: {dest}")
    os.makedirs(dest, exist_ok=True)
    with XarArchive(pkg) as x:
        if skip_payload:
            x.extract(dest, exclude=lambda p: p.rsplit("/", 1)[-1] == "Payload")
            return
        x.extract(dest)
    if not full:
        return
    for root, dirs, files in os.walk(dest):
        for name in files:
            if name in _EXPANDED:
                f = os.path.join(root, name)
                tmp = f + ".expand-tmp"
                try:
                    extract_payload(f, tmp)
                except PayloadError:
                    shutil.rmtree(tmp, ignore_errors=True)
                    raise
                os.unlink(f)
                os.rename(tmp, f)
