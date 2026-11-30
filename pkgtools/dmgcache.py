"""Per-process cache of extracted DMGs: each image is opened and extracted at most once per run.

`acquire()` stands in for `hdiutil attach` (returns a directory), `release()` for `detach`. Extraction can be
limited to the in-image paths a recipe actually asks for and is extended on demand by `ensure()`.
Unreferenced entries are dropped when another image is acquired (bounded disk use) and everything is
deleted at interpreter exit.
"""
import atexit
import os
import shutil
import tempfile
import threading
from typing import Iterable, Optional

from .dmg import DmgImage

FULL = None  # sentinel for "everything"


class _Entry:
    def __init__(self, key, directory, image):
        self.key, self.dir, self.image = key, directory, image
        self.refs = 0
        self.full = False
        self.covered = set()
        self.extractions = 0  # how many extract() calls this entry needed (for tests/metrics)


class MountCache:
    def __init__(self):
        self._lock = threading.RLock()
        self._by_key = {}
        self._by_dir = {}
        atexit.register(self.close_all)

    @staticmethod
    def _key(path: str):
        st = os.stat(path)
        return (os.path.realpath(path), st.st_size, st.st_mtime_ns)

    def _extend(self, e: _Entry, only: Optional[Iterable[str]]):
        if e.full:
            return
        if only is None:
            e.image.extract(e.dir, None)
            e.full = True
            e.extractions += 1
            return
        new = [p for p in only if p not in e.covered]
        if new:
            e.image.extract(e.dir, new)
            e.covered.update(new)
            e.extractions += 1

    def acquire(self, dmg_path: str, only: Optional[Iterable[str]] = None) -> str:
        only = None if only is None else [p for p in only]
        if only is not None and any(p.strip("/") == "" for p in only):
            only = None
        key = self._key(dmg_path)
        with self._lock:
            e = self._by_key.get(key)
            if e is None:
                self._drop_unreferenced()
                directory = tempfile.mkdtemp(prefix="autopkg-dmg-")
                try:
                    e = _Entry(key, directory, DmgImage(dmg_path))
                except Exception:
                    shutil.rmtree(directory, ignore_errors=True)
                    raise
                self._by_key[key] = e
                self._by_dir[directory] = e
            try:
                self._extend(e, only)
            except Exception:
                self._discard(e)
                raise
            e.refs += 1
            return e.dir

    def ensure(self, mount_dir: str, subpath: str) -> bool:
        """Make sure `subpath` (glob) is extracted in an entry we own. False if mount_dir is not ours."""
        with self._lock:
            e = self._by_dir.get(mount_dir)
            if e is None:
                return False
            self._extend(e, None if not subpath.strip("/") else [subpath])
            return True

    def release(self, mount_dir: str):
        with self._lock:
            e = self._by_dir.get(mount_dir)
            if e is not None and e.refs > 0:
                e.refs -= 1

    def entry(self, mount_dir: str) -> Optional[_Entry]:
        return self._by_dir.get(mount_dir)

    def _discard(self, e: _Entry):
        self._by_key.pop(e.key, None)
        self._by_dir.pop(e.dir, None)
        try:
            e.image.close()
        finally:
            shutil.rmtree(e.dir, ignore_errors=True)

    def _drop_unreferenced(self):
        for e in [x for x in self._by_key.values() if x.refs == 0]:
            self._discard(e)

    def close_all(self):
        with self._lock:
            for e in list(self._by_key.values()):
                self._discard(e)


CACHE = MountCache()
