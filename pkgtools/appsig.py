"""Verify a signed .app / Mach-O on Linux using the `rcodesign verify-bundle` fork.

Stock rcodesign has no strict bundle verification; this needs the fork in
`rcodesign-fork/` (binary exposed through AUTOPKG_RCODESIGN or PATH). If the
binary lacks the `verify-bundle` subcommand we fail closed.
"""
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class AppSignatureResult:
    valid: bool
    identifier: str = ""
    team_id: Optional[str] = None
    chain: List[str] = field(default_factory=list)
    findings: List[str] = field(default_factory=list)
    reason: str = ""


def _binary() -> Optional[str]:
    return os.environ.get("AUTOPKG_RCODESIGN") or shutil.which("rcodesign")


def check_app_signature(path: str, requirement: Optional[str] = None,
                        rcodesign: Optional[str] = None) -> AppSignatureResult:
    rc = rcodesign or _binary()
    if not rc or not os.path.exists(rc):
        return AppSignatureResult(False, reason="rcodesign (verify-bundle fork) not found; set AUTOPKG_RCODESIGN")
    probe = subprocess.run([rc, "verify-bundle", "--help"], capture_output=True, text=True)
    if probe.returncode != 0:
        return AppSignatureResult(False, reason="this rcodesign has no 'verify-bundle'; build the fork")
    args = [rc, "verify-bundle", path, "--json"]
    if requirement:
        args += ["-R", requirement]
    p = subprocess.run(args, capture_output=True, text=True)
    try:
        report = json.loads(p.stdout)
    except ValueError:
        return AppSignatureResult(False, reason=f"unparseable verify-bundle output: {(p.stderr or p.stdout)[:300]}")
    ident = report.get("identity") or {}
    findings = [f"{f['severity']}: {f['path']}: {f['message']}" for f in report.get("findings", [])]
    # exit status AND report must agree; either one saying no is a no
    ok = p.returncode == 0 and report.get("ok") is True
    if requirement and report.get("requirement_satisfied") is not True:
        ok = False
    reason = "" if ok else (next((f for f in findings if f.startswith("error")), "") or "verification failed")
    return AppSignatureResult(ok, ident.get("identifier", ""), ident.get("team_id"),
                              ident.get("chain", []), findings, reason)
