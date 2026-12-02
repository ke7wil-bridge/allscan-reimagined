# QSO One Beacon — qualification and operator checklist (#392)

## Integration
Beacon is an optional native ASL3 Standard Bridge. ASR does not bundle the
vendor executable. Installation downloads the external runtime only after
operator approval and checks the vendor SHA256 manifest over HTTPS. The
manifest is not an independent cryptographic signature. Use only a linked
system authorized for the local AllStar node.

In Settings > Bridges, choose Beacon (QSO One), review Check Setup (default
private transport 1006), then approve the download and any required Asterisk
restart. Enter the node-specific link key only in the installation form.
An existing compatible runtime can be adopted without entering a key or
downloading anything. Never put a link key in an issue or diagnostic log.
An adopted external runtime can be detached; removing it is not ASR's
responsibility. ASR-owned installations have explicit update/removal controls
with protected rollback backups.

The dashboard separates digital room connectivity from AllStar transport.
Incoming Beacon audio is TX; outgoing AllStar audio is RELAY. Only incoming
talkers populate Last Talker and TX history. Roster counts and meters require
fresh authoritative evidence. Kick is room-scoped; Ban uses the shared Global Ban policy. Moderation
requires the room owner's explicit linked-system permission.

## Evidence — December 2, 2026
- Full release build at 2cf0c66 passed; unpublished archive SHA256
  654b7dffd2d86f28602b0d39040d3a45b4c9301628b5e12ad9e038e80083e5db.
- Fresh ASR on isolated local node 1999, real local Asterisk transport and
  installed collector with simulated vendor status: PASS.
- Browser fixtures for setup consent/key handling and dashboard controls:
  PASS; added to release gate after the full build (be68811, 0e17a17).
- 641893: real existing vendor v1.1.2 runtime adoption, fresh live status,
  authoritative roster, disconnect/hold, reconnect, both gain directions,
  and restored zero gains: PASS. No Asterisk restart required for adoption.
- Operator confirmed audio in both directions. Vendor counters independently
  showed AllStar-to-Beacon 2 keyups/17.9s and Beacon-to-AllStar 1 keyup/2.6s.
  Incoming TX history and last talker also observed.
- Test Beacon disabled/stopped after testing; MasterHub restored with fresh
  connected status and T1006. No production ASR upgrade or Asterisk restart.
- Existing runtime adoption changes were backed up on test node under
  /var/lib/allscan-reimagined/bridge-setup/backups/1796222225837658776-beacon.

## Final implementation acceptance — December 2, 2026

- Real ASR-managed fresh installation on isolated test node 641893, transport
  1011, authenticated dashboard/roster and two-way audio passed. Existing
  runtime adoption was also verified.
- Update check returned already current; no files changed and no restart.
  Replacing the runtime with a newer vendor version is not yet qualified.
- Owned-runtime uninstall passed after the approved test-node Asterisk restart:
  only Beacon-owned files and the exact transport block removed; other bridges
  preserved, main node healthy, and rollback backup verified.
- MasterHub 674982: Beacon adopted as external-owned, transport 1006. Live
  controls, authoritative roster, talker cards and incoming-only activity
  accepted. Selective activation of exact owner-approved head
  `0ad5a70fd9070212957ffe9d7a7d9414b842d422` passed release gate 46937953247.
  PR #393 merged as 95d61cab. Final hotfix did not restart radio services.
- Live global ban, expiry, denied rejoin and centralized unban acceptance is
  expressly deferred by the owner to Doug and Thomas. Mock tests are not
  evidence of actual live enforcement. No unrelated participant is a test target.
  Remaining operator qualification is tracked separately in the private
  Netoholics repository. Confirm external runtime authorization and complete
  remaining release gates before publishing a release.

## Single-room test safety
Pause production linked system in QSO One before enabling the isolated test
system. Verify production room disconnected and test runtime isolated.
Never run both paths into the same AllStar network. When finished, stop and
disable test runtime first, pause test linked system, enable production
linked system, and verify production room plus T1006 and other links.

### Global Ban acceptance (owner clarification)

All ASR/ASRPlus Beacon Ban controls use the existing Global Ban callsign
policy and durations (15m, 1h, 1w, 30d, permanent). Kick remains exact
and room-scoped. Vendor room ban inventory is read-only from dashboards.
The Global Ban helper mirrors exact base calls and observed normalized
aliases through the room adapter, retains ASR-owned entries until global
unban/expiry, preserves pre-existing vendor bans, and reports incomplete
enforcement when the room, roster, acknowledgement or ownership is
uncertain. Unsupported prefix/other identities are not reported verified
on Beacon.

Release gates: isolated authorized vendor-room validation of offline
callsign bans and alias behavior, exact ban-list confirmation, actual
blocked rejoin, expiry/unban and rejoin, interrupted reconciliation,
network hub fan-out and existing policy migration review. Do not exercise
these against non-consenting live participants. Existing external bans
must not be silently adopted or removed.
