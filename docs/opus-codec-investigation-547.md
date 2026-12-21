# Opus codec investigation for issue #547

Status: research and recommendation only, 2026-12-21. No node, hub, server,
configuration, or production system was accessed or changed.

## Recommendation

Do **not** add Opus to ASL3 IAX2 links or change the network-wide codec list.
The currently published ASL3 Asterisk packages contain the Opus format-attribute
module but not an Opus encoder/decoder, while app_rpt and the ASR Net Bridge need
decoded PCM. Opus passthrough therefore does not provide a usable app_rpt path.
It would also leave compatibility and Opus parameter negotiation dependent on
peers that currently expect the documented u-law/ADPCM/GSM set.

If a concrete listening requirement exists, the lowest-risk proof of concept is
an **ASR receive-only web-listening sidecar**. It should take 8 kHz mono PCM after
audio leaves Asterisk, encode Opus outside Asterisk, and expose an explicitly
opt-in WebRTC stream with the existing path as the fallback. This can reduce
listener egress bandwidth and improve lossy-network playback, but it cannot
improve the fidelity of an 8 kHz source or reduce hub-to-hub traffic.

A **NETO-only hub transport** may be investigated separately only after NETO
ownership and an actual hub-to-hub requirement are confirmed. It would be a new
transport with capability negotiation, PCM boundary adapters, and preserved
control metadata—not an IAX codec-list change. Do not combine that experiment
with the web-listening proof of concept.

## Evidence and current limits

The earlier issue comment saying ASL3 has no Opus transcoder is correct for the
current binary packages, but needs a narrower explanation:

- The latest published ASL3 Asterisk release inspected was
  `22.12.0+asl3-3.11.0-2` (Asterisk 22.12.0/app_rpt 3.11.0). Both its Debian 13
  `amd64` and `arm64` module packages contain `res_format_attr_opus.so`,
  `chan_iax2.so`, and `chan_usrp.so`, but no `codec_opus.so`. Package dependencies
  likewise do not include libopus. This is package inspection, not proof of what
  any deployed hub currently runs.
- ASL3's packaging carries an Opus integration patch and build dependencies, but
  its thin ASL3 module selection enables the conventional radio codecs and not an
  Opus transcoder. Asterisk distinguishes Opus format support from translation;
  its capability table lists Opus format support but no bundled encoder/decoder.
- ASL3 documents outbound and inbound IAX choices as u-law, ADPCM, and GSM, with
  optional G.722/G.726/iLBC and signed-linear choices. It warns that u-law is the
  common codec expected by AllStar nodes. It does not document Opus as an ASL3
  IAX interoperability profile.
- This repository's unified Net Bridge uses one persistent loopback
  `chan_usrp` endpoint for node 1999. Its code and acceptance fixtures use a
  32-byte USRP header plus 160 little-endian signed 16-bit samples per 20 ms
  frame: 8 kHz mono PCM. DMR, YSF, P25, NXDN, M17, EchoLink, and Zello must keep
  their existing native codecs, signaling, identity, moderation, routing, PTT,
  and EOT behavior.
- The repository has no browser audio/WebRTC media plane. Adding web listening is
  a new optional service, not a frontend codec toggle.
- The experimental Zello work already decodes and encodes Opus at the external
  service boundary and relays 8 kHz PCM through USRP. Its isolated synthetic lab
  passed duplex codec/PCM and EOT exercises, but it explicitly does not qualify a
  generic ASL3, browser, hub, or production Opus path.

Before any proof of concept, capture the actual authorized test VM state with
`core show version`, `module show like opus`, `core show codecs`,
`core show translation`, `iax2 show channels`, and the installed package
versions. A format module alone must not be reported as transcoding support.

## Audio-path map and feasible locations

| Path | Present media boundary | Opus assessment |
| --- | --- | --- |
| AllStar node, IaxRpt, and hub links | IAX2 into app_rpt; normal ASL3 preference is u-law/ADPCM/GSM | Reject as the first integration point. It requires working translation on every mixing endpoint and safe mixed-peer fallback. |
| Unified Net Bridge node 1999 | Loopback USRP, 8 kHz mono PCM in 20 ms frames | Do not alter. It is the compatibility boundary for the digital backends and their control semantics. |
| DMR/YSF/P25/NXDN/M17/EchoLink/Zello | Native protocol codec outside Asterisk, PCM or channel boundary into app_rpt | Preserve native codecs. Extra Opus here would add an unnecessary transcode except where a service already natively uses Opus, such as the existing Zello boundary. |
| ASR browser | Dashboard/control APIs only; no current media plane | Best isolated experiment: receive-only sidecar encoding after Asterisk. WebRTC is preferable for live loss feedback and bounded latency. |
| NETO hub-to-hub | Current IAX2 hub path | Potential separate project: negotiated sidecar transport between selected hubs, with IAX fallback and control/identity parity. It is not an ASR UI feature. |

Opus in-band FEC is only useful when the receiver advertises and consumes it,
and it requires enough playout delay to inspect the following packet. PLC, FEC,
jitter buffering, and latency therefore have to be evaluated as one system.

## Bandwidth model

These are calculated one-way IPv4 rates for a 20 ms packet interval, not live
measurements. Ethernet/VPN, SRTP authentication, RTCP, retransmission, and
silence behavior are excluded.

| Media | Codec payload | Packet overhead assumption | Approximate rate |
| --- | ---: | ---: | ---: |
| u-law over IAX mini frames | 64 kbps | 4-byte IAX mini + UDP/IP | 76.8 kbps |
| Opus/RTP at 12 kbps | 12 kbps | 12-byte RTP + UDP/IP | 28 kbps |
| Opus/RTP at 16 kbps | 16 kbps | 12-byte RTP + UDP/IP | 32 kbps |
| Opus/RTP at 24 kbps | 24 kbps | 12-byte RTP + UDP/IP | 40 kbps |
| Loopback USRP PCM | 128 kbps | 32-byte USRP + UDP/IP | 152 kbps |

RFC 7587 gives 8–12 kbps as a 20 ms narrowband-speech sweet spot and 16–20
kbps for wideband speech. Since the ASR/app_rpt boundary is presently 8 kHz,
start at mono, 20 ms, 12 and 16 kbps, voice/VoIP mode, VBR, DTX off. Include
24 kbps as a quality control. Test FEC off and on at measured loss estimates;
RFC 8854 reports roughly 20–30% FEC overhead, so it is not free bandwidth.

## Opt-in proof-of-concept and qualification plan

Use an existing authorized isolated VM only. Do not create a VM, touch a
production hub, or make a release commitment.

1. **Preflight and baseline:** record exact ASL3/Asterisk/app_rpt and architecture,
   loaded modules, negotiated IAX codecs, translation paths, CPU/RSS, latency,
   packet rate, and pcap-derived wire bandwidth. Record two-way reference audio
   through the existing path.
2. **Sidecar prototype:** receive a copy of 8 kHz mono PCM without taking ownership
   of node 1999; encode 20 ms Opus at 12/16/24 kbps. Keep the service disabled by
   default, receive-only, separately supervised, resource-limited, and unable to
   change Asterisk or bridge configuration. Use distro libopus packages on both
   supported architectures and retain their license notices.
3. **Negotiation and fallback:** advertise an explicit protocol/version and Opus
   capability. Unsupported, unhealthy, or mixed-version clients must stay on the
   existing path. A failed encoder, ICE session, reconnect, or sidecar restart
   must not affect radio audio, app_rpt, IAX, or bridges.
4. **Network matrix:** test 0/1/3/5% random loss, short burst loss, 0/20/50 ms
   added jitter, reordering, and constrained bandwidth. Compare PLC-only and FEC,
   including the additional playout delay required for FEC.
5. **Quality and load:** compare intelligibility, level/clipping, reference-signal
   degradation, end-to-end and reconnect latency, actual wire rate, encoder and
   decoder CPU/RSS, and sustained 1/5/10/25 listener load. Include the lowest-power
   supported node and both `amd64` and `arm64`; do not infer lower CPU from lower
   bandwidth.
6. **Regression:** verify two-way radio audio remains unchanged and test every
   existing bridge mode, IAX/WT client, reconnect, PTT/EOT, talker identity,
   Connected Clients/history, Kick/Ban, routing, and fallback. No browser listener
   may key or control a node through the media service.
7. **Recovery and rollback:** stop/kill/restart the sidecar during receive audio,
   expire stale sessions, and prove that disabling the feature and removing its
   isolated configuration returns to the exact baseline without an Asterisk
   restart. Retain bounded health, loss, jitter, bitrate, listener, CPU/RSS, and
   failure metrics without recording private audio.

Approval criteria should be set before the run. At minimum: 100% safe fallback,
no bridge/control regression, no added radio-path latency when the feature is
disabled, bounded resources at target concurrency, and a demonstrated
intelligibility or bandwidth benefit under the selected loss profile. If those
gates are not met, stop with no deployment.

For a later NETO transport experiment, add bidirectional hub audio, simultaneous
talkers, loop prevention, identity/control metadata, partition recovery, old/new
hub interoperability, IAX fallback, and aggregate hub load. Track it in a NETO
issue owned by the NETO maintainers.

## Open decisions

- Is the desired outcome browser listening, hub bandwidth reduction, loss
  resilience, higher fidelity, or some combination? An 8 kHz source cannot gain
  wideband fidelity merely by encoding it as Opus.
- Which existing test VM and low-power node are authorized, and what exact ASL3
  packages/modules do they run?
- Who owns a NETO transport and its control/identity protocol?
- What latency, loss, listener-count, CPU, and intelligibility thresholds define
  success before implementation work begins?

## Primary references

- [ASL3 IAX configuration](https://allstarlink.github.io/config/iax_conf/)
- [Current ASL3 Asterisk release](https://github.com/AllStarLink/asl3-asterisk/releases/tag/22.12.0%2Basl3-3.11.0-2)
- [ASL3 Asterisk package build rules](https://github.com/AllStarLink/asl3-asterisk/blob/develop/debian/rules)
- [Asterisk audio/video capability table](https://docs.asterisk.org/Operation/Asterisk-Audio-and-Video-Capabilities/)
- [Asterisk Opus configuration](https://docs.asterisk.org/Configuration/Codec-Opus/)
- [RFC 6716: Opus codec](https://www.rfc-editor.org/rfc/rfc6716)
- [RFC 7587: RTP payload format for Opus](https://www.rfc-editor.org/rfc/rfc7587)
- [RFC 8854: WebRTC FEC requirements](https://www.rfc-editor.org/rfc/rfc8854)
- [Opus project](https://opus-codec.org/)
