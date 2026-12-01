import os


def safe_join(root: str, rel: str) -> str:
    """Join rel under root, refusing absolute paths and traversal."""
    rel = rel.lstrip("/")
    dest = os.path.normpath(os.path.join(root, rel))
    root_n = os.path.normpath(root)
    if dest != root_n and not dest.startswith(root_n + os.sep):
        raise ValueError(f"path escapes destination: {rel!r}")
    return dest


def safe_symlink_target(root: str, link_path: str, target: str) -> None:
    """Symlinks may point anywhere on macOS pkgs (e.g. /private/etc), but we
    refuse to later write *through* one; see extract code, which uses lexists
    and never follows links when creating files."""
