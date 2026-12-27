#!/usr/bin/env python3
"""Temp-only regression tests for the installer's release swap rollback."""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


class InjectedFailure(RuntimeError):
    pass


def remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def inject(step: str, failure_step: str | None) -> None:
    if step == failure_step:
        raise InjectedFailure(step)


def marker(path: Path) -> str:
    return (path / "marker.txt").read_text(encoding="utf-8").strip()


def exercise_release_swap(
    root: Path,
    *,
    initial_version: str | None,
    new_version: str,
    failure_step: str | None,
) -> None:
    releases = root / "releases"
    releases.mkdir()
    current = root / "current"
    initial_release: Path | None = None
    if initial_version is not None:
        initial_release = releases / initial_version
        initial_release.mkdir()
        (initial_release / "marker.txt").write_text("old\n", encoding="utf-8")
        current.symlink_to(initial_release)

    release_dir = releases / new_version
    stage = releases / f"{new_version}.new.test"
    stage.mkdir()
    (stage / "marker.txt").write_text("new\n", encoding="utf-8")
    previous = releases / f"{new_version}.previous.test"

    captured_target = current.resolve(strict=True) if current.exists() else None
    previous_armed = False
    release_replaced = False
    link_restore_armed = False
    failed = False

    try:
        if release_dir.is_dir():
            release_dir.rename(previous)
            previous_armed = True
        inject("after_previous_move", failure_step)

        # The shell installer arms release cleanup before the stage rename.
        release_replaced = True
        inject("before_release_install", failure_step)
        stage.rename(release_dir)
        inject("after_release_install", failure_step)

        # The shell installer arms current-link restoration before `ln -sfn`.
        link_restore_armed = True
        if current.is_symlink() or current.exists():
            current.unlink()
        inject("during_current_link_swap", failure_step)
        current.symlink_to(release_dir)
        inject("after_current_link_swap", failure_step)
    except InjectedFailure:
        failed = True
        if stage.exists():
            shutil.rmtree(stage)
        if release_replaced and release_dir.exists():
            shutil.rmtree(release_dir)
        if previous_armed and previous.exists():
            if release_dir.exists():
                shutil.rmtree(release_dir)
            previous.rename(release_dir)
        if link_restore_armed:
            if current.is_symlink() or current.exists():
                current.unlink()
            if captured_target is not None and captured_target.is_dir():
                current.symlink_to(captured_target)

    if failure_step is None:
        assert not failed
        assert current.resolve(strict=True) == release_dir.resolve(strict=True)
        assert marker(release_dir) == "new"
        if previous.exists():
            shutil.rmtree(previous)
        return

    assert failed, f"failure step was not reached: {failure_step}"
    if initial_release is None:
        assert not current.exists() and not current.is_symlink()
        assert not release_dir.exists()
    else:
        expected = releases / initial_version
        assert expected.is_dir()
        assert current.resolve(strict=True) == expected.resolve(strict=True)
        assert marker(expected) == "old"


def assert_installer_order(installer: Path) -> None:
    text = installer.read_text(encoding="utf-8")
    capture = text.index(
        "CURRENT_LINK_PREVIOUS=$(readlink -f /opt/allscan-reimagined/current"
    )
    move_previous = text.index('mv "$RELEASE_DIR" "$RELEASE_PREVIOUS"')
    arm_previous = text.index("RELEASE_PREVIOUS_ARMED=1", move_previous)
    arm_release = text.index("RELEASE_REPLACED=1", move_previous)
    install_release = text.index('mv "$RELEASE_STAGE" "$RELEASE_DIR"', move_previous)
    arm_link = text.index("CURRENT_LINK_CHANGED=1", install_release)
    swap_link = text.index(
        'ln -sfn "$RELEASE_DIR" /opt/allscan-reimagined/current', install_release
    )
    assert capture < move_previous
    assert move_previous < arm_previous < arm_release < install_release
    assert install_release < arm_link < swap_link
    assert (
        'if [ "$RELEASE_PREVIOUS_ARMED" -eq 1 ] && '
        '[ -d "$RELEASE_PREVIOUS" ]; then'
    ) in text
    assert "trap 'rollback_on_error 130' INT TERM" in text
    disarm = text.index("trap - ERR INT TERM", swap_link)
    cleanup = text.index('rm -rf "$RELEASE_PREVIOUS"', swap_link)
    assert disarm < cleanup
    assert 'mv "$WEB_ROOT/allscan-old" "$ALLSCAN_OLD_BACKUP"' in text
    assert "station-map-cache.json" in text
    assert '--exclude="$BACKUP_WEB_NAME/astdb.txt.*"' in text
    assert 'if [ "$ASR_WEB_WAS_PRESENT" -eq 0 ]; then' in text
    assert '--exclude="$BACKUP_WEB_NAME/astdb.txt"' in text
    assert "restore_reapply_unit_states" in text
    assert "restore_prior_reapply_units" in text
    assert "backup_bridge_owned_units" in text
    assert "restore_bridge_owned_units" in text
    assert "/var/lib/allscan-reimagined/bridge-setup/installations" in text
    assert 'payload.get("ownedFiles", [])' in text
    assert 'path.parent == unit_dir and unit_name.fullmatch(path.name)' in text
    assert "PRIOR_ASR_CAN_REAPPLY=1" in text
    assert "PRIOR_ASR_WIRING_VALID=1" in text
    assert '"$BACKUP_DIR/runtime/systemd"' in text
    assert "allscan-reimagined-reapply.path" in text
    assert "allscan-reimagined-reapply.timer" in text
    assert "allscan-reimagined-reapply-delayed.timer" in text
    assert "OnActiveSec=3s" in text
    assert "allscan-reimagined-ysf-net-live.service" in text
    assert "allscan-reimagined-ysf-bridge-control" in text
    assert 'php "$RELEASE_DIR/scripts/asr-bridge-clients.php" --self-test' in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-ysf-bridge-control.py" --self-test' in text
    assert 'php "$RELEASE_DIR/scripts/asr-settings-bridge-self-test.php"' in text
    assert 'php "$RELEASE_DIR/scripts/asr-echolink-self-test.php"' in text
    assert 'php -l "$ASR_WEB_DIR/astapi/AMI.php"' in text
    assert 'php -l "$ASR_WEB_DIR/astapi/asrAmiGuard.php"' in text
    assert 'php -l "$ASR_WEB_DIR/astapi/cmd.php"' in text
    assert 'php -l "$ASR_WEB_DIR/astapi/asrEchoLink.php"' in text
    assert 'php -l "$ASR_WEB_DIR/include/asrBridgeStatus.php"' in text
    assert 'php "$RELEASE_DIR/scripts/asr-bridge-status-privacy-self-test.php"' in text
    assert 'sh -n /usr/local/sbin/allscan-reimagined-asterisk-read' in text
    assert 'allscan-reimagined-asterisk-read --self-test' in text
    assert 'validate_command "restricted EchoLink reader access"' not in text
    assert 'scripts/asr-asterisk-read.sh:/usr/local/sbin/allscan-reimagined-asterisk-read' in text
    assert 'scripts/asr-reboot-helper.sh:/usr/local/sbin/allscan-reimagined-reboot' in text
    assert 'install -o root -g root -m 755 "$RELEASE_DIR/scripts/asr-rollback.py" /usr/local/sbin/allscan-reimagined-rollback' in text
    assert "allscan-reimagined-rollback@.service" in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-rollback.py" self-test' in text
    assert text.count("restore-webroot-links") == 2
    assert 'python3 "$RELEASE_DIR/scripts/asr-p25-bridge-control.py" self-test' in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-nxdn-bridge-control.py" self-test' in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-m17-bridge-control.py" --self-test' in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-m17-usrp-connector.py" --self-test' in text
    assert "allscan-reimagined-m17-bridge@.service" in text
    assert "allscan-reimagined-p25-bridge-status.service" in text
    assert "allscan-reimagined-nxdn-bridge-status.service" in text
    assert "allscan-reimagined-fixed-bridge-recovery.service" in text
    assert "allscan-reimagined-fixed-bridge-recovery.timer" in text
    assert "FIXED_RECOVERY_TIMER_WAS_ENABLED" in text
    assert "FIXED_RECOVERY_TIMER_WAS_ACTIVE" in text
    assert "allscan-reimagined-fixed-bridge-recovery.timer 2>/dev/null" in text
    for unit in (
        "allscan-reimagined-reapply.path",
        "allscan-reimagined-reapply.timer",
    ):
        assert f"systemctl is-enabled --quiet {unit} 2>/dev/null" in text
        assert f"systemctl is-active --quiet {unit} 2>/dev/null" in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-fixed-bridge-recovery.py" --self-test' in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-bridge-lifecycle.py" self-test' in text
    assert 'python3 "$RELEASE_DIR/scripts/asr-startup-bridge-summary.py" --self-test' in text
    assert "allscan-reimagined-startup-bridge-summary.service" in text
    assert "allscan-reimagined-standard-bridge-status.service" in text
    assert "scripts/asr_bridge_status.py:/usr/local/sbin/allscan-reimagined-standard-bridge-status" in text
    assert "/usr/local/sbin/asr_bridge_status.py" in text
    standard_active_check = text.index(
        'validate_command "configured Standard Bridge status service is active"'
    )
    dmr_net_active_check = text.index(
        'validate_command "configured DMR Net live service is active"'
    )
    assert standard_active_check < dmr_net_active_check
    standard_active_condition = text.rfind(
        "if python3 - /etc/allscan-reimagined/config.json <<'PY'",
        0,
        standard_active_check,
    )
    assert standard_active_condition >= 0
    standard_active_block = text[standard_active_condition:standard_active_check]
    assert 'item.get("cardType", "standard") == "standard"' in standard_active_block
    assert '.startswith(("dmr", "ysf", "p25", "nxdn", "m17"))' in standard_active_block
    assert "allscan-reimagined-bridge-lifecycle" in text
    assert "remove_asr_managed_wiring" in text
    assert "allscan-reimagined-friendly-names.conf" in text
    assert (
        'if [ "$PRIOR_ASR_WIRING_VALID" -eq 1 ]; then\n'
        "      restore_prior_reapply_units"
    ) in text
    assert "Removed orphaned ASR persistence wiring" in text
    state_capture = text.index("REAPPLY_STATES_CAPTURED=1")
    backup_creation = text.index('install -d -o root -g root -m 700 "$BACKUP_DIR"')
    assert state_capture < backup_creation
    assert 'if [ "$CHANGES_STARTED" -eq 1 ]; then\n    remove_asr_managed_wiring' in text
    remove_start = text.index("remove_asr_managed_wiring()")
    remove_end = text.index("restore_reapply_unit_states()", remove_start)
    remove_block = text[remove_start:remove_end]
    assert "allscan-reimagined-standard-bridge-status.service" in remove_block
    assert "allscan-reimagined-tgif-user-sessions.service" in remove_block
    assert "allscan-reimagined-tgif-user-sessions.timer" in remove_block
    assert "/etc/tmpfiles.d/allscan-reimagined.conf" in remove_block
    assert "/usr/local/sbin/asr_bridge_status.py" in remove_block
    rollback_start = text.index("rollback_on_error()")
    rollback_end = text.index("trap 'rollback_on_error $?' ERR", rollback_start)
    rollback_block = text[rollback_start:rollback_end]
    backup_units = text.index("backup_bridge_owned_units\n", backup_creation)
    changes_started = text.index("CHANGES_STARTED=1", backup_creation)
    assert backup_creation < backup_units < changes_started
    restore_units = rollback_block.index("restore_bridge_owned_units")
    remove_wiring = rollback_block.index("remove_asr_managed_wiring")
    reload_units = rollback_block.index("systemctl daemon-reload", restore_units)
    assert remove_wiring < restore_units < reload_units
    assert "allscan-reimagined-tgif-user-sessions.service" in rollback_block
    assert "/etc/allscan-reimagined" in rollback_block
    assert "/var/lib/allscan-reimagined" in rollback_block
    assert "/var/log/allscan-reimagined" in rollback_block
    assert "/run/allscan-reimagined" in rollback_block
    assert "/opt/allscan-reimagined/releases" in rollback_block
    stop_start = text.index("CHANGES_STARTED=1")
    stop_end = text.index('echo "[2/8] Checking the official AllScan backend..."', stop_start)
    assert "allscan-reimagined-standard-bridge-status.service" in text[stop_start:stop_end]
    assert (
        'bash "$CURRENT_LINK_PREVIOUS/scripts/asr-reapply.sh" >/dev/null 2>&1 || true'
        not in text
    )
    assert "monitoring is disabled." in text
    assert 'validate_command "release-check timer is active"' in text
    assert 'validate_command "initial release check"' in text
    assert "Initial release status is pending; the daily timer will retry automatically." in text
    stock_policy_check = text.index('validate_command "stock /allscan access policy"')
    assert text.index("new CfgModel($db);", stock_policy_check) > stock_policy_check
    assert "Validation failed: /asr runtime-config endpoint" in text
    assert '--expect json --discover "/$probe_name"' in text
    assert 'ASR_LOOPBACK_BASE_URL="$detected_base"' in text
    assert text.count('${ASR_LOOPBACK_BASE_URL:-http://127.0.0.1}/asr/') == 3
    official_run = text.index('if ! php "$official_installer"; then')
    stock_complete = text.index(
        '[ -d "$STOCK_ALLSCAN_DIR" ] || fail "Official AllScan installation was not completed."'
    )
    version_metadata = text.index(
        '[ -r "$STOCK_ALLSCAN_DIR/include/common.php" ]', stock_complete
    )
    compatibility = text.index(
        '[ -f "$PAYLOAD_DIR/compat/allscan-$installed_version/include/common.php" ]'
    )
    release_stage = text.index('RELEASE_STAGE="${RELEASE_DIR}.new.$$"')
    configure = text.index('"$RELEASE_DIR/scripts/asr-configure.sh"')
    apply_asr = text.index('"$RELEASE_DIR/scripts/asr-reapply.sh"', configure)
    assert official_run < stock_complete < version_metadata < compatibility
    assert compatibility < release_stage < configure < apply_asr
    official_attempt = text.index("OFFICIAL_INSTALL_ATTEMPTED=1", official_run - 500)
    capture_shared = text.index("capture_official_shared_baseline", compatibility)
    assert official_attempt < official_run
    assert compatibility < capture_shared < release_stage
    assert (
        'if [ "$OFFICIAL_INSTALL_ATTEMPTED" -eq 1 ] \\\n'
        '    && [ "$OFFICIAL_SHARED_BASELINE_CAPTURED" -eq 0 ] \\\n'
        '    && [ "$STOCK_UPGRADE_BACKED_UP" -eq 0 ]; then'
    ) in text
    assert "Preserving shared files from the incomplete official AllScan installation." in text
    assert 'OFFICIAL_SHARED_BASELINE_CAPTURED=1' in text
    assert text.count('rm -f "$BACKUP_DIR/manifest.json"') >= 2
    assert (
        'finalize-backup "$BACKUP_DIR" "$PRE_UPDATE_ASR_VERSION"' in text
    )
    assert "The official AllScan installer could not be downloaded; /asr was not installed." in text
    assert "The official AllScan installer failed; ASR was not installed." in text
    assert "Official AllScan did not provide readable version metadata" in text
    assert "Official AllScan is still $installed_version; expected $latest_version." in text
    assert "no exact compatibility layer" in text and "/asr was not changed" in text
    assert 'STOCK_MANIFEST="$PAYLOAD_DIR/stock-allscan.json"' in text
    assert '[ -f "$STOCK_MANIFEST" ] && [ -f "$STOCK_UPDATE_HELPER" ]' in text
    assert '[ -x "$STOCK_UPDATE_HELPER" ]' not in text
    assert 'python3 "$STOCK_UPDATE_HELPER" manifest-version "$STOCK_MANIFEST"' in text
    assert 'python3 "$STOCK_UPDATE_HELPER" prepare' in text
    assert 'scripts/asr-allscan-v106-migrate.py" migrate' in text
    assert '--database /etc/allscan/allscan.db --from-version "$current_version"' in text
    assert text.index('finalize-backup "$BACKUP_DIR" "$PRE_UPDATE_ASR_VERSION"') < text.index(
        'scripts/asr-allscan-v106-migrate.py" migrate'
    ) < text.index('mv "$STOCK_STAGE_PARENT/allscan" "$STOCK_ALLSCAN_DIR"')
    assert "backup_scheduler_state" in text
    assert "reconcile_scheduler_crontab disable" in text
    # v1.07 keeps scheduler ownership and the original pre-upgrade DB baseline.
    scheduler_fn = text[text.index("stock_has_native_scheduler() {"):text.index("capture_official_shared_baseline() {")]
    for version, expected in (("v1.05", 1), ("v1.06", 0), ("v1.07", 0), ("v1.08", 0), ("v1.09", 0), ("v1.10", 0), ("v1.14", 0), ("unknown", 1)):
        result = subprocess.run(["bash", "-c", scheduler_fn + 'stock_has_native_scheduler "$1"', "_", version])
        assert result.returncode == expected, version
    assert 'if stock_has_native_scheduler "$latest_version"' in text
    assert 'elif stock_has_native_scheduler "$latest_version" && stock_has_native_scheduler "$current_version"; then' in text
    assert 'if ! stock_has_native_scheduler "$latest_version"; then' in text
    for scheduler_file in ("schedule.json", "schedule.activity", "schedule.heartbeat", "schedule.log", "schedule.pending.json", "schedule.state.json", "schedule.history.jsonl"):
        assert scheduler_file in text
    assert 'crontab -u "$WEB_USER"' in text
    # #129: restored scheduler state must be web-owned, not the root-only backup mode.
    scheduler_restore = text[text.index('scheduler_tmp=$(mktemp'):text.index('mv -fT "$scheduler_tmp"')]
    assert 'chown "$WEB_USER:$WEB_GROUP" "$scheduler_tmp"' in scheduler_restore
    assert 'chmod 660 "$scheduler_tmp"' in scheduler_restore
    # #129 WARN-3: cron is a dependency, but installing it must not enable scheduling.
    cron_fn = text[text.index('ensure_scheduler_cron() {'):text.index('prune_old_backups() {')]
    assert 'apt-get install -y --no-install-recommends cron' in cron_fn
    assert 'systemctl enable --now cron.service' in cron_fn
    assert 'crontab -u' not in cron_fn and 'runSchedule' not in cron_fn
    assert text.index('\nensure_scheduler_cron\n') < text.index('\nbackup_scheduler_state\n') if '\nbackup_scheduler_state\n' in text else True
    assert '"$BACKUP_DIR/stock-allscan.tar.gz"' in text
    assert 'mv "$STOCK_PREVIOUS_DIR" "$STOCK_ALLSCAN_DIR"' in rollback_block
    assert text.index('STOCK_PREVIOUS_ARMED=1') < text.index(
        'mv "$STOCK_STAGE_PARENT/allscan" "$STOCK_ALLSCAN_DIR"'
    )


def capture_shared_state(shared: Path, backup: Path) -> None:
    backup.mkdir(parents=True, exist_ok=True)
    for name in ("favorites.ini", "allscan.db"):
        saved = backup / name
        absent = backup / f"{name}.absent"
        remove_path(saved)
        remove_path(absent)
        source = shared / name
        if source.is_file():
            shutil.copy2(source, saved)
        else:
            absent.touch()


def restore_shared_state(
    shared: Path,
    backup: Path,
    *,
    official_attempted: bool,
    official_baseline_captured: bool,
) -> None:
    if official_attempted and not official_baseline_captured:
        return
    shared.mkdir(parents=True, exist_ok=True)
    for name in ("favorites.ini", "allscan.db"):
        saved = backup / name
        absent = backup / f"{name}.absent"
        target = shared / name
        if saved.is_file():
            shutil.copy2(saved, target)
        elif absent.is_file():
            remove_path(target)


def exercise_fresh_install_path(root: Path, outcome: str) -> None:
    """Model the external installer boundary without network or host changes."""
    web = root / "www"
    stock = web / "allscan"
    asr = web / "asr"
    shared = root / "etc/allscan"
    shared_backup = root / "backup/shared"
    manifest = root / "backup/manifest.json"
    web.mkdir()
    shared.mkdir(parents=True)
    capture_shared_state(shared, shared_backup)
    manifest.write_text("initial rollback manifest\n", encoding="utf-8")
    latest_version = "v1.02" if outcome != "incompatible" else "v1.03"
    reported_version = "v1.00" if outcome == "wrong-version" else latest_version
    events: list[str] = []
    error = ""
    official_attempted = False
    official_baseline_captured = False

    try:
        if outcome == "declined":
            raise InjectedFailure("Official AllScan installation/update was declined.")
        if outcome == "download-failed":
            raise InjectedFailure(
                "The official AllScan installer could not be downloaded; /asr was not installed."
            )
        official_attempted = True
        if outcome == "installer-failed":
            stock.mkdir()
            (stock / "partial-official-install.txt").write_text(
                "official installer owns cleanup\n", encoding="utf-8"
            )
            (shared / "favorites.ini").write_text(
                "partial official favorite\n", encoding="utf-8"
            )
            (shared / "allscan.db").write_text(
                "partial official database\n", encoding="utf-8"
            )
            raise InjectedFailure(
                "The official AllScan installer failed; ASR was not installed."
            )
        if outcome != "missing-stock":
            common = stock / "include/common.php"
            common.parent.mkdir(parents=True)
            if outcome != "missing-metadata":
                common.write_text(
                    f'$AllScanVersion = "{reported_version}";\n', encoding="utf-8"
                )
            elif common.exists():
                common.unlink()
            (shared / "favorites.ini").write_text(
                "official stock favorite\n", encoding="utf-8"
            )
            (shared / "allscan.db").write_text(
                "official stock database\n", encoding="utf-8"
            )
            events.append("official-stock-created")
        if not stock.is_dir():
            raise InjectedFailure(
                "The official installer did not create clean stock /allscan."
            )
        common = stock / "include/common.php"
        if not common.is_file():
            raise InjectedFailure(
                "Official AllScan did not provide readable version metadata; /asr was not installed."
            )
        installed_version = common.read_text(encoding="utf-8").split('"', 2)[1]
        if installed_version != latest_version:
            raise InjectedFailure(
                f"Official AllScan is still {installed_version}; expected {latest_version}."
            )
        compatible_versions = {"v1.02"}
        if installed_version not in compatible_versions:
            raise InjectedFailure(
                f"This ASR release has no exact compatibility layer for stock AllScan {installed_version}; /asr was not changed."
            )
        manifest.unlink()
        capture_shared_state(shared, shared_backup)
        manifest.write_text("official stock baseline\n", encoding="utf-8")
        official_baseline_captured = True
        events.append("compatibility-confirmed")
        assert stock.is_dir() and not asr.exists()
        asr.mkdir()
        (asr / "config.json").write_text('{"bridges":[]}\n', encoding="utf-8")
        if outcome == "asr-failed-after-official":
            (shared / "favorites.ini").write_text(
                "incomplete ASR favorite\n", encoding="utf-8"
            )
            (shared / "allscan.db").write_text(
                "incomplete ASR database\n", encoding="utf-8"
            )
            raise InjectedFailure("later ASR failure")
        events.append("asr-created-with-no-bridges")
    except InjectedFailure as exc:
        error = str(exc)
        remove_path(asr)
        if official_attempted and not official_baseline_captured:
            remove_path(manifest)
        restore_shared_state(
            shared,
            shared_backup,
            official_attempted=official_attempted,
            official_baseline_captured=official_baseline_captured,
        )

    if outcome == "success":
        assert not error
        assert events == [
            "official-stock-created",
            "compatibility-confirmed",
            "asr-created-with-no-bridges",
        ]
        assert stock.is_dir() and asr.is_dir()
        assert manifest.is_file()
        assert (asr / "config.json").read_text(encoding="utf-8") == '{"bridges":[]}\n'
        return

    assert error and not asr.exists()
    if outcome in {"declined", "download-failed", "missing-stock"}:
        assert not stock.exists()
    elif outcome == "installer-failed":
        assert (stock / "partial-official-install.txt").is_file()
        assert (shared / "favorites.ini").read_text(encoding="utf-8") == "partial official favorite\n"
        assert (shared / "allscan.db").read_text(encoding="utf-8") == "partial official database\n"
    else:
        assert stock.is_dir()
    if outcome == "incompatible":
        assert "no exact compatibility layer" in error and "/asr was not changed" in error
    if outcome == "asr-failed-after-official":
        assert manifest.is_file()
        assert (shared / "favorites.ini").read_text(encoding="utf-8") == "official stock favorite\n"
        assert (shared / "allscan.db").read_text(encoding="utf-8") == "official stock database\n"
    if official_attempted and not official_baseline_captured:
        assert not manifest.exists()


def exercise_existing_shared_baseline(root: Path) -> None:
    shared = root / "etc/allscan"
    backup = root / "backup/shared"
    shared.mkdir(parents=True)
    (shared / "favorites.ini").write_text("existing ASR favorite\n", encoding="utf-8")
    (shared / "allscan.db").write_text("existing ASR database\n", encoding="utf-8")
    capture_shared_state(shared, backup)
    (shared / "favorites.ini").write_text("failed change\n", encoding="utf-8")
    (shared / "allscan.db").write_text("failed change\n", encoding="utf-8")
    restore_shared_state(
        shared,
        backup,
        official_attempted=False,
        official_baseline_captured=False,
    )
    assert (shared / "favorites.ini").read_text(encoding="utf-8") == "existing ASR favorite\n"
    assert (shared / "allscan.db").read_text(encoding="utf-8") == "existing ASR database\n"


def assert_lifecycle_reapply_contract(reapply: Path, integrity: Path) -> None:
    text = reapply.read_text(encoding="utf-8")
    rollback = (reapply.parent / "asr-rollback.py").read_text(encoding="utf-8")
    assert '[ "$ROLLBACK_MODE" != "1" ] && [ "${ASR_INSTALL_LOCK_HELD:-0}" != "1" ]' in text
    assert "bridge-deletion-queue" in text and "bridge-creation-intents" in text
    assert "allscan-reimagined-bridge-lifecycle queue-deletion" in text
    assert "User=asterisk" in text and "Group=asterisk" in text
    assert "Wants=network-online.target allscan-reimagined-fixed-bridge-recovery.service" in text
    # This is a oneshot service: preserve its private retry state after each
    # successful invocation so the next timer tick honors the backoff.
    unit = text.split("cat > /etc/systemd/system/allscan-reimagined-fixed-bridge-recovery.service <<EOF\n", 1)[1].split("\nEOF\n", 1)[0]
    assert "Type=oneshot" in unit
    assert "RuntimeDirectory=allscan-reimagined-fixed-bridge-recovery\n" in unit
    assert "RuntimeDirectoryMode=0700\n" in unit
    assert "RuntimeDirectoryPreserve=yes\n" in unit
    assert unit.count("RuntimeDirectoryPreserve=") == 1
    assert "StateDirectory=" not in unit  # runtime-only; no persistence across reboot
    assert "ReadWritePaths=/usr/share/asterisk/sounds/en/custom/allscan-reimagined" in text
    assert text.count("RuntimeDirectoryMode=2750") >= 2
    assert text.count("Group=$WEB_GROUP") >= 2
    assert "d /run/allscan-reimagined-ysf-bridge-control 2750 root $WEB_GROUP -" in text
    assert "d /run/allscan-reimagined-p25-bridge-control 2750 root $WEB_GROUP -" in text
    assert "d /run/allscan-reimagined-nxdn-bridge-control 2750 root $WEB_GROUP -" in text
    assert "allscan-reimagined-reapply-delayed.timer" in text
    assert "OnActiveSec=3s" in text
    assert "allscan-reimagined-reapply-delayed.timer" in rollback
    assert (
        "$WEB_GROUP ALL=(root) NOPASSWD: /usr/bin/systemctl restart "
        "allscan-reimagined-reapply-delayed.timer"
    ) in text
    integrity_text = integrity.read_text(encoding="utf-8")
    assert "bridge-deletion-queue/*.json" in integrity_text
    assert "ASR_ROLLBACK_MODE" in integrity_text
    assert "allscan-reimagined-bridge-lifecycle reconcile" in integrity_text
    assert "astapi/asrEchoLink.php" in integrity_text
    assert "astapi/AMI.php" in integrity_text
    assert "astapi/asrAmiGuard.php" in integrity_text
    assert "include/asrBridgeStatus.php" in integrity_text
    assert "[ ! -e /etc/systemd/system/allscan-reimagined-ysf-hosts-refresh.service ]" in integrity_text
    assert "[ ! -e /etc/systemd/system/allscan-reimagined-ysf-hosts-refresh.timer ]" in integrity_text
    assert "allscan-reimagined-ysf-hosts-refresh.service -p LoadState" in integrity_text
    assert "allscan-reimagined-ysf-hosts-refresh.timer -p LoadState" in integrity_text
    assert "systemctl reset-failed allscan-reimagined-ysf-hosts-refresh.timer" in text
    assert "allscan-reimagined-asterisk-read" in integrity_text
    assert "[ ! -L /usr/local/sbin/allscan-reimagined-asterisk-read ]" in integrity_text
    assert (
        "stat -c '%U:%G:%a:%h' /usr/local/sbin/allscan-reimagined-asterisk-read"
        in integrity_text
    )
    assert '"root:root:755:1"' in integrity_text
    collector_guard = 'if [ -f "$MASTER_DIR/scripts/asr_bridge_status.py" ]; then'
    assert integrity_text.count(collector_guard) == 2
    helper_guard = integrity_text.index(collector_guard)
    helper_guard_end = integrity_text.index("\nfi", helper_guard)
    helper_guard_text = integrity_text[helper_guard:helper_guard_end]
    assert "allscan-reimagined-standard-bridge-status" in helper_guard_text
    assert "/usr/local/sbin/asr_bridge_status.py" in helper_guard_text
    run_guard = integrity_text.index(collector_guard, helper_guard_end)
    run_guard_end = integrity_text.index("\nfi", run_guard)
    run_guard_text = integrity_text[run_guard:run_guard_end]
    assert "/run/allscan-reimagined-standard-bridge-status" in run_guard_text
    assert integrity_text.index(
        "[ -x /usr/local/sbin/allscan-reimagined-standard-bridge-status ]"
    ) > helper_guard
    assert integrity_text.index(
        "[ -d /run/allscan-reimagined-standard-bridge-status ]"
    ) > run_guard
    assert "[ ! -L /etc/sudoers.d/allscan-reimagined ]" in integrity_text
    assert "stat -c '%U:%G:%a:%h' /etc/sudoers.d/allscan-reimagined" in integrity_text
    assert '"root:root:440:1"' in integrity_text
    assert '"root:$WEB_GROUP:2750"' in integrity_text
    assert "allscan-reimagined-reapply-delayed.timer" in integrity_text
    project_root = reapply.parents[1]
    for backend_version in ("v1.02", "v1.03", "v1.04", "v1.05", "v1.06", "v1.07", "v1.08", "v1.09", "v1.10", "v1.14"):
        settings = (
            project_root
            / "compat"
            / f"allscan-{backend_version}"
            / "asr-settings"
            / "settings-controller.php"
        ).read_text(encoding="utf-8")
        assert "systemctl restart allscan-reimagined-reapply-delayed.timer" in settings
        assert "systemctl start allscan-reimagined-reapply.service" not in settings


def exercise_migration_failure(root: Path) -> None:
    web = root / "www"
    backup = root / "backup"
    protected = root / "etc"
    web.mkdir()
    backup.mkdir()
    protected.mkdir()
    stock = web / "allscan"
    old_alias = web / "allscan-old"
    stock.mkdir()
    old_alias.mkdir()
    (stock / "marker.txt").write_text("legacy-overlay\n", encoding="utf-8")
    (old_alias / "marker.txt").write_text("original-old\n", encoding="utf-8")
    (protected / "config.json").write_text("original-config\n", encoding="utf-8")
    (protected / "allscan.db").write_text("original-db\n", encoding="utf-8")

    migrated = backup / "migrated-allscan-overlay"
    preserved_old = backup / "preserved-allscan-old"
    stock.rename(migrated)
    old_alias.rename(preserved_old)
    shutil.copy2(protected / "config.json", backup / "config.json")
    shutil.copy2(protected / "allscan.db", backup / "allscan.db")

    stock.mkdir()
    (stock / "marker.txt").write_text("new-stock\n", encoding="utf-8")
    (web / "asr").mkdir()
    (protected / "config.json").write_text("changed-config\n", encoding="utf-8")
    (protected / "allscan.db").write_text("changed-db\n", encoding="utf-8")

    shutil.rmtree(stock)
    migrated.rename(stock)
    shutil.rmtree(web / "asr")
    preserved_old.rename(old_alias)
    shutil.copy2(backup / "config.json", protected / "config.json")
    shutil.copy2(backup / "allscan.db", protected / "allscan.db")

    assert marker(stock) == "legacy-overlay"
    assert marker(old_alias) == "original-old"
    assert not (web / "asr").exists()
    assert (protected / "config.json").read_text(encoding="utf-8") == "original-config\n"
    assert (protected / "allscan.db").read_text(encoding="utf-8") == "original-db\n"


def exercise_live_schema1_cleanup(root: Path) -> None:
    web = root / "www"
    managed = root / "managed"
    previous = root / "previous"
    web.mkdir()
    managed.mkdir()
    previous.mkdir()
    (web / "allscan").mkdir()
    # Live-derived baseline: legacy overlay had no separate /asr and no
    # release-check/rollback capabilities.
    prior_files = {
        "reapply.path": "legacy path\n",
        "reapply.timer": "legacy timer\n",
        "friendly-names.cron": "legacy cron\n",
    }
    for name, payload in prior_files.items():
        (previous / name).write_text(payload, encoding="utf-8")
        shutil.copy2(previous / name, managed / name)
    prior_states = {
        "reapply.path": (True, False),
        "reapply.timer": (False, True),
    }

    # Simulate incomplete artifacts left by an interrupted older migration.
    (web / "asr").mkdir()
    for name in (
        "release-check.service",
        "release-check.timer",
        "rollback@.service",
        "reapply.path",
        "reapply.timer",
        "friendly-names.cron",
    ):
        (managed / name).write_text("new\n", encoding="utf-8")
    current_states = {
        "reapply.path": (False, True),
        "reapply.timer": (False, True),
    }

    # Model rollback: absent marker removes /asr, all managed wiring is
    # cleared, only prior-release wiring returns, then exact unit state returns.
    shutil.rmtree(web / "asr")
    for child in tuple(managed.iterdir()):
        child.unlink()
    for name in prior_files:
        shutil.copy2(previous / name, managed / name)
    current_states = dict(prior_states)

    assert not (web / "asr").exists()
    assert sorted(path.name for path in managed.iterdir()) == sorted(prior_files)
    assert not (managed / "release-check.service").exists()
    assert not (managed / "rollback@.service").exists()
    assert current_states == prior_states


def exercise_installer_webroot_backup_exclusions(
    root: Path, webroot_name: str
) -> None:
    web_root = root / "www"
    webroot = web_root / webroot_name
    webroot.mkdir(parents=True)
    (webroot / "index.html").write_text("existing webroot\n", encoding="utf-8")
    (webroot / "favorites.ini").symlink_to("/etc/allscan/favorites.ini")
    if webroot_name == "asr":
        (webroot / "asrplus").symlink_to("/var/www/html/asrplus")
    (webroot / "astdb.txt").symlink_to("/var/lib/asterisk/astdb.txt")
    (webroot / "astdb.txt.before-local-labels").symlink_to(
        "/var/lib/asterisk/astdb.txt"
    )
    (webroot / "astdb.txt.bak-local-labels-20260723-173659").symlink_to(
        "/var/lib/asterisk/astdb.txt"
    )

    archive_path = root / f"{webroot_name}-webroot.tar.gz"
    subprocess.run(
        [
            "tar",
            f"--exclude={webroot_name}/astdb.txt",
            f"--exclude={webroot_name}/astdb.txt.*",
            "-czf",
            str(archive_path),
            "-C",
            str(web_root),
            webroot_name,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    with tarfile.open(archive_path, "r:gz") as archive:
        members = {member.name: member for member in archive.getmembers()}
    assert f"{webroot_name}/index.html" in members
    assert f"{webroot_name}/favorites.ini" in members
    assert members[f"{webroot_name}/favorites.ini"].issym()
    assert (
        members[f"{webroot_name}/favorites.ini"].linkname
        == "/etc/allscan/favorites.ini"
    )
    if webroot_name == "asr":
        assert members["asr/asrplus"].issym()
        assert members["asr/asrplus"].linkname == "/var/www/html/asrplus"
    assert not any(
        name.startswith(f"{webroot_name}/astdb.txt") for name in members
    )


def exercise_orphan_wiring_cleanup(root: Path) -> None:
    managed = root / "managed"
    managed.mkdir()
    for name in (
        "allscan-reimagined-reapply.service",
        "allscan-reimagined-reapply.path",
        "allscan-reimagined-reapply.timer",
        "allscan-reimagined-friendly-names.conf",
    ):
        (managed / name).write_text("orphaned\n", encoding="utf-8")

    # Model rollback with no valid prior release and no recognized legacy
    # overlay: exact ASR-managed persistence wiring must stay removed.
    for child in tuple(managed.iterdir()):
        child.unlink()

    assert not tuple(managed.iterdir())


def exercise_zello_installed_layout(scripts_dir: Path) -> None:
    """Run the actual reapply copy commands in a temp root, then import Zello."""
    reapply = (scripts_dir / "asr-reapply.sh").read_text(encoding="utf-8")
    start = reapply.index("for setup_script in asr-bridge-endpoint-collisions.py")
    end = reapply.index("# Running DMR admin adapters", start)
    copy_block = reapply[start:end]
    start = reapply.index('[ -f "$MASTER_DIR/scripts/asr-zello-session-patch.py" ]')
    end = reapply.index("\n", reapply.index("/usr/local/sbin/allscan-reimagined-zello-session-patch", start))
    copy_block = reapply[start:end] + "\n" + copy_block
    # Root ownership is enforced in the real installer. Strip only the
    # ownership flags here so the same commands can run without root in CI.
    with tempfile.TemporaryDirectory(prefix="asr-zello-layout.") as tmp:
        root = Path(tmp)
        libexec = root / "usr/local/libexec/allscan-reimagined"
        sbin = root / "usr/local/sbin"
        libexec.mkdir(parents=True)
        sbin.mkdir(parents=True)
        copy_block = copy_block.replace("/usr/local/", str(root / "usr/local") + "/")
        copy_block = copy_block.replace(" -o root -g root ", " ")
        patch = scripts_dir / "asr-zello-session-patch.py"
        installed = libexec / patch.name
        entry_point = sbin / "allscan-reimagined-zello-session-patch"
        # Fresh install, stale installed copy (upgrade/rollback), repeated reapply.
        for state in ("fresh", "stale", "repeat"):
            if state == "stale":
                installed.write_text("stale patch\n", encoding="utf-8")
                entry_point.write_text("stale patch\n", encoding="utf-8")
            subprocess.run(
                ["bash", "-eu", "-c", 'MASTER_DIR="$1"\n' + copy_block,
                 "layout-test", str(scripts_dir.parent)],
                check=True,
            )
            for target in (installed, entry_point):
                assert target.read_bytes() == patch.read_bytes(), (state, target)
                assert target.stat().st_mode & 0o777 == 0o755, (state, target)
            subprocess.run(
                [sys.executable, "-B", "-c",
                 "import runpy, sys; m = runpy.run_path(sys.argv[1]); "
                 "assert callable(m['session_patch'].patch_file); "
                 "assert callable(m['session_patch'].patch_stream_text); "
                 "assert callable(m['runtime_plan']); assert callable(m['read_runtime'])",
                 str(libexec / "asr-bridge-setup-zello-install.py")],
                check=True,
            )
    print("Zello installed helper layout self-test: PASS")


def exercise_zello_external_runtime(scripts_dir: Path) -> None:
    """Synthetic build inputs only; never touch host Docker or radio services."""
    import hashlib
    import importlib.util
    import json
    import os
    from types import SimpleNamespace
    from unittest.mock import patch

    spec = importlib.util.spec_from_file_location(
        "zello_external_test", scripts_dir / "asr-bridge-setup-zello-install.py")
    zello = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(zello)
    original_read = zello.read_runtime

    def fails(fn, expected):
        try:
            fn()
        except zello.InstallError as exc:
            assert expected.lower() in str(exc).lower(), (expected, str(exc))
        else:
            raise AssertionError(f"expected Zello rejection: {expected}")

    # Home is intentional: production rejects world-writable ancestors (/tmp).
    with tempfile.TemporaryDirectory(prefix="asr-zello-test-", dir=Path.home()) as tmp:
        source = Path(tmp) / "external"
        source.mkdir(mode=0o700)
        (source / "asl_zello_bridge").mkdir(mode=0o755)
        manifest_path = source / zello.RUNTIME_MANIFEST
        files = {
            "Dockerfile": b"FROM scratch\n",
            "asl_zello_bridge/zello.py": (
                b'ASR_ZELLO_SECRETS = "synthetic"\nASR_ZELLO_HEALTH = "synthetic"\n'
                b'ZELLO_GLOBAL_BANS = "synthetic"\nZELLO_SESSION_KICKS = "synthetic"\n'),
            "asl_zello_bridge/usrp.py": (
                b'USRP_GAIN_RX_DB = 0\nUSRP_GAIN_TX_DB = 0\nMETER = "audio-meter.json"\n'),
            "asl_zello_bridge/stream.py": b"async def clear():\n    pass\n",
        }
        for name, value in files.items():
            (source / name).write_bytes(value)
            (source / name).chmod(0o644)
        manifest = {
            "schema": 1, "contract": zello.RUNTIME_CONTRACT,
            "source": "synthetic-test", "version": "1",
            "authorizedUse": True, "authorizedBuild": True,
            "permissionReference": "synthetic-only",
            "files": {name: hashlib.sha256(value).hexdigest() for name, value in files.items()},
        }

        def publish():
            manifest_path.write_text(json.dumps(manifest, sort_keys=True))
            manifest_path.chmod(0o644)

        def read(path):
            return original_read(path, owner=os.getuid())

        fails(lambda: read(source), "missing")
        publish()
        meta, inputs = read(source)
        assert inputs == files and meta["source"] == "synthetic-test"
        assert meta["version"] == "1" and meta["contract"] == zello.RUNTIME_CONTRACT
        # A checkout may contain secrets; only the manifest's approved files
        # enter the isolated Docker context, never unlisted extras.
        (source / ".env").write_text("SYNTHETIC_SECRET=never-stage\n")
        (source / "unlisted.key").write_text("synthetic-key")
        assert read(source)[1] == files
        manifest["authorizedBuild"] = False
        publish()
        fails(lambda: read(source), "authorization")
        manifest["authorizedBuild"] = True
        manifest["contract"] = "unsupported"
        publish()
        fails(lambda: read(source), "compatibility")
        manifest["contract"] = zello.RUNTIME_CONTRACT
        publish()
        manifest["files"][".env"] = hashlib.sha256((source / ".env").read_bytes()).hexdigest()
        publish()
        fails(lambda: read(source), "unsafe")
        del manifest["files"][".env"]
        manifest["files"]["../escape.py"] = "0" * 64
        publish()
        fails(lambda: read(source), "unsafe")
        del manifest["files"]["../escape.py"]
        publish()
        target = source / "asl_zello_bridge/stream.py"
        target.write_bytes(b"async def changed():\n    pass\n")
        fails(lambda: read(source), "checksum")
        manifest["files"]["asl_zello_bridge/stream.py"] = hashlib.sha256(target.read_bytes()).hexdigest()
        publish()
        fails(lambda: read(source), "stream clear")
        target.write_bytes(files["asl_zello_bridge/stream.py"])
        manifest["files"]["asl_zello_bridge/stream.py"] = hashlib.sha256(target.read_bytes()).hexdigest()
        publish()
        target.chmod(0o666)
        fails(lambda: read(source), "unsafe")
        target.chmod(0o644)
        target.unlink()
        target.symlink_to(source / "unlisted.key")
        fails(lambda: read(source), "unsafe")
        target.unlink()
        os.link(source / "unlisted.key", target)
        fails(lambda: read(source), "unsafe")
        target.unlink()
        target.write_bytes(files["asl_zello_bridge/stream.py"])
        target.chmod(0o644)
        alias = source.parent / "alias"
        alias.symlink_to(source, target_is_directory=True)
        fails(lambda: read(alias), "unsafe")

        with patch.object(zello.subprocess, "run", side_effect=FileNotFoundError):
            fails(zello.docker_dependencies, "Docker is missing")
        with patch.object(zello.subprocess, "run",
                          side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=1)]):
            fails(zello.docker_dependencies, "Docker Compose")
        with patch.object(zello.subprocess, "run",
                          side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=0),
                                       SimpleNamespace(returncode=1)]):
            fails(zello.docker_dependencies, "Docker daemon")

        # A Docker "healthy" result alone cannot qualify a stale channel.
        health_plan = {"bridgeNode": 1889}
        def health_run(command, **kwargs):
            if command[1] == "inspect":
                return SimpleNamespace(returncode=0, stdout=(
                    "true" if "Running" in command[3] else "healthy"))
            if command[1] == "exec":
                assert "channelReady" in command[-2] and "int(sys.argv[1]) < int" in command[-2]
                assert command[-1] == "100"
                return SimpleNamespace(returncode=1, stdout="")
            raise AssertionError("Asterisk verification attempted before channel readiness")
        with patch.object(zello.subprocess, "run", side_effect=health_run), \
             patch.object(zello.time, "sleep"):
            fails(lambda: zello.verify_runtime(health_plan, 100), "channel health")

        # Simulate the privileged path without accessing the real host.
        settings = SimpleNamespace(bridge_id="synthetic")
        base = {"digest": "host-only", "bridgeNode": 1889, "ports": {"usrp_rx": 63800, "usrp_tx": 63801}}
        fake_root = source.parent / "host"
        fake_root.mkdir()
        managed = zello.planner.CONFIG
        managed_path = fake_root / managed.lstrip("/")
        managed_path.parent.mkdir(parents=True)
        managed_path.write_bytes(b"old")
        managed_path.chmod(0o600)
        original_rooted = zello.rooted

        def fake_run(command, **kwargs):
            if command[:2] == ["/usr/bin/docker", "build"]:
                context = Path(command[-1])
                observed = {f.relative_to(context).as_posix(): f.read_bytes()
                            for f in context.rglob("*") if f.is_file()}
                assert observed == files, observed.keys()
            return SimpleNamespace(returncode=0, stdout="sha256:synthetic\n")

        with patch.object(zello, "RUNTIME_SOURCE", source), \
             patch.object(zello, "read_runtime", side_effect=read), \
             patch.object(zello, "docker_dependencies"), \
             patch.object(zello.planner, "plan", side_effect=lambda *_: dict(base)), \
             patch.object(zello, "rooted", side_effect=lambda _root, path: original_rooted(fake_root, path)), \
             patch.object(zello, "file_spec", return_value={managed: (b"new", 0o600)}) as file_spec, \
             patch.object(zello.subprocess, "run", side_effect=fake_run) as run, \
             patch.object(zello, "verify_runtime"):
            plan = zello.runtime_plan(Path("/"), settings)
            zello.build_image(plan["runtime"])
            run.reset_mock()
            manifest["version"] = "2"
            publish()
            fails(lambda: zello.build_image(plan["runtime"]), "stale")
            fails(lambda: zello.install(Path("/"), settings, {}, expected_digest=plan["digest"],
                                        manage_services=True), "stale")
            file_spec.assert_not_called()
            run.assert_not_called()
            manifest_path.unlink()
            fails(lambda: zello.install(Path("/"), settings, {}, expected_digest=plan["digest"],
                                        manage_services=True), "missing")
            file_spec.assert_not_called()
            run.assert_not_called()
            assert managed_path.read_bytes() == b"old"
            assert not (fake_root / "var").exists()
            publish()
            plan = zello.runtime_plan(Path("/"), settings)
            fails(lambda: zello.install(Path("/"), settings, {}, expected_digest=plan["digest"],
                                        manage_services=True, fail_after=1), "injected")
            assert managed_path.read_bytes() == b"old"
            assert not any(call.args[0][:2] == ["systemctl", "disable"] for call in run.call_args_list)
            result = zello.install(Path("/"), settings, {}, expected_digest=plan["digest"], manage_services=True)
            assert result["provisioningVerified"] and not result["liveAudioVerified"]
            assert managed_path.read_bytes() == b"new"
            assert read(source)[1] == files
            assert (source / ".env").is_file()

    # No release reapply path may replace an external source tree.
    reapply = (scripts_dir / "asr-reapply.sh").read_text()
    assert 'runtime/zello.new' not in reapply
    assert 'MASTER_DIR/runtime/zello' not in reapply
    assert '/usr/local/share/allscan-reimagined/runtime/zello' not in reapply
    print("Zello external runtime preflight, staging and transaction self-test: PASS")


def exercise_rollback_reapply_older_tree(reapply: Path) -> None:
    """Rollback runs the installed (newer) reapply against an older release.

    The isolated Zello staging block must skip files the older release does not
    ship instead of aborting the rollback (#341: 8.8.2 -> 8.7.2 failed with
    "install: cannot stat .../asr-zello-service-manager.py").
    """
    text = reapply.read_text(encoding="utf-8")
    start_marker = (
        "install -d -o root -g root -m 755 "
        "/usr/local/libexec/allscan-reimagined/zello-isolated\n"
    )
    start = text.index(start_marker) + len(start_marker)
    service = text.index(
        "/zello-isolated/allscan-reimagined-zello-isolated.service", start
    )
    end = text.index("\n", service) + 1
    block = text[start:end]
    if text[end:].startswith("fi\n"):
        block += "fi\n"
    names = block.split("for zello_script in ", 1)[1].split("; do", 1)[0].split()
    assert len(names) >= 10, names
    # Recorder that still fails on a missing source, like coreutils install.
    prelude = (
        'install() { src="${@: -2:1}"; [ -e "$src" ] || { '
        "echo \"install: cannot stat '$src'\" >&2; return 1; }; "
        'echo "$src" >> "$RECORD"; }\nset -euo pipefail\n'
    )

    def run(master: Path, record: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", prelude + block],
            env={"MASTER_DIR": str(master), "RECORD": str(record), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
        )

    with tempfile.TemporaryDirectory(prefix="asr-rollback-reapply-") as tmp:
        base = Path(tmp)
        old = base / "old"
        (old / "scripts/systemd").mkdir(parents=True)
        result = run(old, base / "old.rec")
        assert result.returncode == 0, (
            f"rollback reapply aborted on an older release tree: {result.stderr.strip()}"
        )
        assert not (base / "old.rec").exists(), "nothing should be staged from an older tree"
        new = base / "new"
        (new / "scripts/systemd").mkdir(parents=True)
        for name in names:
            (new / "scripts" / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (new / "scripts/systemd/allscan-reimagined-zello-isolated.service").write_text(
            "[Unit]\n", encoding="utf-8"
        )
        result = run(new, base / "new.rec")
        assert result.returncode == 0, result.stderr
        staged = (base / "new.rec").read_text(encoding="utf-8").split()
        assert len(staged) == len(names) + 1, staged


def exercise_official_stock_upgrade_recovery(installer: Path, scripts_dir: Path) -> None:
    """Execute the installer backup guard and recovery function in temp trees."""
    text = installer.read_text()
    start = text.index('# Both interactive and browser upgrades need the old stock tree')
    guard = text[start:text.index('if [ -f /etc/allscan/allscan.db ]; then', start)]
    recover = text[text.index('restore_official_stock_upgrade() {'):text.index('rollback_on_error() {')]
    helper = runpy.run_path(str(scripts_dir / "asr-rollback.py"))
    with tempfile.TemporaryDirectory(prefix="asr-stock-upgrade-test.") as tmp:
        root = Path(tmp)
        for browser, overlay, current, present, expected in (
            (0, 0, "v1.06", True, True),
            (1, 0, "v1.06", True, True),
            (0, 0, "v1.07", True, True),
            (1, 0, "v1.08", True, True),
            (0, 0, "v1.09", True, True),
            (0, 0, "v1.10", True, True),
            (0, 0, "v1.14", True, False),
            (0, 1, "v1.06", True, False),
            (0, 0, "not installed", False, False),
        ):
            case = root / f"case-{browser}-{overlay}-{current.replace(' ', '-')}"
            web = case / "web"
            backup = case / "backup"
            web.mkdir(parents=True)
            backup.mkdir()
            stock = web / "allscan"
            if present:
                (stock / "include").mkdir(parents=True)
                (stock / "include/common.php").write_text(f'$AllScanVersion = "{current}";')
                for name in ("astdb.txt", "astdb.txt.before-local-labels",
                             "astdb.txt.bak-local-labels-20261215-201701"):
                    (stock / name).symlink_to("/var/lib/asterisk/astdb.txt")
            env = {
                "WEB_ROOT": str(web), "STOCK_ALLSCAN_DIR": str(stock),
                "BACKUP_DIR": str(backup), "PAYLOAD_DIR": str(scripts_dir.parent),
                "BROWSER_UPDATE": str(browser), "STOCK_OVERLAY_DETECTED": str(overlay),
                "current_version": current, "latest_version": "v1.14",
            }
            env = {**os.environ, **env}
            subprocess.run(["bash", "-e", "-c", guard], env=env, check=True)
            archive = backup / "stock-allscan.tar.gz"
            assert archive.exists() == expected
            if not expected:
                continue
            with tarfile.open(archive, "r:gz") as tf:
                assert tf.getmember("allscan/astdb.txt").linkname == "/var/lib/asterisk/astdb.txt"
                assert not any(n.startswith("allscan/astdb.txt.") for n in tf.getnames())
            record = helper["artifact_record"](backup, archive.name, "stock")
            (backup / "manifest.json").write_text(json.dumps({"artifacts": {"stock": record}}))
            common = stock / "include/common.php"
            common.write_text('$AllScanVersion = "v1.14";')
            if browser == 0:
                # Corrupt the digest: the active tree must be untouched.
                (backup / "manifest.json").write_text(json.dumps({"artifacts": {"stock": {**record, "sha256": "0" * 64}}}))
                failed = subprocess.run(["bash", "-c", recover + "restore_official_stock_upgrade"], env=env, capture_output=True)
                assert failed.returncode != 0
                assert '"v1.14"' in common.read_text()
                (backup / "manifest.json").write_text(json.dumps({"artifacts": {"stock": record}}))
            else:
                # The upstream installer may have removed the active tree.
                shutil.rmtree(stock)
            subprocess.run(["bash", "-e", "-c", recover + "restore_official_stock_upgrade"], env=env, check=True)
            assert f'"{current}"' in common.read_text()
            assert not list(web.glob(".allscan-official-recovery.*"))
    assert text.index("if ! restore_official_stock_upgrade; then") < text.index("  restore_shared_backup", text.index("rollback_on_error() {"))
    recovery = text[text.index("rollback_on_error() {"):text.index("trap 'rollback_on_error $?' ERR")]
    assert recovery.index("refresh-zello-stock-mount") > recovery.index("restore_shared_backup")
    assert text.rindex("refresh-zello-stock-mount") < text.rindex("trap - ERR INT TERM")
    assert 'if [ "$OFFICIAL_INSTALL_ATTEMPTED" -eq 1 ] && [ "$STOCK_UPGRADE_BACKED_UP" -eq 0 ]; then\n  capture_official_shared_baseline' in text
    print("Official stock upgrade backup and recovery: PASS")


def exercise_rollback_keeps_maintenance_workers(installer: Path) -> None:
    """#669: rollback must not delete the running update/rollback worker.

    Removing a running unit's file and reloading systemd resets it to the
    default 90 s start timeout, which kills the browser update mid-rollback.
    """
    text = installer.read_text(encoding="utf-8")
    start = text.index("ASR_MAINTENANCE_WORKER_FILES=")
    end = text.index("restore_reapply_unit_states()", start)
    block = text[start:end]
    for name in ("allscan-reimagined-update@.service", "allscan-reimagined-rollback@.service",
                 "allscan-reimagined-updater", "allscan-reimagined-rollback"):
        assert name in block.splitlines()[0], name
    assert 'ASR_LIVE_SERVICE_FILES="allscan-reimagined-astapi.service"' in block
    rm_call = block[block.index("  rm -f \\"):]
    assert "/usr/local/sbin/allscan-reimagined-*" not in rm_call
    assert "/etc/systemd/system/allscan-reimagined-*.service" not in rm_call
    rollback = text[text.index("rollback_on_error()"):text.index("trap 'rollback_on_error $?' ERR")]
    assert '"scripts/asr-updater.py:/usr/local/sbin/allscan-reimagined-updater"' in rollback
    orphan = rollback[rollback.index('if [ "$PRIOR_ASR_WIRING_VALID" -eq 1 ]; then'):]
    assert orphan.index("if ! asr_maintenance_worker_active; then") < orphan.index(
        "Removed orphaned ASR persistence wiring")
    assert 'systemctl disable --now "$managed_path"' in orphan
    # The browser must say how to recover when the helpers are missing.
    repair = "sudo bash /opt/allscan-reimagined/current/scripts/asr-reapply.sh"
    root_dir = installer.parent
    api = root_dir / "server/asr-api.php"
    if api.is_file():
        assert repair in api.read_text(encoding="utf-8")
        assert "ASR updater is not installed." not in api.read_text(encoding="utf-8")
    for controller in root_dir.glob("compat/*/asr-settings/settings-controller.php"):
        assert repair in controller.read_text(encoding="utf-8"), controller

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        sbin, units, stubs = root / "sbin", root / "units", root / "stubs"
        for folder in (sbin, units, stubs):
            folder.mkdir()
        for stub in ("systemctl", "a2disconf"):
            (stubs / stub).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (stubs / stub).chmod(0o755)
        kept = ["allscan-reimagined-updater", "allscan-reimagined-rollback"]
        removed = ["allscan-reimagined-release-check", "allscan-reimagined-bridge-control"]
        kept_units = ["allscan-reimagined-update@.service", "allscan-reimagined-rollback@.service",
                      "allscan-reimagined-astapi.service"]
        removed_units = ["allscan-reimagined-reapply.service", "allscan-reimagined-release-check.service"]
        for name in kept + removed:
            (sbin / name).write_text("helper\n", encoding="utf-8")
        for name in kept_units + removed_units:
            (units / name).write_text("[Service]\n", encoding="utf-8")
        script = (block.replace("/usr/local/sbin/", f"{sbin}/")
                  .replace("/etc/systemd/system/allscan-reimagined-", f"{units}/allscan-reimagined-")
                  .replace("/usr/local/bin/", f"{root}/bin/")
                  .replace("/etc/", f"{root}/etc/"))
        harness = root / "remove-wiring.sh"
        harness.write_text(script + "\nremove_asr_managed_wiring\n", encoding="utf-8")
        subprocess.run(["bash", str(harness)], check=True,
                       env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"})
        assert sorted(p.name for p in sbin.iterdir()) == sorted(kept)
        assert sorted(p.name for p in units.iterdir()) == sorted(kept_units)


def exercise_reapply_kick_admin_guard(scripts_dir: Path) -> None:
    """Rollback reapply must not fail on an older tree without asr_kick_admin.py."""
    reapply = (scripts_dir / "asr-reapply.sh").read_text(encoding="utf-8")
    marker = '"$MASTER_DIR/scripts/asr_kick_admin.py"'
    start = reapply.index('if [ -f ' + marker)
    end = reapply.index("\nfi", start) + 3
    block = reapply[start:end].replace("-o root -g root ", "")
    assert reapply.count(marker) == 2, "unguarded asr_kick_admin.py install"
    polling = 'configure-polling-logs'
    guard = "grep -q 'configure-polling-logs' \"$MASTER_DIR/scripts/asr-apache-listeners.py\""
    assert guard in reapply, "unguarded configure-polling-logs call"
    assert reapply.index(guard) < reapply.index('asr-apache-listeners.py" ' + polling)
    with tempfile.TemporaryDirectory(prefix="asr-kick-guard.") as tmp:
        root = Path(tmp)
        master = root / "master"
        (master / "scripts").mkdir(parents=True)
        dest = root / "libexec"
        dest.mkdir()
        block = block.replace("/usr/local/libexec/allscan-reimagined", str(dest))
        env = {**os.environ, "MASTER_DIR": str(master)}
        # Older release (8.9.6 style): file absent, must succeed and install nothing.
        subprocess.run(["bash", "-e", "-c", block], env=env, check=True)
        assert not (dest / "asr_kick_admin.py").exists()
        # Newer release: file present, must be installed.
        (master / "scripts/asr_kick_admin.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["bash", "-e", "-c", block], env=env, check=True)
        assert (dest / "asr_kick_admin.py").is_file()


# Scripts asr-reapply.sh installs without an existence guard. Each ships in v1.0.0-rc.1, the oldest
# rollback target; a new unguarded script fails the test until it is guarded or shown to be in rc.1.
REAPPLY_UNGUARDED_RC1_SCRIPTS = set("""
    asr-apache-listeners.py asr-asl-ban.py asr-asterisk-read.sh asr-bridge-audio-telemetry.py
    asr-bridge-clients.php asr-bridge-control.py asr-bridge-lifecycle.py
    asr-connect-announcements.py asr-dmr-network-migrate.py asr-dmr-standalone-admin-adapter.py
    asr-echolink-session-identity.py asr-favorites-manager.py asr-favorites-permissions.sh
    asr-favorites-update.py asr-friendly-names.php asr-frontend-lock.py asr-global-ban.py
    asr-install-preflight.py asr-m17-bridge-control.py asr-m17-usrp-connector.py
    asr-managed-dmr-net-control.py asr-manager-perms.sh asr-migrate-tgif-environment.py
    asr-net-bridge-mode-control.py asr-node-diagnostics.py asr-nxdn-bridge-control.py
    asr-p25-bridge-control.py asr-patch-allscan-index.py asr-patch-connected-clients.py
    asr-patch-html-nullability.py asr-post-reboot-health.py asr-protected-config-metadata.py
    asr-release-check.py asr-rollback.py asr-standalone-admin.py asr-standard-bridge-repair.py
    asr-startup-bridge-summary.py asr-systemd-timers.py asr-tgif-user-session.py
    asr-timer-control.py asr-updater.py asr-version-drift.py asr-ysf-bridge-control.py
    asr-zello-session-patch.py asr_bridge_status.py bridge-relays systemd
""".split())


def exercise_reapply_reboot_helper_guard(scripts_dir: Path) -> None:
    """Rollback reapply must not fail on an older tree without asr-reboot-helper.sh (rc.1.1 -> rc.1)."""
    reapply = (scripts_dir / "asr-reapply.sh").read_text(encoding="utf-8")
    marker = '"$MASTER_DIR/scripts/asr-reboot-helper.sh"'
    start = reapply.index('if [ -f ' + marker)
    end = reapply.index("\nfi", start) + 3
    block = reapply[start:end].replace("-o root -g root ", "")
    assert reapply.count(marker) == 2, "unguarded asr-reboot-helper.sh install"
    integrity = (scripts_dir / "asr-integrity-check.sh").read_text(encoding="utf-8")
    assert '[ -f "$MASTER_DIR/scripts/asr-reboot-helper.sh" ]' in integrity, "unguarded reboot helper comparison"
    # The newer integrity check stays installed after a rollback. It must not ask the older release
    # for a helper it lacks, or the repair timer rebuilds /asr on every run.
    check_start = integrity.index('if [ -f ' + marker + " ]; then\n")
    check = integrity[check_start:integrity.index("\nfi", check_start) + 3]
    outside = integrity.replace(check, "").replace(
        "files_match " + marker + " \\\n    /usr/local/sbin/allscan-reimagined-reboot", ""
    )
    assert "/usr/local/sbin/allscan-reimagined-reboot" not in outside, "unguarded reboot helper check"
    with tempfile.TemporaryDirectory(prefix="asr-reboot-check.") as tmp:
        root = Path(tmp)
        (root / "scripts").mkdir()
        sudoers = root / "sudoers"
        helper = root / "reboot"
        script = check.replace("/etc/sudoers.d/allscan-reimagined", str(sudoers)).replace(
            "[ -x /usr/local/sbin/allscan-reimagined-reboot ]", f"[ -x {helper} ]"
        )

        def needs_reapply() -> str:
            return subprocess.run(
                ["bash", "-euc", f'needs_reapply=0\n{script}\nprintf %s "$needs_reapply"'],
                env={**os.environ, "MASTER_DIR": str(root), "WEB_GROUP": "www-data"},
                check=True, capture_output=True, text=True,
            ).stdout

        assert needs_reapply() == "0", "older release asked for the reboot helper"
        (root / "scripts/asr-reboot-helper.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        assert needs_reapply() == "1", "missing reboot helper not repaired"
        helper.write_text("#!/bin/sh\n", encoding="utf-8")
        helper.chmod(0o755)
        assert needs_reapply() == "1", "missing reboot permission not repaired"
        sudoers.write_text(
            "www-data ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-reboot --now\n", encoding="utf-8"
        )
        assert needs_reapply() == "0"
    with tempfile.TemporaryDirectory(prefix="asr-reboot-guard.") as tmp:
        root = Path(tmp)
        master = root / "master"
        (master / "scripts").mkdir(parents=True)
        dest = root / "sbin"
        dest.mkdir()
        block = block.replace("/usr/local/sbin", str(dest))
        env = {**os.environ, "MASTER_DIR": str(master)}
        # rc.1 style tree: file absent, must succeed and install nothing.
        subprocess.run(["bash", "-e", "-c", block], env=env, check=True)
        assert not (dest / "allscan-reimagined-reboot").exists()
        # Newer tree: file present, must be installed.
        (master / "scripts/asr-reboot-helper.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        subprocess.run(["bash", "-e", "-c", block], env=env, check=True)
        assert (dest / "allscan-reimagined-reboot").is_file()
        # Rolling back to a tree without it removes the newer helper.
        (master / "scripts/asr-reboot-helper.sh").unlink()
        subprocess.run(["bash", "-e", "-c", block], env=env, check=True)
        assert not (dest / "allscan-reimagined-reboot").exists()
    # The next one: any script reapply installs unguarded must exist in the oldest rollback target (rc.1).
    baseline = REAPPLY_UNGUARDED_RC1_SCRIPTS
    names = set(re.findall(r'\$MASTER_DIR/scripts/([A-Za-z0-9_.-]+)', reapply))
    guarded = set(re.findall(r'if \[ -f "\$MASTER_DIR/scripts/([A-Za-z0-9_.-]+)"', reapply))
    missing = sorted(names - guarded - baseline)
    assert not missing, f"reapply installs scripts the rc.1 rollback target lacks, unguarded: {missing}"


def self_test(*, model_only: bool = False) -> None:
    if not model_only:
        script_path = Path(__file__).resolve()
        layout_candidates = [
            (
                script_path.parents[1] / "install.sh",
                script_path.parents[1] / "scripts",
            ),
            (
                script_path.parents[2] / "install.sh",
                script_path.parent,
            ),
        ]
        installer, scripts_dir = next(
            (
                (candidate_installer, candidate_scripts)
                for candidate_installer, candidate_scripts in layout_candidates
                if candidate_installer.is_file()
                and (candidate_scripts / "asr-reapply.sh").is_file()
                and (candidate_scripts / "asr-integrity-check.sh").is_file()
            ),
            layout_candidates[0],
        )
        assert_installer_order(installer)
        exercise_rollback_keeps_maintenance_workers(installer)
        exercise_official_stock_upgrade_recovery(installer, scripts_dir)
        exercise_zello_installed_layout(scripts_dir)
        exercise_reapply_kick_admin_guard(scripts_dir)
        exercise_reapply_reboot_helper_guard(scripts_dir)
        exercise_zello_external_runtime(scripts_dir)
        assert_lifecycle_reapply_contract(
            scripts_dir / "asr-reapply.sh",
            scripts_dir / "asr-integrity-check.sh",
        )
        exercise_rollback_reapply_older_tree(scripts_dir / "asr-reapply.sh")
    # Cover every injected interruption for fresh installs, same-version
    # replacements, and upgrades to a different version. All use temp dirs.
    failure_steps = (
        "after_previous_move",
        "before_release_install",
        "after_release_install",
        "during_current_link_swap",
        "after_current_link_swap",
    )
    release_pairs = (
        (None, "1.0.0-beta.6.1"),
        ("1.0.0-beta.5.11", "1.0.0-beta.5.11"),
        ("1.0.0-beta.6", "1.0.0-beta.6.1"),
    )
    cases = tuple(
        (initial, new, failure)
        for initial, new in release_pairs
        for failure in (*failure_steps, None)
    )
    for initial, new, failure in cases:
        with tempfile.TemporaryDirectory(
            prefix="asr-installer-rollback-self-test."
        ) as temporary:
            exercise_release_swap(
                Path(temporary),
                initial_version=initial,
                new_version=new,
                failure_step=failure,
            )
    for outcome in (
        "success",
        "declined",
        "download-failed",
        "installer-failed",
        "missing-stock",
        "missing-metadata",
        "wrong-version",
        "incompatible",
        "asr-failed-after-official",
    ):
        with tempfile.TemporaryDirectory(
            prefix=f"asr-installer-fresh-{outcome}."
        ) as temporary:
            exercise_fresh_install_path(Path(temporary), outcome)
    with tempfile.TemporaryDirectory(
        prefix="asr-installer-existing-shared-baseline."
    ) as temporary:
        exercise_existing_shared_baseline(Path(temporary))
    with tempfile.TemporaryDirectory(
        prefix="asr-installer-migration-failure-self-test."
    ) as temporary:
        exercise_migration_failure(Path(temporary))
    with tempfile.TemporaryDirectory(
        prefix="asr-installer-live-schema1-failure-self-test."
    ) as temporary:
        exercise_live_schema1_cleanup(Path(temporary))
    with tempfile.TemporaryDirectory(
        prefix="asr-installer-legacy-overlay-backup-self-test."
    ) as temporary:
        exercise_installer_webroot_backup_exclusions(Path(temporary), "allscan")
    with tempfile.TemporaryDirectory(
        prefix="asr-installer-schema2-backup-self-test."
    ) as temporary:
        exercise_installer_webroot_backup_exclusions(Path(temporary), "asr")
    with tempfile.TemporaryDirectory(
        prefix="asr-installer-orphan-wiring-self-test."
    ) as temporary:
        exercise_orphan_wiring_cleanup(Path(temporary))
    print("ASR installer rollback self-test: ok")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--self-test", action="store_true", help="Run temp-only regression tests"
    )
    parser.add_argument(
        "--model-only",
        action="store_true",
        help="Skip the source-order contract when install.sh is not packaged",
    )
    args = parser.parse_args()
    if not args.self_test:
        parser.error("this helper only supports --self-test")
    self_test(model_only=args.model_only)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
