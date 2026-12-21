"""Offline tests only: no SSH, virsh, root, network, service or guest access."""
import contextlib
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import release_test as r


class SafetyTests(unittest.TestCase):
    def test_vm_and_ip_allowlist(self):
        inventory = " enp1s0 52:54:00:aa:bb:cc ipv4 192.168.122.10/24"
        self.assertEqual(r.verified_mac(r.DOMAINS[0], "192.168.122.10", inventory),
                         "52:54:00:aa:bb:cc")
        for domain, ip, table in [
            ("production", "192.168.122.10", inventory),
            (r.DOMAINS[0], "192.168.122.11", inventory),
            (r.DOMAINS[0], "127.0.0.1", inventory),
            (r.DOMAINS[0], "192.168.122.10", inventory + "\n" + inventory),
        ]:
            with self.subTest(domain=domain, ip=ip), self.assertRaises(r.Failure):
                r.verified_mac(domain, ip, table)
        for node in r.FORBIDDEN:
            with self.assertRaises(r.argparse.ArgumentTypeError):
                r.member_node(node)
        self.assertEqual(r.member_node("1999"), "1999")

    def test_package_hash_and_unsafe_members(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.tar.gz"
            def make(extra=None):
                with tarfile.open(path, "w:gz") as tar:
                    for name in ("install.sh", "VERSION", "SHA256SUMS"):
                        info = tarfile.TarInfo("asrplus-test-1/" + name)
                        info.size = 1
                        tar.addfile(info, io.BytesIO(b"x"))
                    if extra:
                        tar.addfile(extra)
                return hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertTrue(r.package_data(path, make()))
            with self.assertRaises(r.Failure):
                r.package_data(path, "0" * 64)
            for extra in (tarfile.TarInfo("asrplus-test-1/../../bad"),
                          tarfile.TarInfo("/absolute/path")):
                with self.assertRaises(r.Failure):
                    r.package_data(path, make(extra))
            link = tarfile.TarInfo("asrplus-test-1/link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc"
            with self.assertRaises(r.Failure):
                r.package_data(path, make(link))

    def test_enrollment_is_exact_and_never_written_to_report(self):
        code = "ASRPLUS-JOIN-1:fake_only"
        self.assertEqual(r.enrollment_code("  sudo asrplus approve " + code, "approve"), code)
        with self.assertRaises(r.Failure):
            r.enrollment_code("sudo asrplus approve " + code + "\nsudo asrplus approve " + code, "approve")
        results = r.Results()
        with patch.object(r.subprocess, "run", return_value=r.subprocess.CompletedProcess(
                ["synthetic"], 1, b"", code.encode())):
            results.step("join", lambda: r.call(["synthetic", code]), required=False)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            results.print()
        self.assertIn("FAIL", output.getvalue())
        self.assertNotIn(code, output.getvalue())

    def test_capacity_status_requires_real_live_enforcement(self):
        good = dict(phase="installed", message="", enforce=True, limit=1,
                    restartNeeded=False, live=dict(available=True, reconciled=True,
                    enforce=True, limit=1, connected=0, problem=""))
        self.assertTrue(r.enforced(good))
        for key, val in (("phase", "off"), ("message", "failed"),
                         ("restartNeeded", True), ("live", None), ("limit", 2)):
            self.assertFalse(r.enforced(dict(good, **{key: val})))
        for key, val in (("available", False), ("reconciled", False),
                         ("enforce", False), ("connected", 1), ("problem", "failed")):
            self.assertFalse(r.enforced(dict(good, live=dict(good["live"], **{key: val}))))

    def test_file_mode_failure_is_not_overwritten_by_cleanup_pass(self):
        results = r.Results()
        def bad_mode():
            raise r.Failure("command failed (exit 1)")
        with self.assertRaises(r.Failure):
            results.step("Asterisk file access (#695)", bad_mode)
        results.step("restored stock", lambda: None)
        self.assertEqual([row[1] for row in results.rows], ["FAIL", "PASS"])

    def test_guest_guard_fails_before_ssh_if_mapping_changes(self):
        inventory = "enp1s0 52:54:00:aa:bb:cc ipv4 192.168.122.10/24"
        with patch.object(r, "call", side_effect=[inventory, "running",
                inventory.replace("aa:bb:cc", "aa:bb:dd")]) as call:
            g = r.Guest(r.DOMAINS[0], "192.168.122.10", "josh", "641893", "fake")
            with self.assertRaises(r.Failure):
                g.run("true")
            self.assertEqual(call.call_count, 3)


if __name__ == "__main__":
    unittest.main()
