# Five-node ASRPlus VM qualification gate

Issue #311 is a code-only, fail-closed evidence gate for five already-assigned
test VMs: one controller, four members, and at least two `thomas-asl3-test-*`
guests. It contains no VM lifecycle, SSH, deployment, or production action.

The committed example is disabled. A supervised collector must explicitly
enable its private copy, collect fresh JSON from each guest, and preserve the
synthetic identities. Do not commit host addresses, credentials, or evidence.

The gate requires:

- exact guest, role, synthetic node, and synthetic inbound-caller identity;
- controller visibility of exactly four members;
- an absolute, configured, existing, writable `archivedir`; and
- fresh matching `RXKEY` and `RXUNKEY` archive events for each synthetic caller.

Review the inert collection plan:

```sh
python3 tools/vm-qualification/vm_harness.py five-node --plan
```

Validate a separately collected evidence directory only after the five VMs
are assigned and started by an authorized owner:

```sh
python3 tools/vm-qualification/vm_harness.py five-node \
  --evidence private-evidence-directory
```

This gate does not qualify audio, enforcement, VM isolation, installation, or
feature behavior. Those scenarios remain separate additions after their code
exists; this change deliberately does not touch the #313-330 feature stack.

## Three-node profile (josh-asl3-dev-1..3)

`vm-harness-3node.example.json` (`"profile": "three-node"`) is one controller
plus two members, using only `josh-asl3-dev-1..3`. `guest_collector.py` runs on
a guest: `inject` appends synthetic `RXKEY`/`RXUNKEY` lines (18xx/19xx ids only)
to the node's `archivedir` day file and records them; `collect` prints evidence
JSON for `vm_harness.py`; `cleanup` removes exactly the recorded lines. It
starts no VM and opens no connection. VM starts remain a supervised, owner-
authorized step (`dev-capacity-wait 120` first). Tests: `cd tools/vm-qualification
&& python3 -m unittest test_vm_harness test_guest_collector`.

## Windows mock-network profile and runner

`vm-harness-windows.example.json` (`"profile": "windows-mock"`) targets
`asrp-test-d13/d12/u24`. `harness_run.py --transport ssh|virsh` is the
supervised runner: it backs up `rpt.conf`, enables a private `archivedir`,
injects/collects/cleans up, then restores `rpt.conf` and verifies the sha256.
The ssh transport uses the existing existing `ssh -J` route only (no new keys).
It never links nodes, reloads Asterisk, or starts/stops a VM. Synthetic 18xx/19xx
ids only; the real node numbers on these VMs are never used.

### Lab-specific values

SSH ports, the login user, the jump host and any bind-mounted `rpt.conf` path are read
from an untracked `harness-local.json` (see `harness_run.py`), not committed.

To use your own VMs, copy a bundled `vm-harness*.example.json` to the same name
ending in `.local.json` (untracked); it is used in place of the bundled one. On a
guest everything lives in `/var/lib/asrplus-harness` (root only) and is removed at
the end; if that folder is still there, an earlier run did not finish.
