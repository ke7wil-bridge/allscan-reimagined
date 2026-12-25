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

Initial tests are directly runnable with `python3 -I scripts/asr-maintenance-coordinator-self-test.py`. Both new suites are now wired into the required core release group; no existing test was removed or changed. This additive protected gate change requires the normal exact-head owner approval. The first CI runs exposed the orphaned test inventory; local inventory now reports 212 gated, 9 manual-only, zero orphaned.

## Second increment: integration contracts and verified recovery

Source-only adapters now bind existing Virtual update job IDs, backup invocation
IDs and reboot attempts to durable receipts. Recovery holds the host guard while
a trusted operation-specific handler verifies the exact reference. Recovery
never replays an installation. A restored transaction is distinguished from a
successful one. A reboot request stays pending until a different boot ID and
independent health/worker proof are available. Schema 2 supersedes the
uninstalled schema-1 prototype; do not initialize over existing state.

### Virtual 641890 integration audit

- #555 worker: run_job(job), public_completion_evidence(job), recover().
  The latter currently scans outstanding jobs. Required interface change:
  recover(expected_job=job) must check the exact unique active job **inside**
  the existing backend guard before any recovery action. The candidate adapter
  refuses the unbound path. Route the existing authorized worker through the
  outer coordinator before legacy locks; keep its signed release, activity,
  health, backup and EchoLink proof. The adapter is not yet wired to the worker.
- Installed encrypted backup is a user oneshot service, scheduled at 03:00
  Arizona time with two-hour timeout. Existing backup proof includes sample
  restores and repository integrity; reported Restic snapshot IDs can be short.
  Resolve uniquely to the full snapshot ID and bind to the actual invocation,
  not a stale result file. Nested live and database captures run in-process;
  coordinate the outer call only. Independent manual capture, credential/cold
  backup, verification and off-machine paths still require admission mapping.
- Privilege boundary: select a root-owned fixed systemd supervisor/entry point
  which runs the existing backup under the existing user, never executes
  user-owned scripts as root, and verifies completion/cgroup quiescence.
  Preserve original timer, notifications, retention, destination and limits.
  A busy backup must emit a visible deferral and retain its scheduling identity;
  define bounded retries with separate attempt IDs and deduplicate verified
  logical scheduled runs before enabling any production admission.
- Weekly reboot service invokes a root-owned helper and already checks
  blockers and logind inhibitors. Place the candidate around the actual
  request, keeping its blocker logic. Persist boot identity before request;
  validate next-boot health and worker quiescence. A deferred attempt uses
  a distinct ID from a subsequent authorized retry.
- The read-only status command accepts no arguments, uses a fixed journal path,
  returns plain-language status JSON, and requires root. Installed ASRPlus
  must use a reviewed least-privilege status route only, never a general
  command or recovery endpoint. Do not advertise coordinator readiness
  as host-wide readiness until every competing path is enrolled.

### Outstanding qualification

The current tests use isolated temporary journals and fake backend/backup/reboot
callbacks. They prove admission and reference-binding behavior, not installed
service behavior or actual system reboot. The real #555 worker integration,
systemd supervisor, backup proof/retry plumbing, native paths, ASRPlus UI,
and actual host qualification are outstanding. No existing timer or service
has been changed. No production action is authorized by this candidate.

## Virtual integration rehearsal (separate integration branch)

Combined #568 and #555 sources in an isolated worktree, without modifying
either active development worktree. The real container updater now supports
an exact bound recovery check inside its existing guard, plus explicit root-
only coordinated worker/recovery commands. The public worker requires the
reviewed Virtual profile and a pinned public offer; the old public admission
gate remains closed. The broker cannot invoke the new root-only commands.

The existing container-updater source regression suite (including added
wrong-job recovery and entry-point tests) passes. Both coordinator suites pass.
The integration is a source rehearsal, not an installed service migration.
The systemd worker/recovery units, packaging and host lock-enrollment plan
must be qualified together before switching the actual entry points. In
particular, an uncoordinated legacy job or a completed rollback lacking
independent proof is held for review, not silently cleared. Backup supervisor,
reboot recovery, all manual writers and ASRPlus consumer integration remain
open. No existing schedules or production files were changed.

### Read-only Personal ASRPlus maintenance status

The existing Virtual release-check reply can include a fixed schema, node,
observed timestamp and allowlisted maintenance state. No additional poll,
remote command, journal write access or raw diagnostic content is required.
The coordinator's status connection uses SQLite read-only/query-only mode
and an O_RDONLY lock descriptor. An idle journal is reported as idle, not
host-wide readiness. The companion NETO integration branch consumes only
fresh Virtual 641890 snapshots, presents administrator-only plain-language
status, and leaves signed installation eligibility unchanged.

This is source qualification only. Broker sandbox behavior, end-to-end
installed browser display and enrollment of actual maintenance paths remain
to be verified; no status is allowed to authorize an installation.

### Backup and reboot source integration

The candidate fixed root supervisor and unprivileged systemd backup worker
are in ops/maintenance-coordinator and scripts/asr-maintenance-backup-supervisor.py.
The companion control-center branch adds exact full-snapshot verification,
invocation-bound journal receipts, and an optional coordinated reboot entry
point retaining the existing blockers and notification schema. The backup
supervisor requires successful worker exit, trusted same-boot journal
metadata and a quiescent cgroup. A lost acknowledgement cannot trigger a
second start. No credentials are read by the root coordinator.

The two coordinator suites now pass 27 tests; the original container
updater suite passes, and the companion control-center backup/reboot/
notification tests pass 36 tests. These are source/fixture results only.
See the candidate README for activation blockers, notably scheduled-slot
retry deduplication, terminal unit cleanup, cross-boot proof, all competing
manual paths, notification integration and real service qualification.

### Bounded retries and post-reboot proof

The integration branch adds a durable daily backup-slot scheduler and
root-only pre/post-reboot proof with scoped recovery handlers. Source tests:
12 core, 21 adapters, existing container-updater suite, and test inventory
all passed; companion development-control-center tests 37 passed.
No live timer, worker, backup, reboot, installation or configuration change
was performed. The root-only proof deliberately preserves the existing
legacy stopped-authority veto. Active #555 authority handling, real service
qualification, notification integration and remaining enrollment are
activation blockers. See ops/maintenance-coordinator/README.md.

### Scheduled backup notification integration

The source candidate publishes a bounded, root-owned atomic backup notice for
the existing health monitor; no new polling or email sender is introduced.
It reports a deferred attempt, retry exhaustion, an unresolved receipt, an
unverified result, or a verified completion. An old successful backup cannot
mask a newly deferred or missed slot. The monitor deduplicates service-failure
warnings only when its existing backup warning owns the same incident.
A failed notice after verified completion cannot replay the backup; a later
authorized retry reconciles the durable receipt.

Before activation, provision and verify the fixed root-owned notice directory
and existing monitor read access. The actual timer, real email delivery,
root-owned path, and cross-boot verification remain unqualified. Source tests
are not a substitute for installed service acceptance.

### Active public EchoLink reboot policy candidate

The existing stopped-authority default is unchanged. The separate root-only
public snapshot requires the exact reviewed #555 producer unit and four
script hashes, loaded persistent boot interlock, no unresolved hold, approved
read-only consumer bind with both existing EchoLink and M17 marker identities,
boot-enabled healthy producer, and fresh node-641890 feed. Recovery compares
the same authority policy, release/image, files and markers across boot and
retains all existing postboot checks. No service is enabled or altered by
the proof. The companion reboot guard requires an explicit candidate policy
flag and still honors every other blocker and logind inhibitor. The current
installed timer remains unchanged. A later blocked invocation cannot erase
an unresolved prior reboot proof just because the boot ID changed.

Read-only host inventory confirmed the producer is active, enabled, running,
has no restarts, the interlock drop-in is loaded, and five installed unit/script
digests match this branch. This is partial inventory, not a root end-to-end
proof, actual reboot, audio continuity, or approval to select the new policy.
The pinned hashes must be independently reviewed again if the producer changes.

### Systemd fixture qualification (2026-12-16)

On the existing Latitude user manager, a harmless transient oneshot
successfully emitted the synthetic invocation-bound receipt and exited
with no populated cgroup. A second worker exited nonzero and was rejected.
Both fixture units were stopped; no coordinator or backup service was
installed. The reusable qualification script in ops/maintenance-coordinator
also supports explicit root system-manager testing of the fixed josh
account without touching production maintenance. This root-only test and
real installed-service migration are still outstanding.

The owner subsequently executed the root system-manager fixture on Latitude
on 2026-12-16: successful oneshot/exact invocation receipt/empty cgroup PASS;
nonzero worker exit PASS; system-manager fixture PASS. A follow-up systemctl
inventory showed no remaining fixture units. This qualifies the synthetic
system-manager lifecycle, not the real backup or installed coordinator.

The owner also ran the candidate read-only public snapshot against the
installed root-owned updater on Virtual 641890 on 2026-12-16. Result:
authority verification PASS, installed ASR 1.0.0-beta.8.8.3, public_active.
This verifies the live pre-reboot authority profile, not a post-reboot
recovery, actual coordinator admission, or release installation. No live
services were changed.

The owner ran qualify-crash-recovery.py as root on Latitude on 2026-12-16:
interrupted supervisor with verified worker recovery and replay denial PASS;
interrupted supervisor with failed worker remaining blocked PASS; isolated
coordinator crash recovery PASS. The fixture used an independent temporary
journal and synthetic transient workers; it did not exercise an installed
production coordinator or real backup, reboot, or radio operation.

### Durable backup proof and terminal cleanup increment

A fixed, private root-only proof directory /var/lib/asr-maintenance-backup-proofs
must be provisioned before activation. A successful exact invocation proof
is durably published without replacing an existing record before committing
the coordinator success. Scoped --recover never starts a worker; it may
reconcile a previously verified root proof across a changed boot only when
there is no new or residual invocation. An absent, conflicting, unsafe or
older-than-seven-days proof does not authorize cross-boot recovery. No
retrospective success is inferred from journal output alone. Cleanup stops
only the exact idle successful invocation after the coordinator has
committed success. It does not delete journal evidence. Real cross-boot
qualification, retention policy, and enrollment of all maintenance paths
remain activation gates; the existing backup timer is unchanged.

The owner repeated the root crash fixture after durable proof publication
and terminal cleanup were added: all four output checks PASS on 2026-12-16.
The follow-up unit inventory contained no remaining fixture units.

A separate inert installation rehearsal stages the fixed source inventory
and reference units in /opt/asr-maintenance-568-qualification, owned by root
and inaccessible to other users. The script refuses existing destinations,
verifies copied digests and runs the regression and real crash fixture from
the staged paths. It does not install or enable production units, create the
canonical coordinator journal, or switch any maintenance route. Actual
activation remains blocked until path enrollment and migration are complete.

### Monitoring backup integration candidate

Owner-run root-owned staging qualification passed on 2026-12-16 (40 source
tests and the complete real system-manager crash fixture). The private
/opt/asr-maintenance-568-qualification tree is inert; do not treat its older
snapshot as the current integration release.

The existing monitoring archive copy and monitoring restore verification
now have distinct deterministic daily identities, fixed system-manager
templates, and invocation-bound verified digest receipts. The remote
archive's verified SHA-256 and the unchanged verified manifest's SHA-256
respectively identify the evidence, not a restic snapshot. The original
worker scripts retain their normal behavior when called without the
coordinator environment. The candidate timers preserve the existing
04:05/04:25 schedule, random delays, and persistence. No timers are
activated. The companion worker scripts must be deployed together with
their receipt helper, and the user services must be retired without an
overlapping run. Deferred/missed monitoring notices and direct/manual
entry-point enrollment remain open before activation. Existing user
timers are still enabled; no claim of exclusive production admission.

### Manual source backup and monitoring status candidate

The fixed administrator-started manual source supervisor uses the existing
systemd invocation to identify a distinct operation, with its own fixed
unprivileged backup worker. It covers the nested live configuration/database
captures through the existing encrypted source backup; the root coordinator
does not reacquire its lock for nested captures. Manual result output is
separate from the nightly result so a manual success cannot hide a missed
nightly backup. Monitoring copy and restore verification publish distinct
root-owned status projections using the existing health monitor and warning
keys. A deferred attempt or missing/old completion is not success; neither
new polling nor a separate notification sender is needed. Source tests cover
deferral, replay, manual result isolation and stale monitoring success.
The root-owned staging inventory now includes the new fixed units but the
earlier staged tree has not been replaced.

Remaining: interactive credential and cold backup enrollment (preserve local
authorization and distinguish repository checks from full restore proof),
direct/manual bypass prevention, other host maintenance and configuration
writers, real mail and schedule cutover, and actual installed regression.
No activation is authorized by this source increment.

### Interactive credential and cold backup candidate

The new fixed local-root interactive wrapper admits the operation before
starting a uniquely named unprivileged system-manager PTY worker. It
preserves the existing explicit credential/cold confirmations and existing
sudo authentication; no new sudo grant or remote API is introduced. A
successful cold transfer and repository check is labeled archive created,
restore pending; it is not a qualified restore. An interrupted or failed
interactive worker retains the durable admission for administrator review;
there is no automatic replay or cross-boot recovery of interactive work.
An isolated harmless PTY fixture is provided; actual root PTY qualification
is outstanding. The companion worker entry guard is opt-in via an explicit
root-owned enrollment marker; it checks the actual system cgroup rather
than a user-controlled environment flag. Do not create the marker until
all routes and rollback are qualified, including manual verification/sealing.
It is an operational guard, not a security boundary against root or an
editable source checkout. No real credential or cold capture was performed.

The owner ran the isolated interactive PTY fixture on 2026-12-16:
unprivileged PTY, successful termination, failed worker retaining admission,
and overall qualification PASS. No remaining interactive fixture units
were listed.

### Broker configuration-writer admission increment

The candidate broker guard holds the coordinator across synchronous
configuration changes and the existing helper's structured successful
completion, including watch snapshot refresh where already required. The
two high-frequency read-only telemetry routes avoid loading the coordinator.
Other reviewed read routes remain read-only. Unknown or asynchronous work
is denied under the optional enrollment marker; updater queue/recovery and
M17 asynchronous mutation are not activated by this increment. A failed,
ambiguous, or queued response cannot clear admission. The existing
unenrolled broker behavior is unchanged.

This is partial source integration, not a production-ready configuration
writer migration. Direct root helper calls, periodic lifecycle and Beacon
writers, native rollback, asynchronous connector work, host package
maintenance, and the exact installed updater worker cutover still require
coverage and qualification. Do not provision the writer enrollment marker
until these paths, release packaging, and rollback are qualified.

### Existing updater worker dispatch candidate

The fixed existing systemd run-job and recover-interrupted commands now
select the coordinated worker only after explicit root-owned writer
enrollment. Queue admission requires an exact authorized release offer and
a ready coordinator. The worker independently acquires durable admission;
a race that leaves a queued job with no transaction or authority hold can
record a verified no-start failure under the legacy updater lock. Changed
job state, transaction evidence and authority holds are preserved. Direct
bootstrap, private candidate, and compose approval CLI paths are denied
while enrolled, not redirected into an unqualified transaction. Recovery
remains scoped to the exact coordinator install receipt. Legacy unenrolled
behavior is retained.

Source qualification passed the container updater self-test, including
legacy/coordinated dispatch, no-start admission denial and preservation
of interrupted state. This is not activation: the broker queue/recover
veto remains in place pending complete writer enrollment, release inventory
and migration qualification. The pre-admission abandoned queue on a
host crash and verified terminal failure recovery still need explicit
installed recovery qualification. No owner confirmation or release
signature check is removed; no live worker or service was changed.

### Coordinated job failures and short contention (PR 831 look-alike)

A coordinated update or rollback that refuses before changing anything
(radio busy, producer changed or disarmed) or whose own recovery already put
the current version back is cleared from the coordinator only by fresh
read-only proof (`public_failure_evidence`: healthy current container,
reviewed producer files, markers, boot link, interlock, consumer pair, and a
running producer with a feed no older than 5 s). Without that proof the
admission stays for administrator review, as before. A queued job whose worker
never got admission has no coordinator record; recovery marks it not started
only after the bound legacy check proves its unit is not running.

The 15-second routine repair holds the coordinator lock for a moment. Queue
and rollback requests wait up to 5 s while the state is only `busy`, and the
worker retries admission for up to 10 s while its job is still queued with no
transaction; pending recovery or blocked records still refuse at once. Proofs
sample the producer feed up to ten times, one second apart; the 5 s freshness
limit is unchanged. The update completion proof treats a preserved file
(for example `favorites-user.json`) that is absent both in the backup and
live as preserved; one that appears or disappears is still refused.

### Periodic container recovery exclusion candidate

The existing 15-second container bridge recovery timer is preserved. Its
idempotent runtime repair shares the host coordinator's nonblocking exclusion
under explicit writer enrollment, rather than creating a durable transaction
record on every timer tick. Existing link/namespace reconciliation remains
responsible for runtime repair; this narrow routine guard does not authorize
installs, backups, configuration changes, or other durable transactions.
A busy or unresolved coordinator causes a clean deferral rather than repeated
failed-unit alerts. Explicit host reapply remains excluded until qualified.
No timer, worker, or live radio service was changed.

Source qualification: 13 core and 31 adapter tests plus the container
provisioning regression passed. The 50-cycle routine exclusion test confirms
zero journal rows, exclusion of competing backup admission, and deferral
when a durable receipt remains unresolved. Actual installed contention,
recovery latency during long backup windows, direct configuration writers,
Beacon and host package maintenance, and asynchronous M17 qualification
remain open. Do not activate the enrollment marker.

### Existing host package maintenance candidate

The installed vendor APT update/download and upgrade/cleanup services were
read-only inventoried. Their existing 01:00 and 01:05 America/Phoenix timers,
vendor conditions, pre-start behavior, and automatic reboot prohibition
remain unchanged. Candidate service drop-ins replace only the existing
ExecStart with a fixed wrapper: exact system-manager invocation and cgroup
identity, durable system_maintenance admission, existing distribution APT
script, pre/post dpkg audit, and empty residual worker checks. Admission
contention defers rather than overlapping another operation. Interrupted or
unverified package work retains the maintenance receipt; no package lock is
deleted and no automatic retry/recovery runs.

The vendor apt.systemd.daily script can exit successfully without proving
that every refresh or upgrade succeeded. The receipt explicitly attests
worker quiescence and clean dpkg audit only, not successful package upgrades.
Eight isolated APT contract tests, 13 core tests and 31 adapter tests passed.
No actual APT command or package change was initiated by the qualification.
Actual system-manager installation, deferral notices, manual package manager
coordination, package transaction recovery, and existing reboot/backup
compatibility must be qualified before activation. Neither drop-in is installed.

### Beacon mutation admission candidate

The existing Beacon discovery and compatibility checks remain intact.
Only a reviewed candidate or an existing exact pending transaction obtains
durable coordinator admission. The existing digest-bound quiet, net,
backup and other-maintenance permission checks remain mandatory. Admission
is nonblocking while the existing lifecycle locks are held; competing work
defers without a binary swap. Discovery without an approved candidate does
not create journal history. Completion requires the underlying runtime
verification outcome, the expected binary digest, and removal of the
pending transaction. A verified rollback is recorded as recovered; an
uncertain result retains the admission. A candidate service drop-in permits
writing only the coordinator state directory in the existing sandbox.

This is source integration only. Issue #511's separate discovery schedule
worktree was not modified. Its exact release integration, compatibility
approval, guard self-admission behavior, installed sandbox, and recovery
of an interrupted coordinator-owned Beacon transaction remain qualification
gates. No timers, binaries, or live Beacon services changed.

### Manual cold archive verification enrollment

The existing local interactive wrapper now supports fixed VM and volume
archive verification workers. The administrator must explicitly confirm
and supply the exact full snapshot ID; volume verification additionally
requires the exact expected volume names. The existing workers retain
their disk headroom, repository locking, private temporary restore and
archive inspection checks. Their successful result means archive
verification only, not guest boot or application startup. The companion
operational entry guard rejects these direct scripts under enrollment
unless invoked in the corresponding fixed system-manager cgroup.
No existing VM is started, no new VM is created, and no real restore
was run in source testing. Six interactive tests and 55 companion
regression tests passed. Existing local PTY qualification applies to
the worker mechanism; the newly added route-specific installed
qualification remains outstanding.

### Exact M17 asynchronous completion evidence

The M17 control response now identifies the exact queued command and its
creation timestamp without claiming a link. The connector's existing state
publication includes its process-start identity and the last command
disposition, distinguishing consumed commands from stale commands discarded
at startup. A new read-only completion predicate requires the exact command
identity, a fresh state from the same process lifetime, and a confirmed
terminal state on both the digital and AllStar sides; connection also
requires the selected reflector/module, and disconnection requires both
targets cleared. Queue disappearance, stale state, discarded commands and
partial links do not qualify. State reading is bounded and requires the
root-owned runtime path and file. No extra recurring poll was introduced.

Both M17 self-tests and four isolated exact-proof tests passed, including
actual connector state publication with synthetic commands. The broker
mutation veto remains in place until the durable operation reference is
bound before queue submission, direct control paths and connector retry
behavior are reconciled, and installed two-way qualification is complete.
No live M17 command or service change was made.

### M17 durable command binding and reconciliation contract

The isolated M17 adapter now binds the boot identity, bridge, command
timestamp, action and selected reflector/module into a canonical durable
reference before any queue or destination mutation. The reference has a
deterministic request identity to prevent replay. Read-only preflight
failure cancels before start. A lost queue acknowledgement, missing or
partial terminal proof leaves the running record unresolved. Recovery
requires the same boot, exact command receipt, absent queue, matching
persistent selection and fresh dual-link proof; it never resubmits a
command. Queue absence and selection are checked again after proof.
The module is a source contract, not yet connected to live queue writers.
Six adapter, four proof, 13 core and six writer tests passed. Existing
broker veto, M17 services and schedules remain unchanged. Actual local
queue submission, direct control enrollment, and recovery dispatch still
require integration and installed qualification.

### Fixed M17 queue writer candidate

The existing M17 root control entry point now selects the exact durable
adapter under explicit writer enrollment. Before changing the persistent
destination or queue, the candidate checks for a fresh connector and an
absent pending command. The fixed queue writer uses one internally
generated timestamp for the command and durable reference; the caller
cannot supply it through the CLI. A second mutation cannot replace an
unresolved command. Existing unenrolled behavior remains available.
The isolated test exercises the actual temporary-file queue and selection
writers; no actual radio or connector command was sent. The host is
currently under elevated load, so qualification was limited to lightweight
M17 source tests. The broker mutation veto remains in place; the local
recovery dispatcher, exact installed path, endpoint revalidation, and
direct Settings/Net mode writers remain activation gates.

### December 16 integrated recovery and direct writer qualification

The recovery core now scopes reconciliation by operation kind and reference
family before even canceling a prepared record. The local root-only M17
dispatcher is restricted to the exact Virtual profile and M17 reference
family; it never requeues, restarts a service, or clears unrelated work.
It revalidates the currently approved complete endpoint against the saved
selection and both connector targets, in addition to the exact command
and same-boot proof. The original durable reference still binds
reflector/module rather than a full endpoint digest; a changed endpoint
between submission and recovery must be separately guarded before activation.

The fixed Net Bridge helper now owns admission for synchronous switches
between DMR, YSF, P25 and NXDN, with the broker delegating rather than
acquiring a second guard. M17 transitions and direct transport migration
or reset remain excluded because their nested lifecycle is not yet
qualified. Other direct configuration writers (including web Settings,
native setup/rollback and nested helpers) still require coverage.

The fresh root-only inert staging inventory contains 44 files at
/opt/asr-maintenance-568-qualification-v2; the first qualification
directory is preserved. The inventory includes the M17 control dependency
and fsyncs nested candidate drop-in directories. Inventory validation
passed, but v2 root execution has not yet occurred. Source regression:
14 core, 31 adapter, seven writer, six interactive, eight APT, four M17
proof and eight M17 adapter tests (78 total), plus M17 control, M17 USRP
connector and unified Net Bridge mode-control suites passed. Host load
remains elevated; these were lightweight, isolated tests. No new VM,
radio action, package update, active service installation or production
enrollment occurred. Installed system-manager, browser, recovery,
remaining writer and live service qualification are still release gates.
