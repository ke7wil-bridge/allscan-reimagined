# ST:ASL Picard design lock

Owner accepted the final ST:ASL design and cleanup on December 1, 2026. Preserve this visual baseline when changing the dashboard. This is a theme-only contract; shared behavior and responsive geometry remain governed by the ASR regression/design lock and the owning feature.

- Black background, neutral slate-gray structural bands and rail, restrained cyan and coral accents; no decorative blue/coral end segments on module bands.
- Header branding and navigation use the Picard palette. Resting menu buttons are blue-gray, active buttons cyan. Root and nested menus use black surfaces, slate borders, off-white text, and cyan interaction highlights.
- Command/connection module top and bottom widths align. Digital Bridge Status frame fits the occupied card rows, including the dedicated Net Bridge row, without changing the approved standard-card widths or behavior.
- Disconnect uses the approved brick-red accent (#e78568 text, #c96155 border); Ban uses salmon coral (#ff977c). Both have slate backgrounds, 4px corners, inset-reinforced borders, and accent fill on hover or keyboard focus. Status colors, permissions, and action semantics remain unchanged.
- Support the six-Talker layout and Command Center from #384 when integrated; do not replace the current main-branch dashboard structure or take ownership of #384 in this theme branch.
- Preserve the existing mobile fallback, Favorites, update dialogs, other themes, and ASRPlus. No radio service changes.

Qualification: production build, 65 bridge-frame configurations at five desktop widths, and header/menu/action checks at 1200, 1440 and 1920px passed with the coordinated #384 snapshot. The final CSS cleanup preserves the approved rendering; compiled JavaScript is byte-for-byte unchanged in the integrated candidate. A pre-existing ESLint error in #384's ConnectionActionMenu is outside the theme scope. Owner accepted the visual review. Required repository release gate remains unchanged; this is not live audio or release publication approval.

Implementation: src/styles/asr/12-st-asl-picard.css, imported after the existing responsive/locked stylesheets. Use the existing protected design-lock approval process for deliberate changes to this contract.


## Owner-approved ASRPlus parity refinement — December 1, 2026

The owner approved the updated regular ASR and ASRPlus ST:ASL visual previews. This refinement supersedes conflicting decorative geometry and palette details above, while retaining the functional and release gates.

- 112px desktop header; four access controls in regular ASR; SYSTEM ACCESS in condensed bold coral lettering with .12em tracking.
- Square slate module frames, 20px bottom bands, wider Talker/Favorites/Connections modules, and alternating black/dark-gray non-active connection rows. Preserve the approved #384 command and connection behavior, card geometry, and TX/relay/idle state colors.
- Shared twelve-segment stationary palette, from top to bottom: #51566b, #777e94, #3dbfe6, #ff977c, #aeb5c7, #303646, #35a3c7, #3dbfe6, #ff977c, #777e94, #d0d3dd, #51566b. Number labels contrast with their backgrounds; the curved arm remains slate.
- Random header numbers muted cyan; only digits animate. Animation is suspended when the frame is hidden, the document is hidden, another theme is active, or reduced browser activity is selected. Segment DOM identity is stable.
- Desktop theme selection persists through zoom/resizing. Compact framed shell at 851–1199px; below 851px retain the palette and accessible single menu, without the decorative arm. Actual mobile devices retain standard fallback and their saved desktop preference.
- Menu dismissal clears submenu state. Keep menu permissions and all command semantics unchanged.

Qualification: production builds and sixteen desktop resize/menu and simulated mobile checks passed on both the main-based candidate and an isolated integration of the approved #384 snapshot ee6f8f3 with main 20bfb78. Final integrated header typography and layout rechecked after restoring #384's shared stylesheets. Owner accepted synthetic-data screenshots at 1920, 1440 and 1024px. This does not authorize a live deployment or release publication; preserve the release gate and coordinate integration with #384.

## Owner-approved Talkers elbow correction — December 1, 2026

The decorative rail must not cover the first module's square title corner, including when notices are dismissed and the browser is zoomed. Preserve the outer curve and palette, tighten the inner curve and use 24px desktop / 22px compact dashboard top padding rather than the larger interim clearance. The owner approved the revised live MasterHub view. Scope: regular ASR CSS only; ASRPlus, radio services, command behavior and the existing release gates remain unchanged.

Add 5px top breathing room above the fixed desktop/compact header; shift the rail and dashboard together to preserve the approved clearances.
