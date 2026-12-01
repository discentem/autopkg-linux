"""Open a .dmg and extract (part of) the filesystem inside it: the Linux stand-in for `hdiutil attach`."""
import struct
from typing import Iterable, Optional

from .hfsplus import HfsError, HfsPlusVolume
from .udif import DmgError, UdifImage


class DmgImage:
    """An opened DMG whose HFS+ volume can be extracted repeatedly (the catalog is scanned once)."""

    def __init__(self, path: str):
        self._img = UdifImage(path)
        try:
            self.volume = self._find_volume()
        except Exception:
            self._img.close()
            raise

    def _find_volume(self) -> HfsPlusVolume:
        saw_apfs = False
        for part in self._img.partitions:
            if part.size < 4096:
                continue
            head = part.read(0, 4096)
            if head[32:36] == b"NXSB":
                saw_apfs = True
                continue
            if head[1024:1026] in (b"H+", b"HX"):
                try:
                    return HfsPlusVolume(part)
                except (HfsError, struct.error) as e:
                    raise DmgError(f"HFS+ volume unreadable: {e}")
        if saw_apfs:
            raise DmgError("this DMG contains an APFS volume; APFS is not supported yet")
        raise DmgError("no HFS+ volume found in DMG")

    def extract(self, dest: str, only: Optional[Iterable[str]] = None) -> int:
        """Extract everything, or only in-image glob paths (e.g. 'Foo.app', 'Install *.pkg')."""
        try:
            return self.volume.extract(dest, list(only) if only is not None else None)
        except (HfsError, struct.error) as e:
            raise DmgError(f"HFS+ extraction failed: {e}")

    def close(self):
        self._img.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def extract_dmg(dmg_path: str, dest: str, only: Optional[Iterable[str]] = None) -> int:
    with DmgImage(dmg_path) as im:
        return im.extract(dest, only)
