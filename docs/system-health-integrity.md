# System Health and Configuration Integrity (#131, #556)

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

If that loopback HTTPS certificate names the node's DNS name rather than
127.0.0.1, or HTTP redirects to the node's named HTTPS site, ASR checks the
node's enabled Apache HTTPS sites by itself. It still connects only to
127.0.0.1:443, first with normal certificate trust and then with the exact
root-owned certificate Apache is configured to serve. Most self-signed and
named HTTPS nodes need no setting.

When no hostname is configured, the check also reads each enabled Apache HTTPS site's
certificate: first its Subject Alternative Name, then, for older certificates with none
(such as Debian's default self-signed one), its Common Name. It connects only to
127.0.0.1 and still verifies the exact root-owned certificate Apache serves (#933).

To override that, for HTTPS virtual hosts whose certificate identifies a DNS hostname rather
than 127.0.0.1, an administrator may set the actual certificate hostname via
a systemd drop-in for `allscan-reimagined-post-reboot-health.service`:

```ini
[Service]
Environment=ASR_HEALTH_HTTPS_HOST=radio.example.org
```

Use the node's real hostname, not the example. The probe connects only to
127.0.0.1:443 using that hostname for TLS and virtual-host selection.
The certificate must match the name and be trusted. Either install the
appropriate trusted CA, or, for a self-signed certificate such as Debian's
default `/etc/ssl/certs/ssl-cert-snakeoil.pem`, add the exact public
certificate file Apache uses (its `SSLCertificateFile`):

```ini
Environment=ASR_HEALTH_HTTPS_CAFILE=/etc/ssl/certs/ssl-cert-snakeoil.pem
```

The probe then trusts only that certificate for this loopback request; the
default CA bundle is not used. The file must be a root-owned, non-writable
regular public certificate (not a symlink or private key) in root-owned
directories, and requires `ASR_HEALTH_HTTPS_HOST`. Never disable verification.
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

## Node-owner instructions

Open **Admin → System Health & Integrity**. The first sentence describes whether the reported core node services are responding, not whether every bridge or live audio path works. Open **Node operation** for local service and connection problems or **Installed files and settings** for installation and configuration problems. Each check explains what happened and what to do. Use **Technical details** only when troubleshooting or asking an administrator for help.

A red or yellow indicator does not automatically mean your node is offline. A disconnected bridge, an unapproved settings change, or an unavailable provider report is different from an unavailable radio service. Historical results are explicitly identified; wait for a current report before acting on them.

If saved settings need approval, first review them in Settings. Open **Review and approve settings**, then **Open settings review**. The preview shows the current node number, supported bridge assignments and selected general settings. Passwords and advanced settings are not displayed; review them separately in Settings. The previous approval stores a digest, not old configuration values, so it cannot reconstruct a before-and-after comparison. Use your known-good backup or change records if a change is unexpected.

When the settings are correct and intentional, check the explicit confirmation box and choose **Approve reviewed settings**. This records the exact reviewed configuration without modifying it, restarting services, or restoring a backup. If the configuration changes during review, the previous approval changes, the review expires, or approval is not confirmed, open a new review. The existing automatic report will reflect successful approval on its next run. This workflow requires the native installed administrator approval helper. Layered Docker installations do not provide the host health timers or this approval helper; their missing reports are not evidence of an outage. Use the host administrator’s monitoring tools. If the helper is unavailable, ASR explains the limitation and does not offer a nonfunctional approval button.

## Review configuration drift

The drift audit compares native API bytes and release assets. Separate
ASRPlus projections retain their own approved-hash checks. It also validates
config.json and compares the bytes with the operator-reviewed SHA-256 in
`/etc/allscan-reimagined/health-config.sha256` (root-owned, mode 0600,
one 64-character lowercase digest). The normal Settings save may temporarily or persistently make config.json owned by the installed web service account; the audit accepts only root or that specific account in the protected configuration directory. The approval record and ticket remain root-owned, and a settings save in progress is reported as unverified rather than an outage. Missing baseline is explicitly reported
as unqualified; it is never enrolled automatically. The explicit administrator approval workflow records the reviewed configuration. The automatic audit remains read-only. Review intentional
administrator and runtime-intent changes before updating the baseline. No
configuration contents or baseline digest are exposed in the report. The explicit review preview returns only a small allowlist of non-secret values, with a short-lived, single-use ticket bound to the signed-in account and exact configuration bytes. The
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

## HTTPS through Tailscale Serve or another local proxy

Settings saves and browser rollback only accept requests that come from the
node's own address. When Tailscale Serve publishes the dashboard over HTTPS
and forwards to Apache on `http://127.0.0.1:80`, ASR adds that node's own
Serve name (with the port, when it is not 443) to
`/etc/allscan-reimagined-trusted-loopback-tls-hosts` during install and update.
Other names already in the file are kept. For a different local HTTPS proxy, an
administrator adds the exact public hostname to that root-owned file, one per
line. For a proxy on another computer, see the Admin guide.
