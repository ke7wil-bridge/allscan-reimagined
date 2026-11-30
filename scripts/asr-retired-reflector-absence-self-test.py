#!/usr/bin/env python3
"""Prove URF reflector support is absent from shipped ASR code (#177).

Only deliberate retirement handling may mention the retired reflector: the
legacy-card filters and migration, the Global Ban list-name migration and its
read-only compatibility aliases, legacy roster-key readers, and the refusal
message. M17 reflectors that happen to be named URF... are M17, not URF.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORD = re.compile(r"urf", re.I)
BENIGN = re.compile(r"surface", re.I)

# path -> regexes that a URF-mentioning line must match to be allowed
ALLOWED = {
    "asr-api.php": [r"urfReflector'\]\)", r"=== 'urf'", r"URF reflector bridges were retired",
                    r"Retired URF reflector cards", r"URF grouping flag"],
    "server/asr-api.php": [r"urfReflector'\]\)", r"=== 'urf'", r"URF reflector bridges were retired",
                           r"Retired URF reflector cards", r"URF grouping flag"],
    "scripts/asr-bridge-setup-helper.py": [r"URF reflector bridges (were retired|are no longer supported)"],
    "build-release.sh": [r'python3 "\$ROOT/scripts/asr-urf-absence-self-test\.py"'],
    "scripts/asr-reapply.sh": [  # narrowly scoped retirement and migration only
        r"^\s*#.*(?:URF|urf)",
        r"^\s*python3 -I - /etc/allscan-reimagined/config.json <<'PY_RETIRE_URF'",
        r"^\s*return isinstance\(bridge, dict\).*== \"urf\"$",
        r"^\s*retired_path = os.path.join\(directory, \"retired-urf-bridges.json\"\)$",
        r"^\s*GROUPING = ", r"^\s*with open\(path,.*config.json.pre-urf-retirement-",
        r"^\s*descriptor, temporary = tempfile.mkstemp\(prefix=\".asr-urf-retire.",
        r"^\s*print\(f\"Retired .* URF reflector card",
        r"^PY_RETIRE_URF$", r"^\s*for legacy_dir in /run/urf-wil-config ",
        r"^\s*\[ -f \"\$legacy_dir/urfd.blacklist\"", r"^\s*cp -p \"\$legacy_dir/urfd.blacklist\"",
        r"^\s*if \[ -f \"\$GLOBAL_BAN_DIR/urfd.blacklist\"", r"^\s*\[ -e \"\$GLOBAL_BAN_DIR/global-bans.list\" \] \|\| cp -p ",
        r"^\s*mv \"\$GLOBAL_BAN_DIR/urfd.blacklist\" ", r"^\s*ln -sfn global-bans.list ",
        r"^\s*if \[ -d /run/urf-wil-config ", r"^\s*mv /run/urf-wil-config ",
        r"^\s*printf .*'L\+ /run/urf-wil-config - - - - /var/lib/allscan-reimagined/admin'",
        r"^rm -f /usr/local/sbin/allscan-reimagined-urf-admin$",
        r"^rm -rf /usr/local/share/allscan-reimagined/runtime/urf$",
        r"^rm -f /usr/local/libexec/allscan-reimagined/asr-bridge-setup-urf.py ",
        r"^\s*/usr/local/libexec/allscan-reimagined/asr-(?:bridge-setup-urf-install|bridge-urf-native-runtime|tgif-urf-dmr-bridge)\.py(?: \\)?$",
    ],
    "scripts/asr-container-host-install.py": [r"^\s*# Watch the direct DVSwitch logs on the host\.  The old URF-specific log$", r"^\s*# bind cannot survive URF retirement and must never be reconstructed\.$"],
    "docker/layered-reapply.sh": [r"urf-admin", r"URF name", r"urfd\.blacklist"],
    "scripts/asr-dmr-standalone-admin-adapter.py": [r'"urf_dmr"'],
    "scripts/bridge-relays/asr-tgif-standalone-relay.py": [r'"urf_dmr"', r"No URF dependency"],
    "scripts/asr-tgif-user-session.py": [r"asr tgif to urf bri", r"ASR TGIF to URF bri"],
    "scripts/asr-m17-usrp-connector.py": [r"URF921", r"urf_outbound"],
    "scripts/asr-m17-hosts-update.py": [r"URF records"],
}
SETTINGS = [r"URF reflector bridges are no longer supported", r"Retired URF reflector cards",
            r"urfReflector", r"=== 'urf'"]
SKIP_PREFIXES = ("release-notes/", "docs/", "qa/", "CODEX_HANDOFF_147.md", "public/img/", "public/favicon")


def shipped_files() -> list[str]:
    listing = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [path for path in listing.splitlines()
            if not path.startswith(SKIP_PREFIXES) and "self-test" not in path
            and not path.endswith((".png", ".gif", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".md"))]


failures = []
for path in shipped_files():
    if WORD.search(Path(path).name):
        failures.append(f"URF-named file is still shipped: {path}")
        continue
    try:
        text = (ROOT / path).read_text(encoding="utf-8")
    except (UnicodeDecodeError, FileNotFoundError):
        continue
    allowed = ALLOWED.get(path, SETTINGS if path.endswith("asr-settings/settings-controller.php") else [])
    for number, line in enumerate(text.splitlines(), 1):
        if not WORD.search(BENIGN.sub("", line)):
            continue
        if any(re.search(pattern, line) for pattern in allowed):
            continue
        failures.append(f"{path}:{number}: {line.strip()[:120]}")

for directory in ("runtime/urf",):
    if (ROOT / directory).exists():
        failures.append(f"retired runtime directory still present: {directory}")
build = (ROOT / "build-release.sh").read_text(encoding="utf-8")
if "runtime/dmr" not in build or "asr-global-ban.py" not in build:
    failures.append("release does not package the direct DMR runtime and Global Ban helper")

if failures:
    raise SystemExit("URF absence check failed:\n  " + "\n  ".join(failures[:60]))
print("URF reflector absence self-test: ok")
