# Reviewed ASRPlus native API transitions (#131 / Netoholics #120)

ASRPlus has an isolated PHP projection for each installed dashboard variant.
The runtime SHA-256 guard is unchanged. Before an ASR update, reapply or
modern rollback, the installer checks the target native API against the
current isolated guard. A version change requires **both** exact old and new
projections, independently reviewed and retained in a local root-owned registry.

Registry layout (not automatically created or populated by ASR):

```
/etc/asrplus-native-projections/
  netoholics/
    manifest.json
    projection-<native SHA-256>.php
  personal/
    manifest.json
    projection-<native SHA-256>.php
```

Use the matching ASRPlus repository's reviewed projection generator. The
manifest schema is `{"schema":1,"projections":{"<native hash>":"<isolated hash>"}}`.
Install only reviewed artifacts, root:root, directories 0700 and files 0600.
Retain every approved rollback pair. Never derive approval from an unknown
installed digest or remove the runtime guard.

The existing install/rollback lock serializes reconciliation. After the
native web tree is swapped, the helper validates the stored projection and
guard, PHP-lints all replacement candidates, and atomically replaces each
isolated file, preserving mode and ownership. In-process errors restore
unchanged replacements; after interruption the actual native digest selects
the reviewed old/new artifact again. The updater checks that the live pair
matches before claiming success. A newer rollback manager uses its stable
helper against older release targets; legacy schema-1 rollback is blocked
when an optional isolated API is present. Two separately replaced files
cannot be a single atomic cross-filesystem operation; mismatched requests
continue to fail closed until reconciliation completes.

A missing registry entry, altered projection, untrusted metadata, or
unsupported native hash blocks the operation rather than weakening auth.
No directory download, remote execution, auto-review or security bypass
is involved. Installed update/rollback/reboot and signed-in route
qualification on both dashboard variants are mandatory before production
enablement. Older installers without this feature are not retroactively
protected.

Once a variant has an enrolled review registry, a matching native guard alone
is insufficient: preflight also compares the installed projection bytes with
the reviewed artifact even when the native API digest is unchanged. Legacy
matching projections without an enrolled registry retain compatibility;
that legacy case is not evidence of independent projection review.
