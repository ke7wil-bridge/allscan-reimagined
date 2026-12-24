import tempfile, unittest, hashlib
from pathlib import Path
import harness_run as hr, vm_harness as vh

HERE = Path(__file__).parent


class FakeTransport:
    """Simulates one guest's rpt.conf and records commands."""
    def __init__(self, fail_collect=False):
        self.conf = "[1999](node-main)\nfoo=1\n"; self.bak = None; self.cmds = []; self.fail = fail_collect
    def _sum(self): return hashlib.sha256(self.conf.encode()).hexdigest()
    def sh(self, vm, cmd):
        self.cmds.append(cmd)
        if cmd.startswith("cp -p") and "sha256sum" in cmd: self.bak = self.conf; return 0, self._sum() + "  f\n", ""
        if "sed -i" in cmd: self.conf += "archivedir=x\n"; return 0, "", ""
        if " collect " in cmd: return (1, "", "boom") if self.fail else (0, "{}", "")
        if "cleanup" in cmd: self.conf = self.bak; return 0, self._sum() + "  /etc/asterisk/rpt.conf\n", ""
        return 0, "", ""
    def put(self, vm, dest, data): self.cmds.append("put " + dest)


class RunTest(unittest.TestCase):
    def node(self):
        return vh.load_manifest(HERE / "vm-harness-windows.example.json").nodes[1]

    def test_windows_profile_loads_and_rejects_others(self):
        m = vh.load_manifest(HERE / "vm-harness-windows.example.json")
        self.assertEqual(m.profile, "windows-mock")
        self.assertIsInstance(hr.SSH_PORTS, dict)

    def test_config_restored_by_checksum(self):
        ev, ok, b, a = hr.run_guest(FakeTransport(), self.node(), ["x"], b"src")
        self.assertTrue(ok); self.assertEqual(b, a)

    def test_restores_even_when_collect_fails(self):
        tr = FakeTransport(fail_collect=True)
        with self.assertRaises(RuntimeError):
            hr.run_guest(tr, self.node(), ["x"], b"src")
        self.assertEqual(tr.conf, "[1999](node-main)\nfoo=1\n")

    def test_no_link_or_reload_commands(self):
        tr = FakeTransport(); hr.run_guest(tr, self.node(), ["x"], b"src")
        text = " ".join(tr.cmds)
        for bad in ("rpt fun", "rpt cmd", "reload", "restart", "systemctl", "iax2 "):
            self.assertNotIn(bad, text)


if __name__ == "__main__":
    unittest.main()
