# Scheduled Beacon update discovery (#511)

This initial slice is read-only. The vendor manifest is compared to the
installed binary. A changed digest is not proof of a newer version and is
not permission to install. The checker never reads the enrollment config
or invokes the installer, and logs no vendor response body.

Run `python3 scripts/asr-beacon-update-check.py` to get a JSON result.
A matching artifact requires no action. A changed artifact is eligible for review under the binary-only update
contract below, without a new key for existing enrollment.
See #432 for the binding vendor contract. The vendor has now authorized checksum-verified binary-only replacement
for existing enrolled links. Fresh install still uses the official keyed
installer. Do not read or copy enrollment configuration. Releases requiring
additional actions must not use the binary-only path.

ASR packages the check units and installs them on reapply when Beacon is
present and the Netoholics pilot is not active or enabled. The timer is
disabled by default; opt in using the ASR Admin timer manager or
`systemctl enable --now allscan-reimagined-beacon-update-check.timer`.
The default schedule is 03:35 local time. On MasterHub
use an explicit America/Phoenix override, within its 03:00–03:45 slot.
Do not enable a persistent catch-up timer for a future disruptive update.
No global maintenance override is needed for read-only discovery.

The unit requires the dedicated non-login account declared in
`scripts/systemd/asr-beacon-update-check.sysusers.conf`; install that
declaration under /etc/sysusers.d and apply systemd-sysusers before
enabling it. Its public, non-secret runtime cache is written atomically
to /run/allscan-reimagined-beacon-update-check/status.json. The Settings
panel displays an allowlisted status and last-check time; results older
than 26 hours are marked stale. The service has no privileges to modify
the runtime or restart bridges.

Netoholics pilot (#197): use the Netoholics-owned unit names, dedicated
helper and explicit Arizona calendar. Do not run both the Netoholics
pilot and ASR unit on one host.

Remaining: installed-release and browser acceptance, general ASR notification
transport, maintenance admission, unattended application and real upgrade
and rollback qualification. No vendor runtime or credential is bundled.


## Binary-only transaction candidate (December 12)

The vendor-approved replacement sequence is implemented in
`scripts/asr-beacon-runtime-update.py` as a transaction library, not
an enabled root service. It stages only official architecture-specific
artifacts, verifies the digest, requires review of the exact release
digest/version and rejects same/older versions, preserves the old
executable, stops only Beacon, replaces it atomically, and verifies
fresh status, version, room, target and unchanged Asterisk PID.
It rolls back on failed verification and retains a pending marker
if recovery cannot be confirmed. Never bundle or redistribute the runtime.

Do not enable automatic application until the existing guarded maintenance
controller supplies trusted complete quiet-network admission (including
scheduled nets), the release-note compatibility decision is reliable,
and interrupted-transaction recovery, unrelated bridge health, actual
version change and audio are qualified. The current systemd checker stays
read-only; notification remains enabled. A pending marker requires explicit recovery; it must not be silently
cleared. The recovery library reconciles an unchanged healthy old
runtime without restarting it. If an interruption left the service
stopped or the new binary installed, it requires fresh maintenance
admission before restoring and verifying the previous runtime. Invalid
journal/backup, unknown binary, active TX or an ambiguous service
transition fail closed. The transaction and recovery share a lock.
The recovery marker contains only artifact hashes, versions and a
fingerprint of the non-secret room/target identity; no enrollment data.

Fixture acceptance: unchanged, successful swap, failed verification,
verified rollback, failed rollback, rejected checksum/release/admission,
and ten interruption-state scenarios. No live runtime changed. The
Netoholics existing maintenance decision adapter explicitly reports
continuous quiet and authorization as false until trusted evidence
is available; sampled inactivity is not sufficient.
