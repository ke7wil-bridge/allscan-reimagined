# AppAuth compatibility qualification — ASR #457 / Netoholics #123

## Operator impact

AppAuth is the upstream AllStarLink application-authentication transition, **not** a replacement for direct IAX/SIP node credentials. ASL3/Appliance operators should use their upstream-supported normal software update; do not paste credentials or tokens into issue comments. Upstream announcement dates recorded in #457: legacy application authentication ends **June 3, 2027**; legacy node application acceptance ends **December 6, 2027**. Confirm any revised upstream deadlines before notifying operators.

## Safe test prerequisites

1. Use only an owner-authorized, already existing and idle development VM. Do not create a VM or change a production hub.
2. Confirm ASL3 package version and that its installed `[allstar-public]` dialplan uses the upstream AppAuth validation endpoint. Record **version and boolean presence only**, never authentication headers, tokens, or full requests.
3. Have an authorized tester initiate a legitimate AppAuth client connection using upstream instructions. Do not ask them to disclose their password or token; no automated login against upstream without approval.
4. Capture redacted, timestamped observations of the connection, client callsign, IAX channel name and disconnect. Redact IPs, secrets and session identifiers before posting evidence.

## Acceptance matrix

- [ ] AppAuth client connects; its callsign is accurately displayed in Connected Clients.
- [ ] Current/last talker and recent activity reflect actual incoming client transmissions (not relay chatter).
- [ ] Exact named-client disconnect drops only the intended IAX2 channel; ambiguous or stale matches are refused.
- [ ] Kick/ban and authorization restrictions work for that callsign without granting a read-only operator write access.
- [ ] Stale sessions clear after disconnect/reconnect; no unrelated client is affected.
- [ ] Legacy application coexistence, **only where upstream still supports it**, is documented without assuming a legacy login is available.
- [ ] Direct IAX/SIP credentials, normal AllStar links, digital bridges and rollback retain their existing behavior.
- [ ] Coordinate Netoholics #123 before any deployment; get explicit deployment authorization.

## Evidence already available

- Offline identity tests: `npm run test:appauth:identity` (27 assertions).
- Named-client browser drop test: `node scripts/asr-384-named-drop-browser-self-test.mjs` (390px and 1440px).
- Both tests are included in `scripts/asr-beta8-bridge-regression-self-test.sh`.
- Offline tests and a passing release gate do **not** prove a real AppAuth login, audio path or upstream compatibility.

**Release decision:** keep PR #463 in draft until live evidence and review are complete. No production changes are authorized by this checklist.

## December 7 read-only ASL3 node audit

A read-only guest-agent inspection of the **existing, running** `josh-asl3-dev-1` VM found `asl3 3.18.2-2.deb12` and `asl3-asterisk-config 2:22.10.1+asl3-3.10.9-1.deb12`. Its installed `[allstar-public]` context has AppAuth validation, `OHYES` rejection and returned callsign comparison, but extracts `CALLSIGN` via `${CUT(CALLERID(name),/,2)}` **without** `${TOUPPER(...)}`.

[ASL002 § Node-Side Usage](https://github.com/AllStarLink/Standards/blob/main/ASL002-App_Authentication.md#node-side-usage) calls for uppercasing the supplied callsign before comparing it with the uppercase result. The [current AllStarLink operator manual](https://allstarlink.github.io/adv-topics/appauth/) also demonstrates a `CUT()`-only (not uppercased) legacy-node stanza and says the validator URL is the normal ASL3 readiness check. This is a **spec-versus-packaged/documented implementation discrepancy**, not evidence of a general AppAuth outage. A lower-case client presentation *might* be refused if the downstream comparison is case sensitive; this has not been reproduced live. `dpkg -V asl3-asterisk-config` returned no modified packaged files and the installed package is already the current APT candidate, so simply reinstalling the same package is **not** an evidence-backed correction. No credentials were used, no outbound login attempted, and neither VM nor production configuration was modified.

Run the non-destructive audit as `python3 scripts/asr-appauth-dialplan-audit.py /etc/asterisk/extensions.conf` where the file is accessible. It prints only PASS/NOTE/REVIEW field names; the uppercase mismatch is informational because upstream packages and examples omit it, never secrets. Request upstream guidance on the ASL002/packaged-file discrepancy before choosing a correction. Recheck after a *new* upstream-supported package release or separately authorized test-VM configuration; do not edit a production dialplan under this PR. Follow with genuine AppAuth client acceptance when an updated client and authorized tester are available.

## Loaded Asterisk dialplan verification (December 7)

The existing `josh-asl3-dev-1` guest agent ran **read-only** `asterisk -rx "dialplan show allstar-public"`. The live Asterisk process confirmed the `allstar-public` context, `appauth/validate` endpoint, `OHYES` gate and returned-callsign comparison were **loaded**, not merely present on disk. The published ASL002-versus-package `TOUPPER` difference was likewise present in the active dialplan. This establishes the installed node-side control flow only; it does **not** establish real AppAuth token validation, successful connection or audio. No service restart or dialplan reload occurred.

## Live-test feasibility (December 7, read-only check)

The assigned, running `josh-asl3-dev-1` test VM has Asterisk running but **only loopback IPv4 and no IPv4 default route**, as checked inside the guest using its existing guest agent. The host-side SSH attempt also timed out. Therefore **do not ask an operator to connect a mobile/desktop AppAuth client to this VM**: it is not presently a reachable IAX endpoint for a real outside client. This is an environment constraint, **not** an AppAuth login failure. The VM was not reconfigured or restarted, and no credentials or tokens were inspected.

To complete live acceptance, first identify an **authorized existing, reachable, idle** ASL3 test node and confirm it is safe to receive a non-production test call. Only the node owner can authorize any network or firewall changes. Have an AppAuth-capable, up-to-date app and a consenting operator initiate one ordinary connection without sharing credentials. Capture redacted identity, control and audio evidence from the server; leave production hubs untouched. Preserve the original VM isolation.

### Additional existing test-node inventory (read-only)

`asr-beta-test-641893` has a non-loopback IPv4 address and the AppAuth validator reference in `extensions.conf`, but **no IPv4 default route** in its guest routing table. This was an inventory check only, not authorization to run an inbound client or modify its networks. A local address alone does **not** prove the upstream AppAuth validation API or the node are reachable by the test client. Preserve this node's ongoing QA workload; no test connection should be attempted until reachability and owner authorization are confirmed.

### Operator-friendly AppAuth client procedure (when a reachable test endpoint is approved)

For Android, the [DVSwitch Mobile user guide](https://dvswitch.org/Documents/Mobile/Android/DVSM/user-guide.html) documents version 3.1.1 (November 2026), with **IAX2 → Web Transceiver (WT)** described as the AllStarLink AppAuth portal. The operator opens **AllStarLink → WT Setup**, signs in using their Portal credentials *inside the app only*, selects their WT account, and dials the approved **test** node. They should report only whether connection succeeded, then transmit a brief supervised test and hang up. Do not paste passwords, login screenshots, tokens, or full caller IDs into an issue. The administrator checks redacted callsign, talker, disconnect and permission behavior. The client procedure is a documented candidate, not proof of a successful connection. No unapproved testing against a busy or production net.

### QSO One on Android — selected client for this acceptance test

The operator already uses **QSO One on Android**, so it is the preferred test client; **DVSwitch Mobile is not required**. The [official QSO One feature page](https://qso1.net/features) confirms **AllStarLink WT Mode** and IAX2 connections, but **WT support alone does not confirm that a particular app build uses the new AppAuth token exchange**. Do not report an AppAuth PASS merely because QSO One connects during the legacy WT transition.

When an existing authorized test node is confirmed reachable, the operator should update QSO One from Google Play and select **AllStarLink → WT Mode** (not Node Mode or IAX Direct). Login credentials are entered **in QSO One only**, never in ChatGPT, GitHub, or logs. The operator calls the specific approved test node, briefly transmits an identified test, and disconnects. The administrator validates the actual authentication path by **sanitized server-side evidence** (AppAuth endpoint or an upstream-authoritative indicator), then verifies talker, exact-channel disconnect, role permissions and stale-session cleanup. If the app's build cannot be shown to use AppAuth, classify this as **legacy WT compatibility** only; request developer confirmation of AppAuth support rather than guessing.
