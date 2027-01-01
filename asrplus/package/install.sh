#!/bin/sh
# Install (or with --remove, uninstall) the ASRPlus test package on an ASR node.
# Installing turns nothing on. Run `sudo asrplus create` or `sudo asrplus join` next.
# --docker: for a node where ASR runs in Docker (ASR's container profile must
# exist). Installs on the host only, as a member: no page in ASR's web folder,
# no web sudo rule. ASRPlus reaches the containers only through fixed
# `docker exec` calls named in asrplus_runtime.py. Never picked automatically.
# --side-by-side: for a node that already runs its own ASRPlus. Installs the
# files and a second page at /asr/asrplus-next/, and no services; nothing that
# is already there is replaced. Then: sudo asrplus adopt scan
set -eu
here=$(cd "$(dirname "$0")" && pwd)
lib=/usr/local/lib/asrplus
# The page lives outside ASR's web folder (ASR replaces that folder on every
# update) and is linked in, because ASR's sign-in only reaches /asr/ pages.
# ASR's own updater keeps this link; asrplus-status.service restores it too.
web=/var/www/html/asrplus
link=/var/www/html/asr/asrplus
side=/var/www/html/asr/asrplus-next
# Docker nodes are not supported yet. Say so plainly and change nothing.
# ASRPLUS_ROOT is only for the offline tests (sudo drops it).
docker_node() {
  r=${ASRPLUS_ROOT:-}
  if [ -e "$r/.dockerenv" ] || [ -e "$r/run/.containerenv" ]; then
    echo "This is running inside a container. ASRPlus is not supported in Docker or other containers yet." >&2
    return 0
  fi
  if [ -e "$r/etc/allscan-reimagined/container-provisioning.json" ]; then
    echo "This node runs ASR in Docker. ASRPlus does not support Docker nodes yet, except as a network member: install with --docker for that." >&2
    return 0
  fi
  if [ ! -d "$r/var/www/html/asr" ] && [ ! -e "$r/usr/sbin/asterisk" ] && command -v docker >/dev/null 2>&1; then
    echo "ASR and AllStarLink are not installed directly on this machine; they may be running in Docker. ASRPlus does not support Docker nodes yet." >&2
    return 0
  fi
  return 1
}
runtime_py() {
  for file in "$here/lib/asrplus_runtime.py" "$here/../common/asrplus_runtime.py"; do
    if [ -f "$file" ]; then echo "$file"; return 0; fi
  done
  return 1
}
case "${1:-}" in
  --remove|--upgrade) ;;
  --docker)
    r=${ASRPLUS_ROOT:-}
    if [ -e "$r/.dockerenv" ] || [ -e "$r/run/.containerenv" ]; then
      echo "This is running inside a container. Run the ASRPlus installer on the Docker host, not inside a container. Nothing was changed." >&2
      exit 1
    fi
    py=$(runtime_py) || { echo "This package is incomplete (asrplus_runtime.py is missing). Nothing was changed." >&2; exit 1; }
    if ! python3 -I "$py" check-docker >&2; then
      echo "Nothing was changed. --docker is only for nodes where ASR runs in Docker and ASR's container profile is set up." >&2
      exit 1
    fi ;;
  *) if docker_node; then
       echo "Nothing was changed. ASR keeps working as before. ASRPlus can be installed on nodes where ASR and AllStarLink are installed directly (not in Docker)." >&2
       exit 1
     fi ;;
esac

units="asrplus-agent.service asrplus-agent.timer asrplus-agent.path asrplus-bridge-broker.service asrplus-talker-watcher.service asrplus-status.service asrplus-report-recorder.service asrplus-puller.service asrplus-update-manager.service asrplus-update-manager.timer asrplus-capacityd.service asrplus-capacity-apply.service asrplus-capacity-apply.timer asrplus-idle.service asrplus-idle.timer asrplus-alerts.service asrplus-alerts.timer asrplus-echolink-logging.service asrplus-settings-backup.service asrplus-settings-backup.timer asrplus-settings-backup-upload.service asrplus-full-backup.service asrplus-schedules-apply.service asrplus-schedules-resume.service asrplus-schedules-resume.timer"
tools="asrplus asrplus-agent asrplus-bridge-broker asrplus-control asrplus-remote-endpoint asrplus-status asrplus-report-recorder asrplus-update-manager asrplus-capacity asrplus-capacityd asrplus-bans asrplus-alerts asrplus-branding asrplus-fast asrplus-dtmf asrplus-assist asrplus-backups asrplus-favorites asrplus-schedules"

[ "$(id -u)" -eq 0 ] || { echo "Run this with sudo." >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is missing." >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is needed." >&2; exit 1; }

# Run by ASR's installer after every ASR update: update an ASRPlus this
# package installed, with a backup and automatic restore. Never installs.
if [ "${1:-}" = "--upgrade" ]; then
  exec python3 "$here/upgrade.py" "$here"
fi

install_mode=normal
[ "${1:-}" = "--side-by-side" ] && install_mode=side
[ "${1:-}" = "--docker" ] && install_mode=docker

# Never replace an ASRPlus that was set up some other way.
[ "$install_mode" = side ] || [ "${1:-}" = "--remove" ] || for tool in $tools; do
  target=/usr/local/sbin/$tool
  if [ -e "$target" ] && [ "$(readlink "$target" 2>/dev/null)" != "$lib/$tool" ]; then
    echo "$target already exists and was not installed by this package. Stopping." >&2
    exit 1
  fi
done

if [ "${1:-}" = "--remove" ]; then
  if [ -f /var/lib/asrplus-capacity-apply/state.json ] && ! grep -q '"phase": "off"' /var/lib/asrplus-capacity-apply/state.json; then
    echo "The capacity limit is still installed here. Turn it off for this node on the master and restart Asterisk, then run this again." >&2
    exit 1
  fi
  if [ -f /etc/asrplus/role ] || [ -f /etc/asrplus/adopted.json ]; then
    echo "ASRPlus is still set up here. Run: sudo asrplus off --yes  (or: sudo asrplus adopt rollback --yes), then run this again" >&2
    exit 1
  fi
  # A failed/partial off must not remove a service that still owns logging.
  if cmp -s /etc/systemd/system/asrplus-echolink-logging.service "$lib/systemd/asrplus-echolink-logging.service" &&
     { systemctl is-active --quiet asrplus-echolink-logging.service || systemctl is-enabled --quiet asrplus-echolink-logging.service; }; then
    echo "Turn EchoLink identity logging off first: sudo asrplus echolink-logging off" >&2; exit 1
  fi
  # Nothing would end a timed pause once the package is gone.
  if [ -f /var/lib/asrplus-schedules/until.json ]; then
    echo "A schedule or timer is paused for a set time. Resume it first: sudo asrplus-schedules resume-all, then run this again" >&2; exit 1
  fi
  # Remove only what this package put here; an existing ASRPlus of the same names stays.
  for unit in $units; do
    if cmp -s "/etc/systemd/system/$unit" "$here/systemd/$unit"; then
      systemctl disable --now "$unit" >/dev/null 2>&1 || true; rm -f "/etc/systemd/system/$unit"
    fi
  done
  systemctl daemon-reload
  for tool in $tools; do
    if [ "$(readlink "/usr/local/sbin/$tool" 2>/dev/null)" = "$lib/$tool" ]; then rm -f "/usr/local/sbin/$tool"; fi
  done
  for route in "$link" "$side"; do
    if [ -L "$route" ] && [ "$(readlink "$route")" = "$web" ]; then rm -f "$route"; fi
  done
  if cmp -s /etc/sudoers.d/asrplus-web "$here/web/asrplus-web.sudoers"; then rm -f /etc/sudoers.d/asrplus-web; fi
  if [ -f "$web/.asrplus-package" ]; then rm -rf "$web"; fi
  had_lib=0; [ -d "$lib" ] && had_lib=1
  rm -rf "$lib" /etc/sudoers.d/asrplus-member
  # No network is set up here (checked above), so what is left in the ASRPlus
  # settings folders is stale state that a new network must not inherit.
  # Only files directly inside these three folders; nothing else is touched.
  if [ "$had_lib" = 1 ] || [ -f /etc/asrplus/runtime.json ]; then
    for dir in /etc/asrplus /etc/asrplus-capacity /etc/asrplus-idle; do
      [ -d "$dir" ] && [ ! -L "$dir" ] || continue
      find "$dir" -maxdepth 1 -type f -delete
      rmdir "$dir" 2>/dev/null || true
    done
  fi
  rm -f /etc/asrplus/runtime.json
  for unit in asrplus-capacity-apply asrplus-idle asrplus-settings-backup; do
    rm -f "/etc/systemd/system/$unit.service.d/asrplus-docker.conf"
    rmdir "/etc/systemd/system/$unit.service.d" 2>/dev/null || true
  done
  systemctl daemon-reload
  echo "ASRPlus is removed from this node."
  exit 0
fi

[ "$install_mode" = docker ] || [ -d /var/www/html/asr ] || { echo "ASR is not installed here (no /var/www/html/asr). Install ASR first." >&2; exit 1; }

# This optional service is new; never replace a locally managed unit of the same name.
echo_unit=asrplus-echolink-logging.service
if [ "$install_mode" != side ] && { [ -e "/etc/systemd/system/$echo_unit" ] || [ -L "/etc/systemd/system/$echo_unit" ]; }; then
  if [ -L "/etc/systemd/system/$echo_unit" ] || ! cmp -s "/etc/systemd/system/$echo_unit" "$lib/systemd/$echo_unit"; then
    echo "An existing EchoLink logging unit is not owned by this package. Stopping." >&2; exit 1
  fi
fi

install -d -m 0755 -o root -g root "$lib"
for file in "$here"/lib/*; do
  [ -f "$file" ] || continue
  case "$file" in *.py) mode=0644 ;; *) mode=0755 ;; esac
  install -m "$mode" -o root -g root "$file" "$lib/"
done
rm -rf "$lib/docs"
if [ -d "$here/lib/docs" ]; then
  cp -R "$here/lib/docs" "$lib/docs"
  chown -R root:root "$lib/docs"
  find "$lib/docs" -type d -exec chmod 0755 {} +
  find "$lib/docs" -type f -exec chmod 0644 {} +
fi
# Capacity-limit modules (one per supported ASL3 release); used only if the
# operator turns the capacity limit on for a node.
rm -rf "$lib/capacity-modules"
if [ -d "$here/lib/capacity-modules" ]; then
  cp -R "$here/lib/capacity-modules" "$lib/capacity-modules"
  chown -R root:root "$lib/capacity-modules"
  find "$lib/capacity-modules" -type d -exec chmod 0755 {} +
  find "$lib/capacity-modules" -type f -exec chmod 0644 {} +
fi
install -m 0644 -o root -g root "$here/VERSION" "$lib/VERSION"
sha256sum "$here/SHA256SUMS" | cut -d' ' -f1 > "$lib/PACKAGE-SHA256"
chmod 0644 "$lib/PACKAGE-SHA256"
# Adopt compares the units in place with these to tell the package's own apart.
install -d -m 0755 -o root -g root "$lib/systemd"
for unit in $units; do install -m 0644 -o root -g root "$here/systemd/$unit" "$lib/systemd/$unit"; done
if [ "$install_mode" = side ]; then
  # Only names nothing else uses; the setup tool is always reachable in $lib.
  for tool in $tools; do
    target=/usr/local/sbin/$tool
    if [ ! -e "$target" ] && [ ! -L "$target" ]; then ln -s "$lib/$tool" "$target"; fi
  done
else
  for tool in $tools; do ln -sfn "$lib/$tool" "/usr/local/sbin/$tool"; done
  for unit in $units; do install -m 0644 -o root -g root "$here/systemd/$unit" "/etc/systemd/system/$unit"; done
  install -d -m 0700 -o root -g root /var/lib/asrplus-settings-backup
  install -d -m 0755 -o root -g root /var/lib/asrplus-settings-backup-status
  systemctl daemon-reload
fi

if [ "$install_mode" = docker ]; then
  # Host only. ASR's web folder is a container volume that ASR's updater
  # checks against its manifest, so nothing is written there, and the web
  # container gets no sudo rule and never the Docker socket.
  python3 -I "$lib/asrplus_runtime.py" set-mode docker
  # The capacity limit and idle disconnect edit the Asterisk settings folder and read the
  # Compose file of the Asterisk container; on Docker hosts those often live under /home.
  for unit in asrplus-capacity-apply asrplus-idle; do
    install -d -m 0755 -o root -g root "/etc/systemd/system/$unit.service.d"
    printf '# ASRPlus on Docker: written by the ASRPlus installer.\n[Service]\nProtectHome=no\n' \
      > "/etc/systemd/system/$unit.service.d/asrplus-docker.conf"
  done
  # The settings backup only reads those folders (it never writes them), so /home stays read-only for it.
  install -d -m 0755 -o root -g root /etc/systemd/system/asrplus-settings-backup.service.d
  printf '# ASRPlus on Docker: written by the ASRPlus installer.\n[Service]\nProtectHome=read-only\n' \
    > /etc/systemd/system/asrplus-settings-backup.service.d/asrplus-docker.conf
  systemctl daemon-reload
  echo "ASRPlus $(cat "$here/VERSION") is installed on the Docker host and off (member only; no ASRPlus page on this node)."
  echo "Member node: sudo asrplus join --node <number> --address <this node's address>"
  exit 0
fi

# Ours: the marker, or (installs before 0.3.1) our own tool links.
if [ -e "$web" ] && [ ! -f "$web/.asrplus-package" ] \
    && [ "$(readlink /usr/local/sbin/asrplus-agent 2>/dev/null)" != "$lib/asrplus-agent" ]; then
  echo "$web already exists and is not this package's page. Stopping." >&2; exit 1
fi
install -d -m 0755 -o root -g root "$web"
install -m 0644 -o root -g root "$here/VERSION" "$web/.asrplus-package"
(cd "$here/web" && find . -type f ! -name '*.sudoers' ! -name '*.md' | while read -r file; do
  install -D -m 0644 -o root -g root "$file" "$web/$file"
done)
if [ "$install_mode" = side ]; then
  if [ -e "$side" ] && [ ! -L "$side" ]; then
    echo "$side already exists and is not this package's link. Stopping." >&2; exit 1
  fi
  ln -sfn "$web" "$side"
  if [ -e /etc/sudoers.d/asrplus-web ]; then
    echo "Kept the existing /etc/sudoers.d/asrplus-web."
    echo "ASRPlus $(cat "$here/VERSION") is installed side by side and off (page: /asr/asrplus-next/)."
    echo "Next: sudo $lib/asrplus adopt scan --profile <your profile>"
    exit 0
  fi
else
  if [ -e "$link" ] && [ ! -L "$link" ]; then
    echo "$link already exists and is not this package's link. Stopping." >&2; exit 1
  fi
  ln -sfn "$web" "$link"
fi
sudoers=$(mktemp)
cp "$here/web/asrplus-web.sudoers" "$sudoers"
if visudo -cf "$sudoers" >/dev/null; then
  install -m 0440 -o root -g root "$sudoers" /etc/sudoers.d/asrplus-web
else
  rm -f "$sudoers"; echo "The sudoers rule did not validate; not installed." >&2; exit 1
fi
rm -f "$sudoers"

if [ "$install_mode" = side ]; then
  echo "ASRPlus $(cat "$here/VERSION") is installed side by side and off (page: /asr/asrplus-next/)."
  echo "Next: sudo $lib/asrplus adopt scan --profile <your profile>"
  exit 0
fi
echo "ASRPlus $(cat "$here/VERSION") is installed and off."
echo "Controller node: sudo asrplus create --node <number> --name \"<network name>\""
echo "Member node:     sudo asrplus join --node <number> --address <this node's address>"
