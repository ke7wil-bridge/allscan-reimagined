# ASRPlus (in progress)

ASRPlus lets one ASR node, the controller, show and manage several ASR nodes
as one network. It is off by default and nothing here is packaged or installed
yet. This folder is where the separately maintained ASRPlus code is being
moved into ASR, one tested piece at a time.

- `common/asrplus_network.py`: the network definition. It lists which nodes
  form the network and what each one accepts. It replaces the hub names and
  node numbers that were hard-coded in the helpers. A missing or invalid file
  refuses every command.
- `common/`: command signing, native link results, callsign-only client drop.
- `controller/asrplus-control`: authorizes, signs and queues control requests.
  The controller node runs its own commands directly, and each ban reaches
  every node that allows bans.
- `controller/asrplus-remote-endpoint`: the forced command behind each
  member's pinned SSH key. It stores member status, hands out queued signed
  commands and records signed acknowledgments. Optional site extensions load
  only from a root-owned `/opt/asrplus-site/asrplus_site_hooks.py`.
- `common/asrplus_update_status.py`, `common/asrplus_release_check_request.py`:
  update projection helpers used by the endpoint (to be re-synced when the
  Update Manager moves over).
- `member/asrplus-agent`: one agent for every member node. Config flags
  replace the separate per-site variants: `allowedActions`, `permanentLinks`,
  `pushStatus`, `controlPolling`, `banBroker`, `controlHelper` and an optional
  root-owned `siteHooks` module. Update commands run only once the Update
  Manager helpers are installed; otherwise they fail closed.
- `controller/asrplus-status`: builds the dashboard snapshot
  (`/run/allscan-reimagined/asrplus-status.json`) from every hub's status
  feed. The hub list, names and nodes come from the network definition. An
  optional `/etc/allscan-reimagined/asrplus-dashboard.json` adds the
  controller's own `statusFile`, per-hub feed paths and site options
  (`bridgeDestinations`, `iaxClientContext`, `externalM17`). Unknown keys or
  hubs fail closed. Admission (capacity) telemetry shows only when a
  root-owned `/opt/asrplus-site/asrplus_collector_hooks.py` provides it.
- `common/asrplus_site.py`: the shared, trust-checked site hooks loader.
- `VERSION`, `package/`: the ASRPlus package. A copy rides inside every
  signed ASR release, and ASR's installer runs `install.sh --upgrade` after
  each ASR update, so ASRPlus is updated on every node with its ASR update,
  in the same order. `package/upgrade.py` only updates an ASRPlus this package
  installed (never installs, never touches one set up another way, never
  downgrades), keeps a backup in `/var/backups/asrplus`, checks the new files
  and that running services stay up, and puts the backup back if not. The
  result is in `/var/lib/asrplus/self-update.json`; the dashboard shows each
  node's ASRPlus version and marks a node still waiting for its update.
- `tests/`: offline tests using documentation node numbers. The release gate
  runs every `tests/test_*.py`.

The older copies under `scripts/asrplus-*` and `ops/asrplus/` stay in place
until each piece moves over. No site names, addresses or keys belong here:
every key is generated on the node and the network file is local to each
controller.
