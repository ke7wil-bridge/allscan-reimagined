import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("resource_qualification", HERE / "resource_qualification.py")
assert SPEC and SPEC.loader
r = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(r)


class ResourceQualificationTests(unittest.TestCase):
    def test_read_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.write_text("private", encoding="utf-8")
            link = root / "link"
            link.symlink_to(target)
            with self.assertRaises(r.QualificationError):
                r.read_text(link)

    def test_write_rejects_symlink_and_keeps_private_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.write_text("keep", encoding="utf-8")
            link = root / "link"
            link.symlink_to(target)
            with self.assertRaises(r.QualificationError):
                r.write_new(link, {"safe": True})
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

            output = root / "report.json"
            r.write_new(output, {"safe": True})
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), {"safe": True})
            self.assertEqual(os.stat(output).st_mode & 0o777, 0o600)

    def test_proc_cpu_and_pressure_parsing(self):
        before = r.proc_stat("cpu 100 0 100 800 0 0 0 0\nprocesses 1000\nprocs_running 2\n")
        after = r.proc_stat("cpu 150 0 150 900 0 0 0 0\nprocesses 1120\nprocs_running 3\n")
        self.assertAlmostEqual(r.cpu_percent(before["cpu"], after["cpu"]), 50.0)
        self.assertEqual(r.pressure("some avg10=1.0 avg60=2.5 avg300=3.5 total=4\nfull avg10=0 avg60=0 avg300=0 total=0\n"),
                         {"avg60": 2.5, "avg300": 3.5})

    def test_cgroup_delta_and_input_rejection(self):
        old = r.cpu_stat("usage_usec 100\nnr_throttled 2\nthrottled_usec 10\n")
        new = r.cpu_stat("usage_usec 250\nnr_throttled 5\nthrottled_usec 40\n")
        self.assertEqual(r.delta(old, new, "usage_usec"), 150)
        with self.assertRaises(r.QualificationError):
            r.delta(new, old, "usage_usec")
        with self.assertRaises(Exception):
            r.named_path("bad=relative")

    def test_comparison_requires_matched_windows_and_boot(self):
        def report(label, values, boot="same"):
            return {"label": label, "boot_id": boot, "windows": [
                {"elapsed_seconds": 15.0, "host_cpu_percent": value,
                 "process_births_per_second": value * 10,
                 "load_mean": [value, value / 2, value / 4],
                 "psi_some_mean": {"avg60": value / 2, "avg300": value / 4},
                 "docker_exec": {"available": True, "count": value},
                 "cgroups": {"broker": {"cpu_percent_one_core": value / 3}},
                 "qa_slice_throttling": {"nr_throttled": value, "throttled_usec": value * 2}}
                for value in values]}
        result = r.comparison(report("before", [60, 62]), report("after", [30, 32]))
        self.assertEqual(result["window_count"], 2)
        self.assertAlmostEqual(result["metrics"]["host_cpu_percent"]["change_percent"], -49.1803278688)
        self.assertEqual(result["metrics"]["host_cpu_percent"]["before_range"], [60.0, 62.0])
        self.assertIn("cgroup_broker_cpu_percent_one_core", result["metrics"])
        self.assertIn("qa_slice_nr_throttled", result["metrics"])
        with self.assertRaises(r.QualificationError):
            r.comparison(report("before", [1, 2]), report("after", [1], "same"))
        with self.assertRaises(r.QualificationError):
            r.comparison(report("before", [1, 2]), report("after", [1, 2], "new"))


if __name__ == "__main__":
    unittest.main()
