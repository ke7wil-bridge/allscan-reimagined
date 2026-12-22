# Texas node 674984 preparation handoff

Prepared locally on 2026-11-23 from branch
`security/asrplus-security-completion` at commit
`97134aad3b587fdd9168c9fd0eaf4c4a336f3a86`.

This is an unzipped, email-friendly review folder. Every contained file is a
regular file. It contains no private key, HMAC key, password, bearer token,
session, credential, or production configuration export.

## Decision summary

- Texas is **design/preparation only**. It was not contacted or installed.
- Texas node `674984` is configured to use hub identity `texas` and signed
  commands in `required` mode from its first installation.
- Texas SSH identity and HMAC signing key are deliberately separate. The
  local parity tests confirm the agent and central examples agree on key ID,
  key path, hub, and node.
- Existing Kentucky, Phoenix, and KY2 production state was not changed.
- KY2 sandbox hardening exists as a reviewed local drop-in and passed offline
  syntax/contract verification. It is **not live-qualified** and remains the
  blocker before any required-mode cutover on the existing hubs.
- Release gate #129 is **not complete**. Its fail-closed self-test passes, but
  the documented disposable-node result remains `releaseQualified: false`
  and `releaseTests: not-run` because the full guest orchestrator is not
  implemented.
- The UK hub is planned and unvalidated. No security or signing parity is
  claimed for it.
- Issue #134 is intentionally excluded from this Texas handoff and must stay
  on its own acceptance/release track.
- Nothing here is a release approval, production approval, deployment plan
  authorization, or permission to create credentials.

Read `01-LOCAL-VERIFICATION.md` for exact results and blockers, then
`docs/texas-hub-674984-readiness-254.md` for the operator and host checklist.

## Folder map

- `docs/` — Texas readiness, signing/security evidence, activation gates, and
  the last read-only deployment inventory.
- `config/` — non-secret Texas/central examples plus the prepared KY2 sandbox
  drop-in for review only.
- `tests/` — focused Texas parity and required-mode/KY2 sandbox contract tests.
- `release-gate-129/` — the separate disposable-node gate status and self-test.
- `02-MAC-TRANSFER.txt` — exact desktop-transfer blocker and safe next step.
- `SHA256SUMS.txt` — checksums for every other handoff file.

## Before any future Texas action

Obtain Josh's separate, action-time approval and complete every unchecked
operator, provider, VM, identity, network, capacity, rollback, and isolated
failure-qualification item in the Texas readiness document. Start
telemetry-only, with no production radio link and no control polling.
