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
present and Netoholics does not own the schedule. New ASR-owned timers
are enabled by default. Existing timer settings, including disabled and
masked timers, are preserved during reapply. Use the Admin timer manager
to disable and stop a timer, or enable and start it again.
The default discovery and guarded evaluation cadence is every five minutes,
throughout the day. Evaluation orders itself after the discovery service; it
may proceed on the first safe opportunity once the exact artifact is reviewed
and fresh site admission is granted. No overnight wait is imposed by ASR.
Active traffic, protected nets, backup activity, other maintenance, unknown
evidence or an opt-out still prevent application. Do not use persistent
catch-up timers. Discovery remains read-only.

The unit requires the dedicated non-login account declared in
`scripts/systemd/asr-beacon-update-check.sysusers.conf`; install that
declaration under /etc/sysusers.d and apply systemd-sysusers before
enabling it. Its public, non-secret runtime cache is written atomically
to /run/allscan-reimagined-beacon-update-check/status.json. The Settings
panel displays an allowlisted status and last-check time; results older
than 26 hours are marked stale in the UI; automatic application still requires
its stricter ten-minute discovery freshness gate. The service has no privileges to modify
the runtime or restart bridges.

Netoholics pilot (#197): use the Netoholics-owned unit names, dedicated
helper and explicit Arizona calendar. Do not run both the Netoholics
pilot and ASR unit on one host.

The release also installs a second, default-enabled (on new installations) guarded update timer.
ASR Settings → Scheduling exposes its audited enable/disable controls as
allscan-reimagined-beacon-runtime-update.timer. Enabling the timer is not an
approval to install a release: every run still requires all gates below.
No vendor runtime or credential is bundled.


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

Automatic application uses scripts/asr-beacon-automatic-update.py. It accepts
only a changed-artifact cache no more than ten minutes old whose checksum still
matches a freshly retrieved official manifest, and an installed binary that
still matches the discovery digest. The driver shares ASR's installation and
native bridge lifecycle locks and refuses pending manual lifecycle operations.

## Keyless vendor update (QSO One beacon-link 1.2.4+)

QSO One's official keyless update (`install.sh ... update`, or
`beacon-link update` on 1.2.4 and later) updates an enrolled link without
the link key and leaves key, room, ports, panel, levels and Asterisk lines
as they are. The vendor installer's `update` mode only downloads the
architecture artifact, checks it against SHA256SUMS and runs that artifact's
own `update`. ASR does the same step inside its guarded transaction
(`vendor_apply` in `scripts/asr-beacon-runtime-update.py`), so it works from
any installed version and never pipes a remote script into a root shell:

1. stage the official artifact and verify its SHA-256 against the manifest;
2. require an idle, connected, unheld link and a verified backup of the
   current binary, then write the pending recovery marker (schema 3);
3. re-check fresh maintenance admission, then run `<staged artifact> update`
   with output discarded (nothing the vendor prints reaches ASR logs);
4. accept only the official digest installed and a newer version reconnected
   with a new Beacon PID on the same room and target, with Asterisk's PID
   unchanged.

Any other result restores the previous binary and verifies the old link, and
that release is not retried for 24 hours (`retry_deferred`). If restoration
cannot be verified the pending marker stays and the normal recovery path
applies. The per-release approval file
(/etc/allscan-reimagined/beacon-update-approval.json) is no longer required:
QSO One's keyless update is the authorized path. ASR never reads
/etc/beacon-link.conf or the link key.

Immediately before each safety-sensitive phase the driver invokes the fixed
local helper /usr/local/sbin/allscan-reimagined-beacon-update-admission.
The helper takes the exact candidate SHA-256 as its sole argument and returns
a schema-2 response with that same digest, including for recovery. Its bounded JSON response must freshly and positively attest authorization,
continuous quiet, complete scheduled-net clearance, backup clearance and no
other maintenance. Missing, stale, partial or negative evidence fails closed.
Sites integrate that helper with their trusted maintenance controller; ASR
does not infer quiet from sampled inactivity. Netoholics additionally needs a
Beacon-specific coordinator reservation; PR #199 supplies the reservation and receipt controller. Automatic evaluation
without a complete qualified admission provider cannot install an update.
A site with no verified admission provider remains discovery/review-only.

The current systemd checker stays read-only; site notification remains
enabled. A pending marker is recovered only through the same fresh guard. The
recovery library reconciles an unchanged healthy old
runtime without restarting it. If an interruption left the service
stopped or the new binary installed, it requires fresh maintenance
admission before restoring and verifying the previous runtime. Invalid
journal/backup, unknown binary, active TX or an ambiguous service
transition fail closed. The transaction and recovery share a lock.
The recovery marker contains only artifact hashes, versions and a
fingerprint of the non-secret room/target identity; no enrollment data.

Fixture acceptance: unchanged, successful swap, failed verification,
verified rollback, failed rollback, rejected checksum/release/admission,
exact compatibility review, stale discovery, guarded driver outcome, and ten
interruption-state scenarios. No live runtime changed. Installed-service,
browser and actual changed-version/audio evidence remain release gates; do not
represent same-version current checks as upgrade acceptance.
