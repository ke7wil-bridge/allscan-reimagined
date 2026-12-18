"""Classify bounded native CLI link-command outcomes without claiming link state.

This is a deployment candidate. Callers retain their existing authentication,
argument validation, capacity policy, signed queue and execution ledger.
"""
import re
import subprocess

# Restrict rejection recognition to explicit native error lines. In particular,
# a normal informational line containing "error" or "failed" is not sufficient.
REJECTION = re.compile(
    r"^\s*(?:no such command\b|no such node\b|invalid (?:node|command|arguments?)\b|"
    r"unknown node number\b|usage:\s*rpt cmd\b|permission denied\b|node\s+\d+\s+(?:not found|not running|is not active)\b|"
    r"asterisk rejected the command\b|link command could not be started\b|control request rejected\b|invalid arguments\b)",
    re.IGNORECASE | re.MULTILINE,
)

def execute_native_link(arguments):
    """Return the existing signed result shape. 75 means uncertain; no retry."""
    try:
        result = subprocess.run(arguments, capture_output=True, text=True,
                                timeout=10, check=False)
    except (FileNotFoundError, PermissionError):
        return {"ok": False, "exitCode": 2, "message": "Link command could not be started."}
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        return {"ok": False, "exitCode": 75,
                "message": "Native acknowledgment uncertain; check live status before retrying."}
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    if REJECTION.search(output):
        return {"ok": False, "exitCode": 2, "message": "Asterisk rejected the command."}
    if result.returncode != 0 or (result.stderr or "").strip():
        return {"ok": False, "exitCode": 75,
                "message": "Native acknowledgment uncertain; check live status before retrying."}
    return {"ok": True, "exitCode": 0,
            "message": "Native command returned; awaiting newer hub connection status."}
