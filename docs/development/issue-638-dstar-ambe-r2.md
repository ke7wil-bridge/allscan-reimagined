# Issue #638: D-Star USB AMBE R2 design and test plan

## Purpose

R2 is the qualification and hardening pass for the existing D-Star Standard
Bridge. It does not replace the merged architecture or authorize deployment.
The goal is to close the remaining evidence gaps from issue #638, especially a
clean Docker browser install, dashboard talker identity, REF operation, and
longer bidirectional audio.

## Verified baseline

As of 2026-12-20, repository and issue evidence records:

- The guided setup installs a D-Star bridge on native and Docker ASL3 systems.
- A DVMEGA DVstick-30 identifies as `AMBE3000F` and operates at 460800 baud.
- XLX641 module A passed audio in both directions on Docker node 641890.
- The D-Star ID-file collision fix prevents the first inbound stream from
  crashing Analog_Bridge.
- Setting the stick's FTDI latency timer to 1 ms removed the choppy inbound
  audio observed with the default 16 ms value.
- The four D-Star services remained active with zero restarts during the last
  recorded check.

These results do not qualify a fresh browser install, REF, Last Talker, a long
conversation, or every supported stick and baud rate.

## Retained design

The managed path remains:

```text
AllStar private bridge node
  <-> Analog_Bridge (ambeMode=DSTAR, useEmulator=false)
  <-> ASR AMBE UDP/serial relay
  <-> one USB AMBE-3000 stick

Analog_Bridge <-> MMDVM_Bridge <-> DStarGateway <-> one configured reflector
```

The relay owns the serial device exclusively, probes 460800 and 230400 when
Automatic is selected, maps only the `AMBE3000F` product reply to
`AMBE3000R`, and otherwise passes AMBE packets unchanged. It retains the
configuration packets needed to recover after a stick replug and publishes a
root-only health snapshot.

DStarGateway links only to the operator-supplied XLX, XRF, DCS, or REF target.
ircDDB, APRS, automatic host-list downloads, and unrelated gateway services
remain disabled. D-Star is Standard-only. One D-Star bridge per host and one
bridge per stick remain enforced because the gateway binds fixed protocol
ports and the vocoder is single-channel.

The dashboard derives:

- stick state from the relay health snapshot;
- reflector, module, and protocol from DStarGateway link evidence;
- inbound callsign from the D-Star header log;
- local transmit state from MMDVM_Bridge edges;
- completed transmissions from end-of-transmission evidence.

Heard D-Star stations are Recent Talkers, not Connected Clients. The connected
entry is the reflector link; the UI must not invent a participant roster.

## R2 hardening requirements

1. Initial install and every reapply must set an FTDI-backed selected stick to
   `latency_timer=1` and install a serial-specific udev rule. Non-FTDI devices
   must be left unchanged. The preview must state this effect.
2. Installation must verify the selected stable `/dev/serial/by-id/` path,
   ownership/access, exclusive use, product response, chosen baud rate, and
   post-write latency value before declaring the bridge ready.
3. Docker setup must keep the stick and bridge services on the host while
   executing DStarGateway, MMDVM_Bridge, and Analog_Bridge in the Asterisk
   container's network namespace. Fixed-port checks must inspect that namespace.
4. A failed install must restore prior ASR/Asterisk configuration, stop newly
   created services, and remove only files allocated by that transaction. It
   must not remove an existing udev rule or service it did not create.
5. Missing, busy, silent, unsupported, or permission-denied sticks must produce
   distinct plain-language health states. Unplug/replug must recover without an
   operator restart or false success.
6. The generated DMR ID file must never map the D-Star callsign to both the
   subscriber ID and repeater ID. Existing affected installations must remain
   repairable and the repair must be idempotent.
7. Last Talker and history must use the callsign in the D-Star header, preserve
   start/end ordering, survive an AllStar idle edge that arrives first, and
   never promote a heard station into Connected Clients.

## Automated verification

Run the focused repository tests first:

```bash
python3 scripts/asr-ambe-usb-server.py --self-test
python3 scripts/asr-bridge-setup-digital-self-test.py
python3 scripts/asr-bridge-setup-digital-render-self-test.py
python3 scripts/asr-bridge-setup-digital-install-self-test.py
python3 scripts/asr-standard-bridge-five-protocol-self-test.py
python3 scripts/asr-bridge-recent-activity-labels-self-test.py
node scripts/asr-bridge-recent-activity-self-test.mjs
php scripts/asr-talker-identity-self-test.php
php scripts/asr-settings-bridge-self-test.php
```

The tests must cover at least:

- `AMBE3000F` mapping and unchanged `AMBE3000R`/audio packets;
- auto-probe ordering, explicit baud rates, exclusive locking, stale/malformed
  status rejection, and missing/busy/silent recovery;
- refusal of a second D-Star bridge, reused stick, invalid module/reflector,
  unstable device path, and fixed-port collision;
- native and Docker rendering, service order, namespace selection, rollback,
  DMR ID repair, and FTDI latency-rule idempotence;
- DCS, DExtra/XLX, and DPlus/REF configuration;
- link, relay, active talker, Last Talker, Recent Talkers, service failure, and
  stick-health card states with no fabricated D-Star clients.

Then run the repository's normal build and required release/design-lock gates.
Do not weaken or bypass a protected gate to qualify R2.

## Disposable-host matrix

Perform fresh installs from the browser on disposable, supported ASL3 images:

| Case | Required result |
| --- | --- |
| Native install | Preview, apply, four active services, card visible, rollback clean |
| Docker install | Host stick detected, services use container network namespace, card visible |
| Reapply and reboot | Same stable device, latency 1 ms, link and audio return |
| Unplug/replug | Clear missing state, automatic recovery, no service restart loop |
| Stick busy | Install/runtime reports busy and does not steal the device |
| Port collision | Preview refuses before mutation and names the conflict |
| Second bridge/reused stick | Preview refuses with the one-bridge/one-stick rule |
| Interrupted apply | Prior configuration restored; no partial service or rule remains |

Use a DVstick-30 at 460800 for the required matrix. Exercise 230400 and a
second supported AMBE-3000 model when hardware is available; record those as
additional compatibility evidence, not as blockers for the named DVstick-30
acceptance target.

## Live acceptance matrix

Use an assigned test node and reflector only. Record timestamps, reflector and
module, exact build commit, stick by-id basename and product, baud rate,
latency value, and service restart counts. Do not record credentials.

1. **XLX regression:** on XLX641, pass audio both ways for at least ten
   alternating transmissions and then a continuous ten-minute conversation.
2. **REF:** link to an authorized REF target, pass audio both ways, disconnect,
   reconnect, and confirm the DPlus label and module on the card.
3. **Dashboard:** for a remote D-Star transmission, verify active callsign,
   Last Talker, one completed history entry, duration/order, and return to Idle.
   Verify the reflector is the connected entry and the callsign is not a client.
4. **Audio:** have listeners assess both directions for intelligibility, gaps,
   robotic cadence, clipping, and level. Confirm the FTDI timer remains 1 ms,
   network loss is zero or explained, and no decoder error occurs.
5. **Recovery:** restart the four services, reboot once, and unplug/replug the
   stick during idle and during a transmission. The card must show the correct
   failure and the bridge must resume without a crash or manual repair.
6. **Stability:** after the long test, all four services are active, restart
   counts have not increased unexpectedly, and logs contain no ID collision,
   AMBE timeout loop, or decoder crash.

An XRF or DCS on-air check is desirable when an authorized target is available,
but XLX plus REF are the R2 protocol acceptance targets.

## Acceptance and evidence

R2 is ready for review only when:

- all focused and required repository checks pass at the final commit;
- a fresh native and Docker browser install pass on disposable hosts;
- XLX and REF pass bidirectional audio and recovery;
- Last Talker and history are verified from a real D-Star header;
- the long conversation has no unexplained service restart or decoder failure;
- rollback leaves no partial bridge, device rule, or configuration change; and
- issue #638 receives a concise evidence summary with failures and limitations,
  not only pass claims.

Production deployment, release publication, and issue closure require separate
owner approval after this evidence is reviewed.

## Out of scope

- software AMBE vocoding;
- DMR use of the hardware stick;
- multi-channel AMBE-3003 devices or cross-mode transcoding;
- D-Star in Net Bridge mode;
- ircDDB, APRS, repeater routing, or automatic public host-list management;
- production deployment or release publication.

## Connected clients from a private XLX reflector

A public D-Star reflector shares no roster, so the card lists recent talkers.
When the bridge config sets `dstarRosterFile` to the private xlxd reflector's
XML report (for example `/home/josh/bridge-runtime/xlx641/log/xlxd.xml`), the
collector lists the nodes linked to the same module, excluding this gateway,
and the card shows them as Connected Clients. The report must be fresh (30 s);
a missing, stale or unreadable report falls back to recent talkers. Recent
Activity is unchanged.
