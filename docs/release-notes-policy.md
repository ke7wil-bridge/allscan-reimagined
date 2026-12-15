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
