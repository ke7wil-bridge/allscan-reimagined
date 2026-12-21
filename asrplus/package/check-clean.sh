#!/bin/sh
# Fail if anything private to one site (names, hubs, node numbers, keys, private
# paths) is in an ASRPlus package tree. Usage: check-clean.sh <directory>
set -eu
dir=${1:?usage: check-clean.sh <directory>}
# Wire field names kept for compatibility with existing installs; not branding.
allow='kentucky_received_epoch_ms|masterhub-pull|America.Phoenix'
pattern='netoholics|masterhub|kentucky|texas|phoenix|\bky[12]\b|passkey|/opt/asrplus-site/[a-z_]+\.(json|key)|67498[0-5]|641894|53430|64189[0-9]|62312[1-3]|BEGIN [A-Z ]*PRIVATE KEY|ke7wil@'
hits=$(grep -rniEI "$pattern" "$dir" | grep -viE "$allow" || true)
# Lines that only carry an allowed token may still carry a forbidden one elsewhere.
hits2=$(grep -rniEI "$pattern" "$dir" | grep -iE "$allow" | sed -E "s/$allow//Ig" | grep -iE "$pattern" || true)
if [ -n "$hits$hits2" ]; then
  printf '%s\n%s\n' "$hits" "$hits2" | sed '/^$/d' >&2
  echo "check-clean: site-private content found in $dir" >&2
  exit 1
fi
private=$(find "$dir" -type f \( -name '*.key' -o -name 'id_*' -o -name '*.pem' -o -name 'asrplus-network.json' -o -name 'command-integrity.json' \) | head -5)
if [ -n "$private" ]; then
  echo "$private" >&2
  echo "check-clean: key or site config file found in $dir" >&2
  exit 1
fi
echo "check-clean: $dir is clean"
