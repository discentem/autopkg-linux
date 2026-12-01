#!/usr/bin/env python3
"""Run AutoPkg recipes on plain Linux and compare against recorded expectations.

    recipes.py run    --recipes DIR --autopkg DIR --rcodesign BIN --work DIR --out results.json [--only RE] [--shard I/N]
    recipes.py report --results a.json b.json ... --expected ci/expected.json [--update] [--summary out.md]

Each recipe is classified as one of:
    pass         ran to completion (signature verification included)
    unsupported  needs something this port deliberately does not provide (macOS tools, Munki, ...)
    network      the download could not be fetched (vendor down, 403, rate limit, no Range ...): not our fault
    fail         anything else: a real failure to investigate
`report` exits non-zero only on REGRESSIONS: a recipe expected to pass that no longer does.
"""
import argparse, concurrent.futures as cf, glob, hashlib, json, os, plistlib, re, shutil, subprocess, sys, time

# Processors we know cannot work here (checked statically over the recipe's whole parent chain).
MAKECATALOGS = os.environ.get("MUNKI_MAKECATALOGS", "/usr/local/munki/makecatalogs")   # Munki's own Linux build, installed by the workflow
UNSUPPORTED_PROCESSORS = {
    "Installer": "installs onto the running macOS system",
    "InstallFromDMG": "installs onto the running macOS system",
    "DmgCreator": "needs hdiutil create",
}
# Error text that means "not supported on this platform" rather than "broken".
UNSUPPORTED_PATTERNS = [
    r"only supported on macOS", r"not available on this platform", r"autopkgserver", r"is not supported on this platform",
    r"No such file or directory: '/usr/sbin/pkgutil'", r"No such file or directory: '/usr/bin/(hdiutil|ditto|codesign|installer|pkgbuild)'",
    r"APFS volume", r"transparent compression", r"code signature verification is not supported",
    r"ADC compression", r"uses LZFSE compression; install",
    r"extended attributes \(com\.apple\.cs",   # generic code whose signature lives in xattrs (e.g. VLC's .luac files)
]
NETWORK_PATTERNS = [
    r"no UDIF trailer",            # the "dmg" the vendor served is not a dmg (discontinued product, error page)
    r"HTTP Error \d+", r"curl: \(\d+\)", r"Connection (refused|reset|aborted)", r"timed out", r"Could not resolve host",
    r"Name or service not known", r"Temporary failure in name resolution", r"SSL", r"urlopen error", r"Download failed",
    r"Can't download", r"HTTPSConnectionPool", r"ConnectionError", r"403 Forbidden", r"429", r"returned HTTP status",
    r"Unable to retrieve", r"couldn't be (downloaded|retrieved)", r"Failed to (fetch|download)",
    r"GitHub API status code (403|429)",   # unauthenticated GitHub API rate limit
]


def load_recipe(path):
    with open(path, "rb") as f:
        raw = f.read()
    if path.endswith(".yaml"):
        import yaml
        return yaml.safe_load(raw)
    return plistlib.loads(raw)


def collect(recipes_dir):
    out = {}
    for p in sorted(glob.glob(os.path.join(recipes_dir, "**", "*.recipe"), recursive=True)
                    + glob.glob(os.path.join(recipes_dir, "**", "*.recipe.yaml"), recursive=True)):
        name = os.path.basename(p)
        name = name[:-len(".recipe.yaml")] if name.endswith(".yaml") else name[:-len(".recipe")]
        try:
            r = load_recipe(p)
        except Exception as e:
            out[name] = {"path": p, "error": f"unparseable: {e}"}
            continue
        out[name] = {"path": p, "id": r.get("Identifier"), "parent": r.get("ParentRecipe"),
                     "procs": [s.get("Processor") for s in (r.get("Process") or [])]}
    return out


def chain_processors(name, recipes, by_id):
    """All processors in the recipe and its ancestors; (procs, missing_parent)."""
    procs, seen, cur = [], set(), recipes[name]
    while cur:
        if "error" in cur:
            return procs, cur["error"]
        procs += cur["procs"]
        parent = cur.get("parent")
        if not parent:
            break
        if parent in seen:
            return procs, "ParentRecipe loop"
        seen.add(parent)
        cur = by_id.get(parent)
        if cur is None:
            return procs, f"parent recipe {parent} is not in this repository"
    return procs, None


def static_status(name, recipes, by_id):
    procs, problem = chain_processors(name, recipes, by_id)
    if problem:
        return {"status": "unsupported", "reason": problem}
    for p in procs:
        if p in UNSUPPORTED_PROCESSORS:
            return {"status": "unsupported", "reason": f"{p}: {UNSUPPORTED_PROCESSORS[p]}", "processor": p}
    return None


FAIL_RE = re.compile(r"The following recipes failed:\s*\n\s+(?P<name>\S+)\s*\n\s+(?P<err>.+)", re.M)
PROC_RE = re.compile(r"Processor: (?P<proc>[\w.]+): Error: (?P<msg>.*)", re.S)


def classify(code, output, timed_out):
    if timed_out:
        return {"status": "network", "reason": "timed out (download too slow or hung)"}
    m = FAIL_RE.search(output)
    if code == 0 and not m:
        return {"status": "pass", "reason": ""}
    err = (m.group("err") if m else output.strip().splitlines()[-1] if output.strip() else "no output").strip()
    pm = PROC_RE.search(err)
    proc, msg = (pm.group("proc"), pm.group("msg").strip()) if pm else ("", err)
    msg1 = " ".join(msg.split())[:300]
    for pat in UNSUPPORTED_PATTERNS:
        if re.search(pat, msg, re.I):
            return {"status": "unsupported", "reason": msg1, "processor": proc}
    for pat in NETWORK_PATTERNS:
        if re.search(pat, msg, re.I) or (proc in ("URLDownloader", "URLDownloaderPython") and "Error" in err):
            return {"status": "network", "reason": msg1, "processor": proc}
    return {"status": "fail", "reason": msg1, "processor": proc}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_one(name, info, a):
    work = os.path.join(a.work, name)
    # --cache-root keeps downloads between runs, so two implementations can be compared on exactly the same files
    cache = os.path.join(a.cache_root, name) if a.cache_root else os.path.join(work, "cache")
    os.makedirs(cache, exist_ok=True)
    prefs = os.path.join(work, "prefs.json")
    munki_repo = os.path.join(work, "munki_repo")  # empty throwaway repo for the .munki recipes
    for sub in ("pkgs", "pkgsinfo", "catalogs", "icons", "manifests"):
        os.makedirs(os.path.join(munki_repo, sub), exist_ok=True)
    with open(prefs, "w") as f:
        json.dump({"RECIPE_SEARCH_DIRS": [os.path.abspath(a.recipes)], "RECIPE_OVERRIDE_DIRS": [],
                   "CACHE_DIR": os.path.abspath(cache), "FAIL_RECIPES_WITHOUT_TRUST_INFO": False,
                   "MUNKI_REPO": os.path.abspath(munki_repo)}, f)
    env = dict(os.environ)
    env.update(PYTHONPATH=os.pathsep.join([os.path.abspath(a.repo), os.path.join(os.path.abspath(a.autopkg), "Code")]),
               AUTOPKG_RCODESIGN=os.path.abspath(a.rcodesign), AUTOPKG_RECIPE_MAP_PATH=os.path.abspath(a.recipe_map),
               HOME=os.path.abspath(work))
    cmd = [sys.executable, os.path.join(os.path.abspath(a.autopkg), "Code", "autopkg"), "run", "-v", "--prefs", prefs, name]
    t = time.time()
    attempts = 2
    for i in range(attempts):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=a.timeout, env=env)
            res = classify(p.returncode, p.stdout + p.stderr, False)
            log = p.stdout + p.stderr
        except subprocess.TimeoutExpired as e:
            res, log = classify(1, "", True), (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        if res["status"] != "network":
            break  # only retry when the network looked flaky
    res["seconds"] = round(time.time() - t, 1)
    if res["status"] == "pass":
        # what this run downloaded, for ci/compare_runs.py: the same recipe on another OS must have started from the
        # same files, or comparing what it made from them means nothing
        res["downloads"] = {os.path.basename(f): sha256_file(f)
                            for f in sorted(glob.glob(os.path.join(cache, "*", "downloads", "*")))
                            # *.info.json is AutoPkg's own bookkeeping (ETag, timestamps), different on every run
                            if os.path.isfile(f) and not f.endswith(".info.json")}
    os.makedirs(os.path.join(a.work, "logs"), exist_ok=True)
    with open(os.path.join(a.work, "logs", name + ".log"), "w") as f:
        f.write(log[-20000:])
    if a.collect and res["status"] == "pass" and name.endswith(".pkg"):
        for f in glob.glob(os.path.join(cache, "*", "*.pkg")):
            os.makedirs(os.path.join(a.collect, name), exist_ok=True)
            shutil.copy2(f, os.path.join(a.collect, name, os.path.basename(f)))
    if res["status"] == "pass" and name.endswith(".munki") and os.path.exists(MAKECATALOGS):
        # Munki's own (Linux) makecatalogs must accept what we wrote and list it in the catalog
        p = subprocess.run([MAKECATALOGS, munki_repo], capture_output=True, text=True)
        names = set()
        try:
            with open(os.path.join(munki_repo, "catalogs", "all"), "rb") as f:
                names = {i.get("name") for i in plistlib.load(f)}
        except (OSError, ValueError):
            pass
        imported = set()
        for f in glob.glob(os.path.join(munki_repo, "pkgsinfo", "**", "*.plist"), recursive=True):
            with open(f, "rb") as fh:
                imported.add(plistlib.load(fh).get("name"))
        # recipes that legitimately import nothing (MakeCatalogs itself, items already current) only need rc == 0
        if p.returncode != 0 or (imported and not imported <= names):
            res = {"status": "fail", "reason": f"makecatalogs: rc={p.returncode} imported={sorted(imported)} "
                                               f"catalog={sorted(names)} {p.stderr.strip()[-300:]}", "processor": "makecatalogs"}
    if a.collect and res["status"] == "pass" and name.endswith(".munki"):
        for f in glob.glob(os.path.join(munki_repo, "pkgsinfo", "**", "*.plist"), recursive=True):
            os.makedirs(os.path.join(a.collect, name), exist_ok=True)
            shutil.copy2(f, os.path.join(a.collect, name, os.path.basename(f)))
    if a.collect_munki and res["status"] == "pass" and name.endswith(".munki"):
        # the installer items this recipe imported, for comparing against Munki's own tool on macOS (size-capped: artifacts are not free)
        for f in glob.glob(os.path.join(munki_repo, "pkgs", "**", "*"), recursive=True):
            if os.path.isfile(f) and os.path.getsize(f) <= a.max_item_mb * 1024 * 1024:
                os.makedirs(os.path.join(a.collect_munki, name), exist_ok=True)
                shutil.copy2(f, os.path.join(a.collect_munki, name, os.path.basename(f)))
    if not a.keep:
        shutil.rmtree(work, ignore_errors=True)
    return name, res


def cmd_run(a):
    a.repo = a.repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    recipes = collect(a.recipes)
    by_id = {r["id"]: r for r in recipes.values() if r.get("id")}
    names = [n for n in recipes if not a.only or re.search(a.only, n)]
    if a.shard:
        i, n = map(int, a.shard.split("/"))
        names = [x for k, x in enumerate(names) if k % n == i - 1]
    results, todo = {}, []
    for n in names:
        s = static_status(n, recipes, by_id)
        (results.__setitem__(n, dict(s, seconds=0)) if s else todo.append(n))
    print(f"{len(names)} recipes: {len(results)} statically unsupported, {len(todo)} to run", flush=True)
    if a.list_only:
        print("\n".join(todo)); return 0
    os.makedirs(a.work, exist_ok=True)
    a.recipe_map = os.path.join(a.work, "recipe_map.json")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.path.abspath(a.repo), os.path.join(os.path.abspath(a.autopkg), "Code")]),
               AUTOPKG_RECIPE_MAP_PATH=os.path.abspath(a.recipe_map), HOME=os.path.abspath(a.work))
    prefs = os.path.join(a.work, "map-prefs.json")
    with open(prefs, "w") as f:
        json.dump({"RECIPE_SEARCH_DIRS": [os.path.abspath(a.recipes)], "RECIPE_OVERRIDE_DIRS": []}, f)
    subprocess.run([sys.executable, os.path.join(os.path.abspath(a.autopkg), "Code", "autopkg"), "generate-recipe-map", "--prefs", prefs],
                   env=env, capture_output=True)
    with cf.ThreadPoolExecutor(max_workers=a.jobs) as ex:
        for fut in cf.as_completed([ex.submit(run_one, n, recipes[n], a) for n in todo]):
            n, res = fut.result()
            results[n] = res
            print(f"{res['status']:12s} {n:50s} {res.get('seconds', 0):6.1f}s  {res.get('reason', '')[:90]}", flush=True)
    with open(a.out, "w") as f:
        json.dump(dict(sorted(results.items())), f, indent=1)
    return 0


def cmd_report(a):
    results = {}
    for p in a.results:
        with open(p) as f:
            results.update(json.load(f))
    expected = {}
    if os.path.exists(a.expected):
        with open(a.expected) as f:
            expected = json.load(f)
    counts = {}
    for r in results.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    regress, improved, new = [], [], []
    for n, r in sorted(results.items()):
        e = expected.get(n, {}).get("status")
        if e is None:
            new.append(n)
        elif e == "pass" and r["status"] != "pass" and r["status"] != "network":
            regress.append(n)
        elif e != "pass" and r["status"] == "pass":
            improved.append(n)
    lines = ["# Recipes on Linux", "", f"{len(results)} recipes: " + ", ".join(f"**{v}** {k}" for k, v in sorted(counts.items())), ""]
    if regress:
        lines += ["## Regressions (expected to pass)", ""] + [f"- `{n}`: {results[n]['status']} — {results[n].get('reason','')[:160]}" for n in regress] + [""]
    if improved:
        lines += ["## Newly passing (update expected.json)", ""] + [f"- `{n}`" for n in improved] + [""]
    if new:
        lines += ["## Not in expected.json", "", ", ".join(f"`{n}`" for n in new[:60]), ""]
    fails = [n for n, r in results.items() if r["status"] == "fail"]
    if fails:
        lines += ["## Failing (not regressions)", ""] + [f"- `{n}` ({results[n].get('processor','')}): {results[n].get('reason','')[:140]}" for n in sorted(fails)] + [""]
    lines += ["## Unsupported, by reason", ""]
    by = {}
    for n, r in results.items():
        if r["status"] == "unsupported":
            by.setdefault(r.get("reason", "")[:80], []).append(n)
    for reason, ns in sorted(by.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"- {len(ns)} × {reason}")
    text = "\n".join(lines)
    print(text)
    if a.summary:
        with open(a.summary, "a") as f:
            f.write(text + "\n")
    if a.update:
        with open(a.expected, "w") as f:
            json.dump({n: {"status": r["status"], "reason": r.get("reason", "")[:200]} for n, r in sorted(results.items())}, f, indent=1)
        print(f"\nwrote {a.expected}")
        return 0
    return 1 if regress else 0


def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--recipes", required=True); r.add_argument("--autopkg", required=True); r.add_argument("--rcodesign", required=True)
    r.add_argument("--work", required=True); r.add_argument("--out", required=True); r.add_argument("--repo")
    r.add_argument("--only"); r.add_argument("--shard"); r.add_argument("--jobs", type=int, default=4)
    r.add_argument("--timeout", type=int, default=900); r.add_argument("--keep", action="store_true"); r.add_argument("--collect", help="copy packages built by passing .pkg recipes here"); r.add_argument("--collect-munki", help="copy the installer items imported by passing .munki recipes here"); r.add_argument("--max-item-mb", type=int, default=300); r.add_argument("--cache-root", help="keep each recipe's AutoPkg cache (downloads) here, reusable by another run"); r.add_argument("--list-only", action="store_true")
    q = sub.add_parser("report")
    q.add_argument("--results", nargs="+", required=True); q.add_argument("--expected", required=True)
    q.add_argument("--update", action="store_true"); q.add_argument("--summary")
    a = ap.parse_args()
    sys.exit(cmd_run(a) if a.cmd == "run" else cmd_report(a))


if __name__ == "__main__":
    main()
