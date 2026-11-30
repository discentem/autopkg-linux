#!/usr/bin/env python3
"""Run Munki's own makepkginfo and pkgtools.makepkginfo on the same inputs and diff the pkginfo plists.

Needs macOS with Munki installed (/usr/local/munki/makepkginfo). `_metadata` (user, date, versions) is ignored.
usage: munki_compare.py CASE...   where CASE is "item" or "item::extra,args" (args split on commas).
"""
import os, plistlib, subprocess, sys

REAL = "/usr/local/munki/makepkginfo"
IGNORED = {"_metadata"}
# Differences we accept, with the reason; anything else fails the run.
ALLOWED = {}


def run(cmd, env=None):
    p = subprocess.run(cmd, capture_output=True, env=env)
    if p.returncode != 0:
        raise SystemExit(f"FAILED {cmd}: {p.stderr.decode()[-800:]}")
    return plistlib.loads(p.stdout)


def diff(a, b, path=""):
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if not path and k in IGNORED:
                continue
            if k not in a:
                out.append(f"{path}/{k}: only in pkgtools: {b[k]!r}"[:300])
            elif k not in b:
                out.append(f"{path}/{k}: only in Munki: {a[k]!r}"[:300])
            else:
                out += diff(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff(x, y, f"{path}[{i}]")
    elif a != b:
        out.append(f"{path}: Munki={a!r} pkgtools={b!r}"[:300])
    return out


def main(cases):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root)
    bad = 0
    for case in cases:
        item, _, extra = case.partition("::")
        args = [a for a in extra.split(",") if a]
        base = [item] if item else []
        real = run([REAL] + base + args)
        mine = run([sys.executable, "-m", "pkgtools.makepkginfo"] + base + args, env)
        d = [x for x in diff(real, mine) if x.split(":")[0] not in ALLOWED]
        print(("MATCH   " if not d else "DIFFERS ") + case)
        for x in d:
            print("    " + x)
        bad += bool(d)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
