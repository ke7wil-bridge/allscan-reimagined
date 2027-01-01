# DMR Net Bridge: every DMR network is its own mode

The Net Bridge (node 1999) lists each DMR network as its own mode: `dmr-tgif`,
`dmr-freedmr`, `dmr-dmrplus`, `dmr-systemx`, `dmr-amcomm`, `dmr-vkdmr`,
`dmr-custom` (ADN and other masters). BrandMeister is not offered. The bare key
`dmr` means the default DMR network (`dmr-tgif`, or the only DMR bridge).

- **Saved selection:** `config.json` keeps `netBridgeMode: "dmr"` for every DMR
  network (other tools read that) plus `netBridgeDmrNetwork: "<network>"`.
- **Mode helper:** `scripts/asr-net-bridge-mode-control.py --mode dmr-<network>`
  (or `--mode dmr --network <network>`). One DMR Net bridge per network, keyed by
  `dmrNetwork` in its bridge config. The result's `mode` is the key
  (`dmr-freedmr`), with `family` (`dmr`) and `network` alongside.
- **Talkgroup control:** TGIF stays in `scripts/asr-managed-dmr-net-control.py`.
  Every other network is an adapter class in `scripts/asr-dmr-net-networks.py`
  (`verify_access`, `status`, `connect`, `disconnect`). Set `ROLES` to include
  `"net"` only when the adapter works end to end; the planner then allows a Net
  Bridge install for that network. Tests: `scripts/asr-dmr-net-networks-self-test.py`.
- **sudoers:** `--mode dmr-[a-z][a-z0-9]*` is allowed next to the five plain modes
  (`scripts/asr-reapply.sh`, `docker/layered-reapply.sh`). Existing nodes get it
  from the next reapply or update.
- **Mode box:** full names ("DMR – FreeDMR", "YSF"), DMR
  networks together first.
- **AmComm:** no web API. Connect tunes the managed Analog Bridge (`txTg`),
  writes the target file and links node 1999; disconnect clears the target and
  unlinks (it never keys the network). "Linked" cannot be read back from AmComm.

## FreeDMR

FreeDMR has no talkgroup API. Connect rewrites `Options=TS2=<tg>;DIAL=0` in the
bridge's `mmdvm/MMDVM_Bridge.ini.template`, restarts `asr-dmr-mmdvm-<bridge>`
so it logs in with that static group, waits for the master login, then points
media at the group and links node 1999. Disconnect unlinks, clears the target,
removes the option and restarts. A failed connect restores the previous group.

- **Settings form:** a DMR Net Bridge install asks for no talkgroup (the operator
  picks it on the Net Bridge card) and suggests the ID `dmr_<network>_net`, so it
  never clashes with a Standard bridge of the same network (`dmr_<network>`). All
  `compat/allscan-v*/asr-settings/settings-controller.php` copies carry the change.

## Removing DMR Net networks (issue 864)

Every saved DMR network is its own Net row on shared node 1999, and Settings draws every row, each with its own Remove button, so no saved row can silently vanish from a Save. Rules:

- Only ASR-owned, managed DMR Net networks can be removed. YSF, P25, NXDN and M17 Net Bridges, and any Net bridge ASR cannot prove it created, are refused with a plain reason naming the bridge.
- YSF, P25, NXDN and M17 Net rows can stay on the Net Bridge while DMR networks are removed (issue 902). Their rows, node 1999 and the Net mode selection are never touched. Every network except the active one has its own Remove button. The active network runs node 1999, so its Remove button says "Switch to another network first." until it is the last Net row of any mode; Settings and the lifecycle service both refuse it with the same plain reason.
- Several networks can be removed in one Save. The active network owns node 1999, so it can only go in the same Save as all the others (or after switching to another network); the other rows are queued first and the active one last.
- Node 1999 and the Net mode selection stay while any Net row of any mode remains and go with the last one. Each row's own services, credentials, and files are cleaned by the lifecycle service.
- A saved bridge that is missing from a Save with no confirmation is never treated as removed: the Save is refused, names the bridge, and changes nothing.
