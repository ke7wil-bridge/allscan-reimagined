# QSO One Beacon — operator guide

Beacon is an optional Standard Bridge connecting an authorized QSO One room
to an ASL3 node. ASR does not distribute the external vendor executable.

## Install or adopt

Beacon requires a native ASL3 node, an authorized QSO One room link, and
vendor runtime version 1.1.8 or newer. Fresh install, update and removal
are enabled only on qualified hosts; do not bypass a blocked operation.

1. Open your QSO One room → Linked systems → AllStar. Copy command #1,
   **Install the Beacon link program**, or your authorized link key.
2. In ASR, open Settings → Bridges → Install Bridge, choose Standard Bridge
   and Beacon (QSO One). Leave the private node blank for the fresh-install
   vendor default **1977**. For adoption, enter the existing private node.
3. Paste the command or key into **QSO One Beacon Link Key or Install
   Command**. It is masked; ASR extracts the key, never executes arbitrary
   pasted commands, and clears the field on submission. Do not share it in
   screenshots, support messages or logs. Check Setup does not send it.
   Leave it blank for adoption or resuming an already downloaded runtime.
4. Disconnect other direct AllStar and bridge links for fresh installation.
   Select **Check Setup**, review the proposed transport, then select
   **Install Bridge**. Approve the official download. ASR fetches the
   original installer with the required panel attribution, validates the
   local transport, and asks for separate approval to restart Asterisk.
   Do not approve a restart during active traffic.
5. If activation is deferred, reopen setup, select Check Setup and Install
   Bridge with the key field blank, then approve the restart. Do not repeat
   the download. If the operation requires recovery review, contact the
   node administrator before retrying.
6. After successful activation, ASR refreshes Settings automatically. If
   unrelated Settings edits are pending, you may choose whether to discard
   them and reload. Do not save the old bridge list over the new installation.
7. Verify the room connection, local AllStar link, current roster and
   bidirectional audio. Avoid a second simultaneous path into the same
   network.

## Dashboard

- IDLE: connected but no current audio; TX: Beacon audio entering AllStar;
  RELAY: AllStar audio going to Beacon. Last Talker and TX history use incoming
  Beacon audio only. Stale evidence is unavailable, not proof of connectivity.
- Connected Clients includes authoritative silent listeners and observed
  connection durations. CONN/DISC identify joins and departures.
- Use Connect/Disconnect to control the bridge, and native ASR gain controls
  for the two audio directions. Do not change gain to correct an unrelated
  network problem.
- Kick removes the selected client from the room only. Ban is a shared Global
  Ban with 15 minutes, 1 hour, 1 week, 30 days or permanent duration.
  Remove a global ban through the shared moderation controls. Enforcement can
  be partial if a mode is unavailable; review the result. Do not use live
  bans as tests without a consenting participant and operator authorization.

## Update or remove

Open Settings → Bridges → Beacon Bridge → Advanced. Select **Check Beacon
Status** to see the version, connection, panel attribution, ownership and
whether update or removal is available.

**Update:** Keep Beacon connected and idle. Disconnect all other AllStar
and bridge links, but leave the local Beacon private-node link connected.
Copy command #1 or your authorized QSO One key into **Beacon update key or
official install command**, then select **Update Beacon runtime** and
approve the official download. ASR reruns the original installer; it does
not use a repackaged runtime. A successful update verifies the existing
local transport and ownership. It does not authorize an Asterisk restart.

**Remove:** Disconnect all other AllStar and bridge links. Leave the local
Beacon private-node link connected and ensure Beacon is idle; its room may
be intentionally disconnected. Select **Remove Beacon** and approve the
vendor removal and possible Asterisk restart. No key is required. An
ASR-installed runtime is removed only after checking that unrelated
routing will be preserved. An adopted external runtime can be detached
without deleting its files or stopping its transport. Reinstallation
requires an authorized key.

If an operation reports recovery review, stop and contact the node
administrator. Do not repeatedly reinstall or remove the runtime. ASR
does not retain the vendor key in its transaction backups; a fresh
installation or backup-driven reinstallation requires operator input.

See [qualification and outstanding tests](beacon-qualification-392.md)
and [the upstream contract](beacon-upstream-contract-432.md). A same-version
reinstall is not evidence of a future version upgrade. QA acceptance does
not automatically authorize production deployment.

### Automatic AllStar transport recovery

ASR checks both the Beacon room and the local AllStar doorway. A connected room alone does not mean the bridge is online. For a uniquely configured managed Beacon bridge, the shared recovery timer can restore a missing local link after fresh vendor status confirms the room is connected, automatic reconnect is enabled, and the bridge is neither held nor paused. It checks both local nodes before and after each attempt, tries the doorway direction if the main-node attempt does not establish, and backs off on repeated failure. It does not restart Asterisk or change room membership. An intentional vendor hold prevents new attempts; ASR room controls share the recovery lock. Direct vendor actions are not under that lock, so the helper rechecks vendor intent before issuing commands and while observing the result. A native permanent startup link or ambiguous evidence is not eligible for this recovery.
