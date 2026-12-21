#!/usr/bin/env python3
"""Every bridge card offers the same administration on every kind of node (#708).

Josh's rule: anybody who installs a bridge, on a standard, Docker or VM node,
can Kick and Ban the stations on its card. Zello keeps Kick and Ban too.
This gate fails when any bridge loses that, by running the real code:

1. Each bridge's real enforcement adapter (DMR relay adapter, bridge-path
   filter for YSF/P25/NXDN/D-Star, the M17 connector's filter) publishes its
   capability manifest, and the real asr-api.php capability code must turn
   it into Kick and Ban for that card, with talker and activity reporting.
2. The filter setup, run against one fake host holding all four gateway
   bridges, puts every one of them behind the filter.
3. Every install path (Docker host install, standard reapply, new-bridge
   install, M17 unit) wires that enforcement in.

The card side (clients, last talker, CONN/DISC/TX) is checked by
asr-bridge-card-parity-self-test.mjs. Never weaken these checks to pass.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CARD_MODES = ("dmr", "ysf", "p25", "nxdn", "m17", "dstar", "zello")
FILTER_MODES = ("ysf", "p25", "nxdn", "dstar")


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


admin = load("asr_kick_admin", "asr_kick_admin.py")
setup = load("asr_bridge_kick_filter_setup", "asr-bridge-kick-filter-setup.py")
dmr_adapter = load("asr_dmr_standalone_admin_adapter", "asr-dmr-standalone-admin-adapter.py")
m17 = load("asr_m17_usrp_connector", "asr-m17-usrp-connector.py")


def function_source(text: str, name: str) -> str:
    start = text.index(f"function {name}(")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


def policy_files(root: Path) -> str:
    """Write a saved Global Ban policy and return its digest, as the API computes it."""
    root.mkdir(parents=True)
    blacklist, timed = "N0BAD\n", json.dumps({"bans": {}})
    (root / "global-bans.list").write_text(blacklist)
    (root / "asr-timed-bans.json").write_text(timed)
    return hashlib.sha256(f"asr-global-ban-v1\0{blacklist}\0{timed}".encode()).hexdigest()


def adapter_manifests(root: Path, digest: str) -> dict[str, dict]:
    """Each bridge's capability manifest, produced by its real adapter code."""
    manifests: dict[str, dict] = {}
    root.mkdir(parents=True)
    enforcement = root / "dmr-enforcement.json"
    enforcement.write_text(json.dumps({
        "schema": 1, "contract": "dmr-local-media-v1", "heartbeatEpoch": int(time.time()),
        "appliedPolicyDigest": digest, "kickHoldSeconds": 60, "appliedKicks": {}}))
    manifests["dmr"] = dmr_adapter.capability("dmr", digest, enforcement)
    for mode in (*FILTER_MODES, "m17"):
        kick = admin.KickAdmin(mode, mode, runtime_root=root / "run", state_root=root / "state",
                               host_roster_dir=root / "roster", managed_roster=root / "managed.json")
        assert kick.apply_policy({"rules": ["N0BAD"], "timedBans": {}, "digest": digest}) == digest
        kick.poll(healthy=True)
        manifests[mode] = json.loads((kick.runtime / "capabilities.json").read_text())
    return manifests


def test_capabilities(root: Path) -> None:
    api = (ROOT / "server" / "asr-api.php").read_text()
    assert api == (ROOT / "asr-api.php").read_text(), "asr-api.php copies differ"
    digest = policy_files(root / "admin")
    manifests = adapter_manifests(root / "adapters", digest)
    runtime = root / "standalone"
    for mode, manifest in manifests.items():
        (runtime / mode).mkdir(parents=True)
        path = runtime / mode / "capabilities.json"
        path.write_text(json.dumps(manifest))
        path.chmod(0o644)
    helper = root / "helper"
    helper.write_text("#!/bin/sh\nexit 0\n")
    helper.chmod(0o755)
    manifest_fn = function_source(api, "asr_runtime_admin_manifest")
    # The adapters run as root on a node. Here the test user owns the files;
    # every other check of the manifest stays the real one.
    owner_check = "(int) ($stat['uid'] ?? -1) !== 0"
    assert manifest_fn.count(owner_check) == 1, "the manifest owner check changed; update this test"
    manifest_fn = manifest_fn.replace(owner_check, f"(int) ($stat['uid'] ?? -1) !== {os.getuid()}")
    script = root / "capabilities.php"
    script.write_text(
        "<?php\n"
        f"const ASR_STANDALONE_ADMIN_DIR = {json.dumps(str(runtime))};\n"
        f"const ASR_STANDALONE_ADMIN_HELPER = {json.dumps(str(helper))};\n"
        f"const ASR_GLOBAL_BAN_HELPER = {json.dumps(str(helper))};\n"
        f"const ASR_GLOBAL_BAN_ROOT = {json.dumps(str(root / 'admin'))};\n"
        + "".join(function_source(api, name) for name in (
            "asr_bridge_mode", "asr_global_ban_policy_digest", "asr_global_ban_admin_available",
            "asr_runtime_client_admin", "asr_standalone_client_admin", "asr_bridge_admin_capabilities"))
        + manifest_fn
        + "$out = [];\n"
        f"foreach ({json.dumps(list(CARD_MODES))} as $mode) {{\n"
        "  $out[$mode] = asr_bridge_admin_capabilities(['id' => $mode, 'mode' => $mode, 'cardType' => 'standard']);\n"
        "}\n"
        "echo json_encode($out);\n")
    try:
        output = subprocess.run(["php", str(script)], capture_output=True, text=True, check=True, timeout=30).stdout
    except FileNotFoundError:
        raise SystemExit("bridge card parity: php is required (install php-cli)") from None
    result = json.loads(output)
    for mode in CARD_MODES:
        caps = result[mode]
        for action in ("kickClient", "banClient", "unbanClient", "listBans"):
            assert action in caps["clientAdmin"], f"{mode} card lost {action}: {caps['clientAdmin']}"
        for activity in ("currentTalker", "lastTalker", "recentActivity"):
            assert activity in caps["activity"], f"{mode} card lost {activity}"
        assert caps["banScopeLabel"] == "GLOBAL", f"{mode} Ban is not the ASR-wide ban"
    # Kick must come from a live enforcement point, never from Ban alone:
    # a stopped or unhealthy adapter takes Kick away from its card.
    for mode in (*FILTER_MODES, "m17"):
        stale = dict(manifests[mode], healthy=False)
        (runtime / mode / "capabilities.json").write_text(json.dumps(stale))
    stale_out = json.loads(subprocess.run(["php", str(script)], capture_output=True, text=True,
                                          check=True, timeout=30).stdout)
    for mode in (*FILTER_MODES, "m17"):
        assert "kickClient" not in stale_out[mode]["clientAdmin"], f"{mode} offers Kick with no working filter"
        assert "banClient" in stale_out[mode]["clientAdmin"], f"{mode} lost the saved ASR-wide Ban"


GATEWAY_INI = "[General]\nCallsign=N0CALL\nRptAddress=127.0.0.1\nRptPort={rpt}\nLocalAddress=127.0.0.1\nLocalPort={local}\n{extra}"
MMDVM_INI = "[General]\nCallsign=N0CALL\n[{section}]\nEnable=1\nLocalPort={rpt}\nGatewayAddress=127.0.0.1\nGatewayPort={local}\n"


class FakeBackend:
    @staticmethod
    def systemd_exec(command):
        return " ".join(command)

    @staticmethod
    def load_profile():
        return None


def test_every_gateway_bridge_is_filtered(root: Path) -> None:
    root.mkdir(parents=True)
    host = setup.Host(root, systemctl=lambda *args: 0, used_ports=set(), backend=FakeBackend())
    units = root / "etc/systemd/system"
    units.mkdir(parents=True)
    layouts = {
        "ysf": ("ysf_1002", "/opt/YSFGateway_ysf_1002/YSFGateway.ini", 39103, 39102, ""),
        "p25": ("p25_1003", "/opt/P25Gateway_p25_1003/P25Gateway.ini", 41423, 41422, ""),
        "nxdn": ("nxdn_1004", "/opt/NXDNGateway_nxdn_1004/NXDNGateway.ini", 43887, 43886, "RptProtocol=Icom\n"),
    }
    config = []
    for mode, (bridge, ini, rpt, local, extra) in layouts.items():
        mmdvm = f"/opt/MMDVM_Bridge_{bridge}/MMDVM_Bridge.ini"
        for unit, path, text in ((f"{setup.GATEWAYS[mode]}-{bridge}.service", ini,
                                  GATEWAY_INI.format(rpt=rpt, local=local, extra=extra)),
                                 (f"mmdvm-bridge-{bridge}.service", mmdvm,
                                  MMDVM_INI.format(section=setup.MMDVM_SECTION[mode], rpt=rpt, local=local))):
            (units / unit).write_text(f"[Service]\nExecStart=/opt/x/bin {path}\n")
            host.path(path).parent.mkdir(parents=True, exist_ok=True)
            host.path(path).write_text(text)
        config.append({"id": bridge, "mode": mode})
    (units / "dstargateway-dstar.service").write_text(
        "[Service]\nExecStart=/opt/DStarGateway_dstar/dstargateway /opt/DStarGateway_dstar/dstargateway.cfg\n")
    (units / "mmdvm-bridge-dstar.service").write_text(
        "[Service]\nExecStart=/opt/MMDVM_Bridge_dstar/MMDVM_Bridge /opt/MMDVM_Bridge_dstar/MMDVM_Bridge.ini\n")
    host.path("/opt/DStarGateway_dstar").mkdir(parents=True)
    host.path("/opt/DStarGateway_dstar/dstargateway.cfg").write_text(
        "[Gateway]\nhbAddress=127.0.0.1\nhbPort=51422\n[Repeater_1]\naddress=127.0.0.1\nport=51423\n")
    host.path("/opt/MMDVM_Bridge_dstar").mkdir(parents=True)
    host.path("/opt/MMDVM_Bridge_dstar/MMDVM_Bridge.ini").write_text(
        "[D-Star Network]\nEnable=1\nGatewayAddress=127.0.0.1\nGatewayPort=51422\nLocalPort=51423\n")
    config += [{"id": "dstar", "mode": "dstar"}, {"id": "m17_1005", "mode": "m17"},
               {"id": "dmr_1001", "mode": "dmr"}, {"id": "zello", "mode": "zello"}]
    host.config_path().parent.mkdir(parents=True)
    host.config_path().write_text(json.dumps({"bridges": config}))
    summary = setup.enable_all(host)
    assert summary["ok"], summary
    done = {item["bridgeId"]: item["mode"] for item in summary["bridges"]}
    assert done == {"ysf_1002": "ysf", "p25_1003": "p25", "nxdn_1004": "nxdn", "dstar": "dstar"}, done
    ports = [port for item in summary["bridges"] for port in (item["ports"]["gatewayPort"], item["ports"]["mmdvmPort"])]
    assert len(set(ports)) == len(ports), f"two filters share a port: {ports}"
    for bridge, mode in done.items():
        unit = (units / f"asr-kick-filter-{bridge}.service").read_text()
        assert f"--mode {mode}" in unit and f"RuntimeDirectory=asr-standalone-admin/{bridge}" in unit, bridge


def test_install_paths() -> None:
    def text(path: str) -> str:
        return (ROOT / path).read_text()

    docker = text("scripts/asr-container-host-install.py")
    for name in ("asr_kick_admin.py", "asr-bridge-kick-filter.py", "asr-bridge-kick-filter-setup.py"):
        assert f'"{name}"' in docker, f"Docker host install does not ship {name}"
    assert re.search(r'asr-bridge-kick-filter-setup\.py.{0,200}"enable-all"', docker, re.S), \
        "Docker host install does not put its bridges behind the filter"
    assert "enable_configured(host, match" in text("scripts/asr-bridge-kick-filter-setup.py"), \
        "the setup wizard's single-bridge path bypasses a configured reflector relay"
    standard = text("scripts/asr-reapply.sh")
    for name in ("asr_kick_admin.py", "asr-bridge-kick-filter.py", "asr-bridge-kick-filter-setup.py"):
        assert name in standard, f"standard reapply does not install {name}"
    assert re.search(r"asr-bridge-kick-filter-setup\.py[^\n]*enable-all", standard), \
        "standard reapply does not put its bridges behind the filter"
    digital = text("scripts/asr-bridge-setup-digital-install.py")
    assert "enable_kick_filter(" in digital, "a newly installed bridge is not put behind the filter"
    for mode in FILTER_MODES:
        assert mode in setup.GATEWAYS and mode in setup.GATEWAY_KEYS, f"the filter cannot sit in a {mode} bridge"
    # M17 enforces in its own connector; its unit must give it the admin directory.
    for path in ("scripts/asr-container-host-install.py", "scripts/asr-reapply.sh"):
        assert "asr-standalone-admin/%i" in text(path) and "StateDirectory=asr-kick-filter/%i" in text(path), \
            f"{path}: the M17 unit cannot publish Kick/Ban"
    assert callable(getattr(m17, "load_kick_admin", None)), "the M17 connector has no Kick/Ban filter"
    # The helper and the Global Ban reconcile accept every filtered mode.
    helper = load("asr_standalone_admin_parity", "asr-standalone-admin.py")
    for mode in ("dmr", *FILTER_MODES, "m17"):
        assert mode in helper.SUPPORTED_MODES, f"the admin helper refuses {mode}"
    global_ban = text("scripts/asr-global-ban.py")
    assert all(f'"{mode}"' in global_ban for mode in ("ysf", "p25", "nxdn", "m17", "dstar")), \
        "Global Ban does not reconcile every bridge"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="asr-card-parity-") as directory:
        root = Path(directory)
        test_capabilities(root / "caps")
        test_every_gateway_bridge_is_filtered(root / "host")
    test_install_paths()
    print("bridge card Kick/Ban parity self-test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
