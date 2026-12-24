# ASRPlus — instructions for Claude

## Standing rule: instructions always match the latest work
Whenever a change alters ASRPlus behavior, a setting, a default, an install or update step, or a menu page, update every instruction and doc it touches **in the same change**: this file, `README.md`, `docs/operators-manual.md`, `docs/system-requirements.md`, `package/TESTER-CHECKLIST.md`, the root `MODEL_HANDOFF.md` and the release notes. A change that leaves a doc stale is not done.

## Rules
- Every ASRPlus feature is off by default. The master reaches members over locked-down SSH with signed commands; members never log in to it.
- ASR stays the source of truth (bans, favorites, bridges). ASRPlus never edits an ASR list directly.
- Keep private Netoholics features out of public releases. Never touch Johnny's or Thomas's nodes.
- No AI-initiated ASRPlus installs. Test on owner-assigned machines only; the multi-node harness is `qa/` and the VM tool is in the docs.
- Tests: `python3 -m unittest discover -s asrplus/tests -p 'test_*.py'` (also run by `build-release.sh`). `asrplus/VERSION` rides ASR releases.
- Release steps are in `docs/release-checklist.md` at the repo root.
