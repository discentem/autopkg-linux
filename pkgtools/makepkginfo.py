"""`makepkginfo` for Linux: a stdlib-only implementation of the part of Munki's tool that autopkg uses.

Usage matches Munki 7's `makepkginfo` for the options below; any other option is rejected rather than silently
ignored. Output is a pkginfo plist on stdout, warnings on stderr (as Munki does).

    python3 -m pkgtools.makepkginfo [options] [installer item]

Not supported (rejected): bundle-style packages, `--installer-choices-xml`, `--installer-environment`,
`--installer-type stage_os_installer` (macOS installer apps).
"""
import argparse
import getpass
import os
import platform
import plistlib
import sys
from datetime import datetime, timezone
from typing import List, Optional

from . import pkginfo as pi

VERSION = "pkgtools-makepkginfo 1 (Munki-7-compatible subset, not Munki)"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise pi.PkginfoError(f"{message}")


def _both(*names):
    """Munki accepts both --foo-bar and --foo_bar spellings."""
    out = []
    for n in names:
        out += [n, n.replace("_", "-")] if "_" in n else [n]
    return list(dict.fromkeys(out))


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="makepkginfo", add_help=True,
                description="Creates a pkginfo file (or fragment thereof) from given input.")
    p.add_argument("installeritem", nargs="?")
    a = p.add_argument
    a("--name"); a("--displayname"); a("--description"); a("--pkgvers")
    a(*_both("--RestartAction"), dest="restart_action")
    a(*_both("--RestartActionForUninstall"), dest="restart_action_uninstall")
    a(*_both("--uninstall_method"), dest="uninstall_method")
    for s in ("installcheck", "uninstallcheck", "preinstall", "postinstall", "preuninstall", "postuninstall",
              "uninstall", "version"):
        a(*_both(f"--{s}_script"), dest=f"{s}_script")
    a("-i", "--itemname", "-a", "--appname", dest="item")
    a("-d", "--destinationpath", dest="destinationpath")
    a("--destinationitemname", "--destinationitem", dest="destitemname")
    a("-o", "--owner", "--user", dest="user")
    a("-g", "--group", dest="group")
    a("-m", "--mode", dest="mode")
    a("-p", "--pkgname", dest="pkgname")
    a("-U", "--uninstalleritem", "--uninstallerdmg", "--uninstallerpkg", "--uninstallpkg", dest="uninstalleritem")
    a(*_both("--installer-choices-xml", "--installer_choices_xml"), action="store_true", dest="installer_choices")
    a("-E", "--installer-environment", "--installer_environment", action="append", default=[], dest="installer_env")
    a(*_both("--unattended_install"), action="store_true", dest="unattended_install")
    a(*_both("--unattended_uninstall"), action="store_true", dest="unattended_uninstall")
    a(*_both("--force_install_after_date"), dest="force_install_after_date")
    a("-f", "--file", action="append", default=[], dest="files")
    a(*_both("--installer_type"), dest="installer_type")
    a("--nopkg", action="store_true")
    a("--autoremove", action="store_true")
    a("--OnDemand", action="store_true", dest="on_demand")
    a(*_both("--minimum_munki_version"), dest="minimum_munki_version")
    a(*_both("--minimum_os_version"), dest="minimum_os_version")
    a(*_both("--maximum_os_version"), dest="maximum_os_version")
    a("--arch", "--supported_architecture", "--supported-architecture", action="append", default=[],
      choices=["x86_64", "arm64"], dest="arch")
    a("-u", "--update-for", "--update_for", action="append", default=[], dest="update_for")
    a("-r", "--requires", action="append", default=[], dest="requires")
    a("-b", "--blocking-application", "--blocking_application", action="append", default=[], dest="blocking")
    a("-c", "--catalog", action="append", default=[], dest="catalog")
    a("--category"); a("--developer"); a("--notes")
    a("--icon", "--iconname", "--icon-name", "--icon_name", dest="icon_name")
    a(*_both("--download_on_low_data"), dest="download_on_low_data")
    a("--print-warnings", dest="print_warnings", action="store_true", default=True)
    a("--no-print-warnings", dest="print_warnings", action="store_false")
    a("-V", "--version", action="store_true", dest="show_version")
    return p


def _read_file_or_string(s: str) -> str:
    p = os.path.expanduser(s)
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            return f.read()
    return s


def _file_contents(path: str) -> str:
    p = os.path.expanduser(path)
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        raise pi.PkginfoError(f"Failed to read file {p}: {e}")


def _metadata() -> dict:
    return {
        "created_by": getpass.getuser() if os.environ.get("USER") or os.environ.get("LOGNAME") else "unknown",
        "creation_date": datetime.now(timezone.utc).replace(tzinfo=None),
        "munki_version": VERSION,
        "os_version": f"Linux {platform.release()}",
    }


def make_pkginfo(installeritem: Optional[str], o: argparse.Namespace, warn=lambda m: print(m, file=sys.stderr)) -> dict:
    if o.installer_choices or o.installer_env:
        raise pi.PkginfoError("--installer-choices-xml / --installer-environment are not supported on Linux")
    if o.installer_type == "stage_os_installer":
        raise pi.PkginfoError("--installer-type stage_os_installer is not supported on Linux")
    opts = {k: getattr(o, k) for k in ("item", "destinationpath", "destitemname", "user", "group", "mode", "pkgname")}
    pkginfo: dict = {}
    item = installeritem or ""
    if item:
        if not os.path.exists(item):
            raise pi.PkginfoError(f"File {item} does not exist")
        if pi.has_valid_disk_image_ext(item):
            pkginfo = pi.create_pkginfo_from_dmg(item, opts, warn)
            if not pkginfo:
                raise pi.PkginfoError(f"Could not find a supported installer item in {item}")
        elif pi.has_valid_package_ext(item):
            if o.installer_type and o.print_warnings:
                warn(f"WARNING: installer_type requested is {o.installer_type}. Provided installer item appears to be an Apple pkg.")
            pkginfo = pi.create_pkginfo_from_pkg(item, warn)
            if not pkginfo:
                raise pi.PkginfoError(f"{item} doesn't appear to be a valid installer item.")
        else:
            raise pi.PkginfoError(f"{item} is not a supported installer item!")
        pkginfo["installer_item_location"] = os.path.basename(item)

        if o.uninstalleritem:
            un = o.uninstalleritem
            pkginfo["uninstallable"] = True
            pkginfo["uninstall_method"] = "uninstall_package"
            if pi.version_cmp(pkginfo.get("minimum_munki_version", "0"), "6.2") > 0:
                pkginfo["minimum_munki_version"] = "6.2"
            if not os.path.exists(un):
                raise pi.PkginfoError(f"No uninstaller item at {un}")
            pkginfo["uninstaller_item_location"] = os.path.basename(un)
            pkginfo["uninstaller_item_hash"] = pi.sha256_file(un)
            pkginfo["uninstaller_item_size"] = os.path.getsize(un) // 1024
        if "uninstall_method" not in pkginfo and pkginfo.get("receipts"):
            pkginfo["uninstallable"] = True
            pkginfo["uninstall_method"] = "removepackages"
    elif o.nopkg:
        pkginfo["installer_type"] = "nopkg"

    # Munki's default catalog is "testing" whether or not there is an installer item (checked against Munki 7.4.2)
    pkginfo["catalogs"] = o.catalog or ["testing"]
    if o.description:
        pkginfo["description"] = _read_file_or_string(o.description)
    if o.displayname:
        pkginfo["display_name"] = o.displayname
    if o.name:
        pkginfo["name"] = o.name
    if o.pkgvers:
        pkginfo["version"] = o.pkgvers
    if o.category:
        pkginfo["category"] = o.category
    if o.developer:
        pkginfo["developer"] = o.developer
    if o.icon_name:
        pkginfo["icon_name"] = o.icon_name

    installs = []
    for f in o.files:
        if f != "/" and f.endswith("/"):
            f = f[:-1]
        if os.path.exists(f):
            installs.append(pi.create_installs_item(f))
        else:
            warn(f"Item {f} doesn't exist. Skipping.")
    if installs:
        pkginfo["installs"] = installs

    # minimum OS from the apps in the installs list (and any existing minimum_os_version)
    if pkginfo.get("installer_type") != "stage_os_installer" and installs:
        mins = [i["minosversion"] for i in installs if isinstance(i.get("minosversion"), str)]
        if isinstance(pkginfo.get("minimum_os_version"), str):
            mins.append(pkginfo["minimum_os_version"])
        top = pi.max_version(mins)
        if top is not None:
            pkginfo["minimum_os_version"] = top

    for key in ("installcheck", "uninstallcheck", "postinstall", "preinstall", "postuninstall", "preuninstall", "version"):
        v = getattr(o, f"{key}_script")
        if v:
            pkginfo[f"{key}_script"] = _file_contents(v)
    if o.uninstall_script:
        pkginfo["uninstall_script"] = _file_contents(o.uninstall_script)
        pkginfo["uninstall_method"] = "uninstall_script"
        pkginfo["uninstallable"] = True

    if item or o.nopkg:
        pkginfo["_metadata"] = _metadata()
        pkginfo["autoremove"] = bool(o.autoremove)
    if o.minimum_munki_version:
        pkginfo["minimum_munki_version"] = o.minimum_munki_version
    if o.on_demand:
        pkginfo["OnDemand"] = True
    if o.unattended_install:
        pkginfo["unattended_install"] = True
    if o.unattended_uninstall:
        pkginfo["unattended_uninstall"] = True
    if o.minimum_os_version:
        pkginfo["minimum_os_version"] = o.minimum_os_version
    if o.maximum_os_version:
        pkginfo["maximum_os_version"] = o.maximum_os_version
    if o.arch:
        pkginfo["supported_architectures"] = o.arch
    if o.force_install_after_date:
        try:
            pkginfo["force_install_after_date"] = datetime.fromisoformat(
                o.force_install_after_date.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            raise pi.PkginfoError("Can't parse 'force_install_after_date' into a date!")
    if o.restart_action:
        pkginfo["RestartAction"] = o.restart_action
    if o.restart_action_uninstall:
        pkginfo["RestartActionForUninstall"] = o.restart_action_uninstall
    if o.download_on_low_data:
        pkginfo["download_on_low_data"] = o.download_on_low_data
    if o.update_for:
        pkginfo["update_for"] = o.update_for
    if o.requires:
        pkginfo["requires"] = o.requires
    if o.blocking:
        pkginfo["blocking_applications"] = o.blocking
    if o.uninstall_method:
        pkginfo["uninstall_method"] = o.uninstall_method
        pkginfo["uninstallable"] = True
    if o.notes:
        pkginfo["notes"] = _read_file_or_string(o.notes)
    return pkginfo


def _warn_if_no_installs_criteria(pkginfo: dict, warn):
    if (pkginfo.get("OnDemand") is True or pkginfo.get("installcheck_script") or pkginfo.get("version_script")
            or pkginfo.get("installs") or pkginfo.get("receipts")):
        return
    warn(f"\nWARNING: pkginfo for {pkginfo.get('name', 'UNKNOWN')} contains no installation check info!\n"
         "    No useful receipts were detected, and no 'installs' items were provided.\n"
         "    If you do not add an 'installs' item, a version_script, or an installcheck_script,\n"
         "    Munki will have no way to determine the item's installation state.\n"
         "    This can result in repeated installation attempts or failure to\n"
         "    attempt installation at all.\n")


def run(argv: List[str], stdout=None, stderr=None) -> int:
    """Run like the command line tool; returns the exit status. Used in-process by the autopkg processors."""
    out = stdout or sys.stdout.buffer
    err = stderr or sys.stderr

    def warn(m):
        print(m, file=err)

    try:
        o = build_parser().parse_args(argv)
        if o.show_version:
            out.write((VERSION + "\n").encode())
            return 0
        info = make_pkginfo(o.installeritem, o, warn if o.print_warnings else (lambda m: None))
        if o.print_warnings:
            _warn_if_no_installs_criteria(info, warn)
        out.write(plistlib.dumps(info, fmt=plistlib.FMT_XML))
        return 0
    except pi.PkginfoError as e:
        print(f"ERROR: {e}", file=err)
        return 1
    except Exception as e:  # noqa: BLE001 - report like the real tool instead of a traceback
        print(f"ERROR: {type(e).__name__}: {e}", file=err)
        return 1


def main():
    if os.environ.get("AUTOPKG_MAKEPKGINFO", "").strip().lower() == "pkgtools":
        print("makepkginfo: using the pkgtools Python implementation (AUTOPKG_MAKEPKGINFO=pkgtools), not Munki's tool",
              file=sys.stderr)
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()


# ---- how autopkg's Munki processors choose between Munki's makepkginfo and this one ----
_BOOT = ("import sys; sys.path[:0] = [{root!r}]; "
         "from pkgtools.makepkginfo import main; main()")


def command(args):
    """The command line to run for `args`, as autopkg's Munki processors build it ([<munki's makepkginfo>, ...]).

    Which implementation runs is an explicit choice, never a silent substitution:

    * AUTOPKG_MAKEPKGINFO unset (or "munki"): `args` unchanged, so Munki's own tool runs, and a missing tool is an
      ordinary "no such file" error.
    * AUTOPKG_MAKEPKGINFO=pkgtools: this module's implementation, run with the current Python (it says so on stderr).
    * anything else: OSError(EINVAL).

    The processors pass the result to subprocess.Popen themselves, so tests that mock Popen keep working."""
    import errno

    choice = os.environ.get("AUTOPKG_MAKEPKGINFO", "").strip().lower()
    if choice in ("", "munki"):
        return list(args)
    if choice != "pkgtools":
        raise OSError(errno.EINVAL, f"AUTOPKG_MAKEPKGINFO must be 'munki' or 'pkgtools', not {choice!r}")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, "-c", _BOOT.format(root=root)] + list(args[1:])
