# Model handoff — AllScan Reimagined

Updated 2026-12-22. Live state (git, `gh`, CI) beats this file. Also read `CLAUDE.md`, `docs/release-checklist.md`, `../REPOSITORY_HANDOFF_INDEX.md`.

## State
- Origin `ke7wil-bridge/allscan-reimagined`. Published: Beta 8.9.7. `main` has `release-notes/v1.0.0-beta.8.9.8.md` (unreleased). RC.1 published; RC.1.1 (ASR Assist, notes `release-notes/v1.0.0-rc.1.1.md`) is being prepared and needs Josh's typed go to publish.
- ASRPlus lives in `asrplus/` (v0.4.4, off by default, rides ASR releases). Private Netoholics repo: `~/repos/netoholics-vps`. Docker nodes: plain install refuses (no change); `install.sh --docker` = host-only member via `asrplus_runtime.py` (fixed docker exec tables, updates via ASR container updater queue; master/page/full backups not yet; settings backups work via `MappedRoot` in `asrplus_settings_backup.py` (container folders from ASR's Docker profile, packaged `asr-config-export.py` as crypto helper); capacity limit, idle, exemptions work via a staged patched module + one compose override and a "Restart now" container recreate: `asrplus_capacity_docker.py`); plan: ~/qa-evidence/asrplus-docker-20261225/PLAN.md (local).
- ASR Assist for the whole ASRPlus network (dashboard panel, Rules > ASR Assist): see `asrplus/README.md`, "ASR Assist panel".
- Open issues: #123 multi-DMR, #160 EchoLink, #434 passkeys, #449 AI agent (rc.2+), #511 Beacon, #547 Opus, #562 log storage (waiting on Adam's Pi report), #567 resources, #638 D-Star.

## Architecture
React/TypeScript/Vite in `src/`; PHP/Python backends in root, `server/`, `scripts/`. `/asr/` is ASR, `/allscan/` stays stock. Overlays in `compat/`. Bridges use the native runtime (`docs/architecture/`). Releases are signed. Tools: `ops/`, `scripts/`, `qa/`, `support-service/`.

## Commands
`pnpm lint`, `pnpm build`, `pnpm test:support`, `pnpm test:support:browser`; full suite once before release: `~/.local/bin/dev-qa-run -- bash build-release.sh`. Visual baseline: `scripts/asr-css-visual-baseline.mjs`, `asr-css-visual-compare.py`, `asr-css-qualification.sh`.

## Rule
Instructions and docs must match the latest work; update them in the same change.
