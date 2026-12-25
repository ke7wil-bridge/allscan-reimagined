#!/usr/bin/env python3
"""Read-only, repeatable Linux host resource qualification for ASR #567."""
from __future__ import annotations

import argparse
import json
import os
import statistics
import shutil
import subprocess
import sys
import time
from pathlib import Path


class QualificationError(RuntimeError):
    pass


def read_text(path: Path) -> str:
    # proc_root and comparison inputs can be supplied on the CLI. Refuse
    # symlinks so these reads cannot escape the selected filesystem tree.
    try:
        resolved = path.resolve(strict=True)
        if path.is_symlink() or resolved != path.absolute():
            raise QualificationError(f"refusing symlink input {path}")
        with resolved.open(encoding="utf-8") as handle:
            return handle.read()
    except OSError as exc:
        raise QualificationError(f"cannot read {path}: {exc.strerror}") from exc


def proc_stat(text: str) -> dict[str, int | list[int]]:
    result: dict[str, int | list[int]] = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] == "cpu" and len(fields) >= 5:
            result["cpu"] = [int(value) for value in fields[1:]]
        elif fields[0] in {"processes", "procs_running"} and len(fields) == 2:
            result[fields[0]] = int(fields[1])
    if "cpu" not in result or "processes" not in result:
        raise QualificationError("/proc/stat lacks cpu or process counters")
    return result


def cpu_percent(before: list[int], after: list[int]) -> float:
    if len(before) != len(after):
        raise QualificationError("CPU counter width changed during window")
    deltas = [new - old for old, new in zip(before, after)]
    if any(value < 0 for value in deltas) or sum(deltas) <= 0:
        raise QualificationError("CPU counters did not advance monotonically")
    idle = deltas[3] + (deltas[4] if len(deltas) > 4 else 0)
    return 100.0 * (sum(deltas) - idle) / sum(deltas)


def pressure(text: str) -> dict[str, float]:
    some = next((line for line in text.splitlines() if line.startswith("some ")), "")
    values = dict(field.split("=", 1) for field in some.split()[1:] if "=" in field)
    try:
        return {"avg60": float(values["avg60"]), "avg300": float(values["avg300"])}
    except (KeyError, ValueError) as exc:
        raise QualificationError("CPU pressure file lacks numeric some avg60/avg300") from exc


def cpu_stat(text: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 2:
            try:
                result[fields[0]] = int(fields[1])
            except ValueError:
                pass
    if "usage_usec" not in result:
        raise QualificationError("cgroup cpu.stat lacks usage_usec")
    return result


def delta(before: dict[str, int], after: dict[str, int], key: str) -> int:
    value = after.get(key, 0) - before.get(key, 0)
    if value < 0:
        raise QualificationError(f"cgroup counter {key} decreased")
    return value


def named_path(value: str) -> tuple[str, Path]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("expected NAME=/absolute/cgroup/path")
    name, raw = value.split("=", 1)
    path = Path(raw)
    if not name.replace("-", "_").isalnum() or not path.is_absolute():
        raise argparse.ArgumentTypeError("name must be simple and path must be absolute")
    return name, path


def sample(proc_root: Path) -> dict[str, object]:
    load = read_text(proc_root / "loadavg").split()
    if len(load) < 3:
        raise QualificationError("/proc/loadavg is invalid")
    return {
        "psi": pressure(read_text(proc_root / "pressure/cpu")),
        "load": [float(value) for value in load[:3]],
    }


def docker_events(duration: float) -> subprocess.Popen[str]:
    docker = shutil.which("docker", path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    if docker is None:
        raise QualificationError("docker CLI is required for exec-event counts")
    start = time.time()
    return subprocess.Popen(
        [docker, "events", "--since", f"{start:.3f}", "--until", f"{start + duration:.3f}",
         "--filter", "event=exec_create", "--format", "{{json .}}"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def finish_events(process: subprocess.Popen[str]) -> dict[str, object]:
    try:
        stdout, stderr = process.communicate(timeout=10)
    except subprocess.TimeoutExpired as exc:
        process.terminate()
        try:
            process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        raise QualificationError("docker events did not stop after the bounded window") from exc
    if process.returncode:
        message = stderr.strip().splitlines()[-1] if stderr.strip() else "docker events failed"
        raise QualificationError(message[:160])
    counts: dict[str, int] = {}
    total = 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise QualificationError("docker events returned invalid JSON") from exc
        attributes = event.get("Actor", {}).get("Attributes", {})
        name = str(attributes.get("name") or event.get("from") or "unknown")
        counts[name] = counts.get(name, 0) + 1
        total += 1
    return {"available": True, "count": total, "by_container": counts}


def collect_window(duration: float, interval: float, proc_root: Path,
                   cgroups: dict[str, Path], qa_slice: Path | None) -> dict[str, object]:
    stat_before = proc_stat(read_text(proc_root / "stat"))
    group_before = {name: cpu_stat(read_text(path / "cpu.stat")) for name, path in cgroups.items()}
    qa_before = cpu_stat(read_text(qa_slice / "cpu.stat")) if qa_slice else None
    events = docker_events(duration)
    try:
        started = time.monotonic()
        samples: list[dict[str, object]] = []
        while True:
            samples.append(sample(proc_root))
            remaining = duration - (time.monotonic() - started)
            if remaining <= 0:
                break
            time.sleep(min(interval, remaining))
        elapsed = time.monotonic() - started
        stat_after = proc_stat(read_text(proc_root / "stat"))
        group_after = {name: cpu_stat(read_text(path / "cpu.stat")) for name, path in cgroups.items()}
        qa_after = cpu_stat(read_text(qa_slice / "cpu.stat")) if qa_slice else None
        event_result = finish_events(events)
    except BaseException:
        if events.poll() is None:
            events.terminate()
            try:
                events.wait(timeout=2)
            except subprocess.TimeoutExpired:
                events.kill()
                events.wait()
        raise
    cpu = cpu_percent(stat_before["cpu"], stat_after["cpu"])  # type: ignore[arg-type]
    births = (int(stat_after["processes"]) - int(stat_before["processes"])) / elapsed
    if births < 0:
        raise QualificationError("process counter decreased")
    def series(section: str, index: int | str) -> list[float]:
        values = []
        for row in samples:
            source = row[section]
            values.append(float(source[index]))  # type: ignore[index]
        return values
    groups = {name: {"usage_usec": delta(group_before[name], group_after[name], "usage_usec"),
                     "cpu_percent_one_core": 100.0 * delta(group_before[name], group_after[name], "usage_usec") / (elapsed * 1_000_000)}
              for name in cgroups}
    qa = None
    if qa_before is not None and qa_after is not None:
        qa = {key: delta(qa_before, qa_after, key) for key in ("nr_throttled", "throttled_usec")}
    return {
        "elapsed_seconds": elapsed,
        "host_cpu_percent": cpu,
        "process_births_per_second": births,
        "load_mean": [statistics.fmean(series("load", i)) for i in range(3)],
        "psi_some_mean": {key: statistics.fmean(series("psi", key)) for key in ("avg60", "avg300")},
        "cgroups": groups,
        "qa_slice_throttling": qa,
        "docker_exec": event_result,
    }


def metric_summary(old_values: list[float], new_values: list[float]) -> dict[str, object]:
    old, new = statistics.median(old_values), statistics.median(new_values)
    return {"before_median": old, "before_range": [min(old_values), max(old_values)],
            "after_median": new, "after_range": [min(new_values), max(new_values)],
            "change_percent": None if old == 0 else 100.0 * (new - old) / old}


def comparison(before: dict[str, object], after: dict[str, object]) -> dict[str, object]:
    left, right = before.get("windows"), after.get("windows")
    if not isinstance(left, list) or not isinstance(right, list) or not left or len(left) != len(right):
        raise QualificationError("reports require the same nonzero window count")
    if before.get("boot_id") != after.get("boot_id"):
        raise QualificationError("reports are from different host boots")
    durations = [float(row["elapsed_seconds"]) for row in left + right]
    if max(durations) / min(durations) > 1.05:
        raise QualificationError("window durations differ by more than five percent")
    keys = ("host_cpu_percent", "process_births_per_second")
    metrics = {}
    for key in keys:
        metrics[key] = metric_summary([float(row[key]) for row in left],
                                      [float(row[key]) for row in right])
    for index, key in enumerate(("load1", "load5", "load15")):
        metrics[key] = metric_summary([float(row["load_mean"][index]) for row in left],
                                      [float(row["load_mean"][index]) for row in right])
    for key in ("avg60", "avg300"):
        metrics[f"psi_some_{key}"] = metric_summary(
            [float(row["psi_some_mean"][key]) for row in left],
            [float(row["psi_some_mean"][key]) for row in right])
    if all(row["docker_exec"].get("available") for row in left + right):
        metrics["docker_exec_count"] = metric_summary(
            [float(row["docker_exec"]["count"]) for row in left],
            [float(row["docker_exec"]["count"]) for row in right])
    group_names = set(left[0]["cgroups"])
    if any(set(row["cgroups"]) != group_names for row in left + right):
        raise QualificationError("cgroup names differ between windows")
    for name in sorted(group_names):
        metrics[f"cgroup_{name}_cpu_percent_one_core"] = metric_summary(
            [float(row["cgroups"][name]["cpu_percent_one_core"]) for row in left],
            [float(row["cgroups"][name]["cpu_percent_one_core"]) for row in right])
    if all(row["qa_slice_throttling"] is not None for row in left + right):
        for key in ("nr_throttled", "throttled_usec"):
            metrics[f"qa_slice_{key}"] = metric_summary(
                [float(row["qa_slice_throttling"][key]) for row in left],
                [float(row["qa_slice_throttling"][key]) for row in right])
    return {"schema": 1, "before": before.get("label"), "after": after.get("label"),
            "window_count": len(left), "metrics": metrics,
            "note": "Comparison is descriptive; operator must confirm comparable node and client activity."}


def write_new(path: Path, value: dict[str, object]) -> None:
    try:
        parent = path.parent.resolve(strict=True)
    except OSError as exc:
        raise QualificationError(f"invalid output parent {path.parent}: {exc.strerror}") from exc
    if path.is_symlink():
        raise QualificationError(f"refusing symlink output {path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(parent / path.name, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect")
    collect.add_argument("--label", required=True)
    collect.add_argument("--output", type=Path, required=True)
    collect.add_argument("--windows", type=int, default=3)
    collect.add_argument("--duration", type=float, default=15.0)
    collect.add_argument("--interval", type=float, default=1.0)
    collect.add_argument("--cgroup", action="append", required=True, type=named_path)
    collect.add_argument("--qa-slice", type=Path, required=True)
    collect.add_argument("--proc-root", type=Path, default=Path("/proc"), help=argparse.SUPPRESS)
    compare = commands.add_parser("compare")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    compare.add_argument("--output", type=Path, required=True)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "compare":
            before = json.loads(read_text(args.before)); after = json.loads(read_text(args.after))
            write_new(args.output, comparison(before, after))
            return 0
        if not (2 <= args.windows <= 10 and 5 <= args.duration <= 300 and 0.25 <= args.interval <= 5):
            raise QualificationError("windows must be 2-10, duration 5-300s and interval 0.25-5s")
        cgroups = dict(args.cgroup)
        if len(cgroups) != len(args.cgroup):
            raise QualificationError("cgroup names must be unique")
        report: dict[str, object] = {
            "schema": 1, "label": args.label, "created_epoch": int(time.time()),
            "boot_id": read_text(args.proc_root / "sys/kernel/random/boot_id").strip(),
            "requested_duration_seconds": args.duration, "windows": [],
        }
        for _ in range(args.windows):
            report["windows"].append(collect_window(args.duration, args.interval, args.proc_root,
                                                     cgroups, args.qa_slice))  # type: ignore[union-attr]
        write_new(args.output, report)
        return 0
    except (QualificationError, json.JSONDecodeError, FileExistsError,
            KeyError, TypeError, ValueError) as exc:
        print(f"resource qualification: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
