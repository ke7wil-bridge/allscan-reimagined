# QSO One Beacon — operator guide

Beacon is an optional Standard Bridge connecting an authorized QSO One room
to an ASL3 node. ASR does not distribute the external vendor executable.

## Install or adopt

1. Obtain an authorized room link key and confirm vendor permission.
2. In ASR, open Settings > Bridges and select Beacon (QSO One).
3. Use Check Setup. Review the local node, private bridge transport (default
   1006), conflicts, and any proposed service restart.
4. For a fresh installation, enter the link key only in the installation
   form. Approve the external download and any required Asterisk restart
   only after reviewing the plan. For a compatible existing runtime, adopt
   it without downloading or entering a replacement key.
5. Confirm the room is connected, the local ASL transport is linked,
   the roster is current, and two-way audio works. Do not create a second
   simultaneous audio path into the same network.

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

Review the lifecycle preview in Settings > Bridges before confirming an
update/removal. An ASR-owned runtime can be updated or removed using the
ownership-aware helper and its backups. An adopted external runtime is not
deleted by ASR. Approve any required Asterisk restart only in a safe window.
If a change fails, preserve the backup and investigate before retrying.

See [qualification and outstanding tests](beacon-qualification-392.md).
A real replacement upgrade and live global ban/unban/expiry tests are still
outstanding; implementation merge is not a release-approval decision.

### Automatic AllStar transport recovery

ASR checks both the Beacon room and the local AllStar doorway. A connected room alone does not mean the bridge is online. For a uniquely configured managed Beacon bridge, the shared recovery timer can restore a missing local link after fresh vendor status confirms the room is connected, automatic reconnect is enabled, and the bridge is neither held nor paused. It checks both local nodes before and after each attempt, tries the doorway direction if the main-node attempt does not establish, and backs off on repeated failure. It does not restart Asterisk or change room membership. An intentional vendor hold prevents new attempts; ASR room controls share the recovery lock. Direct vendor actions are not under that lock, so the helper rechecks vendor intent before issuing commands and while observing the result. A native permanent startup link or ambiguous evidence is not eligible for this recovery.
