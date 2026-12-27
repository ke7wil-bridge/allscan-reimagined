# ASR release checklist

Use this for every release. Stop on any failure; never mark a skipped step passed.

## 1. Prepare
- [ ] Every issue in scope is merged into one candidate branch; held PRs stay out.
- [ ] `package.json` version, `release-notes/v<version>.md` and the in-app What's New agree.
- [ ] Instructions match the work: `CLAUDE.md`, `asrplus/CLAUDE.md`, `MODEL_HANDOFF.md`, `README.md`, `docs/` and the in-app help describe the current architecture, procedures and version. Any stale line is fixed in this release.
- [ ] ASRPlus `asrplus/VERSION` is higher than the last release if anything under `asrplus/` shipped changed (`python3 asrplus/package/release_guard.py` must pass). After the build, append `python3 asrplus/package/release_guard.py --print` output to `asrplus/package/released-versions.txt`.
- [ ] Release notes keep the terminal install command and list what was not tested (hardware, live radio).
- [ ] Deep CSS and JavaScript cleanup after feature freeze (standing rule for every ASR and ASRPlus release):
      1. Take a visual baseline first: screenshots of the dashboard, Admin pages and dialogs on every theme at desktop and phone sizes.
      2. Clean up: remove dead or duplicate CSS rules and selectors, unused JavaScript and leftover debug code, without changing behavior.
      3. Re-capture and compare with the baseline. Any unintended visual or behavior change blocks the build until it is fixed. Locked UI must be identical.

## 2. Build and test
- [ ] Full suite once, from a full (not sparse) checkout, with `umask 022`:
      `~/.local/bin/dev-qa-run -- bash build-release.sh`
- [ ] A test that only passes on rerun is recorded as flaky, and the full suite is run again.
- [ ] CI release gate green. After Josh approves the change in chat, Claude posts `approve-design-lock <full head SHA>` for each new head.
- [ ] Pre-release UX audit gate passes (part of the suite: `python3 scripts/asr-dashboard-auth-gate-self-test.py`).
- [ ] `cd release && sha256sum --check *.tar.gz.sha256`

## 3. Install test (assigned test node only, with Josh's go-ahead)
- [ ] Record version, failed units, node links and config checksums.
- [ ] Install the exact package; check version, health, failed units and node links.
- [ ] Roll back, check again (including the reapply service), then reinstall.
- [ ] Any file newly installed by `asr-reapply.sh` or newly checked by `asr-integrity-check.sh` is guarded by "only if this release ships it". After a rollback, the newer copies of both scripts run against the older release.
- [ ] Reboot persistence and two-way audio where the release touches them.
- [ ] For bridge-client changes, verify DMR, YSF, P25, NXDN, M17 and D-Star cards on both standard and Docker installs: roster, Last Talker, CONN/DISC activity, and a real connected-client Kick plus Ban/Unban.
- [ ] Run the [pre-publish visual review](pre-publish-visual-review.md) on the test node. Any failure blocks publishing.
- [ ] Save evidence under `~/qa-evidence/<issue-date>/`.

## 3b. ASRPlus multi-node capacity test (releases touching ASRPlus or capacity)
- [ ] Offline: `cd tools/vm-harness && python3 -m unittest -v test_vm_harness.py` and `asrplus/tests/test_capacity.py` pass.
- [ ] Dry run: `python3 tools/vm-harness/vm_harness.py --dry-run ...` on the assigned dev VMs; keep plan.json.
- [ ] Live on assigned dev VMs only (controller + members, same `--limit` everywhere): `--scenario capacity-cap --limit <n>` passes (limit admitted, next caller refused for capacity, freed slot reusable). Exit 0 required; a skipped run is not a pass.
- [ ] Evidence from `~/qa-evidence/<issue-date>/asrplus-311-vm-harness/<run-id>/` saved. Plan: [five-hub rehearsal](qualification/asrplus-five-hub-rehearsal.md).

## 4. Publish (ask Josh first)
- [ ] Josh confirms publishing. Public and production installs are Josh's browser click.
- [ ] Before publishing, run the read-only Docker updater preflight on 641890 against the candidate; a refusal (for example the manual EchoLink host service) blocks publishing until resolved.
- [ ] The preflight does not inspect the candidate. Also compare the updater on 641890 (`sha256sum /usr/local/libexec/allscan-reimagined/asr-container-updater.py`) with the candidate's: if they differ, the update only proceeds when the installed one is rc.1.2 or newer and both declare the same `RECOVERY_CONTRACT`; otherwise reapply the candidate's host side first.
- [ ] Merge to `main`, then build the package from that exact commit.
- [ ] Sign it on the build laptop (Josh's owner-only key; see `release-signing/README.md`):
      `bash scripts/asr-sign-release.sh release/`
      It must print `Signed ... with the key pinned as ...`. Any error blocks publishing.
      `bootstrap.sh` on `main` installs only signed releases, so publish promptly after the merge.
- [ ] GitHub pre-release `v<version>` with the `.tar.gz`, `.tar.gz.sha256` and `.tar.gz.sha256.sig`:
      `gh release upload v<version> release/allscan-reimagined-<version>.tar.gz release/allscan-reimagined-<version>.tar.gz.sha256 release/allscan-reimagined-<version>.tar.gz.sha256.sig`
      Updaters and `bootstrap.sh` refuse a release without a valid `.sig` ("This update isn't signed by the ASR release key").
- [ ] Verify the download checksum and that `bootstrap.sh` and the update dialog offer it.
