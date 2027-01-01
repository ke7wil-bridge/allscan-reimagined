#!/bin/sh
# Lay out the ASRPlus package in <dest>: assemble.sh <version> <dest>
# Used for the tester tarball and for the copy inside every ASR release, so
# both carry the same files and the same SHA256SUMS.
set -eu
version=${1:?usage: assemble.sh <version> <dest>}
pkg=${2:?usage: assemble.sh <version> <dest>}
src=$(cd "$(dirname "$0")/.." && pwd)
case "$version" in [0-9]*) ;; *) echo "assemble: bad version $version" >&2; exit 1 ;; esac
mkdir -p "$pkg/lib/docs" "$pkg/systemd" "$pkg/web"
cp "$src"/common/*.py "$pkg/lib/"
# ASR's backup encryption helper, for Docker nodes that have no ASR on the host (same file ASR ships).
cp "$src/../scripts/asr-config-export.py" "$pkg/lib/asr-config-export.py"
cp "$src/docs/system-requirements.md" "$src/docs/operators-manual.md" "$pkg/lib/docs/"
cp "$src/controller/asrplus-control" "$src/controller/asrplus-remote-endpoint" \
   "$src/controller/asrplus-status" "$src/controller/asrplus-report-recorder" "$src/controller/asrplus-update-manager" "$src/member/asrplus-agent" "$src/member/asrplus-bridge-broker" "$src/setup/asrplus" \
   "$src/member/asrplus-capacityd" "$src/setup/asrplus-capacity" "$src/setup/asrplus-bans" "$src/setup/asrplus-alerts" "$src/setup/asrplus-branding" "$src/setup/asrplus-fast" "$src/setup/asrplus-dtmf" "$src/setup/asrplus-assist" "$src/setup/asrplus-backups" "$src/setup/asrplus-favorites" "$src/setup/asrplus-schedules" "$pkg/lib/"
# Capacity-limit modules: only the built module, its hash and the stock hash.
for module in "$src"/capacity/modules/*/; do
  [ -f "$module/app_rpt.so" ] || continue
  dest="$pkg/lib/capacity-modules/$(basename "$module")"
  mkdir -p "$dest"
  cp "$module/app_rpt.so" "$module/app_rpt.so.sha256" "$module/stock.sha256" "$dest/"
  (cd "$dest" && [ "$(sha256sum app_rpt.so | cut -d' ' -f1)" = "$(cat app_rpt.so.sha256)" ]) || { echo "assemble: capacity module hash mismatch in $module" >&2; exit 1; }
done
cp "$src"/package/systemd/* "$pkg/systemd/"
cp -R "$src"/web/. "$pkg/web/"
rm -rf "$pkg/web/tests"
cp "$src/package/install.sh" "$src/package/upgrade.py" "$src/package/TESTER-CHECKLIST.md" "$pkg/"
echo "$version" > "$pkg/VERSION"
sh "$src/package/check-clean.sh" "$pkg" >/dev/null
(cd "$pkg" && find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum > SHA256SUMS)
