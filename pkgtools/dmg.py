"""Extract the filesystem inside a .dmg: the Linux stand-in for `hdiutil attach`."""
import os
import struct

from .hfsplus import HfsError, HfsPlusVolume
from .udif import DmgError, UdifImage


def extract_dmg(dmg_path: str, dest: str) -> int:
    with UdifImage(dmg_path) as img:
        saw_apfs = False
        for part in img.partitions:
            if part.size < 4096:
                continue
            try:
                head = part.read(0, 4096)
            except DmgError:
                raise
            if head[32:36] == b"NXSB":
                saw_apfs = True
                continue
            if head[1024:1026] in (b"H+", b"HX"):
                try:
                    return HfsPlusVolume(part).extract(dest)
                except (HfsError, struct.error) as e:
                    raise DmgError(f"HFS+ extraction failed: {e}")
        if saw_apfs:
            raise DmgError("this DMG contains an APFS volume; APFS is not supported yet")
        raise DmgError("no HFS+ volume found in DMG")
