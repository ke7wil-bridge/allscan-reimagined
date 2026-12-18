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
- `tests/`: offline tests using documentation node numbers.

The older copies under `scripts/asrplus-*` and `ops/asrplus/` stay in place
until each piece moves over. No site names, addresses or keys belong here:
every key is generated on the node and the network file is local to each
controller.
