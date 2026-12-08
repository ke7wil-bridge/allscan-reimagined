# Issue #127 / PR #418: remaining live qualification

Keep the PR draft and issue open until all remaining checks pass. Do not reuse a prior-head approval or package as qualification of a different head. Previously qualified audio paths remain credited unless a change affects the qualified media/runtime configuration.

## Prerequisites and safeguards

- Verify the exact candidate release archive and SHA-256; use the normal supported installer on disposable QA nodes. Record the candidate commit, artifact checksum, installed helper versions/hashes and actual VM identity.
- Independently verify any changed SSH host keys using the authorized VM console before reconnecting. Never disable host-key verification.
- Keep interruption fixtures on the non-forwarding acceptance network. Do not expose them to production or unrestricted external access. Credential-dependent external tests require a separately authorized isolated test destination and approved restricted connectivity, not a network policy exception.
- Use an authenticated encrypted backup and a fresh destination-specific, root-owned mode-0600 runtime request. Enter passphrases interactively and fresh credentials locally using private files; never transmit them in chat, command arguments, logs or issue comments.
- Confirm prerequisite runtime staging and ownership. Do not proceed if a preview, identity, service state, or network check is inconsistent.

## One consolidated acceptance matrix

| Case | Required evidence |
| --- | --- |
| Standard DMR | Backup-driven setup with fresh authorized TGIF hotspot key, exact assigned node, authenticated readiness, ownership and protected backup |
| Unified Net credential-free mode | Primary node other than 1999, backup-driven first-mode provisioning, exact transport node 1999 and verified activation |
| Unified Net DMR | Fresh authorized hotspot key and Static TG API token; verify read-only device access and first-mode idle state with no default talkgroup, then explicitly select an authorized talkgroup. Adding an inactive mode preserves the existing active mode, unrelated configuration and transport hold/link state. |
| Beacon | Backup-driven fresh provisioning or adoption on an authorized enrolled destination; verify explicit vendor/restart authorization as applicable and readiness |
| Zello | Authorized external runtime and fresh credentials; ensure no simultaneous use of the same account; verify provisioning readiness and ownership |
| Standard/Unified Net interruption | Actual controlled interruption on the isolated disposable clone; confirm exact rollback or verified forward completion, no orphaned ownership and safe service state |
| Beacon interruption | Actual controlled interruption on the isolated disposable clone, same restoration/completion and service-state requirements |

The native administrator uses the documented encrypted preview/apply procedure and `recover-native-install` when appropriate. The operator must retain sanitized evidence of the actual interruption and subsequent reconciliation. A synthetic exception or ordinary process exit is not a substitute for the live interruption gate. No acceptance result is credited on the basis of fixture results alone.

## Final gate

Record all results and remaining limitations on PR #418. Obtain exact-head owner approval as required by the locked regression contract, verify the full release CI, then merge and close #127 only after all acceptance requirements are met. Resume integrated Beta 8.8 qualification in #419 / PR #420. No production deployment or release publication is implied.
