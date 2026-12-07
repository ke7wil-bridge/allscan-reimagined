#!/usr/bin/env python3
"""Read-only AppAuth dialplan audit; never prints caller identities or tokens.

Uppercase normalization is a non-blocking NOTE: ASL002 requires it, but the
current upstream packaged configuration and operator guide omit it.
"""
import argparse
import re
from pathlib import Path


UPPERCASE_NOTE = "uppercase callsign from caller ID"


def mandatory_pass(checks: dict[str, bool]) -> bool:
    return all(passed for name, passed in checks.items() if name != UPPERCASE_NOTE)


def audit(contents: str) -> dict[str, bool]:
    match = re.search(r"(?ms)^\[allstar-public\][^\n]*\n(.*?)(?=^\[|\Z)", contents)
    if not match:
        return {"public dialplan context": False}
    body = "\n".join(
        line for line in match.group(1).splitlines()
        if not line.lstrip().startswith((";", "#"))
    )
    return {
        "public dialplan context": True,
        "token from caller ID": "Set(TOKEN=${CUT(CALLERID(name),/,1)})" in body,
        "uppercase callsign from caller ID": "Set(CALLSIGN=${TOUPPER(${CUT(CALLERID(name),/,2)})})" in body,
        "AppAuth validator endpoint": "https://api.allstarlink.org/v1/appauth/validate?t=${TOKEN}&u=${CALLSIGN}" in body,
        "reject non-OHYES response": "OHYES" in body and "hangit" in body,
        "extract returned callsign": "Set(RCALLSIGN=${RESP:5})" in body,
        "compare returned and supplied callsign": "${RCALLSIGN}" in body and "${CALLSIGN}" in body and "hangit" in body,
        "retain caller node number": "Set(NODENUM=${CALLERID(num)})" in body,
    }


def self_test() -> None:
    sample = """[allstar-public]
    same => n,Set(TOKEN=${CUT(CALLERID(name),/,1)})
    same => n,Set(CALLSIGN=${TOUPPER(${CUT(CALLERID(name),/,2)})})
    same => n,Set(RESP=${CURL(https://api.allstarlink.org/v1/appauth/validate?t=${TOKEN}&u=${CALLSIGN})})
    same => n,GotoIf($["${RESP:0:5}" != "OHYES"]?hangit)
    same => n,Set(RCALLSIGN=${RESP:5})
    same => n,GotoIf($["${RCALLSIGN}" != "${CALLSIGN}"]?hangit)
    same => n,Set(NODENUM=${CALLERID(num)})
    [next]
    """
    assert all(audit(sample).values()), "reference ASL002 dialplan should pass"
    unnormalized = sample.replace("TOUPPER(${CUT(CALLERID(name),/,2)})", "CUT(CALLERID(name),/,2)")
    checks = audit(unnormalized)
    assert not checks["uppercase callsign from caller ID"], "must catch case mismatch"
    assert sum(not value for value in checks.values()) == 1
    assert mandatory_pass(checks), "stock upstream configuration should not fail readiness"
    assert not mandatory_pass(audit(unnormalized.replace("appauth/validate", "appauth/invalid"))), "missing endpoint must fail"
    assert not mandatory_pass(audit("[other]\n")), "missing public context must fail"
    assert not audit("[other]\n; [allstar-public]\n").get("public dialplan context")
    commented = sample.replace("same => n,Set(CALLSIGN=", "; same => n,Set(CALLSIGN=")
    assert not audit(commented)["uppercase callsign from caller ID"]
    assert not audit("[allstar-public]\n")["AppAuth validator endpoint"]
    print("PASS: AppAuth dialplan audit self-test (reference, lowercase gap, scope and comments)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", help="path to extensions.conf (read-only)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.file:
        parser.error("provide extensions.conf path or --self-test")
    checks = audit(Path(args.file).read_text(encoding="utf-8"))
    for label, passed in checks.items():
        status = "NOTE" if label == UPPERCASE_NOTE and not passed else "PASS" if passed else "REVIEW"
        print(f"{status}: {label}")
    return 0 if mandatory_pass(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
