"""Build flat component packages (what `pkgbuild --root ...` does) without macOS. Stdlib only.

Produces an *unsigned* flat package: xar { Bom, Payload (gzip'd odc cpio), PackageInfo, [Scripts] }.
Ownership is applied virtually (the archive records it; nothing is chowned), so no root is needed.
Not verified on a real Mac installer; see README for what has and has not been checked.
"""
import gzip
import os
import plistlib
import re
import stat
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from . import bom as _bom
from .xarwrite import Node, write_xar

# macOS well-known account names (the build machine is not macOS, so pwd/grp would be wrong)
MAC_USERS = {"root": 0, "daemon": 1, "nobody": 4294967294, "_www": 70, "_mysql": 74}
MAC_GROUPS = {"wheel": 0, "daemon": 1, "admin": 80, "staff": 20, "everyone": 12, "_www": 70, "nobody": 4294967294, "nogroup": 4294967294}

RE_PKGNAME = re.compile(r"^[a-z0-9][a-z0-9 ._\-]*$", re.I)
RE_ID = re.compile(r"^[a-z0-9]([a-z0-9 \-]*[a-z0-9])?$", re.I)
RE_VERSION = re.compile(r"^[a-z0-9_ ]*[0-9][a-z0-9_ -]*$", re.I)
BUNDLE_EXT = {".app", ".framework", ".plugin", ".bundle", ".kext", ".mdimporter", ".qlgenerator", ".saver", ".prefpane",
              ".component", ".vst", ".vst3", ".xpc", ".appex", ".systemextension", ".dext", ".colorpicker", ".service"}
GENERATOR = "autopkg-linux linuxpkgtools"


class PkgBuildError(Exception):
    pass


@dataclass
class Chown:
    path: str
    uid: int
    gid: int
    mode: Optional[int] = None


def _ident(value, table, kind):
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        v = int(value)
        if v < 0:
            raise PkgBuildError(f"invalid {kind} id {value}")
        return v
    if value in table:
        return table[value]
    raise PkgBuildError(f"unknown {kind} {value!r}: only macOS well-known names or numeric ids are accepted when building off-macOS")


def parse_chown(entries: Iterable[dict]) -> List[Chown]:
    out = []
    for e in entries or []:
        path = e["path"].strip("/")
        parts = path.split("/")
        if not path or any(p in (".", "..", "") for p in parts):
            raise PkgBuildError(f"bad chown path {e['path']!r}")
        out.append(Chown(path, _ident(e["user"], MAC_USERS, "user"), _ident(e["group"], MAC_GROUPS, "group"),
                         int(e["mode"], 8) if "mode" in e else None))
    return out


class Ownership:
    """Replays the autopkgserver chown semantics virtually: ids apply to the path and everything below it; a mode
    applies to everything below a directory (and to the path itself if it is a file)."""

    def __init__(self, chowns: List[Chown], default=(0, 0)):
        self.chowns, self.default, self.unset = chowns, default, 0

    def resolve(self, rel: str, is_dir: bool, mode: int) -> Tuple[int, int, int]:
        uid, gid = self.default
        covered = False
        for c in self.chowns:                        # later entries win, like sequential chowns
            if rel == c.path or rel.startswith(c.path + "/"):
                uid, gid, covered = c.uid, c.gid, True
                if c.mode is not None and (rel != c.path or not is_dir):
                    mode = (mode & ~0o7777) | c.mode
        if not covered:
            self.unset += 1
        return uid, gid, mode


# pkgbuild's default exclusions (pkgbuild(1) --filter), matched against "/<relative path>"
DEFAULT_FILTERS = [r"/CVS$", r"/\.svn$", r"/\.cvsignore$", r"/\.cvspass$", r"/(\.)?\#.*$", r"/\.DS_Store$"]


def _walk(root: str, filters=None):
    """Yield (rel, abs, lstat) for every path under root, parents first, sorted, symlinks not followed.
    Paths matching a filter are skipped together with everything below them."""
    flt = [re.compile(f) for f in (DEFAULT_FILTERS if filters is None else filters)]

    def rec(base, rel):
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            r = f"{rel}/{name}" if rel else name
            if any(f.search("/" + r) for f in flt):
                continue
            st = os.lstat(p)
            yield r, p, st
            if stat.S_ISDIR(st.st_mode):
                yield from rec(p, r)
    yield from rec(root, "")


def _odc_header(ino, mode, uid, gid, nlink, mtime, namesize, filesize):
    return b"070707" + b"%06o%06o%06o%06o%06o%06o%06o%011o%06o%011o" % (
        0, ino & 0o777777, mode & 0o777777, uid & 0o777777, gid & 0o777777, nlink, 0, mtime & 0o77777777777, namesize, filesize)


class _CpioGz:
    """Write an odc cpio archive straight into a gzip file."""

    def __init__(self, path):
        self.f = gzip.GzipFile(path, "wb", compresslevel=6, mtime=0)
        self.ino = 0

    def add(self, name, mode, uid, gid, mtime, nlink, abs_path=None, data=b""):
        self.ino += 1
        nb = name.encode() + b"\0"
        if len(nb) > 0o777777:
            raise PkgBuildError("path too long for cpio")
        size = os.path.getsize(abs_path) if abs_path else len(data)
        if size >= 8 ** 11:
            raise PkgBuildError(f"{name}: file too large for the odc cpio format (>8 GiB)")
        self.f.write(_odc_header(self.ino, mode, uid, gid, nlink, mtime, len(nb), size) + nb)
        if abs_path:
            with open(abs_path, "rb") as src:
                while True:
                    b = src.read(1 << 20)
                    if not b:
                        break
                    self.f.write(b)
        else:
            self.f.write(data)

    def close(self):
        nb = b"TRAILER!!!\0"
        self.f.write(_odc_header(0, 0, 0, 0, 1, 0, len(nb), 0) + nb)
        self.f.close()


def _bundle_info(root: str) -> List[dict]:
    """Top-level bundles (not nested in another bundle), like `pkgbuild --analyze`."""
    found = []

    def rec(base, rel):
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            if os.path.islink(p) or not os.path.isdir(p):
                continue
            r = f"{rel}/{name}" if rel else name
            ext = os.path.splitext(name)[1].lower()
            if ext in BUNDLE_EXT:
                for cand in ("Contents/Info.plist", "Resources/Info.plist", "Versions/Current/Resources/Info.plist", "Info.plist"):
                    ip = os.path.join(p, cand)
                    if os.path.isfile(ip):
                        try:
                            with open(ip, "rb") as f:
                                pl = plistlib.load(f)
                        except Exception:
                            break
                        bid = pl.get("CFBundleIdentifier")
                        if bid:
                            found.append({"path": "./" + r, "id": bid, "short": pl.get("CFBundleShortVersionString"),
                                          "version": pl.get("CFBundleVersion"), "min_os": pl.get("LSMinimumSystemVersion")})
                        break
                continue   # never descend into bundles
            rec(p, r)
    rec(root, "")
    return found


def _package_info(identifier, version, install_location, n_files, kbytes, bundles, scripts_present, info_attrs,
                  info_children, relocatable=False, strict=True, version_checked=True, overwrite="upgrade") -> bytes:
    attrs = {"overwrite-permissions": "true", "relocatable": "true" if relocatable else "false", "identifier": identifier,
             "postinstall-action": "none", "version": version, "format-version": "2", "generator-version": GENERATOR,
             "install-location": install_location, "auth": "root"}
    attrs.update({k: v for k, v in info_attrs.items() if k not in ("identifier", "version", "install-location")})
    mins = [b["min_os"] for b in bundles if b.get("min_os")]
    if mins and "minimumSystemVersion" not in attrs:
        attrs["minimumSystemVersion"] = max(mins, key=lambda v: [int(x) if x.isdigit() else 0 for x in re.split(r"[.]", v)])
    root = ET.Element("pkg-info", attrs)
    ET.SubElement(root, "payload", {"numberOfFiles": str(n_files), "installKBytes": str(kbytes)})
    for b in bundles:
        a = {"path": b["path"], "id": b["id"]}
        if b.get("short"):
            a["CFBundleShortVersionString"] = str(b["short"])
        if b.get("version"):
            a["CFBundleVersion"] = str(b["version"])
        ET.SubElement(root, "bundle", a)

    def group(tag, enabled):
        el = ET.SubElement(root, tag)
        if enabled:
            for b in bundles:
                ET.SubElement(el, "bundle", {"id": b["id"]})
    group("bundle-version", version_checked and bundles)
    group("upgrade-bundle", overwrite == "upgrade" and bundles)
    ET.SubElement(root, "update-bundle")
    ET.SubElement(root, "atomic-update-bundle")
    group("strict-identifier", strict and bundles)
    ET.SubElement(root, "relocate")
    if scripts_present:
        sc = ET.SubElement(root, "scripts")
        for s in ("preinstall", "postinstall"):
            if s in scripts_present:
                ET.SubElement(sc, s, {"file": "./" + s})
    for el in info_children:             # extra elements from --info (e.g. <payload/> overrides are ignored)
        if el.tag not in ("payload", "scripts", "bundle", "bundle-version", "upgrade-bundle", "update-bundle",
                          "atomic-update-bundle", "strict-identifier", "relocate"):
            root.append(el)
    ET.indent(root, space="    ")
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"


def build_component_pkg(root: str, out_pkg: str, identifier: str, version: str, *, install_location: str = "/",
                        scripts: Optional[str] = None, info_file: Optional[str] = None, chown: Iterable[dict] = (),
                        root_owner=(0, 80), root_mode=0o41775, relocatable: bool = False,
                        filters=None, min_os_version: Optional[str] = None) -> dict:
    """Build `out_pkg` from directory `root`. Returns a small summary dict."""
    if len(identifier) > 80 or len(identifier.split(".")) < 2 or not all(RE_ID.search(c) for c in identifier.split(".")):
        raise PkgBuildError(f"invalid package id {identifier!r}")
    if len(version) > 40 or not all(RE_VERSION.search(c) for c in version.split(".")):
        raise PkgBuildError(f"invalid version {version!r}")
    if not os.path.isdir(root) or os.path.islink(root):
        raise PkgBuildError(f"pkgroot is not a directory: {root}")
    own = Ownership(parse_chown(chown))
    for c in own.chowns:
        if not os.path.lexists(os.path.join(root, c.path)):
            raise PkgBuildError(f"chown path {c.path} does not exist")

    info_attrs, info_children = {}, []
    if info_file:
        try:
            ir = ET.parse(info_file).getroot()
        except (OSError, ET.ParseError) as e:
            raise PkgBuildError(f"can't read info file: {e}")
        if ir.tag != "pkg-info":
            raise PkgBuildError("info file root element must be <pkg-info>")
        info_attrs, info_children = dict(ir.attrib), list(ir)

    script_files = set()
    if scripts:
        if not os.path.isdir(scripts):
            raise PkgBuildError(f"can't find scripts directory: {scripts}")
        for s in ("preinstall", "postinstall"):
            p = os.path.join(scripts, s)
            if os.path.exists(p):
                if not os.access(p, os.X_OK):
                    raise PkgBuildError(f"{s} script found in {scripts} but it is not executable")
                script_files.add(s)

    with tempfile.TemporaryDirectory(prefix="pkgbuild-") as tmp:
        payload_path = os.path.join(tmp, "Payload")
        cpio = _CpioGz(payload_path)
        entries: List[_bom.BomEntry] = []
        now = int(time.time())
        cpio.add(".", root_mode, root_owner[0], root_owner[1], now, 2, data=b"")
        entries.append(_bom.BomEntry(".", _bom.TYPE_DIR, root_mode, root_owner[0], root_owner[1], now, 32 * (len(os.listdir(root)) + 2), 0))
        total = 0
        n = 1
        for rel, ap, st in _walk(root, filters):
            isdir, islnk = stat.S_ISDIR(st.st_mode), stat.S_ISLNK(st.st_mode)
            ftype = stat.S_IFDIR if isdir else stat.S_IFLNK if islnk else stat.S_IFREG
            if not (isdir or islnk or stat.S_ISREG(st.st_mode)):
                raise PkgBuildError(f"unsupported file type: {rel}")
            mode = ftype | ((0o755 if islnk else st.st_mode) & 0o7777)   # macOS symlinks are 0755, Linux reports 0777
            uid, gid, mode = own.resolve(rel, isdir, mode)
            name, mtime = "./" + rel, int(st.st_mtime)
            if isdir:
                cpio.add(name, mode, uid, gid, mtime, 2, data=b"")
                entries.append(_bom.BomEntry(name, _bom.TYPE_DIR, mode, uid, gid, mtime, 32 * (len(os.listdir(ap)) + 2), 0))
            elif islnk:
                target = os.readlink(ap).encode()
                cpio.add(name, mode, uid, gid, mtime, 1, data=target)
                entries.append(_bom.BomEntry(name, _bom.TYPE_LINK, mode, uid, gid, mtime, len(target), _bom.cksum(target), target.decode()))
            else:
                cpio.add(name, mode, uid, gid, mtime, 1, abs_path=ap)
                reg = _bom.CKSUM_INIT
                with open(ap, "rb") as f:
                    while True:
                        b = f.read(1 << 20)
                        if not b:
                            break
                        reg = _bom.cksum_update(reg, b)
                entries.append(_bom.BomEntry(name, _bom.TYPE_FILE, mode, uid, gid, mtime, st.st_size, _bom.cksum_finish(reg, st.st_size)))
                total += st.st_size
            n += 1
        cpio.close()
        bom_data = _bom.build_bom(entries, arch_sizes=(total, 0, 0))

        nodes = [Node("Bom", "file", data=bom_data), Node("Payload", "file", path=payload_path)]
        if scripts:
            sp = os.path.join(tmp, "Scripts")
            sc = _CpioGz(sp)
            sc.add(".", 0o40755, 0, 0, now, 2, data=b"")
            for name in sorted(os.listdir(scripts)):
                p = os.path.join(scripts, name)
                if os.path.isfile(p) and not os.path.islink(p):
                    st = os.stat(p)
                    sc.add("./" + name, stat.S_IFREG | (st.st_mode & 0o7777), 0, 0, int(st.st_mtime), 1, abs_path=p)
            sc.close()
            nodes.append(Node("Scripts", "file", path=sp))
        pinfo = _package_info(identifier, version, install_location, n, (total + 1023) // 1024, _bundle_info(root),
                              script_files, {**info_attrs, **({"minimumSystemVersion": min_os_version} if min_os_version else {})}, info_children, relocatable=relocatable)
        nodes.append(Node("PackageInfo", "file", data=pinfo))
        tmp_out = out_pkg + ".part"
        write_xar(tmp_out, nodes)
        os.replace(tmp_out, out_pkg)
    return {"files": n, "install_kbytes": (total + 1023) // 1024, "paths_without_chown": own.unset, "pkg": out_pkg}


def parse_pkgbuild_args(args: List[str]) -> dict:
    """The subset of pkgbuild options we can honour. Anything else is an error rather than silently ignored."""
    out = {"filters": None, "install_location": None, "min_os": None}
    i, args = 0, list(args or [])
    while i < len(args):
        a = args[i]
        if a == "--filter" and i + 1 < len(args):
            out["filters"] = (out["filters"] if out["filters"] is not None else list(DEFAULT_FILTERS)) + [args[i + 1]]
            i += 2
        elif a == "--install-location" and i + 1 < len(args):
            out["install_location"] = args[i + 1]; i += 2
        elif a == "--min-os-version" and i + 1 < len(args):
            out["min_os"] = args[i + 1]; i += 2
        elif a == "--compression" and i + 1 < len(args) and args[i + 1] in ("default", "latest", "legacy"):
            i += 2   # payload is always gzip here, which every Installer reads
        else:
            raise PkgBuildError(f"pkgbuild argument {a!r} is not supported when building off-macOS")
    return out


def build_from_request(request: dict) -> str:
    """Do what autopkgserver does for a packaging request, without root or pkgbuild. Returns the pkg path."""
    for key in ("pkgroot", "pkgdir", "pkgname", "id", "version", "pkgtype"):
        if key not in request:
            raise PkgBuildError(f"request key {key} missing")
    if request["pkgtype"] != "flat":
        raise PkgBuildError(f"unsupported pkgtype {request['pkgtype']}")
    name = request["pkgname"]
    if len(name) > 80 or not RE_PKGNAME.search(name) or name.lower().endswith(".pkg"):
        raise PkgBuildError("invalid package name")
    if not os.path.isdir(request["pkgdir"]):
        raise PkgBuildError(f"pkgdir is not a directory: {request['pkgdir']}")
    opts = parse_pkgbuild_args(request.get("pkgbuild_args"))
    out = os.path.join(request["pkgdir"], name + ".pkg")
    tmp = os.path.join(request["pkgdir"], f"autopkgtmp-{os.urandom(8).hex()}-{name}.pkg")
    try:
        build_component_pkg(request["pkgroot"], tmp, request["id"], request["version"],
                            install_location=opts["install_location"] or "/",
                            scripts=request.get("scripts") or None, info_file=request.get("infofile") or None,
                            chown=request.get("chown") or [], filters=opts["filters"], min_os_version=opts["min_os"])
        if os.path.lexists(out):
            if os.path.isdir(out) and not os.path.islink(out):
                import shutil
                shutil.rmtree(out)
            else:
                os.unlink(out)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return out


def flatten_dir(src_dir: str, dest_pkg: str) -> None:
    """`pkgutil --flatten`: archive an expanded package directory as a flat package (xar), members stored as-is.

    A directory named Payload or Scripts means the package was expanded with --expand-full; flattening that
    needs the payload re-archived and its BOM regenerated, which this does not do (use build_component_pkg).
    """
    if not os.path.isdir(src_dir):
        raise PkgBuildError(f"not a directory: {src_dir}")
    for d, dirs, _files in os.walk(src_dir):
        for name in dirs:
            if name in ("Payload", "Scripts") and os.path.isfile(os.path.join(d, "PackageInfo")):
                raise PkgBuildError(f"{os.path.join(d, name)} is a directory (a --expand-full layout); only --expand layouts can be flattened")
    from .xarwrite import tree_from_directory
    nodes = tree_from_directory(src_dir)
    tmp = dest_pkg + ".part"
    write_xar(tmp, nodes)
    os.replace(tmp, dest_pkg)
