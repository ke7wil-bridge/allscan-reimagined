# Shared Favorites (#326) — draft implementation plan

Tracking issue: https://github.com/ke7wil-bridge/netoholics-vps/issues/326.

**Not yet an installed feature.** This first isolated slice implements validated
ordered list snapshots, fingerprints, reconciliation decisions, and a pure
compare-before-apply decision. Nothing reads or changes a running node yet.

- The network setting defaults to off.
- An offline node is not an empty list. A first mismatch needs a decision.
- A master edit can push only to a member whose actual list matches its last
  confirmed baseline. A changed member prompts for reconciliation.
- The operator can keep either list or merge with an explicit choice per
  differing entry (including deletion) and an ordering choice. Order-only
  drift is reported separately from entry changes.
- Revalidate both lists against the preview before acting; repeat the prompt if
  either changes. The member must independently compare its current list with
  the signed expected fingerprint under the same lock ASR uses.
- The canonical general list is the initial supported scope. The format adapter
  refuses ambiguous sections, duplicate node IDs, unauthorized link commands,
  inconsistent order and unsupported metadata rather than silently flattening
  them. Node-local origins are normalized to the local-node placeholder;
  descriptions, colors, list order and link mode are preserved.
- Never mark a node in sync based on a sent update alone. Re-read actual state
  and verify the signed acknowledgment's observed fingerprint against the
  desired list, then update the baseline. The integration must authenticate
  and bind that acknowledgment to the intended member and policy revision.

## Remaining integration after PR #693 merges

1. Rebase on current main. Integrate with the existing signed policy registry,
   member policy application and authenticated status paths; use fresh signed
   member observations, bind decisions to the specific hub and actual hashes,
   and avoid accepting unsigned caller data as policy authority.
2. Read the canonical INI and ASR metadata under the Favorites lock. Add a
   crash-safe transaction for both files, preserving owner, mode, unrelated
   metadata, backups and non-shared files. Confirm re-read fingerprint. Make
   failure or a changed lock-time fingerprint visible; never overwrite silently.
3. Add master orchestration with persistent confirmed per-member baselines,
   signed delivery/acknowledgment, retry and offline catch-up. Keep the master
   as source of truth; on choosing a member/merge, explicitly update master
   via the same CAS and prompt other independently edited members.
4. Add the off-by-default toggle, per-hub status and plain-English difference
   dialog with per-entry and whole-list choices. Keep the existing ASR admin
   authorization, CSRF and signed channel checks.
5. Package and test the complete signed/apply/acknowledge flow, including
   rejected signatures/replay, concurrent edits, disabled state, stale
   decisions, offline nodes and recovery from incomplete transactions.

No live-node installation or server/service changes are in scope.
