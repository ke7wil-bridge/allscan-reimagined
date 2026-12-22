# Shared Favorites (#326)

Tracking issue: https://github.com/ke7wil-bridge/netoholics-vps/issues/326.

This is the source implementation, tested offline only. No live nodes
have been installed or changed.

## Operator behavior

- In ASRPlus, open Rules → Shared Favorites. The switch defaults to off.
- The master holds the canonical general ASR Favorites list. Edit that list
  in ASR itself. A member whose list matches its last confirmed baseline
  automatically gets master edits during the next authenticated pulls.
- A new or independently edited member prompts for reconciliation. Choose the
  master list, the member list, or individual entries and list order. An
  empty list is intentional; an offline member is never treated as empty.
- A member/merge choice updates the master's list under the same lock and
  compare-and-swap as a member update. Other members' independently changed
  lists still require their own choice.
- Turning sharing off leaves each node's current list in place. It does not
  restore historical lists. In-flight requests may finish; future pulls
  revoke the signed opt-in/update. Refresh after reviewing differences.
- Only the canonical general list is supported, not arbitrary command lists,
  legacy sections, ambiguous duplicates, or per-node auxiliary files.
  Unsupported data is refused rather than silently flattened. Node-local
  origin placeholders, label, description, color, link mode and order are
  preserved.

## Integrity and storage

The pinned SSH member status returns an observation signed with the existing
per-member policy acknowledgment MAC and a distinct observation kind. It is
bound to hub, node, revision, hash, fingerprint and a 90-second freshness
window. The master alone issues policy updates; the member accepts a one-shot
CAS envelope only when its preceding verified policy revision/hash matches
the envelope and the window has not expired. Reissuing a historical policy
cannot replay the old CAS. An already-applied revision cannot write again.

The master records confirmed baselines only from fresh, authenticated actual
read-back observations. A member's signed policy response also reports
the actual CAS result/confirmed fingerprint. A failed write or changed
fingerprint is not counted as synchronized. Other policy fields are preserved
when Favorites policy settings change.

The storage adapter uses the installed ASR manager, the same
`/run/allscan-reimagined/favorites.lock`, and the manager's parser and atomic
writer. Before editing the two files it verifies round-trip bytes and writes
an exclusive, root-only durable before/after journal at
`/var/lib/asrplus/favorites-transaction.json`. It retains file owners/modes and
unrelated metadata. Afterwards it reads the files under the lock and compares
their actual fingerprint. If the transaction is interrupted or verification
fails, it leaves the journal and blocks further sync instead of silently
guessing which version to keep. An administrator must review/recover the two
files and journal together; there is intentionally no automatic restoration
or deletion of a recovery journal. This is a fail-closed two-file transaction,
not an atomic rename of both files at once.

All nodes need a package version supporting the new signed settings before
enabling sharing. Mixed-version nodes may refuse the new policy and remain
unavailable; verify the fleet is compatible first. Members with clocks more
than the freshness window apart will not receive a Favorites update.

## Verification

Offline tests (including `test_favorites_behavior.py`, a two-member walk through
off-by-default, master edit, offline catch-up, drift prompt, reconcile and off): `python3 -m unittest discover -s asrplus/tests -p 'test_favorites*.py' -v`.
Coverage includes actual ASR parser/lock/writer in temporary roots, signed
master/member policy exchange and real member endpoint, wrong identity and
signature, stale decisions, replay, concurrent list edits, off/on, interrupted
storage, menu, HTTP admin/origin checks and merge request framing. Package
assembly and existing policy/agent/DTMF/settings-backup tests are also run.
No real SSH connection, browser visual qualification, live-node install,
service mutation, merge or release was performed.
