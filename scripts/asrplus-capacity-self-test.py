#!/usr/bin/env python3
"""Offline aggregate capacity-schema and ASRPlus presentation checks."""
import importlib.util
import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "asrplus_status", ROOT / "scripts/asrplus-status.py")
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)


def definition(path, **changes):
    row = {"id": "phoenix", "name": "Phoenix Hub",
           "telemetryHub": "phoenix", "file": str(path),
           "staleAfterSeconds": 180, "expectedLimit": 60}
    row.update(changes)
    return row


def payload(**changes):
    row = {"schema": 1, "hub": "phoenix", "available": True,
           "observed_epoch": 1000, "runtime_generation": "boot-a",
           "sequence": 7, "limit": 60,
           "classes": {
               "ordinary": {"pending": 2, "established": 58},
               "whitelist": {"pending": 1, "established": 7},
               "infrastructure": {"pending": 0, "established": 3}},
           "rejections": {"capacity": 12, "security": 4}}
    row.update(changes)
    return row


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    source = root / "phoenix.json"
    source.write_text(json.dumps(payload()))
    report = status.read_capacity_telemetry(definition(source), 1010)
    assert report["available"] is True
    assert report["totals"] == {
        "ordinary": 60, "whitelist": 8, "infrastructure": 3,
        "physical": 71}
    assert report["ordinaryRemaining"] == 0
    assert report["physicalAboveOrdinaryLimit"] is True
    assert report["rejections"] == {"capacity": 12, "security": 4}

    source.write_text(json.dumps({"schema": 1, "hub": "phoenix",
                                  "available": False,
                                  "reason": "not_commissioned"}))
    unavailable = status.read_capacity_telemetry(definition(source), 1010)
    assert unavailable == {"id": "phoenix", "name": "Phoenix Hub",
                           "available": False, "reason": "not_commissioned"}
    assert "totals" not in unavailable

    malformed = (
        {**payload(), "stations": ["PRIVATE"]},
        {**payload(), "hub": "wrong"},
        {**payload(), "schema": True},
        {**payload(), "limit": True},
    )
    for row in malformed:
        source.write_text(json.dumps(row))
        result = status.read_capacity_telemetry(definition(source), 1010)
        assert result["available"] is False and "totals" not in result

    assert status.read_capacity_telemetry(
        definition(source, staleAfterSeconds="invalid"), 1010)["reason"] == "invalid"

    source.write_text(json.dumps(payload()).removesuffix("}") + ',"limit":61}')
    assert status.read_capacity_telemetry(definition(source), 1010)["reason"] == "invalid"

    source.write_text(json.dumps(payload(observed_epoch=700)))
    assert status.read_capacity_telemetry(definition(source), 1010)["reason"] == "stale"

    source.write_text(json.dumps(payload(limit=61)))
    assert status.read_capacity_telemetry(
        definition(source), 1010)["reason"] == "invalid"
    source.write_text(json.dumps(payload()))
    assert status.read_capacity_telemetry(
        definition(source, expectedLimit=None), 1010)["reason"] == "invalid"

    target = root / "target.json"
    target.write_text(json.dumps(payload()))
    source.unlink()
    source.symlink_to(target)
    assert status.read_capacity_telemetry(definition(source), 1010)["reason"] == "missing"

config = json.loads((ROOT / "ops/asrplus/asrplus.json").read_text())
assert [row["id"] for row in config["capacityHubs"]] == [
    "master", "phoenix", "uk", "kentucky", "texas"]
assert all(row["file"].startswith(
    "/var/lib/netoholics/reporting/admission-telemetry/")
    for row in config["capacityHubs"])
assert all(row["expectedLimit"] == 60 for row in config["capacityHubs"])

index = (ROOT / "ops/asrplus/index.php").read_text()
script = (ROOT / "ops/asrplus/asrplus.js").read_text()
unit = (ROOT / "ops/asrplus/asrplus-status.service").read_text()
assert 'id="capacity-grid"' in index and "function renderCapacity" in script
assert "Capacity data unavailable." in script
assert "capacityTelemetry" not in index
assert "/var/lib/netoholics/reporting/admission-telemetry" in unit
assert "fetch(" not in script[script.index("function renderCapacity"):
                              script.index("async function loadFavorites")]

print("ASRPlus aggregate capacity self-test: PASS")
