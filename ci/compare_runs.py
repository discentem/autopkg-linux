#!/usr/bin/env python3
"""Compare what the same recipes produced on two operating systems (macOS = stock AutoPkg + real Munki, Linux = the patched
AutoPkg + linuxpkgtools + the Swift makepkginfo). macOS is the reference.

usage: compare_runs.py --a DIR --b DIR [--label-a macOS] [--label-b Linux] [--summary FILE]
Each DIR holds results.json (merged output of `recipes.py run --out`) and pkginfo/<Recipe>/*.plist (from `--collect`).

Per recipe:
  MATCH         both passed from the same downloads and made the same pkginfo
  DIFFERS       both passed from the same downloads but the pkginfo differs                      -> failure
  TOO-PERMISSIVE  B passed where A failed: a verification or check that A enforces was skipped    -> failure
  MISSING       A passed where B did not: a gap on B (listed, and a failure for this recipe set)   -> failure
  INCONCLUSIVE  a download failed on either side, or they downloaded different files (the vendor published a new
                version between the runs)                                                                -> not a failure
`_metadata` (creator, date, tool versions) is ignored.
"""
import argparse, json, os, plistlib, sys

IGNORED = {"_metadata"}
LABEL_A, LABEL_B = "macOS", "Linux"


def diff(a, b, path=""):
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if not path and k in IGNORED:
                continue
            if k not in a:
                out.append(f"{path}/{k}: only in {LABEL_B}: {b[k]!r}"[:300])
            elif k not in b:
                out.append(f"{path}/{k}: only in {LABEL_A}: {a[k]!r}"[:300])
            else:
                out += diff(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff(x, y, f"{path}[{i}]")
    elif a != b:
        out.append(f"{path}: {LABEL_A}={a!r} {LABEL_B}={b!r}"[:300])
    return out


def load(directory):
    with open(os.path.join(directory, "results.json")) as f:
        results = json.load(f)
    results = results.get("results", results)
    pkginfo = {}
    root = os.path.join(directory, "pkginfo")
    for recipe in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        for name in sorted(os.listdir(os.path.join(root, recipe))):
            with open(os.path.join(root, recipe, name), "rb") as f:
                pkginfo.setdefault(recipe, {})[name] = plistlib.load(f)
    return results, pkginfo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True); ap.add_argument("--b", required=True)
    ap.add_argument("--label-a", default="macOS"); ap.add_argument("--label-b", default="Linux")
    ap.add_argument("--summary")
    o = ap.parse_args()
    global LABEL_A, LABEL_B
    LABEL_A, LABEL_B = o.label_a, o.label_b
    ra, pa = load(o.a)
    rb, pb = load(o.b)
    rows, bad = [], 0
    for name in sorted(set(ra) | set(rb)):
        a, b = ra.get(name), rb.get(name)
        if a is None or b is None:
            rows.append(("MISSING", name, [f"not run on {o.label_b if b is None else o.label_a}"]))
            bad += 1
            continue
        sa, sb = a["status"], b["status"]
        if "network" in (sa, sb):
            # a download problem on either side (rate limit, vendor outage): no verdict to compare
            rows.append(("INCONCLUSIVE", name, [f"{o.label_a}: {sa}; {o.label_b}: {sb} (network)"]))
        elif sa != "pass" and sb == "pass":
            rows.append(("TOO-PERMISSIVE", name, [f"{o.label_a}: {sa} ({a.get('reason', '')[:120]}); {o.label_b}: pass"]))
            bad += 1
        elif sa == "pass" and sb != "pass":
            rows.append(("MISSING", name, [f"{o.label_a}: pass; {o.label_b}: {sb} ({b.get('reason', '')[:140]})"]))
            bad += 1
        elif sa != "pass":
            rows.append(("BOTH-FAIL", name, [f"{o.label_a}: {sa}; {o.label_b}: {sb}"]))
        elif a.get("downloads") != b.get("downloads"):
            changed = sorted(set(a.get("downloads", {}).items()) ^ set(b.get("downloads", {}).items()))
            rows.append(("INCONCLUSIVE", name, [f"different downloads: {[k for k, _ in changed][:4]}"]))
        else:
            details = []
            for fname in sorted(set(pa.get(name, {})) | set(pb.get(name, {}))):
                x, y = pa.get(name, {}).get(fname), pb.get(name, {}).get(fname)
                if x is None or y is None:
                    details.append(f"{fname}: only on {o.label_b if x is None else o.label_a}")
                else:
                    details += [f"{fname}{d}" for d in diff(x, y)]
            rows.append(("DIFFERS" if details else "MATCH", name, details))
            bad += bool(details)
    counts = {}
    for status, name, details in rows:
        counts[status] = counts.get(status, 0) + 1
        print(f"{status:15} {name}")
        for d in details:
            print("    " + d)
    line = ", ".join(f"**{v}** {k}" for k, v in sorted(counts.items()))
    print("\n" + line.replace("**", ""))
    if o.summary:
        with open(o.summary, "a") as f:
            f.write(f"## Recipes: {o.label_a} vs {o.label_b}\n\n{line}\n\n")
            for status, name, details in rows:
                if status not in ("MATCH", "BOTH-FAIL"):
                    f.write(f"- `{status}` {name}\n" + "".join(f"  - {d}\n" for d in details[:6]))
    if not any(s == "MATCH" for s, _, _ in rows):
        print("no recipe could be compared (nothing matched)")
        return 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
