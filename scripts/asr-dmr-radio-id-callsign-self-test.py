#!/usr/bin/env python3
"""DMR talkers logged as bare radio IDs must resolve to callsigns (#224).

Managed DMR bridges ship a bridge-only DMRIds.dat that lists just the node
owner, so MMDVM logs every other station as a number. The status reader
resolves those IDs through the host's full, root-owned DMRIds.dat.
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("asr_bridge_status", ROOT / "scripts/asr_bridge_status.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RootOwned(type(Path())):
    """A temp file presented as root-owned, as /var/lib/mmdvm/DMRIds.dat is."""

    def lstat(self):  # type: ignore[override]
        real = super().lstat()
        return os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink, 0, 0,
                               real.st_size, int(real.st_atime), int(real.st_mtime), int(real.st_ctime)))


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


with tempfile.TemporaryDirectory() as tmp:
    # Keep all fixture lookups isolated from a real installed RadioID directory.
    module.RADIOID_REFRESH_ROOT = RootOwned(tmp) / "radioid"
    database = RootOwned(tmp) / "DMRIds.dat"
    database.write_text("3135475 KN4EWT Thomas\n3190684;KD9FSD;Chris\n3205161 N1YKT\n9999999 not-a-call\n",
                        encoding="utf-8")
    os.chmod(database, 0o644)
    check(module.radio_id_callsign("3135475", database) == "KN4EWT", "space-separated ID did not resolve")
    check(module.radio_id_callsign("3190684", database) == "KD9FSD", "semicolon-separated ID did not resolve")
    check(module.radio_id_callsign("1234567", database) == "", "unknown ID resolved to something")
    check(module.radio_id_callsign("9999999", database) == "", "invalid callsign was accepted")
    check(module.radio_id_callsign("KN4EWT", database) == "", "a callsign was treated as an ID")

    module._radio_id_cache.clear()
    os.chmod(database, 0o666)
    check(module.radio_id_callsign("3135475", database) == "", "a world-writable database was trusted")
    os.chmod(database, 0o644)

    # End to end: the MMDVM line carries a bare ID; the card shows the callsign.
    module._radio_id_cache.clear()
    module.RADIO_ID_PATH = database
    state = module.initial_activity_state()
    now = 2_000_000_000
    stamp = "M: 2033-05-18 03:33:20.000 "
    module.apply_activity_line(state, stamp + "DMR Slot 2, received network voice header from 3135475 to TG 42450",
                               "dmr", now)
    check(state.get("current_user") == "KN4EWT", f"DMR talker kept its radio ID: {state.get('current_user')!r}")
    module.apply_activity_line(state, stamp + "DMR Slot 2, received network voice header from N1YKT to TG 42450",
                               "dmr", now + 5)
    check(state.get("current_user") == "N1YKT", "an already-resolved callsign was changed")
    nxdn = RootOwned(tmp) / "NXDN.csv"
    p25 = RootOwned(tmp) / "P25Ids.dat"
    nxdn.write_text("RADIO_ID,CALLSIGN,NAME\n12345,N1YKT,Test\n54321,N0ABC,Test\n54321,N0XYZ,Conflict\n")
    p25.write_text("12345 N2ABC Test\n")
    database.write_text("12345 K1ABC Test\n")
    os.chmod(nxdn, 0o644)
    os.chmod(p25, 0o644)
    module.NXDN_ID_PATH = nxdn
    module.P25_ID_PATH = p25
    check(module.resolve_digital_identity("dmr", "12345") == "K1ABC", "DMR directory mismatch")
    check(module.resolve_digital_identity("nxdn", "12345") == "N1YKT", "NXDN directory mismatch")
    check(module.resolve_digital_identity("p25", "12345") == "N2ABC", "P25 directory mismatch")
    check(module.resolve_digital_identity("nxdn", "54321") == "54321", "ambiguous NXDN mapping guessed")
    check(module.resolve_digital_identity("nxdn", "17183") == "17183", "unknown NXDN identity lost")
    check(module.resolve_digital_identity("ysf", "12345") == "12345", "cross-mode identity invented")
    for mode in ("dmr", "nxdn", "p25", "ysf", "m17", "beacon", "echolink"):
        check(module.resolve_digital_identity(mode, "K2ABC/7") == "K2ABC/7", "native callsign changed")
    replacement = RootOwned(tmp) / "NXDN.new"
    replacement.write_text("RADIO_ID,CALLSIGN,NAME\n17183,N3ABC,Test\n")
    os.chmod(replacement, 0o644)
    replacement.replace(nxdn)
    check(module.resolve_digital_identity("nxdn", "17183") == "N3ABC", "negative cache did not refresh")
    check(module.resolve_digital_identity("nxdn", "12345") == "12345", "stale mapping retained")
    # Approved downloads are a separate resolver-only directory.
    refreshed = RootOwned(tmp) / "radioid"
    refreshed.mkdir()
    module.RADIOID_REFRESH_ROOT = refreshed
    check(module.resolve_digital_identity("dmr", "12345") == "K1ABC", "missing approved directory broke fallback")
    approved_dmr = refreshed / "DMRIds.dat"
    approved_dmr.write_text("12345 N4ABC\n")
    os.chmod(approved_dmr, 0o640)
    approved_nxdn = refreshed / "NXDN.csv"
    approved_nxdn.write_text("RADIO_ID,CALLSIGN\n17183,N3ABC\n")
    os.chmod(approved_nxdn, 0o640)
    check(module.resolve_digital_identity("dmr", "12345") == "N4ABC", "approved DMR directory not preferred")
    check(module.resolve_digital_identity("nxdn", "17183") == "N3ABC", "approved NXDN directory not preferred")
    check(module.resolve_digital_identity("p25", "12345") == "N2ABC", "RadioID changed separate P25 source")
    new_dmr = refreshed / "new.dat"
    new_dmr.write_text("23456 N4ABC\n")
    os.chmod(new_dmr, 0o640)
    new_dmr.replace(approved_dmr)
    check(module.resolve_digital_identity("dmr", "12345") == "12345", "miss in approved directory fell back to stale data")
    state = module.initial_activity_state()
    state.update(role="source", current_user="17183", last_source_user="17183",
                 active_start_epoch=1234, tx_events=[{"callsign":"17183","direction":"incoming","epoch":1230}])
    result = module.public_entry({"mode":"nxdn","node":"1005"}, state)
    check(result["current_user"] == "N3ABC" and result["active_start_epoch"] == 1234, "source identity or event clock lost")
    check(result["tx_events"][0]["callsign"] == "N3ABC" and state["tx_events"][0]["callsign"] == "17183", "history presentation altered source evidence")
    state["role"] = "relay"
    check(module.public_entry({"mode":"nxdn"}, state)["current_user"] == "", "relay promoted to talker")
print("Digital identity self-test: ok (mode isolation, ambiguous/unknown fallback, directory replacement, native identity, event clock, relay)")
