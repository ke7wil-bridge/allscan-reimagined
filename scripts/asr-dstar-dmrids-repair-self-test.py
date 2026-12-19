#!/usr/bin/env python3
"""Host reapply repairs a D-Star DMRIds.dat that maps the callsign to the repeater ID (#638)."""
import importlib.util, os, tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("hostinstall", Path(__file__).with_name("asr-container-host-install.py"))
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
uid = os.getuid()
with tempfile.TemporaryDirectory() as d:
    f = Path(d) / "DMRIds.dat"
    f.write_text("1 KE7WIL\n101 KE7WIL\n")
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid) is True
    assert f.read_text() == "1 KE7WIL\n", f.read_text()
    assert (Path(d) / "DMRIds.dat.bak-dstar-fix").read_text() == "1 KE7WIL\n101 KE7WIL\n"
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid) is False  # already fixed, idempotent
    f.write_text("5 N0CALL\n7 OTHER\n")
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid) is False  # unrelated file untouched
    assert f.read_text() == "5 N0CALL\n7 OTHER\n"
    f.write_text("1 KE7WIL\n101 KE7WIL\n")
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid + 1) is False  # not root-owned
    assert mod.repair_dstar_dmrids(Path(d) / "missing", restart=False, owner_uid=uid) is False
print("D-Star DMRIds repair self-test: PASS")
