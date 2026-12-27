#!/usr/bin/env python3
"""Trusted Zello peer joins the Asterisk container namespace; runtime stays network-none."""
import asyncio
import os
from pathlib import Path
import runpy
import tempfile

m = runpy.run_path(str(Path(__file__).with_name("asr-zello-docker-pair.py")))
Pair = m["Pair"]
IMAGES = {"trusted": "sha256:" + "a" * 64, "runtime": "sha256:" + "b" * 64}
COMMANDS = {"trusted": ["/bin/false"], "runtime": ["/bin/false"]}
uid, gid = os.getuid() or 12345, os.getgid() or 12345
PUBLIC_TEST_IP = ".".join(("104", "18", "1", "1"))  # fixture address, never contacted


async def created(parent, **options):
    calls = []

    async def fake_docker(*args, **kwargs):
        calls.append(list(args))
        return 0, "c" * 64
    Pair.create.__globals__["docker"] = fake_docker
    pair = Pair(parent, IMAGES, COMMANDS, uid=uid, gid=gid, **options)
    pair.root = Path(parent) / "generation"
    for role in ("trusted", "runtime"):
        (pair.root / role).mkdir(parents=True)
    pair.token, pair.names, pair.ids = "t" * 20, {}, {}
    pair.trusted_addresses = [PUBLIC_TEST_IP]
    await pair.create("trusted")
    await pair.create("runtime")
    return pair, calls


def option(args, flag):
    return args[args.index(flag) + 1]


async def main():
    with tempfile.TemporaryDirectory(prefix="asr891-net-") as tmp:
        parent = Path(tmp) / "p"
        parent.mkdir(mode=0o700)
        pair, calls = await created(parent, trusted_container="allstarlink3")
        trusted, runtime = calls
        assert option(trusted, "--network") == "container:allstarlink3", trusted
        assert option(runtime, "--network") == "none", runtime
        assert "--add-host" not in trusted and "--add-host" not in runtime
        assert any(a.startswith("type=bind,src=") and a.endswith("/hosts,dst=/etc/hosts,readonly")
                   for a in trusted), trusted
        assert not any("/etc/hosts" in a for a in runtime)
        assert (pair.root / "hosts").read_text() == f"127.0.0.1 localhost\n{PUBLIC_TEST_IP} zello.io\n"
        parent2 = Path(tmp) / "q"
        parent2.mkdir(mode=0o700)
        pair, calls = await created(parent2, trusted_host_network=True)
        assert option(calls[0], "--network") == "host" and "--add-host" in calls[0]
        for bad in ("../x", "a b", "", "x;y", 5):
            try:
                Pair(parent, IMAGES, COMMANDS, uid=uid, gid=gid, trusted_container=bad)
            except ValueError:
                continue
            raise AssertionError(f"accepted container name {bad!r}")
        try:
            Pair(parent, IMAGES, COMMANDS, uid=uid, gid=gid, trusted_container="allstarlink3",
                 trusted_host_network=True)
        except ValueError:
            pass
        else:
            raise AssertionError("host and container networks both selected")
    manager = runpy.run_path(str(Path(__file__).with_name("asr-zello-service-manager.py")))
    base = {"schema": 1, "trustedImage": IMAGES["trusted"], "runtimeImage": IMAGES["runtime"],
            "uid": 4000, "gid": 4000}
    assert manager["validate"](dict(base)) == base
    assert manager["validate"]({**base, "asteriskContainer": "allstarlink3"})["asteriskContainer"] == "allstarlink3"
    for bad in ("", "../x", "a b", "x;y", 7, None):
        try:
            manager["validate"]({**base, "asteriskContainer": bad})
        except ValueError:
            continue
        raise AssertionError(f"manager accepted container {bad!r}")
    try:
        manager["validate"]({**base, "extra": 1})
    except ValueError:
        pass
    else:
        raise AssertionError("manager accepted an unknown key")
    assert manager["container_prefix"]("allstarlink3") == [
        "/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py",
        "--container", "allstarlink3", "--proc-root", "/proc", "--"]
    print("ASR Zello container network self-test: ok")

asyncio.run(main())
