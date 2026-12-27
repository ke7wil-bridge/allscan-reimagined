#!/usr/bin/env python3
"""Kick/Ban filter between a bridge's gateway and its MMDVM_Bridge (#708).

The gateway (YSFGateway, P25Gateway, NXDNGateway or DStarGateway) and MMDVM_Bridge talk
over two loopback UDP ports. This relay sits on that link: the gateway sends
to --gateway-port, MMDVM_Bridge sends to --mmdvm-port, and the relay passes
each packet on from the matching socket, so both programs still see the peer
address their configuration names. Traffic heading toward AllStar is checked
for the talking station; a kicked or banned station's frames are not passed.
Nothing here touches the reflector, so it works the same on standard, Docker
and VM nodes and with local or public reflectors.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import queue
import select
import socket
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
LIBEXEC = Path("/usr/local/libexec/allscan-reimagined")
STREAM_IDLE_SECONDS = 1.0
PENDING_LIMIT = 8


def load_module(name: str, filename: str):
    for directory in (HERE, LIBEXEC, Path("/usr/local/sbin")):
        path = directory / filename
        if path.is_file():
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError(filename)


admin = load_module("asr_kick_admin", "asr_kick_admin.py")


class IdentityLookup:
    """Radio ID to callsign, off the packet path (the ID lists are large)."""

    def __init__(self, mode: str, resolver=None) -> None:
        self.mode, self.cache, self.pending = mode, {}, set()
        self.requests: queue.Queue[int] = queue.Queue()
        self.resolver = resolver
        if self.resolver is None:
            try:
                status = load_module("asr_bridge_status", "asr_bridge_status.py")
                self.resolver = lambda value: status.digital_radio_id_callsign(mode, str(value))
            except (ImportError, OSError, SyntaxError):
                self.resolver = lambda value: ""
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            value = self.requests.get()
            try:
                result = admin.normalize(self.resolver(value) or "")
            except Exception:  # A broken ID list must never stop the relay.
                result = ""
            self.cache[value] = result
            self.pending.discard(value)

    def identities(self, radio_id: int) -> list[str]:
        """The numeric ID always; the callsign once it has been resolved."""
        found = [str(radio_id)]
        if radio_id in self.cache:
            if self.cache[radio_id]:
                found.append(self.cache[radio_id])
        elif radio_id not in self.pending and len(self.pending) < 64:
            self.pending.add(radio_id)
            self.requests.put(radio_id)
        return found


class StreamFilter:
    """Per-protocol decisions for frames travelling gateway -> MMDVM_Bridge."""

    def __init__(self, mode: str, kick: "admin.KickAdmin", lookup: IdentityLookup | None = None) -> None:
        self.mode, self.kick = mode, kick
        self.lookup = lookup if lookup is not None else (IdentityLookup(mode) if mode in {"p25", "nxdn"} else None)
        self.active = False
        self.decision: bool | None = None  # True pass, False drop, None unknown yet
        self.source = 0
        self.talker = ""
        self.last = 0.0
        self.pending: list[bytes] = []

    def _decide(self, radio_id: int, now: float) -> bool:
        self.source = radio_id
        return not self.kick.blocked(self.lookup.identities(radio_id), now)

    def _end(self) -> None:
        self.active, self.decision, self.source, self.pending = False, None, 0, []

    def frames(self, packet: bytes, now: float) -> list[bytes]:
        """Return the frames to deliver now (possibly none, possibly held ones)."""
        if self.active and now - self.last > STREAM_IDLE_SECONDS:
            self._end()
        if self.mode == "ysf":
            return self._ysf(packet, now)
        if self.mode == "p25":
            return self._p25(packet, now)
        if self.mode == "dstar":
            return self._dstar(packet, now)
        return self._nxdn(packet, now)

    def _ysf(self, packet: bytes, now: float) -> list[bytes]:
        # YSFD: [14:24] is the talking radio. [4:14] names a gateway, which a
        # gateway may overwrite with its own callsign, so it is never matched.
        if packet[:4] != b"YSFD" or len(packet) < 35:
            return [packet]
        return [] if self.kick.blocked([admin.normalize(packet[14:24])], now) else [packet]

    def _dstar(self, packet: bytes, now: float) -> list[bytes]:
        # Homebrew repeater protocol: "DSRP", 0x20 header (MY call at
        # [35:43]) or 0x21 voice; [5:7] is the stream id, 0x40 in [7] ends it.
        if len(packet) < 9 or packet[:4] != b"DSRP" or packet[4] not in (0x20, 0x21):
            return [packet]
        stream = int.from_bytes(packet[5:7], "big")
        if packet[4] == 0x20 and len(packet) >= 43:
            self.active, self.source, self.last = True, stream, now
            self.talker = admin.normalize(packet[35:43])
            self.decision = not self.kick.blocked([self.talker], now)
            return [packet] if self.decision else []
        if not self.active or stream != self.source:
            return [packet]  # no header seen for it; nothing to judge
        self.last = now
        allowed = self.decision and not self.kick.blocked([self.talker], now)
        if packet[7] & 0x40:
            self._end()
        return [packet] if allowed else []

    def _stream(self, packet: bytes, now: float, source: int | None, end: bool) -> list[bytes]:
        self.active, self.last = True, now
        if source:
            self.decision = self._decide(source, now)
            held, self.pending = self.pending, []
            out = (held + [packet]) if self.decision else []
        elif self.decision is None:
            # Hold the first few frames until the frame naming the talker
            # arrives, so a refused station's opening syllable is not heard.
            self.pending.append(packet)
            out = []
            if len(self.pending) >= PENDING_LIMIT:
                out, self.pending = self.pending, []
        elif self.decision and self.source:
            # Re-check every frame: a Kick or Ban can land mid-transmission.
            out = [packet] if not self.kick.blocked(self.lookup.identities(self.source), now) else []
        else:
            out = [packet] if self.decision else []
        if end:
            if self.decision is None:
                out, self.pending = self.pending + out, []
            self._end()
        return out

    def _p25(self, packet: bytes, now: float) -> list[bytes]:
        if not packet:
            return [packet]
        kind = packet[0]
        if kind == 0x66 and len(packet) >= 4:  # LDU1 record carrying the source ID
            source = int.from_bytes(packet[1:4], "big")
            return self._stream(packet, now, source or None, False)
        if 0x62 <= kind <= 0x73:
            return self._stream(packet, now, None, False)
        if kind == 0x80:  # terminator
            return self._stream(packet, now, None, True) if self.active else [packet]
        return [packet]

    def _nxdn(self, packet: bytes, now: float) -> list[bytes]:
        # Icom repeater protocol: 102 bytes, "ICOM", NXDN data at [40:73].
        if len(packet) != 102 or packet[:4] != b"ICOM":
            return [packet]
        data = packet[40:73]
        source, end = None, False
        if data[0] in (0x81, 0x83):
            if data[5] == 0x01:
                source = int.from_bytes(data[8:10], "big")
            elif data[5] == 0x08:
                end = True
        elif (data[0] & 0xF0) == 0x90:
            if data[2] == 0x09:
                source = int.from_bytes(data[5:7], "big")
            elif data[2] == 0x08:
                end = True
        if not self.active and source is None and not end and (data[0] & 0xF0) != 0x90:
            return [packet]
        return self._stream(packet, now, source or None, end)


def bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port))
    return sock


def run(args: argparse.Namespace) -> int:
    kick = admin.KickAdmin(args.bridge, args.mode)
    streams = StreamFilter(args.mode, kick)
    from_gateway, from_mmdvm = bind(args.gateway_port), bind(args.mmdvm_port)
    gateway, mmdvm = ("127.0.0.1", args.gateway_local), ("127.0.0.1", args.mmdvm_local)
    print(f"ASR {args.mode.upper()} Kick/Ban filter for {args.bridge}: gateway -> "
          f"{args.gateway_port} -> MMDVM {args.mmdvm_local}; MMDVM -> {args.mmdvm_port} -> "
          f"gateway {args.gateway_local}", flush=True)
    while True:
        kick.poll(healthy=True)
        ready, _, _ = select.select([from_gateway, from_mmdvm], [], [], 0.1)
        now = time.time()
        for current in ready:
            try:
                packet, address = current.recvfrom(4096)
            except OSError:
                continue
            if address[0] != "127.0.0.1":
                continue
            try:
                if current is from_gateway:
                    for frame in streams.frames(packet, now):
                        from_mmdvm.sendto(frame, mmdvm)
                else:
                    from_gateway.sendto(packet, gateway)
            except OSError as exc:  # peer restarting; the next packet retries
                print(f"Relay send failed: {exc}", flush=True)


# -- reflector relay (real disconnect) -------------------------------------
# Where ASR's bridge links to a reflector on this same machine, the relay sits
# on the reflector's public port, like the Netoholics native proxy. Kick then
# truly disconnects the station (the reflector is told it left and its radio is
# refused for the hold), and a banned station cannot connect at all. Sessions
# from this machine itself are ASR's own bridges: never kicked, banned or
# listed. The relay publishes its live client list for the dashboard.
RELAY_ADAPTER = "asr-reflector-relay"
RELAY_SESSION_TIMEOUT = 180
RELAY_MAX_SESSIONS = 400  # select() fails past 1024 sockets; a spoofed flood must not crash the relay
M17_ALPHABET = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."


def m17_identity(raw: bytes) -> str:
    coded = int.from_bytes(raw, "big") if len(raw) == 6 else 0
    if not coded or coded > 0xF46108FFFFFF:
        return ""
    chars = []
    while coded:
        chars.append(M17_ALPHABET[coded % 40])
        coded //= 40
    return admin.normalize("".join(chars))


def relay_packet(mode: str, packet: bytes) -> tuple[str, str, bytes]:
    """(kind, identity, unlink-for-reflector) of a client packet."""
    if mode == "ysf" and len(packet) >= 14:
        if packet[:4] == b"YSFP":
            return "connect", admin.normalize(packet[4:14]), b"YSFU" + packet[4:14]
        if packet[:4] == b"YSFU":
            return "unlink", admin.normalize(packet[4:14]), b""
    elif mode == "p25" and len(packet) >= 11:
        if packet[0] == 0xF0:
            return "connect", admin.normalize(packet[1:11]), bytes([0xF1]) + packet[1:11]
        if packet[0] == 0xF1:
            return "unlink", admin.normalize(packet[1:11]), b""
    elif mode == "nxdn" and len(packet) >= 17:
        if packet[:5] == b"NXDNP":
            return "connect", admin.normalize(packet[5:15]), b"NXDNU" + packet[5:17]
        if packet[:5] == b"NXDNU":
            return "unlink", admin.normalize(packet[5:15]), b""
    elif mode == "m17" and len(packet) >= 10:
        if len(packet) == 11 and packet[:4] in (b"CONN", b"LSTN"):
            return "connect", m17_identity(packet[4:10]), b"DISC" + packet[4:10]
        if len(packet) == 10 and packet[:4] == b"DISC":
            return "unlink", m17_identity(packet[4:10]), b""
    return "data", "", b""


def is_local(address: tuple) -> bool:
    host = str(address[0])
    if host.startswith("::ffff:"):
        host = host[len("::ffff:"):]
    return host.startswith("127.") or host == "::1"


def port_listening(port: int) -> bool:
    """True when this network namespace has a UDP socket on the port."""
    wanted = f":{port:04X}"
    for table in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            with open(table, encoding="ascii") as handle:
                next(handle, None)
                if any(len(line.split()) > 1 and line.split()[1].endswith(wanted) for line in handle):
                    return True
        except OSError:
            continue
    return False


class RelaySession:
    def __init__(self, address: tuple, identity: str, unlink: bytes, reflector: tuple, now: float) -> None:
        self.address, self.identity, self.unlink = address, identity, unlink
        self.connected = self.last_seen = now
        self.upstream = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.upstream.connect(reflector)

    def close(self, notify: bool) -> None:
        if notify and self.unlink:
            try:
                self.upstream.send(self.unlink)
            except OSError:
                pass
        self.upstream.close()


class ReflectorRelay:
    def __init__(self, mode: str, public: socket.socket, reflector: tuple) -> None:
        self.mode, self.public, self.reflector = mode, public, reflector
        self.sessions: dict[tuple, RelaySession] = {}
        self.admin: "RelayAdmin | None" = None

    def drop(self, address: tuple, notify: bool = True) -> int:
        session = self.sessions.pop(address, None)
        if session is None:
            return 0
        session.close(notify)
        return 1

    def drop_identity(self, identity: str) -> int:
        key = admin.base_identity(identity)
        return sum(self.drop(address) for address, session in list(self.sessions.items())
                   if not is_local(address) and admin.base_identity(session.identity) == key)

    def drop_refused(self, now: float) -> int:
        return sum(self.drop(address) for address, session in list(self.sessions.items())
                   if not is_local(address) and self.admin.blocked([session.identity], now))

    def clients(self, now: float) -> list[dict]:
        wall = time.time()
        rows = [{"callsign": session.identity, "connected": True,
                 "connected_since_epoch": int(wall - (now - session.connected)),
                 "last_seen_epoch": int(wall - (now - session.last_seen))}
                for address, session in self.sessions.items() if not is_local(address)]
        return sorted(rows, key=lambda row: (row["callsign"], row["connected_since_epoch"]))

    def from_client(self, packet: bytes, address: tuple, now: float) -> None:
        if self.mode == "ysf" and packet[:4] == b"YSFS":
            # A stateless reflector status query (RefCheck/DVRef), not a login.
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.settimeout(2.0)
                probe.connect(self.reflector)
                probe.send(packet)
                reply = probe.recv(2048)
                if reply:
                    self.public.sendto(reply, address)
            except OSError:
                pass
            finally:
                probe.close()
            return
        kind, identity, unlink = relay_packet(self.mode, packet)
        session = self.sessions.get(address)
        local = is_local(address)
        wall = time.time()  # Kick holds and bans are kept in wall-clock time
        if kind == "connect" and identity:
            if session is not None and session.identity != identity:
                self.drop(address)
                session = None
            if not local and self.admin.blocked([identity], wall):
                if session is not None:
                    self.drop(address)
                return
            if session is None:
                if len(self.sessions) >= RELAY_MAX_SESSIONS:
                    return
                session = RelaySession(address, identity, unlink, self.reflector, now)
                self.sessions[address] = session
        if session is None:
            return
        if not local and self.admin.blocked([session.identity], wall):
            self.drop(address)
            return
        session.last_seen = now
        try:
            session.upstream.send(packet)
        except OSError:
            self.drop(address, False)
            return
        if kind == "unlink":
            self.drop(address, False)

    def from_reflector(self, session: RelaySession) -> None:
        try:
            packet = session.upstream.recv(4096)
            if packet:
                self.public.sendto(packet, session.address)
        except OSError:
            self.drop(session.address, False)

    def expire(self, now: float) -> None:
        for address, session in list(self.sessions.items()):
            if now - session.last_seen > RELAY_SESSION_TIMEOUT:
                self.drop(address, False)


class RelayAdmin(admin.KickAdmin):
    """Kick and Ban that act on the relay's live reflector sessions."""

    def __init__(self, bridge_id: str, mode: str, relay: ReflectorRelay, **kwargs) -> None:
        super().__init__(bridge_id, mode, **kwargs)
        self.relay = relay
        relay.admin = self

    def current(self, identity: str, now: float) -> bool:
        key = admin.base_identity(identity)
        return any(admin.base_identity(session.identity) == key
                   for address, session in self.relay.sessions.items() if not is_local(address))

    def kick(self, identity: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        identity = admin.normalize(identity)
        if not identity:
            raise ValueError("Invalid bridge client identity.")
        removed = self.relay.drop_identity(identity)
        if removed < 1:
            raise ValueError("Client was no longer connected or could not be kicked.")
        self.kicked[admin.base_identity(identity)] = now + self.hold
        return {"identity": identity, "removed": removed, "enforcement": admin.KICK_CONTRACT,
                "holdSeconds": self.hold}

    def apply_policy(self, policy) -> str:
        digest = super().apply_policy(policy)
        self.relay.drop_refused(time.time())
        return digest

    def manifest(self, healthy: bool, now: float | None = None) -> dict:
        payload = super().manifest(healthy, now)
        payload.update(adapter=RELAY_ADAPTER, enforcementPoint="reflector", listClients=True)
        return payload

    def publish_clients(self, now: float, monotonic: float) -> None:
        admin.atomic_json(self.runtime / "sessions.json", {
            "schema": 1, "bridgeId": self.bridge_id, "mode": self.mode, "adapter": RELAY_ADAPTER,
            "updatedEpoch": int(now), "clients": self.relay.clients(monotonic)}, 0o644)


SELFCHECK_PREFIX = b"ASR-RELAY-SELFCHECK-"
SELFCHECK_INTERVAL = 15.0
SELFCHECK_GRACE = 3.0


class SelfCheck:
    """Notice when another socket (Docker's published-port proxy) took our port.

    Two sockets can share a UDP port; the newer one gets the packets. After a
    container restart that is Docker's proxy, and the relay then hears nothing.
    The relay sends itself a packet and exits when it does not arrive, so the
    service manager restarts it and it binds again, last.
    """

    def __init__(self, port: int, interval: float = SELFCHECK_INTERVAL, grace: float = SELFCHECK_GRACE) -> None:
        self.port, self.interval, self.grace = port, interval, grace
        self.token = SELFCHECK_PREFIX + os.urandom(6).hex().encode()
        self.sent_at: float | None = None
        self.next_at = 0.0
        self.misses = 0

    def seen(self, packet: bytes) -> bool:
        if packet != self.token:
            return False
        self.sent_at = None
        self.misses = 0
        return True

    def due(self, now: float) -> bool:
        """True when the relay should exit because its port is shadowed."""
        if self.sent_at is not None and now - self.sent_at > self.grace:
            self.sent_at = None
            self.misses += 1
            if self.misses >= 2:
                return True
        if self.sent_at is None and now >= self.next_at:
            self.next_at = now + self.interval
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.sendto(self.token, ("127.0.0.1", self.port))
                self.sent_at = now
            except OSError:
                pass
            finally:
                probe.close()
        return False


def netns_lost() -> bool:
    """True when this process is stranded in a network namespace with no network.

    The relay joins the AllStar container's namespace when it starts.  If the
    container is restarted, Docker builds a new namespace and the old one is
    left holding only loopback, so the relay keeps running but hears nothing
    (and its own loopback self-probe still succeeds).  A live container always
    has an interface besides loopback.
    """
    try:
        return not [name for _, name in socket.if_nameindex() if name != "lo"]
    except OSError:
        return False


def run_relay(args: argparse.Namespace) -> int:
    public = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    public.bind(("0.0.0.0", args.public_port))
    relay = ReflectorRelay(args.mode, public, ("127.0.0.1", args.reflector_port))
    kick = RelayAdmin(args.bridge, args.mode, relay)
    print(f"ASR {args.mode.upper()} reflector relay for {args.bridge}: public {args.public_port} "
          f"-> reflector 127.0.0.1:{args.reflector_port}", flush=True)
    last_published = 0.0
    selfcheck = SelfCheck(args.public_port)
    netns_check_at, netns_misses = 0.0, 0
    while True:
        now, wall = time.monotonic(), time.time()
        if now >= netns_check_at:
            netns_check_at = now + 5
            netns_misses = netns_misses + 1 if netns_lost() else 0
            if netns_misses >= 2:
                print(f"ASR relay {args.bridge}: the container network it joined is gone; "
                      "exiting so the service rejoins the current one", flush=True)
                return 70
        if selfcheck.due(now):
            print(f"ASR relay {args.bridge}: public port {args.public_port} is answered by another socket; "
                  "exiting so the service rebinds", flush=True)
            return 70
        if now - last_published >= 1:
            # Kick/Ban are offered only while the reflector is really there.
            kick.poll(healthy=port_listening(args.reflector_port))
            relay.drop_refused(wall)
            relay.expire(now)
            kick.publish_clients(wall, now)
            last_published = now
        else:
            kick.handle_requests()
        readable = [public] + [session.upstream for session in relay.sessions.values()]
        ready, _, _ = select.select(readable, [], [], 0.1)
        now = time.monotonic()
        for current in ready:
            if current is public:
                try:
                    packet, address = public.recvfrom(4096)
                except OSError:
                    continue
                if selfcheck.seen(packet):
                    continue
                relay.from_client(packet, address, now)
            else:
                session = next((item for item in relay.sessions.values() if item.upstream is current), None)
                if session is not None:
                    relay.from_reflector(session)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bridge", required=True)
    parser.add_argument("--mode", required=True, choices=("ysf", "p25", "nxdn", "m17", "dstar"))
    parser.add_argument("--relay", action="store_true", help="run as the reflector relay")
    for name in ("gateway-port", "mmdvm-port", "gateway-local", "mmdvm-local", "public-port", "reflector-port"):
        parser.add_argument(f"--{name}", type=int)
    args = parser.parse_args(argv)
    if args.relay:
        ports = [args.public_port, args.reflector_port]
        if args.mode == "dstar" or None in ports or len(set(ports)) != 2 or not all(1 <= port <= 65535 for port in ports):
            parser.error("the relay needs a YSF, P25, NXDN or M17 bridge and two distinct UDP ports")
        return run_relay(args)
    ports = [args.gateway_port, args.mmdvm_port, args.gateway_local, args.mmdvm_local]
    if args.mode == "m17" or None in ports or len(set(ports)) != 4 or not all(1024 <= port <= 65535 for port in ports):
        parser.error("the four relay ports must be distinct UDP ports from 1024 to 65535")
    return run(args)

if __name__ == "__main__":
    sys.exit(main())
