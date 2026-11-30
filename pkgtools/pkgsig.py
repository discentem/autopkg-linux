"""Verify the signature of a flat installer package without macOS.

Replaces `pkgutil --check-signature` for Developer ID / Mac installer pkgs.

Trust model (fail-closed, any problem => not valid):
  1. The TOC checksum is recomputed by us over the compressed TOC and compared
     with the checksum stored in the xar heap.
  2. The CMS signature over that checksum is verified by OpenSSL against a
     *pinned* Apple Root CA (SHA-256 fingerprint hard-coded below), with the
     leaf required to chain to it. Wrong root, tampering and expiry all fail.
  3. rcodesign (apple-codesign) independently parses the package: it must
     agree that the TOC checksum and CMS signature verify, and it supplies the
     Apple certificate profile of the leaf (must be an Installer certificate)
     and the trusted timestamp, if any.
  4. Optionally every file in the archive is read and its checksums verified,
     so a swapped payload is caught even though the signature only covers the TOC.

Known gaps vs pkgutil: no revocation (OCSP/CRL) check; the legacy RSA
signature is not checked (Apple's pre-hash form is not verifiable by
rcodesign; modern pkgs also carry the CMS signature, which we require);
timestamp-to-signature binding is trusted to rcodesign.
"""
import hashlib
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

from .xar import XarArchive, XarError

# SHA-256 of the DER of "Apple Root CA" (valid 2006-2035). Verify yourself:
#   curl -O https://www.apple.com/appleca/AppleIncRootCertificate.cer
#   openssl x509 -inform DER -in AppleIncRootCertificate.cer -noout -fingerprint -sha256
APPLE_ROOT_CA_SHA256 = "B0B1730ECBC7FF45 05142C49F1295E6E DA6BCAED7E2C68C5 BE91B5A11001F024".replace(" ", "")
_ROOT_PEM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "AppleRootCA.pem")


class PkgSignatureError(Exception):
    pass


@dataclass
class PkgSignatureResult:
    valid: bool
    authority_names: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    reason: str = ""


def _run(args, **kw):
    return subprocess.run(args, capture_output=True, **kw)


def _pem_der_sha256(pem_path: str) -> str:
    out = _run(["openssl", "x509", "-in", pem_path, "-outform", "DER"])
    if out.returncode != 0:
        raise PkgSignatureError("cannot read pinned root certificate")
    return hashlib.sha256(out.stdout).hexdigest().upper()


def find_rcodesign() -> Optional[str]:
    return os.environ.get("AUTOPKG_RCODESIGN") or shutil.which("rcodesign")


def _subject_cn(pem_path: str) -> str:
    o = _run(["openssl", "x509", "-in", pem_path, "-noout", "-subject", "-nameopt", "multiline,utf8"], text=True)
    m = re.search(r"^\s*commonName\s*=\s*(.*)$", o.stdout, re.M)
    if o.returncode != 0 or not m:
        raise PkgSignatureError("certificate has no common name")
    return m.group(1).strip()


def _hashes(pem_path: str):
    o = _run(["openssl", "x509", "-in", pem_path, "-noout", "-subject_hash", "-issuer_hash"], text=True)
    lines = o.stdout.split()
    if o.returncode != 0 or len(lines) != 2:
        raise PkgSignatureError("cannot hash certificate names")
    return lines[0], lines[1]


def _split_pems(pem_text: str) -> List[str]:
    return re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----\n?", pem_text, re.S)


def check_pkg_signature(pkg_path: str, rcodesign: Optional[str] = None,
                        root_pem: str = _ROOT_PEM, verify_contents: bool = True) -> PkgSignatureResult:
    """Return a result; never raises for an invalid signature (valid=False + reason)."""
    try:
        return _check(pkg_path, rcodesign, root_pem, verify_contents)
    except (PkgSignatureError, XarError, OSError, ET.ParseError, struct.error, ValueError) as e:
        return PkgSignatureResult(False, reason=str(e))


def _check(pkg_path, rcodesign, root_pem, verify_contents) -> PkgSignatureResult:
    notes: List[str] = []
    if not shutil.which("openssl"):
        raise PkgSignatureError("the 'openssl' command is required")
    rcodesign = rcodesign or find_rcodesign()
    if not rcodesign or not os.path.exists(rcodesign):
        raise PkgSignatureError("rcodesign not found (install apple-codesign or set AUTOPKG_RCODESIGN)")
    if root_pem == _ROOT_PEM and _pem_der_sha256(root_pem) != APPLE_ROOT_CA_SHA256:
        raise PkgSignatureError("bundled Apple Root CA does not match pinned fingerprint")

    with XarArchive(pkg_path) as x:
        toc = x.toc_element
        ck = toc.find("checksum")
        xs = toc.find("x-signature")
        if ck is None:
            raise PkgSignatureError("package has no TOC checksum")
        if xs is None or xs.get("style") != "CMS":
            raise PkgSignatureError("package is not signed (no CMS signature)")
        algo = (ck.get("style") or "").lower()
        if algo not in ("sha1", "sha256", "sha512"):
            raise PkgSignatureError(f"unsupported TOC checksum algorithm {algo!r}")
        c_off, c_size = int(ck.findtext("offset")), int(ck.findtext("size"))
        s_off, s_size = int(xs.findtext("offset")), int(xs.findtext("size"))
        if s_size <= 0 or s_size > 1 << 20 or c_size != hashlib.new(algo).digest_size:
            raise PkgSignatureError("implausible signature/checksum sizes")
        with open(pkg_path, "rb") as fh:
            fh.seek(x.heap_start + c_off)
            stored = fh.read(c_size)
            fh.seek(x.heap_start + s_off)
            cms = fh.read(s_size)
        if len(stored) != c_size or len(cms) != s_size:
            raise PkgSignatureError("truncated signature data")
        actual = hashlib.new(algo, x.toc_compressed).digest()
        if actual != stored:
            raise PkgSignatureError("TOC checksum does not match: archive table of contents was modified")

        with tempfile.TemporaryDirectory(prefix="pkgsig-") as td:
            def w(name, data):
                p = os.path.join(td, name)
                with open(p, "wb") as f:
                    f.write(data)
                return p
            cms_p, content_p = w("sig.der", cms), w("content.bin", stored)
            rc = _run([rcodesign, "print-signature-info", pkg_path], text=True)
            if rc.returncode != 0:
                raise PkgSignatureError(f"rcodesign failed: {rc.stderr.strip()[:200]}")
            import yaml  # pyyaml, already an AutoPkg dependency
            info = yaml.safe_load(rc.stdout)
            toc_ent = None
            for item in info or []:
                ent = (item or {}).get("entity", {})
                if "xar_table_of_contents" in ent:
                    toc_ent = ent["xar_table_of_contents"]
            if not toc_ent:
                raise PkgSignatureError("rcodesign did not report a xar signature")
            if toc_ent.get("checksum_verifies") is not True:
                raise PkgSignatureError("rcodesign: TOC checksum does not verify")
            if toc_ent.get("cms_signature_verifies") is not True:
                raise PkgSignatureError("rcodesign: CMS signature does not verify")
            signers = (toc_ent.get("cms_signature") or {}).get("signers") or []
            if len(signers) != 1 or signers[0].get("signature_verifies") is not True:
                raise PkgSignatureError("rcodesign: signer signature does not verify")
            # leaf certificate must be an Apple *installer* certificate
            leaf_ok = False
            for c in (toc_ent.get("cms_signature") or {}).get("certificates") or []:
                if any("Installer" in u for u in (c.get("apple_extended_key_usages") or [])) or \
                        str(c.get("apple_certificate_profile", "")).endswith("installer") or \
                        "installer" in str(c.get("apple_certificate_profile", "")):
                    leaf_ok = True
            if not leaf_ok:
                raise PkgSignatureError("signing certificate is not an Apple installer certificate")

            # time at which to evaluate certificate validity: now (fail closed on expiry)
            base = ["openssl", "cms", "-verify", "-inform", "DER", "-in", cms_p, "-content", content_p,
                    "-binary", "-CAfile", root_pem, "-purpose", "any", "-ignore_critical",
                    "-signer", os.path.join(td, "signer.pem"), "-certsout", os.path.join(td, "all.pem"),
                    "-out", os.devnull]
            res = _run(base, text=True)
            if res.returncode != 0 and "expired" in res.stderr:
                ts = None
                for t in [s.get("time_stamp_token") for s in signers]:
                    for ts_signer in ((t or {}).get("signers") or []):
                        if ts_signer.get("signature_verifies") is True and ts_signer.get("signing_time"):
                            ts = ts_signer["signing_time"]
                if ts:
                    when = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    res = _run(base + ["-attime", str(int(when.timestamp()))], text=True)
                    notes.append(f"certificate has expired; validated at trusted timestamp {when.isoformat()}")
            if res.returncode != 0:
                msg = [l for l in res.stderr.splitlines() if "Verify error" in l or "verification failure" in l]
                raise PkgSignatureError("signature verification failed: " + (msg[0].split(":")[-1].strip() if msg else res.stderr.strip()[:200]))

            # Build the authority chain: leaf -> ... -> pinned root, by name linkage
            pool = {}
            with open(os.path.join(td, "all.pem")) as fh:
                pems = _split_pems(fh.read())
            for i, pem in enumerate(pems):
                pth = w(f"c{i}.pem", pem.encode())
                pool.setdefault(_hashes(pth)[0], pth)
            chain = [os.path.join(td, "signer.pem")]
            root_subject, _ = _hashes(root_pem)
            for _ in range(6):
                _subj, issuer = _hashes(chain[-1])
                if issuer == root_subject:
                    chain.append(root_pem)
                    break
                if issuer not in pool:
                    raise PkgSignatureError("certificate chain is incomplete")
                chain.append(pool[issuer])
            else:
                raise PkgSignatureError("certificate chain too long")
            names = [_subject_cn(c) for c in chain]

        if verify_contents:
            for e in x:
                if e.type == "file":
                    for _ in x.read_chunks(e, verify=True):
                        pass
            notes.append("all archive file checksums verified")
    return PkgSignatureResult(True, names, notes)
