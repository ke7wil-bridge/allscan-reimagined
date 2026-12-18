"""Shared test helper: fake a loose file mode for the site-hook trust check."""
from __future__ import annotations

import os
from pathlib import Path
from unittest import mock


def writable_by_others(target: Path):
    """Report target as group/other-writable to the trust check, without chmod."""
    real_lstat = Path.lstat

    def fake_lstat(self):
        info = real_lstat(self)
        if self == target:
            values = list(info)
            values[0] |= 0o022
            return os.stat_result(values)
        return info
    return mock.patch.object(Path, "lstat", fake_lstat)
