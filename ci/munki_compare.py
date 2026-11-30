#!/usr/bin/env python3
"""Run Munki's own makepkginfo and pkgtools.makepkginfo on the same inputs and diff the pkginfo plists.

Needs macOS with Munki installed (/usr/local/munki/makepkginfo). `_metadata` (user, date, versions) is ignored.

usage: munki_compare.py [--items-dir DIR] [--summary FILE] [CASE...]
  CASE        "item" or "item::extra,args" (args split on commas); an empty item compares only the extra args.
  --items-dir every *.dmg / *.pkg / *.mpkg below DIR/<recipe>/ is compared with default arguments.
Exit status 1 if any case differs. Both tools failing on the same item counts as a match (same refusal), one failing
and the other not as a difference.
"""
import argparse, os, plistlib, subprocess, sys, time

# The two tools being compared. By default Munki's own makepkginfo ("Munki") against pkgtools.makepkginfo ("pkgtools");
# both can be replaced to compare other builds, for example the Swift port on Linux against pkgtools.
REAL = os.environ.get("MUNKI_MAKEPKGINFO", "/usr/local/munki/makepkginfo")
MINE_CMD = os.environ.get("MINE_CMD")          # e.g. "/path/to/swift-built/makepkginfo"; default python -m pkgtools.makepkginfo
REAL_LABEL = os.environ.get("REAL_LABEL", "Munki")
MINE_LABEL = os.environ.get("MINE_LABEL", "pkgtools")
IGNORED = {"_metadata"}
ITEM_EXT = (".dmg", ".pkg", ".mpkg", ".iso")


def run(cmd, env=None):
    """("ok", plist) or ("err", message)."""
    try:
        p = subprocess.run(cmd, capture_output=True, env=env, timeout=1200)
    except subprocess.TimeoutExpired:
        return "err", "timeout"
    if p.returncode != 0:
        lines = p.stderr.decode("utf-8", "replace").strip().splitlines()
        return "err", (lines[-1][:200] if lines else "failed")
    return "ok", plistlib.loads(p.stdout)


def diff(a, b, path=""):
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if not path and k in IGNORED:
                continue
            if k not in a:
                out.append(f"{path}/{k}: only in {MINE_LABEL}: {b[k]!r}"[:300])
            elif k not in b:
                out.append(f"{path}/{k}: only in {REAL_LABEL}: {a[k]!r}"[:300])
            else:
                out += diff(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff(x, y, f"{path}[{i}]")
    elif a != b:
        out.append(f"{path}: {REAL_LABEL}={a!r} {MINE_LABEL}={b!r}"[:300])
    return out


def compare(label, item, args, env):
    """Returns (status, details) with status MATCH / SAME-REFUSAL / DIFFERS."""
    base = [item] if item else []
    t = time.time()
    rk, real = run([REAL] + base + args)
    mine_cmd = MINE_CMD.split() if MINE_CMD else [sys.executable, "-m", "pkgtools.makepkginfo"]
    mk, mine = run(mine_cmd + base + args, env)
    secs = time.time() - t
    if rk == "err" and mk == "err":
        return "SAME-REFUSAL", [f"both refuse: {REAL_LABEL}: {real} | {MINE_LABEL}: {mine}"], secs
    if rk != mk:
        who = REAL_LABEL if rk == "err" else MINE_LABEL
        return "DIFFERS", [f"only {who} refused: {real if rk == 'err' else mine}"], secs
    d = diff(real, mine)
    return ("MATCH" if not d else "DIFFERS"), d, secs


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--items-dir")
    ap.add_argument("--summary")
    ap.add_argument("cases", nargs="*")
    o = ap.parse_args(argv)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root)
    cases = []
    for c in o.cases:
        item, _, extra = c.partition("::")
        cases.append((c, item, [a for a in extra.split(",") if a]))
    if o.items_dir:
        for dirpath, _dirs, files in sorted(os.walk(o.items_dir)):
            for f in sorted(files):
                if f.lower().endswith(ITEM_EXT):
                    rel = os.path.relpath(os.path.join(dirpath, f), o.items_dir)
                    cases.append((rel, os.path.join(dirpath, f), []))
    rows, bad = [], 0
    for label, item, args in cases:
        status, details, secs = compare(label, item, args, env)
        print(f"{status:12} {label}  ({secs:.0f}s)", flush=True)
        for x in details:
            print("    " + x, flush=True)
        rows.append((status, label, details))
        bad += status == "DIFFERS"
    if o.summary and rows:
        n = {}
        for s, _l, _d in rows:
            n[s] = n.get(s, 0) + 1
        with open(o.summary, "a") as f:
            f.write("## pkgtools.makepkginfo vs Munki's makepkginfo\n\n" + ", ".join(f"**{v}** {k}" for k, v in sorted(n.items())) + "\n\n")
            for s, l, d in rows:
                if s != "MATCH":
                    f.write(f"- `{s}` {l}\n" + "".join(f"  - {x}\n" for x in d[:6]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
