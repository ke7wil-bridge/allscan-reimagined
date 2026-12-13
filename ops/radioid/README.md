# RadioID download-only integration (#451)

RadioID approved daily DMR and NXDN downloads for the Netoholics ASR
Talker Identity Resolver. That approval and its token are specific to
Netoholics, not to all ASR installations. Other operators must obtain
their own applicable approval and credential. Individual API requests and
directory redistribution are not authorized by the Netoholics grant.
P25 remains independent.

This is opt-in operator tooling, shipped under payload/ops/radioid in the
release archive. The ordinary installer does not install or enable its units.
No credentials or directory data are packaged. Before activation, verify the provider's data-access guide, allowed
use/display terms, actual CSV headers and valid record counts using the
authorized download credential. The current minimum counts (DMR 1000, NXDN
100) and maximum 50% shrink from a previous snapshot are conservative local
guardrails, not provider requirements. Verify them against real data.

Install the script root-owned under /usr/local/lib/asr/ and the two units
under /etc/systemd/system/ after review and explicit host authorization.
Provision /etc/asr/radioid.token via a private root-only channel (0600,
root:root); never place it in an issue, email, command argument or log.
Create /etc/asr/radioid.conf as root-owned mode 0600, with
ASR_RADIOID_CONTACT set to an operator-approved contact email address.
The service refuses to download without a valid contact. The app name
and contact are sent in the User-Agent header, as requested by RadioID's
published API information page. Never put the token in this config file.
For Netoholics, provision only on the authorized MasterHub; do not copy
the credential or snapshots to other nodes without provider permission.
Only then run a supervised initial service invocation, confirm both
directories and resolution, and enable the daily timer if accepted.
The script uses only fixed HTTPS download URLs and X-API-Token, rejects
redirects, strips unrelated columns, and retains the previous valid local
snapshot on a rejected response. Unchanged normalized files are not
replaced. It does not attempt conditional requests until provider semantics
are verified. Each protocol is published independently and atomically.

The collector prefers the refreshed mode-specific files when present and
otherwise retains the existing local path. No changes are made to the
bridge-managed directories. Confirm collector read access before deployment;
the dedicated files are root-owned and private. Missing or ambiguous IDs
remain numeric; do not expose the full directory on the website.

Rollback: disable the timer, preserve the private snapshots for evidence,
remove the dedicated files from the active path, and restore the prior
collector if necessary. Do not enable on a production node before
qualification and owner approval.

For layered ASR, the host DMR activity publisher runs as root and can read
the host snapshots; the container status collector does not automatically
see them. The optional compose.radioid.yml override exposes only the
normalized directory read-only (never the token). Include it with the
existing deployment's exact Compose files/options during an explicitly
approved maintenance window; do not recreate an existing container merely
to test it. Verify the correct service name, mounted directory, effective
collector UID/readability and snapshot replacement visibility first. Native
ASR does not require the override. A container-specific installed test is
still required before deployment.
