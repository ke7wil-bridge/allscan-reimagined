# Public ASR release notes and What's New

Beginning with Beta 8.8, use the following owner-approved order for every release (#419). Use the authoritative Markdown file in `release-notes/`, consumed by the installed What's New dialog and published release notes. Omit empty sections and preserve the relative order:

1. Features
2. General Improvements
3. Dashboard & Appearance
4. AllStar
5. Bridge Features
6. Bridge Improvements
7. Other applicable sections (including Upgrade Notes)

Use `## Changes — <category>` for shipped changes. Put upgrade advice under `## Upgrade Notes`, separate from shipped changes. Private or experimental companion applications must not appear in public notes or announcements until officially part of ASR. Keep bridge-specific features under Bridge Features, not Features. Review all changes from the last released tag, exclude unfinished work, obtain owner approval for wording and ordering, then qualify the exact candidate before requesting separate publication approval. Never imply an unmerged or unqualified capability is shipped.

For point releases within the same beta series, retain every published base and preceding point-release change in its original category, preserve category order and append the new fixes. Verify inclusion against the authoritative preceding release files; do not replace the cumulative list with a hotfix-only list. Never modify a published tag or package in place.

## Beta 8.9.8 onward: start at Beta 8.9.7 (owner ruling 2026-12-19)

Starting with Beta 8.9.8, What's New and the release notes list only changes from Beta 8.9.7 onward. Drop older Beta 8.9 through 8.9.6 entries; keep every Beta 8.9.7 and later entry in its original category with its original version label, and append the new changes. The "Changes from Beta 8.9.7 through Beta X" summary in `src/config/whatsNew.ts` follows the same rule. A final `## Changes — Coming Soon` section may announce upcoming work such as Release Candidate 1; it is not a shipped change and carries no version label. `scripts/asr-release-notes-self-test.mjs` enforces this once the package version is bumped.

## RC.1 (owner ruling 2026-12-22)

The first release candidate is versioned `1.0.0-rc.1` (label "v1.0.0 RC.1"), not Beta 8.9.8. Its notes are `release-notes/v1.0.0-rc.1.md`, list changes from Beta 8.9.7 onward, and tag new entries "(RC.1)". The beta-series version-attribution gate in `scripts/asr-release-notes-self-test.mjs` does not apply to rc versions, so check attribution by hand until that test is extended.

## RC.1.1 (owner ruling 2026-12-27)

The next release after RC.1 is `1.0.0-rc.1.1` (label "v1.0.0 RC.1.1"). Its notes list only its own changes, tagged "(RC.1.1)". Entries and upgrade notes already listed in RC.1 are not repeated. This replaces the point-release "cumulative list" rule above for RC.1.1. rc.2 will be ASRPlus folded into ASR.
