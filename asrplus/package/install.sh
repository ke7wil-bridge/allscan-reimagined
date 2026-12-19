#!/bin/sh
# Install (or with --remove, uninstall) the ASRPlus test package on an ASR node.
# Installing turns nothing on. Run `sudo asrplus create` or `sudo asrplus join` next.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
lib=/usr/local/lib/asrplus
# The page lives outside ASR's web folder (ASR replaces that folder on every
# update) and is linked in, because ASR's sign-in only reaches /asr/ pages.
# ASR's own updater keeps this link; asrplus-status.service restores it too.
web=/var/www/html/asrplus
link=/var/www/html/asr/asrplus
units="asrplus-agent.service asrplus-agent.timer asrplus-agent.path asrplus-talker-watcher.service asrplus-status.service asrplus-report-recorder.service asrplus-puller.service"
tools="asrplus asrplus-agent asrplus-control asrplus-remote-endpoint asrplus-status asrplus-report-recorder"

[ "$(id -u)" -eq 0 ] || { echo "Run this with sudo." >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is missing." >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is needed." >&2; exit 1; }

# Run by ASR's installer after every ASR update: update an ASRPlus this
# package installed, with a backup and automatic restore. Never installs.
if [ "${1:-}" = "--upgrade" ]; then
  exec python3 "$here/upgrade.py" "$here"
fi

# Never replace an ASRPlus that was set up some other way.
for tool in $tools; do
  target=/usr/local/sbin/$tool
  if [ -e "$target" ] && [ "$(readlink "$target" 2>/dev/null)" != "$lib/$tool" ]; then
    echo "$target already exists and was not installed by this package. Stopping." >&2
    exit 1
  fi
done

if [ "${1:-}" = "--remove" ]; then
  if [ -f /etc/asrplus/role ]; then
    echo "ASRPlus is still set up here. Run: sudo asrplus off --yes  (then run this again)" >&2
    exit 1
  fi
  for unit in $units; do systemctl disable --now "$unit" >/dev/null 2>&1 || true; rm -f "/etc/systemd/system/$unit"; done
  systemctl daemon-reload
  for tool in $tools; do rm -f "/usr/local/sbin/$tool"; done
  [ -L "$link" ] && rm -f "$link"
  rm -rf "$lib" "$web" /etc/sudoers.d/asrplus-web /etc/sudoers.d/asrplus-member
  echo "ASRPlus is removed from this node."
  exit 0
fi

[ -d /var/www/html/asr ] || { echo "ASR is not installed here (no /var/www/html/asr). Install ASR first." >&2; exit 1; }

install -d -m 0755 -o root -g root "$lib"
for file in "$here"/lib/*; do
  case "$file" in *.py) mode=0644 ;; *) mode=0755 ;; esac
  install -m "$mode" -o root -g root "$file" "$lib/"
done
install -m 0644 -o root -g root "$here/VERSION" "$lib/VERSION"
sha256sum "$here/SHA256SUMS" | cut -d' ' -f1 > "$lib/PACKAGE-SHA256"
chmod 0644 "$lib/PACKAGE-SHA256"
for tool in $tools; do ln -sfn "$lib/$tool" "/usr/local/sbin/$tool"; done
for unit in $units; do install -m 0644 -o root -g root "$here/systemd/$unit" "/etc/systemd/system/$unit"; done
systemctl daemon-reload

install -d -m 0755 -o root -g root "$web"
(cd "$here/web" && find . -type f ! -name '*.sudoers' ! -name '*.md' | while read -r file; do
  install -D -m 0644 -o root -g root "$file" "$web/$file"
done)
if [ -e "$link" ] && [ ! -L "$link" ]; then
  echo "$link already exists and is not this package's link. Stopping." >&2; exit 1
fi
ln -sfn "$web" "$link"
sudoers=$(mktemp)
cp "$here/web/asrplus-web.sudoers" "$sudoers"
if visudo -cf "$sudoers" >/dev/null; then
  install -m 0440 -o root -g root "$sudoers" /etc/sudoers.d/asrplus-web
else
  rm -f "$sudoers"; echo "The sudoers rule did not validate; not installed." >&2; exit 1
fi
rm -f "$sudoers"

echo "ASRPlus $(cat "$here/VERSION") is installed and off."
echo "Controller node: sudo asrplus create --node <number> --name \"<network name>\""
echo "Member node:     sudo asrplus join --node <number> --address <this node's address>"
