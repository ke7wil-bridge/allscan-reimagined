#!/usr/bin/env python3
"""Behavior checks for native ASL bans without touching Asterisk or live policy."""
import importlib.util
import json
import tempfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("asr_asl_ban", Path(__file__).with_name("asr-asl-ban.py"))
ban = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ban)


class FakeAMI:
    def __init__(self, ast=(), echo=()):
        self.ast = set(ast)
        self.echo = set(echo)
        self.calls = []
        self.channels = []

    def action(self, name, **fields):
        if name == "GetConfig":
            return {"Response": "Success", "Line-000000-000000": "deny=" + ",".join(sorted(self.echo))} if self.echo else {"Response": "Success"}
        if name == "ModuleLoad":
            assert fields == {"Module": "chan_echolink.so", "LoadType": "refresh"}
            self.calls.append(("refresh", "chan_echolink.so"))
            return {"Response": "Success", "Message": "Module unloaded and loaded."}
        if name == "ModuleCheck":
            return {"Response": "Success"}
        if name == "UpdateConfig":
            assert fields["Cat-000000"] == "el0"
            assert fields["Var-000000"] == "deny"
            if fields["Action-000000"] == "Delete":
                self.echo.clear()
            else:
                self.echo = set(fields["Value-000000"].split(",")) if fields["Value-000000"] else set()
            self.calls.append(("echo", tuple(sorted(self.echo))))
            return {"Response": "Success"}
        raise AssertionError(name)

    def command(self, value):
        self.calls.append(("command", value))
        if value == "core show channels concise":
            return "\n".join(self.channels)
        if value == "echolink dbdump":
            return "3000001|N0GLOBAL-L|192.0.2.10\n3000002|N0OTHER-R|192.0.2.11"
        if value.startswith("core show channel IAX2/web-2"):
            return "Caller ID Name: N0GLOBAL\nNODENUM=641890\nCALLSIGN=N0GLOBAL"
        if value.startswith("channel request hangup "):
            target = value.rsplit(" ", 1)[-1]
            self.channels = [line for line in self.channels if not line.startswith(target + "!")]
            return "Requested Hangup on channel " + target
        if value.startswith("database show denylist/"):
            return "\n".join("/denylist/641890/" + item + " : manual" for item in sorted(self.ast))
        if value.startswith("database put denylist/641890 "):
            self.ast.add(value.split()[3])
        if value.startswith("database del denylist/641890 "):
            self.ast.remove(value.split()[3])
        if value == "module show like chan_echolink.so":
            return "chan_echolink.so  Echolink Channel Driver  0  Running  extended"
        return "ok"


def run():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        ban.STATE = root / "state.json"
        ban.GLOBAL = root / "global-bans.list"
        ban.CONFIG = root / "config.json"
        ban.ASTDB_FILES = (root / "astdb.txt",)
        ban.EXTENSIONS = root / "no-extensions.conf"  # no web transceiver path
        ban.CONFIG.write_text(json.dumps({"node": "641890", "callsign": "N0OWNER", "bridges": [], "filteredStations": ["N0SERVICE"]}))
        ban.ASTDB_FILES[0].write_text("67098|N0GLOBAL|Global test node,|Test City\n")
        now = int(time.time())
        ban.GLOBAL.write_text("N0GLOBAL\nN0SERVICE\n")
        fake = FakeAMI(ast={"765432"}, echo={"N0MANUAL", "N0GLOBAL"})
        fake.channels = [
            "IAX2/remote-1!radio-secure!641890!1!Up!Rpt!641890!123456!Remote!",
            "IAX2/web-2!allstar-public!s!1!Up!Rpt!641890!0!!",
            "ECHOLINK/el0-3!radio-secure!641890!1!Up!Rpt!641890!3000456!N0LOCAL-L!",
            "IAX2/local-4!radio-secure!1001!1!Up!Rpt!1001!641890!Local!",
            "IAX2/geo-5!geo-admission!s!9!Up!Rpt!641890!67098!!!",
        ]
        state = {"version": 1, "bans": [
            {"kind": "node", "value": "123456", "createdAt": now, "expiresAt": now + 3600, "reason": "", "actor": "test"},
            {"kind": "echolink-call", "value": "N0LOCAL", "createdAt": now, "expiresAt": now + 3600, "reason": "", "actor": "test"},
        ], "ownedAst": [], "ownedEcho": []}
        result = ban.reconcile(state, fake, "641890")
        assert fake.ast == {"765432", "123456", "67098"}
        assert fake.echo == {"N0MANUAL", "N0GLOBAL", "N0GLOBAL-L", "N0LOCAL"}
        assert ban.read_state()["ownedEcho"] == ["N0GLOBAL-L", "N0LOCAL"]
        assert "765432" in result["externalAst"]
        assert "N0MANUAL" in result["externalEcho"]
        assert result["removed"] == 4
        assert len(fake.channels) == 1 and "local-4" in fake.channels[0]
        assert "N0GLOBAL" in result["externalEcho"]  # pre-existing manual rule
        assert "N0SERVICE" in result["unmappedGlobalRules"]
        assert "N0GLOBAL" not in fake.ast, "callsign was falsely written as an AllStar node deny key"

        # A syntactically valid global callsign with no ASTDB node mapping is
        # partial enforcement, never a verified AllStar ban.
        ban.GLOBAL.write_text("N0MISSING\n")
        missing = ban.reconcile(state, fake, "641890")
        assert "N0MISSING" in missing["unmappedGlobalRules"]
        assert "N0MISSING" in missing["unmappedAllStarCallsigns"]
        assert "N0MISSING" not in fake.ast

        # #291: stock ASL3 [allstar-public] (AllStarLink web transceiver) checks
        # denylist/<node>/<CALLSIGN>. A station that connects by callsign, with
        # no AllStar node, must get a callsign deny entry there.
        ban.EXTENSIONS = root / "extensions.conf"
        ban.EXTENSIONS.write_text(
            "[radio-secure]\nexten => _X.,1,NoOp()\n"
            "[allstar-public]\nexten => s,1,Ringing\n"
            " same => n(denylist),GotoIf(${DB_EXISTS(denylist/${NODENUM}/${CALLSIGN})}?:connect)\n"
            " same => n(connect),Rpt(${NODENUM},X)\n[other]\n")
        assert ban.web_transceiver_checks_callsign_denylist()
        ban.GLOBAL.write_text("N0MISSING\n")
        web = ban.reconcile(state, fake, "641890")
        assert "N0MISSING" in fake.ast, "callsign deny entry missing for the web transceiver path"
        assert "N0MISSING" not in web["unmappedGlobalRules"]
        assert "N0MISSING" in ban.read_state()["ownedAst"]
        ban.GLOBAL.write_text("")
        ban.reconcile(state, fake, "641890")
        assert "N0MISSING" not in fake.ast, "unban did not remove the owned callsign deny entry"
        # A commented-out check is not enforcement.
        ban.EXTENSIONS.write_text("[allstar-public]\n; GotoIf(${DB_EXISTS(denylist/${NODENUM}/${CALLSIGN})})\n")
        assert not ban.web_transceiver_checks_callsign_denylist()
        ban.EXTENSIONS = root / "no-extensions.conf"
        ban.GLOBAL.write_text("N0MISSING\n")

        # Expiry removes only ASR owned restrictions; manual entries remain.
        for item in state["bans"]:
            item["expiresAt"] = now - 1
        ban.GLOBAL.write_text("")
        ban.reconcile(state, fake, "641890")
        assert fake.ast == {"765432"}
        assert fake.echo == {"N0MANUAL", "N0GLOBAL"}
        assert ban.read_state()["bans"] == []
        assert ban.read_state()["ownedAst"] == []
        assert ban.read_state()["ownedEcho"] == []
        # A local rule remains effective after its overlapping global rule ends.
        state["bans"] = [{"kind": "echolink-call", "value": "N0OVERLAP", "createdAt": now,
                          "expiresAt": now + 3600, "reason": "", "actor": "test"}]
        ban.GLOBAL.write_text("N0OVERLAP\n")
        ban.reconcile(state, fake, "641890")
        ban.GLOBAL.write_text("")
        ban.reconcile(state, fake, "641890")
        assert "N0OVERLAP" in fake.echo
        state["bans"] = []
        ban.reconcile(state, fake, "641890")
        assert "N0OVERLAP" not in fake.echo
        assert ban.base_call("n0example-L") == "N0EXAMPLE"
        for candidate in (";evil", "12345", "N0CALL\nAction: Command"):
            try:
                ban.check_call(candidate)
            except ValueError:
                pass
            else:
                raise AssertionError("Unsafe callsign accepted: " + candidate)
        assert ban.check_node("641890") == "641890"
        try:
            ban.check_call("N0SERVICE")
        except ValueError as exc:
            assert "service and probe" in str(exc)
        else:
            raise AssertionError("Configured service callsign was accepted")
        # A busy EchoLink module leaves the update pending; a later list retries it.
        state["bans"] = [
            {"kind": "echolink-call", "value": "N0RETRY", "createdAt": now,
             "expiresAt": now + 3600, "reason": "", "actor": "test"},
            {"kind": "node", "value": "222222", "createdAt": now,
             "expiresAt": now + 3600, "reason": "", "actor": "test"},
        ]
        fake.channels = ["ECHOLINK/other-1!radio-secure!641890!1!Up!Rpt!641890!0!N0OTHER!"]
        pending = ban.reconcile(state, fake, "641890")
        assert "waits for current EchoLink users" in pending["pending"]["echolink"]
        assert "222222" in fake.ast, "EchoLink reload failure discarded an applied AllStar node ban"
        assert "N0RETRY" in fake.echo
        fake.channels = []
        ban.reconcile(state, fake, "641890")
        assert "N0RETRY" in ban.read_state()["appliedEcho"]
        assert ("refresh", "chan_echolink.so") in fake.calls

        # A node without chan_echolink (Phoenix) must still enforce AllStar
        # node bans; Asterisk rejects every EchoLink CLI command there.
        class NoEchoAMI(FakeAMI):
            def command(self, value):
                if value == "module show like chan_echolink.so":
                    self.calls.append(("command", value))
                    return "Module Description Use Count Status Support Level\n0 modules loaded"
                if value.startswith("echolink "):
                    raise RuntimeError("Asterisk rejected the requested operation.")
                return super().command(value)

            def action(self, name, **fields):
                if name in ("GetConfig", "UpdateConfig", "ModuleLoad", "ModuleCheck"):
                    raise AssertionError(f"EchoLink {name} used on a node without EchoLink")
                return super().action(name, **fields)

        ban.save_state({"version": 1, "bans": [], "ownedAst": [], "ownedEcho": [], "audit": []})
        state = ban.read_state()
        state["bans"] = [{"kind": "node", "value": "67098", "createdAt": now,
                          "expiresAt": now + 900, "reason": "", "actor": "test"}]
        noecho = NoEchoAMI()
        noecho.channels = ["IAX2/doug-1!radio-secure!641890!1!Up!Rpt!641890!67098!Doug!"]
        result = ban.reconcile(state, noecho, "641890")
        assert "67098" in noecho.ast, "AllStar node ban not applied without EchoLink"
        assert result["removed"] == 1 and not noecho.channels, "banned node was not disconnected"
        assert result["echolinkAvailable"] is False and result["pending"] == {}
        state = ban.read_state()
        state["bans"].append({"kind": "echolink-call", "value": "N0ECHO", "createdAt": now,
                              "expiresAt": now + 900, "reason": "", "actor": "test"})
        assert "not loaded" in ban.reconcile(state, noecho, "641890")["pending"]["echolink"]
        # #291 (KF8DRJ): a banned EchoLink station that is already connected is
        # listed by node number ("3" + EchoLink node) with no callsign. It must
        # still be dropped, and only that station.
        class EchoAMI(FakeAMI):
            def command(self, value):
                if value == "echolink dbdump":
                    return "452873|KF8DRJ|192.0.2.20\n9120|KF8DRJ-L|192.0.2.21\n777777|N0OTHER|192.0.2.22"
                return super().command(value)

        echo_fake = EchoAMI()
        echo_fake.channels = [
            "echolink/el0-13!radio-secure!641890!24!Up!Rpt!641890!3452873!!!3!543!!1795643698.26253",
            "echolink/el0-14!radio-secure!641890!24!Up!Rpt!641890!3009120!!!3!543!!1795643698.26254",
            "echolink/el0-15!radio-secure!641890!24!Up!Rpt!641890!3777777!!!3!543!!1795643698.26255",
        ]
        ids = ban.echolink_ids_for_calls(echo_fake, {"KF8DRJ"})
        assert ids == {"452873", "9120"}, ids
        removed = ban.disconnect_active(echo_fake, set(), {"KF8DRJ", "KF8DRJ-L"}, "641890", (), ids)
        assert removed == 2 and len(echo_fake.channels) == 1 and "3777777" in echo_fake.channels[0], echo_fake.channels
    print("ASL native ban policy self-test: ok")


if __name__ == "__main__":
    run()
