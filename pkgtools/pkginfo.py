"""Munki pkginfo generation (the parts of `makepkginfo` that autopkg's Munki processors use), stdlib only.

Behaviour follows Munki 7's Swift `pkginfolib.swift` / `pkgutils.swift` (the reference implementation) so that the
plists match what a Mac produces. Differences, all because Linux has none of the macOS tools Munki shells out to:

* flat packages are read with our xar reader instead of `/usr/bin/xar`;
* disk images are extracted with `pkgtools.dmgcache` instead of `hdiutil attach`;
* the restart action comes from PackageInfo/Distribution attributes instead of `installer -query RestartAction`;
* bundle-style (directory) packages are not supported.
"""
import hashlib
import os
import re
import plistlib
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

from .xar import XarArchive, XarError

PlistDict = Dict[str, object]


class PkginfoError(Exception):
    pass


# ----------------------------------------------------------------------------------------- versions
def _tokens(s: str):
    return re.findall(r"\d+|\D+", s)


def _numeric_cmp(a: str, b: str) -> int:
    """Foundation's `compare(_, options: .numeric)`: digit runs compare as numbers, everything else literally."""
    ta, tb = _tokens(a), _tokens(b)
    for x, y in zip(ta, tb):
        if x.isdigit() and y.isdigit():
            if int(x) != int(y):
                return -1 if int(x) < int(y) else 1
        elif x != y:
            return -1 if x < y else 1
    return (len(ta) > len(tb)) - (len(ta) < len(tb))


def version_cmp(lhs: str, rhs: str) -> int:
    """MunkiVersion ordering: pad both to the same number of dot components, then numeric compare."""
    n = max(len([c for c in lhs.split(".") if c]), len([c for c in rhs.split(".") if c]))

    def pad(v):
        parts = [c for c in v.split(".") if c]
        parts += ["0"] * (n - len(parts))
        return ".".join(parts)

    return _numeric_cmp(pad(lhs), pad(rhs))


def max_version(versions: List[str]) -> Optional[str]:
    best = None
    for v in versions:
        if best is None or version_cmp(v, best) > 0:
            best = v
    return best


def name_and_version(s: str):
    """Split "Foo-1.2" into ("Foo", "1.2") on the last hyphen / double hyphen followed by a digit."""
    for delim in ("--", "-"):
        if delim in s:
            parts = s.split(delim)
            if len(parts) > 1:
                version = parts[-1]
                if version[:1].isdigit():
                    return delim.join(parts[:-1]), version
    return s, ""


# ----------------------------------------------------------------------------------------- hashes / files
def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_plist(path: str):
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except Exception:
        return None


# ----------------------------------------------------------------------------------------- bundles
def get_bundle_info(bundle: str) -> Optional[PlistDict]:
    for rel in ("Contents/Info.plist", "Resources/Info.plist"):
        p = os.path.join(bundle, rel)
        if os.path.isfile(p):
            d = read_plist(p)
            return d if isinstance(d, dict) else None
    return None


def _app_executable(bundle: str) -> str:
    name = os.path.splitext(os.path.basename(bundle.rstrip("/")))[0]
    info = get_bundle_info(bundle)
    if info:
        if isinstance(info.get("CFBundleExecutable"), str):
            name = info["CFBundleExecutable"]
        elif isinstance(info.get("CFBundleName"), str):
            name = info["CFBundleName"]
    p = os.path.join(bundle, "Contents", "MacOS", name)
    return p if os.path.exists(p) else ""


def is_application(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    if path.rstrip("/").endswith(".app"):
        return True
    if os.path.splitext(path.rstrip("/"))[1] != "":
        return False
    info = get_bundle_info(path)
    if info is not None:
        t = info.get("CFBundlePackageType")
        if isinstance(t, str) and t != "APPL":
            return False
        return bool(_app_executable(path))
    return False


def create_installs_item(itempath: str) -> PlistDict:
    """An 'installs' array entry: application / bundle / plist / file, with version info for later comparison."""
    info: PlistDict = {}
    plist = get_bundle_info(itempath)
    if plist is not None:
        info["type"] = "application" if is_application(itempath) else "bundle"
        for key in ("CFBundleName", "CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleVersion"):
            if isinstance(plist.get(key), str):
                info[key] = plist[key]
        if isinstance(plist.get("LSMinimumSystemVersion"), str):
            info["minosversion"] = plist["LSMinimumSystemVersion"]
        elif isinstance(plist.get("LSMinimumSystemVersionByArchitecture"), dict):
            vals = [v for v in plist["LSMinimumSystemVersionByArchitecture"].values() if isinstance(v, str)]
            top = max_version(vals)
            if top is not None:
                info["minosversion"] = top
        elif isinstance(plist.get("SystemVersionCheck:MinimumSystemVersion"), str):
            info["minosversion"] = plist["SystemVersionCheck:MinimumSystemVersion"]
    else:
        p = read_plist(itempath) if os.path.isfile(itempath) else None
        if isinstance(p, dict):
            info["type"] = "plist"
            for key in ("CFBundleShortVersionString", "CFBundleVersion"):
                if isinstance(p.get(key), str):
                    info[key] = p[key]
    short = info.get("CFBundleShortVersionString")
    if isinstance(short, str):
        if not short[:1].isdigit():
            if "CFBundleVersion" in info:
                info["version_comparison_key"] = "CFBundleVersion"
        else:
            info["version_comparison_key"] = "CFBundleShortVersionString"
    elif "CFBundleVersion" in info:
        info["version_comparison_key"] = "CFBundleVersion"
    if "CFBundleShortVersionString" not in info and "CFBundleVersion" not in info:
        info["type"] = "file"
        if os.path.isfile(itempath) or os.path.islink(itempath):
            try:
                info["md5checksum"] = md5_file(itempath)
            except OSError:
                pass
    if info:
        info["path"] = itempath
    return info


# ----------------------------------------------------------------------------------------- flat packages
def _parse(data: bytes):
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        return None


def _receipt_from_package_info(data: bytes) -> Optional[PlistDict]:
    root = _parse(data)
    if root is None:
        return None
    for el in root.iter("pkg-info"):
        ident, version = el.get("identifier"), el.get("version")
        if ident is not None and version is not None:
            r: PlistDict = {"packageid": ident, "version": version}
            if el.get("minimumSystemVersion"):
                r["minimum_os_version"] = el.get("minimumSystemVersion")
            payload = el.find("payload")
            if payload is not None and payload.get("installKBytes") is not None:
                try:
                    r["installed_size"] = int(payload.get("installKBytes"))
                except ValueError:
                    pass
            return r
    return None


def _product_version(root) -> str:
    for el in root.iter("product"):
        return el.get("version") or ""
    return ""


def _min_os_from_dist(root) -> str:
    for vc in root.iter("volume-check"):
        allowed = vc.find("allowed-os-versions")
        if allowed is None:
            return ""
        mins = [o.get("min") for o in allowed.findall("os-version") if o.get("min")]
        return max_version(mins) or ""
    return ""


def _receipts_from_dist(root) -> List[PlistDict]:
    refs: Dict[str, PlistDict] = {}
    has_file = set()
    for el in root.iter("pkg-ref"):
        pid = el.get("id")
        if not pid:
            continue
        r = refs.setdefault(pid, {"packageid": pid})
        if el.get("version"):
            r["version"] = el.get("version")
        if el.get("installKBytes"):
            try:
                r["installed_size"] = int(el.get("installKBytes"))
            except ValueError:
                pass
        if "".join(el.itertext()).strip():
            has_file.add(pid)
    return [r for pid, r in refs.items() if pid in has_file and "version" in r]


_RESTART_RANK = {"RecommendRestart": 1, "RequireLogout": 2, "RequireRestart": 3, "RequireShutdown": 4}
_POSTINSTALL = {"logout": "RequireLogout", "restart": "RequireRestart", "shutdown": "RequireShutdown"}


def flat_package_info(pkgpath: str, warn=lambda m: None) -> PlistDict:
    """Receipts, product version, minimum OS and restart action of a flat package (Munki's getFlatPackageInfo)."""
    info: PlistDict = {}
    receipts: List[PlistDict] = []
    product_version = ""
    min_os = ""
    restart = ""
    try:
        with XarArchive(pkgpath) as x:
            names = x.names()
            for name in names:
                if name.endswith("PackageInfo"):
                    data = x.read(name)
                    r = _receipt_from_package_info(data)
                    root = _parse(data)
                    if root is not None:
                        for el in root.iter("pkg-info"):
                            act = _POSTINSTALL.get(el.get("postinstall-action") or "")
                            if act and _RESTART_RANK[act] > _RESTART_RANK.get(restart, 0):
                                restart = act
                    if r is not None:
                        if r.get("installed_size") is not None:  # no installed_size means no payload
                            receipts.append(r)
                        v = r.get("version")
                        if isinstance(v, str) and version_cmp(v, product_version) > 0:
                            product_version = v
            for name in names:
                if name.endswith("Distribution"):
                    root = _parse(x.read(name))
                    if root is not None:
                        product_version = _product_version(root)
                        min_os = _min_os_from_dist(root)
                        if not receipts:
                            receipts = _receipts_from_dist(root)
                        for el in root.iter("pkg-ref"):
                            act = el.get("onConclusion")
                            if act in _RESTART_RANK and _RESTART_RANK[act] > _RESTART_RANK.get(restart, 0):
                                restart = act
                    break
    except (XarError, OSError) as e:
        warn(f"WARNING: An error occurred while reading {pkgpath}: {e}")
        return info
    if not receipts:
        warn("WARNING: No receipts found in Distribution or PackageInfo files within the package.")
    if receipts:
        info["receipts"] = receipts
    if product_version:
        info["product_version"] = product_version
    if not min_os:
        for r in receipts:
            v = r.get("minimum_os_version")
            if isinstance(v, str) and version_cmp(v, min_os) > 0:
                min_os = v
    if min_os:
        info["minimum_os_version"] = min_os
    if restart:
        info["RestartAction"] = restart
    if not info:
        warn(f"WARNING: Could not parse any useful info from {pkgpath}")
    return info


def has_valid_package_ext(path: str) -> bool:
    return path.lower().rstrip("/").endswith((".pkg", ".mpkg"))


def has_valid_disk_image_ext(path: str) -> bool:
    return path.lower().endswith((".dmg", ".iso", ".sparseimage", ".sparsebundle", ".cdr"))


def package_metadata(pkgpath: str, warn=lambda m: None) -> PlistDict:
    """Munki's getPackageMetaData for a flat package file."""
    if not has_valid_package_ext(pkgpath):
        warn(f"{pkgpath} does not appear to be an Apple installer package.")
        return {}
    if os.path.isdir(pkgpath):
        raise PkginfoError(f"{pkgpath} is a bundle-style package; only flat packages are supported on Linux")
    pkginfo = flat_package_info(pkgpath, warn)
    restart = pkginfo.pop("RestartAction", None)
    if restart:
        pkginfo["RestartAction"] = restart
    version = pkginfo.pop("product_version", "") or ""
    if not version:
        receipts = pkginfo.get("receipts") or []
        version = max_version([r.get("version", "0.0") for r in receipts]) or ""
    pkginfo["version"] = version or "0.0.0.0.0"
    base = os.path.splitext(os.path.basename(pkgpath.rstrip("/")))[0]
    pkginfo["name"] = name_and_version(base)[0]
    size = sum(r["installed_size"] for r in (pkginfo.get("receipts") or []) if isinstance(r.get("installed_size"), int))
    if size > 0:
        pkginfo["installed_size"] = size
    return pkginfo


def create_pkginfo_from_pkg(pkgpath: str, warn=lambda m: None) -> PlistDict:
    info = package_metadata(pkgpath, warn)
    if info and not os.path.isdir(pkgpath):
        info["installer_item_size"] = os.path.getsize(pkgpath) // 1024
        info["installer_item_hash"] = sha256_file(pkgpath)
    return info


# ----------------------------------------------------------------------------------------- disk images
def _applications_in(dirpath: str) -> List[str]:
    try:
        names = sorted(os.listdir(dirpath))
    except OSError:
        return []
    return [n for n in names if is_application(os.path.join(dirpath, n))]


def _drag_and_drop(mount: str, o: dict, ensure) -> PlistDict:
    """Pkginfo for a drag-and-drop image (an app, or a folder of apps, copied to /Applications)."""
    item = o.get("item") or ""
    explicit = bool(item)
    dest_path = o.get("destinationpath")
    if not item:
        for n in sorted(os.listdir(mount)):
            if is_application(os.path.join(mount, n)):
                item = n
                break
    if not item and not o.get("item"):
        ensure("*")   # a folder of apps needs the tree one level down
        for n in sorted(os.listdir(mount)):
            p = os.path.join(mount, n)
            if os.path.isdir(p) and not is_application(p):
                apps = _applications_in(p)
                if apps:
                    return _folder_with_apps(mount, n, apps, o)
    if item:
        prefix = mount.rstrip("/") + "/"
        if item.startswith(prefix):
            item = item[len(prefix):]
        if explicit:
            # the item may be a folder of apps or a plain file rather than an app: then it is needed in full
            p = os.path.join(mount, item)
            if not (os.path.isdir(p) and get_bundle_info(p) is not None):
                ensure(item)
                p = os.path.join(mount, item)
            if os.path.isdir(p) and not is_application(p):
                apps = _applications_in(p)
                if apps:
                    return _folder_with_apps(mount, item, apps, o)
    if not item:
        raise PkginfoError("No application found on disk image.")
    installs = create_installs_item(os.path.join(mount, item))
    if not installs:
        return {}
    dest_item = o.get("destitemname") or item
    items_to_copy: PlistDict = {}
    if o.get("destitemname"):
        items_to_copy["destination_item"] = dest_item
    installs["path"] = os.path.join(dest_path or "/Applications", os.path.basename(dest_item))
    info: PlistDict = {}
    info["name"] = installs["CFBundleName"] if isinstance(installs.get("CFBundleName"), str) else os.path.splitext(item)[0]
    key = installs.get("version_comparison_key") or "CFBundleShortVersionString"
    info["version"] = installs.get(key) if isinstance(installs.get(key), str) else "0.0.0.0.0"
    if isinstance(installs.get("minosversion"), str):
        info["minimum_os_version"] = installs["minosversion"]
    info["installs"] = [installs]
    info["installer_type"] = "copy_from_dmg"
    items_to_copy["source_item"] = item
    items_to_copy["destination_path"] = dest_path or "/Applications"
    for k in ("user", "group", "mode"):
        if o.get(k):
            items_to_copy[k] = o[k]
    info["items_to_copy"] = [items_to_copy]
    info["uninstallable"] = True
    info["uninstall_method"] = "remove_copied_items"
    return info


def _folder_with_apps(mount: str, folder: str, apps: List[str], o: dict) -> PlistDict:
    dest_path = o.get("destinationpath") or "/Applications"
    dest_folder = o.get("destitemname") or folder
    copy: PlistDict = {"source_item": folder, "destination_path": dest_path}
    if o.get("destitemname"):
        copy["destination_item"] = dest_folder
    for k in ("user", "group", "mode"):
        if o.get(k):
            copy[k] = o[k]
    install_dir = os.path.join(dest_path, dest_folder)
    items, highest, highest_min = [], "0.0.0.0.0", None
    for app in apps:
        it = create_installs_item(os.path.join(mount, folder, app))
        if not it:
            continue
        it["path"] = os.path.join(install_dir, app)
        items.append(it)
        key = it.get("version_comparison_key") or "CFBundleShortVersionString"
        v = it.get(key) if isinstance(it.get(key), str) else "0.0.0.0.0"
        if version_cmp(v, highest) > 0:
            highest = v
        m = it.get("minosversion")
        if isinstance(m, str) and (highest_min is None or version_cmp(m, highest_min) > 0):
            highest_min = m
    if not items:
        return {}
    info: PlistDict = {"name": os.path.splitext(dest_folder)[0], "version": highest}
    if highest_min:
        info["minimum_os_version"] = highest_min
    info.update({"installs": items, "installer_type": "copy_from_dmg", "items_to_copy": [copy],
                 "uninstallable": True, "uninstall_method": "remove_copied_items"})
    return info


def create_pkginfo_from_dmg(dmgpath: str, o: dict, warn=lambda m: None) -> PlistDict:
    from .dmgcache import CACHE
    from .udif import DmgError

    # A package or an app's Info.plist is all makepkginfo reads; extract just those (more on demand).
    wanted = ["*.pkg", "*.mpkg", "*.app/Contents/Info.plist", "*.app/Resources/Info.plist"]
    if o.get("pkgname"):
        wanted.append(o["pkgname"])
    if o.get("item") and not o["item"].startswith("/"):
        # an explicit item is normally an app: its Info.plist is all that is read (the rest is fetched below if not)
        wanted += [o["item"].rstrip("/") + "/Contents/Info.plist", o["item"].rstrip("/") + "/Resources/Info.plist"]
    try:
        mount = CACHE.acquire(dmgpath, only=wanted)
    except DmgError as e:
        raise PkginfoError(f"Could not mount {dmgpath}: {e}")
    try:
        def ensure(sub):
            CACHE.ensure(mount, sub)

        info: PlistDict = {}
        if o.get("pkgname"):
            info = create_pkginfo_from_pkg(os.path.join(mount, o["pkgname"]), warn)
            info["package_path"] = o["pkgname"]
        elif not o.get("item"):
            for n in sorted(os.listdir(mount)):
                if has_valid_package_ext(n):
                    info = create_pkginfo_from_pkg(os.path.join(mount, n), warn)
                    break
        if not info:
            try:
                info = _drag_and_drop(mount, o, ensure)
            except PkginfoError:
                info = {}
        if info:
            info["installer_item_size"] = os.path.getsize(dmgpath) // 1024
            info["installer_item_hash"] = sha256_file(dmgpath)
        return info
    finally:
        CACHE.release(mount)
