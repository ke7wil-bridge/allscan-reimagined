#!/bin/bash
# Root-only guest helper. Invoked exclusively through the controller's VM guard.
set -euo pipefail
export LC_ALL=C
mod=/usr/lib/x86_64-linux-gnu/asterisk/modules/app_rpt.so
conf=/etc/asterisk/rpt.conf
stage=$(dirname "$(realpath "$0")")
node=${2:?local node required}
action=${1:?action required}
# These are exclusively ASRPlus-owned paths. Require absence BEFORE installing;
# only then may cleanup remove test-owned residuals after successful uninstall.
paths=(
 /etc/asrplus /etc/asrplus-agent.json /etc/asrplus-capacity /etc/asrplus-idle
 /etc/allscan-reimagined/asrplus-network.json /etc/allscan-reimagined/asrplus-dashboard.json
 /etc/sudoers.d/asrplus-member /etc/sudoers.d/asrplus-web
 /usr/local/lib/asrplus /var/www/html/asrplus /var/www/html/asr/asrplus /var/www/html/asr/asrplus-next
 /var/lib/asrplus /var/lib/asrplus-agent /var/lib/asrplus-ssh /var/lib/asrplus-adopt
 /var/lib/asrplus-capacity /var/lib/private/asrplus-capacity /var/lib/asrplus-capacity-apply
 /var/lib/asrplus-idle /var/lib/asterisk/sounds/asrplus
 /run/asrplus /run/asrplus-ban /run/asrplus-capacity /run/asrplus-idle
 /run/allscan-reimagined/asrplus-status.json /run/allscan-reimagined/.asrplus-status-writer.lock
 /var/log/asrplus-command-integrity.jsonl /var/log/asrplus-control.jsonl
 /var/log/asrplus-link-timing.jsonl /var/log/asrplus-idle
 "$mod.asrplus-stock" "$conf.asrplus-capacity.bak"
)
absent() { [[ ! -e "$1" && ! -L "$1" ]]; }
clean_names() {
 local p
 for p in "${paths[@]}"; do absent "$p" || { echo "Pre-existing ASRPlus path: $p" >&2; return 1; }; done
 ! getent passwd asrplus >/dev/null || return 1
 ! getent group asrplus >/dev/null || return 1
 # Nullglob avoids treating an unmatched pattern as a real artifact.
 shopt -s nullglob
 local extras=(/usr/local/sbin/asrplus* /etc/systemd/system/asrplus* /lib/systemd/system/asrplus* /etc/systemd/system/*.wants/asrplus* /etc/systemd/system/*.requires/asrplus*)
 [[ ${#extras[@]} == 0 ]]
 [[ -z "$(dpkg-divert --listpackage "$mod")" ]]
}
asterisk_ok() {
 systemctl is-active --quiet asterisk
 runuser -u asterisk -- test -r "$mod"
 runuser -u asterisk -- test -r "$conf"
 [[ "$(stat -c '%U:%G %a' "$conf")" == 'asterisk:asterisk 644' ]]
 asterisk -rx 'module show like app_rpt.so' | grep -E 'app_rpt\.so.*Running' >/dev/null
 asterisk -rx "rpt lstats $node" | grep -w NODE >/dev/null
}
quiet_asterisk() {
 asterisk -rx 'core show channels count' | grep -x '0 active channels' >/dev/null
}
ssh_ok() {
 /usr/sbin/sshd -t
 systemctl is-active --quiet ssh || systemctl is-active --quiet sshd
}
web_ok() {
 runuser -u www-data -- test -r /var/www/html/asr/include/common.php
 curl --noproxy '*' --max-time 10 -fsS -o /dev/null http://127.0.0.1/asr/
}
preflight() {
 [[ $node =~ ^[0-9]{3,10}$ ]]
 case "$node" in 641890|623121|623122|623123) return 1;; esac
 [[ -f "$mod" && ! -L "$mod" && -f "$conf" && ! -L "$conf" ]]
 # Refuse even an accidentally cloned protected node, regardless of requested node.
 ! grep -Eq '^\s*\[(641890|623121|623122|623123)\]' "$conf" || return 1
 local protected
 for protected in 641890 623121 623122 623123; do
   if asterisk -rx "rpt lstats $protected" | grep -w NODE >/dev/null; then
     echo "Protected node present in running Asterisk" >&2
     return 1
   fi
 done
 grep -Eq '^\s*\[general\]' "$conf"
 ! grep -Eq '^\s*capacity_socket\s*=' "$conf" || return 1
 clean_names
 ssh_ok
 web_ok
 asterisk_ok
 quiet_asterisk
 # Installer normalizes final newlines; refuse configs it cannot round-trip.
 python3 -c 'import pathlib,sys; b=pathlib.Path(sys.argv[1]).read_bytes(); sys.exit(not (b.endswith(b"\n") and b"\r" not in b))' "$conf"
}
baseline() {
 preflight
 cp -a "$mod" "$stage/stock.so"
 cp -a "$conf" "$stage/rpt.conf"
 apt-mark showhold | sort > "$stage/holds"
 touch "$stage/baseline-ready"
}
stock_ok() {
 cmp -s "$mod" "$stage/stock.so"
 cmp -s "$conf" "$stage/rpt.conf"
 [[ "$(stat -c '%u:%g:%a' "$mod")" == "$(stat -c '%u:%g:%a' "$stage/stock.so")" ]]
 [[ -z "$(dpkg-divert --listpackage "$mod")" ]]
 absent "$mod.asrplus-stock"
 diff -q "$stage/holds" <(apt-mark showhold | sort) >/dev/null
 asterisk_ok
 ssh_ok
 web_ok
}
capacity_files() {
 [[ "$(dpkg-divert --listpackage "$mod")" == asrplus ]]
 cmp -s "$mod.asrplus-stock" "$stage/stock.so"
 ! cmp -s "$mod" "$stage/stock.so" || return 1
 local vendor shipped
 vendor=$(dpkg-query -W -f='${Version}' asl3-asterisk-modules)
 shipped="/usr/local/lib/asrplus/capacity-modules/$vendor"
 cmp -s "$mod" "$shipped/app_rpt.so"
 [[ "$(sha256sum "$mod" | cut -d' ' -f1)" == "$(cat "$shipped/app_rpt.so.sha256")" ]]
 [[ "$(stat -c '%U:%G %a' "$mod")" == 'root:asterisk 640' ]]
 [[ "$(stat -c '%U:%G %a' "$conf")" == 'asterisk:asterisk 644' ]]
 runuser -u asterisk -- test -r "$mod"
 runuser -u asterisk -- test -r "$conf"
 runuser -u asterisk -- test -r /etc/asrplus-capacity/config.json
 grep -Fx 'capacity_socket=/run/asrplus-capacity/admission.sock' "$conf" >/dev/null
}
case "$action" in
 preflight) preflight;;
 baseline) baseline;;
 install)
   [[ -f "$stage/baseline-ready" ]]
   mkdir "$stage/package"
   tar -xzf "$stage/package.tar.gz" --strip-components=1 -C "$stage/package" --no-same-owner --no-same-permissions
   (cd "$stage/package"; sha256sum --strict -c SHA256SUMS >/dev/null; bash install.sh)
   ;;
 health) ssh_ok; web_ok; asterisk_ok;;
 capacity-files) capacity_files;;
 restart) quiet_asterisk; asrplus-capacity --json restart;;
 stock) stock_ok;;
 dashboard)
   runuser -u www-data -- test -r /var/www/html/asr/asrplus/index.php
   runuser -u www-data -- python3 -c 'import json,sys; net=json.load(open("/etc/allscan-reimagined/asrplus-network.json")); assert {h["node"] for h in net["hubs"]} == set(sys.argv[1:]); assert len([h for h in net["hubs"] if h["controller"]]) == 1; assert isinstance(json.load(open("/run/allscan-reimagined/asrplus-status.json")),dict)' "$node" "${3:?member node}"
   ;;
 remove-capacity)
   if command -v asrplus-capacity >/dev/null; then
     asrplus-capacity --json off
     # Do not require Asterisk to be running here: this also recovers #695.
     asrplus-capacity --json restart
     asrplus-capacity --json off
   fi
   stock_ok
   ;;
 repair)
   # Recovery ONLY after a failed removal check. Never used to turn a FAIL
   # into a PASS. Restore only the two files and holds backed up by this run.
   [[ -f "$stage/baseline-ready" ]]
   systemctl disable --now asrplus-capacity-apply.timer asrplus-capacityd.service 2>/dev/null || true
   diversion=$(dpkg-divert --listpackage "$mod")
   if [[ "$diversion" == asrplus ]]; then
     cmp -s "$mod.asrplus-stock" "$stage/stock.so"
     rm -f -- "$mod"
     dpkg-divert --package asrplus --divert "$mod.asrplus-stock" --rename --remove "$mod"
   else
     [[ -z "$diversion" ]]
     cmp -s "$mod" "$stage/stock.so"
   fi
   cp -a -- "$stage/rpt.conf" "$conf"
   for p in asl3-asterisk asl3-asterisk-modules; do
     if grep -Fxq "$p" "$stage/holds"; then apt-mark hold "$p"; else apt-mark unhold "$p"; fi
   done
   systemctl restart asterisk
   if command -v asrplus-capacity >/dev/null; then asrplus-capacity --json off; fi
   stock_ok
   ;;
 uninstall)
   if command -v asrplus >/dev/null; then asrplus off --yes; fi
   if [[ -f "$stage/package/install.sh" ]]; then bash "$stage/package/install.sh" --remove; fi
   # Only after uninstall and capacity restoration are proven, remove residual
   # data created under names proven absent by baseline (including ledger/logs).
   [[ -f "$stage/baseline-ready" ]]
   stock_ok
   for p in "${paths[@]}"; do rm -rf -- "$p"; done
   clean_names
   ;;
 *) echo 'Unknown helper action' >&2; exit 2;;
esac
