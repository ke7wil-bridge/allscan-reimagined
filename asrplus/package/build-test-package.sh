#!/bin/sh
# Build the ASRPlus test package: build-test-package.sh <version> <output dir>
set -eu
version=${1:?usage: build-test-package.sh <version> <output dir>}
out=${2:?usage: build-test-package.sh <version> <output dir>}
root=$(cd "$(dirname "$0")/../.." && pwd)
src=$root/asrplus
name=asrplus-test-$version
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
pkg=$stage/$name
mkdir -p "$pkg/lib" "$pkg/systemd" "$pkg/web"
cp "$src"/common/*.py "$pkg/lib/"
cp "$src/controller/asrplus-control" "$src/controller/asrplus-remote-endpoint" \
   "$src/controller/asrplus-status" "$src/controller/asrplus-report-recorder" "$src/member/asrplus-agent" "$src/setup/asrplus" "$pkg/lib/"
cp "$src"/package/systemd/* "$pkg/systemd/"
cp -R "$src"/web/. "$pkg/web/"
rm -rf "$pkg/web/tests"
cp "$src/package/install.sh" "$pkg/"
cp "$src/package/TESTER-CHECKLIST.md" "$pkg/"
echo "$version" > "$pkg/VERSION"
sh "$src/package/check-clean.sh" "$pkg"
(cd "$pkg" && find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS)
mkdir -p "$out"
tar -C "$stage" --owner=0 --group=0 --numeric-owner --sort=name -czf "$out/$name.tar.gz" "$name"
(cd "$out" && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
echo "$out/$name.tar.gz"
