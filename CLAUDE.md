# ASR (allscan-reimagined) — instructions for Claude

## Standing rule: instructions always match the latest work
Whenever a change alters architecture, a procedure, a command, a menu location, a default, or a release step, update every instruction and doc it touches **in the same change** (this file, `MODEL_HANDOFF.md`, `README.md`, `docs/`, `asrplus/` docs, the release checklist, release notes, in-app help). A change that leaves a doc stale is not done. Before finishing a task, grep the docs for the old wording.

## Start here
- Read `MODEL_HANDOFF.md`, then `docs/release-checklist.md` before any release work.
- Live state beats any doc: check `git`, `gh issue`/`gh pr` and CI before acting.
- Checks: `pnpm lint`, `pnpm build`, `pnpm test:support`, `pnpm test:support:browser`. Run only what covers the change; the full suite (`~/.local/bin/dev-qa-run -- bash build-release.sh`) once before a release.

## Architecture (short)
- React/TypeScript/Vite frontend in `src/`; PHP and Python backends in the repo root, `server/` and `scripts/`.
- ASR installs at `/asr/`; official AllScan stays at `/allscan/` (never redirect). Version overlays live in `compat/`.
- Bridges (DMR, YSF, P25, NXDN, M17, D-Star, Zello, EchoLink, Beacon) run through the native bridge runtime (`docs/architecture/native-bridge-runtime.md`); Docker installs are optional and never auto-selected. Kick/Ban goes through ASR's own bridge path (#708).
- System Health is the read-only health check (`docs/system-health-integrity.md`). Updates are signed; `bootstrap.sh` and the browser updater refuse unsigned releases.
- `asrplus/` is the optional multi-node layer (see `asrplus/CLAUDE.md`).

## Rules
- Separate features on separate branches. Locked UI stays locked: change one thing, stop for a visual check. Never weaken tests or the design-lock gate.
- Real AllStar data only, no synthetic nodes. Plain-language UI. No banners, tracking or cookies.
- Never put secrets, keys, passkeys or node credentials in files, commits or logs.
- Release: follow `docs/release-checklist.md` exactly, including the CSS/JS cleanup with a visual baseline first. Publishing needs Josh's go.
