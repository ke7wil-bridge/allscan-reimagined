#!/bin/bash
set -Eeuo pipefail

MASTER_DIR="${ASR_MASTER_DIR:-/opt/allscan-reimagined/current}"
CONFIG_DIR="/etc/allscan-reimagined"
DATA_DIR="/var/lib/allscan-reimagined"
ROLLBACK_MODE="${ASR_ROLLBACK_MODE:-0}"
WEB_ONLY="${ASR_REAPPLY_WEB_ONLY:-0}"
BRIDGE_LIFECYCLE_FAILED=0
STARTUP_BRIDGE_SUMMARY_FAILED=0
PROTECTED_CONFIG_HELPER="${ASR_PROTECTED_CONFIG_HELPER:-$MASTER_DIR/scripts/asr-protected-config-metadata.py}"
if [ "${ASR_INSTALL_LOCK_HELD:-0}" != "1" ]; then
  LOCK_PATH="${ASR_LOCK_PATH:-/run/lock/allscan-reimagined-rollback.lock}"
  mkdir -p "$(dirname "$LOCK_PATH")"
  exec 9>"$LOCK_PATH"
  flock -n 9 || { echo "Another ASR installation, reapply, or rollback is running." >&2; exit 1; }
fi

if [ -n "${ASR_WEB_ROOT:-}" ]; then
  WEB_ROOT="$ASR_WEB_ROOT"
elif [ -d /var/www/html/allscan ]; then
  WEB_ROOT="/var/www/html"
elif [ -d /srv/http/allscan ]; then
  WEB_ROOT="/srv/http"
else
  echo "AllScan installation not found." >&2
  exit 1
fi
STOCK_ALLSCAN_DIR="${STOCK_ALLSCAN_DIR:-$WEB_ROOT/allscan}"
ASR_WEB_DIR="${ASR_WEB_DIR:-$WEB_ROOT/asr}"
[ -d "$STOCK_ALLSCAN_DIR" ] || { echo "Stock AllScan installation not found." >&2; exit 1; }

[ -d "$MASTER_DIR/web" ] || { echo "Reimagined master web files are missing." >&2; exit 1; }
[ -f "$MASTER_DIR/server/asr-api.php" ] || { echo "Reimagined API is missing." >&2; exit 1; }
# Use the stable reviewed-projection coordinator during rollback even when
# the selected older release predates its implementation.
isolation_check="${ASR_ISOLATION_HELPER:-$MASTER_DIR/scripts/asr-install-preflight.py}"
check_isolated_api() {
  [ -f "$isolation_check" ] && grep -q -- '--isolated-api-check' "$isolation_check" || return 0
  python3 "$isolation_check" --isolated-api-check "$1"
}
reconcile_isolated_api() {
  [ "$ASR_WEB_DIR" = /var/www/html/asr ] || return 0
  [ -f "$isolation_check" ] && grep -q -- '--isolated-api-reconcile' "$isolation_check" || return 0
  python3 "$isolation_check" --isolated-api-reconcile
}
check_isolated_api "$MASTER_DIR/server/asr-api.php" || exit 1

if [ -f "$MASTER_DIR/frontend-manifest.json" ] || [ -f "$MASTER_DIR/scripts/asr-frontend-lock.py" ]; then
  python3 "$MASTER_DIR/scripts/asr-frontend-lock.py" verify "$MASTER_DIR/frontend-manifest.json" "$MASTER_DIR/web"
fi
# Restore the privileged updater from the pinned authoritative release if absent.
# Web-only reapply cannot install host executables.
if [ "$WEB_ONLY" != "1" ] && [ ! -x /usr/local/sbin/allscan-reimagined-updater ]; then
  [ -f "$MASTER_DIR/scripts/asr-updater.py" ] || { echo "Updater source is missing." >&2; exit 1; }
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-updater.py" /usr/local/sbin/allscan-reimagined-updater
fi

WEB_GROUP="www-data"
getent group "$WEB_GROUP" >/dev/null 2>&1 || WEB_GROUP="apache"
getent group "$WEB_GROUP" >/dev/null 2>&1 || WEB_GROUP="http"
if ! getent group "$WEB_GROUP" >/dev/null 2>&1; then
  [ "$WEB_ONLY" = "1" ] || { echo "Web-server group not found." >&2; exit 1; }
  WEB_GROUP="$(id -gn)"
fi

repair_protected_config_metadata() {
  [ "$WEB_ONLY" = "1" ] && return 0
  # The authenticated Settings page replaces these files atomically as the
  # web-server user. Restore the root ownership required by the privileged
  # bridge helpers before any validation or bridge processing is attempted.
  [ -f "$PROTECTED_CONFIG_HELPER" ] || {
    echo "Protected-config metadata helper is missing." >&2
    return 1
  }
  python3 "$PROTECTED_CONFIG_HELPER" \
    --web-group "$WEB_GROUP"
}

repair_protected_config_metadata

# Persist Global Ban state independently of bridge runtimes.
if [ "$WEB_ONLY" != "1" ] && [ ! -e /.dockerenv ]; then
  GLOBAL_BAN_DIR="$DATA_DIR/admin"
  install -d -o root -g root -m 755 "$GLOBAL_BAN_DIR"
  for state_file in global-bans.list asr-timed-bans.json asr-admin-audit.jsonl asr-asl-bans.json; do
    [ -f "$DATA_DIR/global-ban/$state_file" ] && [ ! -e "$GLOBAL_BAN_DIR/$state_file" ] && cp -p "$DATA_DIR/global-ban/$state_file" "$GLOBAL_BAN_DIR/$state_file"
  done
  [ -e "$GLOBAL_BAN_DIR/global-bans.list" ] || printf '%s\n' '# Managed by AllScan Reimagined Global Ban' > "$GLOBAL_BAN_DIR/global-bans.list"
  [ -e "$GLOBAL_BAN_DIR/asr-timed-bans.json" ] || printf '%s\n' '{}' > "$GLOBAL_BAN_DIR/asr-timed-bans.json"
  [ -e "$GLOBAL_BAN_DIR/asr-admin-audit.jsonl" ] || : > "$GLOBAL_BAN_DIR/asr-admin-audit.jsonl"
  chown root:root "$GLOBAL_BAN_DIR/global-bans.list" "$GLOBAL_BAN_DIR/asr-timed-bans.json" "$GLOBAL_BAN_DIR/asr-admin-audit.jsonl"
  chmod 644 "$GLOBAL_BAN_DIR/global-bans.list" "$GLOBAL_BAN_DIR/asr-timed-bans.json"
  chmod 640 "$GLOBAL_BAN_DIR/asr-admin-audit.jsonl"
  rm -f /etc/tmpfiles.d/allscan-reimagined-global-ban.conf
  # Remove only ASR-created legacy aliases, not real directories or saved bans.
  if [ -L "$GLOBAL_BAN_DIR/urfd.blacklist" ] && [ "$(readlink "$GLOBAL_BAN_DIR/urfd.blacklist")" = global-bans.list ]; then
    rm -f "$GLOBAL_BAN_DIR/urfd.blacklist"
  fi
  if [ -L /run/urf-wil-config ] && [ "$(readlink -f /run/urf-wil-config)" = "$GLOBAL_BAN_DIR" ]; then
    rm -f /run/urf-wil-config
  fi
fi

# Several runtime files live in web-group writable directories. Change their
# ownership and mode only through a descriptor opened without following
# symlinks, and only for a singly linked regular file.
secure_regular_file_metadata() {
  python3 - "$@" <<'PY'
import grp, os, pwd, stat, sys
owner, mode, path = sys.argv[1:4]
user, _, group = owner.partition(":")
try:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
except OSError as error:
    sys.exit(f"Refusing unsafe file: {path}: {error.strerror}")
try:
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        sys.exit(f"Refusing unsafe file: {path}")
    os.fchown(descriptor, pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid)
    os.fchmod(descriptor, int(mode, 8))
finally:
    os.close(descriptor)
PY
}

is_stock_status_artifact() {
  local relative="${1#./}"
  case "$relative" in
    */*) return 1 ;;
  esac
  case "$relative" in
    bridge-live.json|bridge-live.json.tmp|connected-clients.json|asr-connected-clients.json|\
    zello-status-data.json|zello-stream-debug.json|zello-talkers.json|\
    public-status.json|.public-status-talkers.json|.public-status.*.json|\
    .connected-clients.*.json|.*-public-status-push.json|\
    .*-public-status-talker-live.json|.*-public-status-live-push.json|\
    .*-public-status-live-push.json.tmp)
      return 0
      ;;
  esac
  return 1
}

is_stock_digest_excluded() {
  is_stock_status_artifact "$1" && return 0
  case "$1" in
    ./astdb.txt|./favorites.ini|./favorites.ini.bak) return 0 ;;
  esac
  return 1
}

tree_digest() {
  local target="$1"
  (
    cd "$target"
    # Live status and user-data files can legitimately change while /asr is
    # being staged. They are not stock application code, so exclude only the
    # bounded root-level runtime contracts from the stock-code guard.
    while IFS= read -r -d '' file; do
      is_stock_digest_excluded "$file" && continue
      sha256sum -- "$file"
    done < <(find . -type f -print0 | LC_ALL=C sort -z)
    find . -type l -print0 | LC_ALL=C sort -z | \
      while IFS= read -r -d '' link; do printf '%s  %s\n' "$(readlink "$link")" "$link"; done
  ) | sha256sum | awk '{print $1}'
}

copy_stable_stock_tree() {
  local destination="$1" source relative
  while IFS= read -r -d '' source; do
    relative=".${source#"$STOCK_ALLSCAN_DIR"}"
    if is_stock_status_artifact "$relative"; then
      if [ -L "$source" ]; then
        echo "Refusing stock runtime path symlink: $relative" >&2
        return 1
      fi
      # Atomic writers can remove or replace these regular files between the
      # directory scan and this check. Never open or copy them into /asr.
      if [ -f "$source" ] || [ ! -e "$source" ]; then
        continue
      fi
      echo "Refusing non-regular stock runtime path: $relative" >&2
      return 1
    fi
    cp -a -- "$source" "$destination/"
  done < <(find "$STOCK_ALLSCAN_DIR" -mindepth 1 -maxdepth 1 -print0)
}

revoke_private_login_transition() {
  local db="${ASR_PRIVATE_LOGIN_ACCOUNT_DB:-/etc/allscan/allscan.db}"
  [ -f "$db" ] || return 0
  python3 - "$db" <<'PY'
import sqlite3
import sys

with sqlite3.connect(sys.argv[1], timeout=3) as db:
    columns = {row[1] for row in db.execute("PRAGMA table_info(user)")}
    if "auth_revision" in columns:
        db.execute("UPDATE user SET auth_revision=auth_revision+1")
PY
}

stage_asr_web() {
  local stage previous="" stock_before stock_after backend_version compat_dir relative
  local private_login_transition=0
  stage=$(mktemp -d "$WEB_ROOT/.asr-reapply.XXXXXX")
  trap 'rm -rf -- "$stage"' RETURN
  stock_before=$(tree_digest "$STOCK_ALLSCAN_DIR")

  copy_stable_stock_tree "$stage" || return 1
  python3 "$MASTER_DIR/scripts/asr-patch-html-nullability.py" "$stage/include/Html.php" || return 1
  if [ -d "$ASR_WEB_DIR" ]; then
    for relative in \
      connected-clients.json asr-connected-clients.json \
      zello-status-data.json favorites.ini; do
      [ -f "$ASR_WEB_DIR/$relative" ] || continue
      if [ "$relative" = "favorites.ini" ]; then
        # Stock and ASR normally share the canonical /etc/allscan file through
        # symlinks. Copying one symlink over the other dereferences both to the
        # same inode and fails with "same file" on a repeated reapply.
        if [ -L "$ASR_WEB_DIR/$relative" ] \
          || { [ -e "$stage/$relative" ] \
            && [ "$ASR_WEB_DIR/$relative" -ef "$stage/$relative" ]; }; then
          continue
        fi
        rm -f -- "$stage/$relative"
      fi
      cp -p "$ASR_WEB_DIR/$relative" "$stage/$relative"
    done
    for relative in img asr-user-content; do
      if [ -d "$ASR_WEB_DIR/$relative" ]; then
        rm -rf -- "$stage/$relative"
        cp -a "$ASR_WEB_DIR/$relative" "$stage/$relative"
      fi
    done
  fi

  cp -a "$MASTER_DIR/web/." "$stage/"
  if [ -f "$MASTER_DIR/frontend-manifest.json" ]; then
    python3 "$MASTER_DIR/scripts/asr-frontend-lock.py" verify "$MASTER_DIR/frontend-manifest.json" "$stage" || return 1
  fi
  install -m 644 "$MASTER_DIR/server/asr-api.php" "$stage/asr-api.php"

  # bridge-live.json is live stock AllScan state. ASR must always read the
  # same canonical file rather than preserving a stale independent copy.
  rm -f -- "$stage/bridge-live.json"
  ln -s "$STOCK_ALLSCAN_DIR/bridge-live.json" "$stage/bridge-live.json"
  # ASRPlus pages live outside /asr behind this one exact link. Without it every
  # rebuild, including an automatic repair, would turn them into 404s.
  if [ -L "$ASR_WEB_DIR/asrplus" ] && [ ! -e "$stage/asrplus" ] \
    && [ "$(readlink "$ASR_WEB_DIR/asrplus")" = "$WEB_ROOT/asrplus" ]; then
    ln -s "$WEB_ROOT/asrplus" "$stage/asrplus"
  fi
  backend_version=$(sed -n 's/^\$AllScanVersion = "\([^"]*\)";.*/\1/p' \
    "$STOCK_ALLSCAN_DIR/include/common.php" | head -1)
  compat_dir="$MASTER_DIR/compat/allscan-${backend_version:-unknown}"
  if [ -d "$compat_dir" ]; then
    echo "Applying verified Reimagined compatibility layer for AllScan $backend_version..."
    while IFS= read -r -d '' source; do
      relative=${source#"$compat_dir/"}
      install -d -m 755 "$(dirname "$stage/$relative")"
      compat_mode=644
      [ "$relative" = "_tools/runSchedule.php" ] && compat_mode=755
      install -m "$compat_mode" "$source" "$stage/$relative"
    done < <(find "$compat_dir" -type f -print0)
    if [ -f "$ASR_WEB_DIR/include/UserModel.php" ] \
      && ! grep -q 'function asrPrivateLoginEnabled' "$ASR_WEB_DIR/include/UserModel.php" \
      && grep -q 'function asrPrivateLoginEnabled' "$compat_dir/include/UserModel.php"; then
      private_login_transition=1
    fi
  else
    echo "No exact ASR compatibility layer exists for AllScan ${backend_version:-unknown}; keeping the current /asr tree." >&2
    return 1
  fi
  if [ -d "$DATA_DIR" ]; then
    for logo in "$DATA_DIR"/header-logo.*; do
      [ -f "$logo" ] || continue
      install -m 644 "$logo" "$stage/asr-custom-logo.${logo##*.}"
    done
  fi

  stock_after=$(tree_digest "$STOCK_ALLSCAN_DIR")
  [ "$stock_before" = "$stock_after" ] || {
    echo "Stock AllScan changed while staging /asr; refusing to continue." >&2
    return 1
  }
  check_isolated_api "$stage/asr-api.php" || return 1
  if [ -e "$ASR_WEB_DIR" ]; then
    previous="$WEB_ROOT/.asr-previous.$$"
    mv "$ASR_WEB_DIR" "$previous"
  fi
  if ! mv "$stage" "$ASR_WEB_DIR"; then
    [ -n "$previous" ] && mv "$previous" "$ASR_WEB_DIR"
    return 1
  fi
  stage=""
  if ! reconcile_isolated_api; then
    rm -rf -- "$ASR_WEB_DIR"
    if [ -n "$previous" ]; then
      mv "$previous" "$ASR_WEB_DIR"
      reconcile_isolated_api || echo "ASRPlus projection recovery requires administrator attention." >&2
    fi
    return 1
  fi
  if [ "$private_login_transition" -eq 1 ] && ! revoke_private_login_transition; then
    rm -rf -- "$ASR_WEB_DIR"
    if [ -n "$previous" ]; then
      mv "$previous" "$ASR_WEB_DIR"
      reconcile_isolated_api || echo "ASRPlus projection recovery requires administrator attention." >&2
    fi
    echo "Could not revoke private sessions while activating private-login support." >&2
    return 1
  fi
  [ -n "$previous" ] && rm -rf -- "$previous"
  trap - RETURN
}

echo "Staging AllScan Reimagined beside untouched stock AllScan..."
stage_asr_web
ALLSCAN_DIR="$ASR_WEB_DIR"

collector_fingerprint() {
  {
    find "$ASR_WEB_DIR/astapi" "$ASR_WEB_DIR/include" -type f -name '*.php' -print0 \
      | LC_ALL=C sort -z | xargs -0 -r sha256sum
    for collector_config in /etc/asterisk/manager.conf /etc/asterisk/rpt.conf; do
      [ -f "$collector_config" ] && sha256sum "$collector_config"
    done
    # Only AMI/node settings affect the long-running collector. Hashing the
    # entire database would restart it after unrelated user/account changes.
    if [ -r /etc/allscan/allscan.db ]; then
      php -r '$db=new SQLite3("/etc/allscan/allscan.db", SQLITE3_OPEN_READONLY); $q=$db->query("SELECT cfg_id,val FROM cfg WHERE cfg_id BETWEEN 7 AND 11 ORDER BY cfg_id"); while($r=$q->fetchArray(SQLITE3_NUM)) echo $r[0],"=",$r[1],"\n";'
    fi
    sha256sum /etc/systemd/system/allscan-reimagined-astapi.service
  } | sha256sum | cut -d ' ' -f 1
}

reconcile_collector_service() {
  local collector_stamp=/run/allscan-reimagined/astapi-service.sha256
  local collector_hash collector_previous='' collector_tmp
  [ -f /etc/systemd/system/allscan-reimagined-astapi.service ] || return 0
  collector_hash=$(collector_fingerprint)
  # The shared runtime directory is writable by the web group. Trust only a
  # root-owned regular stamp, and replace it atomically with a root-only file.
  if [ ! -L "$collector_stamp" ] && [ -f "$collector_stamp" ] \
    && [ "$(stat -c '%u:%a' "$collector_stamp" 2>/dev/null || true)" = '0:600' ]; then
    collector_previous=$(cat "$collector_stamp" 2>/dev/null || true)
  fi
  if ! systemctl is-active --quiet allscan-reimagined-astapi.service \
    || [ "$collector_previous" != "$collector_hash" ]; then
    systemctl restart allscan-reimagined-astapi.service
    collector_tmp=$(mktemp /run/allscan-reimagined/.astapi-service.sha256.XXXXXX)
    printf '%s\n' "$collector_hash" > "$collector_tmp"
    chown root:root "$collector_tmp"
    chmod 600 "$collector_tmp"
    mv -Tf "$collector_tmp" "$collector_stamp"
  fi
}

# A web-only integrity repair can replace collector PHP underneath an already
# running service. Reconcile it, but never create host services in that mode.
if [ "$WEB_ONLY" = "1" ]; then
  if [ ! -e /.dockerenv ] && [ -f /etc/systemd/system/allscan-reimagined-astapi.service ]; then
    reconcile_collector_service
  fi
  exit 0
fi


install -o root -g root -m 755 "$MASTER_DIR/bin/allscan_wt_clients.sh" /usr/local/bin/allscan_wt_clients.sh
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-asterisk-read.sh" /usr/local/sbin/allscan-reimagined-asterisk-read
# Rollback runs this newer reapply against an older release tree that predates
# the reboot helper (rc.1.1 -> rc.1); install only what that tree ships.
if [ -f "$MASTER_DIR/scripts/asr-reboot-helper.sh" ]; then
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-reboot-helper.sh" /usr/local/sbin/allscan-reimagined-reboot
else
  # Do not leave the older release with the newer release's helper.
  rm -f /usr/local/sbin/allscan-reimagined-reboot
fi
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-friendly-names.php" /usr/local/sbin/allscan-reimagined-friendly-names
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-bridge-clients.php" /usr/local/sbin/allscan-reimagined-bridge-clients
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-manager-perms.sh" /usr/local/sbin/allscan-reimagined-manager-perms
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-favorites-permissions.sh" /usr/local/sbin/allscan-reimagined-favorites-permissions
[ -f "$MASTER_DIR/scripts/asr-favorites-update.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-favorites-update.py" /usr/local/sbin/allscan-reimagined-favorites-update
[ -f "$MASTER_DIR/scripts/asr-favorites-manager.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-favorites-manager.py" /usr/local/sbin/allscan-reimagined-favorites-manager
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-patch-connected-clients.py" /usr/local/sbin/allscan-reimagined-patch-connected-clients
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-migrate-tgif-environment.py" /usr/local/sbin/allscan-reimagined-migrate-tgif-environment
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-tgif-user-session.py" /usr/local/sbin/allscan-reimagined-tgif-user-session
# Record the DMR network profile on DMR bridges made before #123. Config
# fields only; existing TGIF runtimes are not touched. Exit 3 = current.
if [[ -f "$MASTER_DIR/scripts/asr-dmr-network-migrate.py" ]] && [[ -f "$CONFIG_DIR/config.json" ]]; then
  dmr_network_status=0
  python3 "$MASTER_DIR/scripts/asr-dmr-network-migrate.py" --config "$CONFIG_DIR/config.json" || dmr_network_status=$?
  [[ "$dmr_network_status" -eq 0 ]] || [[ "$dmr_network_status" -eq 3 ]] || echo "WARNING: DMR network profile migration failed; DMR bridges keep working as TGIF" >&2
fi
# #610: keep connect/disconnect voice announcements as set in ASR Admin
# (bridge nodes off by default; main node untouched unless chosen). Exit 3 = current.
if [[ -f "$MASTER_DIR/scripts/asr-connect-announcements.py" && -f "$CONFIG_DIR/config.json" && -f /etc/asterisk/rpt.conf ]]; then
  announcements_status=0
  python3 "$MASTER_DIR/scripts/asr-connect-announcements.py" >/dev/null || announcements_status=$?
  [[ "$announcements_status" -eq 0 || "$announcements_status" -eq 3 ]] || echo "WARNING: connect announcement setting could not be applied; rpt.conf left unchanged" >&2
fi
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-apache-listeners.py" /usr/local/sbin/allscan-reimagined-apache-listeners
[ -f "$MASTER_DIR/scripts/asr-standard-bridge-repair.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-standard-bridge-repair.py" /usr/local/sbin/allscan-reimagined-standard-bridge-repair
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-global-ban.py" /usr/local/sbin/allscan-reimagined-global-ban
rm -f /usr/local/sbin/allscan-reimagined-urf-admin
# Native UDP reflector administration proxy (YSF/P25/NXDN/M17 public-port
# Kick/Ban). Instances run only where /etc/allscan-reimagined/native-udp-admin
# holds their environment; reinstalling updates running instances in place.
if [ -f "$MASTER_DIR/scripts/asr-native-udp-admin.py" ] && [ ! -e /.dockerenv ]; then
  # Restart running proxies only when the proxy or its unit actually changed.
  # A restart briefly relinks every YSF/P25/NXDN/M17 client and drops active
  # Kick holds, and full reapplies run whenever the web tree is repaired (#134).
  native_admin_changed=0
  cmp -s "$MASTER_DIR/scripts/asr-native-udp-admin.py" /usr/local/sbin/allscan-reimagined-native-udp-admin || native_admin_changed=1
  cmp -s "$MASTER_DIR/ops/native-udp-admin/allscan-reimagined-native-admin@.service" \
    /etc/systemd/system/allscan-reimagined-native-admin@.service || native_admin_changed=1
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-native-udp-admin.py" /usr/local/sbin/allscan-reimagined-native-udp-admin
  install -o root -g root -m 644 "$MASTER_DIR/ops/native-udp-admin/allscan-reimagined-native-admin@.service" \
    /etc/systemd/system/allscan-reimagined-native-admin@.service
  if [ "$native_admin_changed" -eq 1 ]; then
    systemctl daemon-reload
    for unit in $(systemctl list-units --plain --no-legend --state=active 'allscan-reimagined-native-admin@*.service' | awk '{print $1}'); do
      systemctl try-restart "$unit" || true
    done
  fi
fi
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-asl-ban.py" /usr/local/sbin/allscan-reimagined-asl-ban
# #160: EchoLink setup from the admin UI. Requests (including the EchoLink
# password) arrive on stdin; argv carries only the verb and actor.
echolink_setup_supported=0
if [ -f "$MASTER_DIR/scripts/asr-echolink-setup.py" ]; then
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-echolink-setup.py" /usr/local/sbin/allscan-reimagined-echolink-setup
  echolink_setup_supported=1
elif { [ "$ROLLBACK_MODE" = "1" ] || [[ "$(readlink -f -- "$MASTER_DIR")" == */releases/*.rollback-* ]]; } &&
     ! grep -Fq 'ASR_ECHOLINK_SETUP_HELPER' "$MASTER_DIR/server/asr-api.php"; then
  # Stable reapply may restore a release predating #160, both during the
  # rollback and on later runs while that rollback stays current. Retire only the
  # managed helper, not the user's EchoLink configuration or backups.
  rm -f -- /usr/local/sbin/allscan-reimagined-echolink-setup
else
  echo "EchoLink setup helper is missing from the selected release." >&2
  exit 1
fi
[ -f "$MASTER_DIR/scripts/asr-zello-session-patch.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-zello-session-patch.py" /usr/local/sbin/allscan-reimagined-zello-session-patch
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-standalone-admin.py" /usr/local/sbin/allscan-reimagined-standalone-admin
[ -f "$MASTER_DIR/scripts/asr-systemd-timers.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-systemd-timers.py" /usr/local/sbin/allscan-reimagined-systemd-timers
[ -f "$MASTER_DIR/scripts/asr-timer-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-timer-control.py" /usr/local/sbin/allscan-reimagined-timer-control
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-patch-allscan-index.py" /usr/local/sbin/allscan-reimagined-patch-allscan-index
[ -f "$MASTER_DIR/scripts/asr-bridge-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-bridge-control.py" /usr/local/sbin/allscan-reimagined-bridge-control
[ -f "$MASTER_DIR/scripts/asr-managed-dmr-net-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-managed-dmr-net-control.py" /usr/local/sbin/allscan-reimagined-managed-dmr-net-control
[ -f "$MASTER_DIR/scripts/asr_bridge_status.py" ] && \
  install -o root -g root -m 644 "$MASTER_DIR/scripts/asr_bridge_status.py" /usr/local/sbin/asr_bridge_status.py
[ -f "$MASTER_DIR/scripts/asr_bridge_status.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr_bridge_status.py" /usr/local/sbin/allscan-reimagined-standard-bridge-status
install -d -o root -g root -m 755 /run/allscan-reimagined-bridge-control
[ -f "$MASTER_DIR/scripts/asr-ysf-bridge-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-ysf-bridge-control.py" /usr/local/sbin/allscan-reimagined-ysf-bridge-control
[ -f "$MASTER_DIR/scripts/asr-p25-bridge-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-p25-bridge-control.py" /usr/local/sbin/allscan-reimagined-p25-bridge-control
[ -f "$MASTER_DIR/scripts/asr-nxdn-bridge-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-nxdn-bridge-control.py" /usr/local/sbin/allscan-reimagined-nxdn-bridge-control
[ -f "$MASTER_DIR/scripts/asr-m17-bridge-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-m17-bridge-control.py" /usr/local/sbin/allscan-reimagined-m17-bridge-control
[ -f "$MASTER_DIR/scripts/asr-m17-usrp-connector.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-m17-usrp-connector.py" /usr/local/sbin/allscan-reimagined-m17-usrp-connector
[ -f "$MASTER_DIR/scripts/asr-bridge-audio-telemetry.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-bridge-audio-telemetry.py" /usr/local/sbin/allscan-reimagined-bridge-audio-telemetry
install -d -o root -g root -m 755 /usr/local/libexec/allscan-reimagined
if ! getent passwd asr-bridge >/dev/null 2>&1; then
  if getent group asr-bridge >/dev/null 2>&1; then
    useradd --system --gid asr-bridge --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin asr-bridge
  else
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin asr-bridge
  fi
fi
for setup_script in asr-bridge-endpoint-collisions.py asr-bridge-setup-core.py asr-bridge-setup-m17.py asr-bridge-setup-helper.py asr-provisioning-backend.py asr-bridge-runtime-sources.py asr-bridge-lifecycle.py asr-bridge-renumber.py asr-bridge-setup-digital.py asr-bridge-setup-digital-render.py asr-bridge-setup-digital-install.py asr-ambe-usb-server.py asr-bridge-setup-dmr.py asr-bridge-setup-dmr-render.py asr-bridge-setup-dmr-install.py asr-dmr-standalone-admin-adapter.py asr-dmr-net-networks.py asr-bridge-setup-zello.py asr-bridge-setup-zello-install.py asr-bridge-setup-zello-isolated.py asr-bridge-setup-beacon.py asr-bridge-setup-beacon-install.py asr-native-install-journal.py asr-net-bridge-mode-control.py asr-ysf-bridge-control.py asr-beacon-control.py asr-beacon-global-ban.py asr-bridge-kick-filter.py asr-bridge-kick-filter-setup.py; do
  [ -f "$MASTER_DIR/scripts/$setup_script" ] && \
    install -o root -g root -m 755 "$MASTER_DIR/scripts/$setup_script" "/usr/local/libexec/allscan-reimagined/$setup_script"
done
# Native backup-driven Net YSF provisioning imports the validated catalog
# renderer and its status helper before any runtime mutation.
install -o root -g root -m 644 "$MASTER_DIR/scripts/asr_bridge_status.py" /usr/local/libexec/allscan-reimagined/asr_bridge_status.py
# Bridge-path Kick/Ban adapter shared by the YSF/P25/NXDN filter and M17 (#708).
# Rollback runs this newer reapply against an older release tree that predates
# the file (#708 boundary, e.g. rc.1 -> 8.9.6); install only what it ships.
if [ -f "$MASTER_DIR/scripts/asr_kick_admin.py" ]; then
  install -o root -g root -m 644 "$MASTER_DIR/scripts/asr_kick_admin.py" /usr/local/libexec/allscan-reimagined/asr_kick_admin.py
fi
# Zello setup imports its session patch from the helper's own directory (#372).
# Keep the existing sbin entry point and install the matching sibling too.
install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-zello-session-patch.py" \
  /usr/local/libexec/allscan-reimagined/asr-zello-session-patch.py
# Stage ASR-owned candidate service files only. Do not provision accounts,
# install/enable a unit, touch firewall rules or fetch an external image.
install -d -o root -g root -m 755 /usr/local/libexec/allscan-reimagined/zello-isolated
for zello_script in asr-zello-service-manager.py asr-zello-service-peer.py asr-zello-channel-proxy.py asr-zello-channel-adapter.py asr-zello-dashboard-stage.py asr-zello-namespace-transport.py asr-zello-usrp-adapter.py asr-zello-runtime-supervisor.py asr-zello-docker-pair.py asr-zello-pair-lifecycle.py asr-zello-egress.py; do
  # Rollback runs this newer reapply against an older release tree that may
  # predate these files (#341: 8.8.2 -> 8.7.2). Stage only what it ships.
  [ -f "$MASTER_DIR/scripts/$zello_script" ] || continue
  install -o root -g root -m 755 "$MASTER_DIR/scripts/$zello_script" "/usr/local/libexec/allscan-reimagined/zello-isolated/$zello_script"
done
if [ -f "$MASTER_DIR/scripts/systemd/allscan-reimagined-zello-isolated.service" ]; then
  install -o root -g root -m 644 "$MASTER_DIR/scripts/systemd/allscan-reimagined-zello-isolated.service" /usr/local/libexec/allscan-reimagined/zello-isolated/allscan-reimagined-zello-isolated.service
fi
# Running DMR admin adapters keep the code they started with, so an upgrade
# that changes the adapter must refresh every installed copy and restart the
# services using it; otherwise the dashboard keeps reading the old capability
# manifest (Beta 8.5.1: DMR Kick missing after upgrade).
DMR_ADAPTER_SRC="$MASTER_DIR/scripts/asr-dmr-standalone-admin-adapter.py"
if [ -f "$DMR_ADAPTER_SRC" ]; then
  dmr_adapter_changed=0
  for adapter_copy in /opt/allscan-reimagined-bridges/*/admin/asr-dmr-standalone-admin-adapter.py; do
    [ -f "$adapter_copy" ] || continue
    if ! cmp -s "$DMR_ADAPTER_SRC" "$adapter_copy"; then
      install -m 750 -o "$(stat -c %u "$adapter_copy")" -g "$(stat -c %g "$adapter_copy")" "$DMR_ADAPTER_SRC" "$adapter_copy"
      dmr_adapter_changed=1
    fi
  done
  adapter_sum=$(sha256sum "$DMR_ADAPTER_SRC" | cut -d' ' -f1)
  for unit in $(systemctl list-units --plain --no-legend --state=active --type=service | awk '{print $1}'); do
    exec_line=$(systemctl show -p ExecStart --value "$unit" 2>/dev/null)
    case "$exec_line" in *asr-dmr-standalone-admin-adapter.py*) ;; *) continue ;; esac
    started=$(systemctl show -p ExecMainStartTimestampMonotonic --value "$unit" 2>/dev/null)
    marker="/run/allscan-reimagined/dmr-adapter-$unit.sha256"
    if [ "$dmr_adapter_changed" = "1" ] || [ "$(cat "$marker" 2>/dev/null)" != "$adapter_sum:$started" ]; then
      systemctl try-restart "$unit" >/dev/null 2>&1 || true
      install -d -m 755 /run/allscan-reimagined
      # The runtime directory is web-group writable; never write through a
      # planted link. Replace the marker atomically with a root-only file.
      marker_tmp=$(mktemp /run/allscan-reimagined/.dmr-adapter.XXXXXX)
      printf '%s:%s\n' "$adapter_sum" "$(systemctl show -p ExecMainStartTimestampMonotonic --value "$unit" 2>/dev/null)" > "$marker_tmp"
      mv -Tf "$marker_tmp" "$marker"
    fi
  done
fi
if [ -f "$MASTER_DIR/runtime/dmr/asr-tgif-dmr-proxy.py" ]; then
  install -o root -g root -m 755 "$MASTER_DIR/runtime/dmr/asr-tgif-dmr-proxy.py" \
    /usr/local/libexec/allscan-reimagined/asr-tgif-dmr-proxy.py
  # The DMR installer copies the proxy into each bridge, so refresh existing
  # copies or an update never reaches them (Beta 8.9.6: Net Bridge Disconnect
  # unconfirmed by a proxy that predated 8.9.1). Restart only running bridges.
  for proxy_copy in /opt/allscan-reimagined-bridges/*/mmdvm/asr-tgif-dmr-proxy.py; do
    [[ -f "$proxy_copy" ]] && [[ ! -L "$proxy_copy" ]] || continue
    cmp -s "$MASTER_DIR/runtime/dmr/asr-tgif-dmr-proxy.py" "$proxy_copy" && continue
    install -m "$(stat -c %a "$proxy_copy")" -o "$(stat -c %u "$proxy_copy")" -g "$(stat -c %g "$proxy_copy")" \
      "$MASTER_DIR/runtime/dmr/asr-tgif-dmr-proxy.py" "$proxy_copy"
    proxy_bridge=$(basename "$(dirname "$(dirname "$proxy_copy")")")
    systemctl try-restart "asr-dmr-mmdvm-$proxy_bridge.service" >/dev/null 2>&1 || true
  done
fi
# The direct DMR installer stages the standalone TGIF relay from beside itself.
if [ -f "$MASTER_DIR/scripts/bridge-relays/asr-tgif-standalone-relay.py" ]; then
  install -d -o root -g root -m 755 /usr/local/libexec/allscan-reimagined/bridge-relays
  install -o root -g root -m 755 "$MASTER_DIR/scripts/bridge-relays/asr-tgif-standalone-relay.py" \
    /usr/local/libexec/allscan-reimagined/bridge-relays/asr-tgif-standalone-relay.py
fi
# Kick/Ban for YSF, P25 and NXDN bridges (#708): idempotent; a bridge moved
# onto the filter for the first time has its gateway restarted once.
if [[ ! -e /.dockerenv && -f /usr/local/libexec/allscan-reimagined/asr-bridge-kick-filter-setup.py ]]; then
  python3 -I /usr/local/libexec/allscan-reimagined/asr-bridge-kick-filter-setup.py enable-all || true
fi
# Remove obsolete ASR-shipped program copies; leave user data untouched.
rm -rf /usr/local/share/allscan-reimagined/runtime/urf
rm -f /usr/local/libexec/allscan-reimagined/asr-bridge-setup-urf.py \
  /usr/local/libexec/allscan-reimagined/asr-bridge-setup-urf-install.py \
  /usr/local/libexec/allscan-reimagined/asr-bridge-urf-native-runtime.py \
  /usr/local/libexec/allscan-reimagined/asr-tgif-urf-dmr-bridge.py
# #376: Zello runtime sources are administrator-supplied, not ASR payload.
# Never copy, replace or remove them during reapply/upgrade/rollback.
[ -f "$MASTER_DIR/scripts/asr-fixed-bridge-recovery.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-fixed-bridge-recovery.py" /usr/local/sbin/allscan-reimagined-fixed-bridge-recovery
[ -f "$MASTER_DIR/scripts/asr-bridge-lifecycle.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-bridge-lifecycle.py" /usr/local/sbin/allscan-reimagined-bridge-lifecycle
[ -f "$MASTER_DIR/scripts/asr-net-bridge-mode-control.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-net-bridge-mode-control.py" /usr/local/sbin/allscan-reimagined-net-bridge-mode-control
[ -f "$MASTER_DIR/scripts/asr-startup-bridge-summary.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-startup-bridge-summary.py" /usr/local/sbin/allscan-reimagined-startup-bridge-summary
# These native status collectors run as root even though the restricted
# asr-bridge account also exists for provisioned bridge processes. Keep their
# web-readable runtime directories aligned with the unit User/Group instead of
# inferring ownership from the mere existence of that separate account.
install -d -o root -g "$WEB_GROUP" -m 2750 /run/allscan-reimagined-ysf-bridge-control
install -d -o root -g "$WEB_GROUP" -m 2750 /run/allscan-reimagined-p25-bridge-control
install -d -o root -g "$WEB_GROUP" -m 2750 /run/allscan-reimagined-nxdn-bridge-control
install -d -o root -g root -m 755 /run/allscan-reimagined-standard-bridge-status
install -d -o root -g root -m 755 /run/allscan-reimagined-bridge-audio
install -d -o root -g root -m 755 /var/lib/allscan-reimagined/ysf-hosts
# Keep completed TX history across host or container reboot.
HISTORY_DIR=/var/lib/allscan-reimagined/talker-history
if [ -L "$HISTORY_DIR" ] || [ -L /var/lib/allscan-reimagined ]; then
  echo "Unsafe ASR talker history directory" >&2; exit 1
fi
install -d -o root -g "$WEB_GROUP" -m 2770 "$HISTORY_DIR"

install -d -o root -g root -m 750 /var/log/allscan-reimagined
install -d -o root -g root -m 700 /var/lib/allscan-reimagined/bridge-ownership
install -d -o root -g root -m 700 /var/lib/allscan-reimagined/bridge-tombstones
install -d -o root -g root -m 700 /var/lib/allscan-reimagined/bridge-deletion-queue
install -d -o root -g root -m 700 /var/lib/allscan-reimagined/bridge-creation-intents
[ -f "$MASTER_DIR/scripts/asr-release-check.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-release-check.py" /usr/local/sbin/allscan-reimagined-release-check
[ -f "$MASTER_DIR/scripts/asr-rollback.py" ] && \
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-rollback.py" /usr/local/sbin/allscan-reimagined-rollback
mkdir -p "$CONFIG_DIR"
chown "root:$WEB_GROUP" "$CONFIG_DIR"
chmod 775 "$CONFIG_DIR"
repair_protected_config_metadata
MQTT_SECRETS_FILE="$CONFIG_DIR/bridge-mqtt-secrets.json"
if [ -e "$MQTT_SECRETS_FILE" ] || [ -L "$MQTT_SECRETS_FILE" ]; then
  [ -f "$MQTT_SECRETS_FILE" ] \
    && [ ! -L "$MQTT_SECRETS_FILE" ] \
    && [ "$(stat -c '%u:%g:%a:%h' "$MQTT_SECRETS_FILE")" = "0:0:600:1" ] || {
      echo "Root-only bridge MQTT credential file is unsafe." >&2
      exit 1
    }
fi
cat > /etc/tmpfiles.d/allscan-reimagined.conf <<EOF
d /run/allscan-reimagined 1775 root $WEB_GROUP -
d /run/lock/allscan-reimagined-fixed-bridge 0755 root root -
f /run/lock/allscan-reimagined-fixed-bridge/recovery.lock 0644 root root -
d /run/allscan-reimagined/release-check 0750 root $WEB_GROUP -
d /run/allscan-reimagined/rollback-jobs 0700 root root -
d /run/allscan-reimagined-standard-bridge-status 0755 root root -
d /run/allscan-reimagined-bridge-audio 0755 root root -
d /run/allscan-reimagined-bridge-control 0755 root root -
d /run/allscan-reimagined-m17 0755 root root -
EOF
cat >> /etc/tmpfiles.d/allscan-reimagined.conf <<EOF
d /run/allscan-reimagined-ysf-bridge-control 2750 root $WEB_GROUP -
d /run/allscan-reimagined-p25-bridge-control 2750 root $WEB_GROUP -
d /run/allscan-reimagined-nxdn-bridge-control 2750 root $WEB_GROUP -
EOF
systemd-tmpfiles --create /etc/tmpfiles.d/allscan-reimagined.conf
chmod 1775 /run/allscan-reimagined
install -d -o root -g "$WEB_GROUP" -m 750 /run/allscan-reimagined/release-check
install -d -o root -g root -m 700 /run/allscan-reimagined/rollback-jobs
# Stage the experimental identity sampler without starting it. Its root
# activation flag and legacy sampler handoff require separate qualification.
if [ ! -e /.dockerenv ] && [ -f "$MASTER_DIR/scripts/asr-echolink-session-identity.py" ] \
  && [ -f "$MASTER_DIR/ops/talker-authority/allscan-reimagined-echolink-session.service" ]; then
  if [ ! -e /etc/asr-talker-authority ] && [ ! -L /etc/asr-talker-authority ]; then
    install -d -o root -g root -m 755 /etc/asr-talker-authority
  fi
  [ ! -L /etc/asr-talker-authority ] && [ "$(stat -c '%u:%a' /etc/asr-talker-authority)" = "0:755" ] || {
    echo "Untrusted ASR talker authority configuration directory." >&2; exit 1;
  }
  install -o root -g root -m 755 "$MASTER_DIR/scripts/asr-echolink-session-identity.py" /usr/local/sbin/allscan-reimagined-echolink-session
  install -o root -g root -m 644 "$MASTER_DIR/ops/talker-authority/allscan-reimagined-echolink-session.service" /etc/systemd/system/allscan-reimagined-echolink-session.service
  sed -i "s/Group=www-data/Group=$WEB_GROUP/; s/--group www-data/--group $WEB_GROUP/" /etc/systemd/system/allscan-reimagined-echolink-session.service
fi
# The headless ASTAPI service shares the browser collector lock.
if [ ! -e /.dockerenv ]; then
  cat > /etc/systemd/system/allscan-reimagined-astapi.service <<EOF
[Unit]
Description=ASR authoritative continuous ASTAPI collector
After=network-online.target asterisk.service

[Service]
Type=simple
User=$WEB_GROUP
Group=$WEB_GROUP
ExecStart=/usr/bin/php $ASR_WEB_DIR/astapi/server.php --asr-collector
Restart=always
RestartSec=5s
PrivateTmp=true
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable allscan-reimagined-astapi.service
  reconcile_collector_service
fi

if [ "$ROLLBACK_MODE" != "1" ] && [ "${ASR_INSTALL_LOCK_HELD:-0}" != "1" ] \
  && [ -x /usr/local/sbin/allscan-reimagined-bridge-lifecycle ]; then
  if ! /usr/local/sbin/allscan-reimagined-bridge-lifecycle reconcile; then
    BRIDGE_LIFECYCLE_FAILED=1
    echo "One or more deleted bridges still have registered resources. ASR preserved their ownership manifests and will retry cleanup on the next reapply." >&2
  fi
fi
cat > /etc/systemd/system/allscan-reimagined-standard-bridge-status.service <<'EOF'
[Unit]
Description=Reconcile live activity for configured Standard Bridges
After=network.target asterisk.service
# A recurring collector fault must not permanently exhaust the start limit.
# Bound retry frequency instead, and let systemd discard corrupted process state.
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart=/usr/local/sbin/allscan-reimagined-standard-bridge-status --watch
Restart=on-failure
RestartSec=5s
Nice=10
MemoryMax=64M
TasksMax=16
NoNewPrivileges=true
PrivateDevices=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
CapabilityBoundingSet=CAP_DAC_READ_SEARCH
LockPersonality=true
RestrictAddressFamilies=AF_UNIX
RestrictSUIDSGID=true
ReadWritePaths=/run/allscan-reimagined-standard-bridge-status

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/allscan-reimagined-bridge-audio-telemetry.service <<'EOF'
[Unit]
Description=Measure real PCM levels for managed ASR bridges
After=network.target asterisk.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/allscan-reimagined-bridge-audio-telemetry
Restart=on-failure
RestartSec=2s
Nice=10
MemoryMax=48M
TasksMax=8
NoNewPrivileges=true
PrivateDevices=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
CapabilityBoundingSet=CAP_NET_RAW
AmbientCapabilities=CAP_NET_RAW
LockPersonality=true
RestrictAddressFamilies=AF_PACKET
RestrictSUIDSGID=true
ReadWritePaths=/run/allscan-reimagined-bridge-audio

[Install]
WantedBy=multi-user.target
EOF
if [ -x /usr/local/sbin/allscan-reimagined-bridge-audio-telemetry ]; then
  systemctl daemon-reload
  systemctl enable allscan-reimagined-bridge-audio-telemetry.service >/dev/null
  systemctl restart allscan-reimagined-bridge-audio-telemetry.service
else
  systemctl disable --now allscan-reimagined-bridge-audio-telemetry.service >/dev/null 2>&1 || true
  rm -f /run/allscan-reimagined-bridge-audio/levels.json
fi
if [ -x /usr/local/sbin/allscan-reimagined-standard-bridge-status ] \
  && python3 - "$CONFIG_DIR/config.json" <<'PY'
import json
import re
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
raise SystemExit(0 if any(
    isinstance(item, dict)
    and item.get("cardType", "standard") == "standard"
    and re.sub(r"[^a-z0-9]", "", str(item.get("mode", item.get("id", ""))).lower()).startswith(("dmr", "ysf", "p25", "nxdn", "m17", "beacon", "dstar"))
    for item in payload.get("bridges", [])
) else 1)
PY
then
  systemctl daemon-reload
  systemctl enable allscan-reimagined-standard-bridge-status.service >/dev/null
  systemctl restart allscan-reimagined-standard-bridge-status.service
else
  systemctl disable --now allscan-reimagined-standard-bridge-status.service >/dev/null 2>&1 || true
  rm -f /run/allscan-reimagined-standard-bridge-status/bridge-live.json
fi
cat > /etc/systemd/system/allscan-reimagined-dmr-net-live.service <<'EOF'
[Unit]
Description=Collect live activity for configured ASR DMR Net Bridges
After=network.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
ExecStart=/usr/local/sbin/allscan-reimagined-bridge-control --watch-status
Restart=on-failure
RestartSec=2s
Nice=10
MemoryMax=64M
TasksMax=16
NoNewPrivileges=true
ProtectHome=true
ProtectSystem=strict
RuntimeDirectory=allscan-reimagined-bridge-control
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
ReadWritePaths=/run/allscan-reimagined-bridge-control

[Install]
WantedBy=multi-user.target
EOF
if [ -x /usr/local/sbin/allscan-reimagined-bridge-control ] \
  && python3 - "$CONFIG_DIR/config.json" <<'PY'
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
  systemctl daemon-reload
  systemctl enable --now allscan-reimagined-dmr-net-live.service >/dev/null
else
  systemctl disable --now allscan-reimagined-dmr-net-live.service >/dev/null 2>&1 || true
  rm -f /run/allscan-reimagined-bridge-control/bridge-live.json
fi
cat > /etc/systemd/system/allscan-reimagined-ysf-net-live.service <<EOF
[Unit]
Description=Collect live activity for configured ASR YSF Net Bridges
After=network.target asterisk.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/allscan-reimagined-ysf-bridge-control --watch
Restart=on-failure
RestartSec=2s
Nice=10
MemoryMax=64M
TasksMax=16
Group=$WEB_GROUP
NoNewPrivileges=true
ProtectHome=true
ProtectSystem=strict
RuntimeDirectory=allscan-reimagined-ysf-bridge-control
RuntimeDirectoryMode=2750
RuntimeDirectoryPreserve=yes
ReadWritePaths=/run/allscan-reimagined-ysf-bridge-control /var/lib/allscan-reimagined/ysf-hosts

[Install]
WantedBy=multi-user.target
EOF
systemctl disable --now allscan-reimagined-ysf-hosts-refresh.timer \
  allscan-reimagined-ysf-hosts-refresh.service >/dev/null 2>&1 || true
rm -f /etc/systemd/system/allscan-reimagined-ysf-hosts-refresh.timer \
  /etc/systemd/system/allscan-reimagined-ysf-hosts-refresh.service
systemctl daemon-reload
systemctl reset-failed allscan-reimagined-ysf-hosts-refresh.timer \
  allscan-reimagined-ysf-hosts-refresh.service >/dev/null 2>&1 || true
repair_protected_config_metadata
if [ -x /usr/local/sbin/allscan-reimagined-ysf-bridge-control ] \
  && python3 - "$CONFIG_DIR/config.json" <<'PY'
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
  systemctl daemon-reload
  if ! /usr/local/sbin/allscan-reimagined-ysf-bridge-control --sync-custom-hosts >/dev/null; then
    echo "A valid YSF reflector list is not installed yet; import YSFHosts.txt in Reimagined Settings." >&2
  fi
  systemctl enable allscan-reimagined-ysf-net-live.service >/dev/null
  systemctl restart allscan-reimagined-ysf-net-live.service
else
  systemctl daemon-reload
  systemctl disable --now allscan-reimagined-ysf-net-live.service >/dev/null 2>&1 || true
  rm -f /run/allscan-reimagined-ysf-bridge-control/ysf-live.json
fi
for digital_mode in p25 nxdn; do
  digital_label=$(printf '%s' "$digital_mode" | tr '[:lower:]' '[:upper:]')
  digital_helper="/usr/local/sbin/allscan-reimagined-${digital_mode}-bridge-control"
  digital_unit="allscan-reimagined-${digital_mode}-bridge-status.service"
  cat > "/etc/systemd/system/$digital_unit" <<EOF
[Unit]
Description=Cache configured ASR $digital_label bridge status
After=network.target

[Service]
Type=simple
ExecStart=$digital_helper watch --interval 2
Restart=on-failure
RestartSec=3s
Group=$WEB_GROUP
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
RuntimeDirectory=allscan-reimagined-${digital_mode}-bridge-control
RuntimeDirectoryMode=2750
RuntimeDirectoryPreserve=yes
ReadWritePaths=/run/allscan-reimagined-${digital_mode}-bridge-control /var/log/allscan-reimagined

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  if [ -x "$digital_helper" ] && python3 - "$CONFIG_DIR/config.json" "$digital_mode" <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
mode = sys.argv[2]
raise SystemExit(0 if any(
    isinstance(item, dict)
    and item.get("digitalMode") == mode
    and item.get("cardType") in {"standard", f"{mode}_net"}
    and item.get("bridgePermission") in {"self_owned", "approved"}
    for item in payload.get("bridges", [])
) else 1)
PY
  then
    systemctl enable --now "$digital_unit" >/dev/null
    systemctl restart "$digital_unit"
  else
    systemctl disable --now "$digital_unit" >/dev/null 2>&1 || true
    rm -f "/run/allscan-reimagined-${digital_mode}-bridge-control/status.json"
  fi
done
cat > /etc/systemd/system/allscan-reimagined-m17-bridge@.service <<'EOF'
[Unit]
Description=Run isolated ASR M17 bridge instance %i
After=network-online.target asterisk.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/sbin/allscan-reimagined-m17-usrp-connector --bridge %i --run
Restart=on-failure
RestartPreventExitStatus=78
RestartSec=3s
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
RuntimeDirectory=allscan-reimagined-m17 asr-standalone-admin/%i
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
StateDirectory=asr-kick-filter/%i
StateDirectoryMode=0700
ReadWritePaths=/run/allscan-reimagined-m17
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
for m17_unit_link in /etc/systemd/system/multi-user.target.wants/allscan-reimagined-m17-bridge@*.service; do
  [ -L "$m17_unit_link" ] || continue
  systemctl disable --now "${m17_unit_link##*/}" >/dev/null 2>&1 || true
done
if [ -x /usr/local/sbin/allscan-reimagined-m17-bridge-control ] \
  && [ -x /usr/local/sbin/allscan-reimagined-m17-usrp-connector ]; then
  while IFS= read -r bridge_id; do
    [ -n "$bridge_id" ] || continue
    if /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge "$bridge_id" validate >/dev/null \
      && /usr/local/sbin/allscan-reimagined-m17-usrp-connector --bridge "$bridge_id" --check >/dev/null; then
      systemctl enable --now "allscan-reimagined-m17-bridge@${bridge_id}.service" >/dev/null
    else
      echo "M17 bridge $bridge_id failed managed connector validation; it remains stopped." >&2
    fi
  done < <(python3 - "$CONFIG_DIR/config.json" <<'PY'
import json
import re
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(0)
for bridge in payload.get("bridges", []):
    if not isinstance(bridge, dict):
        continue
    bridge_id = str(bridge.get("id", ""))
    card_type = bridge.get("cardType")
    backend_mode = bridge.get("backendMode")
    managed = (
        card_type == "m17_net"
        or backend_mode == "managed"
        or (backend_mode is None and "bridgePermission" in bridge)
    )
    if (
        bridge.get("mode") == "m17"
        and card_type in {"standard", "m17_net"}
        and managed
        and re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id)
    ):
        print(bridge_id)
PY
  )
fi
cat > /etc/systemd/system/allscan-reimagined-fixed-bridge-recovery.service <<EOF
[Unit]
Description=Restore opted-in fixed ASR bridge links
After=network-online.target asterisk.service
Wants=network-online.target
ConditionPathExists=/etc/allscan-reimagined/config.json
ConditionPathExists=/etc/asterisk/rpt.conf

[Service]
Type=oneshot
User=asterisk
Group=asterisk
SupplementaryGroups=$WEB_GROUP
ExecStart=/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery --once
RuntimeDirectory=allscan-reimagined-fixed-bridge-recovery
RuntimeDirectoryMode=0700
RuntimeDirectoryPreserve=yes
Nice=10
TimeoutStartSec=30s
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
EOF
cat > /etc/systemd/system/allscan-reimagined-fixed-bridge-recovery.timer <<'EOF'
[Unit]
Description=Check opted-in fixed ASR bridge links

[Timer]
OnBootSec=30s
OnUnitActiveSec=15s
AccuracySec=2s
Unit=allscan-reimagined-fixed-bridge-recovery.service

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
if [ -f "$MASTER_DIR/scripts/asr-fixed-bridge-recovery.py" ] \
  && [ -x /usr/local/sbin/allscan-reimagined-fixed-bridge-recovery ] \
  && /usr/local/sbin/allscan-reimagined-fixed-bridge-recovery --has-fallback-targets; then
  systemctl enable --now allscan-reimagined-fixed-bridge-recovery.timer >/dev/null
  if ! systemctl start allscan-reimagined-fixed-bridge-recovery.service; then
    echo "Fixed-bridge recovery is enabled, but its first check did not complete; the timer will retry." >&2
  fi
else
  systemctl disable --now allscan-reimagined-fixed-bridge-recovery.timer >/dev/null 2>&1 || true
  systemctl stop allscan-reimagined-fixed-bridge-recovery.service >/dev/null 2>&1 || true
fi
STARTUP_SUMMARY_SOUND_DIR=/usr/share/asterisk/sounds/en/custom/allscan-reimagined
STARTUP_SUMMARY_MARKER="$STARTUP_SUMMARY_SOUND_DIR/.asr-startup-summary-owner.json"
STARTUP_SUMMARY_SOUND_READY=1
if [ -L "$STARTUP_SUMMARY_SOUND_DIR" ] || { [ -e "$STARTUP_SUMMARY_SOUND_DIR" ] && [ ! -d "$STARTUP_SUMMARY_SOUND_DIR" ]; }; then
  echo "The startup bridge summary sound directory is unsafe; it was preserved." >&2
  STARTUP_SUMMARY_SOUND_READY=0
elif [ ! -e "$STARTUP_SUMMARY_SOUND_DIR" ]; then
  install -d -o asterisk -g asterisk -m 750 "$STARTUP_SUMMARY_SOUND_DIR"
  printf '%s\n' '{"createdBy":"allscan-reimagined","purpose":"startup-bridge-summary","schema":1}' > "$STARTUP_SUMMARY_MARKER"
  chown root:asterisk "$STARTUP_SUMMARY_MARKER"
  chmod 640 "$STARTUP_SUMMARY_MARKER"
elif [ "$(stat -c '%U:%G:%a' "$STARTUP_SUMMARY_SOUND_DIR" 2>/dev/null)" != "asterisk:asterisk:750" ] \
  || [ -L "$STARTUP_SUMMARY_MARKER" ] || [ ! -f "$STARTUP_SUMMARY_MARKER" ] \
  || [ "$(stat -c '%U:%G:%a:%h' "$STARTUP_SUMMARY_MARKER" 2>/dev/null)" != "root:asterisk:640:1" ] \
  || ! python3 - "$STARTUP_SUMMARY_MARKER" <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
expected = {"schema": 1, "createdBy": "allscan-reimagined", "purpose": "startup-bridge-summary"}
raise SystemExit(0 if payload == expected else 1)
PY
then
  echo "The pre-existing startup bridge summary sound directory is not ASR-owned; it was preserved." >&2
  STARTUP_SUMMARY_SOUND_READY=0
fi
cat > /etc/systemd/system/allscan-reimagined-net-bridge-recovery.service <<'EOF'
[Unit]
Description=Restore the permanent AllScan Reimagined Unified Net Bridge transport
After=network-online.target asterisk.service
Wants=network-online.target
ConditionPathExists=/etc/allscan-reimagined/config.json

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/allscan-reimagined-net-bridge-mode-control --restore-transport
TimeoutStartSec=90s

[Install]
WantedBy=multi-user.target
EOF
net_bridge_recovery_enabled=$(python3 - "$CONFIG_DIR/config.json" <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(0)
mode = str(payload.get("netBridgeMode", "")).lower()
expected = f"{mode}_net"
ready = mode in {"dmr", "ysf", "p25", "nxdn", "m17"} and any(
    isinstance(item, dict)
    and item.get("cardType") == expected
    and str(item.get("node", "")) == "1999"
    for item in payload.get("bridges", [])
)
print("1" if ready else "0")
PY
)
systemctl daemon-reload
if [ "$net_bridge_recovery_enabled" = "1" ]; then
  systemctl enable allscan-reimagined-net-bridge-recovery.service >/dev/null
else
  systemctl disable allscan-reimagined-net-bridge-recovery.service >/dev/null 2>&1 || true
fi

cat > /etc/systemd/system/allscan-reimagined-startup-bridge-summary.service <<'EOF'
[Unit]
Description=Announce established Standard ASR digital bridges once after startup
After=network-online.target asterisk.service asl-startup-announce.service allscan-reimagined-fixed-bridge-recovery.service
Wants=network-online.target allscan-reimagined-fixed-bridge-recovery.service
ConditionPathExists=/etc/allscan-reimagined/config.json

[Service]
Type=oneshot
User=asterisk
Group=asterisk
ExecStart=/usr/local/sbin/allscan-reimagined-startup-bridge-summary
TimeoutStartSec=150s
Nice=10
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/usr/share/asterisk/sounds/en/custom/allscan-reimagined

[Install]
WantedBy=multi-user.target
EOF
startup_bridge_summary_enabled=$(python3 - "$CONFIG_DIR/config.json" <<'PY'
import json
import sys
try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(0)
print("1" if payload.get("announceStartupBridgeSummary") is True else "0")
PY
)
systemctl daemon-reload
if [ "$startup_bridge_summary_enabled" = "1" ] \
  && [ "$STARTUP_SUMMARY_SOUND_READY" = "1" ] \
  && [ -x /usr/local/sbin/allscan-reimagined-startup-bridge-summary ] \
  && [ -x /usr/bin/flite ] \
  && [ -x /usr/bin/sox ]; then
  # This is deliberately enabled without starting it. It runs once on the
  # next boot, after Asterisk and fixed-link recovery have settled.
  systemctl enable allscan-reimagined-startup-bridge-summary.service >/dev/null
else
  systemctl disable allscan-reimagined-startup-bridge-summary.service >/dev/null 2>&1 || true
  if [ "$startup_bridge_summary_enabled" = "1" ]; then
    STARTUP_BRIDGE_SUMMARY_FAILED=1
    echo "Startup bridge summary is enabled, but its helper, flite, or sox is unavailable." >&2
  fi
fi
cat > /etc/systemd/system/allscan-reimagined-release-check.service <<'EOF'
[Unit]
Description=Check for a newer AllScan Reimagined release
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
MemoryMax=64M
TasksMax=16
TimeoutStartSec=45s
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/run/allscan-reimagined/release-check
ExecStart=/usr/local/sbin/allscan-reimagined-release-check
EOF
cat > /etc/systemd/system/allscan-reimagined-release-check.timer <<'EOF'
[Unit]
Description=Schedule the AllScan Reimagined release check

[Timer]
OnBootSec=2min
OnUnitActiveSec=1d
AccuracySec=5min
RandomizedDelaySec=10min
Unit=allscan-reimagined-release-check.service

[Install]
WantedBy=timers.target
EOF
if [ -x /usr/local/sbin/allscan-reimagined-release-check ] \
  && [ -f "$MASTER_DIR/scripts/asr-release-check.py" ]; then
  systemctl daemon-reload
  systemctl enable --now allscan-reimagined-release-check.timer >/dev/null
  systemctl is-enabled --quiet allscan-reimagined-release-check.timer
  systemctl is-active --quiet allscan-reimagined-release-check.timer
else
  systemctl disable --now allscan-reimagined-release-check.timer >/dev/null 2>&1 || true
  rm -f /usr/local/sbin/allscan-reimagined-release-check
  rm -f /etc/systemd/system/allscan-reimagined-release-check.service
  rm -f /etc/systemd/system/allscan-reimagined-release-check.timer
  systemctl daemon-reload
fi
# Beacon daily discovery and guarded update evaluation default to enabled.
# A durable administrator marker is the only supported opt-out; this lets an
# upgrade distinguish an explicit choice from an older disabled-by-default unit.
# Netoholics owns its coordinated schedule, even when its timer is disabled.
beacon_check=allscan-reimagined-beacon-update-check
beacon_update=allscan-reimagined-beacon-runtime-update
beacon_notify=allscan-reimagined-beacon-update-notify
beacon_units="$MASTER_DIR/scripts/systemd"
beacon_optout=/etc/allscan-reimagined/beacon-automatic-updates.disabled
if [ -f "$MASTER_DIR/scripts/asr-beacon-update-check.py" ] \
   && [ -f "$beacon_units/$beacon_check.service" ] \
   && [ -f "$beacon_units/$beacon_check.timer" ] \
   && [ -f "$beacon_units/$beacon_update.service" ] \
   && [ -f "$beacon_units/$beacon_update.timer" ] \
   && [ -f "$beacon_units/$beacon_notify.service" ] \
   && [ -f "$beacon_units/asr-beacon-update-check.sysusers.conf" ] \
   && [ -x /usr/local/bin/beacon-link ] \
   && [ "$(systemctl show -p LoadState --value netoholics-beacon-update-check.timer 2>/dev/null)" = not-found ] \
   && [ "$(systemctl show -p LoadState --value netoholics-beacon-runtime-update.timer 2>/dev/null)" = not-found ]; then
  install -d -o root -g root -m 755 /etc/sysusers.d
  install -o root -g root -m 644 "$beacon_units/asr-beacon-update-check.sysusers.conf" /etc/sysusers.d/asr-beacon-update-check.conf
  systemd-sysusers /etc/sysusers.d/asr-beacon-update-check.conf
  for unit in "$beacon_check.service" "$beacon_check.timer" "$beacon_update.service" "$beacon_update.timer" "$beacon_notify.service"; do
    # A mask remains a fail-closed local override and is never overwritten.
    [ ! -L "/etc/systemd/system/$unit" ] || continue
    install -o root -g root -m 644 "$beacon_units/$unit" "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  if [ "$ROLLBACK_MODE" != "1" ]; then
    [ -L "/etc/systemd/system/$beacon_check.timer" ] \
      || systemctl enable --now "$beacon_check.timer" >/dev/null
    if [ -f "$beacon_optout" ] || [ -L "$beacon_optout" ]; then
      systemctl disable --now "$beacon_update.timer" >/dev/null 2>&1 || true
    elif [ ! -L "/etc/systemd/system/$beacon_update.timer" ]; then
      systemctl enable --now "$beacon_update.timer" >/dev/null
    fi
  fi
else
  if [ -f "/etc/systemd/system/$beacon_check.timer" ] || [ -f "/etc/systemd/system/$beacon_update.timer" ]; then
    systemctl disable --now "$beacon_check.timer" "$beacon_update.timer" >/dev/null 2>&1 || true
    systemctl stop "$beacon_check.service" "$beacon_update.service" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$beacon_check.service" "/etc/systemd/system/$beacon_check.timer" \
      "/etc/systemd/system/$beacon_update.service" "/etc/systemd/system/$beacon_update.timer" \
      "/etc/systemd/system/$beacon_notify.service"
    systemctl daemon-reload
  fi
fi
cat > /etc/systemd/system/allscan-reimagined-rollback@.service <<'EOF'
[Unit]
Description=Run a queued AllScan Reimagined rollback
After=apache2.service

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
MemoryMax=512M
TasksMax=64
TimeoutStartSec=infinity
ExecStart=/usr/local/sbin/allscan-reimagined-rollback run-job %i
EOF
cat > /etc/systemd/system/allscan-reimagined-update@.service <<'EOF'
[Unit]
Description=Run a queued AllScan Reimagined browser update
After=network-online.target apache2.service
Wants=network-online.target

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
MemoryMax=768M
TasksMax=96
TimeoutStartSec=infinity
ExecStart=/usr/local/sbin/allscan-reimagined-updater run-job %i
EOF
systemctl daemon-reload
rm -f /var/cache/allscan-reimagined/astapi-*.json /var/cache/allscan-reimagined/astapi-*.lock 2>/dev/null || true
rmdir /var/cache/allscan-reimagined 2>/dev/null || true
cat > /etc/cron.d/allscan-reimagined-friendly-names <<'EOF'
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
@reboot root /usr/local/sbin/allscan-reimagined-friendly-names >/dev/null 2>&1
7,22,37,52 * * * * root nice -n 10 ionice -c 3 /usr/local/sbin/allscan-reimagined-friendly-names >/dev/null 2>&1
EOF
chmod 644 /etc/cron.d/allscan-reimagined-friendly-names
cat > /etc/cron.d/allscan-reimagined-manager-perms <<'EOF'
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
@reboot root /usr/local/sbin/allscan-reimagined-manager-perms >/dev/null 2>&1
23 4 * * * root nice -n 10 ionice -c 3 /usr/local/sbin/allscan-reimagined-manager-perms >/dev/null 2>&1
EOF
chmod 644 /etc/cron.d/allscan-reimagined-manager-perms
if [ "$ROLLBACK_MODE" != "1" ]; then
cat > /etc/systemd/system/allscan-reimagined-bridge-clients.service <<EOF
[Unit]
Description=Collect AllScan Reimagined bridge connected-client status
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
CPUQuota=25%
MemoryMax=128M
TimeoutStartSec=30s
ExecStart=/usr/local/sbin/allscan-reimagined-bridge-clients --once
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
ReadWritePaths=/run/allscan-reimagined $ASR_WEB_DIR
EOF
cat > /etc/systemd/system/allscan-reimagined-bridge-clients.timer <<'EOF'
[Unit]
Description=Refresh AllScan Reimagined bridge connected-client status

[Timer]
OnBootSec=20s
OnUnitInactiveSec=20s
AccuracySec=2s
Unit=allscan-reimagined-bridge-clients.service

[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/allscan-reimagined-tgif-user-sessions.service <<'EOF'
[Unit]
Description=Continuously monitor node-wide TGIF connected-client sessions
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/sbin/allscan-reimagined-tgif-user-session monitor-all
Restart=always
RestartSec=3s
WatchdogSec=120s
NotifyAccess=main
WatchdogSignal=SIGTERM
TimeoutStopSec=15s
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/run/allscan-reimagined /var/lib/allscan-reimagined
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6

[Install]
WantedBy=multi-user.target
EOF
systemctl disable --now allscan-reimagined-tgif-user-sessions.timer >/dev/null 2>&1 || true
rm -f /etc/systemd/system/allscan-reimagined-tgif-user-sessions.timer
systemctl daemon-reload
systemctl enable allscan-reimagined-tgif-user-sessions.service >/dev/null 2>&1 || true
systemctl restart allscan-reimagined-tgif-user-sessions.service >/dev/null 2>&1 || true
bridge_client_source_count=$(php -r '
  $data = json_decode((string) @file_get_contents($argv[1]), true);
  $count = 0;
  foreach ((array) ($data["bridges"] ?? []) as $bridge) {
    $mode = strtolower((string) ($bridge["mode"] ?? $bridge["id"] ?? ""));
    $mode = preg_replace("/[^a-z0-9].*$/", "", $mode);
    $cardType = (string) ($bridge["cardType"] ?? "standard");
    $source = (string) ($bridge["clientSource"] ?? "auto");
    $url = trim((string) ($bridge["clientUrl"] ?? ""));
    $explicit = $cardType === "standard"
      && in_array($source, ["local_json", "http_api"], true)
      && $url !== "";
    $builtin = $cardType === "standard"
      && in_array($mode, ["p25", "nxdn", "m17"], true)
      && in_array($source, ["auto", "disabled"], true)
      && $url === "";
    $simpleAuto = $cardType === "standard"
      && in_array($mode, ["ysf", "zello"], true)
      && in_array($source, ["auto", "disabled"], true)
      && $url === "";
    if ($explicit || $builtin || $simpleAuto) $count++;
  }
  echo $count;
' "$CONFIG_DIR/config.json" 2>/dev/null || printf '0')
if [ "$bridge_client_source_count" -gt 0 ]; then
  systemctl enable --now allscan-reimagined-bridge-clients.timer >/dev/null 2>&1 || true
else
  systemctl disable --now allscan-reimagined-bridge-clients.timer >/dev/null 2>&1 || true
  systemctl stop allscan-reimagined-bridge-clients.service >/dev/null 2>&1 || true
fi
if systemctl list-unit-files connected-clients-daemon.service --no-legend 2>/dev/null | grep -q '^connected-clients-daemon\.service'; then
  install -d -o root -g root -m 755 /etc/systemd/system/connected-clients-daemon.service.d
  tgif_environment_changed=0
  if /usr/local/sbin/allscan-reimagined-migrate-tgif-environment; then
    tgif_environment_changed=1
  else
    migration_status=$?
    [ "$migration_status" -eq 3 ] || exit "$migration_status"
  fi
  cat > /etc/systemd/system/connected-clients-daemon.service.d/asr-resource-guard.conf <<'EOF'
[Service]
MemoryHigh=128M
MemoryMax=192M
EOF
  cat > /etc/systemd/system/allscan-reimagined-connected-clients-maintenance.service <<'EOF'
[Unit]
Description=Perform scheduled maintenance restart of the companion connected-client collector
After=network-online.target connected-clients-daemon.service
ConditionPathExists=/usr/local/sbin/connected-clients-daemon.py

[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl try-restart connected-clients-daemon.service
EOF
  cat > /etc/systemd/system/allscan-reimagined-connected-clients-maintenance.timer <<'EOF'
[Unit]
Description=Schedule the companion connected-client collector maintenance restart

[Timer]
OnCalendar=*-*-* 03:15:00
AccuracySec=1min
RandomizedDelaySec=15min
Persistent=true
Unit=allscan-reimagined-connected-clients-maintenance.service

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable --now allscan-reimagined-connected-clients-maintenance.timer >/dev/null 2>&1 || true
  connected_clients_changed=0
  if /usr/local/sbin/allscan-reimagined-patch-connected-clients; then
    connected_clients_changed=1
  fi
  if { [ "$connected_clients_changed" -eq 1 ] || [ "$tgif_environment_changed" -eq 1 ]; } \
    && [ "${ASR_ROLLBACK_MODE:-0}" != "1" ]; then
    systemctl try-restart connected-clients-daemon.service >/dev/null 2>&1 || true
  fi
else
  systemctl disable --now allscan-reimagined-connected-clients-maintenance.timer >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/allscan-reimagined-connected-clients-maintenance.service
  rm -f /etc/systemd/system/allscan-reimagined-connected-clients-maintenance.timer
  systemctl daemon-reload
fi
fi
if systemctl list-unit-files asl3-update-astdb.service --no-legend 2>/dev/null | grep -q '^asl3-update-astdb\.service'; then
  install -d -o root -g root -m 755 /etc/systemd/system/asl3-update-astdb.service.d
  cat > /etc/systemd/system/asl3-update-astdb.service.d/allscan-reimagined-friendly-names.conf <<'EOF'
[Service]
ExecStartPost=/usr/local/sbin/allscan-reimagined-friendly-names
EOF
  systemctl daemon-reload
fi

# Settings must not synchronously start a reapply that restarts the Apache
# worker serving the save request. The one-shot timer gives PHP enough time to
# return the completed page before the normal reapply service refreshes Apache.
cat > /etc/systemd/system/allscan-reimagined-reapply-delayed.timer <<'EOF'
[Unit]
Description=Apply saved AllScan Reimagined settings after the web response completes

[Timer]
OnActiveSec=3s
AccuracySec=250ms
Unit=allscan-reimagined-reapply.service
EOF
systemctl daemon-reload

echolink_setup_sudoers=""
if [ "$echolink_setup_supported" = "1" ]; then
  echolink_setup_sudoers=$(cat <<EOF
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup status
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup diagnose
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup apply --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup gain --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup enable --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup disable --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup rollback --actor [A-Za-z0-9_.@+-]*
EOF
)
fi

cat > /etc/sudoers.d/allscan-reimagined <<EOF
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/bin/allscan_wt_clients.sh
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-asterisk-read
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-reboot --now
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-version-drift --review-preview
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-version-drift --review-approve
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-friendly-names
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-clients
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban list --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban ban [A-Za-z0-9_./*-]* [A-Za-z0-9]* --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban ban [A-Z0-9]* [A-Za-z0-9]* --zello-name ZELLO_EXACT_HEX_[A-F0-9]* --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban unban [A-Za-z0-9_./*-]* --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban kick [A-Z0-9_./-]* ZELLO --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban zello-ban-list --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban zello-ban ZELLO_EXACT_HEX_[A-F0-9]* [A-Za-z0-9]* --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-global-ban zello-unban ZELLO_EXACT_HEX_[A-F0-9]* --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-asl-ban list
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-asl-ban sync
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-asl-ban ban *
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-asl-ban unban *
$echolink_setup_sudoers
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-standalone-admin kick [a-z0-9_-]* [A-Z0-9_./-]* --actor [A-Za-z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-standalone-admin kick [a-z0-9_-]* [A-Z0-9_./-]* --actor [A-Za-z0-9_.@+-]* --client-id [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-timer-control *
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-tgif-user-session status node
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-tgif-user-session login node [A-Z0-9]* --talkgroup [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-tgif-user-session login node [A-Z0-9]* --talkgroup [0-9]* --captcha [a-z0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-tgif-user-session logout node
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-favorites-update add --file /etc/allscan/favorites*.ini --node * --label *
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-favorites-update delete --file /etc/allscan/favorites*.ini --node *
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-favorites-manager *
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-control --connect [a-zA-Z0-9_-]* [0-9]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-control --disconnect [a-zA-Z0-9_-]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-managed-dmr-net-control --bridge [a-zA-Z0-9_-]* --connect [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-managed-dmr-net-control --bridge [a-zA-Z0-9_-]* --disconnect
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-managed-dmr-net-control --bridge [a-zA-Z0-9_-]* --status
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-ysf-bridge-control --connect [a-zA-Z0-9_-]* [0-9][0-9][0-9][0-9][0-9] --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-ysf-bridge-control --disconnect [a-zA-Z0-9_-]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-ysf-bridge-control --import-hosts [a-zA-Z0-9_-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-ysf-bridge-control --catalog-status [a-zA-Z0-9_-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-p25-bridge-control connect [a-zA-Z0-9_-]* [0-9]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-p25-bridge-control disconnect [a-zA-Z0-9_-]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-nxdn-bridge-control connect [a-zA-Z0-9_-]* [0-9]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-nxdn-bridge-control disconnect [a-zA-Z0-9_-]* --user [a-zA-Z0-9_.@+-]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge [a-zA-Z0-9_-]* status
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge [a-zA-Z0-9_-]* qualification-start
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge [a-zA-Z0-9_-]* qualification-complete
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge [a-zA-Z0-9_-]* qualification-cancel
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge [a-zA-Z0-9_-]* --user [a-zA-Z0-9_.@+-]* connect --reflector M17-[A-Z0-9]* --module [A-Z]
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-m17-bridge-control --bridge [a-zA-Z0-9_-]* --user [a-zA-Z0-9_.@+-]* disconnect
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-net-bridge-mode-control --mode dmr
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-net-bridge-mode-control --mode dmr-[a-z][a-z0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-net-bridge-mode-control --mode ysf
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-net-bridge-mode-control --mode p25
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-net-bridge-mode-control --mode nxdn
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-net-bridge-mode-control --mode m17
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py m17-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py m17-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py p25-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py p25-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py nxdn-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py nxdn-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py dstar-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py dstar-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py ysf-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py ysf-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py dmr-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py dmr-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py dmr-diagnose
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py dmr-security-update
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py zello-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py zello-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py zello-retire-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py zello-retire
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py beacon-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py beacon-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py beacon-control
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py beacon-lifecycle
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py net-bridge-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py net-bridge-install
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py net-bridge-reset
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py bridge-renumber-plan
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py bridge-renumber
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-lifecycle preview-all
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-lifecycle status
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-bridge-lifecycle queue-deletion
$WEB_GROUP ALL=(root) NOPASSWD: /usr/bin/systemctl restart allscan-reimagined-reapply-delayed.timer
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-rollback --list-json
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-rollback --queue-rollback [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-rollback --status-json [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --check-json
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --preflight-json
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --queue-update
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --recover-json
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --status-json [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-updater --diagnostic-json [0-9]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-standard-bridge-repair [a-z]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-fixed-bridge-recovery --manual-link connect [a-z]*
$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-fixed-bridge-recovery --manual-link disconnect [a-z]*
EOF
chmod 440 /etc/sudoers.d/allscan-reimagined
visudo -cf /etc/sudoers.d/allscan-reimagined >/dev/null

find "$ALLSCAN_DIR" ! -name '*.tmp' -exec sh -c 'for file; do [ -e "$file" ] && chown -h root:root "$file" 2>/dev/null || true; done' sh {} +
find "$ALLSCAN_DIR" -type d -exec chmod 755 {} + || true
find "$ALLSCAN_DIR" -type f ! -name '*.tmp' -exec sh -c 'for file; do [ -e "$file" ] && chmod 644 "$file" 2>/dev/null || true; done' sh {} +
# The native scheduler runner is executed directly from the web user's
# crontab and must stay executable after the blanket 644 above (#200).
[ -f "$ALLSCAN_DIR/_tools/runSchedule.php" ] && chmod 755 "$ALLSCAN_DIR/_tools/runSchedule.php"
install -d -o root -g "$WEB_GROUP" -m 775 "$ALLSCAN_DIR/asr-user-content"
# This upload directory is web-group writable; never follow a link there.
while IFS= read -r -d '' user_content_file; do
  secure_regular_file_metadata "root:$WEB_GROUP" 664 "$user_content_file" 2>/dev/null || true
done < <(find "$ALLSCAN_DIR/asr-user-content" -type f ! -name '*.tmp' -print0)

[ -e "$STOCK_ALLSCAN_DIR/bridge-live.json" ] || printf '%s\n' '{"updated":""}' > "$STOCK_ALLSCAN_DIR/bridge-live.json"
if [ ! -L "$ALLSCAN_DIR/bridge-live.json" ] \
  || [ "$(readlink "$ALLSCAN_DIR/bridge-live.json" 2>/dev/null || true)" != "$STOCK_ALLSCAN_DIR/bridge-live.json" ]; then
  rm -f -- "$ALLSCAN_DIR/bridge-live.json"
  ln -s "$STOCK_ALLSCAN_DIR/bridge-live.json" "$ALLSCAN_DIR/bridge-live.json"
fi
[ -s "$ALLSCAN_DIR/connected-clients.json" ] || printf '%s\n' '{}' > "$ALLSCAN_DIR/connected-clients.json"
[ -s "$ALLSCAN_DIR/asr-connected-clients.json" ] || printf '%s\n' '{}' > "$ALLSCAN_DIR/asr-connected-clients.json"

for runtime_file in "$ALLSCAN_DIR"/favorites*.ini \
  "$ALLSCAN_DIR/bridge-live.json" \
  "$ALLSCAN_DIR/connected-clients.json" \
  "$ALLSCAN_DIR/asr-connected-clients.json" \
  "$ALLSCAN_DIR/zello-status-data.json"; do
  [ -f "$runtime_file" ] || continue
  # Follow only the root-created link in this root-owned web tree; its target
  # may sit in a web-writable directory and must itself be a regular file.
  runtime_target=$runtime_file
  if [[ -L "$runtime_file" ]]; then
    runtime_target=$(readlink -- "$runtime_file") || continue
    case "$runtime_target" in
      /*) ;;
      *) runtime_target="$(dirname -- "$runtime_file")/$runtime_target" ;;
    esac
  fi
  secure_regular_file_metadata "root:$WEB_GROUP" 664 "$runtime_target" || true
done
ASR_ALLSCAN_DIR="$ASR_WEB_DIR" ASR_WEB_GROUP="$WEB_GROUP" \
  /usr/local/sbin/allscan-reimagined-favorites-permissions --apply

[ -f "$ALLSCAN_DIR/AllScanInstallUpdate.php" ] && chmod 755 "$ALLSCAN_DIR/AllScanInstallUpdate.php"
[ -f "$ALLSCAN_DIR/docs/extensions.conf" ] && chmod 600 "$ALLSCAN_DIR/docs/extensions.conf"
[ -f "$ALLSCAN_DIR/docs/rpt.conf" ] && chmod 600 "$ALLSCAN_DIR/docs/rpt.conf"
if [ -f /etc/allscan/allscan.db ]; then
  secure_regular_file_metadata "$WEB_GROUP:$WEB_GROUP" 660 /etc/allscan/allscan.db || true
fi
/usr/local/sbin/allscan-reimagined-friendly-names --once >/dev/null 2>&1 || true
if [[ -f /etc/allscan/asdb.txt ]]; then
  secure_regular_file_metadata "root:$WEB_GROUP" 664 /etc/allscan/asdb.txt || true
fi
/usr/local/sbin/allscan-reimagined-manager-perms >/dev/null 2>&1 || true
if [ "$ROLLBACK_MODE" != "1" ]; then
  if [ "$bridge_client_source_count" -gt 0 ]; then
    /usr/local/sbin/allscan-reimagined-bridge-clients --once >/dev/null 2>&1 || true
  else
    printf '%s\n' '{}' > "$ALLSCAN_DIR/asr-connected-clients.json"
  fi
  # Existing standalone adapters may start before ASR's persistent Global Ban
  # policy is available.  Bootstrap the current policy now so their verified
  # Kick/Ban capabilities become available without requiring a policy edit.
  /usr/local/sbin/allscan-reimagined-standalone-admin reconcile-all --actor installer >/dev/null 2>&1 || true
fi
[ -f "$ALLSCAN_DIR/connected-clients.json" ] && chown "root:$WEB_GROUP" "$ALLSCAN_DIR/connected-clients.json"
[ -f "$ALLSCAN_DIR/connected-clients.json" ] && chmod 664 "$ALLSCAN_DIR/connected-clients.json"
[ -f "$ALLSCAN_DIR/asr-connected-clients.json" ] && chown "root:$WEB_GROUP" "$ALLSCAN_DIR/asr-connected-clients.json"
[ -f "$ALLSCAN_DIR/asr-connected-clients.json" ] && chmod 664 "$ALLSCAN_DIR/asr-connected-clients.json"

if [ "$WEB_ONLY" != "1" ]; then
  install -m 755 "$MASTER_DIR/scripts/asr-node-diagnostics.py" /usr/local/sbin/allscan-reimagined-node-diagnostics
  install -d -o root -g "$WEB_GROUP" -m 750 /var/lib/allscan-reimagined/diagnostics
  cat > /etc/systemd/system/allscan-reimagined-node-diagnostics.service <<'EOF'
[Unit]
Description=AllScan Reimagined node diagnostics flight recorder
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/allscan-reimagined-node-diagnostics
Nice=10
IOSchedulingClass=idle
EOF
  if command -v docker >/dev/null 2>&1 && docker container inspect allstarlink3 >/dev/null 2>&1; then
    sed -i "/^ExecStart=\/usr\/local\/sbin\/allscan-reimagined-node-diagnostics$/a Environment=ASR_ASTERISK_LOG_CONTAINER=allstarlink3" /etc/systemd/system/allscan-reimagined-node-diagnostics.service
  fi
  cat > /etc/systemd/system/allscan-reimagined-node-diagnostics.timer <<'EOF'
[Unit]
Description=Sample ASR node resources every minute
[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s
Persistent=true
[Install]
WantedBy=timers.target
EOF
  # Post-reboot health (#131): read-only checks of core units, timers and the
  # actual AllStar link state of managed bridges. Never restarts anything.
  # First run waits 3 minutes after boot so slow-starting services are not
  # reported as failed.
  install -m 755 "$MASTER_DIR/scripts/asr-post-reboot-health.py" /usr/local/sbin/allscan-reimagined-post-reboot-health
  cat > /etc/systemd/system/allscan-reimagined-post-reboot-health.service <<'EOF'
[Unit]
Description=AllScan Reimagined post-reboot health check (read-only)
After=network-online.target asterisk.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/allscan-reimagined-post-reboot-health --write /run/allscan-reimagined/post-reboot-health.json --runtime-probes
SuccessExitStatus=1
TimeoutStartSec=60
Nice=10
IOSchedulingClass=idle
EOF
  if command -v docker >/dev/null 2>&1 && docker container inspect allstarlink3 >/dev/null 2>&1; then
    sed -i "/^ExecStart=\/usr\/local\/sbin\/allscan-reimagined-post-reboot-health /a Environment=ASR_ASTERISK_LOG_CONTAINER=allstarlink3" /etc/systemd/system/allscan-reimagined-post-reboot-health.service
  fi
  cat > /etc/systemd/system/allscan-reimagined-post-reboot-health.timer <<'EOF'
[Unit]
Description=Run the ASR post-reboot health check after boot and every 5 minutes
[Timer]
OnBootSec=3min
OnUnitActiveSec=5min
AccuracySec=15s
[Install]
WantedBy=timers.target
EOF
  # Version and configuration drift (#132): read-only audit of release vs
  # installed version, web assets and ASR timers. Never repairs anything.
  install -m 755 "$MASTER_DIR/scripts/asr-version-drift.py" /usr/local/sbin/allscan-reimagined-version-drift
  cat > /etc/systemd/system/allscan-reimagined-version-drift.service <<'EOF'
[Unit]
Description=AllScan Reimagined version and configuration drift audit (read-only)
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/allscan-reimagined-version-drift --runtime --write /run/allscan-reimagined/version-drift.json
SuccessExitStatus=1
TimeoutStartSec=120
Nice=10
IOSchedulingClass=idle
EOF
  if command -v docker >/dev/null 2>&1 && docker container inspect allstarlink3 >/dev/null 2>&1; then
    sed -i "/^ExecStart=\/usr\/local\/sbin\/allscan-reimagined-version-drift /a Environment=ASR_ASTERISK_LOG_CONTAINER=allstarlink3" /etc/systemd/system/allscan-reimagined-version-drift.service
  fi
  cat > /etc/systemd/system/allscan-reimagined-version-drift.timer <<'EOF'
[Unit]
Description=Run the ASR drift audit after boot and every 30 minutes
[Timer]
OnBootSec=5min
OnUnitActiveSec=30min
AccuracySec=1min
[Install]
WantedBy=timers.target
EOF
  install -d -o root -g root -m 755 /etc/systemd/system/asterisk.service.d
  cat > /etc/systemd/system/asterisk.service.d/asr-resource-priority.conf <<'EOF'
[Service]
OOMScoreAdjust=-750
Nice=-5
EOF
  # Timed Global Bans must lift on time even when nobody has the dashboard
  # open (#179); the dashboard poll was the only host-side expiry trigger.
  cat > /etc/systemd/system/allscan-reimagined-global-ban-expire.service <<'EOF'
[Unit]
Description=Expire timed AllScan Reimagined Global Bans
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/allscan-reimagined-global-ban expire --actor system
TimeoutStartSec=180
Nice=10
EOF
  cat > /etc/systemd/system/allscan-reimagined-global-ban-expire.timer <<'EOF'
[Unit]
Description=Expire timed ASR Global Bans every minute
[Timer]
OnCalendar=minutely
AccuracySec=5s
Persistent=true
[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable --now allscan-reimagined-node-diagnostics.timer >/dev/null 2>&1 || true
  systemctl enable --now allscan-reimagined-post-reboot-health.timer >/dev/null 2>&1 || true
  systemctl enable --now allscan-reimagined-version-drift.timer >/dev/null 2>&1 || true
  systemctl enable allscan-reimagined-global-ban-expire.timer >/dev/null 2>&1 || true
  # Reapply can replace this unit while an older timer remains active but
  # elapsed. Enabling it again does not schedule a new monotonic deadline.
  systemctl restart allscan-reimagined-global-ban-expire.timer >/dev/null 2>&1 || true
fi

if command -v apache2ctl >/dev/null 2>&1; then
  python3 "$MASTER_DIR/scripts/asr-apache-listeners.py" capture
  # #570/#557: a node published with Tailscale Serve reaches Apache over
  # loopback HTTP. Trust only this node's own Serve name for same-origin
  # checks (settings, rollback). Never fails the install.
  if command -v tailscale >/dev/null 2>&1; then
    python3 "$MASTER_DIR/scripts/asr-apache-listeners.py" trust-tailscale-serve || true
  fi
  # Size prefork to physical RAM so Apache cannot crowd out Asterisk on
  # small nodes. Keep larger-machine capacity, and preserve administrator
  # overrides only when they fit within the selected RAM profile.
  APACHE_TOTAL_KB=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
  APACHE_WORKERS=10
  APACHE_MAX_CONNECTIONS=200
  if [ "${APACHE_TOTAL_KB:-0}" -ge 1800000 ]; then
    APACHE_WORKERS=20
    APACHE_MAX_CONNECTIONS=500
  fi
  if [ "${APACHE_TOTAL_KB:-0}" -ge 3800000 ]; then
    APACHE_WORKERS=32
    APACHE_MAX_CONNECTIONS=500
  fi
  while IFS= read -r APACHE_CONF; do
    [ -r "$APACHE_CONF" ] || continue
    APACHE_EXISTING=$(awk 'tolower($1)=="maxrequestworkers" && $2 ~ /^[0-9]+$/ { if ($2>m) m=$2 } END { print m+0 }' "$APACHE_CONF")
    if [ "${APACHE_EXISTING:-0}" -gt "$APACHE_WORKERS" ] && [ "${APACHE_TOTAL_KB:-0}" -ge 1800000 ]; then APACHE_WORKERS=$APACHE_EXISTING; fi
  done < <(find /etc/apache2 -type f \( -name '*.conf' -o -name '*.load' \) -print 2>/dev/null)
  cat > /etc/apache2/conf-available/allscan-reimagined.conf <<EOF
ServerTokens Prod
ServerSignature Off

<Directory "$ALLSCAN_DIR">
    Options -Indexes
</Directory>

<Directory "$ALLSCAN_DIR/include">
    Require all denied
</Directory>

<Directory "$ALLSCAN_DIR/astapi">
    Require all denied
    <FilesMatch "^(server|cmd|connect)\\.php$">
        Require all granted
    </FilesMatch>
</Directory>

<Directory "$ALLSCAN_DIR/_tools">
    Require all denied
</Directory>

<Directory "$ALLSCAN_DIR/asr-user-content">
    Options -Indexes
    <FilesMatch "\\.php$">
        Require all denied
    </FilesMatch>
</Directory>

<Directory "$ALLSCAN_DIR">
    <FilesMatch "(^\\.|\\.(bak|old|orig|save|sql|sqlite|db|key|pem|log|zip|tar|gz)$)">
        Require all denied
    </FilesMatch>
</Directory>

<IfModule mod_headers.c>
    <Location "/asr">
        Header always set X-Content-Type-Options "nosniff"
        Header always set Referrer-Policy "same-origin"
        Header always set X-Frame-Options "SAMEORIGIN"
        Header onsuccess unset Referrer-Policy
        Header onsuccess unset X-Frame-Options
        Header always set Permissions-Policy "camera=(), microphone=(), geolocation=()"
        Header always set X-Robots-Tag "noindex, nofollow"
    </Location>
</IfModule>

<IfModule mod_deflate.c>
    AddOutputFilterByType DEFLATE text/html text/plain text/css application/javascript application/json image/svg+xml
</IfModule>

<IfModule mod_headers.c>
    <FilesMatch "^(index\.html|asr-api\.php)$">
        Header always set Cache-Control "no-store, max-age=0"
        Header always set Pragma "no-cache"
        Header always set Expires "0"
    </FilesMatch>
    <FilesMatch "^index-[A-Za-z0-9_-]+\.(css|js)$">
        Header set Cache-Control "public, max-age=31536000, immutable"
    </FilesMatch>
    <FilesMatch "\.(png|gif|svg|webp)$">
        Header set Cache-Control "public, max-age=604800"
    </FilesMatch>
</IfModule>

<IfModule mpm_prefork_module>
    StartServers 2
    MinSpareServers 2
    MaxSpareServers 5
    MaxRequestWorkers $APACHE_WORKERS
    MaxConnectionsPerChild $APACHE_MAX_CONNECTIONS
</IfModule>

<IfModule mod_php.c>
    php_admin_value session.cookie_httponly 1
    php_admin_value session.cookie_samesite Strict
    php_admin_value session.use_strict_mode 1
</IfModule>
EOF
  a2enmod headers deflate >/dev/null
  a2enconf allscan-reimagined >/dev/null
  # Rollback runs this newer reapply against an older tree whose helper may
  # not know this subcommand yet; skip it there.
  if grep -q 'configure-polling-logs' "$MASTER_DIR/scripts/asr-apache-listeners.py"; then
    python3 "$MASTER_DIR/scripts/asr-apache-listeners.py" configure-polling-logs
  fi
  apache2ctl configtest
  # A graceful reload leaves long-lived PHP/SSE workers running with the
  # previous release code and shared-cache schema. Fully replace those
  # workers after the new web tree and Apache policy are in place. An
  # immediate (non-graceful) Apache restart does that while keeping the port
  # open; a service stop waits on busy workers and can refuse dashboards for
  # a minute in the middle of an update.
  if ! { systemctl is-active --quiet apache2 && apache2ctl -k restart; }; then
    systemctl restart apache2
  fi
fi

if [ "$BRIDGE_LIFECYCLE_FAILED" = "1" ]; then
  echo "AllScan Reimagined was reapplied, but deleted-bridge cleanup is incomplete. Review /run/allscan-reimagined/bridge-lifecycle.json." >&2
  exit 1
fi
if [ "$STARTUP_BRIDGE_SUMMARY_FAILED" = "1" ]; then
  echo "AllScan Reimagined was reapplied, but the optional startup bridge summary is not ready." >&2
  exit 1
fi
echo "AllScan Reimagined interface and security protections are active."
