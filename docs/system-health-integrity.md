# System Health and Configuration Integrity (#131)

The existing five-minute health timer checks local core services and managed
AllStar bridge links, including Zello. Missing link evidence is not proof of
connectivity. Opted-in fixed-link recovery uses the existing timer, honours
manual holds, and backs off failed link attempts per target. These checks do
not prove remote protocol registration, audio delivery or end-to-end API
availability. Do not use a service restart as a substitute for that evidence.

For managed Beacon and Zello cards, the health check also reads existing
protected vendor status files. A connected local Asterisk link is not
reported as full health if the vendor transport is disconnected, stale,
or unverified. Manual disconnects and explicit vendor holds are honored.
These checks do not initiate external traffic, reconnects, or restarts.

## Opt-in alerts

In the ASR Admin menu, open System Health & Integrity and enable
System Health Email Alerts, enter one recipient and save. Only authenticated
administrators and superusers can view or change these settings; server-side
same-origin and administrator checks protect both endpoints. Alerts default
to disabled. Native installations require a working local SMTP relay on
127.0.0.1:25; enabling alerts does not provision a relay. Unsupported Docker
installations show settings unavailable.

The recipient is stored in a root-owned private mode 0600 file under
`/var/lib/allscan-reimagined-health`. A legacy root-owned recipient file
`/etc/allscan-reimagined/health-alert-recipient` remains readable until
settings are saved, when it is retired. Disabling clears the recipient;
changing recipients or disabling resets the incident state. The timer and
settings writes share a private lock. No email address is exposed in the
public health report. The existing five-minute timer submits an alert after
two consecutive failed checks and one recovery notice when the incident
clears. SMTP rejection is retried. Mail relay acceptance is not inbox
delivery; a crash between relay acceptance and state persistence can duplicate
mail. Installation never infers a recipient.

## Review configuration drift

The drift audit compares native API bytes and release assets. Separate
ASRPlus projections retain their own approved-hash checks. It also validates
config.json and compares the bytes with the operator-reviewed SHA-256 in
`/etc/allscan-reimagined/health-config.sha256` (root-owned, mode 0600,
one 64-character lowercase digest). Missing baseline is explicitly reported
as unqualified; it is never enrolled automatically. Review intentional
administrator and runtime-intent changes before updating the baseline. No
configuration contents or baseline digest are exposed in the report. The
timer also compares configured managed nodes with actual app_rpt local
nodes using the existing node-layout validator (including shared Net
Bridge 1999), without demanding local nodes for display-only cards.

The runtime drift audit also checks optional ASRPlus isolated projections against
the active native API using the existing reviewed projection preflight. A stale,
tampered, missing enrolled, or unenrolled legacy projection is reported for
administrator review; a matching legacy guard is not proof of reviewed bytes.
No registry or projection is changed by this audit.

## Confirmed repair and rollback

Do not automatically overwrite an administrator's configuration. For a
reviewed native API mismatch, use supported ASR reapply/rollback after
checking the installed version and approved ASRPlus projections. For
configuration drift, review the difference locally. Preserve an encrypted
pre-repair backup and use the existing supported backup recovery preview and
confirmation flow. The prepared-tree restore can be rehearsed offline
without touching installed services; retain both the reviewed archive and
the pre-repair archive for a separately previewed rollback. Native portable
recovery has narrower supported scope and requires actual runtime evidence;
do not treat an offline prepared-tree result as a live installation pass.

The new focused regression covers Zello link omission, bounded link
retry, notification lifecycle via a fake SMTP relay, exact native API
content, reviewed config drift and confirmed offline backup/repair/rollback.
On the isolated Dev3 environment, a transient systemd test service recovered
from a real forced failure; an independent control service remained
unchanged. Real loopback SMTP received one failure and one recovery
message in a private network namespace. The saved/active comparison
identified an actual mismatch in the existing isolated Docker fixture;
its config was not changed. Installed native recovery, external mail
receipt, live configuration repair, remote protocol checks, and coordinated
isolated projection interruption/route acceptance remain separate gates.

Rollback restores the selected release’s two managed health service and timer
definitions together with the helpers. This prevents older helpers from
receiving newer unsupported flags. Existing administrator drop-ins remain
untouched, and incompatible reports are removed before timers resume.
