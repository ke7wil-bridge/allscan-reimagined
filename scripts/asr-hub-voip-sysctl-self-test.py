#!/usr/bin/env python3
"""Regression guard for #346: hub UDP receive buffers must stay large.

674980 dropped bursts of inbound IAX audio (operators cut in and out) because
Asterisk's UDP socket had a ~208 KB receive buffer. The shipped hub sysctl
file raises it to 64 MiB. Fail if that file is removed or the values shrink.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "ops/hubs/99-netoholics-voip.conf"
MINIMUM = {
    "net.core.rmem_default": 64 * 1024 * 1024,
    "net.core.rmem_max": 64 * 1024 * 1024,
    "net.core.netdev_max_backlog": 16384,
}

if not CONF.is_file():
    raise SystemExit(f"#346: hub UDP buffer sysctl file is missing: {CONF.relative_to(ROOT)}")

values: dict[str, int] = {}
for number, raw in enumerate(CONF.read_text().splitlines(), 1):
    line = raw.split("#", 1)[0].strip()
    if not line:
        continue
    key, sep, value = (part.strip() for part in line.partition("="))
    if not sep or not value.isdigit():
        raise SystemExit(f"#346: unparsable line {number}: {raw!r}")
    if key in values:
        raise SystemExit(f"#346: duplicate setting {key} on line {number}")
    values[key] = int(value)

for key, minimum in MINIMUM.items():
    if key not in values:
        raise SystemExit(f"#346: {key} is no longer set")
    if values[key] < minimum:
        raise SystemExit(f"#346: {key}={values[key]} is below the required {minimum}")

if values["net.core.rmem_default"] > values["net.core.rmem_max"]:
    raise SystemExit("#346: rmem_default exceeds rmem_max, so the kernel would cap it")

print("Hub UDP receive buffer sysctl (#346): ok")
