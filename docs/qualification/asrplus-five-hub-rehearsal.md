# ASRPlus five-hub install rehearsal plan (dry run)

Plan only. Nothing here installs on a hub. Hubs (KY1 674982, KY2 674980,
AZ 641894, UK 674985, TX 674984) are never touched by rehearsal; Johnny's
nodes (623121-623123) and Thomas's 674981 are out of scope.

## Rehearsal stand-ins (assigned dev VMs only)
| Real role | Rehearsal stand-in | Notes |
|---|---|---|
| Controller (KY1) | josh-asl3-dev-3 | controller of the test network |
| Member (KY2, AZ) | 641893 | second member |
| Members (UK, TX) | not rehearsed live | only 2 stand-ins are free; repeat the member steps in the dry run |
dev-1 and dev-2 belong to the Update Manager proofs and are not used here.

## Stages
1. **Offline (no VMs, CI):** `cd tools/vm-harness && python3 -m unittest -v test_vm_harness.py` and `cd asrplus/tests && python3 -m unittest discover -v`.
2. **Dry run:** `python3 tools/vm-harness/vm_harness.py --dry-run --ip <vm>=<private-ip> ...` prints the plan, touches nothing. Save plan.json as evidence.
3. **Package check:** build with `asrplus/package/build-test-package.sh`; verify checksum; confirm the package matches all Personal + Neto features (scope rule).
4. **Install rehearsal on the two stand-ins** (`TESTER-CHECKLIST.md` steps 1-4): install, create controller, join + approve + finish a member, link/unlink from the page, reboot, then uninstall and reinstall.
5. **Scenario run:** `capacity-cap` with the same limit on every node; `archivedir` with `--node`.
6. **Hub order for the real install (Josh's go-ahead only):** KY1 674982 first (MasterHub, the controller; members need it to join), then AZ 641894, UK 674985, TX 674984, KY2 674980. This matches the Update Manager's default (master first, then members); set the same order on the Update Manager page before any rolling update. One hub at a time, outside 3-4 PM Central maintenance, with a Mattermost Network Alerts warning before and after, snapshot first, and a stop on the first failed health check.

## Per-hub gate (checked in dry run, repeated live)
snapshot taken, rollback path tested on the stand-in, failed units = 0, node links unchanged, ASR revision matches, ASRPlus off until set up, idle-disconnect enforcement still disabled.

## Harness scenarios
`capacity-cap`, `archivedir`, `idle-disconnect` (monitor, enforcement stays off), `exemptions` (verified list, same revision everywhere) and `controller-loss` (members keep enforcing alone, controller hears them again). Offline-tested and run live 2026-12-22 on 641893 (master) + dev-3 (member, second adapter on the 641893 test network, limit 2, idle monitor, signed exemption list on): all five scenarios PASS on both nodes (evidence `~/qa-evidence/20261222/asrplus-311-vm-harness/20261222T184752-dd5ae4/`). The live runs found and fixed two harness bugs: requests were not canonical JSON, and already-connected stations were not counted. Harness note: a new guest address needs its SSH host key trusted (verify the fingerprint first).

`tools/vm-harness/five_hub_sim.py` simulates all five hubs offline with the failure cases (unreachable hub, no snapshot, failed units, enforcement on, failed install and rollback, failed rollback, link drift, exemption mismatch, maintenance window, out-of-scope nodes); covered by CI.

## Not covered yet
- Idle disconnect actually disconnecting a station (enforcement stays disabled until separately approved).
- Member reboot reconnect; five-member scale (needs more assigned VMs).

## Needs Josh
- Go-ahead and a window for any real hub install.
- Live #238 steps (recovery, updater acceptance on hubs): prohibited until he approves each exact host and effect.
- Any additional VM assignment for a five-member run.
