# ASR release signing keys

Every published ASR release has three assets:

- `allscan-reimagined-<version>.tar.gz`
- `allscan-reimagined-<version>.tar.gz.sha256`
- `allscan-reimagined-<version>.tar.gz.sha256.sig`, a raw 64-byte Ed25519
  signature over the exact bytes of the `.sha256` asset

The browser updater (`scripts/asr-updater.py`, also used by the Docker host
updater) and `bootstrap.sh` refuse a release whose `.sig` is missing or does
not verify. They check the signature before they trust the checksum. A
signature that verifies under any pinned key is accepted.

## Pinned public keys

This directory holds the pinned public keys as `*.pub.pem` files (Ed25519,
PEM `PUBLIC KEY`). The same PEM text, in file-name order, is embedded in:

- `RELEASE_SIGNING_KEYS` in `scripts/asr-updater.py`
- `RELEASE_SIGNING_KEYS` in `bootstrap.sh`

The updater and bootstrap self-tests fail if these three copies differ. The
keys are embedded because the updater is installed as a single file
(`/usr/local/sbin/allscan-reimagined-updater` on native nodes and
`/usr/local/libexec/allscan-reimagined/asr-updater.py` on Docker hosts) and
`bootstrap.sh` runs before anything is installed.

No key is pinned yet. Until one is, every update and bootstrap is refused, so
do not publish a release built from a tree without a pinned key.

## Private key

The private key never enters this repository. It lives only on the release
build machine, readable by its owner alone:

    ~/.config/asr-release-signing/asr-release-ed25519.key

(`ASR_RELEASE_SIGNING_KEY` selects another path.)

Create it once with `scripts/asr-release-keygen.sh`, which prints the public
key. Save that output here as `asr-release-<year>.pub.pem` and paste the same
text into both `RELEASE_SIGNING_KEYS` tuples.

Sign each release with `scripts/asr-sign-release.sh release/` (see
`docs/release-checklist.md`). The tool refuses a key file that other users can
read and checks the new signature against the keys in this directory.

## Rotation

1. Add the new public key here and to both embedded tuples, keeping the old one.
2. Publish a release signed with the old key, so nodes install an updater that
   trusts both keys.
3. Sign later releases with the new key.
4. Remove the old key from all three places once nodes no longer need it.

If a private key is lost or exposed, remove its public key at once. Nodes whose
updater trusts only that key cannot verify a release signed by another key and
must be reinstalled with the current `bootstrap.sh`.
