# AllScan v1.11 compatibility — #563

Beta 8.9.2 already includes v1.10 (see #539 and asr-allscan-v110-539.md). Scope here is the incremental v1.11 change, preserving the earlier overlay. The original pre-merge upstream snapshot was 736dc6deec4d26e446f48da58f15a08368dbfe52; actual PHP metadata is v1.11. Two independent archive downloads matched SHA-256 c5c830e14b1e3dfde9c5ee2d912fa460b8679db819902214682a57ea438916bb. The prior v1.10 archive also matched its existing manifest. Verified archive extraction and file inventory show only README.md, AGENTS.md, css/simple.css, include/common.php, js/simple.js and js/main.js changed. The common.php delta is version-only; the other functional assets come directly from the pinned stock archive. No upstream agent instructions were executed.

Added exact v1.11 overlay, expanded package manifest, native scheduler ownership, compatibility and regression matrices, and temp-only terminal/browser v1.10-to-v1.11 backup/recovery coverage. Existing overlays remain unchanged. No change to published 8.9.2 notes or version metadata.

Local PASS: verified archive and change inventory; PHP lint of all new overlay PHP files; stock common/main/simple JS syntax; shell syntax; source consistency; stock updater; scheduler migration and integration; AMI guard; bridge Settings; authoritative feed; meter labels; CPU consumers; maintenance regression; installer rollback (including recovery from intentionally corrupted digest and missing active tree).

Focused upstream sorting fixture: clicking Keyed first puts positive durations shortest-first, preserves ties and places '-' last; second click reverses positive durations. A legitimate zero age ('0') incorrectly sorts after all positive durations on the first click and before them on reverse. This is a stock upstream edge case, not an ASR overlay regression. Do not claim full Keyed sorting acceptance; validate actual stock UI and determine correction with upstream or reviewed ASR-specific handling before qualification. No initial-load automatic sort is claimed.

Pending: browser layout and controls including actual Keyed/stats, Favorites and connection behavior; full native/Docker installation/upgrade/rollback; exact-head CI and integration; cumulative Beta 8.9.3 What's New (coordinate with #556); owner approval and independent #511 publication gate. No production installation or new VM.

## December 16 — incremental qualification

Integrated current main (7fcf57bc, #560) into the isolated feature branch without conflicts. Re-ran source consistency and temp-only installer rollback, including #560's stock ASTDB backup safeguards: PASS. Actual Docker upstream packager executed on the development host into an isolated evidence directory and verified the Git commit and v1.11 metadata: PASS. Static Docker/release contracts PASS; this is not an installed container test.

Chromium with the actual pinned TouchGUI JavaScript/CSS and static markup extracted from simple/index.php: 1280x800, 800x480, 390x844 and 320x640 PASS for four badge cells (including zero age and missing stats), containment/no horizontal overflow, synthetic connect/disconnect request arguments, read-only disabled controls, and no JavaScript exceptions. All HTTP/SSE responses were mocked and network traffic was isolated; no live radio action or server authentication was exercised. Evidence: /home/josh/qa-evidence/asr-563-20261216/touchgui-fixture.cjs. The earlier sorting edge case remains open; preserve stock source rather than silently patching /allscan/.

ASR v1.11 Settings browser fixtures: standard DMR setup, Beacon two-stage and auto-activation PASS. Still outstanding: authenticated installed native and Docker upgrade/rollback, actual Favorites/connection parity, exact-head CI and release integration. CI requires the owner's exact-head design-lock approval because build-release.sh changes.

Suggested cumulative Beta 8.9.3 What's New entry: **AllScan v1.11 compatibility** — Adds support for the updated touchscreen layout and stock Favorites Keyed sorting, while retaining earlier supported AllScan versions. Coordinate final wording with #556; do not claim the upstream zero-age sorting defect is fixed.

## December 16 — upstream PR #42 accepted

David Gleason merged the Keyed sorting fix as official upstream commit
`1adc007213b4e64b2e3db973da5457f3e1ac0f42`. The v1.11 manifest now pins
that commit and SHA-256
`a3d7420fca2be3a5958f02156b07c093bb9cd33cf152d5f2da5914f36668fc64`.
Two independently downloaded archives matched exactly; the full extracted
inventory differs from the previous pin only in js/main.js. PHP metadata
remains v1.11. No local patch to stock AllScan is necessary.
The previous zero-age failure is superseded by the merged upstream fix,
subject to the exact-stock regression below. The first Keyed click sorts
ascending by elapsed seconds (including zero), the next reverses it, and
missing values stay last. No initial-load automatic sort is claimed.

Exact-stock isolated sorting fixture: PASS for zero and positive ages, compound durations, stable ties, missing values last, reversal and direction arrows, switching columns, and unchanged RX/link-count defaults. Native stock updater self-test, maintenance regression, deployment source authority, actual Docker upstream checkout and byte comparison to verified archive: PASS. Installed and full CI qualification remain outstanding.
