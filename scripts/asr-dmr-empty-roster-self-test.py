#!/usr/bin/env python3
"""DMR proxy publishes an empty roster at start so a reboot is not a collector failure."""
import importlib.util, json, os, pathlib, sys, tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory() as tmp:
    roster = pathlib.Path(tmp) / "run" / "dmr-clients.json"
    os.environ["DMR_ROSTER_FILE"] = str(roster)
    spec = importlib.util.spec_from_file_location("proxy", ROOT / "runtime/dmr/asr-tgif-dmr-proxy.py")
    proxy = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = proxy
    spec.loader.exec_module(proxy)
    proxy.ensure_empty_roster()
    data = json.loads(roster.read_text())
    assert data["clients"] == [] and data["_asr_meta"]["clients"] == {"kind": "current", "mode": "dmr"}, data
    roster.write_text('{"clients":[{"dmrid":"1"}]}')
    proxy.ensure_empty_roster()
    assert json.loads(roster.read_text())["clients"] == [{"dmrid": "1"}], "must never overwrite a live roster"
print("dmr empty roster self-test ok")
