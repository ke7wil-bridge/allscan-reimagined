# Issue #123: Multiple DMR Network Gap Report

Date: 2026-12-21  
Baseline: `main` at `a645ada603334dc1da929acbbc9988b612c3f40c`

## Conclusion

The core feature is already on `main`. Pull request #535 added independently
configured DMR Standard Bridges, and later changes removed BrandMeister (#649),
put the network name on each card (#664), and fixed per-card talker routing when
several DMR bridges exist (#677).

Issue #123 should remain open for live acceptance, not another overlapping bridge
implementation. The principal remaining gate is simultaneous, two-way radio audio
on multiple networks with no cross-network leakage. The issue's latest owner update
also leaves human audio quality and QSO One unverified.

## Present on `main`

- Provider profiles for TGIF, FreeDMR, DMR+ / IPSC2, System X, AmComm, VKDMR,
  and a custom MMDVM Homebrew master. BrandMeister profiles and
  `*.brandmeister.network` custom masters are refused by policy.
- Per-bridge master host, port, password, DMR ID/ESSID, talkgroup, timeslot, and
  network options. TGIF retains its legacy defaults and rendering.
- A private AllStar transport node, UDP port block, Analog_Bridge,
  MMDVM_Bridge, vocoder, services, credential, roster, and policy state for each
  Standard Bridge.
- Collision checks for node/endpoint ownership and duplicate DMR ID/ESSID use on
  the same master. Separate ESSIDs or masters remain independent.
- Network capability metadata. TGIF moderation is native; the other supported
  profiles accurately identify Kick/Ban as local enforcement and do not claim a
  provider-wide action.
- Legacy migration that records an absent network as TGIF, preserves unrelated
  fields such as `manualDisconnect`, creates a backup, and is idempotent.
- Independent dashboard identity and activity: cards include the DMR network name,
  and named MMDVM logs are routed to their owning cards.
- Existing Standard Bridge recovery/manual-disconnect behavior applies per bridge.
  The DMR Net Bridge remains TGIF-only.

The repository's focused offline self-test covers side-by-side TGIF, FreeDMR, and
System X installs; separate nodes, ports, services, credentials, and policy files;
identity collisions; migration; TGIF compatibility; network gates; and the settings
payload. A local rerun during this review stopped before the assertions because this
Mac's `python3` is 3.8.6 and the current test code uses built-in generic type syntax
that requires a newer interpreter. The same self-test passed in the #535 VM report.

## Live evidence already recorded on issue #123

On test node 641893, TGIF, FreeDMR, DMR+, System X, AmComm, and VKDMR authenticated
and returned the full three-second headless parrot sample. The Custom ADN Systems
profile authenticated but returned only 0.5 seconds. A later live-traffic check
confirmed that bridge cards and the talker list show the correct callsign.

This is strong transport evidence, but it is not the requested human radio test and
does not prove simultaneous two-way audio or isolation while bridges are linked.

## Remaining gaps

1. **Live multi-network voice acceptance:** key up through each configured network
   and verify intelligible audio in both directions while at least two DMR bridges
   are active. Confirm that traffic appears only on the intended bridge/path.
2. **Upgrade compatibility:** upgrade a node with an existing TGIF bridge and verify
   unchanged operation, TGIF labeling, credentials, talkgroup, and manual hold.
3. **Network-options proof:** verify an option such as `TS2=91` at a FreeDMR or DMR+
   master, not only in generated configuration.
4. **Moderation isolation:** verify that TGIF Kick disconnects the network session,
   while a non-TGIF Kick is clearly reported and enforced only as the local one-minute
   mute. Verify Ban/Unban state does not cross bridge boundaries.
5. **Lifecycle isolation:** edit and remove one DMR bridge, then confirm the other
   bridge's node, services, credential, connection, and audio are unchanged. Reboot
   once and verify configurations and manual-disconnect overrides persist.
6. **Human quality/QSO validation:** listen for clipping, truncation, delay, and
   intelligibility on each retained profile; run QSO One on each. Recheck the partial
   ADN Systems result or classify that master/profile as unqualified.
7. **Desktop/mobile controls:** as an administrator, verify per-card status,
   Connect/Disconnect, manual hold, and capability wording at both layouts.

## Architecture requirement to disposition

The November scope comment requested explicit adapters for distinct protocol and
authentication families. The implementation instead uses provider profiles over one
transparent MMDVM Homebrew proxy for the compatible networks. Live authentication
and parrot results show that this common adapter works for the tested masters.

Before closing #123, the owner should either accept the common Homebrew adapter as
satisfying the compatible-provider scope or track truly different protocol families
in a separate enhancement. Do not add provider-specific adapters without a concrete
protocol gap and an opt-in test target.

## Safe acceptance sequence

1. Record the ASR version, bridge inventory, node/port ownership, and a recoverable
   configuration backup on the disposable test node.
2. Complete the existing-TGIF upgrade check before changing its bridge.
3. Test one non-TGIF bridge alone, then TGIF plus that bridge together. Keep unrelated
   bridges unlinked so leakage is observable.
4. Run the voice, options, moderation, manual-hold, edit/remove, reboot, and responsive
   UI checks above. Record PASS/FAIL per network and exact master endpoint.
5. Repeat for retained profiles. Skip BrandMeister. Treat dead or partial masters as
   unqualified rather than changing production behavior to accommodate them.
6. Close #123 only after the simultaneous two-way voice and isolation checks pass, or
   move any explicitly deferred acceptance item to a named follow-up issue.

## Concurrent pull-request boundary

Open pull requests #689 and #690 modify bridge control behavior and/or bridge UI/API
authorization. This report intentionally changes documentation only. After those PRs
land, re-run the administrator Connect/Disconnect and manual-hold acceptance steps
against their merged behavior; do not resolve conflicts by copying bridge code into
this work.
