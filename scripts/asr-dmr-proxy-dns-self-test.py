#!/usr/bin/env python3
"""The DMR proxy must find its master when the system resolver is unreachable.

On Docker the service's resolver mapping disappears when the host rewrites its
resolver files at boot, leaving 127.0.0.53, which does not exist inside the
Asterisk container's network. The proxy then never logged in to TGIF, so Net
Bridge Disconnect and every mode change away from DMR failed.
"""
import importlib.util
import socket
import tempfile
import threading
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("dmr_proxy_dns_test", HERE.parent / "runtime/dmr/asr-tgif-dmr-proxy.py")
proxy = importlib.util.module_from_spec(spec); spec.loader.exec_module(proxy)

A = b"\0\1\0\1" + b"\0\0\0\x3c" + b"\0\4" + bytes([192, 0, 2, 7])
CNAME = b"\0\5\0\1" + b"\0\0\0\x3c" + b"\0\5" + b"\3net\0"


def serve(answers, change=lambda reply: reply):
    """One-shot loopback name server; answers use a compressed name."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0)); server.settimeout(5)
    def run():
        with server:
            query, client = server.recvfrom(512)
            reply = query[:2] + b"\x81\x80\0\1" + len(answers).to_bytes(2, "big") + b"\0\0\0\0" + query[12:]
            server.sendto(change(reply + b"".join(b"\xc0\x0c" + item for item in answers)), client)
    threading.Thread(target=run, daemon=True).start()
    return server.getsockname()[1]


def ask(answers, change=lambda reply: reply):
    return proxy.query_address("tgif.example", "127.0.0.1", serve(answers, change))


assert ask([A]) == "192.0.2.7"
assert ask([CNAME, A]) == "192.0.2.7"
assert ask([]) is None and ask([CNAME]) is None
assert ask([A], lambda r: bytes([r[0] ^ 1]) + r[1:]) is None              # another query's reply
assert ask([A], lambda r: r[:3] + b"\x83" + r[4:]) is None                # no such name
assert ask([A], lambda r: r.replace(b"tgif", b"evil")) is None            # another name
for length in (0, 5, 12, 30, 34, 40):
    assert ask([A], lambda r, n=length: r[:n]) is None                    # truncated

with tempfile.TemporaryDirectory() as tmp:
    live, stale = Path(tmp) / "live", Path(tmp) / "stale"
    live.write_text("# comment\nnameserver 198.51.100.1\nnameserver 2001:db8::1\n")
    stale.write_text("nameserver 127.0.0.53\noptions edns0\n")
    with mock.patch.object(proxy, "RESOLVER_FILES", (str(live), str(stale), tmp + "/missing")):
        assert proxy.upstream_nameservers() == ["198.51.100.1", "127.0.0.11"]
        live.write_text("nameserver 198.51.100.2\n")  # a rewritten file is noticed
        assert proxy.upstream_nameservers()[0] == "198.51.100.2"

failure = socket.gaierror(-3, "Temporary failure in name resolution")
asked = []
def answer(host, server):
    asked.append(server)
    if server == "198.51.100.1":
        raise TimeoutError
    return "127.0.0.1"
with mock.patch.object(proxy.socket, "getaddrinfo", side_effect=failure), \
        mock.patch.object(proxy, "upstream_nameservers", return_value=["198.51.100.1", "198.51.100.2"]):
    with mock.patch.object(proxy, "query_address", side_effect=answer), proxy.connect_tgif() as sock:
        assert sock.getpeername() == ("127.0.0.1", proxy.TGIF_PORT) and len(asked) == 2
    with mock.patch.object(proxy, "query_address", return_value=None):
        try:
            proxy.connect_tgif()
        except socket.gaierror as error:
            assert error is failure
        else:
            raise AssertionError("an unresolved master was accepted")
# A working system resolver is used as before, without extra queries.
with mock.patch.object(proxy, "query_address", side_effect=AssertionError("unexpected query")):
    assert proxy.resolve_host("127.0.0.1") == "127.0.0.1"
print("DMR proxy name lookup without the system resolver: PASS")
