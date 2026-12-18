#!/usr/bin/python3 -I
"""Fixed, read-only ASRPlus status command candidate; no install or recovery API."""
import json
import os
from pathlib import Path
import runpy
import sys

def main():
    if len(sys.argv) != 1 or os.geteuid() != 0:
        return 1
    module = runpy.run_path(str(Path(__file__).resolve().with_name(
        "asr-maintenance-coordinator.py")))
    status = module["Coordinator"]().status()
    print(json.dumps({"schema": 1, **status}, separators=(",", ":")))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
