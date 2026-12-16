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
and empty cgroup before releasing admission. Uncertain or interrupted
operations remain held; recovery never launches the backup a second time.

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
