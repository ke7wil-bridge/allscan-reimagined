#!/usr/bin/env python3
"""Configured hubs must use current database identity, not stale snapshot labels."""
import importlib.util
import json
from pathlib import Path
import tempfile

path = Path(__file__).with_name("asrplus-status.py")
spec = importlib.util.spec_from_file_location("asrplus_status", path)
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)
now = 1000
labels = {"674984": "KN4EWT Netoholics Texas Hub Mineral Wells, Texas",
          "674985": "UK Hub", "674982": "Master Hub", "641894": "Arizona Hub",
          "674980": "Kentucky Hub", "900999": "Future Hub",
          "900123": "Ordinary database label", "1001": "DMR bridge"}
rows = [{"node": n, "label": "Netoholics D-Star Bridge" if n == "674984" else "Snapshot label",
         "direction": "IN", "mode": "T"} for n in labels]
with tempfile.TemporaryDirectory() as directory:
    p = Path(directory) / "status.json"
    p.write_text(json.dumps({"generated_epoch": now, "talker_authority": "asr",
        "talker_source_epoch": now, "connection_status": {"nodes": rows}}))
    cfg = {"id": "other-hub", "node": "900001", "statusFile": str(p)}
    hub_nodes = set(labels) - {"900123", "1001"}
    hub = status.build_hub(cfg, {}, labels, {}, now, hub_nodes=hub_nodes)
    actual = {r["node"]: r["label"] for r in hub["connections"]}
    for n in hub_nodes:
        assert actual[n] == labels[n], (n, actual[n])
    assert actual["900123"] == "Snapshot label"
    assert actual["1001"] == labels["1001"]
print("Configured hub label precedence PASS")
