# Issue #434 optional passkeys: gap report and qualification plan

## Scope and baseline

This review compares issue #434 with `origin/main` at `a645ada6` on
2026-12-21. It is a source and test review only; no node, server, deployment or
production configuration was inspected or changed.

Optional passkey sign-in is already implemented on `main`. PR #537 introduced
the feature, PR #619 added existing-passkey confirmation for additional
enrollment and per-browser notices, and PR #680 fixed password-field focus in
the management dialog. This report does not propose a second implementation.

Draft PR #717 is separate work for issue #604. It changes
`scripts/asr-passkeys-browser-self-test.mjs`,
`scripts/asr-reapply-apache-self-test.py`, `scripts/asr-reapply.sh`, and
`src/App.tsx`; none of those files is changed by this report. Its explicit
password-controller link is relevant to final password-fallback qualification,
but should be reviewed and landed independently.

## Present on main

- Passkeys are disabled by default. Password sign-in remains available when
  passkeys are disabled, enabled, unavailable, revoked, or administratively
  disabled.
- The dashboard offers password and passkey choices together, remembers a
  successful passkey preference locally, and keeps the normal dashboard URL.
- Enrollment and revocation are per AllScan account. The current password is
  required; after the first passkey, adding another also requires an assertion
  from an existing passkey. Another browser receives a one-time notice when a
  passkey is added.
- Each passkey sign-in creates an independent server-side session with an
  absolute seven-day lifetime. Use does not extend it. Logout, credential
  revocation, account deletion or recreation, password/name/permission changes,
  account disablement, and disabling passkeys invalidate the applicable
  session.
- The implementation checks the exact HTTPS origin and RP ID, requires user
  verification, uses single-use five-minute challenges, verifies ES256 and
  RS256 assertions, applies per-address failure throttling, and uses scoped
  `Secure`, `HttpOnly`, `SameSite=Lax` cookies backed by hashed server-side
  tokens.
- Root-only tooling enables/disables the feature, reports status, lists or
  revokes credentials, and revokes sessions. Configuration and SQLite state
  live outside the release tree for upgrade compatibility.
- `docs/passkeys.md` documents activation, recovery, browser/session
  limitations and rollback. `docs/admin-guide.md` also covers activation and
  Tailscale/local-proxy HTTPS considerations.
- The PHP/SQLite self-test covers password fallback, enrollment, step-up,
  replay/origin/RP/user-verification rejection, session independence and
  expiry, role/account/password changes, recovery, revocation, rate limiting,
  disablement and the administration helper. The browser self-test covers the
  choice screen, preference, refresh/new/restored tabs, enrollment, step-up,
  notices and disabled controls. The release build runs passkey checks across
  every packaged AllScan compatibility model.

## Remaining gaps and decisions

### 1. Required field qualification is incomplete

The issue records one successful test on node 53430 with ASR 8.9.6 over
Tailscale HTTPS: enable, add a passkey, and sign in with it. The latest recorded
status still leaves the 8.9.7-or-newer existing-passkey confirmation and a
second device or browser untested. There is no recorded completion of the full
desktop/mobile, lifecycle, recovery, disabled-account, role-change,
fresh-install, upgrade, rollback, or password-only acceptance matrix.

The automated tests use synthetic accounts and software/mocked authenticators.
They do not establish behavior with real platform authenticators, browser
restore settings, Android launchers, device reboot, an installed Apache/PHP
node, or a real TLS origin.

### 2. The maintained-dependency requirement is not met as written

Issue #434 asks for maintained WebAuthn dependencies. The current server-side
verifier is a repository-owned, self-contained PHP module using OpenSSL because
ASR installs without Composer; the browser uses the native WebAuthn API. This
is an intentional implementation choice, but it is not a maintained WebAuthn
dependency.

Before calling the requirement complete, choose and record one of these paths:

1. Package and pin a maintained PHP WebAuthn library, with offline installation,
   compatibility-model and update/rollback coverage; or
2. Explicitly approve an exception, then assign security review, WebAuthn
   compatibility tracking, regression corpus ownership and vulnerability
   response for the in-tree verifier.

### 3. HTTPS support needs an end-to-end qualified path

The documentation correctly requires an existing exact HTTPS DNS origin and
describes Tailscale/local-proxy considerations, but passkey activation does not
provision DNS or a certificate. Confirm that Tailscale Serve is the supported
reference deployment, document its complete passkey-specific setup and
rollback, and qualify origin mismatch and password-only fallback. If another
certificate topology is supported, document and test that topology separately.

### 4. Password fallback has a pending separate correction

Draft PR #717 reports that a directory rewrite can return the password choice
to the passkey landing page and changes the link to the explicit AllScan
credential controller. Because issue #434 requires password access at all
times, final qualification should run after that separate PR is resolved.
Do not copy or modify its files as part of issue #434 planning.

### 5. The management location needs an owner decision

The issue's field note says Passkeys should not be under the Admin menu. This is
not a functional requirement in the original issue and the current location is
documented consistently. Decide whether it remains there or moves to an account
area; treat any move as separate UI work with desktop/mobile visual and
accessibility review.

## Qualification plan

1. **Resolve design gates.** Record the maintained-library decision, the
   supported HTTPS topology, the management location, and the disposition of
   PR #717. Do not qualify a mixed or changing design.
2. **Run offline gates.** On the exact candidate commit, run the focused
   PHP/SQLite passkey test, browser self-test, all compatibility-model checks,
   build/package gate, syntax checks and the normal regression suite.
3. **Use a disposable installed node.** Test a fresh install and an upgrade
   from the preceding release. Verify feature-off behavior first, then enable
   the exact approved HTTPS origin. Confirm HTTP, IP-address and wrong-origin
   attempts fail safely while password login remains available.
4. **Exercise accounts and recovery.** With administrator and non-administrator
   accounts, test valid/invalid password and passkey login, first enrollment,
   existing-passkey confirmation for a second credential, revocation, lost
   device recovery, disabled/deleted/recreated accounts, password/name/role
   changes, rate limiting, logout and administrative disablement.
5. **Exercise independent sessions.** Use at least two physical devices and
   browsers. Verify independent logout, credential-specific revocation, the
   absolute seven-day server deadline without renewal, refresh/background,
   ordinary browser close/reopen, restored tabs, a genuinely new tab and device
   reboot. Record browser restore settings and distinguish duplicated tabs from
   genuinely new tabs.
6. **Cover required mobile clients.** Record PASS/FAIL, device model, OS and
   browser version for current Chrome on a Pixel and Samsung device, plus every
   supported Android launcher/in-app browser. Unsupported WebAuthn clients must
   retain a clear password path.
7. **Upgrade and roll back.** Confirm configuration/store persistence across an
   upgrade, then roll back to a build without passkeys. Verify passkey cookies
   are ignored, password login works, and re-upgrade behavior is documented.
8. **Capture evidence and gate release.** Attach a redacted acceptance matrix
   to issue #434. Do not include cookies, credential IDs, account data or keys.
   Keep the issue open and do not deploy to production until every required row
   passes or an owner-approved exception is recorded.

## Completion evidence

Issue #434 is complete only when the design decisions above are recorded, the
separate password-fallback dependency is resolved, automated gates pass on the
candidate commit, and the redacted real-device/install/upgrade/rollback matrix
is attached to the issue. The current source review alone is not release or
deployment approval.
