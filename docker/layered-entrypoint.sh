#!/bin/sh
set -eu

ALLSCAN_REPO_URL="${ALLSCAN_REPO_URL:-https://github.com/davidgsd/AllScan.git}"
ALLSCAN_REPO_REF="${ALLSCAN_REPO_REF:-main}"
ASR_NODE_NUMBER="${ASR_NODE_NUMBER:-641890}"
ASR_CALLSIGN="${ASR_CALLSIGN:-ASL3}"
ASR_AMI_HOST="${ASR_AMI_HOST:-allstarlink3}"
ASR_AMI_PORT="${ASR_AMI_PORT:-5038}"
ASR_AMI_USER="${ASR_AMI_USER:-admin}"
ASR_AMI_PASS="${ASR_AMI_PASS:-}"
ASR_REQUIRE_LOGIN="${ASR_REQUIRE_LOGIN:-0}"
ASR_UPDATE_MODE="${ASR_UPDATE_MODE:-native}"

case "$ASR_UPDATE_MODE" in
  native|external|container) ;;
  *) echo "ASR_UPDATE_MODE must be native, external, or container" >&2; exit 1 ;;
esac
export ASR_UPDATE_MODE

# This startup-selected value is authoritative even when later Settings
# reapply runs through sudo with a sanitized environment. Keep it outside
# writable web/config volumes; never source it as shell code.
UPDATE_MODE_DIR=/run/allscan-reimagined-startup
install -d -o root -g root -m 755 "$UPDATE_MODE_DIR"
test ! -L "$UPDATE_MODE_DIR" && [ "$(stat -c '%u:%a' "$UPDATE_MODE_DIR")" = '0:755' ] || exit 1
mode_tmp=$(mktemp "$UPDATE_MODE_DIR/.update-mode.XXXXXX")
printf '%s\n' "$ASR_UPDATE_MODE" > "$mode_tmp"
chmod 644 "$mode_tmp"
mv -fT "$mode_tmp" "$UPDATE_MODE_DIR/update-mode"

# Tailscale Serve (or another HTTPS proxy) reaches this container through the
# Docker gateway; trust exactly that address and the configured host names so
# Settings forms pass their same-origin check. Never fatal.
python3 /opt/asr-source/scripts/asr-docker-trust-proxy.py || true

ASR_AMI_HOST_CFG="$ASR_AMI_HOST"
if ! printf '%s' "$ASR_AMI_HOST_CFG" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$'; then
  RESOLVED_AMI_HOST="$(getent hosts "$ASR_AMI_HOST_CFG" 2>/dev/null | awk 'NR==1 {print $1}')"
  if [ -n "$RESOLVED_AMI_HOST" ]; then
    ASR_AMI_HOST_CFG="$RESOLVED_AMI_HOST"
  fi
fi

WEB_ROOT=/var/www/html
STOCK_DIR="$WEB_ROOT/allscan"
ASR_DIR="$WEB_ROOT/asr"
UPSTREAM_CACHE=/opt/upstream-allscan

if [ "${ASR_PACKAGED_ALLSCAN:-0}" = "1" ]; then
  PACKAGED_MANIFEST=/opt/asr-source/stock-allscan.json
  test -f "$PACKAGED_MANIFEST" || { echo "Packaged AllScan manifest is missing." >&2; exit 1; }
  ALLSCAN_REPO_REF="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' "$PACKAGED_MANIFEST")"
  case "$ALLSCAN_REPO_REF" in
    *[!0-9a-f]*|'') echo "Packaged AllScan commit is invalid." >&2; exit 1 ;;
  esac
  [ "${#ALLSCAN_REPO_REF}" -eq 40 ] || { echo "Packaged AllScan commit is invalid." >&2; exit 1; }
  test -d "$UPSTREAM_CACHE/.git" \
    && test "$(git -C "$UPSTREAM_CACHE" rev-parse HEAD)" = "$ALLSCAN_REPO_REF" \
    || { echo "Packaged AllScan source does not match its verified commit." >&2; exit 1; }
fi

if [ -z "$ASR_AMI_PASS" ]; then
  echo "ASR_AMI_PASS must be set in .env" >&2
  exit 1
fi

if [ "${ASR_PACKAGED_ALLSCAN:-0}" != "1" ] && [ ! -d "$UPSTREAM_CACHE/.git" ]; then
  rm -rf "$UPSTREAM_CACHE"
  git init -q "$UPSTREAM_CACHE"
  git -C "$UPSTREAM_CACHE" remote add origin "$ALLSCAN_REPO_URL"
fi
if [ "${ASR_PACKAGED_ALLSCAN:-0}" != "1" ]; then
  git -C "$UPSTREAM_CACHE" fetch --depth 1 origin "$ALLSCAN_REPO_REF"
  git -C "$UPSTREAM_CACHE" checkout --detach --force FETCH_HEAD
fi

# Refuse a stale or mixed frontend before any live web-tree changes.
python3 /opt/asr-source/scripts/asr-frontend-lock.py verify /opt/asr-source/frontend-manifest.json /opt/asr-ui-dist
mkdir -p "$STOCK_DIR" "$ASR_DIR"
# Capture persistent web-volume Favorites before either rsync can replace them.
# The snapshots live on the separate ASR state volume and are not auto-selected.
for favorites_root in "$STOCK_DIR" "$ASR_DIR"; do
  python3 /opt/asr-source/scripts/asr-favorites-source.py --capture-legacy \
    --stock-favorites "$favorites_root/favorites.ini" \
    --migration-dir /var/lib/allscan-reimagined/migrations
done
RUNTIME_EXCLUDES="--exclude=bridge-live.json --exclude=connected-clients.json --exclude=asr-connected-clients.json --exclude=zello-talkers.json --exclude=zello-relay.json --exclude=zello-status-data.json"
# These bounded runtime artifacts are produced in the persistent shared web
# volume. An upstream refresh or container recreation must not erase completed
# bridge activity before the dashboard can consume it.
# shellcheck disable=SC2086
rsync -a --delete --exclude=.git $RUNTIME_EXCLUDES "$UPSTREAM_CACHE/" "$STOCK_DIR/"
# User-uploaded ASR assets live in the persistent web volume. Exclude them
# from the stock-tree refresh so container starts/recreates cannot delete them.
# shellcheck disable=SC2086
rsync -a --delete --exclude=asr-user-content $RUNTIME_EXCLUDES "$STOCK_DIR/" "$ASR_DIR/"

# The php:apache image sets DirectoryIndex to "index.php index.html".  Since
# /asr is layered over stock AllScan, both files exist there; without this
# path-local override Apache silently serves stock index.php instead of the
# Vite application.  Keep explicit PHP endpoints (including /asr/user/) intact
# while making the React build the dashboard entry point.
cat > "$ASR_DIR/.htaccess" <<'EOF'
DirectoryIndex index.html index.php
<IfModule mod_headers.c>
  <FilesMatch "^(index\.html|asr-api\.php)$">
    Header always set Cache-Control "no-store, max-age=0"
    Header always set Pragma "no-cache"
    Header always set Expires "0"
  </FilesMatch>
  <FilesMatch "^index-[A-Za-z0-9_-]+\.(css|js)$">
    Header set Cache-Control "public, max-age=31536000, immutable"
  </FilesMatch>
</IfModule>
EOF

# Route bare host requests to ASR UI instead of Apache's empty web-root 403.
cat > "$WEB_ROOT/index.php" <<'EOF'
<?php
header('Location: /asr/');
exit;
EOF

# Place built frontend assets without deleting backend runtime files.
rsync -a /opt/asr-ui-dist/ "$ASR_DIR/"
python3 /opt/asr-source/scripts/asr-frontend-lock.py verify /opt/asr-source/frontend-manifest.json "$ASR_DIR"
BACKEND_VERSION="$(sed -n 's/^\$AllScanVersion = "\([^"]*\)";.*/\1/p' \
  "$STOCK_DIR/include/common.php" | head -1)"
COMPAT_DIR="/opt/asr-source/compat/allscan-${BACKEND_VERSION:-unknown}"
if [ ! -d "$COMPAT_DIR" ]; then
  echo "No exact ASR compatibility layer exists for AllScan ${BACKEND_VERSION:-unknown}." >&2
  exit 1
fi
rsync -a "$COMPAT_DIR/" "$ASR_DIR/"
cp /opt/asr-source/asr-api.php "$ASR_DIR/asr-api.php"
install -d -o root -g root -m 755 "$ASR_DIR/js"
install -o root -g root -m 644 /opt/asr-source/public/js/asr-settings-modern.js "$ASR_DIR/js/asr-settings-modern.js"
install -o root -g root -m 644 /opt/asr-source/public/js/asr-backup-transport.js "$ASR_DIR/js/asr-backup-transport.js"

install -d -o www-data -g www-data -m 775 "$ASR_DIR/asr-user-content"
if [ ! -f "$ASR_DIR/asr-user-content/header-logo.png" ] \
  && [ -f /opt/asr-source/personalization/header-logo.png ]; then
  install -o www-data -g www-data -m 664 \
    /opt/asr-source/personalization/header-logo.png \
    "$ASR_DIR/asr-user-content/header-logo.png"
fi
if [ -f "$STOCK_DIR/js/main.js" ]; then
  cp "$STOCK_DIR/js/main.js" "$ASR_DIR/js/main.js"
fi
if [ -f "$STOCK_DIR/include/apiInit.php" ]; then
  cp "$STOCK_DIR/include/apiInit.php" "$ASR_DIR/include/apiInit.php"
fi

if [ -f "$ASR_DIR/astapi/server.php" ]; then
  sed -i "s#require_once('../include/apiInit.php');#require_once(__DIR__ . '/../include/apiInit.php');#" "$ASR_DIR/astapi/server.php"
  sed -i "s#require_once('AMI.php');#require_once(__DIR__ . '/AMI.php');#" "$ASR_DIR/astapi/server.php"
  sed -i "s#require_once('nodeInfo.php');#require_once(__DIR__ . '/nodeInfo.php');#" "$ASR_DIR/astapi/server.php"
  sed -i "s#require_once(__DIR__ . '/asrEchoLink.php');#require_once(__DIR__ . '/asrEchoLink.php');#" "$ASR_DIR/astapi/server.php"
fi

# Upstream v1.01 user form unsets $newUser and later returns it, which emits
# warnings on successful add/edit and breaks subsequent header redirects.
for USER_INDEX in "$STOCK_DIR/user/index.php" "$ASR_DIR/user/index.php"; do
  if [ -f "$USER_INDEX" ]; then
    sed -i 's/unset(\$newUser);/\$newUser = null;/g' "$USER_INDEX"
  fi
done

# Stock AllScan v1.02 makes $parms optional before two required by-reference
# arguments. PHP 8.3 reports that declaration as deprecated on every stats
# request. All callers already pass the argument, so making it explicitly
# required preserves behavior and keeps both installations warning-free.
for STATS_FILE in "$STOCK_DIR/stats/stats.php" "$ASR_DIR/stats/stats.php"; do
  if [ -f "$STATS_FILE" ]; then
    sed -i 's/function doWebRequest($url, $parms=null, &$error, &$retcode)/function doWebRequest($url, $parms, \&$error, \&$retcode)/' "$STATS_FILE"
  fi
done

# AllScan v1.02 passes the optional defaults (null) into these helpers. PHP
# 8.1+ deprecates strlen(null), so guard the two nullable values explicitly.
for HTML_FILE in "$STOCK_DIR/include/Html.php" "$ASR_DIR/include/Html.php"; do
  if [ -f "$HTML_FILE" ]; then
    sed -i 's/if(strlen(\$val) > \$size)/if(\$val !== null \&\& strlen(\$val) > \$size)/' "$HTML_FILE"
    sed -i 's/if(strlen(\$class))/if(\$class !== null \&\& strlen(\$class))/' "$HTML_FILE"
  fi
done

for MAIN_INDEX in "$STOCK_DIR/index.php" "$ASR_DIR/index.php"; do
  if [ -f "$MAIN_INDEX" ]; then
    perl -0777 -i -pe 's/\$msg\[\]\s*=\s*"User: \$user->name, IP: \$user->ip_addr";/\$msg[] = ((isset(\$user) \&\& is_object(\$user)) ? "User: " . (\$user->name ?? "unknown") . ", IP: " . (\$user->ip_addr ?? "unknown") : "User: anonymous");/g' "$MAIN_INDEX"
    sed -i 's/\$nodeNum/\$node/g' "$MAIN_INDEX"
    sed -i 's#list(\$x, \$call, \$desc, \$loc) = \$astdb\[\$node\];#list(\$x, \$call, \$desc, \$loc) = array_key_exists(\$node, \$astdb) ? \$astdb[\$node] : [\$node, "Node", "Not in ASL DB", (string)\$node];#g' "$MAIN_INDEX"
  fi
done

for COMMON_FILE in "$STOCK_DIR/include/common.php" "$ASR_DIR/include/common.php"; do
  if [ -f "$COMMON_FILE" ]; then
    sed -i '/\$html->a("\$urlbase\/user\/settings\//a\
				$html->a("$urlbase/asr-settings/", null, '\''Themes'\''),' "$COMMON_FILE"
    sed -i "s/return '--';/return '--°F \/ --°C';/" "$COMMON_FILE"
  fi
done

if [ -f "$ASR_DIR/index.php" ]; then
  sed -i 's/if((\$ct = cpuTemp()))/if(false \&\& (\$ct = cpuTemp()))/' "$ASR_DIR/index.php"
fi

mkdir -p /etc/allscan /etc/allscan-reimagined /etc/asterisk
mkdir -p /var/log/asterisk

if [ ! -f /etc/allscan/allscan.db ] && [ ! -L /etc/allscan/allscan.db ]; then
  sqlite3 /etc/allscan/allscan.db <<'SQL'
CREATE TABLE IF NOT EXISTS user (
  user_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  hash TEXT NOT NULL,
  email TEXT,
  location TEXT,
  nodenums TEXT,
  permission INTEGER NOT NULL DEFAULT 1,
  timezone_id INTEGER NOT NULL DEFAULT 0,
  last_login INTEGER,
  last_ip_addr TEXT
);
CREATE TABLE IF NOT EXISTS cfg (
  cfg_id INTEGER PRIMARY KEY,
  val TEXT NOT NULL,
  updated INTEGER NOT NULL
);
SQL
fi

# Seed personalization only on a fresh persistent volume. Existing user edits win.
if [ ! -f /etc/allscan/favorites.ini ] && [ ! -L /etc/allscan/favorites.ini ]; then
  if [ -f /opt/asr-source/personalization/favorites.ini ]; then
    install -o www-data -g www-data -m 664 /opt/asr-source/personalization/favorites.ini /etc/allscan/favorites.ini
  else
    printf '[general]\n' > /etc/allscan/favorites.ini
    chown www-data:www-data /etc/allscan/favorites.ini
    chmod 664 /etc/allscan/favorites.ini
  fi
fi
# Both PHP interfaces must resolve the same persistent primary, including an
# intentionally empty one. Preserve other database configuration and login policy.
python3 /opt/asr-source/scripts/asr-favorites-source.py --apply \
  --database /etc/allscan/allscan.db --canonical /etc/allscan/favorites.ini \
  --stock-favorites "$STOCK_DIR/favorites.ini" \
  --migration-dir /var/lib/allscan-reimagined/migrations
if [ ! -f /etc/allscan/asdb.txt ]; then
  if [ -f /opt/asr-source/personalization/asdb.txt ]; then
    install -o www-data -g www-data -m 664 /opt/asr-source/personalization/asdb.txt /etc/allscan/asdb.txt
  else
    install -o www-data -g www-data -m 664 /dev/null /etc/allscan/asdb.txt
  fi
fi
if [ ! -s /etc/allscan-reimagined/config.json ]; then
  install -o www-data -g www-data -m 664 /opt/asr-source/personalization/config.seed.json /etc/allscan-reimagined/config.json
fi

cat > /etc/asterisk/rpt.conf <<EOF
[$ASR_NODE_NUMBER]
(node-main)
EOF

cat > /etc/asterisk/manager.conf <<EOF
[general]
enabled = yes
port = $ASR_AMI_PORT
bindaddr = $ASR_AMI_HOST_CFG

[$ASR_AMI_USER]
secret = $ASR_AMI_PASS
read = all,system,call,log,verbose,command,agent,user,config
write = all,system,call,log,verbose,command,agent,user,config
EOF

cat > /usr/local/etc/php/conf.d/allscan-include-path.ini <<EOF
include_path=".:/usr/local/lib/php:/var/www/html/asr/include:/var/www/html/allscan/include"
EOF

# Do not change ownership of private root-created recovery rollback files
# on restart; an empty rollback is trusted only with its original metadata.
find /etc/allscan -name 'favorites*.ini.asr-backup-*' -prune -o -exec chown -h www-data:www-data {} +
chown -R www-data:www-data /etc/allscan-reimagined "$ASR_DIR" "$STOCK_DIR"
# These persistent directories are web-writable; never follow a link there.
find /etc/allscan/favorites.ini /etc/allscan/allscan.db /etc/allscan-reimagined/config.json \
  -maxdepth 0 -type f -exec chmod 664 {} + 2>/dev/null || true
# Do not place a root-managed key in the web-owned persistent Settings tree.
BACKUP_TRANSPORT_DIR=/etc/allscan-reimagined-backup-transport
BACKUP_TRANSPORT_KEY="$BACKUP_TRANSPORT_DIR/key.pem"
if [ -e "$BACKUP_TRANSPORT_DIR" ] || [ -L "$BACKUP_TRANSPORT_DIR" ]; then
  [ -d "$BACKUP_TRANSPORT_DIR" ] && [ ! -L "$BACKUP_TRANSPORT_DIR" ] \
    && [ "$(stat -c '%u:%a' "$BACKUP_TRANSPORT_DIR")" = "0:750" ] \
    || { echo "Unsafe browser backup transport directory." >&2; exit 1; }
else
  install -d -o root -g www-data -m 750 "$BACKUP_TRANSPORT_DIR"
fi
if [ -L "$BACKUP_TRANSPORT_KEY" ] || { [ -e "$BACKUP_TRANSPORT_KEY" ] && [ ! -f "$BACKUP_TRANSPORT_KEY" ]; }; then
  echo "Unsafe browser backup transport key path." >&2
  exit 1
fi
if [ -f "$BACKUP_TRANSPORT_KEY" ]; then
  [ "$(stat -c '%u:%a:%h' "$BACKUP_TRANSPORT_KEY")" = "0:640:1" ] \
    || { echo "Unsafe browser backup transport key metadata." >&2; exit 1; }
else
  (umask 077; openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$BACKUP_TRANSPORT_KEY" >/dev/null 2>&1) \
    || { echo "Could not create browser backup transport key." >&2; exit 1; }
fi
chown root:www-data "$BACKUP_TRANSPORT_KEY"
chmod 640 "$BACKUP_TRANSPORT_KEY"
openssl pkey -in "$BACKUP_TRANSPORT_KEY" -check -noout >/dev/null 2>&1 \
  || { echo "Invalid browser backup transport key." >&2; exit 1; }

# All web entry points use the database maintained by the ASL3 updater. The
# directory bind mount (not a single-file bind) follows the updater's atomic
# file replacements without stale-inode problems.
install -o root -g root -m 755 /opt/asr-source/scripts/asr-node-db-link.sh /usr/local/sbin/allscan-reimagined-node-db-link
/usr/local/sbin/allscan-reimagined-node-db-link

# Install and validate the privileged helpers used by Settings and bridge
# controls.  This is the Docker equivalent of the native systemd reapply unit.
/usr/local/sbin/allscan-reimagined-docker-reapply

# Check qualified frontend bytes continuously and repair only HTML/JS/CSS.
# Web-user privileges prevent the monitor from writing root-owned authority.
runuser -u www-data -- python3 /opt/asr-source/scripts/asr-docker-frontend-monitor.py &

# Keep bridge evidence current in Docker just as the native systemd service does.
# The collector is read-only with respect to bridge runtimes and writes only its
# private status snapshot under /run.
/usr/local/sbin/allscan-reimagined-standard-bridge-status --watch &

# Expire temporary global bans promptly. The helper serializes this worker
# with administrator requests and updates every supported backend atomically.
(
  while :; do
    /usr/local/sbin/allscan-reimagined-global-ban expire >/dev/null 2>&1 || true
    sleep 15
  done
) &

# TGIF does not expose a public connected-client feed. Keep the persistent
# listener running for the signed-in node session, as native hosts do, so
# client connects and disconnects are journaled (a snapshot-only refresh never
# sees a transition). It waits quietly until a TGIF sign-in exists.
(
  while :; do
    /usr/local/sbin/allscan-reimagined-tgif-user-session monitor-all || true
    sleep 15
  done
) &

# Run the same ASR collector without requiring an open browser.
(
  while :; do
    runuser -u www-data -- php "$ASR_DIR/astapi/server.php" --asr-collector || true
    sleep 5
  done
) &

echo "Layered install ready: stock at /allscan and ASR overlay at /asr"

exec "$@"
