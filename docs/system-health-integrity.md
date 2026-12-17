# System Health and Configuration Integrity (#131)

The existing five-minute health timer checks local core services and managed
AllStar bridge links, including Zello. Missing link evidence is not proof of
connectivity. Opted-in fixed-link recovery uses the existing timer, honours
manual holds, and backs off failed link attempts per target. These checks do
not prove remote protocol registration, audio delivery or end-to-end API
availability. Do not use a service restart as a substitute for that evidence.

Enabled native EchoLink installations resolve `chan_echolink.so` from
`astmoddir` (with Debian multiarch and legacy fallbacks). The bounded local
`echolink dbget` lookup is diagnostic only: a cached entry is not proof of
current registration. The existing five-minute health job also reads the
provider's public Current Logins snapshot for enabled, loaded, configured
EchoLink instances. It requires a complete snapshot, a recent provider UTC
sample, and an exact callsign/node match; stale, unavailable, and missing
registration are distinguished. No login, radio traffic, or extra timer is
created. Broadcastify keeps its local service/FIFO check and, when explicitly
configured, queries the provider's Feed Owner API for the exact feed.

Broadcastify credentials are optional and must be stored in the root-owned,
mode 0600 file `/etc/allscan-reimagined/broadcastify-health.json`:

```json
{"schema":1,"streams":{"BCSTFY":{"feedId":"1234","username":"owner","password":"secret"}}}
```

The request is an eight-second bounded POST to the fixed HTTPS provider URL;
proxies and redirects are disabled. Credentials are never returned, cached or
placed in argv/URLs. Successful status is cached without credentials under
`/run`, bound to the feed ID and protected owner; provider failure is unavailable initially and stale after 15 minutes.
An explicit offline response is a failure, and the next online response clears
the indicator. The probe verifies provider ingest state, not audio content.

For managed Beacon and Zello cards, the health check also reads existing
protected vendor status files. A connected local Asterisk link is not
reported as full health if the vendor transport is disconnected, stale,
or unverified. Manual disconnects and explicit vendor holds are honored.
These checks do not initiate external traffic, reconnects, or restarts.

## Local dashboard API (Beta 8.9.3)

The existing anonymous health probe checks the fixed local auth-status endpoint.
HTTP-only nodes continue to work. If the local HTTP endpoint redirects to the
same loopback HTTPS endpoint, the probe tries HTTPS once and requires a valid
certificate and the expected JSON response. It never follows other redirects.

For HTTPS virtual hosts whose certificate identifies a DNS hostname rather
than 127.0.0.1, an administrator may set the actual certificate hostname via
a systemd drop-in for `allscan-reimagined-post-reboot-health.service`:

```ini
[Service]
Environment=ASR_HEALTH_HTTPS_HOST=radio.example.org
```

Use the node's real hostname, not the example. The probe connects only to
127.0.0.1:443 using that hostname for TLS and virtual-host selection.
The certificate must be trusted by the host's CA store and match the name;
install the appropriate trusted CA if necessary, never disable verification.
Reload systemd after editing the drop-in and let the existing timer run.
The health result distinguishes certificate, redirect, HTTP and response
failures and gives the administrator the next action. No new timer, credentials,
external network request, or service restart is required.

## Menu health alerts

The Admin > System Health & Integrity path displays the same yellow or red
dot at every menu level when attention is needed. Red takes priority over
yellow; warnings, unavailable, stale and explicitly unverified reports are
yellow. Healthy reports show no dot. Only administrators see the indicators.
A single shared dashboard reader uses existing cached reports once per minute
while visible; opening the panel does not start another poll. No new server
probe, SMTP relay or email setting is required.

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
retry, menu alert state, exact native API
content, reviewed config drift and confirmed offline backup/repair/rollback.
On the isolated Dev3 environment, a transient systemd test service recovered
from a real forced failure; an independent control service remained
unchanged. The saved/active comparison
identified an actual mismatch in the existing isolated Docker fixture;
its config was not changed. Installed native recovery, live configuration repair, remote protocol checks, and coordinated
isolated projection interruption/route acceptance remain separate gates.

Rollback restores the selected release’s two managed health service and timer
definitions together with the helpers. This prevents older helpers from
receiving newer unsupported flags. Existing administrator drop-ins remain
untouched, and incompatible reports are removed before timers resume.
