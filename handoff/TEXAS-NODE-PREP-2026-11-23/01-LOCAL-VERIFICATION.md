# Local verification record

Date: 2026-11-23 (America/Phoenix)

Scope: local worktree only. No push, merge, deployment, production command,
service restart, release, credential creation, remote-node mutation, or release
approval was performed.

## Verified locally

- Worktree branch and origin were aligned at
  `97134aad3b587fdd9168c9fd0eaf4c4a336f3a86`; the worktree was clean before
  this handoff folder was created.
- `git diff --check origin/main...HEAD` passed.
- All 12 ASR Plus security/compatibility self-test entrypoints passed:
  agent mode, ban result, command integrity, directory permissions, import
  layout, KY2 identity, KY2 watcher, post-command status, required-mode
  readiness, staging config, Texas config parity, and scoped token tests.
- Python compilation passed for the agent, control helper, remote endpoint,
  token helper, integrity module, and KY2 identity utility.
- PHP syntax passed for `ops/asrplus/api.php`.
- Security evidence, Texas agent, and central integrity JSON parsed cleanly.
- The complete staging `SHA256SUMS` manifest verified.
- A temporary composed KY2 service and
  `security-hardening.conf` passed `systemd-analyze verify`. No unit was loaded
  or started. The sandbox contract confirms no `ExecStart` override and keeps
  the existing timer, watcher, paths, topology, Asterisk, and radio routing.
- Texas signing parity passed: hub `texas`, node `674984`, required mode,
  key ID `texas-2026-01`, HMAC path
  `/etc/asrplus/command-keys/texas.key`, separate SSH key
  `/etc/asrplus/ssh/texas-to-kentucky`, and the central example match.
- Release/install compatibility checks passed for shell syntax, disposable VM
  fail-closed gate, bootstrap, updater, updater API, installer rollback,
  installer resource preflight, deployment source consistency, stock AllScan
  update, v1.06 migration, rollback, version `1.0.0-beta.8.6.1`, release-note
  presence, API version, and What's New version.

The local tools used were Node 22.23.2, pnpm 12.3.4, Python 3.14.4, and PHP
8.5.4. The CI workflow specifies Node 24 and pnpm 10, so CI parity is not
claimed from this machine.

## Verified state versus blocked state

| Area | Verified | Blocked or not claimed |
| --- | --- | --- |
| Texas configuration | Offline hub/node, required-mode, credential separation, and central/agent parity | Host, provider, source IP, dedicated account, network, capacity, radio, and operator agreements; Texas was not contacted |
| Signing parity | Source examples and local tests agree for Phoenix, KY2, and Texas; last read-only evidence records Kentucky/Phoenix/KY2 deployed source parity in optional mode | Texas has no installed key or endpoint; required-mode production activation is unapproved |
| KY2 sandbox | Reviewed drop-in, checksum, required directives, and offline systemd verification pass | Not installed or live-qualified on KY2; required-mode cutover remains blocked |
| Release gate #129 | Fail-closed gate self-test and related installer/updater local tests pass | Full disposable ASL3 guest orchestration/qualification not implemented; `releaseQualified: false`, `releaseTests: not-run` |
| UK hub | Planned architecture is recorded | Node number, identity, host, signing, sandbox, network, and production behavior are unvalidated |
| Issue #134 | Nothing in this folder changes it | Deliberately separate and excluded from this handoff |

## Install/package blocker

`pnpm install --frozen-lockfile` verified the lockfile policy and found the
lockfile current, but failed while fetching uncached registry tarballs because
DNS/network access to `registry.npmjs.org` was unavailable. An explicit
offline attempt also failed because the local pnpm store lacks
`@eslint/object-schema@3.0.5`. Consequently `build-release.sh` could not get
past dependency installation, and lint, JavaScript/browser tests, frontend
build, release archive construction, and archive checksum verification were
not rerun in this environment. No release archive is included or approved.

Exact online error: `ERR_PNPM_TARBALL_FETCH_TARBALL` with `Temporary failure in
name resolution`.

Exact offline error: `ERR_PNPM_NO_OFFLINE_TARBALL` for
`@eslint/object-schema@3.0.5`.

## Commands to rerun in a network-enabled clean environment

```sh
pnpm install --frozen-lockfile
./build-release.sh
cd release && sha256sum --check *.tar.gz.sha256
```

Passing those commands still does not close #129. The documented disposable
ASL3 guest release cycle must separately produce a real qualification report
before release approval can be considered.
