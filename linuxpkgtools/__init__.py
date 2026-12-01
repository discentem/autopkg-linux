"""Pure-Python (stdlib only) replacements for the macOS pkg tooling AutoPkg needs."""
from .xar import XarArchive, XarError
from .payload import open_payload, extract_payload, PayloadError
from .expand import expand_flat_pkg
from .dmg import DmgImage, extract_dmg
from .udif import DmgError

__all__ = ["XarArchive", "XarError", "open_payload", "extract_payload",
           "PayloadError", "expand_flat_pkg", "extract_dmg", "DmgImage", "DmgError"]
