# Native ASL3: authorized external Zello runtime (#376)

ASR does not ship, fetch, license, or modify third-party Zello runtime source during browser setup. An administrator must obtain a runtime that is already compatible with the ASR interface and have permission to use and build it locally. GitHub's metadata for mattmelling/asl-zello-bridge reports no declared license as of November 30, 2026. Public visibility is not evidence of permission. A manifest is an administrator's attestation, not a license grant or proof of qualification. Do not download or adapt that source without the required authorization.

## Install prerequisites

1. Obtain the rights holder's applicable permission or another lawfully obtainable, compatible runtime. Keep permission evidence privately. Confirm that any existing modifications were authorized; ASR will not make or publish them for you.
2. Install Docker Engine and the Docker Compose v2 plugin using the host's supported installation procedure. Verify `sudo /usr/bin/docker --version`, `sudo /usr/bin/docker compose version`, and `sudo /usr/bin/docker info`.
3. Have the authorized runtime provider supply a reviewed build context (Dockerfile plus necessary Python source and dependency manifests) without accounts, keys, credentials, logs, or local configuration. Place approved files under `/usr/local/share/allscan-reimagined/runtime/zello`. All ancestors, directories and files must be root-owned, not group/other-writable, and not symbolic links; files must not be hard-linked. Use a dedicated directory, not an active checkout or service data directory. Do not copy over an existing working runtime.
4. Obtain or create a local `asr-zello-runtime.json` manifest **only after** the permission and compatibility checks above. For every approved build input, record its exact SHA-256 (e.g. `sha256sum Dockerfile asl_zello_bridge/*.py` from the runtime directory). Include every additional required allowed build input; never list credentials. Example schema (replace placeholders with actual values; this is not an authorization or a working manifest):

```json
{
  "schema": 1,
  "contract": "asr-zello-v1",
  "source": "provider/runtime",
  "version": "reviewed-version",
  "authorizedUse": true,
  "authorizedBuild": true,
  "permissionReference": "private-permission-record-id",
  "files": {
    "Dockerfile": "<64 lowercase hexadecimal characters>",
    "asl_zello_bridge/usrp.py": "<sha256>",
    "asl_zello_bridge/zello.py": "<sha256>",
    "asl_zello_bridge/stream.py": "<sha256>"
  }
}
```

The root-owned manifest binds the reviewed inputs, not just the claimed version. Source/version/permission reference are short identifiers, never credentials or URLs with authentication data. Supported inputs are Dockerfile, Python package modules under `asl_zello_bridge/`, and recognized Python packaging/dependency manifests. Anything else requires reviewing the contract first. Unlisted files are not staged. Symlinks, hard links, traversal paths, group/other-writable files, invalid Python, unrecognized inputs, and stale hashes are rejected.

5. In ASR Settings → Bridge Setup, choose Zello, enter account/channel/issuer and a TLS WebSocket endpoint, and click Check Setup. A successful preview identifies the external runtime path, source, version, USRP ports, and validated Docker dependencies. It does not authenticate to Zello or start any service. If any prerequisite fails, correct it and preview again; do not bypass the check.
6. Enter the Zello password and developer private key in the browser install form. Install only when the preview succeeds. The credentials go into protected mounted files, not the runtime source or Docker build context. Provisioning success does not imply live audio qualification.

## Runtime interface (provider responsibility)

The reviewed runtime must support the existing ASR JSON credential and mounted private-key contract, verified WebSocket TLS (certificate and hostname verification; never disable verification), loopback USRP endpoints, fractional gain mapping, relay/talker state, post-gain audio meter JSON, exact username Kick/Ban/unban, stream clear (#351), and service recovery. It must honor the read-only global moderation mount; do not require writes there. It must publish `/run/zello/status.json` with `state: "online"`, `channelReady: true` and a fresh Unix `epoch` only after authentication and actual channel readiness. Publish fresh health while connected, and clear readiness promptly on disconnect. The container health check and provisioning verification reject stale/future or non-ready status. The ASR installer checks input integrity, syntax and required interface markers; these static checks do not establish that a runtime implements the behavior correctly.

The existing ASR patch helper remains available for regression testing and independently authorized development only. Browser installation never applies it to an external runtime. The runtime provider must deliver the already-compatible implementation, including any required changes, under appropriate permissions.

## Upgrade and rollback

ASR reapply does not copy or replace the external runtime. Existing runtime files, running bridges, manual overrides and credentials are not migrated by this feature during reapply. Explicit setup uses a fresh preview bound to the manifest, builds a clean manifest-only context, and applies ASR-owned service/configuration files transactionally. A failed prerequisite stops before provisioning changes; an installation failure attempts rollback of managed files and service/image state. Keep independent administrator backups before an explicit reinstallation.

## Qualification

Synthetic fixtures exercise discovery, dependency errors, stale or unsafe inputs, authorization checks, staged-file isolation, failure before mutation and simulated installation/rollback. They do not connect to Zello. A separately authorized real runtime must be supplied before clean ASL3 VM/browser setup, verified TLS/channel health, two-way audio, moderation, talker/relay identity and recovery can be qualified. Never use the permanent beta test node as a disposable target. Issue #372 clean browser verification and #319 live QA remain separate gates.


## Option 2: unmodified external image (development path)

The upstream README documents building and running the unchanged bridge with Docker and configuring it through environment variables, including the WebSocket endpoint. That supports a limited local-use rationale; it does not establish permission to modify or redistribute the source. The existing compatible-manifest path above still requires appropriate authorization. No new permission attestation is to be fabricated.

An independent ASR control-plane adapter is being developed against the public [Zello Channel API specification](https://github.com/zelloptt/zello-channel-api/blob/main/API.md). The first component, `scripts/asr-zello-channel-adapter.py`, consumes documented logon responses, channel status events, stream start/stop events and binary stream IDs. It tracks actual incoming sender identity, gates incoming audio on exact username moderation, generates a stream-stop event on revocation, and refuses unknown-stream audio. It does not import or modify the upstream implementation. Run its synthetic tests with `python3 scripts/asr-zello-channel-adapter-self-test.py`.

This is a control-plane core only, not an installed runtime or a complete proxy. Next: verified TLS transport with an explicitly trusted local endpoint if proxying, actual integration with the unchanged externally built image, timer-driven moderation and liveness, channel-offline/EOT cleanup, fractional audio gain and PCM metering, ASR status and existing moderation storage integration. The transport must terminate/reset the downstream session on upstream disconnect or channel loss, and deliver revocation events before forwarding further audio. Buffered audio clearing must be measured; a stream-stop event alone does not prove immediate muting. No fake channel readiness or unsupported functionality is acceptable. The external-image profile must not be enabled for production until these capabilities are verified on a disposable ASL3 VM.

### Experimental transport checkpoint

The independent `asr-zello-channel-proxy.py` now provides a single-channel WebSocket relay, a certificate/hostname-verified TLS client context for the documented Zello Free endpoint, redirect rejection, a timer-driven reader of the existing ASR global/exact-ban and one-minute Kick policy files, serialized stream-stop/audio forwarding, and private diagnostic snapshots. The snapshot reports forwarded stream identity, not proof of decoded/forwarded RF audio. It is intentionally separate from the live dashboard.

The upstream bridge's own WebSocket connector disables certificate verification in the inspected version. Direct upstream use therefore cannot satisfy ASR's verified-TLS requirement. The experimental relay makes the remote Zello connection using verified TLS and does not alter the upstream code. Its local WebSocket listener is plaintext loopback and must exist only in an isolated, non-host network namespace shared with the external runtime; do not expose the listener or use it on a production host. The namespace/egress design and downstream trust boundary must be proven before enabling this profile. The standalone relay depends on aiohttp, which must be installed inside its isolated test environment, not the production host. This checkpoint does not enable or package the experimental service.

Tests cover genuine TLS handshakes with a generated local fixture certificate, rejection of an untrusted certificate and wrong hostname, rejection of alternate endpoints, policy expiration and exact names, immediate timer-driven revocation without another audio packet, fail-closed malformed policy, suppression until a new stream, channel loss, and private diagnostic permissions. The existing Zello client-management test now invokes both new synthetic suites; no protected release gate files were changed.

Remaining: actual aiohttp integration in an isolated test environment; private runtime network topology and credentials; real audio/EOT and decoder-buffer behavior, fractional gains, PCM meters, official dashboard feeds, browser installer wiring, recovery and clean ASL3 VM qualification. Zello Work remains unsupported by this experimental profile. Synthetic test success does not qualify the unchanged runtime for production.

### Actual WebSocket transport lab

Run `scripts/asr-zello-channel-transport-lab.sh` on the development machine. This builds a Debian-only test image with aiohttp and OpenSSL; the test container is disposable, resource-limited, has no published ports, and uses `--network none` with a loopback-only mapping of zello.io to a synthetic TLS fixture. The test refuses to run if any non-loopback interface is present. No real account, external runtime image, or Zello service is involved. Package installation is limited to the lab image.

On 2026-11-30, actual aiohttp 3.11.16 WebSocket tests passed: login/channel events, TLS trust, ping/pong, bidirectional binary frame forwarding and outgoing start/stop, concurrent-session refusal, timer-driven Kick without additional incoming audio, suppression after Kick, disconnect and fresh reconnect, stale stream rejection, abrupt upstream transport loss, wrong-host and untrusted-certificate rejection, and redirect refusal. These tests exercise actual socket/WS/TLS code, but synthetic binary payloads are not Opus or ASL audio. No claim of live radio audio or external decoder buffer clearing is made. The production namespace/USRP topology, actual unmodified runtime, PCM telemetry, browser installer, and live acceptance remain separate qualification gates.
