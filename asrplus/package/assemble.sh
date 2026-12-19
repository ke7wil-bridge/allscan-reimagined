#!/bin/sh
# Lay out the ASRPlus package in <dest>: assemble.sh <version> <dest>
# Used for the tester tarball and for the copy inside every ASR release, so
# both carry the same files and the same SHA256SUMS.
set -eu
version=${1:?usage: assemble.sh <version> <dest>}
pkg=${2:?usage: assemble.sh <version> <dest>}
src=$(cd "$(dirname "$0")/.." && pwd)
case "$version" in [0-9]*) ;; *) echo "assemble: bad version $version" >&2; exit 1 ;; esac
mkdir -p "$pkg/lib" "$pkg/systemd" "$pkg/web"
cp "$src"/common/*.py "$pkg/lib/"
cp "$src/controller/asrplus-control" "$src/controller/asrplus-remote-endpoint" \
   "$src/controller/asrplus-status" "$src/controller/asrplus-report-recorder" "$src/controller/asrplus-update-manager" "$src/member/asrplus-agent" "$src/setup/asrplus" "$pkg/lib/"
cp "$src"/package/systemd/* "$pkg/systemd/"
cp -R "$src"/web/. "$pkg/web/"
rm -rf "$pkg/web/tests"
cp "$src/package/install.sh" "$src/package/upgrade.py" "$src/package/TESTER-CHECKLIST.md" "$pkg/"
echo "$version" > "$pkg/VERSION"
sh "$src/package/check-clean.sh" "$pkg" >/dev/null
(cd "$pkg" && find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum > SHA256SUMS)
