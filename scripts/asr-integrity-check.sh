#!/bin/bash
set -Eeuo pipefail

MASTER_DIR="${ASR_MASTER_DIR:-/opt/allscan-reimagined/current}"
if [ "${ASR_INSTALL_LOCK_HELD:-0}" != "1" ]; then
  LOCK_PATH="${ASR_LOCK_PATH:-/run/lock/allscan-reimagined-rollback.lock}"
  mkdir -p "$(dirname "$LOCK_PATH")"
  exec 9>"$LOCK_PATH"
  flock -n 9 || exit 0
fi
if [ -n "${ASR_WEB_ROOT:-}" ]; then
  WEB_ROOT="$ASR_WEB_ROOT"
elif [ -d /var/www/html/allscan ]; then
  WEB_ROOT="/var/www/html"
elif [ -d /srv/http/allscan ]; then
  WEB_ROOT="/srv/http"
else
  exit 0
fi
STOCK_ALLSCAN_DIR="${STOCK_ALLSCAN_DIR:-$WEB_ROOT/allscan}"
ASR_WEB_DIR="${ASR_WEB_DIR:-$WEB_ROOT/asr}"
[ -d "$STOCK_ALLSCAN_DIR" ] || exit 0

# New qualified releases carry a manifest independent of the repairable web tree.
# Legacy releases may not have one; never generate an approval during repair.
if [ -f "$MASTER_DIR/frontend-manifest.json" ] || [ -f "$MASTER_DIR/scripts/asr-frontend-lock.py" ]; then
  python3 "$MASTER_DIR/scripts/asr-frontend-lock.py" verify "$MASTER_DIR/frontend-manifest.json" "$MASTER_DIR/web" || {
    logger -t allscan-reimagined 'ASR integrity: qualified frontend authority mismatch; refusing automatic reapply'
    exit 1
  }
fi
needs_reapply=0
if [ -f "$MASTER_DIR/frontend-manifest.json" ] && ! python3 "$MASTER_DIR/scripts/asr-frontend-lock.py" verify "$MASTER_DIR/frontend-manifest.json" "$ASR_WEB_DIR"; then
  # A verified authority can repair frontend-only drift without restarting radio services.
  logger -t allscan-reimagined 'ASR integrity: frontend drift; verified web-only repair'
  ASR_INSTALL_LOCK_HELD=1 ASR_REAPPLY_WEB_ONLY=1 bash "${ASR_REAPPLY_COMMAND:-$MASTER_DIR/scripts/asr-reapply.sh}"
  python3 "$MASTER_DIR/scripts/asr-frontend-lock.py" verify "$MASTER_DIR/frontend-manifest.json" "$ASR_WEB_DIR"
fi
files_match() {
  local master="$1" installed="$2" master_size installed_size
  [ -f "$installed" ] || return 1
  master_size=$(stat -c %s "$master" 2>/dev/null) || return 1
  installed_size=$(stat -c %s "$installed" 2>/dev/null) || return 1
  [ "$master_size" = "$installed_size" ] || return 1
  # Equal size is not proof of equal content: stale JS/CSS bundles can have
  # identical lengths. Compare bytes for every managed file, including >1 MiB.
  cmp -s "$master" "$installed"
}

[ -f "$ASR_WEB_DIR/index.html" ] || needs_reapply=1
[ -f "$ASR_WEB_DIR/asr-api.php" ] || needs_reapply=1
[ -L "$ASR_WEB_DIR/bridge-live.json" ] \
  && [ "$(readlink "$ASR_WEB_DIR/bridge-live.json" 2>/dev/null || true)" = "$STOCK_ALLSCAN_DIR/bridge-live.json" ] \
  || needs_reapply=1
if [ "${ASR_INTEGRITY_WEB_ONLY:-0}" != "1" ]; then
WEB_GROUP="www-data"
getent group "$WEB_GROUP" >/dev/null 2>&1 || WEB_GROUP="apache"
getent group "$WEB_GROUP" >/dev/null 2>&1 || WEB_GROUP="http"
getent group "$WEB_GROUP" >/dev/null 2>&1 || exit 1
[ -x /usr/local/sbin/allscan-reimagined-rollback ] || needs_reapply=1
# A missing updater must trigger self-repair, not a permanent 503 in the dashboard.
[ -x /usr/local/sbin/allscan-reimagined-updater ] || needs_reapply=1
[ ! -L /usr/local/sbin/allscan-reimagined-asterisk-read ] \
  && [ -f /usr/local/sbin/allscan-reimagined-asterisk-read ] \
  && [ "$(stat -c '%U:%G:%a:%h' /usr/local/sbin/allscan-reimagined-asterisk-read 2>/dev/null)" = "root:root:755:1" ] \
  || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-bridge-control ] || needs_reapply=1
# After a rollback this newer check can guard an older release without the reboot
# helper. Its reapply cannot install one, so asking for it would rebuild /asr forever.
if [ -f "$MASTER_DIR/scripts/asr-reboot-helper.sh" ]; then
  [ -x /usr/local/sbin/allscan-reimagined-reboot ] || needs_reapply=1
  grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-reboot --now" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
fi
if [ -f "$MASTER_DIR/scripts/asr_bridge_status.py" ]; then
  [ -x /usr/local/sbin/allscan-reimagined-standard-bridge-status ] || needs_reapply=1
  [ -r /usr/local/sbin/asr_bridge_status.py ] || needs_reapply=1
fi
[ -x /usr/local/sbin/allscan-reimagined-ysf-bridge-control ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-bridge-lifecycle ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-startup-bridge-summary ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-favorites-update ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-favorites-manager ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-tgif-user-session ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-apache-listeners ] || needs_reapply=1
if [ -s /etc/allscan-reimagined/apache-listeners.json ]; then
  [ -L /etc/apache2/conf-enabled/allscan-reimagined-listeners.conf ] || needs_reapply=1
  [ -f /etc/apache2/conf-available/allscan-reimagined-listeners.conf ] || needs_reapply=1
fi
[ -f /etc/systemd/system/allscan-reimagined-tgif-user-sessions.service ] || needs_reapply=1
systemctl is-enabled --quiet allscan-reimagined-tgif-user-sessions.service || needs_reapply=1
systemctl is-active --quiet allscan-reimagined-tgif-user-sessions.service || needs_reapply=1
[ ! -e /etc/systemd/system/allscan-reimagined-tgif-user-sessions.timer ] || needs_reapply=1
[ -d /run/allscan-reimagined-bridge-control ] || needs_reapply=1
[ "$(stat -c '%U:%G:%a' /run/allscan-reimagined-bridge-control 2>/dev/null)" = "root:root:755" ] || needs_reapply=1
if [ -f "$MASTER_DIR/scripts/asr_bridge_status.py" ]; then
  [ -d /run/allscan-reimagined-standard-bridge-status ] || needs_reapply=1
  [ "$(stat -c '%U:%G:%a' /run/allscan-reimagined-standard-bridge-status 2>/dev/null)" = "root:root:755" ] || needs_reapply=1
fi
[ -d /run/allscan-reimagined-ysf-bridge-control ] || needs_reapply=1
[ "$(stat -c '%U:%G:%a' /run/allscan-reimagined-ysf-bridge-control 2>/dev/null)" = "root:$WEB_GROUP:2750" ] || needs_reapply=1
[ -d /var/log/allscan-reimagined ] || needs_reapply=1
[ "$(stat -c '%U:%G:%a' /var/log/allscan-reimagined 2>/dev/null)" = "root:root:750" ] || needs_reapply=1
for lifecycle_dir in bridge-ownership bridge-tombstones bridge-deletion-queue bridge-creation-intents; do
  [ "$(stat -c '%U:%G:%a' "/var/lib/allscan-reimagined/$lifecycle_dir" 2>/dev/null)" = "root:root:700" ] || needs_reapply=1
done
[ -f /etc/systemd/system/allscan-reimagined-startup-bridge-summary.service ] || needs_reapply=1
[ -f /etc/systemd/system/allscan-reimagined-net-bridge-recovery.service ] || needs_reapply=1
if python3 - /etc/allscan-reimagined/config.json <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
mode = str(payload.get("netBridgeMode", "")).lower()
expected = f"{mode}_net"
raise SystemExit(0 if mode in {"dmr", "ysf", "p25", "nxdn", "m17"} and any(
    isinstance(item, dict) and item.get("cardType") == expected
    and str(item.get("node", "")) == "1999"
    for item in payload.get("bridges", [])
) else 1)
PY
then
  systemctl is-enabled --quiet allscan-reimagined-net-bridge-recovery.service || needs_reapply=1
fi
[ ! -L /etc/sudoers.d/allscan-reimagined ] \
  && [ -f /etc/sudoers.d/allscan-reimagined ] \
  && [ "$(stat -c '%U:%G:%a:%h' /etc/sudoers.d/allscan-reimagined 2>/dev/null)" = "root:root:440:1" ] \
  || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-lifecycle preview-all" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-lifecycle status" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-lifecycle queue-deletion" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-asterisk-read" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-tgif-user-session status node" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-favorites-manager *" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-timer-control *" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-timer-control ] || needs_reapply=1
[ -x /usr/local/sbin/allscan-reimagined-echolink-setup ] || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup status" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup apply --actor [A-Za-z0-9_.@+-]*" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --check-json" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --preflight-json" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --queue-update" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --recover-json" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --status-json [0-9]*" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
grep -Fqx "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --diagnostic-json [0-9]*" /etc/sudoers.d/allscan-reimagined 2>/dev/null || needs_reapply=1
[ ! -L /etc/allscan-reimagined/config.json ] \
  && [ "$(stat -c '%U:%G:%a:%h' /etc/allscan-reimagined/config.json 2>/dev/null)" = "root:$WEB_GROUP:664:1" ] \
  || needs_reapply=1
if [ -e /etc/allscan-reimagined/secrets.json ] || [ -L /etc/allscan-reimagined/secrets.json ]; then
  [ ! -L /etc/allscan-reimagined/secrets.json ] \
    && [ "$(stat -c '%U:%G:%a:%h' /etc/allscan-reimagined/secrets.json 2>/dev/null)" = "root:$WEB_GROUP:640:1" ] \
    || needs_reapply=1
fi
[ -f /etc/systemd/system/allscan-reimagined-rollback@.service ] || needs_reapply=1
[ -f /etc/systemd/system/allscan-reimagined-update@.service ] || needs_reapply=1
[ -f /etc/systemd/system/allscan-reimagined-reapply-delayed.timer ] || needs_reapply=1
if python3 - /etc/allscan-reimagined/config.json <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
raise SystemExit(
    0 if any(
        isinstance(item, dict) and item.get("cardType") == "dmr_net"
        for item in payload.get("bridges", [])
    ) else 1
)
PY
then
  [ -f /etc/systemd/system/allscan-reimagined-dmr-net-live.service ] || needs_reapply=1
  systemctl is-enabled --quiet allscan-reimagined-dmr-net-live.service || needs_reapply=1
fi
if python3 - /etc/allscan-reimagined/config.json <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
raise SystemExit(
    0 if any(
        isinstance(item, dict) and item.get("cardType") == "ysf_net"
        for item in payload.get("bridges", [])
    ) else 1
)
PY
then
  [ -f /etc/systemd/system/allscan-reimagined-ysf-net-live.service ] || needs_reapply=1
  systemctl is-enabled --quiet allscan-reimagined-ysf-net-live.service || needs_reapply=1
  [ ! -e /etc/systemd/system/allscan-reimagined-ysf-hosts-refresh.service ] || needs_reapply=1
  [ ! -e /etc/systemd/system/allscan-reimagined-ysf-hosts-refresh.timer ] || needs_reapply=1
  [ "$(systemctl show allscan-reimagined-ysf-hosts-refresh.service -p LoadState --value 2>/dev/null)" = "not-found" ] || needs_reapply=1
  [ "$(systemctl show allscan-reimagined-ysf-hosts-refresh.timer -p LoadState --value 2>/dev/null)" = "not-found" ] || needs_reapply=1
fi
if [ -f "$MASTER_DIR/scripts/asr-release-check.py" ]; then
  [ -x /usr/local/sbin/allscan-reimagined-release-check ] || needs_reapply=1
  [ -f /etc/systemd/system/allscan-reimagined-release-check.service ] || needs_reapply=1
  [ -f /etc/systemd/system/allscan-reimagined-release-check.timer ] || needs_reapply=1
  systemctl is-enabled --quiet allscan-reimagined-release-check.timer || needs_reapply=1
  systemctl is-active --quiet allscan-reimagined-release-check.timer || needs_reapply=1
fi
fi
if [ "$needs_reapply" -eq 0 ]; then
  files_match "$MASTER_DIR/server/asr-api.php" "$ASR_WEB_DIR/asr-api.php" || needs_reapply=1
fi
if [ "$needs_reapply" -eq 0 ]; then
  files_match "$MASTER_DIR/scripts/asr-asterisk-read.sh" \
    /usr/local/sbin/allscan-reimagined-asterisk-read || needs_reapply=1
fi
if [ "$needs_reapply" -eq 0 ] && [ -f "$MASTER_DIR/scripts/asr-reboot-helper.sh" ]; then
  files_match "$MASTER_DIR/scripts/asr-reboot-helper.sh" \
    /usr/local/sbin/allscan-reimagined-reboot || needs_reapply=1
fi
if [ "$needs_reapply" -eq 0 ]; then
  while IFS= read -r master_file; do
    relative=${master_file#"$MASTER_DIR/web/"}
    files_match "$master_file" "$ASR_WEB_DIR/$relative" || { needs_reapply=1; break; }
  done < <(find "$MASTER_DIR/web" -type f | sort)
fi
backend_version=$(sed -n 's/^\$AllScanVersion = "\([^"]*\)";.*/\1/p' "$STOCK_ALLSCAN_DIR/include/common.php" 2>/dev/null | head -1)
compat_dir="$MASTER_DIR/compat/allscan-${backend_version:-unknown}"
if [ ! -d "$compat_dir" ]; then
  logger -t allscan-reimagined \
    "No exact compatibility layer for stock AllScan ${backend_version:-unknown}; keeping current /asr"
  exit 1
fi
if [ "$needs_reapply" -eq 0 ]; then
  for relative in \
    include/common.php \
    include/dbUtils.php \
    include/CfgModel.php \
    include/UserModel.php \
    include/asrBridgeStatus.php \
    include/asrCpuTemperature.php \
    include/asrPasskeys.php \
    user/settings/index.php \
    asr-settings/index.php \
    asr-settings/rollback-status.php \
    asr-instructions/index.php \
    lookup/index.php \
    lookup/network-graph.php \
    lookup/node-info.php \
    echolink-lookup/index.php \
    performance/index.php \
    css/asr-admin.css \
    astapi/server.php \
    astapi/asrAmiGuard.php \
    astapi/cmd.php \
    astapi/asrEchoLink.php \
    astapi/AMI.php; do
    [ -f "$compat_dir/$relative" ] || continue
    files_match "$compat_dir/$relative" "$ASR_WEB_DIR/$relative" || { needs_reapply=1; break; }
  done
fi

if [ "$needs_reapply" -eq 1 ]; then
  # Never repair the live dashboard from an internally inconsistent master.
  # This would perpetuate an old frontend even after the runtime was upgraded.
  if [ -f "$MASTER_DIR/package.json" ] && ! python3 - "$MASTER_DIR" <<'PY_ASR_MASTER_RELEASE'
import json, pathlib, re, sys
master = pathlib.Path(sys.argv[1])
try:
    version = json.loads((master / "package.json").read_text(encoding="utf-8"))["version"]
    api = (master / "server/asr-api.php").read_text(encoding="utf-8")
    match = re.search(r"const\s+ASR_VERSION\s*=\s*['\"]([^'\"]+)['\"]", api)
    if not isinstance(version, str) or not match or match.group(1) != version:
        raise ValueError("master package/API version mismatch")
    html = (master / "web/index.html").read_text(encoding="utf-8")
    assets = re.findall(r"""(?:src|href)=["'](?:\./)?/?(assets/[^"']+)["']""", html)
    if not assets:
        raise ValueError("master frontend has no asset references")
    for name in assets:
        rel = pathlib.PurePosixPath(name)
        if ".." in rel.parts or not (master / "web" / name).is_file():
            raise ValueError("master frontend asset missing or unsafe")
except (OSError, ValueError, KeyError, TypeError) as exc:
    print(f"ASR integrity: refusing repair from inconsistent master: {exc}", file=sys.stderr)
    sys.exit(1)
PY_ASR_MASTER_RELEASE
  then
    logger -t allscan-reimagined "ASR integrity: inconsistent authoritative release; refusing frontend repair"
    exit 1
  fi
  logger -t allscan-reimagined "ASR tree is stale; rebuilding /asr from untouched stock AllScan"
  if [ "${ASR_INTEGRITY_WEB_ONLY:-0}" = "1" ]; then
    ASR_INSTALL_LOCK_HELD=1 ASR_REAPPLY_WEB_ONLY=1 \
      bash "${ASR_REAPPLY_COMMAND:-$MASTER_DIR/scripts/asr-reapply.sh}"
  else
    ASR_INSTALL_LOCK_HELD=1 /usr/local/sbin/allscan-reimagined-reapply
  fi
fi

if [ "${ASR_INTEGRITY_WEB_ONLY:-0}" = "1" ]; then
  exit 0
fi

if [ "${ASR_INSTALL_LOCK_HELD:-0}" != "1" ] && [ "${ASR_ROLLBACK_MODE:-0}" != "1" ] \
  && [ -x /usr/local/sbin/allscan-reimagined-bridge-lifecycle ] \
  && compgen -G '/var/lib/allscan-reimagined/bridge-deletion-queue/*.json' >/dev/null; then
  /usr/local/sbin/allscan-reimagined-bridge-lifecycle reconcile \
    || { logger -t allscan-reimagined "Explicitly queued bridge cleanup remains incomplete"; exit 1; }
fi

if [ -x /usr/local/sbin/allscan-reimagined-patch-connected-clients ]; then
  reconnect_patch_status=0
  /usr/local/sbin/allscan-reimagined-patch-connected-clients >/dev/null || reconnect_patch_status=$?
  case "$reconnect_patch_status" in
    0)
      logger -t allscan-reimagined "Repaired connected-clients TGIF reconnect cleanup"
      systemctl try-restart connected-clients-daemon.service >/dev/null 2>&1 || true
      ;;
    3)
      # The companion daemon is absent or its reconnect cleanup is already complete.
      ;;
    *)
      logger -t allscan-reimagined \
        "Connected-clients reconnect repair failed with status $reconnect_patch_status"
      exit "$reconnect_patch_status"
      ;;
  esac
fi

if [ -x /usr/local/sbin/allscan-reimagined-migrate-tgif-environment ]; then
  if /usr/local/sbin/allscan-reimagined-migrate-tgif-environment >/dev/null; then
    logger -t allscan-reimagined "Migrated TGIF daemon credentials to protected environment storage"
    systemctl daemon-reload
    systemctl try-restart connected-clients-daemon.service >/dev/null 2>&1 || true
  else
    migration_status=$?
    [ "$migration_status" -eq 3 ] || exit "$migration_status"
  fi
fi

if [ -x /usr/local/sbin/allscan-reimagined-favorites-permissions ]; then
  ASR_ALLSCAN_DIR="$ASR_WEB_DIR" \
    /usr/local/sbin/allscan-reimagined-favorites-permissions --apply >/dev/null
fi
