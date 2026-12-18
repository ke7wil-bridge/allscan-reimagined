#!/usr/bin/env python3
"""Updates refresh each installed DMR bridge's TGIF proxy copy (Beta 8.9.6.1)."""
import importlib.util, os, pathlib, sys, tempfile
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("host_install", HERE / "asr-container-host-install.py")
host = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = host
spec.loader.exec_module(host)

with tempfile.TemporaryDirectory() as tmp, mock.patch.object(os, "chown"):
    root = pathlib.Path(tmp) / "bridges"
    source = pathlib.Path(tmp) / "proxy.py"
    source.write_bytes(b"new proxy\n")
    stale = root / "dmr_tgif_net" / "mmdvm" / "asr-tgif-dmr-proxy.py"
    current = root / "dmr_1001" / "mmdvm" / "asr-tgif-dmr-proxy.py"
    for path, data in ((stale, b"old proxy\n"), (current, b"new proxy\n")):
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        path.chmod(0o750)
    (root / "zello" / "runtime").mkdir(parents=True)  # bridges without a proxy are left alone
    elsewhere = pathlib.Path(tmp) / "elsewhere.py"
    elsewhere.write_bytes(b"not ours\n")
    linked = root / "dmr_link" / "mmdvm"
    linked.mkdir(parents=True)
    (linked / "asr-tgif-dmr-proxy.py").symlink_to(elsewhere)

    assert host.refresh_dmr_bridge_proxies(root, source) == ["dmr_tgif_net"]
    assert stale.read_bytes() == b"new proxy\n"
    assert stale.stat().st_mode & 0o7777 == 0o750, oct(stale.stat().st_mode)
    assert elsewhere.read_bytes() == b"not ours\n", "a planted link must never be written through"
    assert not (root / "zello" / "mmdvm").exists()
    assert host.refresh_dmr_bridge_proxies(root, source) == [], "second run must be a no-op"
    assert host.refresh_dmr_bridge_proxies(pathlib.Path(tmp) / "missing", source) == []

reapply = (HERE / "asr-reapply.sh").read_text()
assert "/opt/allscan-reimagined-bridges/*/mmdvm/asr-tgif-dmr-proxy.py" in reapply
assert 'try-restart "asr-dmr-mmdvm-$proxy_bridge.service"' in reapply
print("DMR proxy refresh self-test: PASS")
