#!/usr/bin/env python3
"""The Zello egress fence must run inside the Asterisk container namespace on Docker nodes."""
import runpy
from pathlib import Path

egress = runpy.run_path(str(Path(__file__).with_name("asr-zello-egress.py")))
calls = []


class Result:
    stdout = '{"nftables":[]}'


egress["subprocess"].run = lambda argv, **kwargs: (calls.append(list(argv)), Result())[1]
NETNS = "/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py"
prefix = [NETNS, "--container", "allstarlink3", "--proc-root", "/proc", "--"]

assert egress["installed"]() is False
assert calls[-1][0] == "/usr/sbin/nft", "native nodes must call nft directly"
egress["use_container_namespace"](prefix)
egress["installed"]()
assert calls[-1] == [*prefix, "/usr/sbin/nft", "-j", "list", "tables"], calls[-1]
for bad in (["/bin/sh", "--"], [NETNS, "--container", "x"], [NETNS, "--container", "x", "y"], "x"):
    try:
        egress["use_container_namespace"](bad)
    except ValueError:
        continue
    raise AssertionError(f"accepted unsafe namespace prefix {bad!r}")
egress["use_container_namespace"]([])
egress["installed"]()
assert calls[-1][0] == "/usr/sbin/nft"
print("ASR Zello container egress self-test: ok")
