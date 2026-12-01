#!/usr/bin/env python3
"""Run two makepkginfo executables on the same inputs and diff the pkginfo they print (`_metadata` is ignored).

usage: compare_tools.py REF_EXE NEW_EXE CASE...
  CASE  "item" or "item::arg,arg" (args split on commas); an empty item compares only the arguments.
Exit status 1 if any case differs. Both tools failing on a case is a match (same refusal); only one failing is a difference.
"""
import os, plistlib, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare_runs


def run(exe, argv):
    p = subprocess.run([exe] + argv, capture_output=True, timeout=1200)
    if p.returncode != 0:
        return "err", (p.stderr.decode("utf-8", "replace").strip().splitlines() or ["failed"])[-1][:200]
    return "ok", plistlib.loads(p.stdout)


def main():
    ref, new, cases = sys.argv[1], sys.argv[2], sys.argv[3:]
    compare_runs.LABEL_A, compare_runs.LABEL_B = "reference", "new"
    bad = 0
    for case in cases:
        item, _, extra = case.partition("::")
        argv = ([item] if item else []) + (extra.split(",") if extra else [])
        (ka, a), (kb, b) = run(ref, argv), run(new, argv)
        if ka == kb == "ok":
            d = compare_runs.diff(a, b)
        elif ka == kb:
            d = []
        else:
            d = [f"reference: {ka} ({a if ka == 'err' else ''}); new: {kb} ({b if kb == 'err' else ''})"]
        print(("DIFFERS " if d else "MATCH   ") + case[:100])
        for line in d:
            print("    " + line)
        bad += bool(d)
    sys.exit(1 if bad else 0)


main()
