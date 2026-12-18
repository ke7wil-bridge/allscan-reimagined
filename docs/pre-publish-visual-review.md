# Pre-publish visual review

Run this before every ASR or ASRPlus publish, after the CI release gate is green
and the candidate is installed on a test node (release checklist step 3). It
covers what the automated gate cannot see. About 15 minutes.

The automated half lives in `scripts/asr-dashboard-auth-gate-self-test.py`
("Pre-release UX audit gate"). It fails the build if a destructive action stops
asking first, a Favorite can show a blank name, a hard-coded `http://` link to
an outside site appears, legacy login cookies lose the HTTPS-only `Secure`
flag, control POSTs stop requiring a matching Origin or ASR header, or a
dashboard dialog loses its error boundary.

## Where
- Assigned dev VMs only: `asr-beta-test-641893` or `josh-asl3-dev-1..3`. Never create or
  start new VMs and never touch `asr-qa-asl3-template`. Run `dev-capacity-wait 120`
  before an authorised VM start; clean up the inventory afterwards.
- Never use Johnny's nodes or a production hub.

## How
- Three widths: phone 390, tablet 768, desktop 1440. Default theme and ST:ASL.
- Signed in as admin, then signed out (public view).
- Screenshot each failure; record pass or fail per line in
  `~/qa-evidence/<release>-visual-review/progress.md`. A line not checked is not passed.

## Checklist
1. **Header**: node title, version and any update banner are all readable; nothing overlaps (#599).
2. **Menus**: Admin, Theme and Resources open and close at every width; the ASRPlus menu does not jump to the top (#601).
3. **Favorites**: the panel scrolls inside itself and lets the page scroll past it; no entry shows a blank name or "," (#600, #601).
4. **Asks first only where it matters**: Restart Asterisk and favorite delete show a confirmation, and Cancel does nothing (#589). Disconnect, Kick and Drop Client run on one click. Ban runs as soon as a duration is picked.
5. **Errors**: stop one backend (for example EchoLink) and open its dialog. It shows a short plain-English message and the rest of the dashboard keeps working (#590).
6. **Links**: Keyed Nodes and Node Status open over https (#603). Node links stay http by design.
7. **Sign-in**: password and passkey sign-in work; the password link does not loop; "Disable all my passkeys" sits apart from "Add passkey" (#604, #605).
8. **ASRPlus**: Reports Portal opens without signing out; the connection count label reads clearly (#592, #596).
9. **Words**: every new message or label is plain English for someone who doesn't know the internals.
10. **Accessibility**: icon-only buttons (menu, favorites, map, link) have a name a screen reader can read (#602).
11. **Locked UI unchanged**: ST:ASL theme, shared menu, Support & Feedback and the locked mobile layouts look as approved.
12. **Polling**: with the tab hidden for a minute, the network panel shows no steady dashboard polling (#591).

## By design (don't file these)
Hub name variants, the "2/60" count (bridges and hubs are exempt), the 999999
Disconnect All favorite, network map bubbles showing numbers only (callsign on
click), and http node links.

Once a numbered issue above is fixed, its line stays as a regression check.
