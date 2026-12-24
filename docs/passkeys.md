# Optional passkey sign-in (issue #434)

Passkeys are **off by default**. When they are off, nothing about ASR sign-in changes.
When they are on, username/password sign-in still works exactly as before, for every
account, at all times. Passkeys are never mandatory and cannot lock an administrator out.

## What users see

- **One sign-in screen** with *Sign in with passkey* and *Sign in with username and
  password*. On a device that has signed in with a passkey before, the passkey button is
  shown first. Password sign-in uses the existing AllScan login page.
- **Menu → Admin → Settings → My Account → Manage Passkeys** (signed-in users): list passkeys, add one on this device,
  remove one. Adding or removing needs the account's current password.
  Once an account has a passkey, adding another also needs one of the
  existing passkeys, so someone who only knows the password cannot quietly
  add their own. Removing still needs only the password, so a lost device
  never locks anyone out.
- When a passkey is added from another browser, each browser the owner uses
  shows a one-time notice naming it, with **Review passkeys** and **I added
  this**. The notice is remembered per browser, so another device cannot
  dismiss it for you. The first time a browser looks, it records the
  existing passkeys without a notice.
- Anonymous read-only viewers (public permission) also get *Sign in with passkey* in the
  menu next to *Login*.

## Sessions

- Each passkey sign-in creates its own server-side session, so phones, laptops and
  tablets are independent. Signing out ends only that browser's session.
- A passkey session lasts **at most seven days** from sign-in. Using the dashboard never
  extends it. After seven days, sign in again.
- The session ends early when: the user signs out; the passkey that created it is removed;
  the account's password, name or permission changes; the account is disabled or deleted;
  or an administrator disables passkeys.
- Refreshing, backgrounding, and restoring a tab after closing the browser or rebooting
  keep the session where the browser restores the tab's `sessionStorage` (Chrome, Edge,
  Firefox and Safari do on session restore).
- A genuinely new dashboard tab asks *Confirm it's you* and needs the passkey again.

### Browser limitations (not guarantees)

- The new-tab prompt is a dashboard policy built on `sessionStorage`. It is **not a
  security boundary**: the session cookie is shared by all tabs, so other ASR pages and a
  duplicated tab (which copies `sessionStorage`) stay signed in. The real limits are the
  server-side seven-day expiry and explicit sign-out.
- Whether a tab is "restored" after a browser exit or reboot depends on the browser's
  restore setting. If the browser does not restore the tab, the next visit asks again.
- Some Android launchers and in-app browsers do not support WebAuthn. Those users sign in
  with their password.

## Requirements

- A DNS name served over **HTTPS** with a valid certificate. WebAuthn does not work over
  plain HTTP or at a bare IP address. Installations without a suitable HTTPS address
  should leave passkeys off; password access is unaffected.
- Users must open the dashboard at the exact configured address. Requests from any other
  address (including the same node over plain HTTP) are refused for passkeys and fall back
  to password sign-in.
- PHP with the `openssl` and `pdo_sqlite` extensions (both standard on ASL3).
- Passkey sessions are not used on a listener with the private-login policy
  (`ASR_PRIVATE_LOGIN`); that listener keeps its own session rules.

## Enable, disable, revoke

Run as root on the node:

```bash
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py enable --origin https://node.example.org
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py status
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py list --user NAME
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py revoke --user NAME
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py revoke-sessions
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py disable
```

`enable` writes `/etc/allscan-reimagined/passkeys.json` and prepares the private store
`/var/lib/allscan-reimagined/passkeys/` (mode 0700, owned by the web server user). Both
are outside the release tree, so they survive updates. `disable` takes effect at once.

### Recovery

A user who loses a device signs in with their password and removes the lost passkey under
*Passkeys*. If they also forgot the password, an administrator resets it in Settings as
before (that also ends their passkey sessions) and can run `revoke --user NAME`.

## Security design

- WebAuthn ceremonies use single-use server-side challenges that expire after five
  minutes, an exact origin check, the RP ID hash, and required user verification
  (device PIN or biometric).
- Accepted algorithms: ES256 (P-256) and RS256. Attestation is not requested or trusted.
- Signature counters that fail to advance are rejected (synced passkeys report zero and
  are accepted).
- Session tokens are 256-bit random values. Only their SHA-256 digest is stored. Cookies are
  `Secure`, `HttpOnly`, `SameSite=Lax`, scoped to the ASR path, and expire with the server
  record.
- Passkey requests require the configured `Origin` and an `X-ASR-Requested-With: passkey`
  header (CSRF protection). Failed attempts are rate limited per client address (20 per
  10 minutes).
- Every request re-reads the account: permission, password hash and authentication revision
  must still match.
- Any store or configuration problem disables passkeys and leaves password sign-in working.

The server-side verifier is a small, self-contained PHP module (`include/asrPasskeys.php`)
built on PHP's OpenSSL extension rather than a Composer package, because ASR installs
without Composer. The browser side uses only the native WebAuthn API.

## Upgrade and rollback

- Upgrading adds the module. Nothing is enabled until `asr-passkeys.py enable` is run.
- Rolling back to a release without passkeys: passkey cookies are simply not recognised,
  so those users see the normal password sign-in. The configuration file and store are
  left in place and are ignored. Delete them only if passkeys are being retired.
