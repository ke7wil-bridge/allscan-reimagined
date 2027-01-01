#!/bin/sh
# Brings the 641890 EchoLink identity service back after it fails (Josh, 2027-01-01).
# Intentional stops leave the unit inactive, not failed, and are left alone.
set -eu
U=allscan-reimagined-echolink-docker-641890.service
DIR=${ASR_ECHOLINK_DIR:-/etc/asr-talker-authority}
HOLD=${ASR_ECHOLINK_HOLD:-/var/lib/allscan-reimagined/container-updates/641890-authority-hold.json}
FLAG=$DIR/echolink-docker-service-641890-enabled
# Remembers a failure across a reboot, until the service is seen running again.
RETRY=$DIR/echolink-docker-service-641890-retry

case $(systemctl show "$U" --property=ActiveState --value) in
    failed) : > "$RETRY" ;;
    active) rm -f "$RETRY"; exit 0 ;;
    inactive) [ -e "$RETRY" ] || exit 0 ;;
    *) exit 0 ;;
esac
[ "$(systemctl is-enabled "$U")" = enabled ] || exit 0
[ ! -e "$HOLD" ] || exit 0
timeout 20 docker exec allstarlink3 /usr/sbin/asterisk -rx 'core show uptime' >/dev/null || exit 0
printf '1\n' > "$FLAG.new"
chmod 0644 "$FLAG.new"
mv -f "$FLAG.new" "$FLAG"
echo "EchoLink identity service had failed; starting it again"
systemctl reset-failed "$U" 2>/dev/null || true
systemctl start "$U"
