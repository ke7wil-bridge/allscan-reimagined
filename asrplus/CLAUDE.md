# ASRPlus — instructions for Claude

## Standing rule: instructions always match the latest work
Whenever a change alters ASRPlus behavior, a setting, a default, an install or update step, or a menu page, update every instruction and doc it touches **in the same change**: this file, `README.md`, `docs/operators-manual.md`, `docs/system-requirements.md`, `package/TESTER-CHECKLIST.md`, the root `MODEL_HANDOFF.md` and the release notes. A change that leaves a doc stale is not done.

## Rules
- Connections and reporting must be instant or very close (Josh, 2026-12-28): never slow or hold back anything that carries connects, disconnects, talkers or status, not even to save load. Make the work cheaper instead.
- Every ASRPlus feature is off by default, except live updates (on by default, `common/asrplus_fast.py`). The master reaches members over locked-down SSH with signed commands; members never log in to it.
- ASR stays the source of truth (bans, favorites, bridges). ASRPlus never edits an ASR list directly.
- Keep private Netoholics features out of public releases. Never touch Johnny's or Thomas's nodes.
- No AI-initiated ASRPlus installs. Test on owner-assigned machines only; the multi-node harness is `qa/` and the VM tool is in the docs.
- Tests: `python3 -m unittest discover -s asrplus/tests -p 'test_*.py'` (also run by `build-release.sh`). `asrplus/VERSION` rides ASR releases. Never reuse a released VERSION with different content: nodes decide "newer" by VERSION (`upgrade.py`), so a reused VERSION lets an older release overwrite a newer build (12-26: rc.1 vs main, both 0.4.0, broke the Docker member). `asrplus/package/release_guard.py` (run by `test_release_guard.py`) fails when package content differs from the recorded release without a higher VERSION; add `<version> <digest>` to `asrplus/package/released-versions.txt` when a release is built.
- Release steps are in `docs/release-checklist.md` at the repo root.
