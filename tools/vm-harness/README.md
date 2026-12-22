# ASRPlus multi-node VM harness (#311)

Development host only. Tests enforcement toggles end to end on three
owner-assigned VMs: `josh-asl3-dev-1` (controller), `-2` and `-3` (members).
Scenarios: `capacity-cap` (#313; limit admitted, next caller refused for
capacity, freed slot reusable) and `archivedir` (#316/#317; the node's
archivedir exists and has day logs). Idle disconnect and exemptions will be
added as scenarios on the same layer.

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

## Offline tests (CI, no VMs)
`cd tools/vm-harness && python3 -m unittest -v test_vm_harness.py`
