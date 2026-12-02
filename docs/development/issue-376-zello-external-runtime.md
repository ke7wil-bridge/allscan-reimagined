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

### Unmodified external runtime and real codec/PCM checkpoint

An unmodified upstream checkout at `6d808ecbea149e204fa3eef710d1ae88b82a09dd` was locally built using its documented Docker instructions on 2026-11-30, outside the ASR worktree. The checkout was clean before and after the build. Local image ID: `sha256:328136df14522636635facbaa5a174d006879604728c5dd9340d60e4ac78a177`. No third-party code or image is added to ASR, uploaded or redistributed. The locally built image is a lab artifact, not a pinned reproducible release: upstream build dependencies are mutable. This local test follows the upstream installation instructions; it is not a legal opinion or a general grant of rights.

The new ASR-owned `asr-zello-usrp-adapter.py` relays strict 8 kHz mono PCM16 USRP voice/EOT packets between explicitly connected UDP peers, applies independent fractional dB gains with signed-16-bit saturation, accumulates actual post-gain peak/sample-weighted RMS, and unkeys on readiness loss or missing PCM. The experimental watchdog is 350 ms and must be qualified against real ASL timing. The existing client-management suite now includes its UDP regression test. No upstream changes are needed; the external runtime uses its documented zero-dB gain configuration.

Run `scripts/asr-zello-external-runtime-lab.sh <locally-built-external-image>` to test the exact local image without fetching/building any third-party content. The launcher runs a disposable network-none container with read-only script mounts, no external network access, no real credentials, generated TLS/key fixtures, independent libopus encoding/decoding, and synthetic PCM. Startup/authentication, decoded Opus to USRP (45 frames with EOT), USRP to decoded Opus (60 frames with EOT), and Kick during continuous incoming audio (138 ms to EOT in one run, no re-key from that stream) passed. UDP tests verify fractional gain, clipping, RMS, malformed packet rejection, peer filtering and explicit/watchdog EOT. The test uses the external image's installed Python/aiohttp environment for the fixture; this is not the intended production packaging.

Remaining: separate least-privilege production network/egress boundaries, actual ASL3 chan_usrp endpoint and source-port compatibility, overlap and backlog stress, recovery with the actual external process, durable dashboard status/talker/PCM/relay feeds, authenticated browser setup and rollback, and live test channel/audio. An independent runtime lab is not a live Zello or clean ASL3 VM pass. Do not enable experimental services in production.

### Staged dashboard checkpoint

The independent dashboard composer emits existing ASR status, Zello talker/history, relay and PCM meter JSON contracts into a private scratch directory only. Protocol evidence includes a unique connection session, stream generation, stream ID and high-resolution freshness. Stream ambiguity is sticky until announced streams end; a keyed stream/session transition suppresses attribution until an observed unkey. Active incoming identity requires a single fresh admitted Zello stream and actual forwarded PCM. Outbound relay never becomes a Zello talker. Stale evidence clears active state and meters; completed activity is retained in memory for the staged session.

The unmodified external runtime lab exercises staged feeds with actual decoded PCM, incoming identity, outbound relay, retained history and idle after Kick. Synthetic regressions cover stale snapshots, overlap or switching without EOT, reconnect while keyed and relay-only activity. These are not proof of exact attribution under arbitrary decoder backlog, rapid stream changes or process crashes. Persisted history, live file publication, browser and VM validation remain open. Nothing is enabled or installed in production.

The standalone PHP connection-count test passes. The optional standalone audio-meter PHP suite stops at an existing URF integration assertion; both that test and the API are unchanged from HEAD. Its Zello assertion passes before that stop. No unrelated URF changes were made.

### Durable staged history checkpoint

Completed correlated TX events are now checkpointed in a private, mode-0600, bounded JSON file, using an atomic replacement and file/directory fsync. Startup validates ownership, file type, link count, size, schema and fields, drops events outside the 24-hour retention window, rebuilds recent talkers from completed events, and clears active talker, relay, health and meter snapshots. It never restores live PTT or invents a completed transmission for an interrupted stream. An interrupted, uncommitted transmission may therefore be lost. Malformed or unsafe history is not read as trusted evidence. This is still a single-writer staged publisher; service ownership and live publication remain separate deployment gates.

The isolated unchanged-runtime lab passed actual duplex codec/PCM, Kick EOT (100 ms in this run) and completed-history recovery when the dashboard composer was reopened. Unit coverage passed for a restart while keyed, stale/future records, corrupt JSON and symlink rejection. No live node files were changed.

### Network namespace boundary checkpoint

An independent filesystem Unix socket transport now connects a network-none external-runtime namespace to a trusted ASR-side namespace. The runtime-side TCP listener accepts only loopback connections and forwards to a fixed Unix socket; the trusted-side listener forwards to a fixed loopback proxy port. Strict USRP voice/EOT frames cross a pair of connected Unix datagram sockets, with no network addressing supplied by the external runtime. The socket paths must be owned by their respective services and mounted read-only into the peer; no Docker socket, host network, policy directory or dashboard output is required inside the external-runtime namespace.

The two-container lab (`scripts/asr-zello-namespace-transport-lab.sh`) uses the previously built ASR transport lab image, not the external runtime image. Both containers have distinct network namespaces with loopback only, no capabilities, non-root UID, read-only root filesystem, resource limits and read-only peer socket mounts. Cross-namespace TCP, bidirectional USRP/EOT, malformed packet rejection, and peer mount write refusal pass. This proves the boundary primitive, not the complete production service. Next: exercise the unchanged external runtime and verified TLS proxy across this boundary, qualify ASL host UDP, supervision/restart and socket lifecycle, restrict egress of the trusted service, and wire safe dashboard publication and installer transactions. No live network or production service was used.

### Actual runtime across isolated namespaces

The split lab now uses two distinct non-root, capability-free, read-only, network-none containers: the unchanged local external runtime image and an independently built Debian ASR fixture image (the transport lab image plus libopus0). The external image only receives synthetic credentials and its own private key, and has no access to the host network, policy, dashboard, or Docker socket. The trusted fixture runs the verified TLS proxy, USRP gain adapter and dashboard composer; the external process reaches it only via the fixed TCP and USRP Unix socket tunnels.

Reproduction: build the trusted fixture image from `asr376-relay-lab:local` with `apt-get update && apt-get install -y --no-install-recommends libopus0` and tag it `asr376-trusted-lab:local`. Run `scripts/asr-zello-isolated-runtime-lab.sh <existing-local-external-image>`. No external runtime pull or build is performed by this launcher.

Actual unchanged-runtime login, 45 inbound decoded frames/EOT, 60 outbound decoded frames/EOT, Kick (191 ms in the latest split test), staged history/relay/meter output, forced process kill during incoming TX, watchdog EOT, fresh authentication after process restart and subsequent decoded audio passed. The fixture supervisor uses a test marker to kill and relaunch the runtime; it is not production automatic supervision. Both sides use synthetic loopback endpoints; trusted-service real network egress, full container restart/socket lifecycle, ASL3 host endpoints, secure live dashboard publication and installer/rollback remain unqualified.

### Automatic external-process recovery

The independent supervisor now observes actual child exit (including unexpected SIGKILL) and relaunches the validated external executable without a manual restart request. During backoff it discards queued media instead of forwarding it. Restart delay starts at 400 ms and doubles to a 10-second maximum; five failures within 60 seconds stop the supervisor, avoiding an endless crash loop. Explicit stop terminates the child without relaunching it. The test marker in the split fixture now injects a crash only; restart is controlled by the same supervisor used in the new unit test.

The isolated unchanged-runtime test passed incoming/outgoing codec and PCM, Kick EOT (166 ms in this run), active-TX crash watchdog EOT, automatic child relaunch, fresh authenticated session and recovered audio. Actual subprocess tests also passed repeated-crash and launch-failure limits, and explicit stop without restart. No real credentials, live Zello or production nodes were involved. This supervisor is a candidate component, not an installed production service; whole-container replacement, a hung-but-running child, trusted-service supervision, manual hold integration, live dashboard publication and browser installation remain to be qualified.

### Secure dashboard publication and API checkpoint

The composer can now atomically publish a single schema-1 snapshot with status, talkers, relay and PCM into a separate service-owned setgid directory (group read/traverse only, no group write or other access). The snapshot is mode 0640; private persisted history remains mode 0600 and is not published. No raw credentials, policy, or PCM frames are included. Only the trusted ASR publisher receives access to the publication directory. The eventual installer must provision a protected parent directory, the trusted publisher UID and the PHP reader group; the external runtime must not receive a mount of this directory.

Both API copies recognize the explicit `zelloRuntimeProfile: external-isolated-v1` configuration for the Zello card. They read the fixed `/opt/allscan-reimagined-bridges/zello/dashboard/external-dashboard.json` path through the existing ownership-checked runtime reader. A missing, invalid, future or at least one-second-old snapshot is unavailable; legacy web-root talker, relay, meter and client data are never substituted in that profile. The ordinary legacy profile remains unchanged. The bridge status, fast relay and clients endpoints use the external feed; recent talkers are never counted as connected users. The browser installer does not yet select or provision this profile.

Both PHP API copies pass fixture tests for fresh TX, relay, PCM, zero Zello connected counts, missing/stale/future snapshot rejection and no legacy fallback. Publication permissions and restart invalidation pass in unit tests and the actual unchanged-runtime split lab. The lab repeated duplex codec/PCM, Kick EOT (215 ms), crash watchdog EOT, automatic recovery and retained history. Remaining: actual installed PHP reader permissions and service lifecycle, host ASL3, trusted egress, browser install/rollback and live acceptance. No production node or web directory was modified.

### Whole-container replacement checkpoint

The new paired lifecycle core allocates a unique private socket generation, reaps both old participants before replacement, bounds recovery attempts, and stops without restarting on an explicit stop. Real subprocess tests cover peer exit, fresh generation, partial launch cleanup, crash limits and explicit stop. The core is intentionally not yet connected to Docker/systemd; a production launcher must explicitly stop and verify container removal rather than assume that terminating the Docker CLI removes its container.

The split actual-runtime lab now supports a two-run replacement test with a private persistent history directory mounted into the trusted container only. The first run kills the entire uniquely named disposable external container during incoming TX; the trusted survivor must emit EOT and publish unavailable health. Both containers are removed, and a second invocation creates fresh socket paths and containers and verifies completed history restoration, fresh authentication, duplex audio, Kick, and automatic child restart. Reproduction:

    state=$(mktemp -d /tmp/asr376-history.XXXXXXXX)
    scripts/asr-zello-isolated-runtime-lab.sh <existing-local-image> --replacement-test "$state"
    scripts/asr-zello-isolated-runtime-lab.sh <existing-local-image> --replacement-test "$state"

Both runs passed with exit code 0. The independent PCM adapter also now handles vanished datagram peers without claiming a failed send as audio or preventing the other direction's watchdog EOT. These tests prove container replacement under the lab harness, not production automatic container orchestration. Browser install/rollback, host ASL3 endpoints, installed service credentials/reader permissions, egress enforcement and live acceptance remain pending. No production changes.

### Docker orchestration checkpoint

The independent Docker pair launcher uses local immutable image IDs, unique generation labels and container IDs, explicit container wait/remove operations, and verified removal before replacing either participant. It refuses root container identities, uses read-only root filesystems and peer mounts, drops capabilities, and never pulls images. Both participants are removed on manual stop or partial startup failure; private socket directories are removed only after container removal is verified. When the runtime disappears, the trusted leg receives a bounded EOT grace period before removal. Repeated short-lived generation failures are bounded.

Real Docker fixture tests passed SIGKILL of either peer, automatic whole-pair replacement, removal of old IDs/socket directories, non-root network-none configuration, manual stop and partial-start rollback. The actual unchanged-runtime lab also passed full container loss during incoming TX, EOT and dashboard invalidation, automatic fresh generation creation (without a manual second launch), restored completed history, fresh login, bidirectional PCM/Opus, Kick and independent child recovery. Both tests exited 0. Reproduce using the previously created local lab images:

    python3 scripts/asr-zello-docker-pair-lab.py
    python3 scripts/asr-zello-docker-pair-runtime-lab.py <existing-local-external-image>

This is a Docker lifecycle candidate, not a systemd-installed service. Both peers still use network-none and the test-only synthetic Zello endpoint. Systemd lifecycle/daemon restart reconciliation, real trusted-side egress and ASL host media wiring, secure provisioned credentials, browser integration, clean ASL3 and live qualification remain open. No production services were touched.

### Manager restart reconciliation

The Docker lifecycle manager now takes an exclusive process lock and durably records each generation's random label and private socket directory before creating either container. On restart it validates the journal, enumerates only containers bearing that recorded generation label, verifies their roles, removes the old pair, and allocates a fresh generation. A journal is cleared only after container absence and socket directory cleanup have been verified. Corrupt, linked or unsafe journal/lock state fails closed instead of guessing which containers belong to the service.

A real Docker lab killed the manager process with SIGKILL while both containers were running, verified that they remained running, restarted the manager, and verified removal of both old container IDs and socket directory before the replacement pair became ready. A competing manager was rejected, malformed and symlinked journals were refused, and SIGTERM stopped the replacement pair with no residual containers. Local bridge/installer/API/PCM/retired-reflector regressions passed. Reproduction: `python3 scripts/asr-zello-docker-reconcile-lab.py`.

This qualifies manager-process restart in the disposable fixture, not a Docker daemon reboot, power failure during Docker create, or installed systemd service. A Docker request that was in flight when the manager died has not been fault-injected. Production entrypoints, host ASL endpoint, restricted egress, systemd installation, browser rollback and live qualification remain pending.

### Actual service peer entrypoints

The ASR-owned service peer now separates the runtime-only credentials mount from the trusted settings, policy, history and dashboard mounts. It validates configuration ownership and permissions, requires a non-root identity and loopback-only external runtime namespace, and launches the unchanged external executable with a restricted environment and zero upstream gain. The trusted peer uses configured complementary loopback USRP ports, independent gains, authenticated freshness gating and dashboard publication. Its WebSocket proxy now supports a private filesystem Unix listener; the trusted peer does not open a plaintext TCP WebSocket listener. SIGTERM triggers unkey/cleanup and clears published readiness.

The new synthetic TLS service-peer lab runs these actual entrypoints in two network-none containers with separate mounts and a locally supplied unchanged runtime image. Verified authentication, real bidirectional Opus/PCM and EOT, absence of trusted TCP port 18765, published completed talker history and SIGTERM dashboard invalidation all passed (exit 0). Reproduction: `scripts/asr-zello-service-peer-lab.sh <existing-local-external-image>`.

This is not yet a systemd-installed service or a real Asterisk endpoint test: trusted egress/host media namespace selection, root-owned service provisioning, browser installation, rollback, and clean ASL3/live qualification remain pending. The service currently supports only the documented Zello Free endpoint. No production files or services were changed.

### Host media and systemd candidate

Added a fixed-mount root manager and candidate systemd unit (not installed or enabled). The manager validates immutable and distinct image IDs, non-root service identity, root-owned code/config/credential paths, private history and generation directories, and the group-read dashboard directory. Only the ASR-owned trusted container may use host networking; the external runtime always uses network-none, and the trusted proxy uses only a private Unix socket for runtime control. The pair manager now allows graceful trusted-peer termination before forced removal, so orderly shutdown can clear PTT and dashboard readiness.

The host media fixture used ephemeral loopback UDP ports on the development host and a disposable trusted container. Actual USRP PCM/EOT round trips passed, while the external container could not reach host loopback. Fixed-mount/configuration tests, manager SIGKILL reconciliation and local installer/API/PCM/URF absence regressions passed. The candidate systemd unit passed systemd-analyze verify; unrelated host XFS unit deprecation warnings were emitted. Reproduction: `python3 scripts/asr-zello-host-media-lab.py` and `python3 scripts/asr-zello-service-manager-self-test.py`.

No systemd unit, host firewall, Asterisk configuration or production node was changed. This is host UDP transport qualification, not actual chan_usrp/ASL3 audio. Host networking for the trusted ASR-owned container is a deliberate candidate design; OS-level egress restriction and dedicated UID provisioning are still required before enabling it. Noninteractive sudo on the development host is unavailable, so installed-systemd testing belongs in the disposable ASL3 VM. Browser installation, rollback, reboot and live qualification remain pending.

### Dedicated UID outbound fence

The trusted-host-network candidate now requires a dedicated non-login user/group, rejects rootless or UID-remapped Docker, and installs its own nftables output table while holding the pair manager lock. It first closes TLS egress, resolves the fixed Zello Free hostname as the manager, validates public IPv4 addresses, pins those addresses into the trusted container's hosts file, and atomically permits only TCP 443 to those addresses plus the exact complementary loopback USRP UDP port pair. All other traffic from the dedicated socket UID (including DNS and IPv6) is rejected. The TLS proxy still independently verifies the hostname and certificate. Other UIDs are not matched. The table remains installed on stop/failure; installer removal must be explicitly scoped to the verified ownership marker. A pre-existing unowned table is refused. Endpoint addresses are refreshed on manager restart; address changes during a running manager may require restart.

Actual nftables packet tests passed inside a disposable network-none container with namespace-local NET_ADMIN: closed startup, allowed destination/port, denial of other TCP destinations and ports, exact USRP source/destination, denied DNS and IPv6, unaffected other UID, atomic replacement, and refusal to overwrite an unowned table. No host firewall was modified. Reproduce with a local Debian fixture image containing nftables and iproute2 (the trusted lab image plus those packages) using:

    docker run --rm --network none --cap-drop ALL --cap-add NET_ADMIN --cap-add SETUID --cap-add SETGID --cap-add NET_BIND_SERVICE --security-opt no-new-privileges --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m -v "$PWD/scripts:/lab:ro" --entrypoint /usr/bin/python3 asr376-egress-lab:local /lab/asr-zello-egress-lab.py

Local regression tests passed. Installed host firewall coexistence, account provisioning, manager integration with the real Docker daemon and resolver, browser installer/rollback including firewall ownership, actual ASL3 audio and live Zello remain to be qualified. This is a candidate and not enabled on any node.

### Browser preview and release staging checkpoint

A new root-owned mode-0600 declaration at `/etc/allscan-reimagined/zello-local-runtime.json` selects the independently supplied, locally built external-image profile. Required fields: schema 1, contract `external-isolated-v1`, source, version, permissionReference, localUnmodifiedBuild=true, localUseOnly=true, runtimeImage and trustedImage (distinct immutable sha256 image IDs). The declaration is an administrator assertion, not a legal or independent source audit. Preview verifies the image IDs are present locally, validates the ASL plan, binds the declaration checksum and image IDs into its digest, and refuses legacy migration pending a separate rollback-qualified path. No third-party runtime is downloaded, modified, or distributed.

All five browser controllers recognize the profile and display its source/version, with an explicit activation-disabled notice. The helper rejects direct apply for this profile until the provisioning transaction is qualified; an invalid declaration cannot trigger fallback. A pure file renderer produces the new config marker, protected credentials, trusted settings, manager config and unit, with explicit intended ownership. It has no writes or service actions. The release and reapply scripts stage only ASR-authored components and the inactive unit template, without installing/enabling the service, provisioning an account or changing the firewall.

Synthetic manifest, preview digest, fresh-only guard, credential separation and rendered ownership tests pass, as do the installed helper layout and existing rollback regression, PHP syntax checks and local bridge/PCM/retired-reflector checks. Next: actual directory/account provisioning, transactional apply and verified rollback of service/firewall and Asterisk changes, clean ASL3 VM and live acceptance. The browser installation button is intentionally disabled for the new profile until those gates are complete. No production changes.

### Fresh-install transaction checkpoint

Added the independent fresh-only transaction core with explicit service directory/file modes and ownership verification, preflight refusal of pre-existing managed paths, integration file snapshots, ordered service settings and ASL configuration writes, verified startup callback and installation record. On a caught failure, it stops the service through the lifecycle adapter before restoring ASL files and removing the files and directories allocated by the transaction. Firewall restoration and radio reload are separate lifecycle callbacks. A failed stop must fail visibly rather than remove files still in use.

Temporary filesystem fault injection passes at all nine file-write points, preflight/start/verification failures, success and refusal to overwrite existing installation. Service lifecycle calls are simulated in this test; the host adapter, dedicated account provisioning, persistent crash-recovery journal, actual service/firewall rollback, and VM installation remain pending. Browser activation is still gated.

CI #327 was blocked by the existing design-lock gate because the previous checkpoint modified the protected build-release.sh to package ASR-owned files. No locked criterion or approval mechanism was modified. The repository owner must approve the exact final PR head before rerunning the gate. Do not bypass the gate or manufacture approval.

### Host lifecycle and scoped firewall rollback

Added the candidate host lifecycle adapter for the fresh-only transaction. It rejects prior legacy/isolated services, containers or firewall state before mutation, reloads systemd and Asterisk, requires a fresh channel-ready snapshot and registered private ASL node before enabling the service, and verifies stopped/disabled state and container absence before allowing rollback. The manager provides journal-scoped cleanup after a stopped service. Firewall removal requires the ownership marker and the expected dedicated UID in every rule; the host adapter refuses removal while isolated containers remain.

Host command-contract tests pass with an injected runner, including stale authentication rejection, missing ASL node, failed stop and failed container cleanup. The actual nftables lab verifies wrong-UID removal refusal, removal of the correct table and preservation of an unrelated table. All local regressions pass. The host adapter is not yet called by browser apply; it assumes an already-provisioned dedicated account. Persistent installer recovery journal, account allocation, actual systemd/ASL3 transaction qualification and live testing remain pending. No development-host or production firewall/service changes were made.

### Durable installer interruption recovery

The fresh-only installer now writes a private mode-0600 write-ahead journal at /etc/allscan-reimagined/zello-install-pending.json. It records original integration bytes and metadata, intended output digests (not new credential bytes), service identity, allocated paths and service-start phase. It fsyncs the journal and directory before each recorded mutation. A pending journal blocks subsequent Zello setup attempts even if the local-image declaration disappears. Recovery checks the written file digests against original and intended content before stopping services or reverting files; unexpected edits or a failed service stop preserve the journal instead of overwriting or removing active state. The root-only recovery entry point acquires the existing bridge setup lock and requires the matching dedicated account:

    /usr/bin/python3 /usr/local/libexec/allscan-reimagined/asr-bridge-setup-zello-isolated.py --recover

This command is not invoked automatically on reboot or from the browser. Real subprocess SIGKILL tests passed during integration-file writes and service-start callback, including retry refusal, administrator edit protection, failed-stop preservation and successful recovery. The service callbacks remain simulated; no power-loss, partially written temporary-file cleanup, actual installed systemd, or host account provisioning qualification is claimed. Local regression and installer tests passed. Browser activation remains gated and the design-lock approval is still required for the final PR head.

### Dedicated account provisioning and root qualification entrypoint

The installer now creates or validates a dedicated locked non-login system user/group, with no home creation, supplementary groups or shared UID/primary GID. An existing unsafe identity or orphan group is refused rather than silently modified. The locked identity is deliberately retained after a failed install or recovery, to avoid reassignment of an identity that may own residual files or firewall rules.

The root-only qualification entrypoint connects preview digest verification, staged unit validation, credential validation, fresh-only preflight, account provisioning, file rendering and the journaled host lifecycle transaction. It accepts bounded JSON on stdin containing settings, secrets and planDigest; no credentials are passed on the command line. It uses the existing bridge setup lock. The entrypoint is intended only for disposable ASL3 qualification, not production deployment. The browser apply gate remains closed pending actual installed-host verification.

Actual account creation, idempotent repeat and refusal of a login shell or supplementary group passed in a disposable Debian network-none container; no host account was changed. Existing local regressions passed. Actual systemd/ASL3 install and rollback, browser activation, reboot and live acceptance remain pending. Final design-lock approval is still required.

### First actual ASL3 VM qualification

Cloned the powered-off ASL3 QA template to asr376-qualification on a separate libvirt network with no forwarding/default route. The permanent test node 641893 and template remain unchanged. Offline Debian 12 dependencies were installed; ASL3 3.18.2, Asterisk 22.10.1, Docker 20.10.24 and nftables 1.0.6 were confirmed. Only ASR-owned helper files, a minimal ASR configuration fixture, and the existing locally built test images were staged; this is not yet a full ASR browser installation. The isolated preview now requires Docker Engine, not the unused Compose v2 plugin. Actual preview on ASL3 allocated private node 1001 and complementary UDP ports 63620/63621.

The first real systemd install with synthetic credentials and no Internet access correctly failed to authenticate, but automatic rollback was blocked by Debian 12 nftables JSON omitting the table ownership comment. The journal preserved recovery state; original configuration bytes and metadata had already been restored. Added strict fallback checking the immediate table-level ownership comment in text output only when JSON omits it, with regression tests refusing unrelated/rule-level comments. After staging that fix, the actual root recovery command succeeded: original file hashes restored, Asterisk active, Zello unit/state and pending journal absent, and the owned firewall table removed without removing Docker tables. All local regressions pass. The automatic rollback retry was not executed because the remote action was blocked by a tool safety check. Successful authenticated fixture installation, automatic rollback retest, full browser and reboot qualification, and live acceptance remain pending. Evidence retained on development host in /home/josh/vms/asr-qa/issue376-evidence. No production changes.

### Settings lifecycle protection and actual web reader

The isolated profile has a separate service, state directory, credential store and UID-scoped firewall table that the generic bridge-card deletion workflow cannot yet retire. All five compatibility controllers now refuse generic removal and runtime identity/gain/source/port changes for this profile, including a recheck of current config under the Settings write lock. Ordinary display-name changes and reordering remain possible. The panel explains the limitation, hides its removal control and makes node/gains read-only. The dedicated teardown/reconfiguration path must be implemented and qualified before these restrictions can be lifted. This is a candidate-specific guard, not a change to existing bridge design locks or legacy Zello operations.

Settings tests cover normal form saves, changed runtime identity, gains, source, ports, duplicate or missing cards, and the removal guard. All five PHP controllers and local regressions pass.

On the existing disposable ASL3 VM, the actual service UID produced a dashboard snapshot with mode 0640 and the www-data group through the ASR Stage implementation. The actual PHP secure reader ran as www-data and read the snapshot while being unable to modify it or read the private credential/history paths. PASS; evidence: /home/josh/vms/asr-qa/issue376-evidence/actual-web-reader.log. This was a temporary-directory permission test, not a live dashboard or installed service test. The recovered VM remains isolated with Asterisk and Docker active, no pending install, and no Zello container or firewall table. The previously blocked automatic rollback retry has not been circumvented. Authenticated install, automatic rollback retest, browser activation, dedicated teardown/reconfiguration, reboot and live acceptance remain pending. No production changes.

### Restart during endpoint resolution failure

Separated the manager's closed egress fence from endpoint resolution. Under the exclusive lock, it now installs the closed fence, reconciles its recorded old pair, checks stop, resolves and permits validated endpoints, then starts a new generation. Failure at any gate prevents a new launch. This avoids stranding old containers when DNS is unavailable after a manager crash.

The ordering/failure self-test and actual network-none Docker manager crash/recovery lab passed, including an injected endpoint-resolution failure after SIGKILL with two orphaned fixture containers: both old IDs, generation journal and sockets were removed before the error; subsequent healthy startup and graceful stop passed. No actual DNS outage or host firewall mutation was involved in this lab. All local regressions passed. The prior blocked installed-host automatic rollback retry remains outstanding; no production changes.

### Actual ASL3 chan_usrp PCM and EOT qualification

On the named disposable ASL3 guest with no default route, the lab used the actual Zello planner-rendered Asterisk doorway (private node 1001, UDP 63620/63621) and a second temporary private USRP doorway (1002). Both registered with app_rpt, linked locally, and passed bidirectional synthetic tone transport using the independent adapter's strict packet encoder/decoder and connected UDP sockets. 400 Hz: 101 packets, 16000 keyed PCM samples, one EOT, no unexpected frames. Reverse 650 Hz: 104 packets, 16480 keyed samples, one EOT, no unexpected frames. Frequency-energy and amplitude assertions passed in both directions. Original rpt.conf and modules.conf bytes, modes and ownership were restored and the original node 1999 was verified after restart. Exit 0; evidence /home/josh/vms/asr-qa/issue376-evidence/actual-asl3-media.log. Reproducible disposable-guest fixture: scripts/asr-zello-asl3-media-lab.py.

This qualifies actual ASL3 media endpoints and strict USRP framing; it is not a full Zello service/TLS or browser install test. The test restores config in finally, not through a persistent crash journal, and must only run on the disposable QA guest. The prior blocked automatic installer rollback retry remains outstanding. No production changes; permanent node 641893 unchanged.

### Fresh-install ownership and retirement planning

The isolated preview now refuses a pre-existing Zello setup block, occupied node section (including inline comments/inheritance), or existing mapping even without a saved bridge card. It reports the actual isolated-profile resource paths rather than legacy Compose paths. Native read-only prerequisite probes check the Docker daemon, systemd and nftables before mutation; missing dependencies and immutable local images produce specific diagnostics. All five Settings controllers display the correct profile prerequisites. Preview and dependency regressions and the existing local suite passed.

Draft read-only retirement planning binds exact dedicated files and the newly created Asterisk doorway/mapping to an ownership record and proposes a scoped config change, preserving shared resources and other nodes. The dedicated retirement test request was blocked by a tool safety check; the new ownership-record path is therefore not wired into host installation, and retirement execution remains unavailable. This is unfinished candidate code, not a qualified removal feature. No host or production state changed.

### Owner-assisted actual offline rollback retest

PASS on isolated ASL3 guest with candidate 1473153 staged. The owner ran the offline qualification install using synthetic credentials. Fresh systemd journal entries show manager prerequisite checks passing, actual service startup, manager failure and bounded restart attempts. Independent post-test inspection confirmed all three original integration SHA-256 hashes unchanged, Asterisk and Docker active, original node 1999 present, no candidate containers, no isolated firewall table, no installed Zello unit/config/credentials/state/ownership record and no pending recovery journal. The unrelated Docker firewall tables remained intact. systemd retains the failed-state history for the now absent unit (LoadState=not-found, MainPID=0); no active service remains. Evidence: /home/josh/vms/asr-qa/issue376-evidence/owner-rollback-retest-verification.log.

This resolves the outstanding offline automatic rollback retest. The offline manager failed before live authentication; successful authenticated provisioning, installed-service reboot, dedicated retirement/reconfiguration qualification and browser activation remain NOT TESTED. No production changes; 641893 untouched.

### First authenticated qualification attempt

Owner-operated authenticated test on the separate QA VM reached manager prerequisites and systemd startup, but the 40-second readiness check failed (installer exit 1). Rollback independently verified all original integration hashes, no pending journal, no installed isolated unit, Asterisk/Docker active; original 641893 Zello restored healthy. The QA guest had only a temporary route to the verified Zello IPv4 endpoint, no default route. An unauthenticated probe from the exact trusted image with the dedicated service UID verified TLS and WebSocket upgrade to the real endpoint. This does not prove connectivity under the installed egress fence or successful login. Existing logs did not identify whether the runtime sent logon, authentication was rejected, the channel remained offline, policy failed, or the peer failed to publish readiness.

Added allowlisted, credential-free qualification phases from the proxy through the dashboard stage to the installer verification loop. Rejected logon, policy invalid, channel wait, connection failure, and missing evidence are distinguishable; one-shot non-ready diagnostics survive polling without relaxing the freshness/ready gate. Synthetic tests confirm phase progression, rejection, and no raw error/request payload exposure. These diagnostics are not a fix for the as-yet unidentified live readiness failure. Another owner-operated authenticated attempt is required. No production changes.

### Second authenticated qualification attempt

Owner reported awaiting_client, connecting_upstream, auth_rejected, then exit 1. This confirms the adapter received a response matching the login sequence, but did not observe a documented successful login. It does not establish the reason. All original integration checksums still match; no pending journal, no installed candidate unit, Asterisk/Docker active. The original 641893 bridge restarted and independently logged one fresh token authentication success and channel-ready event, with no authorization denial. Both original and candidate runtime use PyJWT 2.15.1 and equivalent RS256 issuer/expiration token generation. The disposable guest clock was about 2.1 seconds ahead of the synchronized development host; synced guest via libvirt to within approximately 0.3 seconds, without introducing general Internet access. Clock drift is a possible contributor, not a proven cause.

Added exact allowlisted logon-error classification from the documented Channel API (not authorized, missing parameters, internal server error, channels limit exceeded; other/malformed response categories). Unknown response text and secrets are never reflected. No authentication gate changes. Synthetic regression suite PASS. Live authentication remains unqualified; no production changes.

### Third authenticated qualification attempt — PASS

Owner ran the staged candidate 3a93fe1 against the actual authorized Zello channel after synchronizing the QA guest clock. Installer reported connecting_upstream then ready and returned exit 0, provisioningVerified=true, bridgeNode=1001, liveAudioVerified=false. Independent verification: schema-1 isolated installation record present, original private node 1999 and new bridge 1001 registered, no pending recovery journal, Asterisk and Docker active. Owner's restoration trap stopped and disabled the candidate; no candidate containers remain, dedicated egress fence is intentionally retained. Original 641893 bridge active and healthy. Evidence: /home/josh/vms/asr-qa/issue376-evidence/actual-authenticated-install-verification.log. Successful authentication and provisioning are now qualified; the prior clock discrepancy may have contributed to the failed attempts, but causation has not been isolated. Browser setup, installed-service reboot, live bidirectional audio/moderation and retirement/reconfiguration remain unqualified. No production deployment.

### Native browser setup helper integration

After actual authenticated provisioning and rollback passed, the isolated local-image manifest now selects the same fresh-only host transaction through the existing administrator Settings helper. No extra sudo action or permission is introduced. The profile is restricted to native ASL3; existing bridge and pending-journal refusal and preview digest checks remain. Installer diagnostic phases use a callback so the browser helper's stdout remains a single JSON response; isolated installation exceptions return only fixed messages and allowlisted phases, not raw request/exception text. The helper dispatch/response contract passed with simulated services, including digest refusal, recovery refusal, redaction and container-profile rejection. Actual staged helper on the installed disposable VM returned the expected existing-Zello preview refusal as a clean JSON error without modifying the existing installation. Full authenticated browser setup on a fresh ASR web installation is still NOT TESTED. No production deployment; 641893 unchanged.

### Real Chrome Settings-controller qualification

All five supported Settings controllers (stock AllScan 1.02–1.06) passed in headless Chrome with a synthetic backend: preview omits install-only fields, valid isolated local-image preview enables installation, channel edits invalidate the digest, install-only input preserves it, install includes the current digest, authentication failure is shown persistently, successful provisioning clears install-only fields and does not claim live audio qualification, and blocked plans remain disabled. Added the new test to the existing browser installation test entry point. This is actual frontend execution, not a full live browser-to-host installation. Full ASR clean native VM browser acceptance remains open. Located the local pinned stock 1.06 archive and independently verified its SHA-256 against stock-allscan.json; no additional VM started and no production change.
