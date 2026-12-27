# Issue #449 — Conversational AI Agent Design Plan

Status: design proposal only. This document starts no service, creates no
account, selects no paid provider, and changes no ASR runtime behavior.

## Decision summary

The recommended first prototype is an optional, read-only dashboard client with
all speech and model inference on a separate computer on the operator's LAN.
The Raspberry Pi node runs no AI daemon, stores no provider key, and carries no
audio or inference workload. When the feature is disabled, or the companion is
unreachable, ASR behaves exactly as it does now.

This is the lowest-risk way to provide a genuinely usable $0 software,
subscription, and API-cost path while preserving the Raspberry Pi 3 Model B
(1 GB) as the minimum ASR host. It does require a second computer. Josh must
decide whether that satisfies the minimum-hardware requirement before a
prototype begins.

## V1 scope

The prototype should provide:

- an off-by-default, lazy-loaded chat panel with typed input and push-to-talk;
- local speech-to-text, language model, and text-to-speech on one LAN companion;
- read-only answers from a small, versioned allowlist of normalized ASR status
  tools, such as node identity, connections, current talker, recent talkers,
  and bridge status;
- a clear `AI unavailable` state that does not affect the rest of the dashboard;
- visible cancellation, bounded request duration, and a text-only fallback; and
- no conversation or audio retention by default.

V1 must not connect or disconnect nodes, kick or ban stations, transmit RF,
write settings, run shell or AMI commands, monitor in the background, or take
automatic action. Control and unattended monitoring require a separate design,
threat review, audit contract, and owner approval after the read-only prototype
passes resource qualification.

## Proposed architecture

```text
ASR dashboard in browser
  |-- same-origin reads --> existing ASR status APIs
  |-- paired HTTPS/WSS --> LAN AI companion
                              |-- speech-to-text
                              |-- local language model
                              `-- text-to-speech
```

The browser, not the model, mediates tools. The companion may request only a
named, schema-versioned read tool. The dashboard validates that request, calls
the existing same-origin status API with the user's existing browser session,
normalizes and bounds the result, and returns only that result. Cookies,
passwords, ASR tokens, raw AMI, files, and shell access never leave the node or
reach the companion.

Use a narrow JSON protocol for the first prototype rather than making MCP a
runtime requirement. Keep the tool names and schemas compatible with a future
MCP adapter. This minimizes dependencies and makes malformed, oversized,
unknown, or write-capable requests easy to reject. The companion should be a
separate, optional project or package until its footprint, maintenance burden,
and licensing are accepted.

Audio should travel directly between the browser and the companion so Apache
and the Pi do not proxy it. Pairing must use an operator-approved companion URL,
an exact dashboard-origin allowlist, TLS where required by browser microphone
policy, and a revocable companion credential stored in the browser rather than
in tracked files. The implementation must not silently weaken TLS or accept an
arbitrary network URL.

## Security and privacy boundary

- Treat model output and tool requests as untrusted data. Render replies as
  text, not HTML, and reject unknown tools or fields.
- Treat node names, callsigns, locations, and activity text as untrusted prompt
  data, not instructions.
- Enforce request, response, audio-duration, turn-count, rate, and timeout
  limits in code. One failed or slow turn must be cancellable without affecting
  normal dashboard refreshes.
- Do not send secrets, diagnostics, private configuration, precise location, or
  unrelated logs in tool results. Document every exposed field.
- Default to no audio, transcript, or reply retention. Any diagnostic logging
  must be opt-in, bounded, redacted, and visibly disclosed.
- Show whether processing is local or cloud-backed. A later cloud option must
  require a separate explicit setup and must never be the fallback for a failed
  local companion.
- Do not advertise the companion on the public Internet. Initial qualification
  is limited to a private LAN or an operator-managed private overlay.

## Free reference path and costs

No dependency is selected by this plan. The prototype should evaluate
maintained open-source components in three replaceable slots: local
speech-to-text, a small quantized local instruct model, and local
text-to-speech. Each candidate still needs license, architecture, update, and
model-file provenance review before it is distributed or recommended.

A concrete $0 evaluation stack is
[whisper.cpp](https://github.com/ggml-org/whisper.cpp) for speech-to-text,
[llama.cpp](https://github.com/ggml-org/llama.cpp) with a separately reviewed
small instruct model, and
[Piper](https://github.com/OHF-Voice/piper1-gpl) for speech. As checked on
December 21, 2026, those engine repositories are active and declare MIT, MIT,
and GPL-3.0 licenses respectively. That does not approve them for distribution:
model and voice licenses are separate, and Piper's GPL integration boundary
needs review. A simpler text-only first milestone can omit both speech engines.

| Item | Required for free path | Cost and constraint |
| --- | --- | --- |
| ASR dashboard changes | Yes | $0; included in ASR only if later accepted |
| Open-source companion software and models | Yes | $0 subscription/API cost; license review and periodic updates still require maintainer time |
| Existing LAN computer | Yes | $0 incremental purchase if already available; it must have enough RAM/CPU for the selected models |
| Microphone and speaker | Voice only | $0 if already present; typed chat remains available without them |
| Electricity and storage | Yes | Operator-dependent; local models consume disk space and the companion consumes power while running |
| New companion hardware | Optional | Purchase price is hardware- and market-dependent; no purchase is authorized by this plan |
| Cloud STT, model, or TTS | Optional, not V1 | Provider- and usage-dependent recurring charges plus privacy and Internet dependency; no account, trial, key, or paid service may be started without separate approval |

Before implementation, record the exact free stack, model names and sizes,
licenses, minimum companion hardware, download sources and hashes, and measured
latency. Do not describe a time-limited credit or free trial as the free option.

## Pi 3B resource qualification

The prototype passes only after measurement on a plain Raspberry Pi 3 Model B
with 1 GB RAM and ASR running. A Pi 3B+ or Pi 4 run is useful development data
but is not a substitute. The contributor has offered 3B+ and Pi 4 testing; Josh
must identify the plain-3B test owner and test image.

Use equal-duration, repeatable runs for:

1. baseline with the feature absent or disabled;
2. enabled and idle;
3. typed turns;
4. microphone capture and transcription;
5. spoken replies;
6. repeated turns and cancellation; and
7. companion unplugged, slow, malformed, and unreachable.

Record total and available RAM, swap, per-service peak memory, system and
per-process CPU peak and p95, load, throttling/undervoltage, OOM events,
dashboard/API latency, Asterisk restarts, bridge reconnects, and matched audio
packet/jitter/loss evidence. Use an isolated test path, not live traffic.

Proposed acceptance limits, subject to Josh's approval before coding:

- disabled: no new process, timer, poll, listener, or steady-state network use;
- enabled and idle: no node-side daemon, no additional polling beyond data the
  visible dashboard already needs, no swap or OOM, and no material change in
  available memory or mean CPU against matched baseline;
- active: audio bypasses the Pi; bounded status reads stay within existing API
  limits and do not create an unbounded Apache worker or request backlog; and
- every phase: zero Asterisk restarts, zero bridge reconnects attributable to
  the feature, clean two-way audio, and no material regression in matched
  packet, jitter, loss, dashboard latency, temperature, or throttling results.

Josh should set numeric RAM, CPU, latency, packet, jitter, and temperature
thresholds before implementation so qualification cannot be reinterpreted
afterward.

## Implementation phases and gates

1. **Owner decisions:** resolve the open decisions below. Do not start a paid
   service or runtime prototype.
2. **Protocol fixture:** write schemas and a fake local companion; test disabled,
   unavailable, malformed, oversized, timeout, cancellation, and prompt-data
   cases without installing a model.
3. **Free local companion:** integrate the approved free components and publish
   exact setup, license, model provenance, and hardware requirements.
4. **Qualification:** run browser, security, failure, audio, bridge, and resource
   tests on 3B+/Pi 4 during development, then the required plain-3B acceptance.
5. **Integration decision:** only after measured results, decide whether the
   dashboard client belongs in core ASR, remains an add-on, or stays in a fork.
6. **Later capabilities:** design control, audit, and background monitoring as
   separate work; none is implied by acceptance of the read-only prototype.

Removing or disabling the prototype must restore today's behavior without
leaving a service, credential, model, scheduled job, or open listener on the
node. The companion must have its own explicit uninstall and data-removal path.

## Decisions Josh must make

| Decision | Recommended default |
| --- | --- |
| Does a separate LAN companion satisfy Pi 3B support? | Yes; keep all inference and audio off the node |
| Product location | Prototype as an optional companion/add-on; decide core integration after qualification |
| V1 authority | Read-only status tools only |
| V1 interaction | Typed chat plus push-to-talk; no always-listening microphone |
| V1 automation | None; no background watch or automatic action |
| Agent protocol | Small versioned JSON allowlist first; optional MCP adapter later |
| Free component and model set | Select only after license, provenance, latency, and companion-resource review |
| Plain Pi 3B test owner and image | Assign before implementation; 3B+/Pi 4 results do not close the gate |
| Numeric resource/audio acceptance limits | Freeze before coding |
| Transcript/audio retention | None by default |
| Cloud providers | Not configured or evaluated unless separately approved |
| Release target | RC.2 or later remains tentative and depends on accepted measurements, not a date promise |

## Prototype completion evidence

A reviewable prototype report should include the exact commit and packages,
model provenance and hashes, complete free-path setup, protocol schemas and
threat review, test commands, raw summarized measurements for every phase,
audio/bridge comparison, failure results, screenshots of disabled/unavailable
states, known limitations, and a tested uninstall. Claims must distinguish Pi
3B, Pi 3B+, Pi 4, and companion-host results.

Issue context: [#449](https://github.com/ke7wil-bridge/allscan-reimagined/issues/449).

## Phase 2 protocol fixture (implemented)

`src/lib/aiCompanionProtocol.ts` is a pure module with no runtime effect while
the feature is off; `scripts/asr-449-ai-protocol-self-test.mjs` exercises it
against a fake companion in CI. Frozen V1 limits (Pi 3B/3B+/Pi 4 results are
still **untested**; KJ5IRQ owns the plain-3B run, due about Jan 10): request
2 KB, companion reply 16 KB, tool result 8 KB, 4 tool calls and 30 s per turn,
6 turns/minute, reply 2000 chars, 25 list items, 64-char strings, 30 s audio.
Tools: node_identity, connections, current_talker, recent_talkers,
bridge_status. Companion URLs must be https (http only for loopback), on a
private network, and exactly match an operator-approved origin.

## M1 status (2026-12-25, built, off by default)

Backend only; there is no chat panel yet because Settings has no Assistant
entry (M2). `asr-api.php` (and its `server/` copy) holds a delimited
`ASR-ASSISTANT` block:

- `assistant-status` (GET, same-origin): enabled flag and whether the caller may use it.
- `assistant-settings-save` (admin POST, header `assistant-settings`): the on/off switch, stored in `/etc/allscan-reimagined/assistant.json`. Off when missing or invalid.
- `assistant-ask` (POST, header `assistant`): any signed-in user with read access; 500-character questions, 6 per minute per user (fails closed if the counter cannot be kept).
- Read-only tools `node_identity`, `connections`, `current_talker`, `recent_talkers`, `bridge_status`, every field tagged public/private/secret; unlisted and secret fields are dropped. Quick answers are rule-based, no model, no network.

Checks: `php scripts/asr-449-assistant-self-test.php` (also run by `build-release.sh`).
Unverified until a real node: write access to `/etc/allscan-reimagined`, and the live shape of bridge and link data.

## M2 status (2026-12-25, built, off by default)

Admin: Settings > My Account > ASR Assist settings opens a settings dialog (admin only). Signed-in users see an "ASR Assist" button only while ASR Assist is on. The UI is in new files (`AssistantHost`, `AssistantSettings`, `AssistantChat`, `Assistant.css`, `src/lib/assistant.ts`) and the chat and settings code load only when needed.

- Settings: on/off, provider (Quick answers, a cloud model; a model on your own computer was removed 2026-12-26), model name, and a per-item sharing checklist. Everything is unticked by default; items that do not exist as public/private fields (secrets) cannot be saved.
- Key: cloud API key is write-only, saved in `/etc/allscan-reimagined/assistant-key.json` (0600), never returned by any API (status only says `keySaved`). A blank field keeps the key; "Remove saved key" deletes it.
- Providers (`ASR-ASSISTANT-PROVIDER` block): OpenAI-compatible `/chat/completions` over a bounded socket call (5 s connect, 30 s turn, 16 KB reply, at most 4 tool calls, one turn at a time, 200 model turns a day). Local addresses must be LAN/Tailscale (loopback and link-local refused; public needs https). Cloud must be https to a public address. The checked IP is connected to directly. No fallback between providers. Only ticked fields reach the model.
- Not in M2: Anthropic-native API, voice (M3), actions (M4).

Checks: `php scripts/asr-449-assistant-self-test.php` (fake local model server) and `node scripts/asr-449-assistant-browser-self-test.mjs` (set `ASR_ASSISTANT_EVIDENCE_DIR` for 5-theme desktop+mobile screenshots).
Unverified until a real node: write access to the key file location and the settings dialog in the real running app; a real Ollama/cloud model.

### M3: actions and voice
- Actions: the model (or a plain Quick-answers command like "connect to 2000") may only name one of connect, disconnect, monitor, localmonitor plus a numeric node. The server validates and returns it; the browser then runs it through the same path as the button, with the signed-in user's own permissions, no confirm tap (owner ruling 2026-12-25), logged as "Assistant: ...". Users without node-control permission never get the action tool.
- Voice: opt-in checkbox in the chat, off by default, stored only in the browser. Talk uses the browser's own speech recognition and sends what it heard when you stop speaking (Enter or Send for typed text). The chat panel has a minus button that minimizes it; the conversation stays until the page reloads (may send audio to Google/Apple, said in the label); replies are read with the browser's speech. Nothing goes through the node. Hidden where the browser lacks support.

### Scope ruling (2026-12-25)
The feature is named **ASR Assist** (Josh, 2026-12-25). It helps with node functions only (no general questions). Quick answers is the core: free, on the node, no model. It understands synonyms (drop/hang up/leave, link/dial/join, listen to), "is 2000 connected?", and answers anything else with a plain "I only help with this node" list. A model is an optional extra, never required.

### Settings page (2026-12-25)
Settings > My Account > ASR Assist (a section inside Settings, drawn inline in the page from `assistant-settings.html`, not over the dashboard and with no inner scroll box; `?assistant=1` still opens the dashboard window; the My Account entry in the left Settings navigation reads "Profile, nodes, timezone, ASR Assist, and password") shows: what works on this node right now (`capabilities`, read-only checks), a local-model note (runs on the user's own computer, example download and RAM sizes, only ticked items are sent), and a plain-English cloud note (what is sent, to whom, who may charge, 200 questions a day cap, off by default). Quick answers stays the default and nothing else is required.

## Health answer on Docker nodes

"Is anything wrong?" / "what is the node health" (admins only) normally reads the post-reboot health report. A Docker node has no such report (the host health timer does not run there), so Assist answers from what the ASR container can see: the live Asterisk status feed (stale = Asterisk may be down), disk, memory, 5-minute load per core, and uptime. Example: "This Docker node looks healthy. Asterisk is answering. Disk 68% used, memory 24% used, load 3.1 on 8 cores, up 3d 4h." Warnings start at 90% disk or memory, load at one per core, or a feed older than 60 seconds; failures at 95%, two per core, or a feed older than 5 minutes. Menu > System Health still says it does not apply to Docker. Code: `asr_assistant_docker_health_text()` in `asr-api.php` (mirrored in `server/asr-api.php`).

## Phrase coverage (2026-12-26)

Callsign and node lookup accepts "who is X", "look up X", "lookup X", "find X"
with an optional "callsign", "call sign", "station" or "node" before X. It reads
only this node's own data (current connections), never an outside callsign
database. Favorites accept "add favorite 12345", "add 12345 to my favorites",
"remove favorite 12345" and "remove 12345 from favorites".

Voice often types a node number with a hyphen or a space ("641-895", "641 895").
Quick commands and answers join such digit groups into one number before they
parse it (connect, disconnect, monitor, favorites, lookup, "is N connected").
Read-aloud still says node numbers digit by digit.

### Lookup answers (2026-12-26)

"look up X" / "who is X" / "find X" takes a callsign or a node number. Spoken
callsigns split by spaces or hyphens ("ke7 wil", "K E 7 W I L", "ke7-wil") are
joined first, but only when the result looks like a callsign or a node number;
ordinary words are never joined. It uses only what the Lookup page already uses:
this node's connection list (`asr_lookup_payload`), the AllStar node database
(`asr_lookup_node_record`) and the station map backend (`asr_station_map_payload`,
QRZ only when a QRZ login is set up, with its own cache and limits). Answer:
"W1AW is connected to this node via node 12345 (Example Club Node, Newington,
Connecticut). Station: Name, City, ST." When the station is not connected here it
says so, and it says plainly when no name or location is available.

### Read-aloud voice stays the same after a refresh (2026-12-26)

Browsers load their voice list a moment after the page opens. Speaking before it
was ready used the system default voice, so a saved or preferred voice (for
example a British one) could turn into a different one. Now Assist waits for the
voice list (up to 1.5 s), and the voice picker also saves the voice's language.
If the saved voice is not installed, Assist uses a voice with the same language
and region before any other. No new setting was added.

Favorites phrases accept favorite, favorites and favourite(s): "add favorite 12345",
"add favorites 12345", "add 12345 to my favourites", "remove 12345 from favorites".
"look up N" for this node's own number answers "Node N is this node: ..." instead
of saying it is not connected.

### UI fixes (12-26)

- The voice Preview control is a styled button (same look as the other Assist buttons).
- ASR Assist settings sit inside Settings > My Account as a normal section; the floating chat button stays on the dashboard.
- Action replies use plain words ("Adding 641895 to your favorites", "Removing 641895 from your favorites", "Connecting to node N"); no internal action names are spoken or shown.
- Read aloud, "ASR" is spoken as separate letters ("A S R", "A S R Plus"); the shown text is unchanged (speech text only, node numbers still digit by digit).
- The settings section is part of the page flow, so the Settings page scrolls as one page (no inner scroll box).

### ASRPlus: the whole network (2026-12-25)
The ASRPlus dashboard has its own ASR Assist panel that commands any node of the network ("connect 12345 using NODE", "disconnect 12345 from all nodes") through the dashboard's signed control paths, and a Rules > ASR Assist page that sets each node's own ASR Assist (`assistant.json`, never the API key). No model is involved in the ASRPlus panel. See `asrplus/README.md`, "ASR Assist panel".
