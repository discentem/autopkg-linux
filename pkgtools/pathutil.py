"""Path helpers for behaviour macOS gets from its (case-insensitive) filesystem."""
import fnmatch
import glob as _glob
import os


def glob_ci(pattern: str, recursive: bool = False):
    """glob.glob, falling back to a case-insensitive match per path component when nothing matches.

    Recipes are written on macOS, where `Foo.app` and `foo.app` are the same file; on Linux they are not.
    The exact-case result always wins when it exists.
    """
    hits = _glob.glob(pattern, recursive=recursive)
    if hits or "**" in pattern:
        return hits
    absolute = pattern.startswith(os.sep)
    parts = [p for p in pattern.split(os.sep) if p]
    current = [os.sep if absolute else ""]
    for part in parts:
        nxt = []
        for base in current:
            here = base or "."
            if not any(c in part for c in "*?["):
                # literal component: look for a case-insensitive twin
                if os.path.lexists(os.path.join(base, part)):
                    nxt.append(os.path.join(base, part))
                    continue
            try:
                names = os.listdir(here)
            except OSError:
                continue
            for name in names:
                if fnmatch.fnmatchcase(name.lower(), part.lower()):
                    nxt.append(os.path.join(base, name))
        current = nxt
        if not current:
            return []
    return sorted(current)
