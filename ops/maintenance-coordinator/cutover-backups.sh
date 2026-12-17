#!/bin/bash
# Move the Dev Server backup timers to the maintenance coordinator.
#   sudo bash cutover-backups.sh            install, verify, roll back on failure
#   sudo bash cutover-backups.sh rollback   return to the previous user timers
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 022

SRC="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
LIB=/usr/local/libexec/allscan-reimagined
UNITS=/etc/systemd/system
KEEP=/var/lib/asr-maintenance-cutover
GUARD=/usr/local/sbin/ke7wil-weekly-reboot.py
HEALTH=/home/josh/.local/bin/dev-health
CHECKOUT=/home/josh/repos/ke7wil-dev-control-center
MARK_DIR=/etc/asr-maintenance
MARK=$MARK_DIR/maintenance-backup-enrolled
OLD_TIMERS=(ke7wil-encrypted-source-backup.timer ke7wil-off-machine-backup.timer ke7wil-backup-verify.timer)
NEW_TIMERS=(asr-maintenance-backup-supervisor.timer asr-maintenance-backup-retry.timer
            asr-maintenance-monitoring-copy.timer asr-maintenance-monitoring-verify.timer)
NEW_UNITS=("${NEW_TIMERS[@]}" asr-maintenance-backup-supervisor.service asr-maintenance-backup-retry.service
           asr-maintenance-monitoring-copy.service asr-maintenance-monitoring-verify.service
           asr-maintenance-manual-source.service 'asr-maintenance-encrypted-backup@.service'
           'asr-maintenance-manual-source@.service' 'asr-maintenance-monitoring-copy@.service'
           'asr-maintenance-monitoring-verify@.service')
MODULES=(coordinator adapters backup-supervisor backup-schedule interactive-backup)

user_systemctl() { systemctl --user --machine=josh@.host "$@"; }

rollback() {
  echo "== Rolling back to the previous backup timers"
  systemctl disable --now "${NEW_TIMERS[@]}" 2>/dev/null || true
  rm -f "$MARK" /var/lib/asr-maintenance-notify/{scheduled-backup,monitoring-copy,monitoring-verify}.json
  user_systemctl enable --now "${OLD_TIMERS[@]}"
  [ -f "$KEEP/weekly-reboot.py" ] && install -o root -g root -m "$(cat "$KEEP/weekly-reboot.mode")" "$KEEP/weekly-reboot.py" "$GUARD"
  [ -f "$KEEP/dev-health" ] && install -o josh -g josh -m 0755 "$KEEP/dev-health" "$HEALTH"
  echo "Rolled back. Previous timers are active."
}

[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
if [ "${1:-}" = rollback ]; then rollback; exit 0; fi
[ -z "${1:-}" ] || { echo "Unknown option"; exit 1; }
[ ! -e "$MARK" ] || { echo "Already cut over. Use: rollback"; exit 1; }

echo "== Checks"
for unit in "${OLD_TIMERS[@]%.timer}"; do
  state=$(user_systemctl show "$unit.service" -p ActiveState --value)
  [ "$state" = inactive ] || [ "$state" = failed ] || { echo "$unit is running; try again later"; exit 1; }
done
[ "$(date +%H)" != 02 ] && [ "$(date +%H)" != 03 ] && [ "$(date +%H)" != 04 ] || { echo "Do not run between 2 and 5 AM"; exit 1; }
grep -q 'maintenance-entry-gate' "$CHECKOUT/scripts/encrypted-source-backup.py" || { echo "Backup scripts are not updated"; exit 1; }

echo "== Install files (timers stay as they are)"
install -d -o root -g root -m 0700 "$KEEP"
[ -f "$KEEP/weekly-reboot.py" ] || { cp "$GUARD" "$KEEP/weekly-reboot.py"; stat -c %a "$GUARD" > "$KEEP/weekly-reboot.mode"; }
[ -f "$KEEP/dev-health" ] || cp "$HEALTH" "$KEEP/dev-health"
install -d -o root -g root -m 0755 "$LIB" "$MARK_DIR" /var/lib/asr-maintenance-notify
install -d -o root -g root -m 0700 /var/lib/asr-maintenance-backup-proofs
for name in "${MODULES[@]}"; do
  install -o root -g root -m 0644 "$SRC/scripts/asr-maintenance-$name.py" "$LIB/"
done
for unit in "${NEW_UNITS[@]}"; do
  install -o root -g root -m 0644 "$SRC/ops/maintenance-coordinator/$unit" "$UNITS/$unit"
done
systemctl daemon-reload
python3 -I - "$LIB" <<'PY'
import runpy, sys
from pathlib import Path
lib = Path(sys.argv[1])
if not Path("/var/lib/asr-maintenance").exists():
    runpy.run_path(str(lib / "asr-maintenance-coordinator.py"))["Coordinator"]().initialize()
if not Path("/var/lib/asr-maintenance-schedule").exists():
    schedule = runpy.run_path(str(lib / "asr-maintenance-backup-schedule.py"))
    schedule["Schedule"]("/var/lib/asr-maintenance-schedule").initialize()
state = runpy.run_path(str(lib / "asr-maintenance-coordinator.py"))["Coordinator"]().status()["state"]
assert state == "ready", state
print("Coordinator ready")
PY

trap 'echo "FAILED"; rollback' ERR
echo "== Switch"
printf 'asr-maintenance-backup-v1\n' > "$MARK"; chmod 0644 "$MARK"
user_systemctl disable --now "${OLD_TIMERS[@]}"
python3 -I - "$GUARD" <<'PY'
import sys
from pathlib import Path
path = Path(sys.argv[1]); text = path.read_text()
line = '            reasons.append("Backup task is active or its state is unknown: " + unit)\n'
added = ('    # Coordinated system-manager backups: a running oneshot is "activating".\n'
         '    running = run("/usr/bin/systemctl", "list-units", "--plain", "--no-legend",\n'
         '                  "--state=activating", "asr-maintenance-*.service")\n'
         '    if running.strip():\n'
         '        reasons.append("Coordinated backup task is running")\n')
if "Coordinated backup task is running" not in text:
    assert text.count(line) == 1, "Unexpected reboot guard"
    text = text.replace(line, line + added)
    compile(text, str(path), "exec")
    path.write_text(text)
print("Weekly reboot waits for coordinated backups")
PY
install -o josh -g josh -m 0755 "$CHECKOUT/monitor/dev-health" "$HEALTH"

echo "== Prove it: verify the latest monitoring backup, then one real encrypted backup (about 3 minutes)"
systemctl start asr-maintenance-monitoring-verify.service
echo "Monitoring restore check: verified"
systemctl start asr-maintenance-manual-source.service
echo "Encrypted backup: verified"
systemctl enable --now "${NEW_TIMERS[@]}"
trap - ERR
systemctl list-timers 'asr-maintenance-*' --no-pager
echo "DONE. Backups now run through the coordinator."
