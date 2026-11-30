#!/usr/bin/env python3
"""Compare the pkginfo files two runs of the same .munki recipes produced.

usage: compare_pkginfo_dirs.py DIR_A DIR_B [--label-a A] [--label-b B]
Each DIR holds <Recipe>/<name>.plist as copied by `recipes.py run --collect`. `_metadata` (creator, date, tool
versions) is ignored. Exit status 1 if a recipe is missing on one side or any pkginfo differs.
"""
import argparse, os, plistlib, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import munki_compare


def load(directory):
    out = {}
    for recipe in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        for f in sorted(os.listdir(os.path.join(directory, recipe))):
            with open(os.path.join(directory, recipe, f), "rb") as fh:
                out[f"{recipe}/{f}"] = plistlib.load(fh)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a"); ap.add_argument("b")
    ap.add_argument("--label-a", default="a"); ap.add_argument("--label-b", default="b")
    o = ap.parse_args()
    munki_compare.REAL_LABEL, munki_compare.MINE_LABEL = o.label_a, o.label_b
    a, b = load(o.a), load(o.b)
    bad = 0
    for name in sorted(set(a) | set(b)):
        if name not in a or name not in b:
            print(f"MISSING  {name}: only in {o.label_b if name in b else o.label_a}")
            bad += 1
            continue
        d = munki_compare.diff(a[name], b[name])
        print(("MATCH    " if not d else "DIFFERS  ") + name)
        for x in d:
            print("    " + x)
        bad += bool(d)
    if not a and not b:
        print("nothing to compare: no pkginfo files were produced")
        return 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
