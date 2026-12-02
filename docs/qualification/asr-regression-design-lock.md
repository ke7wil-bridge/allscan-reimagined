# ASR approved regression/design lock

Owner accepted the visual fixes in #363/#364 and reported #365 appears to work on November 29, 2026. This is a behavioral/design contract, not permission to freeze feature development or a claim of full live qualification. Existing #354 six-track geometry and the existing bridge/talker qualification documents remain authoritative where consistent with the current supported architecture.

- Standard bridge widths are independent of the number of Standard cards; desktop uses six equal tracks, centered partial rows. Optional Net Bridge occupies a dedicated centered row at the same responsive width. Preserve card heights, typography, touch targets and existing controls.
- Both activity headers use one centered three-column grid: right-aligned labels, fixed counter column and aligned chevrons, including 0–100 counts, unavailable/loading states, open/closed panels, mobile/tablet/desktop and themes. No internal roster scrollbar.
- Current Talker uses the actual incoming source, not an AllStar transport/relay; location is resolved from that identity. Preserve source/TX, Relay and green Idle semantics, EOT, history, and node 1999 presentation without invented activity.
- Recent Activity includes real CONN/DISC and incoming TX, filters infrastructure, preserves identity, does not invent a connection at initial observation or a disconnect from an unavailable source. A snapshot collector cannot promise every short session will be observed. Native and Docker recovery must preserve manual holds, protocol separation, and radio behavior. Live audio, reboot and upgrade qualification remains a separate explicit gate.

## Required workflow

The existing required `build-and-test` release gate runs rendered geometry, activity, recovery and related functional tests. Do not weaken or delete locked tests, change the contract, or change the approval mechanism without explicit owner approval. If a PR changes a protected contract/test/approval file, the repository owner must comment exactly `approve-design-lock <full PR head SHA>` on that PR and rerun the gate. New pushes require fresh approval. Changes that preserve the locked behavior do not need this extra approval. The initial introduction of this contract is authorized by #367; subsequent changes require the recorded approval. Repository administrators can still alter repository rules and workflows, so this is not an absolute security boundary.

## Deployment and recovery

The release gate generates `payload/frontend-manifest.json` from the qualified built HTML and referenced CSS/JS. The native integrity checker verifies authoritative files before automatic reapply and refuses repair from a mixed/stale authority; native reapply verifies the staged frontend before activation. A valid authority with a mismatched live frontend is repaired in web-only mode. Docker verifies the image frontend before replacing the live web tree and verifies the resulting copy. The manifest is independent of the web tree; never regenerate it from an unverified deployed tree during repair. For a selective hotfix, build from the correct accepted baseline, test the exact candidate, capture its manifest before activation, back up and verify both authoritative and live copies, and verify HTTP-served asset hashes. Record per-node source/asset hashes and evidence in the issue. A new qualified release or authorized rollback has its own manifest; do not blindly pin all future releases to the same bundle hash. Keep previous accepted manifest evidence in backups. Do not trigger radio restarts solely to correct CSS drift.

Owner acceptance is required for deliberate visual baseline changes and live behavior qualification. Browser fixtures do not prove real-world audio or protocol reliability. Legacy releases lacking the manifest retain their existing integrity behavior until migrated.

## #384 — Command Center responsive layout (owner approved December 1, 2026)

Accepted baseline: `d82b6c00a2688f0c86f82ad37b4e36a53663d660`, reviewed live on MasterHub. Preserve the following unless the owner explicitly approves a change:

- One Command Center module (stable `connections` identity); the redundant Node Controls module is retired. Keep saved dashboard ordering compatible and Favorites node selection focused on the remaining node input.
- Desktop: separate, unboxed toolbar above the connection table, entry and connection options on the left, Node Messages in the center, administrator controls/Commands/Talkers/Favs on the right when the available frame is at least 1140px. Preserve compact stacked controls at smaller frame widths. Desktop table column headings retain sorting and the table frame/column geometry remains locked.
- Mobile: three aligned control rows; node input, themed action dropdown, Go, Perm and Disc before Conn; Manage Kicks & Bans, Commands, Talkers and Favs; Node Messages with Sort on its right. All three rows share their outer edges. Keep labels fully visible, touch checkbox geometry and balanced gaps, including 320px phone widths. Sort offers all 12 field/direction combinations, with selected state and keyboard accessibility; do not reintroduce a separate sort row inside the table.
- Keep compact mobile table columns Node, Node Info, Times and authorized Actions; no sideways scrolling. Preserve theme-aware typography, actual row data, permission gating, direct row actions, and input/focus/sort stability during refresh. Node Messages expands as an overlay without moving the table.
- Qualification: 14 touch scenarios across standard and ST:ASL; 10 mobile/desktop sort smoke scenarios across five theme/mode combinations; prior eight functional command scenarios and four source-level regressions passed. MasterHub reviewed and accepted by owner; ASRPlus was not modified. Retain the targeted browser regressions. Live command/audio qualification is separate.

ASRPlus parity work is a separate task and must not alter this accepted standard ASR baseline or introduce private ASRPlus source into the public repo.

## #384 — Six Talker cards (owner approved December 1, 2026)

Accepted frontend: `4dd9e05d67e508305d476a753e33ba1ee0687316` (qualification follow-up `f4de09d`), deployed on MasterHub and visually accepted by the owner. Preserve one Current Talker plus five Last Talkers, including empty placeholders, six equal-width cards in wide desktop and accepted tablet layouts, and two balanced rows of three in compact/phone layouts. All themes, including ST:ASL, must support six cards; theme-specific refinements may not change the agreed geometry without approval. Preserve current incoming identity, relay-echo suppression, history ordering/deduplication, and real event times and durations. Do not invent historical events to fill empty cards.

All 45 layout/history assertions passed; the bounded 10-scenario rerun exited successfully. Matrix and ST:ASL mobile/desktop sort recheck passed after an earlier timeout; standard dark/light and Deep Ocean sort scenarios passed in the original run. Frontend manifest and HTTP hashes verified on MasterHub. Backend producer retention changes remain source-only pending normal release qualification; no radio service restart or ASRPlus change occurred in this frontend review deployment.

### Owner-requested final Command Center refinements

Desktop Node Messages fills the space between command groups (8px gaps), including the wider ST:ASL frame; stacked mobile geometry remains unchanged. Preserve theme-aware Perm and Disc before Conn checkbox colors and active desktop sort cues. ST:ASL retains the slate-gray sort badge with cyan arrow, outline and active label. The later approved wider ST:ASL module geometry supersedes the earlier 1280px cap for that theme only. Existing standard-theme cap remains 1280px. The five-theme responsive sort smoke, including the new fill and palette assertions, passed at 390/1440px on the merged main baseline. No change to radio services or ASRPlus.
