#!/bin/bash
# Sign a built ASR release checksum with the owner's Ed25519 release key.
# Usage: scripts/asr-sign-release.sh <release-dir | allscan-reimagined-<v>.tar.gz.sha256>
# Writes <checksum>.sig (raw 64-byte signature) next to the checksum, then
# verifies it against the public keys pinned in release-signing/.
set -Eeuo pipefail
umask 077

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
KEY=${ASR_RELEASE_SIGNING_KEY:-$HOME/.config/asr-release-signing/asr-release-ed25519.key}
PINNED=${ASR_RELEASE_PINNED_KEYS_DIR:-$ROOT/release-signing}
fail() { echo "ERROR: $*" >&2; exit 1; }

[[ "$#" -eq 1 ]] || { echo "Usage: $0 <release-dir | allscan-reimagined-<version>.tar.gz.sha256>" >&2; exit 2; }
command -v openssl >/dev/null 2>&1 || fail "openssl is required"
case "$(openssl version)" in
  "OpenSSL "[3-9].*|"OpenSSL "[1-9][0-9]*) ;;
  *) fail "OpenSSL 3.0 or newer is required for Ed25519 signing" ;;
esac

if [[ -d "$1" ]]; then
  VERSION=$(sed -n 's/^[[:space:]]*"version":[[:space:]]*"\([^"]*\)".*/\1/p' "$ROOT/package.json" | head -1)
  [[ -n "$VERSION" ]] || fail "Cannot read the version from $ROOT/package.json"
  CHECKSUM="$1/allscan-reimagined-$VERSION.tar.gz.sha256"
else
  CHECKSUM=$1
fi
[[ -f "$CHECKSUM" ]] && [[ ! -L "$CHECKSUM" ]] || fail "Checksum file not found: $CHECKSUM"
NAME=$(basename -- "$CHECKSUM")
[[ "$NAME" =~ ^allscan-reimagined-[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+(\.[0-9]+)*)?\.tar\.gz\.sha256$ ]] \
  || fail "Not an ASR release checksum file: $NAME"
PACKAGE=${NAME%.sha256}
DIR=$(cd -- "$(dirname -- "$CHECKSUM")" && pwd -P)
grep -Eqx "[a-f0-9]{64}  \*?${PACKAGE//./\\.}" "$DIR/$NAME" || fail "$NAME does not name $PACKAGE"
(cd -- "$DIR" && sha256sum --check --status -- "$NAME") \
  || fail "$PACKAGE is missing or does not match $NAME"

[[ -f "$KEY" ]] && [[ ! -L "$KEY" ]] || fail "Signing key not found: $KEY (create it with scripts/asr-release-keygen.sh)"
[[ "$(stat -c '%u' -- "$KEY")" = "$(id -u)" ]] || fail "Signing key is not owned by you: $KEY"
case "$(stat -c '%a' -- "$KEY")" in
  600|400) ;;
  *) fail "Signing key must be owner-only (chmod 600): $KEY" ;;
esac

shopt -s nullglob
KEYS=("$PINNED"/*.pub.pem)
[[ "${#KEYS[@]}" -gt 0 ]] || fail "No pinned public key in $PINNED; add the release public key first"

SIG="$DIR/$NAME.sig"
TEMP=$(mktemp "$DIR/.$NAME.sig.XXXXXX")
trap 'rm -f -- "$TEMP"' EXIT
openssl pkeyutl -sign -inkey "$KEY" -rawin -in "$DIR/$NAME" -out "$TEMP"
[[ "$(stat -c '%s' -- "$TEMP")" = 64 ]] || fail "Unexpected signature size; is the key Ed25519?"
MATCHED=
for pub in "${KEYS[@]}"; do
  if openssl pkeyutl -verify -pubin -inkey "$pub" -rawin -in "$DIR/$NAME" -sigfile "$TEMP" >/dev/null 2>&1; then
    MATCHED=$pub
    break
  fi
done
[[ -n "$MATCHED" ]] || fail "The new signature does not verify under any key in $PINNED; this key is not pinned"
chmod 644 -- "$TEMP"
mv -f -- "$TEMP" "$SIG"
trap - EXIT
echo "Signed $NAME with the key pinned as $(basename -- "$MATCHED")"
echo "Upload: $DIR/$PACKAGE $DIR/$NAME $SIG"
