"""A small shared thread pool for decompression.

Python's lzma, bz2 and zlib modules release the interpreter lock while they decompress, so independent chunks (pbzx
chunks, DMG chunks) decode on several cores with plain threads. LINUXPKGTOOLS_THREADS=1 (or 0) turns this off, which
gives the simple one-chunk-at-a-time behaviour; the default is min(8, CPU count).
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

_lock = threading.Lock()
_pool: Optional[ThreadPoolExecutor] = None


def workers() -> int:
    raw = os.environ.get("LINUXPKGTOOLS_THREADS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            raise ValueError(f"LINUXPKGTOOLS_THREADS must be a number, not {raw!r}")
    return max(1, min(8, os.cpu_count() or 1))


def pool() -> Optional[ThreadPoolExecutor]:
    """The shared pool, or None when running single-threaded."""
    global _pool
    n = workers()
    if n <= 1:
        return None
    with _lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=n, thread_name_prefix="linuxpkgtools")
        return _pool
