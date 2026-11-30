"""Signature verification on Linux: a thin wrapper over `rcodesign verify-strict`.

All cryptography and file-integrity logic lives in the Rust fork (rcodesign-fork/);
this module only runs it, parses its JSON report, and fails closed on anything odd.
Handles flat .pkg installers, .app/.framework bundles and plain Mach-O files.
"""
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class VerifyResult:
    valid: bool
    kind: str = ""
    identifier: str = ""
    team_id: Optional[str] = None
    chain: List[str] = field(default_factory=list)  # leaf first, like `pkgutil --check-signature`
    findings: List[str] = field(default_factory=list)
    reason: str = ""


def find_rcodesign() -> Optional[str]:
    return os.environ.get("AUTOPKG_RCODESIGN") or shutil.which("rcodesign")


def strict_verify(path: str, requirement: Optional[str] = None, rcodesign: Optional[str] = None,
                  at: Optional[str] = None) -> VerifyResult:
    rc = rcodesign or find_rcodesign()
    if not rc or not os.path.exists(rc):
        return VerifyResult(False, reason="rcodesign (verify-strict fork) not found; set AUTOPKG_RCODESIGN")
    try:
        probe = subprocess.run([rc, "verify-strict", "--help"], capture_output=True, text=True)
    except OSError as e:
        return VerifyResult(False, reason=f"cannot run rcodesign: {e}")
    if probe.returncode != 0:
        return VerifyResult(False, reason="this rcodesign has no 'verify-strict'; build the fork")
    args = [rc, "verify-strict", path, "--json"]
    if requirement:
        args += ["-R", requirement]
    if at:
        args += ["--at", at]
    # rcodesign reads RCODESIGN_* env vars as configuration; keep verification hermetic.
    env = {k: v for k, v in os.environ.items() if not k.startswith("RCODESIGN_")}
    p = subprocess.run(args, capture_output=True, text=True, env=env)
    try:
        report = json.loads(p.stdout)
    except ValueError:
        return VerifyResult(False, reason=f"unparseable verify-strict output: {(p.stderr or p.stdout)[:300]}")
    ident = report.get("identity") or {}
    findings = [f"{f['severity']}: {f['path']}: {f['message']}" for f in report.get("findings", [])]
    # exit status AND report must both say yes
    ok = p.returncode == 0 and report.get("ok") is True and bool(ident)
    if requirement and report.get("requirement_satisfied") is not True:
        ok = False
    reason = "" if ok else (next((f for f in findings if f.startswith("error")), "") or "verification failed")
    return VerifyResult(ok, report.get("kind", ""), ident.get("identifier", ""), ident.get("team_id"),
                        ident.get("chain", []), findings, reason)
