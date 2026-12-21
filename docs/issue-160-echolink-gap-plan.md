# Issue #160 — EchoLink gap report and closure plan

Snapshot: `main` at `a645ada603334dc1da929acbbc9988b612c3f40c`
on 2026-12-21. This is a source and issue-record assessment only. It does not
authorize installation, configuration changes, service interruption, or live
testing.

## Conclusion

Most of the operator workflow is already on `main`: administrator-only setup,
configuration import, protected credentials, backups and restore, module
enable/disable, diagnostics, and independent RX/TX gain controls. The dialog is
reachable from **Settings → Bridges → Open EchoLink Setup**. The scroll-position
and ambiguous Save-button defects reported during node 641890 testing were
subsequently fixed by PRs [#661](https://github.com/ke7wil-bridge/allscan-reimagined/pull/661)
and [#684](https://github.com/ke7wil-bridge/allscan-reimagined/pull/684).

Issue #160 is not complete. Despite the **Install and enable** label, ASR does
not install a missing EchoLink driver or package. It disables the button when
`chan_echolink.so` is absent, and the helper tells the operator to update
`asl3-asterisk`. The current automated "fresh install" fixture starts with a
fake module already present; it validates first-time configuration, not package
installation.

The current issue record also leaves three installed-system acceptance items
open: native ASL3 install/diagnostics/backup restore with a validated EchoLink
account, gain readback after a page reload and restoration to the original
value, and measured bidirectional gain/clipping through the real audio path.

## Requirement assessment

| Requirement | What exists on `main` | Remaining gap |
|---|---|---|
| Detect installed, enabled, and loaded state | The helper resolves Asterisk's `astmoddir` plus ASL3 multiarch fallbacks, reads `modules.conf`, checks Asterisk, and reports a plain-language state. | Installed-system coverage still needs the native acceptance below. |
| Guided installation and initial setup | The UI validates station fields, explains UDP 5198-5199 and TCP 5200, writes the managed configuration, enables and loads the module. | No package/dependency installation exists. A missing driver cannot be remediated in ASR. Network guidance is static; it does not prove external UDP forwarding. |
| Protect credentials | The password is accepted only in a POST body, passed to the root helper on stdin, omitted from status/audit output, and stored in a non-world-readable configuration. Root-only backups are used. | Recheck redaction and file modes in the real native install path; do not place credentials in acceptance artifacts. |
| Preserve existing installations | Existing fields are read into the form. ASR changes managed keys, warns on a hand-made Docker setup, backs up before writes, and offers restore. | Restore is fixture-tested and Docker-tested, but the issue record says native restore with a validated account remains untested. |
| Enable, disable, update, and diagnose safely | Module state, local UDP listeners, directory TCP reachability, registration, and recent redacted warnings are exposed. Asterisk is not restarted. A disruptive `chan_echolink` reload requires confirmation; gain uses `app_rpt` reload. | Saving station details reloads `chan_echolink` even when values are unchanged. The confirmation does not show active EchoLink sessions. Add no-op detection and session-aware impact text before claiming unnecessary disruption is avoided. External UDP reachability remains an operator/router check. |
| Independent RX/TX gain | `erxgain` and `etxgain` are written to the selected node stanza, bounded to -20..+12 dB in 0.5 dB steps, read back, persisted, and applied with `module reload app_rpt.so`. Unity/default controls and a warning above +6 dB exist. | The sample-clipping self-test exercises helper math, not Asterisk's real audio path. Live testing proved bidirectional audio and one TX config write, but not quantitative gain, clipping, restored value, or reload persistence. |
| Accessible desktop/mobile workflow | The dialog has focus trapping, Escape handling, focus return, ARIA state/error text, directional labels, and a narrow-screen layout. | Record installed desktop and mobile keyboard/screen-reader acceptance; current UI checks are primarily source assertions. |
| Automated and virtual coverage | Release-gated self-tests cover native-style and Docker fixtures, missing/disabled module states, configuration rollback, secrecy, locks, persistence/readback, gain bounds, and simulated clipping. | Add package-install transaction tests, no-op/session-impact tests, browser behavior tests, and an actual disposable native ASL3 install. Fixtures and config readback cannot close real audio acceptance. |

## Closure plan

### 1. Add a bounded driver-install transaction

- Detect the exact supported ASL3 package and candidate version using the
  installed distribution's package metadata. Never accept a package name,
  repository, URL, or command from the browser.
- Present a read-only preview: current package/module state, proposed package
  action, files that may change, required network access, and whether an
  EchoLink reload will interrupt active sessions. Require a fresh explicit
  confirmation.
- Serialize against ASR maintenance and package-manager operations. Capture
  configuration pre-images before installation. Do not remove a pre-existing
  package during rollback; if ASR newly installs a shared Asterisk package and
  later configuration fails, restore configuration, disable the module, and
  report the retained package rather than risking removal of shared runtime
  files.
- Keep native and Docker behavior explicit. On Docker, install only through a
  separately qualified container-image/update path; do not run an unreviewed
  package mutation inside the running Asterisk container.
- Verify the package state, module path, configuration ownership/mode, module
  load, and registration after apply. Failure must restore the configuration
  pre-images and leave a clear redacted diagnostic.

### 2. Avoid unnecessary disruption

- Compare normalized managed values before writing. Return a no-change result
  without backup churn or module reload when station details and module state
  are already correct.
- Read active EchoLink sessions immediately before a disruptive apply and show
  their count in the confirmation. Recheck after confirmation so a stale
  preview cannot silently interrupt a newly active session.
- Preserve the existing `app_rpt`-only gain reload and verify that AllStar and
  EchoLink link state is unchanged across a gain-only operation.

### 3. Extend automated and virtual tests

- Cover package absent/present, package metadata unavailable, package-manager
  lock contention, download/install failure, module-load failure, interrupted
  apply, rollback, secret redaction, and post-reboot persistence.
- Prove unchanged station input performs no `chan_echolink` reload and that a
  changed input requires a current session-aware confirmation.
- Exercise status, configure, enable/disable, diagnostics, gain, page reload,
  and restore in a disposable stock native ASL3 VM. Keep the existing Docker
  fixtures and regression gate.
- Add browser tests at desktop and narrow mobile widths, including keyboard
  traversal, focus return, error association, both Save actions, and persisted
  gain readback.

### 4. Run controlled installed-system acceptance

Use a non-production native ASL3 node and an authorized validated EchoLink
account. Record versions and redacted evidence; never capture the password or
peer personal data.

1. Begin with the EchoLink package/module absent. Install from ASR, complete
   setup, verify module state, UDP listeners, directory reachability, and
   directory registration, then reboot and repeat the checks.
2. Repeat with a preconfigured hand-made installation. Confirm import without
   change, create a backup, make a harmless reviewed edit, restore the backup,
   and verify byte-level configuration recovery plus registration recovery.
3. Save distinct RX/TX values, reload the page, and verify UI readback and the
   active node stanza. Restore the original values, reload again, and verify
   both UI and file state.
4. With an authorized live peer or calibrated loop, inject the same test audio
   at at least -6, 0, and +6 dB in each direction. Record RMS/peak change within
   a defined tolerance, confirm channel direction, and observe clipping at the
   upper bound. Verify active AllStar/EchoLink links before and after each
   gain-only apply.
5. Exercise a controlled failure and restore path. Confirm the prior working
   configuration and registration return without an Asterisk restart.

The current issue suggestion is node 53430 or a coordinated community tester
for native acceptance. Choose the target and outage window separately; this
plan is not that authorization.

## Closure gates

Close #160 only when all of the following are attached to the issue:

- ASR can install the supported missing driver/dependency path, or the issue
  goal is explicitly narrowed by the owner.
- Automated transaction, rollback, reboot-persistence, no-op, browser, and
  secret-redaction tests pass in the release gate.
- Fresh and preconfigured native ASL3 acceptance passes, including diagnostics
  and backup restoration.
- RX/TX values survive page reload and reboot and can be restored to baseline.
- Quantitative bidirectional gain and clipping evidence comes from the real
  Asterisk/EchoLink audio path, not configuration readback or simulated sample
  math.
- Results are redacted, linked to exact build/version evidence, and explicitly
  record any remaining untested condition.

## Source evidence reviewed

- `src/components/EchoLinkSetupDialog.tsx`
- `src/lib/echolinkSetup.ts`
- `scripts/asr-echolink-setup.py`
- `scripts/asr-echolink-setup-self-test.py`
- `scripts/asr-echolink-ui-api-self-test.py`
- `scripts/asr-reapply.sh`
- `docs/echolink-setup.md`
- [Issue #160 and acceptance comments](https://github.com/ke7wil-bridge/allscan-reimagined/issues/160)
- [Initial implementation in PR #545](https://github.com/ke7wil-bridge/allscan-reimagined/pull/545)
