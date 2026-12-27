#!/usr/bin/env python3
"""Offline tests for multiple DMR networks with independent bridges (#123).

Covers provider profiles, side-by-side TGIF + FreeDMR + System X, BrandMeister refusal
bridges (separate nodes, ports, services, credentials and policy files),
identity collision refusal, unchanged TGIF rendering, the config migration
for pre-#123 installs, and the network gates in status, Kick and the API.
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


install = load("dmr_network_test_install", "asr-bridge-setup-dmr-install.py")
migrate = load("dmr_network_test_migrate", "asr-dmr-network-migrate.py")
planner, renderer = install.planner, install.renderer
PlanError = planner.PlanError


def put(root: Path, logical: str, data: str) -> Path:
    path = root / logical.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


def refused(settings, root: Path, needle: str) -> None:
    try:
        planner.plan(root, settings)
    except PlanError as error:
        assert needle in str(error), (needle, str(error))
        return
    raise AssertionError(f"accepted: {settings}")


def settings(bridge_id, network, **extra):
    values = dict(bridge_id=bridge_id, callsign="KN4EWT", dmr_id=3135475, talkgroup=91,
                  network=network, title=f"{network} DMR")
    values.update(extra)
    return planner.DmrSettings(**values)


# --- Provider profiles -------------------------------------------------------
assert planner.network_profile("")["key"] == "tgif", "legacy blank network must mean TGIF"
assert planner.network_label("freedmr") == "FreeDMR"
assert planner.network_capabilities("tgif")["kick"] == "native"
for key in planner.NETWORKS:
    caps = planner.network_capabilities(key)
    assert set(caps) == {"kick", "ban", "roster", "staticTalkgroups", "netBridge"}, key
    assert set(caps.values()) <= {"native", "local", "unsupported", "supported"}, key
    if key != "tgif":
        # Never claim a provider-wide action ASR cannot perform there.
        assert caps["kick"] == caps["ban"] == "local", key
        # Net Bridge support is claimed only when the network's adapter enables the "net" role.
        assert caps["netBridge"] == ("supported" if "net" in planner.NETWORKS[key]["roles"] else "unsupported"), key
try:
    planner.network_profile("urf")
    raise AssertionError("unknown network accepted")
except PlanError:
    pass
assert planner.default_password("freedmr") == "passw0rd"
assert planner.default_password("dmrplus") == "PASSWORD"
assert planner.default_password("systemx") == "" and planner.default_password("tgif") == ""
assert "brandmeister" not in planner.NETWORKS
try:
    planner.network_profile("brandmeister")
    raise AssertionError("BrandMeister profile accepted")
except PlanError as error:
    assert "does not allow bridging" in str(error)
for bm_host in ("3103.master.brandmeister.network", "BrandMeister.Network", "x.brandmeister.network."):
    assert planner.is_brandmeister_host(bm_host), bm_host
for other in ("brandmeister.network.example.com", "notbrandmeister.network", "usa.freestar.network"):
    assert not planner.is_brandmeister_host(other), other
# ESSID: TGIF keeps its historic default 01; every other 7-digit-ID network gets its
# own default (a bare ID would equal the Analog Bridge subscriber ID and crash it).
assert planner.network_id(3135475, None) == 313547501
assert planner.network_id(3135475, None, "tgif") == 313547501
for net, essid in (("freedmr", 11), ("dmrplus", 12), ("systemx", 13), ("amcomm", 14), ("vkdmr", 15), ("custom", 16)):
    assert planner.network_id(3135475, None, net) == 3135475 * 100 + essid, net
    assert planner.network_id(3135475, None, net) != 3135475, net
assert planner.network_id(3135475, 7, "systemx") == 313547507
assert planner.network_id(311000, None, "freedmr") == 311000

# Color code only matters on RF, so the setup form has no Color Code box and
# every browser-driven install uses color code 1 (existing bridges keep theirs).
for controller in sorted(Path(__file__).resolve().parent.parent.glob("compat/allscan-v1.*/asr-settings/settings-controller.php")):
    text = controller.read_text()
    assert "data-bridge-setup-dmr-color-code" not in text, controller
    assert "setupDmrColorCode" not in text, controller
    assert "'colorCode' => 1," in text, controller

with tempfile.TemporaryDirectory(prefix="asr-dmr-network-test-") as temporary:
    root = Path(temporary)
    put(root, planner.CONFIG, json.dumps({"node": "623123", "bridges": []}) + "\n")
    put(root, planner.RPT, "[nodes]\n623123 = radio@127.0.0.1/623123,NONE\n[623123]\n")
    put(root, planner.MODULES, "load = app_rpt.so\n")
    put(root, "/etc/asterisk/iax.conf", "[general]\nbindport=4574\n")
    stage = root / "stage"
    stage.mkdir()
    for name in ("Analog_Bridge", "MMDVM_Bridge", "md380-emu", "qemu-arm-static"):
        (stage / name).write_bytes((name + "\n").encode())
    install.sources.verify = lambda *_args, **_kwargs: {"ok": True}

    # --- Validation ----------------------------------------------------------
    refused(settings("dmr_x", "urf", master_host="m.example.net"), root, "unsupported DMR network")
    refused(settings("dmr_free", "freedmr"), root, "FreeDMR master hostname")
    refused(settings("dmr_bm", "brandmeister", master_host="bm.example.net"),
            root, "does not allow bridging")
    for network in ("custom", "freedmr", "systemx"):
        refused(settings("dmr_bm", network, master_host="3103.master.brandmeister.network"),
                root, "does not allow bridging")
    refused(settings("dmr_tgif", "tgif", options="TS2=91"), root, "does not accept MMDVM options")
    refused(settings("dmr_free", "freedmr", master_host="free.example.net", options="TS2=91\nX=1"),
            root, "KEY=VALUE")
    refused(settings("dmr_free", "freedmr", master_host="free.example.net", options="Password=a b"),
            root, "KEY=VALUE")
    # A network refuses the Net Bridge until its adapter lists "net" in ROLES.
    for _key in (k for k in planner.NETWORKS if k != "tgif" and "net" not in planner.NETWORKS[k]["roles"]):
        refused(settings("dmr_free", _key, master_host="free.example.net", bridge_role="net"),
                root, "only on TGIF")
        break

    # --- Three networks side by side -----------------------------------------
    tgif = settings("dmr_tgif", "tgif", talkgroup=67498, bridge_node=1001)
    free = settings("dmr_freedmr", "freedmr", master_host="free.example.net", talkgroup=2350,
                    bridge_node=1011, options="TS2=2350;DIAL=0")
    sx = settings("dmr_sx", "systemx", master_host="sx.example.net", talkgroup=3100,
                  bridge_node=1012, tgif_essid=9)
    results = {}
    for value, password in ((tgif, "tgif-hotspot-key"), (free, planner.default_password("freedmr")),
                            (sx, "sx-hotspot-password")):
        plan = planner.plan(root, value)
        assert plan["network"]["key"] == value.network
        results[value.bridge_id] = (plan, install.install(root, value, stage, password,
                                                         expected_digest=plan["digest"]))
    config = json.loads((root / planner.CONFIG.lstrip("/")).read_text())
    entries = {item["id"]: item for item in config["bridges"]}
    assert set(entries) == {"dmr_tgif", "dmr_freedmr", "dmr_sx"}
    plans = {key: value[0] for key, value in results.items()}
    nodes = {plan["bridgeNode"] for plan in plans.values()}
    assert nodes == {1001, 1011, 1012}, nodes
    ports = [set(plan["ports"].values()) for plan in plans.values()]
    assert not (ports[0] & ports[1] or ports[0] & ports[2] or ports[1] & ports[2]), "port blocks overlap"
    services = [set(plan["services"]) for plan in plans.values()]
    assert not (services[0] & services[1] or services[1] & services[2]), "services shared"
    for key, entry in entries.items():
        # Each network owns its roster/control files and its credential.
        assert entry["clientUrl"] == f"/run/asr-direct-dmr-{key}/dmr-clients.json"
        assert entry["credentialRef"].startswith(f"/opt/allscan-reimagined-bridges/{key}/secrets/")
        assert entry["dmrNetworkSchema"] == planner.NETWORK_SCHEMA
    assert entries["dmr_tgif"]["dmrNetwork"] == "tgif" and entries["dmr_tgif"]["dmrNetworkLabel"] == "TGIF"
    assert entries["dmr_freedmr"]["dmrOptions"] == "TS2=2350;DIAL=0"
    assert entries["dmr_freedmr"]["dmrCapabilities"]["kick"] == "local"
    assert "dmrOptions" not in entries["dmr_tgif"] and "dmrOptions" not in entries["dmr_sx"]
    assert entries["dmr_sx"]["dmrNetworkId"] == "313547509"
    assert entries["dmr_freedmr"]["dmrNetworkId"] == "313547511"
    secrets = json.loads((root / install.SECRETS.lstrip("/")).read_text())["bridges"]
    assert secrets["dmr_freedmr"]["dmrMasterPassword"] == "passw0rd"
    assert secrets["dmr_sx"]["dmrMasterPassword"] == "sx-hotspot-password"
    rpt = (root / planner.RPT.lstrip("/")).read_text()
    for node in (1001, 1011, 1012):
        assert f"[{node}]" in rpt, node

    # Rendered runtime: options and provider only where they apply.
    base = root / "opt/allscan-reimagined-bridges"
    free_ini = (base / "dmr_freedmr/mmdvm/MMDVM_Bridge.ini.template").read_text()
    assert "Password=__DMR_MASTER_PASSWORD__\nOptions=TS2=2350;DIAL=0\nSlot1=0\n" in free_ini
    tgif_ini = (base / "dmr_tgif/mmdvm/MMDVM_Bridge.ini.template").read_text()
    assert "Options=" not in tgif_ini
    free_run = (base / "dmr_freedmr/mmdvm/run-mmdvm.sh").read_text()
    assert "export DMR_PROVIDER=freedmr\n" in free_run
    assert "TGIF_HOST=free.example.net TGIF_PORT=62031 TGIF_TG=2350" in free_run
    tgif_run = (base / "dmr_tgif/mmdvm/run-mmdvm.sh").read_text()
    assert "DMR_PROVIDER" not in tgif_run and "TGIF_HOST=tgif.network" in tgif_run
    units = renderer.unit_texts(plans["dmr_freedmr"], "c" * 32)
    assert "Description=ASR direct FreeDMR MMDVM bridge (dmr_freedmr)" in "".join(units.values())
    units = renderer.unit_texts(plans["dmr_tgif"], "c" * 32)
    assert "Description=ASR direct TGIF MMDVM bridge (dmr_tgif)" in "".join(units.values())

    # TGIF rendering is unchanged for a pre-#123 plan (no network/options keys).
    legacy = json.loads(json.dumps(plans["dmr_tgif"]))
    legacy["settings"].pop("options")
    legacy["settings"].pop("network")
    legacy.pop("network")
    assert renderer.mmdvm_template(legacy) == renderer.mmdvm_template(plans["dmr_tgif"])
    assert renderer.run_mmdvm(legacy) == renderer.run_mmdvm(plans["dmr_tgif"])
    assert renderer.unit_texts(legacy, "c" * 32) == renderer.unit_texts(plans["dmr_tgif"], "c" * 32)

    # Same DMR ID/ESSID on the same master would displace the other session.
    refused(settings("dmr_free2", "freedmr", master_host="free.example.net", talkgroup=91,
                     bridge_node=1013), root, "already used by bridge dmr_freedmr")
    # A different ESSID, or a different master, is independent.
    planner.plan(root, settings("dmr_free2", "freedmr", master_host="free.example.net",
                                talkgroup=91, bridge_node=1013, tgif_essid=2))
    planner.plan(root, settings("dmr_free3", "freedmr", master_host="other.example.net",
                                talkgroup=91, bridge_node=1014))
    # Editing a bridge does not collide with itself.
    planner.plan(root, free)

    # #611: the refusal names the cause and the 99/98 ESSID convention.
    refused(settings("dmr_free2", "freedmr", master_host="free.example.net", talkgroup=91,
                     bridge_node=1013), root, "Common choice: 99 for a Standard Bridge, 98 for the Net Bridge")
    # #611: a pre-#123 TGIF entry (no host, no stored network ID) still counts.
    legacy_cfg = {"bridges": [{"id": "dmr_old", "mode": "dmr", "architecture": "direct-dvswitch",
                               "dmrId": "3135475", "tgifEssid": "99"}]}
    wanted = settings("dmr_new", "tgif", tgif_essid=99)
    try:
        planner.check_identity_collision(legacy_cfg, wanted)
        raise AssertionError("legacy TGIF duplicate accepted")
    except PlanError as error:
        assert "already used by bridge dmr_old" in str(error), str(error)
    planner.check_identity_collision(legacy_cfg, settings("dmr_new", "tgif", tgif_essid=98))
    planner.check_identity_collision(legacy_cfg, settings("dmr_new", "freedmr", master_host="free.example.net",
                                                          tgif_essid=99))
    assert planner.configured_network_id({"dmrId": "3135475"}) == "313547501"
    assert planner.configured_network_id({"dmrId": "bad"}) == ""

    # --- Migration of a pre-#123 install --------------------------------------
    old = {"node": "623123", "bridges": [
        {"id": "dmr", "mode": "dmr", "node": "1001", "architecture": "direct-dvswitch",
         "dmrNetworkId": "313547501", "manualDisconnect": True},
        {"id": "dmr_tgif_net", "mode": "dmr", "cardType": "dmr_net", "node": "1999"},
        {"id": "ysf", "mode": "ysf", "node": "1002"},
        {"id": "dmr_odd", "mode": "dmr", "dmrNetwork": "future-net"},
    ]}
    config_path = root / "migrate/config.json"
    config_path.parent.mkdir()
    config_path.write_text(json.dumps(old))
    config_path.chmod(0o664)
    backups = root / "migrate/backups"
    assert migrate.run(config_path, backups, check=True) == 0
    assert json.loads(config_path.read_text()) == old, "--check must not write"
    assert migrate.run(config_path, backups) == 0
    migrated = {item["id"]: item for item in json.loads(config_path.read_text())["bridges"]}
    assert migrated["dmr"]["dmrNetwork"] == "tgif" and migrated["dmr"]["dmrNetworkLabel"] == "TGIF"
    assert migrated["dmr"]["dmrCapabilities"]["kick"] == "native"
    assert migrated["dmr"]["manualDisconnect"] is True, "unrelated fields must be kept"
    assert migrated["dmr_tgif_net"]["dmrNetwork"] == "tgif"
    assert "dmrNetwork" not in migrated["ysf"]
    assert migrated["dmr_odd"] == {"id": "dmr_odd", "mode": "dmr", "dmrNetwork": "future-net"}
    assert config_path.stat().st_mode & 0o777 == 0o664
    assert [json.loads(path.read_text()) for path in backups.iterdir()] == [old], "backup missing"
    assert migrate.run(config_path, backups) == migrate.UNCHANGED, "migration is not idempotent"
    assert len(list(backups.iterdir())) == 1
    # A freshly installed bridge is already current.
    assert migrate.run(root / planner.CONFIG.lstrip("/"), backups) == migrate.UNCHANGED
    # The planner accepts an edit of a migrated legacy entry as TGIF.
    assert planner.bridge_network(old["bridges"][0]) == "tgif"
    cli = subprocess.run([sys.executable, str(HERE / "asr-dmr-network-migrate.py"),
                          "--config", str(config_path), "--backup-dir", str(backups)],
                         capture_output=True, text=True)
    assert cli.returncode == 3, cli

    # --- Lifecycle isolation (#123 gap 5): edit/remove one bridge, others untouched ---
    cfg_file = root / planner.CONFIG.lstrip("/")
    config = json.loads(cfg_file.read_text())
    for entry in config["bridges"]:
        if entry["id"] in ("dmr_tgif", "dmr_sx"):
            entry["manualDisconnect"] = True
    cfg_file.write_text(json.dumps(config))
    fixed_passwords = {"dmr_tgif": "tgif-hotspot-key", "dmr_sx": "sx-hotspot-password"}

    def fingerprint(bridge_id: str) -> dict:
        plan = plans[bridge_id]
        entry = next(item for item in json.loads(cfg_file.read_text())["bridges"] if item["id"] == bridge_id)
        owned = {}
        for path in sorted((base / bridge_id).rglob("*")):
            if path.is_file():
                owned[str(path.relative_to(root))] = (path.read_bytes(), path.stat().st_mode & 0o777)
        units = {name: (root / "etc/systemd/system" / name).read_bytes()
                 for name in plan["services"] if (root / "etc/systemd/system" / name).is_file()}
        rpt_text = (root / planner.RPT.lstrip("/")).read_text()
        block = rpt_text[rpt_text.index(f"[{plan['bridgeNode']}]"):] if f"[{plan['bridgeNode']}]" in rpt_text else ""
        return {"entry": entry, "files": owned, "units": units, "node": plan["bridgeNode"],
                "ports": dict(plan["ports"]), "services": list(plan["services"]), "rpt": block.split("\n[", 1)[0]}

    others = ("dmr_tgif", "dmr_sx")
    before = {bid: fingerprint(bid) for bid in others}
    assert all(before[bid]["entry"]["manualDisconnect"] is True and before[bid]["files"] for bid in others)

    # Edit FreeDMR (talkgroup, options, credential): the others must not change.
    edited_free = settings("dmr_freedmr", "freedmr", master_host="free.example.net", talkgroup=2351,
                           bridge_node=1011, options="TS2=2351;DIAL=0")
    edit_plan = planner.plan(root, edited_free)
    assert install.install(root, edited_free, stage, "edited-free-key",
                           expected_digest=edit_plan["digest"])["changedFiles"] > 0
    assert {bid: fingerprint(bid) for bid in others} == before, "editing FreeDMR changed another bridge"
    free_entry = next(i for i in json.loads(cfg_file.read_text())["bridges"] if i["id"] == "dmr_freedmr")
    assert free_entry["dmrOptions"] == "TS2=2351;DIAL=0"
    secrets = json.loads((root / install.SECRETS.lstrip("/")).read_text())["bridges"]
    assert secrets["dmr_freedmr"]["dmrMasterPassword"] == "edited-free-key"
    assert secrets["dmr_tgif"]["dmrMasterPassword"] == "tgif-hotspot-key"
    assert secrets["dmr_sx"]["dmrMasterPassword"] == "sx-hotspot-password"

    # Reapplying an unchanged bridge is idempotent for every bridge.
    for bid, value in (("dmr_tgif", tgif), ("dmr_sx", sx)):
        again = planner.plan(root, value)
        assert install.install(root, value, stage, fixed_passwords[bid],
                               expected_digest=again["digest"])["changedFiles"] == 0, bid
    assert {bid: fingerprint(bid) for bid in others} == before, "reapply changed a bridge"

    # Remove FreeDMR through the real cleanup path; the others must not change.
    mapping = install.lifecycle.RootMap(root)
    free_plan = planner.plan(root, edited_free)
    free_outputs = install.file_spec(free_plan, stage, "edited-free-key", "0" * 32)
    manifest = {"bridgeId": "dmr_freedmr", "creationId": "0" * 32, "mainNode": "623123",
                "bridgeNode": "1011", "mode": "dmr", "role": "standard", "units": [],
                "asteriskBlocks": [{"path": planner.RPT, "sha256": "0" * 64}], "ownedPaths": install.dedicated_ownership(free_plan, free_outputs)}
    removal = install.lifecycle.cleanup_manifest(
        manifest, root_map=mapping, runner=lambda argv: subprocess.CompletedProcess(argv, 0, "", ""))
    # The offline install writes no ownership-marked Asterisk block, so cleanup
    # must preserve the doorway (safe) and finish everything else it owns.
    assert not removal["ok"] and {"owned-config", "owned-directory"} <= set(removal["removedCategories"]), removal
    assert all("Asterisk doorway" in line or "Asterisk block" in line for line in removal["remaining"]), removal
    assert not (base / "dmr_freedmr").exists()
    config = json.loads(cfg_file.read_text())
    config["bridges"] = [item for item in config["bridges"] if item["id"] != "dmr_freedmr"]
    cfg_file.write_text(json.dumps(config))
    assert {bid: fingerprint(bid) for bid in others} == before, "removing FreeDMR changed another bridge"
    assert planner.plan(root, tgif)["bridgeNode"] == 1001 and planner.plan(root, sx)["bridgeNode"] == 1012
    # Migration stays a no-op across the edited and reduced config.
    assert migrate.run(cfg_file, backups) == migrate.UNCHANGED
    assert {bid: fingerprint(bid) for bid in others} == before

# --- Network gates outside the installer ----------------------------------------
admin = (HERE / "asr-standalone-admin.py").read_text()
assert 'if bridge["_mode"] == "dmr" and on_tgif else None' in admin, "non-TGIF Kick would call TGIF"
status = (HERE / "asr_bridge_status.py").read_text()
assert 'feed = dmr_session_activity if mode == "dmr" and dmr_network == "tgif" else None' in status, \
    "TGIF session journal would overwrite another network's activity"
assert 'state["client_feed_notice"] = "" if dmr_session_activity is not None else TGIF_FEED_NOTICE' in status, \
    "TGIF card must say when its connect/disconnect feed is not running"
for api in (ROOT / "asr-api.php", ROOT / "server/asr-api.php"):
    text = api.read_text()
    assert "asr_dmr_network($bridgeConfig) === 'tgif'" in text, f"{api}: TGIF roster leaks to other networks"
    assert "&& asr_dmr_network($candidate) === 'tgif') {" in text, f"{api}: TGIF sign-in required for non-TGIF"
    assert "'dmrNetwork' => $mode === 'dmr' ? asr_dmr_network($bridge) : ''," in text
proxy = (ROOT / "runtime/dmr/asr-tgif-dmr-proxy.py").read_text()
assert 'DMR_PROVIDER = os.environ.get("DMR_PROVIDER", "tgif")' in proxy
for version in ("allscan-v1.06", "allscan-v1.07"):
    form = (ROOT / f"compat/{version}/asr-settings/settings-controller.php").read_text()
    assert "setupDmrNetwork: document.querySelector('[data-bridge-setup-dmr-network]')" in form, \
        f"{version}: selected DMR network is never posted"
    assert "data-bridge-setup-dmr-options" in form and "$payload['dmrOptions']" in form
helper = load("dmr_network_test_helper", "asr-bridge-setup-helper.py")
base_payload = {"bridgeId": "dmr_freedmr", "callsign": "KN4EWT", "digitalId": "3135475", "destination": "2350"}
try:
    helper.direct_dmr_settings(planner, {**base_payload, "network": "freedmr"})
    raise AssertionError("FreeDMR without a master host was given the TGIF host")
except helper.HelperError as error:
    assert "FreeDMR master hostname" in str(error)
value = helper.direct_dmr_settings(planner, {**base_payload, "network": "dmrplus", "host": "ipsc2.example.net",
                                             "dmrOptions": " StartRef=4000;TS1_1=262 "})
assert (value.network, value.master_port, value.options) == ("dmrplus", 55555, "StartRef=4000;TS1_1=262")
value = helper.direct_dmr_settings(planner, base_payload)
assert (value.network, value.master_host, value.master_port, value.options) == ("tgif", "tgif.network", 62031, "")

# VKDMR: one published server, so a blank Server / Host still gets hot.vkdmr.com:55555 and the standard options (Standard and Net).
for role in ("standard", "net"):
    value = planner.validate(helper.direct_dmr_settings(planner, {**base_payload, "network": "vkdmr", "bridgeRole": role,
                                                                 "bridgeId": "dmr_vkdmr" + ("_net" if role == "net" else ""),
                                                                 "destination": "0" if role == "net" else "2350"}))
    assert (value.master_host, value.master_port, value.options) == ("hot.vkdmr.com", 55555, "StartRef=4000;RelinkTime=15;UserLink=1;"), role

print("DMR multi-network self-test: ok")
