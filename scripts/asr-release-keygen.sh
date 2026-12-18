#!/bin/bash
# Create the ASR release-signing Ed25519 key on the release build machine and
# print its public key. Run once; it never overwrites an existing key.
set -Eeuo pipefail
umask 077

[[ "$#" -eq 0 ]] || { echo "Usage: $0  (key path: ASR_RELEASE_SIGNING_KEY)" >&2; exit 2; }
KEY=${ASR_RELEASE_SIGNING_KEY:-$HOME/.config/asr-release-signing/asr-release-ed25519.key}
command -v openssl >/dev/null 2>&1 || { echo "openssl is required." >&2; exit 1; }
case "$(openssl version)" in
  "OpenSSL "[3-9].*|"OpenSSL "[1-9][0-9]*) ;;
  *) echo "OpenSSL 3.0 or newer is required for Ed25519 signing." >&2; exit 1 ;;
esac
if [[ -e "$KEY" ]] || [[ -L "$KEY" ]]; then
  echo "Refusing to overwrite existing signing key: $KEY" >&2
  exit 1
fi
mkdir -p -- "$(dirname -- "$KEY")"
chmod 700 -- "$(dirname -- "$KEY")"
set -o noclobber
openssl genpkey -algorithm ed25519 > "$KEY"
chmod 600 -- "$KEY"
openssl pkey -in "$KEY" -pubout
echo "Created $KEY (owner-only). Save the public key above as release-signing/asr-release-<year>.pub.pem" >&2
echo "and paste it into RELEASE_SIGNING_KEYS in scripts/asr-updater.py and bootstrap.sh." >&2
