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
