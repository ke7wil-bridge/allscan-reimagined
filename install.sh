#!/bin/bash
set -Eeuo pipefail

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "ERROR: Root is required. Run sudo -i, confirm a root@...# prompt, then run this installer again." >&2
  exit 1
fi
umask 022

# Keep bootstrap, preflight, subprocesses, and the official AllScan installer
# on one operator-selected temporary filesystem. ASR_STAGE_DIR takes priority;
# TMPDIR is the standard fallback for direct installer runs.
# Automatically recover from small/noexec default staging without overriding
# an explicit operator-selected directory. The preflight still verifies the
# combined disk budget before any package changes.
requested_stage=${ASR_STAGE_DIR:-${TMPDIR:-/var/tmp}}
if [ -z "${ASR_STAGE_DIR:-}" ] && [ -z "${TMPDIR:-}" ]; then
  stage_free=$(df -Pk /var/tmp 2>/dev/null | awk 'NR==2 {print $4}')
  stage_options=$(findmnt -n -T /var/tmp -o OPTIONS 2>/dev/null || true)
  if [ -z "$stage_free" ] || [ "$stage_free" -lt 131072 ] || [[ ",$stage_options," == *,noexec,* ]]; then
    if [ -d /opt ] && [ -w /opt ] && [ -x /opt ]; then
      requested_stage=/opt
      echo "ASR staging: /var/tmp unsuitable; trying /opt (preflight will verify capacity)."
    fi
  fi
fi
case "$requested_stage" in
  /*) ;;
  *) echo "ERROR: ASR_STAGE_DIR/TMPDIR must be an existing absolute directory." >&2; exit 1 ;;
esac
if [ ! -d "$requested_stage" ] || [ ! -w "$requested_stage" ] || [ ! -x "$requested_stage" ]; then
  echo "ERROR: ASR staging directory is not an accessible writable directory: $requested_stage" >&2
  exit 1
fi
ASR_STAGE_DIR=$(cd -P -- "$requested_stage" && pwd -P)
TMPDIR=$ASR_STAGE_DIR
export ASR_STAGE_DIR TMPDIR

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ASR_VERSION=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$SCRIPT_DIR/package.json")
ASR_VERSION_LABEL="v$(printf '%s' "$ASR_VERSION" | sed -E 's/-beta\.([0-9]+)/ Beta \1/; s/-test/ Test/; s/-/ /g')"
BROWSER_UPDATE=0
if [ "$#" -eq 1 ] && [ "$1" = "--browser-update" ]; then
  BROWSER_UPDATE=1
elif [ "$#" -ne 0 ]; then
  echo "ERROR: Unsupported installer argument." >&2
  exit 2
fi
ASR_BACKUP_RETENTION="${ASR_BACKUP_RETENTION:-10}"
PAYLOAD_DIR="$SCRIPT_DIR/payload"
RELEASE_DIR="/opt/allscan-reimagined/releases/$ASR_VERSION"
BACKUP_DIR="/root/allscan-reimagined-backups/$(date +%Y%m%d-%H%M%S)"
OFFICIAL_INSTALLER_URL="https://raw.githubusercontent.com/davidgsd/AllScan/main/AllScanInstallUpdate.php"
CHANGES_STARTED=0
RELEASE_STAGE=""
RELEASE_PREVIOUS=""
RELEASE_REPLACED=0
RELEASE_PREVIOUS_ARMED=0
CURRENT_LINK_PREVIOUS=""
CURRENT_LINK_CHANGED=0
PRIOR_ASR_CAN_REAPPLY=0
PRIOR_ASR_WIRING_VALID=0
MIGRATED_STOCK_ARMED=0
MIGRATED_STOCK_DIR=""
REAPPLY_PATH_WAS_ENABLED=0
REAPPLY_PATH_WAS_ACTIVE=0
REAPPLY_TIMER_WAS_ENABLED=0
REAPPLY_TIMER_WAS_ACTIVE=0
FIXED_RECOVERY_TIMER_WAS_ENABLED=0
FIXED_RECOVERY_TIMER_WAS_ACTIVE=0
REAPPLY_STATES_CAPTURED=0
ALLSCAN_OLD_ARMED=0
ALLSCAN_OLD_BACKUP=""
ASR_WEB_WAS_PRESENT=0
ASR_FRIENDLY_NAMES_DROPIN_WAS_PRESENT=0
OFFICIAL_INSTALL_ATTEMPTED=0
OFFICIAL_SHARED_BASELINE_CAPTURED=0
STOCK_UPGRADE_BACKED_UP=0
ASR_LOOPBACK_BASE_URL=""
STOCK_PREVIOUS_ARMED=0
STOCK_PREVIOUS_DIR=""
STOCK_STAGE_PARENT=""

# Structured, intentionally minimal diagnostics: never copy command output,
# environment, tokens, passwords, configuration files, or full paths here.
ASR_INSTALL_DIAGNOSTICS="/var/log/allscan-reimagined-install.log"
asr_diagnostic() {
  local event="$1"
  case "$event" in
    started|preflight-passed|rollback-started|rollback-finished|completed|failed) ;;
    *) return 2 ;;
  esac
  # Never follow a pre-existing symlink to an unrelated file.
  [ ! -L "$ASR_INSTALL_DIAGNOSTICS" ] || return 0
  [ ! -e "$ASR_INSTALL_DIAGNOSTICS" ] || [ -f "$ASR_INSTALL_DIAGNOSTICS" ] || return 0
  (umask 077; printf '%s event=%s version=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$event" "$ASR_VERSION" >> "$ASR_INSTALL_DIAGNOSTICS") 2>/dev/null || true
}
asr_diagnostic started
# Record unsuccessful exits, including preflight failures before rollback is armed.
# EXIT runs after ERR/INT/TERM rollback and does not change the exit status.
trap 'asr_install_exit_status=$?; if [ "$asr_install_exit_status" -ne 0 ]; then asr_diagnostic failed; fi' EXIT
fail() { printf 'ERROR: %s\n' "$*" >&2; return 1; }
validate_command() {
  local description="$1"
  shift
  if ! "$@"; then
    fail "Validation failed: $description"
  fi
}
restore_runtime_backup() {
  [ -d "$BACKUP_DIR/runtime" ] || return 0
  mkdir -p "$ASR_WEB_DIR"
  for runtime_file in connected-clients.json asr-connected-clients.json zello-status-data.json; do
    [ -f "$BACKUP_DIR/runtime/$runtime_file" ] && cp -p "$BACKUP_DIR/runtime/$runtime_file" "$ASR_WEB_DIR/$runtime_file"
  done
  for runtime_dir in img asr-user-content; do
    [ -d "$BACKUP_DIR/runtime/$runtime_dir" ] && cp -a "$BACKUP_DIR/runtime/$runtime_dir" "$ASR_WEB_DIR/$runtime_dir"
  done
}

restore_shared_backup() {
  local restore_stock_shared=1 scheduler_tmp
  [ -d "$BACKUP_DIR/runtime" ] || return 0
  if [ "$OFFICIAL_INSTALL_ATTEMPTED" -eq 1 ] \
    && [ "$OFFICIAL_SHARED_BASELINE_CAPTURED" -eq 0 ] \
    && [ "$STOCK_UPGRADE_BACKED_UP" -eq 0 ]; then
    restore_stock_shared=0
    echo "Preserving shared files from the incomplete official AllScan installation." >&2
  fi
  if [ "$restore_stock_shared" -eq 1 ]; then
    if [ -f "$BACKUP_DIR/runtime/etc-favorites.ini" ]; then
      mkdir -p /etc/allscan
      install -o root -g "$WEB_GROUP" -m 664 "$BACKUP_DIR/runtime/etc-favorites.ini" /etc/allscan/favorites.ini
    elif [ -f "$BACKUP_DIR/runtime/etc-favorites.ini.absent" ]; then
      rm -f /etc/allscan/favorites.ini
    fi
  fi
  if [ -f "$BACKUP_DIR/runtime/tgif-daemon-environment" ]; then
    mkdir -p /etc/allscan-reimagined
    install -o root -g root -m 600 "$BACKUP_DIR/runtime/tgif-daemon-environment" /etc/allscan-reimagined/connected-clients-daemon.env
  elif [ -f "$BACKUP_DIR/runtime/tgif-daemon-environment.absent" ]; then
    rm -f /etc/allscan-reimagined/connected-clients-daemon.env
  fi
  if [ -f "$BACKUP_DIR/runtime/tgif-token-dropin" ]; then
    mkdir -p /etc/systemd/system/connected-clients-daemon.service.d
    install -o root -g root -m 644 "$BACKUP_DIR/runtime/tgif-token-dropin" /etc/systemd/system/connected-clients-daemon.service.d/tgif-token.conf
  elif [ -f "$BACKUP_DIR/runtime/tgif-token-dropin.absent" ]; then
    rm -f /etc/systemd/system/connected-clients-daemon.service.d/tgif-token.conf
  fi
  if [ "$restore_stock_shared" -eq 1 ]; then
    if [ -f "$BACKUP_DIR/allscan.db" ]; then
      install -d -o root -g "$WEB_GROUP" -m 775 /etc/allscan
      install -o "$WEB_GROUP" -g "$WEB_GROUP" -m 660 \
        "$BACKUP_DIR/allscan.db" /etc/allscan/allscan.db
    elif [ -f "$BACKUP_DIR/allscan.db.absent" ]; then
      rm -f /etc/allscan/allscan.db
    fi
    for scheduler_file in schedule.json schedule.activity schedule.heartbeat schedule.log schedule.pending.json schedule.state.json schedule.history.jsonl; do
      if [ -f "$BACKUP_DIR/runtime/allscan-scheduler/$scheduler_file" ]; then
        install -d -o root -g "$WEB_GROUP" -m 775 /etc/allscan
        [ ! -L "$BACKUP_DIR/runtime/allscan-scheduler/$scheduler_file" ] || continue
        scheduler_tmp=$(mktemp "/etc/allscan/.${scheduler_file}.rollback.XXXXXX")
        cp -p "$BACKUP_DIR/runtime/allscan-scheduler/$scheduler_file" "$scheduler_tmp"
        # Finalized backups are root-only 0600; the web server owns scheduler state (#129).
        chown "$WEB_USER:$WEB_GROUP" "$scheduler_tmp"
        chmod 660 "$scheduler_tmp"
        mv -fT "$scheduler_tmp" "/etc/allscan/$scheduler_file"
      elif [ -f "$BACKUP_DIR/runtime/allscan-scheduler/$scheduler_file.absent" ]; then
        rm -f "/etc/allscan/$scheduler_file"
      fi
    done
    if command -v crontab >/dev/null 2>&1; then
      if [ -f "$BACKUP_DIR/runtime/allscan-scheduler/web.crontab" ]; then
        crontab -u "$WEB_USER" "$BACKUP_DIR/runtime/allscan-scheduler/web.crontab"
      elif [ -f "$BACKUP_DIR/runtime/allscan-scheduler/web.crontab.absent" ]; then
        crontab -u "$WEB_USER" -r 2>/dev/null || true
      fi
    fi
  fi
  # Settings writes config.json atomically as the web-server user. Keep the
  # directory writable by that group when restoring an installation backup.
  install -d -o root -g "$WEB_GROUP" -m 775 /etc/allscan-reimagined
  for protected in config.json secrets.json station-map-cache.json; do
    if [ -f "$BACKUP_DIR/runtime/protected/$protected" ]; then
      # Replace, never write through, a link in this web-writable directory.
      cp -p --remove-destination "$BACKUP_DIR/runtime/protected/$protected" "/etc/allscan-reimagined/$protected"
    elif [ -f "$BACKUP_DIR/runtime/protected/$protected.absent" ]; then
      rm -f "/etc/allscan-reimagined/$protected"
    fi
  done
  systemctl daemon-reload 2>/dev/null || true
}

backup_scheduler_state() {
  local scheduler_dir="$BACKUP_DIR/runtime/allscan-scheduler" scheduler_file cron_status
  install -d -o root -g root -m 700 "$scheduler_dir"
  for scheduler_file in schedule.json schedule.activity schedule.heartbeat schedule.log schedule.pending.json schedule.state.json schedule.history.jsonl; do
    if [ -L "/etc/allscan/$scheduler_file" ]; then
      fail "Refusing to back up unsafe AllScan scheduler state: $scheduler_file"
    elif [ -f "/etc/allscan/$scheduler_file" ]; then
      cp -p "/etc/allscan/$scheduler_file" "$scheduler_dir/$scheduler_file"
    else
      : > "$scheduler_dir/$scheduler_file.absent"
    fi
  done
  if command -v crontab >/dev/null 2>&1; then
    if crontab -u "$WEB_USER" -l > "$scheduler_dir/web.crontab.tmp" 2>/dev/null; then
      mv "$scheduler_dir/web.crontab.tmp" "$scheduler_dir/web.crontab"
    else
      cron_status=$?
      if [ "$cron_status" -eq 1 ] && [ ! -s "$scheduler_dir/web.crontab.tmp" ]; then
        rm -f "$scheduler_dir/web.crontab.tmp"
        : > "$scheduler_dir/web.crontab.absent"
      else
        rm -f "$scheduler_dir/web.crontab.tmp"
        fail "Unable to back up the web account crontab."
      fi
    fi
  else
    : > "$scheduler_dir/web.crontab.unavailable"
  fi
  chmod -R go-rwx "$scheduler_dir"
}

reconcile_scheduler_crontab() {
  local mode="$1" before after cron_status
  command -v crontab >/dev/null 2>&1 || return 0
  before=$(mktemp)
  after=$(mktemp)
  if crontab -u "$WEB_USER" -l > "$before" 2>/dev/null; then
    :
  else
    cron_status=$?
    if [ "$cron_status" -eq 1 ] && [ ! -s "$before" ]; then
      rm -f "$before" "$after"
      return 0
    fi
    rm -f "$before" "$after"
    fail "Unable to inspect the AllScan scheduler crontab."
  fi
  if [ "$mode" = "disable" ]; then
    awk '!(/runSchedule\.php/ && $0 !~ /^[[:space:]]*#/)' "$before" > "$after"
  else
    awk '/runSchedule\.php/ && $0 !~ /^[[:space:]]*#/ { if (seen++) next } { print }' \
      "$before" > "$after"
  fi
  if ! cmp -s "$before" "$after"; then
    crontab -u "$WEB_USER" "$after" \
      || { rm -f "$before" "$after"; fail "Unable to reconcile the AllScan scheduler crontab."; }
  fi
  rm -f "$before" "$after"
}

stock_has_native_scheduler() {
  case "$1" in
    v1.06|v1.07|v1.08|v1.09|v1.10|v1.14) return 0 ;;
    *) return 1 ;;
  esac
}

capture_official_shared_baseline() {
  local stage="$BACKUP_DIR/.official-shared-baseline.new.$$"
  rm -rf "$stage"
  install -d -m 700 "$stage/runtime"
  if [ -f /etc/allscan/favorites.ini ]; then
    install -m 600 /etc/allscan/favorites.ini "$stage/runtime/etc-favorites.ini"
  else
    : > "$stage/runtime/etc-favorites.ini.absent"
  fi
  if ! stock_has_native_scheduler "$latest_version" && [ -f /etc/allscan/allscan.db ]; then
    install -m 600 /etc/allscan/allscan.db "$stage/allscan.db"
  elif ! stock_has_native_scheduler "$latest_version"; then
    : > "$stage/allscan.db.absent"
  fi

  # Invalidate the rollback entry before replacing its shared-file baseline.
  # If anything below fails, the incomplete backup cannot be selected later.
  rm -f "$BACKUP_DIR/manifest.json"
  rm -f \
    "$BACKUP_DIR/runtime/etc-favorites.ini" \
    "$BACKUP_DIR/runtime/etc-favorites.ini.absent"
  if ! stock_has_native_scheduler "$latest_version"; then
    rm -f "$BACKUP_DIR/allscan.db" "$BACKUP_DIR/allscan.db.absent"
  fi
  cp -a "$stage/runtime/." "$BACKUP_DIR/runtime/"
  find "$stage" -mindepth 1 -maxdepth 1 -type f -exec cp -p {} "$BACKUP_DIR/" \;
  rm -rf "$stage"
  python3 "$PAYLOAD_DIR/scripts/asr-rollback.py" \
    finalize-backup "$BACKUP_DIR" "$PRE_UPDATE_ASR_VERSION"
  OFFICIAL_SHARED_BASELINE_CAPTURED=1
}

restore_prior_reapply_units() {
  local unit backup
  for unit in \
    allscan-reimagined-reapply.service \
    allscan-reimagined-reapply.path \
    allscan-reimagined-reapply.timer \
    allscan-reimagined-reapply-delayed.timer \
    allscan-reimagined-fixed-bridge-recovery.service \
    allscan-reimagined-fixed-bridge-recovery.timer \
    allscan-reimagined-startup-bridge-summary.service \
    allscan-reimagined-net-bridge-recovery.service \
    allscan-reimagined-standard-bridge-status.service \
    allscan-reimagined-bridge-audio-telemetry.service \
    allscan-reimagined-m17-bridge@.service \
    allscan-reimagined-global-ban-expire.service \
    allscan-reimagined-global-ban-expire.timer \
    allscan-reimagined-node-diagnostics.service \
    allscan-reimagined-node-diagnostics.timer \
    allscan-reimagined-post-reboot-health.service \
    allscan-reimagined-post-reboot-health.timer \
    allscan-reimagined-version-drift.service \
    allscan-reimagined-version-drift.timer; do
    backup="$BACKUP_DIR/runtime/systemd/$unit"
    if [ -f "$backup" ]; then
      install -o root -g root -m 644 "$backup" "/etc/systemd/system/$unit"
    elif [ -f "$backup.absent" ]; then
      rm -f "/etc/systemd/system/$unit"
    fi
  done
}

backup_bridge_owned_units() {
  local unit_path unit_name
  install -d -o root -g root -m 700 "$BACKUP_DIR/runtime/bridge-systemd"
  while IFS= read -r unit_path; do
    [ -f "$unit_path" ] && [ ! -L "$unit_path" ] || continue
    unit_name=${unit_path##*/}
    cp -p "$unit_path" "$BACKUP_DIR/runtime/bridge-systemd/$unit_name"
  done < <(python3 - /var/lib/allscan-reimagined/bridge-setup/installations <<'PY'
import json
from pathlib import Path
import re
import sys

manifest_dir = Path(sys.argv[1])
unit_dir = Path("/etc/systemd/system")
unit_name = re.compile(r"[A-Za-z0-9_.@-]+\.service")
owned_units = set()
if manifest_dir.is_dir():
    for manifest in manifest_dir.glob("*.json"):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        for owned_file in payload.get("ownedFiles", []):
            if not isinstance(owned_file, str):
                continue
            path = Path(owned_file)
            if path.parent == unit_dir and unit_name.fullmatch(path.name):
                owned_units.add(str(path))
for path in sorted(owned_units):
    print(path)
PY
  )
}

restore_bridge_owned_units() {
  local backup unit_name
  for backup in "$BACKUP_DIR"/runtime/bridge-systemd/*.service; do
    [ -f "$backup" ] && [ ! -L "$backup" ] || continue
    unit_name=${backup##*/}
    case "$unit_name" in
      *[!A-Za-z0-9_.@-]*) continue ;;
      *.service) ;;
      *) continue ;;
    esac
    install -o root -g root -m 644 "$backup" "/etc/systemd/system/$unit_name"
  done
}

# The browser updater and rollback workers run this installer from inside
# allscan-reimagined-update@/rollback@ units. Deleting a running unit's file
# and reloading systemd drops it to the default 90 s start timeout, which then
# kills the whole job, including this rollback (#669). Keep those unit files
# and helpers in place; the prior release's reapply rewrites them.
ASR_MAINTENANCE_WORKER_FILES="allscan-reimagined-update@.service allscan-reimagined-rollback@.service allscan-reimagined-updater allscan-reimagined-rollback"
# The ASTAPI collector keeps running through a rollback; deleting its unit
# leaves a "not-found" service that nothing restarts. The prior reapply
# rewrites it in place.
ASR_LIVE_SERVICE_FILES="allscan-reimagined-astapi.service"

asr_maintenance_worker_file() {
  case " $ASR_MAINTENANCE_WORKER_FILES $ASR_LIVE_SERVICE_FILES " in
    *" ${1##*/} "*) return 0 ;;
  esac
  return 1
}

asr_maintenance_worker_active() {
  systemctl list-units --no-legend --plain --state=active,activating,deactivating \
    'allscan-reimagined-update@*.service' 'allscan-reimagined-rollback@*.service' \
    2>/dev/null | grep -q .
}

remove_asr_managed_wiring() {
  local managed_path
  systemctl disable --now \
    allscan-reimagined-reapply.path \
    allscan-reimagined-reapply.timer \
    allscan-reimagined-reapply-delayed.timer \
    allscan-reimagined-fixed-bridge-recovery.timer \
    allscan-reimagined-fixed-bridge-recovery.service \
    allscan-reimagined-startup-bridge-summary.service \
    allscan-reimagined-net-bridge-recovery.service \
    allscan-reimagined-release-check.timer \
    allscan-reimagined-beacon-update-check.timer \
    allscan-reimagined-beacon-update-check.service \
    allscan-reimagined-beacon-runtime-update.timer \
    allscan-reimagined-beacon-runtime-update.service \
    allscan-reimagined-standard-bridge-status.service \
    allscan-reimagined-bridge-audio-telemetry.service \
    allscan-reimagined-dmr-net-live.service \
    allscan-reimagined-ysf-net-live.service \
    allscan-reimagined-p25-bridge-status.service \
    allscan-reimagined-nxdn-bridge-status.service \
    allscan-reimagined-ysf-hosts-refresh.service \
    allscan-reimagined-ysf-hosts-refresh.timer \
    allscan-reimagined-bridge-clients.timer \
    allscan-reimagined-connected-clients-maintenance.timer \
    allscan-reimagined-tgif-user-sessions.service \
    allscan-reimagined-tgif-user-sessions.timer >/dev/null 2>&1 || true
  systemctl stop 'allscan-reimagined-m17-bridge@*.service' >/dev/null 2>&1 || true
  for m17_unit_link in /etc/systemd/system/multi-user.target.wants/allscan-reimagined-m17-bridge@*.service; do
    [ -L "$m17_unit_link" ] || continue
    systemctl disable "${m17_unit_link##*/}" >/dev/null 2>&1 || true
  done
  command -v a2disconf >/dev/null 2>&1 \
    && a2disconf allscan-reimagined >/dev/null 2>&1 || true
  for managed_path in \
    /usr/local/sbin/allscan-reimagined-* \
    /etc/systemd/system/allscan-reimagined-*.service; do
    asr_maintenance_worker_file "$managed_path" && continue
    rm -f -- "$managed_path"
  done
  rm -f \
    /usr/local/bin/allscan_wt_clients.sh \
    /usr/local/sbin/asr_bridge_status.py \
    /etc/systemd/system/allscan-reimagined-*.path \
    /etc/systemd/system/allscan-reimagined-*.timer \
    /etc/cron.d/allscan-reimagined-* \
    /etc/tmpfiles.d/allscan-reimagined.conf \
    /etc/sudoers.d/allscan-reimagined \
    /etc/apache2/conf-available/allscan-reimagined.conf \
    /etc/systemd/system/asl3-update-astdb.service.d/allscan-reimagined-friendly-names.conf
  rmdir /etc/systemd/system/asl3-update-astdb.service.d >/dev/null 2>&1 || true
  systemctl daemon-reload >/dev/null 2>&1 || true
}

restore_reapply_unit_states() {
  local unit enabled active
  for unit in path timer; do
    if [ "$unit" = "path" ]; then
      enabled=$REAPPLY_PATH_WAS_ENABLED
      active=$REAPPLY_PATH_WAS_ACTIVE
    else
      enabled=$REAPPLY_TIMER_WAS_ENABLED
      active=$REAPPLY_TIMER_WAS_ACTIVE
    fi
    if [ "$enabled" -eq 1 ]; then
      systemctl enable "allscan-reimagined-reapply.$unit" >/dev/null 2>&1 || true
    else
      systemctl disable "allscan-reimagined-reapply.$unit" >/dev/null 2>&1 || true
    fi
    if [ "$active" -eq 1 ]; then
      systemctl start "allscan-reimagined-reapply.$unit" >/dev/null 2>&1 || true
    else
      systemctl stop "allscan-reimagined-reapply.$unit" >/dev/null 2>&1 || true
    fi
  done
  if [ "$FIXED_RECOVERY_TIMER_WAS_ENABLED" -eq 1 ]; then
    systemctl enable allscan-reimagined-fixed-bridge-recovery.timer >/dev/null 2>&1 || true
  else
    systemctl disable allscan-reimagined-fixed-bridge-recovery.timer >/dev/null 2>&1 || true
  fi
  if [ "$FIXED_RECOVERY_TIMER_WAS_ACTIVE" -eq 1 ]; then
    systemctl start allscan-reimagined-fixed-bridge-recovery.timer >/dev/null 2>&1 || true
  else
    systemctl stop allscan-reimagined-fixed-bridge-recovery.timer >/dev/null 2>&1 || true
  fi
}

# Restore the validated pre-upgrade stock tree before reapplying the previous
# ASR overlay. Stage beside the active tree so both renames stay on one filesystem.
restore_official_stock_upgrade() {
  local stage
  stage=$(mktemp -d "$WEB_ROOT/.allscan-official-recovery.XXXXXX") || return 1
  if ! python3 - "$PAYLOAD_DIR/scripts/asr-rollback.py" "$BACKUP_DIR/stock-allscan.tar.gz" "$stage/extracted" <<'PYRESTORE'
import json
import runpy
import sys
from pathlib import Path

helper = runpy.run_path(sys.argv[1])
archive = Path(sys.argv[2])
manifest = json.loads((archive.parent / "manifest.json").read_text())
if manifest["artifacts"]["stock"] != helper["artifact_record"](archive.parent, archive.name, "stock"):
    raise ValueError("Stock recovery archive does not match its manifest")
helper["extract_archive"](archive, Path(sys.argv[3]), "stock")
PYRESTORE
  then
    rm -rf -- "$stage"
    return 1
  fi
  if [ ! -d "$stage/extracted/allscan" ]; then
    rm -rf -- "$stage"
    return 1
  fi
  if [ -e "$STOCK_ALLSCAN_DIR" ] || [ -L "$STOCK_ALLSCAN_DIR" ]; then
    mv -- "$STOCK_ALLSCAN_DIR" "$stage/previous" || return 1
  fi
  if ! mv -- "$stage/extracted/allscan" "$STOCK_ALLSCAN_DIR"; then
    if [ -e "$stage/previous" ] || [ -L "$stage/previous" ]; then
      mv -- "$stage/previous" "$STOCK_ALLSCAN_DIR" || true
    fi
    return 1
  fi
  rm -rf -- "$stage"
}

rollback_on_error() {
  status="${1:-$?}"
  trap - ERR INT TERM
  set +e
  asr_diagnostic rollback-started
  if [ "$OFFICIAL_INSTALL_ATTEMPTED" -eq 1 ] && [ "$STOCK_UPGRADE_BACKED_UP" -eq 1 ]; then
    if ! restore_official_stock_upgrade; then
      echo "ERROR: Stock AllScan recovery failed; preserved backup requires administrator attention." >&2
      # Do not apply a previous overlay or shared DB against an unverified backend.
      exit "$status"
    fi
  fi
  if [ "$OFFICIAL_INSTALL_ATTEMPTED" -eq 1 ] \
    && [ "$OFFICIAL_SHARED_BASELINE_CAPTURED" -eq 0 ] \
    && [ "$STOCK_UPGRADE_BACKED_UP" -eq 0 ]; then
    rm -f "$BACKUP_DIR/manifest.json"
  fi
  [ -n "$RELEASE_STAGE" ] && rm -rf "$RELEASE_STAGE"
  if [ "$RELEASE_REPLACED" -eq 1 ]; then
    rm -rf "$RELEASE_DIR"
  fi
  if [ "$RELEASE_PREVIOUS_ARMED" -eq 1 ] && [ -d "$RELEASE_PREVIOUS" ]; then
    rm -rf "$RELEASE_DIR"
    mv "$RELEASE_PREVIOUS" "$RELEASE_DIR"
  fi
  if [ "$CURRENT_LINK_CHANGED" -eq 1 ]; then
    if [ "$PRIOR_ASR_CAN_REAPPLY" -eq 1 ] && [ -d "$CURRENT_LINK_PREVIOUS" ]; then
      ln -sfn "$CURRENT_LINK_PREVIOUS" /opt/allscan-reimagined/current
    else
      rm -f /opt/allscan-reimagined/current
    fi
  fi
  if [ "$MIGRATED_STOCK_ARMED" -eq 1 ] && [ -d "$MIGRATED_STOCK_DIR" ]; then
    rm -rf -- "$STOCK_ALLSCAN_DIR"
    mv "$MIGRATED_STOCK_DIR" "$STOCK_ALLSCAN_DIR"
  fi
  if [ "$STOCK_PREVIOUS_ARMED" -eq 1 ] && [ -d "$STOCK_PREVIOUS_DIR" ]; then
    rm -rf -- "$STOCK_ALLSCAN_DIR"
    mv "$STOCK_PREVIOUS_DIR" "$STOCK_ALLSCAN_DIR"
  fi
  [ -n "$STOCK_STAGE_PARENT" ] && rm -rf -- "$STOCK_STAGE_PARENT"
  if [ "$ALLSCAN_OLD_ARMED" -eq 1 ] && [ -d "$ALLSCAN_OLD_BACKUP" ]; then
    [ -e "$WEB_ROOT/allscan-old" ] && mv "$WEB_ROOT/allscan-old" "$BACKUP_DIR/failed-allscan-old"
    mv "$ALLSCAN_OLD_BACKUP" "$WEB_ROOT/allscan-old"
  fi
  if [ "$CHANGES_STARTED" -eq 1 ] && [ -f "$BACKUP_DIR/asr-webroot.tar.gz" ]; then
    echo
    echo "Installation failed. Restoring the previous AllScan Reimagined tree..." >&2
    [ -d "$ASR_WEB_DIR" ] && mv "$ASR_WEB_DIR" "$BACKUP_DIR/failed-asr"
    tar -xzf "$BACKUP_DIR/asr-webroot.tar.gz" -C "$WEB_ROOT"
    restore_runtime_backup
    echo "Previous AllScan Reimagined tree restored." >&2
  elif [ "$CHANGES_STARTED" -eq 1 ] && [ -f "$BACKUP_DIR/asr-webroot.absent" ]; then
    rm -rf -- "$ASR_WEB_DIR"
  fi
  restore_shared_backup
  if [ "$CHANGES_STARTED" -eq 1 ]; then
    remove_asr_managed_wiring
    local prior_reapply_healthy=1 managed_path
    if [ "$PRIOR_ASR_CAN_REAPPLY" -eq 1 ]; then
      install -o root -g root -m 755 "$CURRENT_LINK_PREVIOUS/scripts/asr-reapply.sh" \
        /usr/local/sbin/allscan-reimagined-reapply
      [ -f "$CURRENT_LINK_PREVIOUS/scripts/asr-integrity-check.sh" ] && \
        install -o root -g root -m 755 "$CURRENT_LINK_PREVIOUS/scripts/asr-integrity-check.sh" \
          /usr/local/sbin/allscan-reimagined-integrity-check
      prior_reapply_output=$(
        ASR_INSTALL_LOCK_HELD=1 ASR_ROLLBACK_MODE=1 \
          bash "$CURRENT_LINK_PREVIOUS/scripts/asr-reapply.sh" 2>&1
      )
      prior_reapply_status=$?
      if [ "$prior_reapply_status" -ne 0 ]; then
        prior_reapply_healthy=0
        echo "WARNING: The previous ASR persistence wiring could not be fully reapplied." >&2
        printf '%s\n' "$prior_reapply_output" >&2
      fi
      # The previous release may predate the projection coordinator.
      # Reconcile against its actually restored native API using the new,
      # already verified payload before reporting successful recovery.
      if [ "$ASR_WEB_DIR" = /var/www/html/asr ] \
        && ! python3 "$PAYLOAD_DIR/scripts/asr-install-preflight.py" --isolated-api-reconcile; then
        prior_reapply_healthy=0
        echo "WARNING: ASRPlus reviewed projection recovery requires administrator attention." >&2
      fi
      if [ -f "$BACKUP_DIR/asr-webroot.tar.gz" ] \
        && ! python3 "$PAYLOAD_DIR/scripts/asr-rollback.py" restore-webroot-links \
          "$BACKUP_DIR/asr-webroot.tar.gz" "$ASR_WEB_DIR" >/dev/null; then
        echo "WARNING: Preserved webroot links could not be fully restored." >&2
      fi
    fi
    for helper_spec in \
      "scripts/asr-release-check.py:/usr/local/sbin/allscan-reimagined-release-check" \
      "scripts/asr-rollback.py:/usr/local/sbin/allscan-reimagined-rollback" \
      "scripts/asr-updater.py:/usr/local/sbin/allscan-reimagined-updater" \
      "scripts/asr-asterisk-read.sh:/usr/local/sbin/allscan-reimagined-asterisk-read" \
      "scripts/asr-reboot-helper.sh:/usr/local/sbin/allscan-reimagined-reboot" \
      "scripts/asr_bridge_status.py:/usr/local/sbin/allscan-reimagined-standard-bridge-status" \
      "scripts/asr-bridge-control.py:/usr/local/sbin/allscan-reimagined-bridge-control" \
      "scripts/asr-managed-dmr-net-control.py:/usr/local/sbin/allscan-reimagined-managed-dmr-net-control" \
      "scripts/asr-ysf-bridge-control.py:/usr/local/sbin/allscan-reimagined-ysf-bridge-control" \
      "scripts/asr-p25-bridge-control.py:/usr/local/sbin/allscan-reimagined-p25-bridge-control" \
      "scripts/asr-nxdn-bridge-control.py:/usr/local/sbin/allscan-reimagined-nxdn-bridge-control" \
      "scripts/asr-m17-bridge-control.py:/usr/local/sbin/allscan-reimagined-m17-bridge-control" \
      "scripts/asr-m17-usrp-connector.py:/usr/local/sbin/allscan-reimagined-m17-usrp-connector" \
      "scripts/asr-bridge-audio-telemetry.py:/usr/local/sbin/allscan-reimagined-bridge-audio-telemetry" \
      "scripts/asr-fixed-bridge-recovery.py:/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery" \
      "scripts/asr-bridge-lifecycle.py:/usr/local/sbin/allscan-reimagined-bridge-lifecycle" \
      "scripts/asr-startup-bridge-summary.py:/usr/local/sbin/allscan-reimagined-startup-bridge-summary" \
      "scripts/asr-favorites-update.py:/usr/local/sbin/allscan-reimagined-favorites-update" \
      "scripts/asr-favorites-manager.py:/usr/local/sbin/allscan-reimagined-favorites-manager"; do
      helper_source=${helper_spec%%:*}
      helper_target=${helper_spec#*:}
      if [ "$PRIOR_ASR_CAN_REAPPLY" -eq 1 ] && [ -f "$CURRENT_LINK_PREVIOUS/$helper_source" ]; then
        install -o root -g root -m 755 "$CURRENT_LINK_PREVIOUS/$helper_source" "$helper_target"
      else
        rm -f "$helper_target"
      fi
    done
    if [ "$PRIOR_ASR_CAN_REAPPLY" -eq 1 ] \
      && [ -f "$CURRENT_LINK_PREVIOUS/scripts/asr_bridge_status.py" ]; then
      install -o root -g root -m 644 \
        "$CURRENT_LINK_PREVIOUS/scripts/asr_bridge_status.py" \
        /usr/local/sbin/asr_bridge_status.py
    else
      rm -f /usr/local/sbin/asr_bridge_status.py
    fi
    if [ "$PRIOR_ASR_WIRING_VALID" -eq 1 ]; then
      restore_prior_reapply_units
      restore_bridge_owned_units
      systemctl daemon-reload 2>/dev/null || true
      if [ "$REAPPLY_STATES_CAPTURED" -eq 1 ] && [ "$prior_reapply_healthy" -eq 1 ]; then
        restore_reapply_unit_states
      elif [ "$prior_reapply_healthy" -eq 0 ]; then
        systemctl disable --now allscan-reimagined-reapply.path allscan-reimagined-reapply.timer >/dev/null 2>&1 || true
        systemctl reset-failed allscan-reimagined-reapply.service >/dev/null 2>&1 || true
        echo "WARNING: Disabled broken prior reapply triggers; ASR persistence requires repair." >&2
      fi
    else
      systemctl reset-failed \
        allscan-reimagined-reapply.service \
        allscan-reimagined-reapply.path \
        allscan-reimagined-reapply.timer \
        allscan-reimagined-reapply-delayed.timer \
        allscan-reimagined-fixed-bridge-recovery.service \
        allscan-reimagined-fixed-bridge-recovery.timer \
        allscan-reimagined-startup-bridge-summary.service \
        allscan-reimagined-net-bridge-recovery.service \
        allscan-reimagined-standard-bridge-status.service \
        allscan-reimagined-tgif-user-sessions.service \
        allscan-reimagined-tgif-user-sessions.timer >/dev/null 2>&1 || true
      rm -rf \
        /etc/allscan-reimagined \
        /var/lib/allscan-reimagined \
        /var/log/allscan-reimagined \
        /run/allscan-reimagined
      rmdir /opt/allscan-reimagined/releases /opt/allscan-reimagined >/dev/null 2>&1 || true
      if [ "$ASR_FRIENDLY_NAMES_DROPIN_WAS_PRESENT" -eq 1 ]; then
        systemctl reset-failed asl3-update-astdb.service >/dev/null 2>&1 || true
      fi
      for managed_path in $ASR_LIVE_SERVICE_FILES; do
        systemctl disable --now "$managed_path" >/dev/null 2>&1 || true
        rm -f -- "/etc/systemd/system/$managed_path"
      done
      if ! asr_maintenance_worker_active; then
        for managed_path in $ASR_MAINTENANCE_WORKER_FILES; do
          case "$managed_path" in
            *.service) rm -f -- "/etc/systemd/system/$managed_path" ;;
            *) rm -f -- "/usr/local/sbin/$managed_path" ;;
          esac
        done
        systemctl daemon-reload >/dev/null 2>&1 || true
      fi
      echo "Removed orphaned ASR persistence wiring; no valid previous ASR installation was found." >&2
    fi
  fi
  if [ "$CHANGES_STARTED" -eq 1 ] && [ -d "$STOCK_ALLSCAN_DIR" ]; then
    python3 "$PAYLOAD_DIR/scripts/asr-rollback.py" refresh-zello-stock-mount "$STOCK_ALLSCAN_DIR" \
      || echo "ERROR: Managed Zello mount recovery requires administrator attention." >&2
  fi
  systemctl reload apache2 2>/dev/null || true
  asr_diagnostic rollback-finished
  exit "$status"
}
trap 'rollback_on_error $?' ERR
trap 'rollback_on_error 130' INT TERM
has_interactive_tty() {
  [ -t 0 ] || [ -t 1 ] || [ -t 2 ]
}
ask() {
  local prompt="$1" default="${2:-y}" answer
  ASK_WAS_DEFAULT=0
  if [ "$BROWSER_UPDATE" -eq 1 ]; then
    answer="$default"
    ASK_WAS_DEFAULT=1
  elif [ -t 0 ]; then
    if ! IFS= read -r -p "$prompt " answer; then
      answer=""
    fi
  elif has_interactive_tty && [ -r /dev/tty ] && [ -w /dev/tty ]; then
    printf '%s ' "$prompt" > /dev/tty
    if ! IFS= read -r answer < /dev/tty; then
      answer=""
    fi
  else
    answer=""
  fi
  if [ -z "$answer" ]; then
    answer="$default"
    ASK_WAS_DEFAULT=1
  fi
  [[ "$answer" =~ ^[Yy]$ ]]
}

validate_loopback_after_upgrade() {
  local output_file error_file attempt error_text
  output_file=$(mktemp)
  error_file=$(mktemp)
  for attempt in 1 2 3 4 5; do
    if python3 "$RELEASE_DIR/scripts/asr-loopback-validate.py" "$@" >"$output_file" 2>"$error_file"; then
      cat "$output_file"
      rm -f "$output_file" "$error_file"
      return 0
    fi
    error_text=$(cat "$error_file")
    if [[ "$error_text" != *"loopback request failed:"* ]] \
      || [[ "$error_text" != *"timed out"* && "$error_text" != *"Connection refused"* ]] \
      || [ "$attempt" -eq 5 ]; then
      cat "$error_file" >&2
      rm -f "$output_file" "$error_file"
      return 1
    fi
    echo "Apache loopback temporarily unavailable; retrying validation (attempt $((attempt + 1))/5)..." >&2
    sleep 3
  done
}

php_web_runtime_ok() {
  local probe_name probe_path detected_base="" status=0
  # Stock AllScan's Apache hardening rejects every dot-prefixed file. Keep the
  # randomized probe visible to Apache so this checks PHP execution instead of
  # tripping the unrelated hidden-file access rule.
  probe_name="asr-php-runtime-probe.$$.$RANDOM.php"
  probe_path="$WEB_ROOT/$probe_name"
  printf '%s\n' '<?php header("Content-Type: application/json"); echo "{\"ok\":true}";' > "$probe_path"
  chmod 644 "$probe_path"
  detected_base=$(python3 "$PAYLOAD_DIR/scripts/asr-loopback-validate.py" \
    --expect json --discover "/$probe_name" 2>/dev/null) || status=$?
  rm -f "$probe_path"
  if [ "$status" -eq 0 ]; then
    ASR_LOOPBACK_BASE_URL="$detected_base"
  fi
  [ "$status" -eq 0 ]
}

ensure_php_web_runtime() {
  php_web_runtime_ok && return 0
  if command -v apt-get >/dev/null 2>&1 \
    && command -v apache2ctl >/dev/null 2>&1 \
    && systemctl is-active --quiet apache2; then
    echo "Installing required Apache PHP runtime: libapache2-mod-php"
    DEBIAN_FRONTEND=noninteractive apt-get update \
      || fail "Could not refresh package metadata required for the Apache PHP runtime"
    DEBIAN_FRONTEND=noninteractive apt-get install -y libapache2-mod-php \
      || fail "Could not install the required Apache PHP runtime"
    # Debian may install the generic package without enabling the versioned
    # Apache module on an existing ASL3 configuration. Enable the installed
    # module explicitly before restarting Apache.
    php_module=$(find /etc/apache2/mods-available -maxdepth 1 -type f -name 'php*.load' -printf '%f\n' 2>/dev/null \
      | sed 's/\.load$//' | sort -V | tail -1)
    [ -n "$php_module" ] || fail "The Apache PHP module was installed but no module definition was found"
    a2enmod "$php_module" >/dev/null \
      || fail "Could not enable the Apache PHP module: $php_module"
    systemctl restart apache2 \
      || fail "Apache could not restart after installing the PHP runtime"
  else
    fail "The web server is not configured to execute PHP. Configure an Apache PHP module or PHP-FPM, then retry."
  fi
  php_web_runtime_ok \
    || fail "The web server still does not execute PHP after installing the Apache PHP runtime"
}

php_has_critical_security_fix() {
  local version_id
  version_id=$(php -r 'echo PHP_VERSION_ID;' 2>/dev/null) || return 1
  [[ "$version_id" =~ ^[0-9]+$ ]] || return 1
  case "$version_id" in
    802*) [ "$version_id" -ge 80235 ] ;;
    803*) [ "$version_id" -ge 80336 ] ;;
    804*) [ "$version_id" -ge 80427 ] ;;
    805*) [ "$version_id" -ge 80512 ] ;;
    806*|807*|808*|809*) return 0 ;;
    *) return 1 ;;
  esac
}

ensure_php_security_updates() {
  local php_version
  local -a php_packages=()
  php_version=$(php -r 'echo PHP_VERSION;' 2>/dev/null || printf 'unknown')
  if php_has_critical_security_fix; then
    echo "PHP security baseline satisfied: $php_version"
    return 0
  fi

  echo "Refreshing vendor PHP packages for the 2026-10-21 critical PHP security release (detected $php_version)."
  if command -v apt-get >/dev/null 2>&1 && command -v dpkg-query >/dev/null 2>&1; then
    while IFS= read -r package; do
      [ -n "$package" ] && php_packages+=("$package")
    done < <(dpkg-query -W -f='${db:Status-Abbrev} ${binary:Package}\n' 'php*' 2>/dev/null \
      | awk '$1 ~ /^ii/ {print $2}' | sed 's/:.*$//' | sort -u)
    [ "${#php_packages[@]}" -gt 0 ] || fail "No installed PHP packages were found for the security update"
    DEBIAN_FRONTEND=noninteractive apt-get update \
      || fail "Could not refresh package metadata for the critical PHP security update"
    DEBIAN_FRONTEND=noninteractive apt-get install -y --only-upgrade "${php_packages[@]}" \
      || fail "Could not install current vendor PHP security packages"
    if systemctl is-active --quiet apache2; then
      systemctl restart apache2 \
        || fail "Apache could not restart after the critical PHP security update"
    fi
    php_version=$(php -r 'echo PHP_VERSION;' 2>/dev/null || printf 'unknown')
    echo "Vendor PHP packages are current after security refresh: $php_version"
    return 0
  fi

  fail "PHP $php_version predates the critical security release. Update to vendor-patched PHP 8.2.35, 8.3.36, 8.4.27, or 8.5.12 or newer, then retry."
}

ensure_tgif_python_runtime() {
  local -a missing=()
  python3 -c 'import socketio' >/dev/null 2>&1 || missing+=(python3-socketio)
  python3 -c 'import websocket' >/dev/null 2>&1 || missing+=(python3-websocket)
  python3 -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM; from cryptography.hazmat.primitives.kdf.scrypt import Scrypt' >/dev/null 2>&1 || missing+=(python3-cryptography)
  [ "${#missing[@]}" -eq 0 ] && return 0
  command -v apt-get >/dev/null 2>&1 \
    || fail "ASR Python runtime requires ${missing[*]}, but apt-get is unavailable"
  echo "Installing ASR Python runtime dependencies: ${missing[*]}"
  DEBIAN_FRONTEND=noninteractive apt-get update \
    || fail "Could not refresh package metadata for ASR Python runtime"
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}" \
    || fail "Could not install ASR Python runtime dependencies: ${missing[*]}"
  python3 -c 'import socketio, websocket; from cryptography.hazmat.primitives.ciphers.aead import AESGCM; from cryptography.hazmat.primitives.kdf.scrypt import Scrypt' >/dev/null 2>&1 \
    || fail "ASR Python runtime dependencies are still unavailable after installation"
}

ensure_scheduler_cron() {
  # Admin Scheduling uses AllScan v1.06's per-minute cron runner. Minimal
  # Debian/ASL3 images may lack cron, which makes "Enable Scheduler" fail
  # (#129 WARN-3). Install the package and keep the daemon running, but never
  # add a scheduler crontab: scheduling stays disabled until an admin enables it.
  if ! command -v crontab >/dev/null 2>&1; then
    command -v apt-get >/dev/null 2>&1 \
      || fail "Admin Scheduling requires cron, but cron and apt-get are unavailable"
    echo "Installing the cron service required by Admin Scheduling (scheduling stays disabled)..."
    DEBIAN_FRONTEND=noninteractive apt-get update \
      || fail "Could not refresh package metadata for cron"
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends cron \
      || fail "Could not install cron for Admin Scheduling"
    command -v crontab >/dev/null 2>&1 \
      || fail "cron is still unavailable after installation"
  fi
  if [ ! -e /.dockerenv ] && [ -d /run/systemd/system ]; then
    systemctl enable --now cron.service >/dev/null 2>&1 \
      || echo "WARNING: cron.service could not be started; Admin Scheduling cannot run until cron is active." >&2
  fi
}

prune_old_backups() {
  local backup_root="/root/allscan-reimagined-backups" removed=0 remove_count index
  local -a backups=()
  [ -d "$backup_root" ] || return 0
  while IFS= read -r backup; do
    backups+=("$backup")
  done < <(find "$backup_root" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' \
    | grep -E '^[0-9]{8}-[0-9]{6}$' | sort -r)
  remove_count=$((${#backups[@]} - ASR_BACKUP_RETENTION))
  [ "$remove_count" -gt 0 ] || return 0
  for ((index=ASR_BACKUP_RETENTION; index<${#backups[@]}; index++)); do
    rm -rf -- "$backup_root/${backups[$index]}"
    removed=$((removed + 1))
  done
  if [ "$removed" -gt 0 ]; then
    echo "Removed $removed old rollback backup(s); kept the newest $ASR_BACKUP_RETENTION."
  fi
}

[ -d "$PAYLOAD_DIR/web" ] || fail "Installer payload is incomplete."
[ -f "$PAYLOAD_DIR/scripts/asr-apache-listeners.py" ] || fail "Apache listener preservation helper is missing."
[[ "$ASR_BACKUP_RETENTION" =~ ^[1-9][0-9]*$ ]] || fail "ASR_BACKUP_RETENTION must be a positive integer."

for command in curl python3 tar install find systemctl flock; do
  command -v "$command" >/dev/null 2>&1 || fail "Required command not found: $command"
done
# Fail before package mutations when disk capacity or inodes are exhausted.
python3 "$PAYLOAD_DIR/scripts/asr-install-preflight.py" --payload "$PAYLOAD_DIR" \
  || fail "Installation preflight failed; correct the reported errors and retry"
asr_diagnostic preflight-passed
# The upstream AllScan installer downloads a zip archive on first install.
# Bootstrap installs unzip on clean ASL3 nodes; keep direct archive installs usable too.
if ! command -v unzip >/dev/null 2>&1; then
  command -v apt-get >/dev/null 2>&1 || fail "Required command not found: unzip"
  echo "Installing required package: unzip"
  DEBIAN_FRONTEND=noninteractive apt-get update \
    || fail "Could not refresh package metadata required to install unzip"
  DEBIAN_FRONTEND=noninteractive apt-get install -y unzip \
    || fail "Could not install required package: unzip"
fi
install -d -o root -g root -m 755 /run/lock
exec 9>/run/lock/allscan-reimagined-rollback.lock
flock -n 9 || fail "Another ASR installation or rollback is already running."
# Recheck under the installer lock before modifying the installed web tree.
python3 "$PAYLOAD_DIR/scripts/asr-install-preflight.py" --isolated-api-check "$PAYLOAD_DIR/server/asr-api.php" \
  || fail "ASRPlus isolated API requires a reviewed matching projection before this ASR update"


if [ -d /var/www/html ]; then
  WEB_ROOT="/var/www/html"
elif [ -d /srv/http ]; then
  WEB_ROOT="/srv/http"
else
  fail "A supported web root was not found."
fi
python3 "$PAYLOAD_DIR/scripts/asr-apache-listeners.py" capture \
  || fail "Could not preserve active custom Apache listeners"
ensure_php_web_runtime
ensure_php_security_updates
ensure_tgif_python_runtime
ensure_scheduler_cron
STOCK_ALLSCAN_DIR="$WEB_ROOT/allscan"
ASR_WEB_DIR="$WEB_ROOT/asr"
[ -d "$ASR_WEB_DIR" ] && ASR_WEB_WAS_PRESENT=1
[ -f /etc/systemd/system/asl3-update-astdb.service.d/allscan-reimagined-friendly-names.conf ] \
  && ASR_FRIENDLY_NAMES_DROPIN_WAS_PRESENT=1
WEB_GROUP="www-data"
getent group "$WEB_GROUP" >/dev/null 2>&1 || WEB_GROUP="apache"
getent group "$WEB_GROUP" >/dev/null 2>&1 || WEB_GROUP="http"
getent group "$WEB_GROUP" >/dev/null 2>&1 || fail "A supported web-server group was not found."
WEB_USER="$WEB_GROUP"
getent passwd "$WEB_USER" >/dev/null 2>&1 || fail "A supported web-server user was not found."

if systemctl is-enabled --quiet allscan-reimagined-reapply.path 2>/dev/null; then
  REAPPLY_PATH_WAS_ENABLED=1
fi
if systemctl is-active --quiet allscan-reimagined-reapply.path 2>/dev/null; then
  REAPPLY_PATH_WAS_ACTIVE=1
fi
if systemctl is-enabled --quiet allscan-reimagined-reapply.timer 2>/dev/null; then
  REAPPLY_TIMER_WAS_ENABLED=1
fi
if systemctl is-active --quiet allscan-reimagined-reapply.timer 2>/dev/null; then
  REAPPLY_TIMER_WAS_ACTIVE=1
fi
if systemctl is-enabled --quiet allscan-reimagined-fixed-bridge-recovery.timer 2>/dev/null; then
  FIXED_RECOVERY_TIMER_WAS_ENABLED=1
fi
if systemctl is-active --quiet allscan-reimagined-fixed-bridge-recovery.timer 2>/dev/null; then
  FIXED_RECOVERY_TIMER_WAS_ACTIVE=1
fi
REAPPLY_STATES_CAPTURED=1

current_version="not installed"
if [ -r "$STOCK_ALLSCAN_DIR/include/common.php" ]; then
  current_version=$(sed -n 's/^\$AllScanVersion = "\([^"]*\)";.*/\1/p' "$STOCK_ALLSCAN_DIR/include/common.php" | head -1)
  current_version="${current_version:-unknown}"
fi
STOCK_MANIFEST="$PAYLOAD_DIR/stock-allscan.json"
STOCK_UPDATE_HELPER="$PAYLOAD_DIR/scripts/asr-stock-allscan.py"
[ -f "$STOCK_MANIFEST" ] && [ -f "$STOCK_UPDATE_HELPER" ] \
  || fail "The verified stock AllScan update payload is incomplete."
latest_version=$(python3 "$STOCK_UPDATE_HELPER" manifest-version "$STOCK_MANIFEST") \
  || fail "The verified stock AllScan manifest is invalid."
STOCK_OVERLAY_DETECTED=0
if [ -f "$STOCK_ALLSCAN_DIR/asr-api.php" ] \
  || [ -d "$STOCK_ALLSCAN_DIR/asr-settings" ] \
  || grep -q 'AllScan Reimagined' "$STOCK_ALLSCAN_DIR/index.html" 2>/dev/null; then
  STOCK_OVERLAY_DETECTED=1
fi
if [ "$BROWSER_UPDATE" -eq 0 ] \
  && { [ "$current_version" != "$latest_version" ] || [ "$STOCK_OVERLAY_DETECTED" -eq 1 ]; } \
  && [ ! -t 0 ]; then
  fail "The official AllScan update requires an interactive terminal. Run 'bash ./install.sh' directly in an interactive shell; do not run it through a heredoc or wrapper."
fi

if [ "$BROWSER_UPDATE" -eq 1 ]; then
  [ -d "$ASR_WEB_DIR" ] && [ -d /opt/allscan-reimagined/current ] \
    || fail "Browser updates require a completed initial ASR installation."
  [ "$STOCK_OVERLAY_DETECTED" -eq 0 ] \
    || fail "The legacy stock overlay needs an interactive migration."
  [ -d "$STOCK_ALLSCAN_DIR" ] \
    || fail "Browser updates require an existing stock AllScan installation."
  [ -f "$PAYLOAD_DIR/compat/allscan-$latest_version/include/common.php" ] \
    || fail "This release cannot manage the required stock AllScan version."
  [ -s /etc/allscan-reimagined/config.json ] \
    || fail "ASR configuration is missing."
  php -r 'json_decode(file_get_contents($argv[1]), true, 512, JSON_THROW_ON_ERROR);' \
    /etc/allscan-reimagined/config.json \
    || fail "ASR configuration is invalid."
fi

echo
echo "============================================================"
echo " AllScan Reimagined Installer"
echo "============================================================"
echo "Existing AllScan backend: $current_version"
echo "Latest official backend:  $latest_version"
echo "Reimagined release:        $ASR_VERSION_LABEL"
echo
echo "Existing AllScan users, passwords, permissions, Favorites,"
echo "database, and node settings will be preserved."
echo
echo "This installation provides two separate web interfaces:"
echo "  /allscan/  Original stock AllScan"
echo "  /asr/      AllScan Reimagined"
echo "They share the same user accounts and preserved node data. However, each"
echo "interface has its own browser login session, so you may need to sign in"
echo "separately when opening each address."
echo "A complete ASR rollback backup will be created before changes."
echo

[ ! -e "$BACKUP_DIR" ] || fail "A rollback backup already exists for this second; retry the update."
install -d -o root -g root -m 700 "$BACKUP_DIR"
mkdir -p "$BACKUP_DIR/runtime/protected" "$BACKUP_DIR/runtime/systemd"
chmod 700 "$BACKUP_DIR/runtime" "$BACKUP_DIR/runtime/protected" "$BACKUP_DIR/runtime/systemd"
for unit in \
  allscan-reimagined-reapply.service \
  allscan-reimagined-reapply.path \
  allscan-reimagined-reapply.timer \
  allscan-reimagined-reapply-delayed.timer \
  allscan-reimagined-fixed-bridge-recovery.service \
  allscan-reimagined-fixed-bridge-recovery.timer \
  allscan-reimagined-startup-bridge-summary.service \
  allscan-reimagined-net-bridge-recovery.service \
  allscan-reimagined-standard-bridge-status.service \
  allscan-reimagined-bridge-audio-telemetry.service \
  allscan-reimagined-m17-bridge@.service \
  allscan-reimagined-global-ban-expire.service \
  allscan-reimagined-global-ban-expire.timer \
  allscan-reimagined-node-diagnostics.service \
  allscan-reimagined-node-diagnostics.timer \
  allscan-reimagined-post-reboot-health.service \
  allscan-reimagined-post-reboot-health.timer \
  allscan-reimagined-version-drift.service \
  allscan-reimagined-version-drift.timer; do
  if [ -f "/etc/systemd/system/$unit" ]; then
    cp -p "/etc/systemd/system/$unit" "$BACKUP_DIR/runtime/systemd/$unit"
  else
    : > "$BACKUP_DIR/runtime/systemd/$unit.absent"
  fi
done
backup_bridge_owned_units
for protected in config.json secrets.json station-map-cache.json; do
  if [ -f "/etc/allscan-reimagined/$protected" ]; then
    cp -p "/etc/allscan-reimagined/$protected" "$BACKUP_DIR/runtime/protected/$protected"
  else
    : > "$BACKUP_DIR/runtime/protected/$protected.absent"
  fi
done
# This transport key is not an archive encryption key. Keep it outside
# the writable configuration directory, independent of software rollback.
BACKUP_TRANSPORT_DIR=/etc/allscan-reimagined-backup-transport
BACKUP_TRANSPORT_KEY="$BACKUP_TRANSPORT_DIR/key.pem"
command -v openssl >/dev/null 2>&1 || fail "Browser HTTP backup protection requires openssl"
if [ -e "$BACKUP_TRANSPORT_DIR" ] || [ -L "$BACKUP_TRANSPORT_DIR" ]; then
  [ -d "$BACKUP_TRANSPORT_DIR" ] && [ ! -L "$BACKUP_TRANSPORT_DIR" ] \
    && [ "$(stat -c '%u:%a' "$BACKUP_TRANSPORT_DIR")" = "0:750" ] \
    || fail "Refusing unsafe browser backup transport directory"
else
  install -d -o root -g "$WEB_GROUP" -m 750 "$BACKUP_TRANSPORT_DIR"
fi
if [ -L "$BACKUP_TRANSPORT_KEY" ] || { [ -e "$BACKUP_TRANSPORT_KEY" ] && [ ! -f "$BACKUP_TRANSPORT_KEY" ]; }; then
  fail "Refusing unsafe browser backup transport key path"
fi
if [ -f "$BACKUP_TRANSPORT_KEY" ]; then
  [ "$(stat -c '%u:%a:%h' "$BACKUP_TRANSPORT_KEY")" = "0:640:1" ] || fail "Refusing unsafe browser backup transport key metadata"
else
  (
    umask 077
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$BACKUP_TRANSPORT_KEY" >/dev/null 2>&1
  ) || fail "Could not create the browser backup transport key"
fi
chown "root:$WEB_GROUP" "$BACKUP_TRANSPORT_KEY"
chmod 640 "$BACKUP_TRANSPORT_KEY"
openssl pkey -in "$BACKUP_TRANSPORT_KEY" -check -noout >/dev/null 2>&1 \
  || fail "The browser backup transport key is invalid"
php -r 'exit(extension_loaded("openssl") ? 0 : 1);' \
  || fail "Browser HTTP backup protection requires the PHP OpenSSL extension"
if [ -f /etc/allscan/favorites.ini ]; then
  cp -p /etc/allscan/favorites.ini "$BACKUP_DIR/runtime/etc-favorites.ini"
else
  : > "$BACKUP_DIR/runtime/etc-favorites.ini.absent"
fi
backup_scheduler_state
if [ -d "$WEB_ROOT/allscan-old" ]; then
  ALLSCAN_OLD_BACKUP="$BACKUP_DIR/preserved-allscan-old"
  mv "$WEB_ROOT/allscan-old" "$ALLSCAN_OLD_BACKUP"
  ALLSCAN_OLD_ARMED=1
fi
PRE_UPDATE_ASR_VERSION="not-installed"
PRE_UPDATE_MASTER=""
if [ -e /opt/allscan-reimagined/current ]; then
  CURRENT_LINK_PREVIOUS=$(readlink -f /opt/allscan-reimagined/current 2>/dev/null || true)
  case "$CURRENT_LINK_PREVIOUS" in
    /opt/allscan-reimagined/releases/*)
      if [ -f "$CURRENT_LINK_PREVIOUS/server/asr-api.php" ] \
        && [ -f "$CURRENT_LINK_PREVIOUS/scripts/asr-reapply.sh" ]; then
        PRE_UPDATE_MASTER="$CURRENT_LINK_PREVIOUS"
        PRIOR_ASR_CAN_REAPPLY=1
        PRIOR_ASR_WIRING_VALID=1
        PRE_UPDATE_ASR_VERSION=$(python3 "$PAYLOAD_DIR/scripts/asr-rollback.py" \
          detect-version "$PRE_UPDATE_MASTER/server/asr-api.php")
        PRE_UPDATE_ASR_VERSION="${PRE_UPDATE_ASR_VERSION:-unknown}"
      fi
      ;;
  esac
fi
if [ "$STOCK_OVERLAY_DETECTED" -eq 1 ]; then
  PRIOR_ASR_WIRING_VALID=1
fi
BACKUP_WEB_DIR=""
BACKUP_WEB_NAME=""
if [ -d "$ASR_WEB_DIR" ]; then
  BACKUP_WEB_DIR="$ASR_WEB_DIR"
  BACKUP_WEB_NAME="asr"
elif [ "$STOCK_OVERLAY_DETECTED" -eq 1 ]; then
  # Schema-1 compatibility backup: this is the one-time escape hatch back to
  # the old in-place overlay architecture.
  BACKUP_WEB_DIR="$STOCK_ALLSCAN_DIR"
  BACKUP_WEB_NAME="allscan"
fi
if [ -n "$BACKUP_WEB_DIR" ]; then
  echo "[1/8] Backing up the existing AllScan Reimagined installation..."
  mkdir -p "$BACKUP_DIR/runtime"
  for runtime_file in connected-clients.json asr-connected-clients.json zello-status-data.json; do
    [ -f "$BACKUP_WEB_DIR/$runtime_file" ] && cp -p "$BACKUP_WEB_DIR/$runtime_file" "$BACKUP_DIR/runtime/"
  done
  for runtime_dir in img asr-user-content; do
    [ -d "$BACKUP_WEB_DIR/$runtime_dir" ] && cp -a "$BACKUP_WEB_DIR/$runtime_dir" "$BACKUP_DIR/runtime/$runtime_dir"
  done
  if [ -f /etc/allscan-reimagined/connected-clients-daemon.env ]; then
    install -o root -g root -m 600 /etc/allscan-reimagined/connected-clients-daemon.env "$BACKUP_DIR/runtime/tgif-daemon-environment"
  else
    : > "$BACKUP_DIR/runtime/tgif-daemon-environment.absent"
  fi
  if [ -f /etc/systemd/system/connected-clients-daemon.service.d/tgif-token.conf ]; then
    install -o root -g root -m 600 /etc/systemd/system/connected-clients-daemon.service.d/tgif-token.conf "$BACKUP_DIR/runtime/tgif-token-dropin"
  else
    : > "$BACKUP_DIR/runtime/tgif-token-dropin.absent"
  fi
  tar_status=0
  web_archive="$BACKUP_DIR/${BACKUP_WEB_NAME}-webroot.tar.gz"
  COPYFILE_DISABLE=1 tar --ignore-failed-read --warning=no-file-changed \
    --exclude="$BACKUP_WEB_NAME/bridge-live.json" \
    --exclude="$BACKUP_WEB_NAME/connected-clients.json" \
    --exclude="$BACKUP_WEB_NAME/asr-connected-clients.json" \
    --exclude="$BACKUP_WEB_NAME/zello-status-data.json" \
    --exclude="$BACKUP_WEB_NAME/astdb.txt" \
    --exclude="$BACKUP_WEB_NAME/astdb.txt.*" \
    --exclude="$BACKUP_WEB_NAME/backup-*" \
    --exclude="$BACKUP_WEB_NAME/*.bak" \
    --exclude="$BACKUP_WEB_NAME/*.bak.*" \
    --exclude="$BACKUP_WEB_NAME/._*" \
    --exclude="$BACKUP_WEB_NAME/.DS_Store" \
    -czf "$web_archive" -C "$WEB_ROOT" "$BACKUP_WEB_NAME" || tar_status=$?
  if [ "$tar_status" -ne 0 ]; then
    [ -s "$web_archive" ] || fail "AllScan Reimagined webroot backup failed."
    echo "Backup completed with live-file warnings; continuing with preserved runtime files."
  fi
  chmod 600 "$web_archive"
fi
if [ "$ASR_WEB_WAS_PRESENT" -eq 0 ]; then
  : > "$BACKUP_DIR/asr-webroot.absent"
fi
if [ -n "$PRE_UPDATE_MASTER" ]; then
  COPYFILE_DISABLE=1 tar --ignore-failed-read --warning=no-file-changed \
    -czf "$BACKUP_DIR/asr-release.tar.gz" -C "$PRE_UPDATE_MASTER" .
  chmod 600 "$BACKUP_DIR/asr-release.tar.gz"
fi
# Both interactive and browser upgrades need the old stock tree for schema-3
# rollback. A fresh install or legacy in-place overlay is not clean stock.
if [ -d "$STOCK_ALLSCAN_DIR" ] && [ "$STOCK_OVERLAY_DETECTED" -eq 0 ] \
  && [ "$current_version" != "$latest_version" ]; then
  COPYFILE_DISABLE=1 tar --ignore-failed-read --warning=no-file-changed \
    --exclude='allscan/astdb.txt.before-local-labels' \
    --exclude='allscan/astdb.txt.bak-local-labels-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]' \
    -czf "$BACKUP_DIR/stock-allscan.tar.gz" -C "$WEB_ROOT" allscan \
    || fail "Stock AllScan rollback backup failed."
  [ -s "$BACKUP_DIR/stock-allscan.tar.gz" ] \
    || fail "Stock AllScan rollback backup is empty."
  chmod 600 "$BACKUP_DIR/stock-allscan.tar.gz"
fi
if [ -f /etc/allscan/allscan.db ]; then
  install -o root -g root -m 600 /etc/allscan/allscan.db "$BACKUP_DIR/allscan.db"
else
  : > "$BACKUP_DIR/allscan.db.absent"
fi
python3 "$PAYLOAD_DIR/scripts/asr-rollback.py" \
  finalize-backup "$BACKUP_DIR" "$PRE_UPDATE_ASR_VERSION"
if [ -f "$BACKUP_DIR/stock-allscan.tar.gz" ]; then
  STOCK_UPGRADE_BACKED_UP=1
fi
CHANGES_STARTED=1
if [ "$BROWSER_UPDATE" -eq 1 ]; then
  /usr/local/sbin/allscan-reimagined-updater internal-progress "$ASR_UPDATE_JOB_ID" installing >/dev/null
fi

if stock_has_native_scheduler "$latest_version" \
  && ! stock_has_native_scheduler "$current_version" \
  && [ -f /etc/allscan/allscan.db ]; then
  echo "Migrating the ASR command-button setting away from AllScan v1.06 scheduler key 14..."
  python3 "$PAYLOAD_DIR/scripts/asr-allscan-v106-migrate.py" migrate \
    --database /etc/allscan/allscan.db --from-version "$current_version" \
    || fail "The AllScan v1.06 configuration migration could not be completed safely."
  reconcile_scheduler_crontab disable
elif stock_has_native_scheduler "$latest_version" && stock_has_native_scheduler "$current_version"; then
  reconcile_scheduler_crontab deduplicate
fi
systemctl stop \
  allscan-reimagined-reapply.path \
  allscan-reimagined-reapply.timer \
  allscan-reimagined-reapply-delayed.timer \
  allscan-reimagined-reapply.service \
  allscan-reimagined-p25-bridge-status.service \
  allscan-reimagined-nxdn-bridge-status.service \
  allscan-reimagined-fixed-bridge-recovery.timer \
  allscan-reimagined-fixed-bridge-recovery.service \
  allscan-reimagined-startup-bridge-summary.service \
  allscan-reimagined-net-bridge-recovery.service \
  allscan-reimagined-standard-bridge-status.service >/dev/null 2>&1 || true
systemctl stop 'allscan-reimagined-m17-bridge@*.service' >/dev/null 2>&1 || true

install_pinned_stock() {
  echo "Preparing the release-pinned, checksum-verified stock AllScan tree."
  STOCK_STAGE_PARENT=$(mktemp -d "$WEB_ROOT/.allscan-browser-upgrade.XXXXXX")
  python3 "$STOCK_UPDATE_HELPER" prepare \
    "$STOCK_MANIFEST" "$STOCK_STAGE_PARENT/allscan" \
    || fail "The verified stock AllScan tree could not be prepared."
  for user_ini in "$STOCK_ALLSCAN_DIR"/*.ini "$STOCK_ALLSCAN_DIR"/*.ini.bak; do
    [ -f "$user_ini" ] || continue
    cp -pn -- "$user_ini" "$STOCK_STAGE_PARENT/allscan/"
  done
  chgrp "$WEB_GROUP" "$STOCK_STAGE_PARENT/allscan"
  chmod 775 "$STOCK_STAGE_PARENT/allscan"
  for user_ini in "$STOCK_STAGE_PARENT/allscan"/*.ini "$STOCK_STAGE_PARENT/allscan"/*.ini.bak; do
    [ -f "$user_ini" ] || continue
    chgrp "$WEB_GROUP" "$user_ini"
    chmod 664 "$user_ini"
  done
  STOCK_PREVIOUS_DIR="$WEB_ROOT/.allscan-browser-previous.$$"
  [ ! -e "$STOCK_PREVIOUS_DIR" ] \
    || fail "A previous stock AllScan staging directory still exists."
  mv "$STOCK_ALLSCAN_DIR" "$STOCK_PREVIOUS_DIR"
  STOCK_PREVIOUS_ARMED=1
  mv "$STOCK_STAGE_PARENT/allscan" "$STOCK_ALLSCAN_DIR"
  rmdir "$STOCK_STAGE_PARENT"
  STOCK_STAGE_PARENT=""
}

echo "[2/8] Checking the official AllScan backend..."
echo "Checking and preserving eligible legacy Favorites before any stock upgrade..."
python3 "$PAYLOAD_DIR/scripts/asr-favorites-source.py" \
  --capture-legacy --stock-favorites "$STOCK_ALLSCAN_DIR/favorites.ini" \
  --migration-dir /var/lib/allscan-reimagined/migrations \
  || fail "Legacy Favorites snapshot failed; the stock upgrade was not started."
echo "If recovery candidates are listed, use ASR Favorites > Find backups to preview and explicitly restore or skip them."
echo "Optional OS/package updates may disconnect Cockpit. Reconnect and check package status before retrying; never kill package managers or remove their locks."
if [ "$STOCK_OVERLAY_DETECTED" -eq 1 ]; then
  echo "The current /allscan contains the older Reimagined overlay."
  echo "A clean official /allscan is required before creating the side-by-side /asr tree."
  if ! ask "Move the old overlay into the rollback backup and reinstall clean stock AllScan? [Y/n]" y; then
    fail "Side-by-side migration was declined."
  fi
  MIGRATED_STOCK_DIR="$BACKUP_DIR/migrated-allscan-overlay"
  mv "$STOCK_ALLSCAN_DIR" "$MIGRATED_STOCK_DIR"
  MIGRATED_STOCK_ARMED=1
fi
if [ "$current_version" != "$latest_version" ] || [ "$STOCK_OVERLAY_DETECTED" -eq 1 ]; then
  echo "Official AllScan will be installed or upgraded: $current_version -> $latest_version"
  if [ "$BROWSER_UPDATE" -eq 1 ]; then
    install_pinned_stock
  elif [ -d "$STOCK_ALLSCAN_DIR" ]; then
    if ! ask "Upgrade stock AllScan to $latest_version, the exact version this ASR release was tested with? [Y/n]" y; then
      fail "Official AllScan installation/update was declined."
    fi
    install_pinned_stock
  elif ask "Run David Gleason's official AllScan installer now? [Y/n]" y; then
    official_installer_dir=$(mktemp -d "${ASR_STAGE_DIR:-/var/tmp}/allscan-official-installer.XXXXXX")
    official_installer="$official_installer_dir/AllScanInstallUpdate.php"
    if ! curl -fsSL "$OFFICIAL_INSTALLER_URL" -o "$official_installer"; then
      rm -rf "$official_installer_dir"
      fail "The official AllScan installer could not be downloaded; /asr was not installed."
    fi
    chmod 755 "$official_installer"
    echo "The official installer will explain and confirm its own update steps."
    OFFICIAL_INSTALL_ATTEMPTED=1
    if ! php "$official_installer"; then
      rm -rf "$official_installer_dir"
      fail "The official AllScan installer failed; ASR was not installed. Review the official installer output before retrying."
    fi
    rm -rf "$official_installer_dir"
    [ -d "$STOCK_ALLSCAN_DIR" ] || fail "The official installer did not create clean stock /allscan."
    official_version=$(sed -n 's/^\$AllScanVersion = "\([^"]*\)";.*/\1/p' "$STOCK_ALLSCAN_DIR/include/common.php" 2>/dev/null | head -1)
    if [ "$official_version" != "$latest_version" ]; then
      echo "The official installer provided AllScan ${official_version:-unknown}; installing the release-pinned $latest_version instead."
      install_pinned_stock
    fi
  else
    fail "Official AllScan installation/update was declined."
  fi
else
  echo "Official AllScan is already current ($current_version)."
fi

[ -d "$STOCK_ALLSCAN_DIR" ] || fail "Official AllScan installation was not completed."
[ -r "$STOCK_ALLSCAN_DIR/include/common.php" ] \
  || fail "Official AllScan did not provide readable version metadata; /asr was not installed."
installed_version=$(sed -n 's/^\$AllScanVersion = "\([^"]*\)";.*/\1/p' "$STOCK_ALLSCAN_DIR/include/common.php" | head -1)
[ "$installed_version" = "$latest_version" ] || fail "Official AllScan is still $installed_version; expected $latest_version."
[ -f "$PAYLOAD_DIR/compat/allscan-$installed_version/include/common.php" ] \
  || fail "This ASR release has no exact compatibility layer for stock AllScan $installed_version; /asr was not changed."
if [ "$OFFICIAL_INSTALL_ATTEMPTED" -eq 1 ] && [ "$STOCK_UPGRADE_BACKED_UP" -eq 0 ]; then
  capture_official_shared_baseline
fi

if [ -d "$BACKUP_DIR/runtime" ]; then
  for runtime_file in connected-clients.json asr-connected-clients.json zello-status-data.json; do
    if [ -s "$BACKUP_DIR/runtime/$runtime_file" ] && [ ! -s "$ASR_WEB_DIR/$runtime_file" ]; then
      install -d -m 755 "$ASR_WEB_DIR"
      cp -p "$BACKUP_DIR/runtime/$runtime_file" "$ASR_WEB_DIR/$runtime_file"
    fi
  done
  for runtime_dir in img asr-user-content; do
    if [ -d "$BACKUP_DIR/runtime/$runtime_dir" ] && [ ! -d "$ASR_WEB_DIR/$runtime_dir" ]; then
      cp -a "$BACKUP_DIR/runtime/$runtime_dir" "$ASR_WEB_DIR/$runtime_dir"
    fi
  done
fi

echo "[3/8] Installing the Reimagined master files outside the web root..."
RELEASE_STAGE="${RELEASE_DIR}.new.$$"
rm -rf "$RELEASE_STAGE"
mkdir -p "$RELEASE_STAGE"
cp -a "$PAYLOAD_DIR/." "$RELEASE_STAGE/"
chown -R root:root "$RELEASE_STAGE"
find "$RELEASE_STAGE" -type d -exec chmod 755 {} +
find "$RELEASE_STAGE" -type f -exec chmod 644 {} +
chmod 755 "$RELEASE_STAGE/scripts/asr-updater.py" "$RELEASE_STAGE/scripts/asr-stock-allscan.py" "$RELEASE_STAGE/bin/"*.sh "$RELEASE_STAGE/scripts/"*.sh "$RELEASE_STAGE/scripts/asr-apache-listeners.py" "$RELEASE_STAGE/scripts/asr-friendly-names.php" "$RELEASE_STAGE/scripts/asr-bridge-clients.php" "$RELEASE_STAGE/scripts/asr-settings-bridge-self-test.php" "$RELEASE_STAGE/scripts/asr-echolink-self-test.php" "$RELEASE_STAGE/scripts/asr-manager-perms.sh" "$RELEASE_STAGE/scripts/asr-patch-connected-clients.py" "$RELEASE_STAGE/scripts/asr-migrate-tgif-environment.py" "$RELEASE_STAGE/scripts/asr-tgif-user-session.py" "$RELEASE_STAGE/scripts/asr-standard-bridge-repair.py" "$RELEASE_STAGE/scripts/asr-patch-allscan-index.py" "$RELEASE_STAGE/scripts/asr-release-check.py" "$RELEASE_STAGE/scripts/asr-rollback.py" "$RELEASE_STAGE/scripts/asr-bridge-control.py"  "$RELEASE_STAGE/scripts/asr-managed-dmr-net-control.py" "$RELEASE_STAGE/scripts/asr-bridge-stale-status-self-test.py" "$RELEASE_STAGE/scripts/asr-ysf-bridge-control.py" "$RELEASE_STAGE/scripts/asr-p25-bridge-control.py" "$RELEASE_STAGE/scripts/asr-nxdn-bridge-control.py" "$RELEASE_STAGE/scripts/asr-m17-bridge-control.py" "$RELEASE_STAGE/scripts/asr-m17-usrp-connector.py" "$RELEASE_STAGE/scripts/asr-bridge-audio-telemetry.py" "$RELEASE_STAGE/scripts/asr-fixed-bridge-recovery.py" "$RELEASE_STAGE/scripts/asr-bridge-lifecycle.py" "$RELEASE_STAGE/scripts/asr-startup-bridge-summary.py" "$RELEASE_STAGE/scripts/asr-protected-config-metadata.py" "$RELEASE_STAGE/scripts/asr-favorites-update.py" "$RELEASE_STAGE/scripts/asr-favorites-manager.py" "$RELEASE_STAGE/scripts/asr-favorites-source.py" "$RELEASE_STAGE/scripts/asr-loopback-validate.py" "$RELEASE_STAGE/scripts/asr-stock-count-helper.py" "$RELEASE_STAGE/scripts/asr-lookup-map-self-test.php" "$RELEASE_STAGE/scripts/asr-lookup-map-browser-self-test.mjs" "$RELEASE_STAGE/scripts/asr-access-policy-self-test.php"
chmod 755 "$RELEASE_STAGE/scripts/asr-allscan-v106-migrate.py"
chmod 755 "$RELEASE_STAGE/scripts/asr-passkeys.py"
chmod 755 "$RELEASE_STAGE/scripts/asr-systemd-timers.py" "$RELEASE_STAGE/scripts/asr-timer-control.py"
RELEASE_PREVIOUS="${RELEASE_DIR}.previous.$$"
rm -rf "$RELEASE_PREVIOUS"
if [ -d "$RELEASE_DIR" ]; then
  mv "$RELEASE_DIR" "$RELEASE_PREVIOUS"
  RELEASE_PREVIOUS_ARMED=1
fi
RELEASE_REPLACED=1
mv "$RELEASE_STAGE" "$RELEASE_DIR"
RELEASE_STAGE=""
CURRENT_LINK_CHANGED=1
ln -sfn "$RELEASE_DIR" /opt/allscan-reimagined/current

echo "[4/8] Detecting node identity, branding, and bridges..."
if [ "$BROWSER_UPDATE" -eq 0 ] && [ -t 0 ] && [ -r /dev/tty ] && [ -w /dev/tty ]; then
  STOCK_ALLSCAN_DIR="$STOCK_ALLSCAN_DIR" "$RELEASE_DIR/scripts/asr-configure.sh" < /dev/tty
elif [ "$BROWSER_UPDATE" -eq 1 ]; then
  STOCK_ALLSCAN_DIR="$STOCK_ALLSCAN_DIR" "$RELEASE_DIR/scripts/asr-configure.sh" --non-interactive
else
  STOCK_ALLSCAN_DIR="$STOCK_ALLSCAN_DIR" "$RELEASE_DIR/scripts/asr-configure.sh"
fi

echo "[5/8] Applying the Reimagined interface and security protections..."
if python3 "$RELEASE_DIR/scripts/asr-favorites-source.py" \
  --check \
  --database /etc/allscan/allscan.db \
  --canonical /etc/allscan/favorites.ini >/dev/null; then
  echo "Stock AllScan and ASR already point to the canonical Favorites source; its contents are unchanged."
else
  echo
  echo "SHARED FAVORITES (REQUIRED)"
  echo
  echo "Stock AllScan (/allscan/) and AllScan Reimagined (/asr/) must use"
  echo "one preserved primary Favorites file:"
  echo
  echo "  /etc/allscan/favorites.ini"
  echo
  echo "The installer will preserve an existing primary Favorites list. If none"
  echo "exists, it will use an existing stock Favorites list or create a new empty"
  echo "personal list. Customized legacy samples and versioned backups are"
  echo "offered for explicit recovery in Find backups; demo samples are not adopted."
  echo
  echo "Any differing stock Favorites file will be backed up before configuration."
  echo "No existing Favorites will be deleted. This required configuration is"
  echo "applied automatically."
  python3 "$RELEASE_DIR/scripts/asr-favorites-source.py" \
    --apply \
    --database /etc/allscan/allscan.db \
    --canonical /etc/allscan/favorites.ini \
    --stock-favorites "$STOCK_ALLSCAN_DIR/favorites.ini" \
    --migration-dir /var/lib/allscan-reimagined/migrations
fi
# Keep this step labelled "installing": "restoring" makes the browser show "Install failed, undoing the update" while the update is still succeeding.
if [ "$BROWSER_UPDATE" -eq 1 ]; then
  /usr/local/sbin/allscan-reimagined-updater internal-progress "$ASR_UPDATE_JOB_ID" installing >/dev/null
fi
ASR_INSTALL_LOCK_HELD=1 STOCK_ALLSCAN_DIR="$STOCK_ALLSCAN_DIR" ASR_WEB_DIR="$ASR_WEB_DIR" \
  "$RELEASE_DIR/scripts/asr-reapply.sh"
if [ -f "$BACKUP_DIR/asr-webroot.tar.gz" ]; then
  python3 "$RELEASE_DIR/scripts/asr-rollback.py" restore-webroot-links \
    "$BACKUP_DIR/asr-webroot.tar.gz" "$ASR_WEB_DIR" >/dev/null
fi

echo
echo "LOGIN AND PUBLIC MONITORING"
echo
echo "ASR and stock AllScan use separate access settings. Changing one does"
echo "not change the other. Press Enter to keep each interface's current setting."
echo
echo "ASR (/asr/):"
echo "  Yes - users must log in before accessing ASR."
echo "  No  - ASR permits anonymous read-only monitoring; control and"
echo "        administration still require an authorized login."
current_asr_login=$(php -r '
  $data = json_decode((string) file_get_contents($argv[1]), true, 512, JSON_THROW_ON_ERROR);
  echo (!array_key_exists("requireLogin", $data) || !empty($data["requireLogin"])) ? "yes" : "no";
' /etc/allscan-reimagined/config.json) \
  || fail "The current ASR login policy could not be read."
if [ "$current_asr_login" = "yes" ]; then
  echo "  Current setting: Login required."
  asr_login_default=y
  asr_login_prompt="Require login for ASR /asr/? [Y/n]"
else
  echo "  Current setting: Anonymous read-only monitoring allowed."
  asr_login_default=n
  asr_login_prompt="Require login for ASR /asr/? [y/N]"
fi
if [ "$ASR_WEB_WAS_PRESENT" -eq 1 ]; then
  requested_asr_login="$current_asr_login"
  echo "Existing ASR installation: preserving login policy without prompting."
elif ask "$asr_login_prompt" "$asr_login_default"; then
  requested_asr_login=yes
else
  requested_asr_login=no
fi
if [ "$requested_asr_login" != "$current_asr_login" ]; then
  asr_login_tmp=$(mktemp /etc/allscan-reimagined/.config-login.XXXXXX)
  php -r '
    $data = json_decode((string) file_get_contents($argv[1]), true, 512, JSON_THROW_ON_ERROR);
    $data["requireLogin"] = $argv[2] === "yes";
    echo json_encode($data, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES), PHP_EOL;
  ' /etc/allscan-reimagined/config.json "$requested_asr_login" > "$asr_login_tmp"
  install -o root -g "$WEB_GROUP" -m 664 \
    "$asr_login_tmp" /etc/allscan-reimagined/config.json
  rm -f "$asr_login_tmp"
fi
ASR_LOGIN_REQUIRED=0
if [ "$requested_asr_login" = "yes" ]; then
  ASR_LOGIN_REQUIRED=1
  echo "ASR /asr/ requires an existing AllScan login."
else
  echo "ASR /asr/ allows anonymous read-only monitoring."
fi

echo
echo "Stock AllScan (/allscan/):"
echo "  Yes - users must log in for every visit; anonymous read-only"
echo "        monitoring is disabled."
echo "  No  - anonymous users may use stock AllScan's read-only monitoring;"
echo "        control and administration still require an authorized login."
current_stock_permission=$(php -r '
  $_SERVER["DOCUMENT_ROOT"] = $argv[1];
  $_SERVER["SCRIPT_NAME"] = "/allscan/index.php";
  chdir($argv[2]);
  require_once "include/common.php";
  $msg = [];
  asInit($msg);
  $db = dbInit();
  checkTables($db, $msg);
  new CfgModel($db);
  echo (int)($gCfg[publicPermission] ?? PERMISSION_READ_ONLY);
' "$WEB_ROOT" "$STOCK_ALLSCAN_DIR") \
  || fail "The current stock AllScan access policy could not be read."
if [ "$current_stock_permission" -eq 0 ]; then
  echo "  Current setting: Login required."
  stock_login_default=y
  stock_login_prompt="Require login for stock /allscan/? [Y/n]"
elif [ "$current_stock_permission" -eq 2 ]; then
  echo "  Current setting: Anonymous read-only monitoring allowed."
  stock_login_default=n
  stock_login_prompt="Require login for stock /allscan/? [y/N]"
else
  echo "  Current setting: Custom public permission level $current_stock_permission."
  echo "  Press Enter to preserve this custom setting."
  stock_login_default=n
  stock_login_prompt="Replace it with a login requirement for stock /allscan/? [y/N]"
fi
if [ "$ASR_WEB_WAS_PRESENT" -eq 1 ]; then
  requested_stock_permission="$current_stock_permission"
  echo "Existing ASR installation: preserving stock AllScan access policy without prompting."
elif ask "$stock_login_prompt" "$stock_login_default"; then
  requested_stock_permission=0
elif [ "$current_stock_permission" -ne 0 ] \
  && [ "$current_stock_permission" -ne 2 ] \
  && [ "$ASK_WAS_DEFAULT" -eq 1 ]; then
  requested_stock_permission="$current_stock_permission"
else
  requested_stock_permission=2
fi
if [ "$requested_stock_permission" -ne "$current_stock_permission" ] || [ "$requested_stock_permission" -eq 0 ]; then
  # Bootstrap an initial administrator only with explicit terminal consent.
  # Never silently relax the requested mandatory-login policy.
  if [ "$requested_stock_permission" -eq 0 ]; then
    php -r '
      $_SERVER["DOCUMENT_ROOT"] = $argv[1];
      $_SERVER["SCRIPT_NAME"] = "/allscan/index.php";
      chdir($argv[2]);
      require_once "include/common.php";
      $msg = [];
      asInit($msg);
      $db = dbInit();
      checkTables($db, $msg);
      $users = new UserModel($db);
      $admins = $users->getUsers(null, null, PERMISSION_ADMIN);
      exit(is_array($admins) && count($admins) > 0 ? 0 : 1);
    ' "$WEB_ROOT" "$STOCK_ALLSCAN_DIR" || {
      # No password prompts in browser updates or noninteractive sessions.
      if [ "$BROWSER_UPDATE" -eq 1 ] || ! [ -r /dev/tty ] || ! [ -w /dev/tty ] || ! has_interactive_tty; then
        fail "Stock AllScan requires an administrator before mandatory login. Rerun interactively from a terminal to create one; policy remains unchanged."
      fi
      echo "Stock AllScan has no administrator. An initial administrator is required."
      if ! ask "Create a stock AllScan administrator now? [y/N]" n; then
        fail "Administrator setup declined; stock login policy unchanged."
      fi
      printf 'Administrator name (2-24 letters/numbers/spaces/.-): ' > /dev/tty
      IFS= read -r bootstrap_admin_name < /dev/tty || fail "Administrator setup interrupted."
      printf 'Password (6-16 supported ASCII characters): ' > /dev/tty
      IFS= read -r -s bootstrap_admin_password < /dev/tty || fail "Administrator setup interrupted."
      printf '\nConfirm password: ' > /dev/tty
      IFS= read -r -s bootstrap_admin_confirm < /dev/tty || fail "Administrator setup interrupted."
      printf '\n' > /dev/tty
      if [ "$bootstrap_admin_password" != "$bootstrap_admin_confirm" ]; then
        unset bootstrap_admin_password bootstrap_admin_confirm
        fail "Passwords did not match; no account created."
      fi
      if ! printf '%s\n%s\n' "$bootstrap_admin_name" "$bootstrap_admin_password" \
        | php "$PAYLOAD_DIR/scripts/asr-stock-admin-bootstrap.php" "$WEB_ROOT" "$STOCK_ALLSCAN_DIR"; then
        unset bootstrap_admin_password bootstrap_admin_confirm
        fail "Stock administrator bootstrap failed; no access policy changed."
      fi
      unset bootstrap_admin_password bootstrap_admin_confirm bootstrap_admin_name
    }
  fi
  php -r '
    $_SERVER["DOCUMENT_ROOT"] = $argv[1];
    $_SERVER["SCRIPT_NAME"] = "/allscan/index.php";
    chdir($argv[2]);
    require_once "include/common.php";
    $msg = [];
    asInit($msg);
    $db = dbInit();
    checkTables($db, $msg);
    $desired = (int)$argv[3];
    if ($desired === PERMISSION_NONE) {
      $users = new UserModel($db);
      $admins = $users->getUsers(null, null, PERMISSION_ADMIN);
      if (!is_array($admins) || count($admins) < 1) exit(2);
    }
    $now = time();
    $current = $db->getRecord("cfg", "cfg_id=" . publicPermission);
    if ($current) {
      $db->updateRow("cfg", ["val", "updated"], [$desired, $now], "cfg_id=" . publicPermission);
    } else {
      $db->insertRow("cfg", ["cfg_id", "val", "updated"], [publicPermission, $desired, $now]);
    }
    if (isset($db->error)) exit(1);
  ' "$WEB_ROOT" "$STOCK_ALLSCAN_DIR" "$requested_stock_permission" \
    || fail "The stock /allscan access policy could not be updated."
fi
if [ "$requested_stock_permission" -eq 0 ]; then
  echo "Stock /allscan/ requires an existing AllScan login."
elif [ "$requested_stock_permission" -eq 2 ]; then
  echo "Stock /allscan/ allows anonymous read-only monitoring."
else
  echo "Stock /allscan/ retained custom public permission level $requested_stock_permission."
fi

echo "Validating the ASR-only login policy..."
access_policy_status=0
php -r '
  $_SERVER["DOCUMENT_ROOT"] = $argv[1];
  $_SERVER["SCRIPT_NAME"] = "/asr/asr-api.php";
  chdir($argv[2]);
  require_once "include/common.php";
  $msg = [];
  asInit($msg);
  $db = dbInit();
  checkTables($db, $msg);
  $cfgModel = new CfgModel($db);
  $expected = (int)$argv[3];
  if ((int)($gCfg[publicPermission] ?? PERMISSION_READ_ONLY) !== $expected) exit(3);
  if ($expected === PERMISSION_NONE) {
    $userModel = new UserModel($db);
    $admins = $userModel->getUsers(null, null, PERMISSION_ADMIN);
    if (!is_array($admins) || count($admins) < 1) exit(2);
  }
' "$WEB_ROOT" "$ASR_WEB_DIR" "$([ "$ASR_LOGIN_REQUIRED" -eq 1 ] && echo 0 || echo 2)" \
  || access_policy_status=$?
case "$access_policy_status" in
  0)
    if [ "$ASR_LOGIN_REQUIRED" -eq 1 ]; then
      echo "ASR requires its own path-scoped login."
    else
      echo "ASR permits anonymous read-only monitoring through its path-scoped policy."
    fi
    ;;
  2)
    echo "WARNING: ASR requires login, but no Admin/Superuser account was found." >&2
    echo "Create an administrator through stock AllScan before attempting to sign in to ASR." >&2
    ;;
  *)
    fail "The ASR-only login policy did not validate."
    ;;
esac

echo "[6/8] Installing automatic update-survival services..."
install -o root -g root -m 755 "$RELEASE_DIR/scripts/asr-reapply.sh" /usr/local/sbin/allscan-reimagined-reapply
install -o root -g root -m 755 "$RELEASE_DIR/scripts/asr-integrity-check.sh" /usr/local/sbin/allscan-reimagined-integrity-check
install -o root -g root -m 755 "$RELEASE_DIR/scripts/asr-rollback.py" /usr/local/sbin/allscan-reimagined-rollback
install -o root -g root -m 755 "$RELEASE_DIR/scripts/asr-updater.py" /usr/local/sbin/allscan-reimagined-updater
cat > /etc/systemd/system/allscan-reimagined-reapply.service <<'EOF'
[Unit]
Description=Reapply AllScan Reimagined after an official AllScan update
After=apache2.service

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/local/sbin/allscan-reimagined-integrity-check
EOF
cat > /etc/systemd/system/allscan-reimagined-reapply.path <<EOF
[Unit]
Description=Watch official AllScan files for replacement

[Path]
PathChanged=$STOCK_ALLSCAN_DIR/include/common.php
Unit=allscan-reimagined-reapply.service

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/allscan-reimagined-reapply.timer <<'EOF'
[Unit]
Description=Periodic AllScan Reimagined integrity check

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
RandomizedDelaySec=45s
Unit=allscan-reimagined-reapply.service

[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/allscan-reimagined-reapply-delayed.timer <<'EOF'
[Unit]
Description=Apply saved AllScan Reimagined settings after the web response completes

[Timer]
OnActiveSec=3s
AccuracySec=250ms
Unit=allscan-reimagined-reapply.service
EOF
systemctl daemon-reload

if [ "$BROWSER_UPDATE" -eq 1 ]; then
  /usr/local/sbin/allscan-reimagined-updater internal-progress "$ASR_UPDATE_JOB_ID" health >/dev/null
fi
echo "[7/8] Validating the installed application..."
echo "  Checking installed PHP files..."
validate_command "ASR API PHP syntax" php -l "$ASR_WEB_DIR/asr-api.php" >/dev/null
validate_command "stock entry-point PHP syntax under /asr" php -l "$ASR_WEB_DIR/index.php" >/dev/null
validate_command "rollback status PHP syntax" php -l "$ASR_WEB_DIR/asr-settings/rollback-status.php" >/dev/null
validate_command "instructions PHP syntax" php -l "$ASR_WEB_DIR/asr-instructions/index.php" >/dev/null
validate_command "Asterisk Manager PHP syntax" php -l "$ASR_WEB_DIR/astapi/AMI.php" >/dev/null
validate_command "AMI circuit breaker PHP syntax" php -l "$ASR_WEB_DIR/astapi/asrAmiGuard.php" >/dev/null
validate_command "Node command PHP syntax" php -l "$ASR_WEB_DIR/astapi/cmd.php" >/dev/null
validate_command "ASTAPI server PHP syntax" php -l "$ASR_WEB_DIR/astapi/server.php" >/dev/null
validate_command "EchoLink helper PHP syntax" php -l "$ASR_WEB_DIR/astapi/asrEchoLink.php" >/dev/null
validate_command "Bridge-status privacy helper PHP syntax" php -l "$ASR_WEB_DIR/include/asrBridgeStatus.php" >/dev/null
validate_command "CPU temperature helper PHP syntax" php -l "$ASR_WEB_DIR/include/asrCpuTemperature.php" >/dev/null
validate_command "Passkey sign-in module PHP syntax" php -l "$ASR_WEB_DIR/include/asrPasskeys.php" >/dev/null
validate_command "Bridge-status privacy self-test" php "$RELEASE_DIR/scripts/asr-bridge-status-privacy-self-test.php"
validate_command "CPU temperature sensor-selection self-test" php "$RELEASE_DIR/scripts/asr-cpu-temperature-self-test.php"
if command -v node >/dev/null 2>&1; then
  validate_command "ASR-wide CPU temperature consumer self-test" node "$RELEASE_DIR/scripts/asr-cpu-temperature-consumers-self-test.mjs"
else
  echo "  Node.js is not installed; build-time JavaScript consumer validation already passed."
fi
echo "  Checking release notification, rollback, bridge, Favorites, and access helpers..."
validate_command "release-check helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-release-check.py" --self-test >/dev/null
validate_command "rollback helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-rollback.py" self-test >/dev/null
validate_command "bridge-control helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-bridge-control.py" --self-test >/dev/null
validate_command "Standard Bridge stale/activity status self-test" \
  python3 "$RELEASE_DIR/scripts/asr-bridge-stale-status-self-test.py" >/dev/null 2>&1
validate_command "bridge Settings self-test" \
  php "$RELEASE_DIR/scripts/asr-settings-bridge-self-test.php" >/dev/null
validate_command "EchoLink connected-callsign self-test" \
  php "$RELEASE_DIR/scripts/asr-echolink-self-test.php" >/dev/null
validate_command "bridge connected-client collector self-test" \
  php "$RELEASE_DIR/scripts/asr-bridge-clients.php" --self-test >/dev/null
validate_command "YSF bridge-control helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-ysf-bridge-control.py" --self-test >/dev/null
validate_command "P25 bridge-control helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-p25-bridge-control.py" self-test >/dev/null
validate_command "NXDN bridge-control helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-nxdn-bridge-control.py" self-test >/dev/null
validate_command "M17 bridge-control helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-m17-bridge-control.py" --self-test >/dev/null
validate_command "M17 USRP connector self-test" \
  python3 "$RELEASE_DIR/scripts/asr-m17-usrp-connector.py" --self-test >/dev/null
validate_command "fixed-bridge recovery helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-fixed-bridge-recovery.py" --self-test >/dev/null
validate_command "bridge lifecycle helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-bridge-lifecycle.py" self-test >/dev/null
validate_command "startup bridge summary helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-startup-bridge-summary.py" --self-test >/dev/null
validate_command "protected configuration metadata self-test" \
  python3 "$RELEASE_DIR/scripts/asr-protected-config-metadata.py" --self-test >/dev/null
validate_command "DMR connected-client roster stability self-test" \
  python3 "$RELEASE_DIR/scripts/asr-dmr-roster-stability-self-test.py" >/dev/null
validate_command "node-wide TGIF session helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-tgif-user-session.py" self-test >/dev/null
validate_command "direct DMR TGIF proxy self-test" \
  python3 "$RELEASE_DIR/runtime/dmr/asr-tgif-dmr-proxy.py" --self-test >/dev/null
validate_command "managed direct DMR installer self-test" \
  python3 "$RELEASE_DIR/scripts/asr-bridge-setup-dmr-self-test.py" >/dev/null
validate_command "bridge real-PCM telemetry self-test" \
  python3 "$RELEASE_DIR/scripts/asr-bridge-audio-telemetry.py" --self-test >/dev/null
validate_command "Favorites update helper self-test" \
  python3 "$RELEASE_DIR/scripts/asr-favorites-update.py" --self-test >/dev/null
  python3 "$RELEASE_DIR/scripts/asr-favorites-manager.py" --self-test >/dev/null
validate_command "canonical Favorites source self-test" \
  python3 "$RELEASE_DIR/scripts/asr-favorites-source.py" --self-test >/dev/null
  python3 "$RELEASE_DIR/scripts/asr-patch-html-nullability.py" --self-test >/dev/null
validate_command "loopback endpoint validation self-test" \
  python3 "$RELEASE_DIR/scripts/asr-loopback-validate.py" --self-test >/dev/null
validate_command "multiple Favorites discovery self-test" \
  php "$RELEASE_DIR/scripts/asr-favorites-discovery-self-test.php" >/dev/null
validate_command "instructions and Settings self-test" \
  python3 "$RELEASE_DIR/scripts/asr-instructions-self-test.py" >/dev/null
validate_command "stock topology formula self-test" \
  python3 "$RELEASE_DIR/scripts/asr-stock-count-helper.py" --self-test >/dev/null
validate_command "side-by-side runtime source self-test" \
  php "$RELEASE_DIR/scripts/asr-runtime-source-self-test.php" >/dev/null
validate_command "lookup and map backend self-test" \
  php "$RELEASE_DIR/scripts/asr-lookup-map-self-test.php" >/dev/null
validate_command "ASR access-policy self-test" \
  php "$RELEASE_DIR/scripts/asr-access-policy-self-test.php" >/dev/null
validate_command "AllScan client helper shell syntax" \
  bash -n /usr/local/bin/allscan_wt_clients.sh
validate_command "restricted Asterisk reader shell syntax" \
  sh -n /usr/local/sbin/allscan-reimagined-asterisk-read
validate_command "restricted Asterisk reader self-test" \
  /usr/local/sbin/allscan-reimagined-asterisk-read --self-test >/dev/null
validate_command "reboot helper shell syntax" \
  sh -n /usr/local/sbin/allscan-reimagined-reboot
validate_command "reboot helper self-test" \
  /usr/local/sbin/allscan-reimagined-reboot --self-test >/dev/null
echo "  Enabling the daily release-notification timer..."
validate_command "enable/start release-check timer" \
  systemctl enable --now allscan-reimagined-release-check.timer >/dev/null
validate_command "release-check timer is enabled" \
  systemctl is-enabled --quiet allscan-reimagined-release-check.timer
validate_command "release-check timer is active" \
  systemctl is-active --quiet allscan-reimagined-release-check.timer
echo "  Running an initial release-notification check..."
validate_command "initial release check" \
  systemctl restart allscan-reimagined-release-check.service
if python3 - "$ASR_VERSION" /run/allscan-reimagined/release-check/release-status.json <<'PY'
import json
import sys
from pathlib import Path

expected_version = sys.argv[1]
cache = Path(sys.argv[2])
if not cache.is_file():
    raise SystemExit(1)
payload = json.loads(cache.read_text(encoding="utf-8"))
raise SystemExit(
    0 if (
        payload.get("ok") is True
        and payload.get("installedVersion") == expected_version
        and payload.get("status") in {"up_to_date", "update_available"}
    ) else 1
)
PY
then
  echo "  Initial release status is ready."
else
  echo "  Initial release status is pending; the daily timer will retry automatically."
fi
validate_command "rollback job unit was installed" \
  test -f /etc/systemd/system/allscan-reimagined-rollback@.service
validate_command "browser update job unit was installed" \
  test -f /etc/systemd/system/allscan-reimagined-update@.service
if python3 - /etc/allscan-reimagined/config.json <<'PY'
import json
import re
import sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
raise SystemExit(
    0 if any(
        isinstance(item, dict)
        and item.get("cardType", "standard") == "standard"
        and re.sub(
            r"[^a-z0-9]", "",
            str(item.get("mode", item.get("id", ""))).lower(),
        ).startswith(("dmr", "ysf", "p25", "nxdn", "m17"))
        for item in payload.get("bridges", [])
    ) else 1
)
PY
then
  validate_command "configured Standard Bridge status service is active" \
    systemctl is-active --quiet allscan-reimagined-standard-bridge-status.service
fi
if python3 - /etc/allscan-reimagined/config.json <<'PY'
import json
import sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
raise SystemExit(
    0 if any(
        isinstance(item, dict) and item.get("cardType") == "dmr_net"
        for item in payload.get("bridges", [])
    ) else 1
)
PY
then
  validate_command "configured DMR Net live service is active" \
    systemctl is-active --quiet allscan-reimagined-dmr-net-live.service
fi
if python3 - /etc/allscan-reimagined/config.json <<'PY'
import json
import sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
raise SystemExit(
    0 if any(
        isinstance(item, dict) and item.get("cardType") == "ysf_net"
        for item in payload.get("bridges", [])
    ) else 1
)
PY
then
  validate_command "configured YSF Net live service is active" \
    systemctl is-active --quiet allscan-reimagined-ysf-net-live.service
fi
if ! rollback_json=$(/usr/local/sbin/allscan-reimagined-rollback list --json); then
  fail "Validation failed: rollback backup listing"
fi
if ! printf '%s' "$rollback_json" | python3 -c '
import json, sys
data = json.load(sys.stdin)
assert data.get("ok") is True
assert isinstance(data.get("backups"), list)
'; then
  fail "Validation failed: rollback listing JSON"
fi
if ! runtime_json=$(validate_loopback_after_upgrade \
  --expect json \
  "${ASR_LOOPBACK_BASE_URL:-http://127.0.0.1}/asr/asr-api.php?action=runtime-config"); then
  fail "Validation failed: /asr runtime-config endpoint"
fi
if ! printf '%s' "$runtime_json" | php -r '
  $data = json_decode(stream_get_contents(STDIN), true, 512, JSON_THROW_ON_ERROR);
  if (($data["ok"] ?? false) !== true || empty($data["node"])) exit(1);
'; then
  fail "Validation failed: runtime-config response content"
fi
if ! auth_json=$(validate_loopback_after_upgrade \
  --expect json \
  "${ASR_LOOPBACK_BASE_URL:-http://127.0.0.1}/asr/asr-api.php?action=auth-status"); then
  fail "Validation failed: /asr auth-status endpoint"
fi
if ! printf '%s' "$auth_json" | php -r '
  $data = json_decode(stream_get_contents(STDIN), true, 512, JSON_THROW_ON_ERROR);
  $config = json_decode((string) file_get_contents($argv[1]), true, 512, JSON_THROW_ON_ERROR);
  $requireLogin = !array_key_exists("requireLogin", $config) || !empty($config["requireLogin"]);
  $expected = $requireLogin ? 0 : 2;
  if ((int)($data["publicPermission"] ?? -1) !== $expected) {
      fwrite(STDERR, "ASR effective access policy does not match requireLogin.\n");
      exit(1);
  }
' /etc/allscan-reimagined/config.json; then
  fail "Validation failed: ASR effective login policy"
fi
validate_command "stock /allscan access policy" php -r '
  $_SERVER["DOCUMENT_ROOT"] = $argv[1];
  $_SERVER["SCRIPT_NAME"] = "/allscan/index.php";
  chdir($argv[2]);
  require_once "include/common.php";
  $msg = [];
  asInit($msg);
  $db = dbInit();
  checkTables($db, $msg);
  new CfgModel($db);
  if ((int)($gCfg[publicPermission] ?? PERMISSION_READ_ONLY) !== (int)$argv[3]) exit(1);
' "$WEB_ROOT" "$STOCK_ALLSCAN_DIR" "$requested_stock_permission"
if ! validate_loopback_after_upgrade \
  --expect html \
  --contains 'assets/index-' \
  "${ASR_LOOPBACK_BASE_URL:-http://127.0.0.1}/asr/" >/dev/null; then
  fail "Validation failed: /asr page did not serve its built assets"
fi
validate_command "enable/start reapply path and timer" \
  systemctl enable --now allscan-reimagined-reapply.path allscan-reimagined-reapply.timer

if [ "$current_version" != "$latest_version" ] || [ "$STOCK_OVERLAY_DETECTED" -eq 1 ]; then
  validate_command "managed Zello stock mount recovery" \
    python3 "$PAYLOAD_DIR/scripts/asr-rollback.py" refresh-zello-stock-mount "$STOCK_ALLSCAN_DIR"
fi

trap - ERR INT TERM
rm -rf "$RELEASE_PREVIOUS"
RELEASE_PREVIOUS=""
RELEASE_REPLACED=0
RELEASE_PREVIOUS_ARMED=0
CHANGES_STARTED=0
[ -n "$MIGRATED_STOCK_DIR" ] && rm -rf -- "$MIGRATED_STOCK_DIR"
MIGRATED_STOCK_ARMED=0
[ -n "$STOCK_PREVIOUS_DIR" ] && rm -rf -- "$STOCK_PREVIOUS_DIR"
STOCK_PREVIOUS_ARMED=0
STOCK_PREVIOUS_DIR=""
ALLSCAN_OLD_ARMED=0
if ! prune_old_backups; then
  echo "WARNING: Old rollback backups could not be pruned automatically." >&2
fi

# ASR is updated and healthy. Update ASRPlus too where its package is installed
# (backup, checks, automatic restore). An ASRPlus problem never undoes ASR.
if [ -f "$PAYLOAD_DIR/asrplus/install.sh" ]; then
  if ! sh "$PAYLOAD_DIR/asrplus/install.sh" --upgrade; then
    echo "WARNING: ASRPlus was not updated; the previous ASRPlus was kept running." >&2
  fi
fi

asr_diagnostic completed
echo "[8/8] Installation complete."
echo
echo "AllScan backend:       $latest_version"
echo "AllScan Reimagined:    $ASR_VERSION_LABEL"
echo "Personal configuration: /etc/allscan-reimagined/config.json"
echo "Rollback backup:        $BACKUP_DIR"
echo "Stock AllScan:           http://$(hostname -I | awk '{print $1}')/allscan/"
echo "AllScan Reimagined:      http://$(hostname -I | awk '{print $1}')/asr/"
echo "Open either address in a browser. The interfaces share accounts and node data,"
echo "but each keeps a separate login session."
echo
echo "Existing user accounts and passwords were not changed."
