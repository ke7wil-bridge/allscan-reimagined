#!/bin/sh
# Build the ASRPlus test package: build-test-package.sh [<version>] <output dir>
# The version defaults to asrplus/VERSION.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
if [ $# -ge 2 ]; then version=$1; out=$2; else version=$(cat "$root/asrplus/VERSION"); out=${1:?usage: build-test-package.sh [<version>] <output dir>}; fi
name=asrplus-test-$version
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
sh "$root/asrplus/package/assemble.sh" "$version" "$stage/$name"
echo "check-clean: $stage/$name is clean"
mkdir -p "$out"
tar -C "$stage" --owner=0 --group=0 --numeric-owner --sort=name -czf "$out/$name.tar.gz" "$name"
(cd "$out" && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
echo "$out/$name.tar.gz"
