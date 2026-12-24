# ASRPlus multi-node VM harness (#311)

Development host only. Tests enforcement toggles end to end on three
owner-assigned VMs: `josh-asl3-dev-1` (controller), `-2` and `-3` (members).
Scenarios: `capacity-cap` (#313; limit admitted, next caller refused for
capacity, freed slot reusable) and `archivedir` (#316/#317; the node's
archivedir exists and has day logs). 

More scenarios (read-only unless stated; none changes settings or enables enforcement):
- `idle-disconnect`: each node reports idle disconnect in the mode you expect (`--idle-mode`, default `monitor`), no problem, fresh status, and no disconnect action while not enforcing.
- `exemptions`: each node's signed exemption list is in the expected state (`--exempt-state`, default `verified`) and all nodes hold the same revision.
- `controller-loss`: stops only the controller's `asrplus-status` and `asrplus-puller` services, checks members still enforce the capacity cap alone (`--limit`), always restarts them, then checks the controller hears every member again (`--rejoin-wait`).
`asr-beta-test-641893` is also allowed (member). Use `--vm A --vm B --controller A` to pick a pair, for example dev-3 as controller with 641893.

## Safety (enforced in code, covered by tests)
- Any VM outside the three above is refused before any command runs; the
  hypervisor wrapper re-checks on every call. `asr-qa-asl3-template` is never touched.
- Never creates, clones, snapshots, destroys or redefines a VM. A stopped VM
  is started only with `--start-stopped`, only after `dev-capacity-wait 120`
  succeeds, and shut down gracefully at the end. Running VMs stay running.
- Synthetic callers are local reservations on each test VM's own capacity
  admission socket: no RF, audio, link, real AllStar node or hub.
- Each VM address must be private and match libvirt's agent report.

## Needs
- The three VMs already installed with ASRPlus (package from
  `asrplus/package/build-test-package.sh`), capacity configured at the limit
  you pass with `--limit` on every node (the harness does not change settings).
- Existing noninteractive SSH + sudo and trusted host keys for each guest.
- For `archivedir`: the node's rpt.conf archivedir enabled (idle disconnect on), `--node`.

## Run
```sh
python3 tools/vm-harness/vm_harness.py --dry-run --ip josh-asl3-dev-1=A --ip josh-asl3-dev-2=B --ip josh-asl3-dev-3=C
python3 tools/vm-harness/vm_harness.py --scenario capacity-cap --limit 2 \
  --ip josh-asl3-dev-1=A --ip josh-asl3-dev-2=B --ip josh-asl3-dev-3=C
```
Evidence: `~/qa-evidence/<issue-date>/asrplus-311-vm-harness/<run-id>/`
(plan.json, steps.jsonl, per-VM probe JSON, vm-states.json, results.json,
summary.txt). Exit 0 = all PASS, 1 = a FAIL, 2 = refused.

## Five-hub simulator (offline only)
`five_hub_sim.py` models KY1 674982 (controller), AZ 641894, UK 674985, TX 674984 and KY2 674980 in memory: no VM, SSH or hub. It enforces the rehearsal plan's rules (master first, one hub at a time, stop on first failure, 3-4 PM Central window, snapshot, failed units, links unchanged, enforcement off, rollback, exemption revisions agree, out-of-scope nodes refused). Run `python3 five_hub_sim.py` for the happy path.

## Offline tests (CI, no VMs)
`cd tools/vm-harness && python3 -m unittest -v test_vm_harness.py test_five_hub_sim.py`
