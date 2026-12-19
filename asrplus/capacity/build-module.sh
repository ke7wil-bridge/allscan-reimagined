#!/bin/sh
# Build the capacity-limit app_rpt module for one exact ASL3 release, in a
# throwaway Debian container. Output: modules/<vendor version>/app_rpt.so and
# its SHA-256, plus the SHA-256 of the stock module it replaces (the installer
# refuses any node whose module does not match that stock hash).
#
#   ./build-module.sh deb12|deb13
#
# The hook source is pinned to upstream app_rpt 3.10.9 (commit below); a new
# ASL3 release needs a fresh source review and qualification before a module
# for it is added.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
dist=${1:?usage: build-module.sh deb12|deb13}
app_rpt_tag=3.10.9
app_rpt_commit=bf62aefeaf1220236ce6f865be0699949e5fdbf5
app_rpt_c_sha256=220887d942a50091e97ad0a9f6971b75e6d75e02d032af9bbc69f7a696ac755d
case "$dist" in
  deb12) image=debian:bookworm ;;
  deb13) image=debian:trixie ;;
  *) echo "unknown target: $dist" >&2; exit 2 ;;
esac
vendor="2:22.10.1+asl3-${app_rpt_tag}-1.$dist"
out="$here/modules/${vendor#*:}"
mkdir -p "$out"

docker run --rm -i -e VENDOR="$vendor" -e DIST="$dist" -e TAG="$app_rpt_tag" \
  -e COMMIT="$app_rpt_commit" -e SRC_SHA="$app_rpt_c_sha256" \
  -e OWNER="$(id -u):$(id -g)" -v "$here/app_rpt:/hook:ro" -v "$out:/out" "$image" sh -eu <<'EOF'
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq install -y --no-install-recommends ca-certificates curl git gcc libc6-dev patch >/dev/null
curl -fsSL -o /tmp/repo.deb "https://repo.allstarlink.org/public/asl-apt-repos.${DIST}_all.deb"
dpkg -i /tmp/repo.deb >/dev/null
apt-get -qq update
apt-get -qq install -y --no-install-recommends "asl3-asterisk-dev=$VENDOR" "asl3-asterisk-modules=$VENDOR" \
  libssl-dev libcurl4-openssl-dev libtonezone-dev dahdi-source >/dev/null 2>&1 || \
apt-get -qq install -y --no-install-recommends "asl3-asterisk-dev=$VENDOR" "asl3-asterisk-modules=$VENDOR" \
  libssl-dev libcurl4-openssl-dev libtonezone-dev
mkdir -p /tmp/dahdi
if [ -f /usr/src/dahdi.tar.bz2 ]; then tar -xjf /usr/src/dahdi.tar.bz2 -C /tmp/dahdi; fi
dahdi_inc=$(find /usr/include /tmp/dahdi -path '*/dahdi/user.h' -print -quit | sed 's#/dahdi/user.h$##')
test -n "$dahdi_inc"
git -c advice.detachedHead=false clone -q --depth 1 --branch "$TAG" https://github.com/AllStarLink/app_rpt.git /src
test "$(git -C /src rev-parse HEAD)" = "$COMMIT"
test "$(sha256sum /src/apps/app_rpt.c | cut -d' ' -f1)" = "$SRC_SHA"
cp /hook/rpt_capacity.c /hook/rpt_capacity.h /src/apps/app_rpt/
cd /src
patch -s -p1 < /hook/app_rpt-3.10.9.patch
patch -s -p1 < /hook/app_rpt-outbound-3.10.9.patch
cd apps
flags="-pthread -D_GNU_SOURCE -g -O2 -fPIC -fno-partial-inlining -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=2 -Wall -Werror=implicit-function-declaration"
mkdir -p /tmp/obj
for source in app_rpt.c app_rpt/rpt_*.c; do
  gcc $flags -DAST_MODULE=\"app_rpt\" -DAST_MODULE_SELF_SYM=__internal_app_rpt_self \
    -I/usr/include -I"$dahdi_inc" -I. -c "$source" -o "/tmp/obj/$(echo "$source" | tr / _).o"
done
gcc -pthread -shared -fPIC -o /out/app_rpt.so /tmp/obj/*.o -lpthread -ltonezone -lcurl -lcrypto
strip --strip-debug /out/app_rpt.so
stock=/usr/lib/x86_64-linux-gnu/asterisk/modules/app_rpt.so
cd /out
sha256sum app_rpt.so | cut -d' ' -f1 > app_rpt.so.sha256
sha256sum "$stock" | cut -d' ' -f1 > stock.sha256
printf '%s\n' "$VENDOR" > vendor-version
chown -R "$OWNER" /out
echo "built $(cat app_rpt.so.sha256) for $VENDOR (stock $(cat stock.sha256))"
EOF
