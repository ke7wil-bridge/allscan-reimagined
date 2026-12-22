# ASR #567 resource qualification collector

This read-only Linux-host tool records repeated, equal-duration observation
windows for the installed before/after gate in issue #567. It does not start a
VM, run a build, change admission, install software or decide PASS. Run
representative build/browser QA and the separately authorized existing-VM
admission through the normal `dev-qa-run` workflow while this collector is
active; record any admission rejection independently.

Use cgroup v2 paths for each broker and the QA slice. Paths vary by host, so
resolve and inspect them before the run. The output includes host CPU, load,
CPU PSI60/300, fork rate, each named cgroup's CPU, Docker exec-create counts,
and QA-slice throttling deltas. Docker command arguments are neither collected
nor written.

```sh
mkdir -p "$HOME/qa-evidence/asr-567"
python3 tools/resource-qualification/resource_qualification.py collect \
  --label before-installed-candidate --output "$HOME/qa-evidence/asr-567/before.json" \
  --cgroup provisioning=/sys/fs/cgroup/system.slice/EXACT.service \
  --cgroup asterisk=/sys/fs/cgroup/system.slice/EXACT.scope \
  --qa-slice /sys/fs/cgroup/user.slice/EXACT.slice

# After the exact candidate is installed and all operator-controlled activity
# is made comparable, repeat with a new output file and label, then:
python3 tools/resource-qualification/resource_qualification.py compare \
  "$HOME/qa-evidence/asr-567/before.json" \
  "$HOME/qa-evidence/asr-567/after.json" \
  --output "$HOME/qa-evidence/asr-567/comparison.json"
```

Reports are mode 0600 and existing files are never overwritten. A comparison
refuses different boot IDs, window counts, or window durations differing by
more than five percent. It is descriptive evidence only: the operator must
still document comparable node/browser activity, actual admission outcome,
installed fingerprints, functional regressions, rollback and reboot
persistence. No installed-node qualification was performed by adding this
tool.

Offline validation:

```sh
python3 -m unittest -v tools/resource-qualification/test_resource_qualification.py
```
