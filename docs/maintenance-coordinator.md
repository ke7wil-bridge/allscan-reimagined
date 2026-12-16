# ASR #568 — Host maintenance coordinator (initial design)

**Source prototype only. Not authorized for installation, deployment, or production admission.**

## Inventory (Latitude, 2026-12-16)

- Native installer, updater, rollback and Beacon automatic update share the volatile
  `/run/lock/allscan-reimagined-rollback.lock`; Beacon also takes its lifecycle
  lock after the installer lock. Keep this ordering during migration.
- Docker updater has its own flock and lifecycle paths; #555/PR #559 preserves
  exact release/authority, backup and recovery proof. It remains the integration
  target; do not weaken its public admission gate.
- Developer control center: encrypted source backup, cold and credential backup,
  live recovery qualification and preflight use a user-scoped flock. Individual
  live/database/credential capture scripts require caller/entry-point review;
  a timer or a successful backup is not proof that all paths exclude updates.
- Host timers include apt daily/upgrade, weekly reboot and idle swap maintenance.
  Review actual service and manual paths; do not alter schedules or notifications.
  The user encrypted backup timer is active, next scheduled 03:00 Arizona time;
  source unit uses a two-hour timeout and nonpersistent timer. Keep both.
- NETO maintenance has a shared native backup lock and install backup gate.
  Personal #232/#233/PR #236 retain owner confirmation and sequential fleet
  execution. Local coordinator must not grant remote execution authority.

## Core contract

Root-owned private state under /var/lib/asr-maintenance, process-held flock
and durable SQLite journal (standard library, no daemon or polling).
Explicit provisioning only; missing, corrupt or untrusted state fails closed.
Conservatively serialize all maintenance operations per host. Radio activity
and existing operation-specific authorization/health guards remain separate.
Each trusted adapter supplies a stable UUID for the logical request, including
retries. The durable state machine:

- Prepared: intent committed; no side effects permitted.
- Running: committed before first side effect; exclusive guard remains held.
- Succeeded: only after adapter-specific completion proof.
- Aborted: no side effects started.
- Interrupted running: recovery required; no automatic replay or time-based
  unlock. Interrupted prepared can be safely canceled under exclusive guard.

Never release an uncertain running record based on PID, age, reboot or exit
status alone. Completion proof and authorized recovery adapters are future work;
the initial core deliberately blocks interrupted running operations. Keep all
request receipts; bounded admission (100,000 receipts) fails closed rather than
silently removing replay protection. Define reviewed archival before production.
Status is an on-demand plain-language contract, not an assertion that all
existing host operations are coordinated. Expose via a narrow read-only ASRPlus
projection after authorization review; never expose a writable journal. The
unprivileged backup service needs a narrowly scoped trusted admission adapter;
do not give its account write access to the root journal.

## Integration and qualification gates

1. Inventory actual installed systemd, cron, manual and nested capture routes;
   identify a single outer transaction owner. Child commands must not reacquire
   the same lock or operate independently; preserve legacy lock order.
2. Implement fixed trusted adapters and operation-specific recovery evidence,
   including backup completion/deferral notifications and reboot verification.
   No arbitrary shell endpoint; preserve exact signed updater authorization.
3. Source tests for contention, request replay, state corruption, interruption,
   transitions and lost acknowledgment; add crash injection at persistence
   boundaries, power-loss/reboot, real adapter and security tests.
4. Existing Virtual 641890 only: qualify against actual host paths without
   disrupting radio or schedules. Verify update-first and backup-first,
   subsequent backup and notices, reboot recovery and no duplicate starts.
5. Measure low-resource overhead, qualify native ASL3 and Docker, then both
   ASRPlus projections. Pi 3B actual hardware remains untested.
6. Full regression/CI and reviewed migration/rollback before deployment.
   Preserve existing tests; no new VMs. No ASR installation without Josh's
   explicit browser confirmation. No public admission until #555 and #233 gates
   are met.

Initial tests are directly runnable with `python3 -I scripts/asr-maintenance-coordinator-self-test.py`. The protected release gate and existing regression files remain unchanged; wiring into the required gate needs the normal owner-approved design-lock process.
