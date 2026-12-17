# Virtual host maintenance coordinator — source rehearsal only

Do not install, start, enable, or replace any service from this directory yet.
These candidates are not in the release manifest. This is the reviewed
641890/Latitude integration path, not a generic package or Pi configuration.

The root supervisor obtains a durable journal receipt before starting a
fixed per-attempt system-manager unit. Its only worker runs the existing
encrypted-source-backup.py as the existing josh account, using the same
2-hour timeout, CPU/memory/IO bounds, encryption, destination and retention
behavior. The worker does not receive root privileges. The worker emits
an invocation-bound, full-snapshot verification receipt only after existing
restore and repository checks. The root supervisor requires an exact
systemd invocation, matching trusted journal metadata, successful exit,
and empty cgroup before releasing admission. A backup worker that failed,
or no longer exists after an interruption, with no process left, is released
as "recovered" (never as success) so one failed night cannot block later
backups. A running or unproven-success worker remains held. Recovery never
launches the backup a second time.

Companion source changes are in the development-control-center worktree
branch integration/asr568-backup-reboot. The optional coordinated weekly
reboot path retains the existing blockers, logind inhibitor enforcement and
notification record; the request record is fsynced before reboot. The
current timer and legacy entry points have not been changed.

Remaining activation gates:
- qualify real system-manager worker identity, journal metadata and cgroup
  behavior, including interruption and restart, without production backup
  or reboot side effects;
- implement durable scheduled-slot deduplication, visible bounded deferral
  retries, terminal unit cleanup and cross-boot proof recovery;
- enroll the existing 03:00 Arizona schedule and manual backup/capture
  entry points, 04:05 monitoring backup, 04:25 backup verification,
  maintenance and configuration writers without bypass paths;
- retain existing service-health and result notification semantics,
  including a visible deferral if a backup is blocked;
- complete root-owned post-reboot proof against the approved #555
  EchoLink/M17 authority profile (existing checks expect the stopped
  experimental helper and must not be weakened);
- review release packaging, migration/rollback, actual service tests,
  Pi 3B performance and the signed Personal ASRPlus route.

No new VM or active unit is needed for source qualification.

## Source retry and reboot proof increment

The proposed retry policy keeps the 03:00 Arizona start and permits only
03:15, 03:30 and 03:45 retry windows. A root-owned, fsynced daily slot
record and deterministic coordinator request ID prevent duplicate work.
Only an unadmitted slot is retried; an ambiguous or interrupted worker
requires verification. The retry timer is a candidate, not installed.
The user-service-to-system-service schedule/notification migration remains
unqualified.

The reboot worker captures the exact existing Virtual release/image and
consumer marker hashes before requesting reboot, and persists this proof
in the original root-owned reboot record. Recovery requires the matching
invocation and prior boot ID, a changed boot ID, identical pre/post authority
proof, and all existing service/guest/monitoring checks. Recovery handlers
are scoped to their own operation kind. The candidate boot timer has only
three bounded checks at 3, 5 and 10 minutes after boot; it is not enabled.

**Authority policy:** the current reboot guard still requires the legacy
EchoLink producer to be disabled and inactive. The new proof enforces that
same policy and rejects an active producer, rather than weakening an
existing gate. The separately reviewed #555 active-authority policy and
notification integration must be qualified before this can authorize an
actual Virtual reboot. Backup cross-boot proof, terminal unit cleanup and
manual operation enrollment also remain outstanding.

## Notification source increment

The existing health monitor consumes the candidate root-owned status projection
at /var/lib/asr-maintenance-notify/scheduled-backup.json. Provision the parent
directory as root:root 0755 (not writable by the monitor); the atomic result is
0644, with a fixed schema and no secrets. Validate the publisher and reader
before switching any timer. The existing monitor owns failure/recovery alerts;
no new notification sender or polling loop is added. A failed publication is
not success; a verified durable receipt prevents duplicate backup execution.
Real email delivery and migration remain activation gates.

## Active-authority reboot candidate

A separate root-only read-only snapshot command, reboot-snapshot-public, now
checks the reviewed active #555 authority. The companion reboot source has
an explicit --coordinated --public-authority mode; do not select it in the
installed service until the exact policy and host paths are reviewed. The
legacy default remains unchanged. Installed proof, reboot, recovery, and
audio acceptance remain outstanding.

## Harmless systemd qualification

Run python3 -I ops/maintenance-coordinator/qualify-systemd-fixture.py as
the ordinary developer account. It starts only two uniquely named transient
fixture units, not the actual backup worker. It verifies successful oneshot
exit, an invocation-bound synthetic journal receipt, empty cgroup and
nonzero-exit rejection, then removes the transient units. On Latitude the
user-manager fixture passed on 2026-12-16. User-manager journal metadata is
not the real system-manager metadata, so the separate --system fixture
requires authorized root execution of independently reviewed source. Do
not run the actual backup, reboot, or enable any candidate service for this
fixture. Neither fixture qualifies the installed production coordinator.

The coordinator, its state directories, and its units are not installed on
Latitude. Noninteractive administrator access was unavailable. Existing
03:00 encrypted backup and other timers remain active and unchanged.

The root-only qualify-crash-recovery.py fixture uses a private temporary
journal and two unique transient systemd workers. It kills only its own
supervisor process after submission, checks the surviving durable admission,
rejects competing work, and attempts proof-based recovery without replaying
the worker. A failed worker must remain blocked. No production service,
backup, radio operation, or reboot is involved. Root execution remains
pending; this is not authorization to install the candidate service set.

The next source increment persists a root-owned 0600 completion proof before
the coordinator commits success; the required private 0700 proof directory
is not yet provisioned. Only exact terminal invocations with durable success
are stopped; scoped --recover can reconcile a previously verified proof
without starting a worker. Cross-boot recovery refuses missing, stale or
conflicting proof. The isolated root crash fixture now exercises the actual
proof-file publication and terminal cleanup in its own /run directory.
Do not enable timers or install production services yet.

## Inert installation rehearsal

Root may explicitly execute stage-qualification.py from the reviewed checkout
to create a new private /opt/asr-maintenance-568-qualification tree. It runs
the source tests and transient crash fixture from the copied root-owned
files. It refuses to overwrite an existing destination. No real unit is
installed or enabled and no existing schedule is modified. The successful
root crash fixture on 2026-12-16 verified durable proof and terminal cleanup;
the staged installation rehearsal is separate and remains pending.

Monitoring copy and verification candidates use separate fixed templates and
daily Arizona identities with verified artifact digests. Their timers retain
the existing schedule and random delays; do not install or enable them yet.
The previous root-owned staging tree passed but predates this increment.
The companion control-center worker changes, existing health-notification
semantics, direct/manual bypass removal and timer migration must be qualified
together.

The manual-source candidate is an explicit administrator-started system unit
with a fixed worker and invocation identity. It never runs the credential or
cold backup entry points and its result cannot replace the nightly result.
Monitoring notices use the existing health-monitor warning keys; real email
delivery and cutover still require qualification. Do not activate the
candidate units until interactive/manual routes and configuration writers
have been enrolled. The existing staged installation is an older snapshot.

The interactive candidate is local administrator-only and runs a fixed
existing worker as josh in a PTY. It does not grant sudo permissions or
perform automatic credential/cold captures. Run qualify-interactive-fixture.py
only from an authorized interactive root terminal; it uses synthetic Python
workers and an isolated journal, not real backup scripts. Actual PTY
qualification remains pending. The companion enrollment marker must not be
created until the complete cutover and rollback procedure is qualified.

The owner-run harmless interactive PTY fixture passed on 2026-12-16.
The optional broker writer guard now covers candidate synchronous broker
requests and leaves frequent telemetry reads untouched. The enrollment
marker is not installed and must not be created: asynchronous updater/M17
routes, direct helpers, periodic writers, and host maintenance still require
integration. No production writer behavior has changed.

The candidate updater dispatch now uses the existing fixed worker and
recovery commands under the explicit writer enrollment marker. Its public
queue checks readiness and the pinned release offer, and the actual worker
rechecks admission. The broker still denies queue/recover under enrollment
until the complete migration is qualified. No installed updater was
replaced. Do not activate the enrollment marker.

The existing periodic container bridge recovery candidate shares nonblocking
coordinator exclusion without producing history rows every 15 seconds.
This exception is restricted to its existing idempotent runtime repair,
not durable configuration mutations. Busy and unresolved states defer
the repair; latency during real maintenance and postboot qualification
remain activation gates. No timer or enrollment marker was changed.

The APT candidate drop-ins preserve the existing 01:00 and 01:05 Arizona
timers and vendor service policy. The wrapper checks exact invocation,
durable admission, package database audit and worker quiescence; it does
not assert that every upgrade succeeded. Do not install the drop-ins until
manual package routes, recovery and notifications are qualified. Source
tests use fake commands only.

Beacon candidate mutation admission preserves the existing compatibility
and digest-bound maintenance permission checks. The candidate sandbox
drop-in is not installed. The #511 schedule remains a separate workstream;
integrate its reviewed result before activation. Interrupted Beacon
coordinator receipt recovery still requires exact verification.

Manual cold VM/volume archive verification candidates require an exact
snapshot identity and explicit local confirmation. Their companion
entry guard is not enabled. Archive verification does not establish
guest boot or application startup; no real restore was performed.

The M17 connector candidate publishes exact consumed/discarded command
identity in its existing state update. A fresh dual-link terminal proof
is necessary; a queued response is never enough. The coordinator's
asynchronous M17 admission and recovery remain gated. No new polling or
live M17 action was introduced.

The M17 admission adapter candidate durably binds the exact command and
boot before queue submission, and reconciles only a matching terminal
proof without replay. It has no production caller yet. Do not enable the
broker M17 mutation path until fixed queue writer and recovery integration
are qualified.

A second inert root-owned qualification stage is prepared at the fixed new
destination /opt/asr-maintenance-568-qualification-v2. It preserves the
original stage and contains 54 reviewed candidate files. Local M17
reconciliation is reference-scoped and Virtual-only; synchronous non-M17
Net Bridge mode changes own their admission in the fixed helper. The
remaining direct and nested writer paths and actual installed qualification
must be completed before enabling either enrollment marker. Do not activate
the candidate systemd units or run an actual update during staging.

## Integrated root-owned rehearsal result — 2026-12-16

Owner ran the v2 staging script from source commit
`21acc72a66077f4f18d8b701367d4c41929ad5f1`. All 79 source tests passed
(14 core, 31 adapters, 6 interactive, 8 writers, 8 APT, 4 M17 proof,
8 M17 adapter). The isolated crash fixture, system-manager invocation and
cgroup fixture, and unprivileged interactive PTY fixture all passed.
The root-owned v2 tree exists; the output explicitly confirmed production
units and schedules unchanged. This is fixture evidence, not production
cutover, actual backup, reboot, or audio qualification.

### Remaining cutover review

- Done in source (2026-12-16, commits 8081a319, 9fef2ae8): direct
  standard-link, managed DMR, YSF, P25 and NXDN control entry points own one
  admission each and the broker passes them through, so direct, timer and
  broker calls share exclusion. Read-only input validation runs before
  admission, so a rejected request does not leave recovery pending.
  Installed qualification of these paths is still required.
- Done in source (2026-12-17): the broker passes updater queue/recover and
  M17 browser mutations through to their fixed helpers, which own durable
  admission (updater: exact offer plus ready coordinator, then the fixed
  worker and recovery unit; M17: exact command binding before queueing).
  M17 now waits up to 20 seconds within the request for the connector's
  own terminal proof, and reconciles an earlier confirmed change before a
  new one without resubmitting it. A queued response is still never
  completion; an unconfirmed change keeps maintenance held for review.
  Installed qualification of these paths is still required.
- Verify companion control-center entry guards and migration of all existing
  timers, backup notification delivery, and manual recovery routes together.
- Integrate the independently reviewed Beacon #511 schedule and #555
  authority changes; measure Pi 3B suitability, complete installed
  qualification and rollback, then verify signed three-node ASRPlus admission.

Do not create enrollment markers, replace production services or start an
actual update on the strength of the v2 fixture result alone.

## Root-owned v3 rehearsal result — 2026-12-17

Owner ran stage-qualification.py (v3 destination), qualify-crash-recovery.py
and qualify-systemd-fixture.py --system from source commit
`0f844d664ff1bba5fa98b6e65f434d22407e2339`. All staged unit tests passed;
crash recovery (4 checks), system-manager fixture (3 checks) and the
root-owned staged coordinator passed; production units and schedules were
unchanged. The interactive PTY fixture was not rerun (passed 2026-12-16;
unchanged). Evidence: /home/josh/qa-evidence/asr-568-root-20261217/.
This is fixture evidence, not cutover.

Enrollment markers live in the root-only directory /etc/asr-maintenance
(0755). The previous /etc/allscan-reimagined location is group-writable by
the web server, so the path safety check would have rejected every marker
and refused every enrolled operation, including backups.

## Backup timer cutover

`sudo bash ops/maintenance-coordinator/cutover-backups.sh` installs the backup
units, enrolls only the backup routes, verifies one monitoring restore check and
one real encrypted backup, then replaces the three user timers. It rolls back on
failure; `... cutover-backups.sh rollback` returns to the user timers later.
Writer enrollment, APT, beacon and reboot routes are not changed.
