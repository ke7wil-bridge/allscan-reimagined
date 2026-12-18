"""Load an optional, site-specific ASRPlus hooks module.

A network operator can extend the controller endpoint or a member agent with
site code (for example host maintenance telemetry). The module is imported
only when it and its directory are owned by root (or the configured owner),
are not symbolic links and are not writable by group or others. A stock ASR
install has no hooks file and loads nothing.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import stat
import sys

DEFAULT_DIR = Path("/opt/asrplus-site")


def load_hooks(path: Path, name: str, owner: int = 0):
    """Return the imported hooks module, None if absent, or raise PermissionError."""
    path = Path(path)
    try:
        for item in (path.parent, path):
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
                raise PermissionError(f"untrusted site hooks location: {item}")
    except FileNotFoundError:
        return None
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


__all__ = ["DEFAULT_DIR", "load_hooks"]
