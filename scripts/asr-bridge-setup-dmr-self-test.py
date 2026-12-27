#!/usr/bin/env python3
"""Offline direct-DMR planning, rendering, rollback, and edit tests."""
import importlib.util
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("direct_dmr_test", HERE / "asr-bridge-setup-dmr-install.py")
assert spec and spec.loader
install = importlib.util.module_from_spec(spec); sys.modules[spec.name] = install; spec.loader.exec_module(install)
admin_spec = importlib.util.spec_from_file_location("direct_dmr_admin_test", HERE / "asr-dmr-standalone-admin-adapter.py")
assert admin_spec and admin_spec.loader
admin = importlib.util.module_from_spec(admin_spec); sys.modules[admin_spec.name] = admin; admin_spec.loader.exec_module(admin)


# A newly created unit must be stopped before its definition disappears.
# Failure to stop is surfaced rather than silently removing live resources.
with tempfile.TemporaryDirectory(prefix="asr-dmr-rollback-units-") as tmp:
    units = ["asr-dmr-vocoder-test.service", "asr-dmr-mmdvm-test.service",
             "asr-dmr-analog-test.service", "asr-dmr-admin-test.service"]
    for unit in units:
        (Path(tmp) / unit).touch()
    calls = []
    def stop_runner(argv, **kwargs):
        assert (Path(tmp) / argv[-1]).is_file()
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "inactive\n", "")
    install.quiesce_new_services({"services": units}, stop_runner)
    assert [args[-1] for args in calls if args[1] == "disable"] == list(reversed(units))
    def busy_runner(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, "active\n", "")
    try:
        install.quiesce_new_services({"services": units}, busy_runner)
        raise AssertionError("Live unit was accepted as stopped")
    except install.InstallError:
        pass
print("DMR new-unit rollback quiescence ordering and refusal: PASS")


def put(root: Path, logical: str, data: str) -> Path:
    path = root / logical.lstrip("/"); path.parent.mkdir(parents=True, exist_ok=True); path.write_text(data); return path


def snapshot(root: Path):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*")
            if path.is_file() and "/backups/" not in str(path)}


def verify_tgif_handshake(proxy: Path):
    """Exercise the packaged proxy against a strict loopback master, no credentials or RF."""
    with tempfile.TemporaryDirectory() as health, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as master, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        master.bind(("127.0.0.1", 0))
        client.bind(("127.0.0.1", 0))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        env = {**os.environ, "TGIF_HOST": "127.0.0.1", "TGIF_PORT": str(master.getsockname()[1]),
               "LOCAL_PORT": str(port), "MMDVM_PORT": str(client.getsockname()[1]),
               "DMR_ID": "1234567", "DMR_NETWORK_ID": "123456769", "HEALTH_DIR": health,
               "DMR_ROSTER_FILE": "", "DMR_CONTROL_FILE": "", "DMR_EVIDENCE_FILE": ""}
        proc = subprocess.Popen([sys.executable, str(proxy)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            assert "proxy active" in proc.stdout.readline()
            ident = struct.pack(">I", 123456769)
            dest = ("127.0.0.1", port)
            marker = Path(health) / "tgif-health"
            master.settimeout(3)
            client.settimeout(3)
            client.sendto(b"RPTL" + ident, dest)
            data, addr = master.recvfrom(4096)
            assert data == b"RPTL" + ident
            master.sendto(b"RPTACK1234", addr)
            assert client.recv(4096) == b"RPTACK1234"
            client.sendto(b"RPTK" + ident + b"x" * 32, dest)
            assert master.recv(4096).startswith(b"RPTK")
            master.sendto(b"RPTACK" + ident, addr)
            assert client.recv(4096) == b"RPTACK" + ident
            master.settimeout(0.7)
            try:
                unexpected = master.recv(4096)
                raise AssertionError(f"premature upstream packet: {unexpected[:7]!r}")
            except socket.timeout:
                pass
            assert not marker.exists()
            client.sendto(b"RPTC" + ident + b" " * 294, dest)
            master.settimeout(3)
            assert master.recv(4096).startswith(b"RPTC")
            assert not marker.exists()
            master.sendto(b"RPTACK" + ident, addr)
            assert client.recv(4096) == b"RPTACK" + ident
            assert marker.exists()
            master.settimeout(8)
            assert master.recv(4096) == b"RPTPING" + ident
            master.sendto(b"MSTNAK", addr)
            assert client.recv(4096) == b"MSTNAK"
            assert not marker.exists()
        finally:
            proc.terminate()
            proc.wait(timeout=5)
    print("TGIF strict handshake, configured keepalive and health: PASS")


# A failed install must discard only the intent it created itself.
with tempfile.TemporaryDirectory(prefix="asr-dmr-intents-") as tmp:
    saved_root = install.lifecycle.CREATION_INTENT_ROOT
    install.lifecycle.CREATION_INTENT_ROOT = Path(tmp)
    saved_read = install.lifecycle.read_json_regular
    install.lifecycle.read_json_regular = lambda path, root_only=False: json.loads(Path(path).read_text())
    try:
        (Path(tmp) / "dmr_mine.json").write_text(json.dumps({"creationId": "a" * 32}))
        (Path(tmp) / "dmr_other.json").write_text(json.dumps({"creationId": "b" * 32}))
        install.CREATED_INTENTS[:] = [("dmr_mine", "a" * 32), ("dmr_other", "c" * 32), ("dmr_gone", "d" * 32)]
        install.discard_created_intents()
        assert not (Path(tmp) / "dmr_mine.json").exists(), "own stale intent kept"
        assert (Path(tmp) / "dmr_other.json").exists(), "foreign intent removed"
        assert install.CREATED_INTENTS == []
    finally:
        install.lifecycle.CREATION_INTENT_ROOT = saved_root
        install.lifecycle.read_json_regular = saved_read
print("failed install discards its own creation intent: PASS")

with tempfile.TemporaryDirectory(prefix="asr-dmr-log-dirs-") as tmp:
    log_root = Path(tmp) / "var/log"
    log_root.mkdir(parents=True, mode=0o755)
    log_root.chmod(0o755)
    log_root.parent.chmod(0o755)
    opts = {"owner_uid": os.getuid(), "bridge_uid": os.getuid() + 1, "bridge_gid": os.getgid()}
    old_umask = os.umask(0o077)
    try:
        install.prepare_shared_log_dirs(Path(tmp), **opts)
    finally:
        os.umask(old_umask)
    for name in ("mmdvm", "dvswitch"):
        assert (log_root / name).stat().st_mode & 0o777 == 0o775
    # Stock Ubuntu /var/log is 0775 root:syslog; a group-writable parent of another group stays unsafe.
    class _St:
        def __init__(self, mode, gid): self.st_mode, self.st_gid = mode, gid
    assert install.log_parent_mode_ok(_St(0o40755, 5))
    assert install.log_parent_mode_ok(_St(0o40775, 0))
    assert not install.log_parent_mode_ok(_St(0o40777, 0))
    assert not install.log_parent_mode_ok(_St(0o40775, 2**31 - 5))
    existing = log_root / "mmdvm"
    sentinel = existing / "existing.log"
    sentinel.write_text("preserve")
    install.prepare_shared_log_dirs(Path(tmp), **opts)
    assert sentinel.read_text() == "preserve"
    existing.chmod(0o755)
    try:
        install.prepare_shared_log_dirs(Path(tmp), **opts, owner_gid=os.getgid()+1)
        raise AssertionError("unwritable shared log directory accepted")
    except install.InstallError:
        assert existing.stat().st_mode & 0o777 == 0o755
    # Exact root-owned native digital installer default can be adapted
    # without touching any of the existing log entries.
    prior = sentinel.stat()
    install.prepare_shared_log_dirs(Path(tmp), **opts, owner_gid=os.getgid())
    assert existing.stat().st_mode & 0o7777 == 0o1775
    assert (sentinel.stat().st_uid, sentinel.stat().st_gid, sentinel.stat().st_mode,
            sentinel.stat().st_mtime_ns) == (prior.st_uid, prior.st_gid, prior.st_mode, prior.st_mtime_ns)
    assert sentinel.read_text() == "preserve"
    (log_root / "dvswitch").rmdir()
    (log_root / "dvswitch").symlink_to(existing, target_is_directory=True)
    try:
        install.prepare_shared_log_dirs(Path(tmp), **opts)
        raise AssertionError("symlink shared log directory accepted")
    except install.InstallError:
        assert sentinel.read_text() == "preserve"

with tempfile.TemporaryDirectory(prefix="asr-dmr-inactive-doorway-") as tmp:
    rpt = Path(tmp) / "rpt.conf"
    rpt.write_text("[1999] ; existing P25 transport\n")
    rpt.chmod(0o644)
    creation = "a" * 32
    assert install.owned_rpt_block(rpt, "dmr_tgif_net", creation, inactive_net=True) is None
    rpt.write_text(f"; BEGIN ASR BRIDGE dmr_tgif_net {creation}\n[1999]\n; END ASR BRIDGE dmr_tgif_net {creation}\n")
    try:
        install.owned_rpt_block(rpt, "dmr_tgif_net", creation, inactive_net=True)
        raise AssertionError("inactive DMR claimed the shared doorway")
    except install.InstallError:
        pass

assert install.managed_rpt_owner((123, 456), 0o640, 123) == (0, 456)
assert install.managed_rpt_owner((0, 456), 0o644, 123) == (0, 456)
for owner, mode in (((999, 456), 0o644), ((123, 456), 0o666), ((123, 456), 0o664)):
    try:
        install.managed_rpt_owner(owner, mode, 123)
        raise AssertionError("unsafe rpt.conf metadata accepted")
    except install.InstallError:
        pass

# Docker: rpt.conf belongs to the Asterisk container's account, which has no
# user on the host. The full install runs in asr-dmr-install-layouts-docker-self-test.py.
with tempfile.TemporaryDirectory(prefix="asr-dmr-container-doorway-") as tmp:
    from types import SimpleNamespace
    config_dir = Path(tmp) / "asterisk"; config_dir.mkdir(mode=0o755)
    rpt = config_dir / "rpt.conf"
    creation = "c" * 32
    rpt.write_text(f"; BEGIN ASR BRIDGE dmr_qa {creation}\n[1001]\n; END ASR BRIDGE dmr_qa {creation}\n")
    rpt.chmod(0o644)
    assert install.container_rpt_owner(rpt) == (rpt.stat().st_uid, rpt.stat().st_gid)
    for target, unsafe, safe in ((rpt, 0o646, 0o644), (rpt, 0o664, 0o644)):
        target.chmod(unsafe)
        try:
            install.container_rpt_owner(rpt)
            raise AssertionError("unsafe container rpt.conf accepted")
        except install.InstallError:
            pass
        target.chmod(safe)
    original_backend = install.container_backend
    fake = SimpleNamespace(map_path=lambda _root, logical: config_dir / Path(logical).name)
    try:
        install.container_backend = lambda: None
        assert install.host_root_map() == install.lifecycle.RootMap()
        install.container_backend = lambda: fake
        mapped = install.host_root_map()
        assert mapped.path(Path(install.planner.RPT)) == rpt and mapped.root == Path("/")
        assert install.owned_rpt_block(rpt, "dmr_qa", creation, inactive_net=False) is not None
        if os.geteuid() != 0:
            install.container_backend = lambda: None
            try:
                install.owned_rpt_block(rpt, "dmr_qa", creation, inactive_net=False)
                raise AssertionError("standard node accepted a doorway not owned by root")
            except install.lifecycle.LifecycleError:
                pass
    finally:
        install.container_backend = original_backend
# A failed Docker install must be able to stop and clear only its own new units.
adapter = install.load("dmr_test_container_systemctl", "asr-container-systemctl.py")
unit = "asr-dmr-mmdvm-qa_dmr.service"
ran = []
adapter.backend = lambda: SimpleNamespace(load_profile=lambda: object())
real_run, real_argv = adapter.subprocess.run, sys.argv
try:
    adapter.subprocess.run = lambda argv, **_: ran.append(argv) or SimpleNamespace(returncode=0)
    for args, allowed in ((["reset-failed", unit], True), (["show", "-p", "ActiveState", "--value", unit], True),
                          (["reset-failed"], False), (["reset-failed", "docker.service"], False),
                          (["reset-failed", unit, "asr-dmr-admin-qa_dmr.service"], False), (["stop", unit], False),
                          (["show", "-p", "ActiveState", "--value", "docker.service"], False),
                          (["show", "-p", "Environment", "--value", unit], False)):
        ran.clear()
        sys.argv = ["systemctl", *args]
        try:
            adapter.main()
        except SystemExit:
            pass
        assert ran == ([["/usr/bin/systemctl", *args]] if allowed else []), args
finally:
    adapter.subprocess.run, sys.argv = real_run, real_argv
print("DMR Docker doorway ownership and path mapping: PASS")

with tempfile.TemporaryDirectory(prefix="asr-direct-dmr-test-") as temporary:
    root = Path(temporary)
    put(root, install.planner.CONFIG, json.dumps({"node": "623123", "bridges": []}) + "\n")
    put(root, install.planner.RPT, "[nodes]\n623123 = radio@127.0.0.1/623123,NONE\n[623123]\n")
    put(root, install.planner.MODULES, "load = app_rpt.so\n")
    put(root, "/etc/asterisk/iax.conf", "[general]\nbindport=4574\n")
    stage = root / "stage"; stage.mkdir()
    for name in ("Analog_Bridge", "MMDVM_Bridge", "md380-emu", "qemu-arm-static"):
        (stage / name).write_bytes((name + "\n").encode())
    install.sources.verify = lambda *_args, **_kwargs: {"ok": True}
    settings = install.planner.DmrSettings(
        "dmr_johnny2", "N1YKT", 3205161, 42450, bridge_node=1001,
        tgif_essid=3, timeslot=2, color_code=1, dmr_to_asl_gain_db=5,
        asl_to_dmr_gain_db=-4,
        title="TGIF DMR 42450",
    )
    # Collision with an inactive managed DMR bridge must fail before apply.
    # Deterministic CRC port allocation can collide for different bridge IDs.
    collision_id = next(name for i in range(10000)
                        if (name := f"dmr_collision_{i}") != settings.bridge_id
                        and install.planner.port_block(name) == install.planner.port_block(settings.bridge_id))
    record_dir = root / install.planner.STATE.lstrip("/")
    record_dir.mkdir(parents=True, exist_ok=True)
    conflict_record = record_dir / f"{collision_id}.json"
    conflict_record.write_text(json.dumps({"bridgeType": "dmr", "ports": install.planner.port_block(collision_id)}))
    try:
        install.planner.plan(root, settings)
        raise AssertionError("inactive managed DMR port collision was accepted")
    except install.planner.PlanError as error:
        assert "conflicts with managed bridge" in str(error)
    conflict_record.unlink()
    plan = install.planner.plan(root, settings)
    assert plan["dmrNetworkId"] == 320516103 and plan["ports"]["usrp_rx"] == 23160
    assert plan["ports"]["mmdvm_local"] == 23164
    assert plan["ports"]["mmdvm_remote"] == 23165
    assert plan["ports"]["emulator"] == 23170
    assert len(set(plan["ports"].values())) == len(plan["ports"])
    assert abs(plan["gains"]["dmrToAsl"] - 1.7783) < 0.0001
    assert abs(plan["gains"]["aslToDmr"] - 10 ** (-4 / 20)) < 0.0001
    for invalid in (True, False, float('nan'), float('inf'), -20.01, 12.01):
        for key in ('dmr_to_asl_gain_db', 'asl_to_dmr_gain_db'):
            try:
                install.planner.validate(install.planner.DmrSettings(**{
                    **settings.__dict__, key: invalid}))
                raise AssertionError(f'invalid DMR gain {key}={invalid!r} accepted')
            except install.planner.PlanError:
                pass
    # Validate 25 independent asymmetrical settings against the actual
    # Analog_Bridge renderer while keeping Johnny2's +5 dB fixture intact.
    for i in range(25):
        incoming, outgoing = -20 + i * 1.25, 12 - i * 1.25
        gain_settings = install.planner.DmrSettings(**{
            **settings.__dict__, 'dmr_to_asl_gain_db': incoming,
            'asl_to_dmr_gain_db': outgoing})
        gain_plan = install.planner.plan(root, gain_settings)
        gain_ini = install.renderer.analog_ini(gain_plan)
        assert f'usrpGain={10 ** (incoming / 20):.4f}\n' in gain_ini
        assert f'tlvGain={10 ** (outgoing / 20):.4f}\n' in gain_ini
        assert 'usrpAudio=AUDIO_USE_GAIN' in gain_ini
        assert 'tlvAudio=AUDIO_USE_GAIN' in gain_ini
    rendered = install.renderer.mmdvm_template(plan)
    assert "Address=127.0.0.1" in rendered and "Slot2=1" in rendered
    assert "Port=23164" in rendered and "Local=23165" in rendered
    # Reproduce the legacy directory-only manifest failure without running
    # live services. Fresh installs must register every dedicated output,
    # including nested directory provenance, and preserve unknown content.
    with tempfile.TemporaryDirectory(prefix="asr-dmr-owned-removal-") as owned_tmp:
        owned_root = Path(owned_tmp)
        mapping = install.lifecycle.RootMap(owned_root)
        creation = "1" * 32
        outputs = install.file_spec(plan, stage, "fixture-only-secret", creation)
        manifest_entries = install.dedicated_ownership(plan, outputs)
        logical_base = Path(plan["resources"]["root"])
        dedicated = mapping.path(logical_base)
        for logical, (data, mode) in outputs.items():
            if logical_base not in Path(logical).parents:
                continue
            target = mapping.path(Path(logical))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)
        registered = {entry["path"] for entry in manifest_entries if entry["kind"] == "file"}
        generated = {logical for logical in outputs if logical_base in Path(logical).parents
                     and not logical.endswith("/.asr-bridge-owner.json")}
        assert registered == generated
        marked = [entry for entry in manifest_entries if entry["kind"] == "directory"]
        assert {Path(e["path"]).name for e in marked} >= {"admin", "analog", "mmdvm", "secrets", "vocoder"}
        # Use the actual cleanup implementation with no real systemctl or
        # Asterisk calls, and an absent doorway matching completed cleanup.
        rpt = mapping.path(Path(install.planner.RPT))
        rpt.parent.mkdir(parents=True)
        rpt.write_text("[623123]\n")
        manifest = {"bridgeId": settings.bridge_id, "creationId": creation,
                    "mainNode": "623123", "bridgeNode": "1001",
                    "mode": "dmr", "role": "standard", "units": [],
                    "asteriskBlocks": [{"path": install.planner.RPT, "sha256": "0"*64}],
                    "ownedPaths": manifest_entries}
        # A linked parent directory must not stand in for the registered one.
        proof = dict(manifest, asteriskBlocks=[])
        for relaxed in (False, True):
            install.lifecycle.verify_created_resources(proof, mapping, content_may_change=relaxed)
            moved = owned_root / "moved-mmdvm"
            (dedicated / "mmdvm").rename(moved)
            (dedicated / "mmdvm").symlink_to(moved, target_is_directory=True)
            try:
                install.lifecycle.verify_created_resources(proof, mapping, content_may_change=relaxed)
                raise AssertionError("linked bridge directory accepted")
            except install.lifecycle.LifecycleError:
                pass
            (dedicated / "mmdvm").unlink()
            moved.rename(dedicated / "mmdvm")
        # A confirmed edit may replace generated credential bytes, but must
        # refuse to legitimize arbitrary edits or a substituted directory.
        assert install.validate_owned_edit(owned_root, manifest, plan, outputs)
        password_path = dedicated / "secrets" / "master-password"
        old_password = password_path.read_bytes()
        password_path.write_bytes(b"unregistered-change")
        try:
            install.validate_owned_edit(owned_root, manifest, plan, outputs)
            raise AssertionError("out-of-band credential change accepted")
        except install.InstallError:
            pass
        password_path.write_bytes(old_password)
        edited_outputs = install.file_spec(plan, stage, "replacement-fixture-key", creation)
        assert install.validate_owned_edit(owned_root, manifest, plan, edited_outputs)
        for logical, (data, mode) in edited_outputs.items():
            if logical_base in Path(logical).parents:
                target = mapping.path(Path(logical))
                target.write_bytes(data)
                target.chmod(mode)
        manifest["ownedPaths"] = install.dedicated_ownership(plan, edited_outputs)
        # A valid old installation record must be retired; unrelated or
        # ambiguous records must survive a cleanup attempt.
        record = mapping.path(install.lifecycle.STATE_ROOT / "bridge-setup/installations" / (settings.bridge_id + ".json"))
        record.parent.mkdir(parents=True)
        rec = {"bridgeType": "dmr", "architecture": "direct-dvswitch",
               "bridgeId": settings.bridge_id, "creationId": creation,
               "role": "standard", "bridgeNode": 1001, "lifecycleOwned": True}
        record.write_text(json.dumps(dict(rec, creationId="2"*32)))
        try:
            install.lifecycle.retire_dmr_installation_record(manifest, mapping)
            raise AssertionError("unrelated installation record was removed")
        except install.lifecycle.LifecycleError:
            assert record.exists()
        record.write_text(json.dumps(rec))
        def runner(argv):
            return subprocess.CompletedProcess(argv, 0, "", "")
        unknown = dedicated / "mmdvm" / "operator-sentinel"
        unknown.write_text("do not remove")
        first = install.lifecycle.cleanup_manifest(manifest, root_map=mapping, runner=runner)
        assert not first["ok"] and unknown.read_text() == "do not remove"
        assert not (dedicated / "mmdvm" / "MMDVM_Bridge").exists()
        unknown.unlink()
        retry = install.lifecycle.cleanup_manifest(manifest, root_map=mapping, runner=runner)
        assert retry["ok"] and not dedicated.exists(), retry
        install.lifecycle.retire_dmr_installation_record(manifest, mapping)
        assert not record.exists()
        # Completed-deletion tombstone is consumed only by a confirmed
        # reinstall, and journal recovery must restore it on interruption.
        tomb = mapping.path(install.lifecycle.TOMBSTONE_ROOT / (settings.bridge_id + ".json"))
        tomb.parent.mkdir(parents=True)
        tomb.write_text(json.dumps({"schema":1,"bridgeId":settings.bridge_id,
                                    "creationId":creation,"manifestDigest":"a"*64,
                                    "deletedAt":1786500000}))
        tomb.chmod(0o600)
        saved = install.reinstall_tombstone(tomb, settings.bridge_id, root_only=False)
        assert saved == tomb.read_bytes()
        try:
            install.reinstall_tombstone(tomb, "another_bridge", root_only=False)
            raise AssertionError("unrelated tombstone accepted")
        except install.InstallError:
            pass
        for parent in (owned_root / "var", owned_root / "var/lib",
                       owned_root / "var/lib/allscan-reimagined",
                       owned_root / "var/lib/allscan-reimagined/bridge-setup"):
            parent.chmod(0o755)
        journal_module = install.load("dmr_reinstall_test_journal", "asr-native-install-journal.py")
        logical = "/" + str(tomb.relative_to(owned_root))
        journal = journal_module.Journal.prepare(owned_root, "dmr", settings.bridge_id, {logical:None})
        journal.remove(logical)
        assert not tomb.exists()
        journal.recover()
        assert tomb.read_bytes() == saved and tomb.stat().st_mode & 0o777 == 0o600
        journal = journal_module.Journal.prepare(owned_root, "dmr", settings.bridge_id, {logical:None})
        journal.remove(logical)
        journal.commit()
        assert not tomb.exists()
    print("DMR generated ownership, authorized edit, nested cleanup, record retirement and tombstone rollback: PASS")
    original = snapshot(root)
    try:
        install.install(root, settings, stage, "test-hotspot-key", expected_digest=plan["digest"], fail_after=4)
        raise AssertionError("injected apply failure was accepted")
    except install.InstallError as error:
        assert "injected" in str(error)
    assert {k: v for k, v in snapshot(root).items() if not k.startswith("var/lib/")} == original
    assert not (root / "opt/allscan-reimagined-bridges/dmr_johnny2").exists()
    backup_dirs = list((root / "var/lib/allscan-reimagined/bridge-setup/backups").iterdir())
    assert len(backup_dirs) == 1
    backup = backup_dirs[0]
    assert backup.stat().st_mode & 0o777 == 0o700
    preimages = json.loads((backup / "manifest.json").read_bytes())
    for logical, entry in preimages.items():
        if entry["existed"]:
            slot = backup / entry["backup"]
            assert slot.read_bytes() == original[logical.lstrip("/")]
            assert slot.stat().st_mode & 0o777 == 0o600
            assert hashlib.sha256(slot.read_bytes()).hexdigest() == entry["sha256"]
            assert entry["mode"] == (root / logical.lstrip("/")).stat().st_mode & 0o777
        else:
            assert entry["sha256"] is None and "backup" not in entry
    plan = install.planner.plan(root, settings)
    result = install.install(root, settings, stage, "test-hotspot-key", expected_digest=plan["digest"])
    assert result["dmrNetworkId"] == "320516103"
    assert "1001 = radio@127.0.0.1:4574/1001,NONE" in (root / install.planner.RPT.lstrip("/")).read_text()
    config = json.loads((root / install.planner.CONFIG.lstrip("/")).read_text())
    bridge = config["bridges"][0]
    assert bridge["backendMode"] == "managed" and bridge["architecture"] == "direct-dvswitch"
    assert bridge["dmrTimeslot"] == 2 and bridge["dmrToAslGainDb"] == 5.0
    assert bridge["aslToDmrGainDb"] == -4.0
    assert "test-hotspot-key" not in json.dumps(config)
    installed_proxy = root / "opt/allscan-reimagined-bridges/dmr_johnny2/mmdvm/asr-tgif-dmr-proxy.py"
    active_source = installed_proxy.read_text()
    assert all(token in active_source for token in
               ("TGIF_TARGET_FILE", "banned_callsigns", "dmr-local-media-v1", "admin_media_allowed"))
    subprocess.run([sys.executable, str(installed_proxy), "--self-test"],
                   check=True, capture_output=True, text=True)
    verify_tgif_handshake(installed_proxy)
    staged_relay = root / "opt/allscan-reimagined-bridges/dmr_johnny2/mmdvm/asr-tgif-standalone-relay.py"
    assert staged_relay.is_file() and "dmr-local-media-v1" in staged_relay.read_text()
    assert "asr-tgif-dmr-proxy.py" in (root / "opt/allscan-reimagined-bridges/dmr_johnny2/mmdvm/run-mmdvm.sh").read_text()
    run_script = (root / "opt/allscan-reimagined-bridges/dmr_johnny2/mmdvm/run-mmdvm.sh").read_text()
    assert "asr-tgif-dmr-proxy.py" in run_script
    assert "DMR_EVIDENCE_FILE" in run_script
    admin_unit = (root / "etc/systemd/system/asr-dmr-admin-dmr_johnny2.service").read_text()
    assert "Group=asr-bridge" in admin_unit
    assert "After=asr-dmr-mmdvm-dmr_johnny2.service" in admin_unit
    assert "PartOf=asr-dmr-mmdvm-dmr_johnny2.service" in admin_unit
    media_unit = (root / "etc/systemd/system/asr-dmr-mmdvm-dmr_johnny2.service").read_text()
    assert "Type=exec\n" in media_unit
    assert "RuntimeDirectoryPreserve=restart" in media_unit
    bridge["manualDisconnect"] = True
    bridge["fixedBridgeRecovery"] = False
    (root / install.planner.CONFIG.lstrip("/")).write_text(json.dumps(config))
    changed = install.planner.DmrSettings(**{**settings.__dict__, "dmr_to_asl_gain_db": 3.0})
    edit_plan = install.planner.plan(root, changed)
    edited = install.install(root, changed, stage, "replacement-key", expected_digest=edit_plan["digest"])
    assert edited["changedFiles"] > 0
    updated_config = json.loads((root / install.planner.CONFIG.lstrip("/")).read_text())
    assert updated_config["bridges"][0]["dmrToAslGainDb"] == 3.0
    assert updated_config["bridges"][0]["manualDisconnect"] is True
    assert updated_config["bridges"][0]["fixedBridgeRecovery"] is False
    assert updated_config["bridges"][0]["aslToDmrGainDb"] == -4.0
    secret = root / "opt/allscan-reimagined-bridges/dmr_johnny2/secrets/master-password"
    assert secret.read_text() == "replacement-key\n"
    assert secret.stat().st_mode & 0o777 == 0o640
    try:
        install.planner.validate(install.planner.DmrSettings("bad", "N1YKT", 314133, 42450, tgif_essid=3))
        raise AssertionError("repeater ID accepted an ESSID")
    except install.planner.PlanError:
        pass

    admin_runtime = root / "admin-runtime"; admin_runtime.mkdir()
    roster = admin_runtime / "dmr-clients.json"
    control = admin_runtime / "dmr-admin.json"
    enforcement = admin_runtime / "dmr-admin-enforcement.json"
    roster.write_text(json.dumps({"clients": [
        {"dmrid": "3205161", "callsign": "N1YKT"},
        {"dmrid": "314133", "callsign": "W7ABC"},
    ]}) + "\n")
    control.write_text(json.dumps({"policy_digest": "0" * 64, "banned_ids": [],
        "banned_callsigns": [], "banned_prefixes": [], "banned_clients": {},
        "kicked_ids": {}, "kick_tokens": {}}) + "\n")
    capabilities = admin.capability("dmr_johnny2", "0" * 64, enforcement)
    assert capabilities["listClients"] is True
    assert capabilities["kickClient"] is False
    enforcement.write_text(json.dumps({"schema": 1, "contract": "dmr-local-media-v1",
        "heartbeatEpoch": int(time.time()) - 6, "appliedPolicyDigest": "0" * 64}) + "\n")
    capabilities = admin.capability("dmr_johnny2", "0" * 64, enforcement)
    assert capabilities["healthy"] is False and capabilities["kickClient"] is False
    enforcement.write_text(json.dumps({"schema": 1, "contract": "dmr-local-media-v1",
        "heartbeatEpoch": int(time.time()), "appliedPolicyDigest": "0" * 64,
        "kickHoldSeconds": 300, "appliedKicks": {}}) + "\n")
    capabilities = admin.capability("dmr_johnny2", "0" * 64, enforcement)
    assert capabilities["kickClient"] is True
    assert capabilities["kickContract"] == "disconnect-hold-v1"
    assert capabilities["kickHoldSeconds"] == 300 and capabilities["kickAllowsImmediateReconnect"] is False
    assert capabilities["banClient"] is True and capabilities["unbanClient"] is True
    assert capabilities["banContract"] == "global-timed-v1"
    active = admin.active_policy_rules({"rules": [], "timedBans": {
        "N1YKT": {"expiresAt": int(time.time()) - 1},
        "W7ABC": {"expiresAt": int(time.time()) + 60},
    }})
    assert active == ["W7ABC"], "expired timed Ban remained in active DMR policy"
    stop = threading.Event()
    def relay_evidence():
        while not stop.is_set():
            payload = json.loads(control.read_text()) if control.is_file() else {}
            tokens = payload.get("kick_tokens", {})
            digest = payload.get("policy_digest", "")
            proof = {"schema": 1, "contract": "dmr-local-media-v1",
                     "heartbeatEpoch": int(time.time()), "appliedPolicyDigest": digest,
                     "kickHoldSeconds": 300, "appliedKicks": dict(tokens)}
            enforcement.write_text(json.dumps(proof) + "\n")
            time.sleep(.01)
    worker = threading.Thread(target=relay_evidence, daemon=True); worker.start()
    assert admin.kick("N1YKT", "3205161", roster, control, enforcement, "a" * 32) == 1
    control_payload = json.loads(control.read_text())
    assert "3205161" in control_payload["kicked_ids"]
    assert [row["callsign"] for row in admin.current_rows(roster)] == ["N1YKT", "W7ABC"]
    try:
        admin.kick("N1YKT", "3205161", roster, control, enforcement, "b" * 32)
    finally:
        pass
    for wrong_identity, wrong_id in (("N1YKT", "314133"), ("W7ABC", "3205161"), ("N1YKT", "")):
        try:
            admin.kick(wrong_identity, wrong_id, roster, control, enforcement, "c" * 32)
            raise AssertionError("mismatched DMR Kick identity was accepted")
        except ValueError:
            pass
    policy_digest = "1" * 64
    assert admin.apply_policy(control, {"digest": policy_digest,
        "rules": ["314133", "N1YKT", "BADGUY", "SPAM*"]}, enforcement, roster) == policy_digest
    stop.set(); worker.join(timeout=1)
    control_payload = json.loads(control.read_text())
    assert control_payload["banned_ids"] == [314133, 3205161]
    assert control_payload["banned_clients"] == {"3205161": "N1YKT"}
    assert control_payload["banned_callsigns"] == ["BADGUY", "N1YKT"]
    assert control_payload["banned_prefixes"] == ["SPAM"]

    # Upgrade a pre-evidence control file without losing active enforcement.
    control.write_text(json.dumps({"banned_ids": [314133],
        "kicked_ids": {"3205161": int(time.time())}}) + "\n")
    enforcement.write_text(json.dumps({"schema": 1, "contract": "dmr-local-media-v1",
        "heartbeatEpoch": int(time.time()), "appliedPolicyDigest": "0" * 64}) + "\n")
    manifest_runtime = admin_runtime / "manifest"
    class StopAdapterLoop(Exception):
        pass
    original_sleep = admin.time.sleep
    def stop_adapter_loop(_seconds):
        raise StopAdapterLoop()
    admin.time.sleep = stop_adapter_loop
    try:
        try:
            admin.run("dmr_johnny2", roster, control, manifest_runtime, "2" * 32)
        except StopAdapterLoop:
            pass
    finally:
        admin.time.sleep = original_sleep
    capability_path = manifest_runtime / "capabilities.json"
    assert capability_path.is_file()
    assert manifest_runtime.stat().st_mode & 0o777 == 0o755
    assert capability_path.stat().st_mode & 0o777 == 0o644
    upgraded_caps = json.loads(capability_path.read_text())
    # A relay that predates the Kick hold keeps Ban but must not offer Kick.
    assert upgraded_caps["banClient"] is True and upgraded_caps["kickClient"] is False
    upgraded_control = json.loads(control.read_text())
    assert upgraded_control["banned_ids"] == [314133]
    assert "3205161" in upgraded_control["kicked_ids"]
    assert upgraded_control["policy_digest"] == "0" * 64
    assert upgraded_control["kick_tokens"] == {} and upgraded_control["banned_clients"] == {}

# Restarting a crash-looping bridge must clear systemd's start limit first,
# otherwise the install fails with "Start request repeated too quickly".
calls = []
real_sub_run = install.subprocess.run
install.subprocess.run = lambda argv, **_: calls.append(list(argv)) or subprocess.CompletedProcess(argv, 0, "", "")
try:
    install.restart_service("asr-dmr-analog-test.service")
    assert calls == [["systemctl", "reset-failed", "asr-dmr-analog-test.service"],
                     ["systemctl", "restart", "asr-dmr-analog-test.service"]], calls
finally:
    install.subprocess.run = real_sub_run

print("direct DMR managed install/edit/rollback/Kick/Ban: PASS")
