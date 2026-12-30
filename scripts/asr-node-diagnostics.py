#!/usr/bin/env python3
"""ASR node resource flight recorder and evidence-based recovery guard."""
from __future__ import annotations
import argparse, gzip, json, os, re, subprocess, time
from pathlib import Path

STATE_DIR = Path(os.getenv("ASR_DIAG_STATE_DIR", "/var/lib/allscan-reimagined/diagnostics"))
RUNTIME_DIR = Path(os.getenv("ASR_DIAG_RUNTIME_DIR", "/run/allscan-reimagined"))
LOG = STATE_DIR / "flight-recorder.jsonl"
STATUS = RUNTIME_DIR / "node-diagnostics.json"
STATE = STATE_DIR / "recovery-state.json"
ROTATE_BYTES = 512 * 1024
TOTAL_CAP_BYTES = 4_500_000
KEEP_SECONDS = 48 * 3600
LOW_RAM_KB = 192 * 1024
CRITICAL_RAM_KB = 128 * 1024
SWAP_RISE_KB = 32 * 1024
COOLDOWN = 30 * 60
REPEAT_REQUIRED = 3
PROTECTED = re.compile(r"(?i)(asterisk|asl3|app_rpt)")
SECRET = re.compile(r"(?i)\b(password|passwd|token|cookie|authorization|secret|tgif)\b\s*[:=]\s*([^\s,;]+)")
RECOVERABLE = {"apache2.service", "connected-clients-daemon.service"}
# IAX2/app_rpt stall signature (issue #185). During the 2026-11-13 net,
# Asterisk froze for 10-25 s: dozens of channels resynced their jitter
# buffers in the same second, the iax2_transmit taskprocessor hit its
# high-water mark, peers hit "Max retries", and torn-down calls produced a
# flood of "Silently dropping frame" lines. Thresholds are per 5-minute window.
STALL_WINDOW = 300
STALL_JB_BURST = 10          # jitter-buffer resyncs logged within one second
STALL_TXQ_HITS = 3           # iax2_transmit high-water warnings
STALL_DROPPED_FRAMES = 1000  # frames for calls Asterisk already destroyed
STALL_MAX_RETRIES = 20       # IAX2 "Max retries exceeded"

def sanitize_text(value: str) -> str:
    return SECRET.sub(lambda m: f"{m.group(1)}=[REDACTED]", value)[:240]

def atomic(path: Path, payload: dict, mode=0o640):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    os.chmod(tmp, mode); os.replace(tmp, path)

def meminfo(path=Path("/proc/meminfo")):
    vals = {}
    for line in path.read_text().splitlines():
        k, v = line.split(":", 1); vals[k] = int(v.strip().split()[0])
    return vals

def pss(pid: str):
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text(errors="ignore").splitlines():
            if line.startswith("Pss:"): return int(line.split()[1])
    except (OSError, ValueError): pass
    return 0

def processes():
    rows = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit(): continue
        try:
            name = (entry / "comm").read_text().strip()[:48]
            rows.append({"pid": int(entry.name), "name": name, "pssKb": pss(entry.name)})
        except OSError: pass
    return sorted(rows, key=lambda r: r["pssKb"], reverse=True)

def aggregate(rows):
    totals = {}
    for row in rows: totals[row["name"]] = totals.get(row["name"], 0) + row["pssKb"]
    return sorted(({"name": n, "pssKb": p} for n, p in totals.items()), key=lambda r: r["pssKb"], reverse=True)

def load_json(path: Path):
    try: return json.loads(path.read_text())
    except (OSError, ValueError): return {}

def rotate(now=None):
    now = int(now or time.time())
    if LOG.exists() and LOG.stat().st_size >= ROTATE_BYTES:
        target = STATE_DIR / f"flight-recorder-{now}.jsonl.gz"
        with LOG.open("rb") as src, gzip.open(target, "wb", compresslevel=9) as dst:
            while True:
                chunk = src.read(65536)
                if not chunk: break
                dst.write(chunk)
        os.chmod(target, 0o640); LOG.unlink(missing_ok=True)
    archives = sorted(STATE_DIR.glob("flight-recorder-*.jsonl.gz"), key=lambda p: p.stat().st_mtime)
    for path in list(archives):
        if now - int(path.stat().st_mtime) > KEEP_SECONDS:
            path.unlink(missing_ok=True); archives.remove(path)
    def total(): return (LOG.stat().st_size if LOG.exists() else 0) + sum(p.stat().st_size for p in archives if p.exists())
    while archives and total() > TOTAL_CAP_BYTES:
        archives.pop(0).unlink(missing_ok=True)

def warning_for(sample, state):
    warnings = []
    if sample["memAvailableKb"] < LOW_RAM_KB: warnings.append("Available RAM is low.")
    previous = int(state.get("lastSwapUsedKb", sample["swapUsedKb"]))
    rising = sample["swapUsedKb"] - previous >= SWAP_RISE_KB
    state["swapRiseCount"] = int(state.get("swapRiseCount", 0)) + 1 if rising else 0
    state["lastSwapUsedKb"] = sample["swapUsedKb"]
    if state["swapRiseCount"] >= 2: warnings.append("Swap use is rising across repeated samples.")
    return warnings

CONFIG = Path(os.getenv("ASR_RUNTIME_CONFIG_PATH", "/etc/allscan-reimagined/config.json"))

def local_node():
    try: node = str(json.loads(CONFIG.read_text()).get("node", ""))
    except (OSError, ValueError, AttributeError): return ""
    return node if re.fullmatch(r"\d{3,10}", node) else ""

def node_loaded(node, runner=subprocess.run):
    """True/False: does Asterisk list this node as loaded; None when unknown
    (Asterisk not answering, so other checks own that failure)."""
    container = os.getenv("ASR_ASTERISK_LOG_CONTAINER", "").strip()
    if container and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", container): return None
    cmd = (["/usr/bin/docker", "exec", container] if container else []) + ["asterisk", "-rx", "rpt localnodes"]
    try: r = runner(cmd, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired): return None
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or "Unable to connect" in out: return None
    return node in {line.strip() for line in (r.stdout or "").splitlines()}

def node_unloaded_warning(state, node=None, loaded=None):
    """Warn only after two failing checks in a row, so a normal startup or a
    quick restart never raises it. Asterisk running without the node loaded
    means no connections and no audio (seen after a boot-order race)."""
    node = local_node() if node is None else node
    if not node: state["nodeUnloadedCount"] = 0; return None
    loaded = node_loaded(node) if loaded is None else loaded
    if loaded is not False: state["nodeUnloadedCount"] = 0; return None
    state["nodeUnloadedCount"] = int(state.get("nodeUnloadedCount", 0)) + 1
    if state["nodeUnloadedCount"] < 2: return None
    return f"Your node ({node}) is not loaded in the radio software, so it cannot connect or hear anyone. Restarting Asterisk usually fixes this."

def offender(rows):
    eligible = [r for r in aggregate(rows) if not PROTECTED.search(r["name"]) and r["pssKb"] >= 96 * 1024]
    return eligible[0] if eligible else None

def service_for(row):
    name = row.get("name", "")
    if re.match(r"^(apache2|httpd)$", name): return "apache2.service"
    if name == "connected-clients-daemon": return "connected-clients-daemon.service"
    return ""

def recover(sample, rows, state, runner=subprocess.run, sleeper=time.sleep):
    off = offender(rows); unit = service_for(off or {})
    counts = state.setdefault("counts", {})
    stressed = sample["memAvailableKb"] < CRITICAL_RAM_KB and bool(unit)
    for key in list(counts):
        if key != unit: counts[key] = 0
    if unit: counts[unit] = counts.get(unit, 0) + 1 if stressed else 0
    if not stressed or counts.get(unit, 0) < REPEAT_REQUIRED or unit not in RECOVERABLE: return None
    last = int(state.setdefault("lastRecovery", {}).get(unit, 0))
    if sample["epoch"] - last < COOLDOWN: return None
    result = runner(["systemctl", "try-restart", unit], capture_output=True, text=True, timeout=20)
    sleeper(2)
    active = runner(["systemctl", "is-active", "--quiet", unit], timeout=10).returncode == 0
    state["lastRecovery"][unit] = sample["epoch"]; counts[unit] = 0
    return {"unit": unit, "reason": "repeated measured PSS pressure", "beforePssKb": off["pssKb"],
            "restartExit": result.returncode, "serviceReady": active, "endToEndAudioConfirmed": False}

# Native log cursor: bounded per invocation; state survives minute-spaced runs.
# Explicit test state directory enables isolated regression without production writes.
LOG_READ_LIMIT = 262144
# Keep the small initial tail; only a known cursor can use the larger bounded
# catch-up budget. A warning storm is represented by counts, not raw lines.
LOG_CATCHUP_LIMIT = 2 * 1024 * 1024
LOG_HISTORY_LIMIT = 12000
LOG_SIGNALS = (
    ("Resyncing the jb", "jbResyncs"),
    ("iax2_transmit' queue reached", "transmitQueueHighWater"),
    ("Silently dropping frame without existent call number", "droppedFrames"),
    ("Max retries exceeded to host", "maxRetries"),
    ("Log queue threshold", "loggerDiscards"),
)
LOG_STAMP = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+\]")
LOG_VOICE = re.compile(r"Exceptionally long voice queue length \((\d+) voice / \d+ total\) queuing to ([-\w/]+);\d+")

def compact_log_history(previous, lines, now, source_tz):
    import datetime
    groups = {}
    late = {"counts": {}, "first": None, "last": None}
    tz = os.getenv("ASR_ASTERISK_LOG_TZ", "").strip().lower() or source_tz
    stamps = {}
    def stamp(line):
        match = LOG_STAMP.match(line)
        if not match: return None
        key = match[1]
        if key not in stamps:
            try:
                dt = datetime.datetime.fromisoformat(key)
                if tz == "utc": dt = dt.replace(tzinfo=datetime.timezone.utc)
                stamps[key] = dt.timestamp()
            except ValueError: stamps[key] = None
        return stamps[key]
    def classify(line):
        for needle, kind in LOG_SIGNALS:
            if needle in line:
                if kind == "loggerDiscards" and "Discarding new messages" not in line: return None
                return kind, ""
        match = LOG_VOICE.search(line)
        return ("voiceQueue", (match[2], int(match[1]))) if match else None
    def add(epoch, line, count, newly_read):
        signal = classify(line)
        if signal is None or epoch is None or epoch > now: return
        kind, detail = signal
        if now - epoch > STALL_WINDOW:
            if newly_read:
                late["counts"][kind] = late["counts"].get(kind, 0) + count
                late["first"] = epoch if late["first"] is None else min(late["first"], epoch)
                late["last"] = epoch if late["last"] is None else max(late["last"], epoch)
            return
        key = (epoch, kind, detail)
        if key in groups: groups[key][2] += count
        else: groups[key] = [epoch, line[:350], count]
    # Accept the previous two-element cursor schema without replaying warnings.
    for row in previous:
        if not isinstance(row, list) or len(row) not in (2, 3): continue
        if not isinstance(row[0], (int, float)) or not isinstance(row[1], str): continue
        count = row[2] if len(row) == 3 else 1
        if isinstance(count, int) and count > 0: add(row[0], row[1], count, False)
    for line in lines:
        if not any(needle in line for needle, _ in LOG_SIGNALS) and "Exceptionally long voice queue length" not in line: continue
        add(stamp(line), line, 1, True)
    history = sorted(groups.values(), key=lambda row: row[0])
    capped = len(history) > LOG_HISTORY_LIMIT
    return history[-LOG_HISTORY_LIMIT:], late, capped

def history_rows(history):
    return [(row[1], row[2]) for row in history]

def log_coverage(backlog, gap, late, capped):
    result = {"backlogBytes": backlog, "monitoringGap": gap,
              "coverageLimited": bool(backlog or gap or capped),
              "lateSignals": late}
    if capped:
        result["monitoringGap"] = (gap + "; " if gap else "") + "rolling signal groups capped; warning counts may be incomplete"
    return result

def read_incremental_log(path, now):
    import hashlib, fcntl
    configured = os.getenv("ASR_ASTERISK_CURSOR_DIR")
    # Custom log paths in existing offline tests retain their stateless behavior.
    default = Path(os.getenv("ASR_ASTERISK_LOG_PATH", "/var/log/asterisk/messages.log"))
    if configured is None and path != default:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - LOG_READ_LIMIT))
            if fh.tell(): fh.readline()
            return fh.read().decode("utf-8", "replace").splitlines(), {}
    directory = Path(configured) if configured else STATE_DIR
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(str(path).encode()).hexdigest()[:16]
    state_path = directory / ("asterisk-cursor-" + key + ".json")
    lock_path = directory / ("asterisk-cursor-" + key + ".lock")
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_json(state_path)
        with path.open("rb") as fh:
            stat = os.fstat(fh.fileno())
            identity = [stat.st_dev, stat.st_ino]
            offset = int(state.get("offset", 0))
            gap = ""
            rotated_bytes = 0
            if state.get("identity") != identity:
                if state.get("identity"):
                    gap = "log rotated; unread records may be missing"
                    # Read remaining bytes from the previous inode when the
                    # conventional rename-rotation file is still available.
                    rotated = path.with_name(path.name + ".1")
                    try:
                        with rotated.open("rb") as old:
                            old_stat = os.fstat(old.fileno())
                            unread = old_stat.st_size - offset
                            if [old_stat.st_dev, old_stat.st_ino] == state["identity"] and 0 <= unread <= LOG_CATCHUP_LIMIT:
                                old.seek(offset)
                                tail = old.read(unread)
                                tail_end = tail.rfind(bytes([10])) + 1
                                rotated_bytes = len(tail)
                                if tail_end == len(tail) == unread:
                                    state["rotationTail"] = tail.decode("utf-8", "replace").splitlines()
                                    gap = ""
                    except OSError:
                        pass
                offset = max(0, stat.st_size - LOG_READ_LIMIT) if not state else 0
                if not state and offset:
                    gap = "initial tail only; older log records not examined"
            elif offset > stat.st_size:
                gap = "log truncated; unread records may be missing"
                offset = 0
            elif offset and state.get("checkpoint"):
                # Verify the last committed bytes; detects copytruncate followed
                # by regrowth beyond the old offset (size checks cannot).
                start = max(0, offset - 128)
                fh.seek(start)
                fingerprint = hashlib.sha256(fh.read(offset - start)).hexdigest()
                if fingerprint != state["checkpoint"]:
                    gap = "log checkpoint rewritten; possible copytruncate"
                    offset = 0
            if offset and not state.get("identity"):
                # First-run tail starts in the middle of an arbitrary record.
                fh.seek(offset - 1)
                if fh.read(1) != bytes([10]):
                    # Do not use an unbounded readline on an oversized line.
                    skipped = fh.readline(LOG_READ_LIMIT)
                    offset = fh.tell()
                    if not skipped.endswith(bytes([10])):
                        gap = "initial tail contained an oversized partial record"
            fh.seek(offset)
            budget = (LOG_CATCHUP_LIMIT if state else LOG_READ_LIMIT) - rotated_bytes
            data = fh.read(budget)
            # Advance only past complete newline-terminated records.
            complete = data.rfind(b"\n") + 1
            if complete == 0 and budget > 0 and len(data) == budget and not rotated_bytes:
                # Pathological oversized line: advance with an explicit gap.
                complete = len(data)
                gap = "oversized log record skipped"
            lines = state.pop("rotationTail", []) + data[:complete].decode("utf-8", "replace").splitlines()
            next_offset = offset + complete
            backlog = max(0, stat.st_size - next_offset)
            history, late, capped = compact_log_history(state.get("history", []), lines, now, "local")
            checkpoint_start = max(0, next_offset - 128)
            fh.seek(checkpoint_start)
            checkpoint = hashlib.sha256(fh.read(next_offset - checkpoint_start)).hexdigest()
            atomic(state_path, {"identity": identity, "offset": next_offset, "history": history,
                                "checkpoint": checkpoint}, 0o600)
            return history_rows(history), {**log_coverage(backlog, gap, late, capped),
                                           "bytesRead": len(data) + rotated_bytes, "cursorOffset": next_offset}

def read_container_incremental(container, now, runner):
    """Read-only bounded container cursor, using POSIX tools and a host checkpoint."""
    import fcntl, hashlib, datetime
    directory = Path(os.getenv("ASR_ASTERISK_CURSOR_DIR", str(STATE_DIR)))
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(("container:" + container).encode()).hexdigest()[:16]
    state_path = directory / ("asterisk-cursor-" + key + ".json")
    with (directory / ("asterisk-cursor-" + key + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_json(state_path)
        source = "/var/log/asterisk/messages.log"
        stat_result = runner(["/usr/bin/docker", "exec", container, "stat", "-c", "%d:%i:%s", source],
                             capture_output=True, timeout=4, check=False)
        if stat_result.returncode: raise OSError("container log stat failed")
        try:
            device, inode, size = map(int, stat_result.stdout.decode().strip().split(":"))
        except (ValueError, UnicodeError) as exc:
            raise OSError("invalid container log stat") from exc
        identity = [device, inode]
        offset = int(state.get("offset", 0))
        gap = ""
        recovered = []
        rotated_bytes = 0
        if state.get("identity") != identity:
            if state.get("identity"):
                gap = "container log rotated; unread records may be missing"
                rotated = source + ".1"
                try:
                    old_stat = runner(["/usr/bin/docker", "exec", container, "stat", "-c",
                                       "%d:%i:%s", rotated], capture_output=True, timeout=4, check=False)
                    if not old_stat.returncode:
                        old_dev, old_ino, old_size = map(int, old_stat.stdout.decode().strip().split(":"))
                        if [old_dev, old_ino] == state["identity"] and old_size >= offset:
                            unread = old_size - offset
                            if unread <= LOG_CATCHUP_LIMIT:
                                old_data = runner(["/usr/bin/docker", "exec", container, "sh", "-c",
                                    'tail -c +"$1" "$2" | head -c "$3"', "asr-log-reader",
                                    str(offset + 1), rotated, str(LOG_CATCHUP_LIMIT)],
                                    capture_output=True, timeout=4, check=False)
                                rotated_bytes = min(len(old_data.stdout), LOG_CATCHUP_LIMIT)
                                if not old_data.returncode and len(old_data.stdout) == unread and (
                                        not unread or old_data.stdout.endswith(bytes([10]))):
                                    recovered = old_data.stdout.decode("utf-8", "replace").splitlines()
                                    gap = ""
                except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
                    pass
            offset = max(0, size - LOG_READ_LIMIT) if not state else 0
            if not state and offset:
                gap = "initial container tail only; older records not examined"
        elif offset > size:
            gap = "container log truncated; unread records may be missing"
            offset = 0
        # tail's +N counts bytes from 1, head caps output; no shell interpolation.
        command = 'tail -c +"$1" "$2" | head -c "$3"'
        budget = (LOG_CATCHUP_LIMIT if state else LOG_READ_LIMIT) - rotated_bytes
        result = runner(["/usr/bin/docker", "exec", container, "sh", "-c", command,
                         "asr-log-reader", str(offset + 1), source, str(budget)],
                        capture_output=True, timeout=4, check=False)
        if result.returncode: raise OSError("container log read failed")
        data = result.stdout[:budget]
        complete = data.rfind(bytes([10])) + 1
        if not complete and budget > 0 and len(data) == budget and not rotated_bytes:
            complete = len(data)
            gap = "oversized container log record skipped"
        next_offset = offset + complete
        history, late, capped = compact_log_history(state.get("history", []),
            recovered + data[:complete].decode("utf-8", "replace").splitlines(), now, "utc")
        atomic(state_path, {"identity": identity, "offset": next_offset, "history": history}, 0o600)
        return history_rows(history), {"mode": "container-incremental", "bytesRead": len(data) + rotated_bytes,
                "cursorOffset": next_offset, **log_coverage(max(0, size-next_offset), gap, late, capped)}

def asterisk_queue_health(log_path=None, now=None, runner=subprocess.run):
    """Read-only early warning for persistent Asterisk media queues.

    Read only the end of the log (not its entire multi-day history). Never
    execute Asterisk commands or take corrective actions from this detector.
    """
    import datetime
    now = time.time() if now is None else now
    log_path = Path(os.getenv("ASR_ASTERISK_LOG_PATH", "/var/log/asterisk/messages.log")) if log_path is None else Path(log_path)
    # Native ASL3 hosts log in host-local time; the Asterisk container logs UTC.
    # ASR_ASTERISK_LOG_TZ=utc|local overrides the per-source default.
    log_tz = os.getenv("ASR_ASTERISK_LOG_TZ", "").strip().lower()
    source_tz = "local"
    try:
        lines, monitoring = read_incremental_log(log_path, now)
    except OSError:
        # On container deployments the log is inside the Asterisk container.
        # Read only its last 256 KiB, bounded by a hard timeout. Never write to
        # the container or restart Asterisk from the diagnostics sampler.
        container = os.getenv("ASR_ASTERISK_LOG_CONTAINER", "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", container):
            return {"available": False, "persistentChannels": [], "recentWarnings": 0}
        try:
            lines, monitoring = read_container_incremental(container, now, runner)
            source_tz = "utc"
        except (OSError, subprocess.TimeoutExpired):
            # Compatibility fallback for older container images without stat/sh.
            try:
                result = runner(["/usr/bin/docker", "exec", container, "tail", "-c", "262144",
                                 "/var/log/asterisk/messages.log"], capture_output=True, timeout=4, check=False)
                if result.returncode:
                    return {"available": False, "persistentChannels": [], "recentWarnings": 0}
                lines = result.stdout.decode("utf-8", "replace").splitlines()[1:]
                source_tz = "utc"
                monitoring = {"mode": "container-tail", "coverageLimited": True,
                              "monitoringGap": "container cursor unavailable; tail-only coverage can miss warnings",
                              "bytesRead": len(result.stdout)}
            except (OSError, subprocess.TimeoutExpired):
                return {"available": False, "persistentChannels": [], "recentWarnings": 0}
    use_utc = (log_tz or source_tz) == "utc"
    def parse(stamp):
        moment = datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        if use_utc: moment = moment.replace(tzinfo=datetime.timezone.utc)
        return moment.timestamp()  # naive => host-local time
    recent = {}
    stamp_re = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+\]")
    queue_re = re.compile(r"Exceptionally long voice queue length \((\d+) voice / \d+ total\) queuing to ([-\w/]+);\d+")
    stall = {"jbResyncMaxPerSecond": 0, "transmitQueueHighWater": 0, "droppedFrames": 0,
             "maxRetries": 0, "loggerDiscards": 0, "first": None, "last": None}
    jb_per_second = {}
    for item in lines:
        line, count = item if isinstance(item, tuple) else (item, 1)
        stamp = stamp_re.match(line)
        if not stamp: continue
        try: timestamp = parse(stamp[1])
        except ValueError: continue
        if not 0 <= now - timestamp <= STALL_WINDOW: continue
        signal = None
        if "Resyncing the jb" in line:
            jb_per_second[stamp[1]] = jb_per_second.get(stamp[1], 0) + count; signal = True
        elif "Taskprocessor 'iax2_transmit' queue reached" in line:
            stall["transmitQueueHighWater"] += count; signal = True
        elif "Silently dropping frame without existent call number" in line:
            stall["droppedFrames"] += count; signal = True
        elif "Max retries exceeded to host" in line:
            stall["maxRetries"] += count; signal = True
        elif "Log queue threshold" in line and "Discarding new messages" in line:
            stall["loggerDiscards"] += count; signal = True
        if signal:
            stall["first"] = timestamp if stall["first"] is None else min(stall["first"], timestamp)
            stall["last"] = timestamp if stall["last"] is None else max(stall["last"], timestamp)
            continue
        match = queue_re.search(line)
        if not match: continue
        channel = match[2]
        entry = recent.setdefault(channel, {"count": 0, "first": timestamp, "last": timestamp, "maxVoiceFrames": 0})
        entry["count"] += count
        entry["first"] = min(entry["first"], timestamp)
        entry["last"] = max(entry["last"], timestamp)
        entry["maxVoiceFrames"] = max(entry["maxVoiceFrames"], int(match[1]))
    stall["jbResyncMaxPerSecond"] = max(jb_per_second.values(), default=0)
    reasons = []
    if stall["jbResyncMaxPerSecond"] >= STALL_JB_BURST: reasons.append("jitter-buffer resync burst")
    if stall["transmitQueueHighWater"] >= STALL_TXQ_HITS: reasons.append("iax2_transmit queue at high-water")
    if stall["droppedFrames"] >= STALL_DROPPED_FRAMES: reasons.append("frames for torn-down calls")
    if stall["maxRetries"] >= STALL_MAX_RETRIES: reasons.append("IAX2 max retries")
    if stall["loggerDiscards"]: reasons.append("Asterisk logger discarding")
    # One noisy signal alone can be a single bad peer; require two, or the
    # logger itself falling behind, before calling it a whole-process stall.
    stall["suspected"] = len(reasons) >= 2 or bool(stall["loggerDiscards"])
    stall["reasons"] = reasons
    persistent = [{"channel": name, **value} for name, value in recent.items()
                  if value["count"] >= 3 and value["last"] - value["first"] >= 10]
    return {"available": True, "persistentChannels": persistent[:12],
            "recentWarnings": sum(v["count"] for v in recent.values()), "stall": stall,
            "monitoring": monitoring}

def sample_once(allow_recovery=True):
    STATE_DIR.mkdir(parents=True, exist_ok=True); os.chmod(STATE_DIR, 0o750)
    # ASTAPI (www-data) publishes its shared feed and talker history here with
    # atomic create-and-rename writes. Preserve the group-writable sticky mode
    # established by the installer instead of revoking it every minute.
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True); os.chmod(RUNTIME_DIR, 0o1775)
    m = meminfo(); epoch = int(time.time()); rows = processes(); grouped = aggregate(rows)
    swap_used = max(0, m.get("SwapTotal", 0) - m.get("SwapFree", 0)); load = os.getloadavg()
    sample = {"epoch": epoch, "memAvailableKb": m.get("MemAvailable", 0), "swapUsedKb": swap_used,
              "load1": round(load[0], 2), "load5": round(load[1], 2), "load15": round(load[2], 2),
              "processPssKb": {r["name"]: r["pssKb"] for r in grouped[:20]}}
    queue_health = asterisk_queue_health()
    sample["asteriskQueueHealth"] = queue_health
    state = load_json(STATE); warnings = warning_for(sample, state)
    if queue_health.get("monitoring", {}).get("monitoringGap"):
        warnings.append("Asterisk diagnostic monitoring gap: " + queue_health["monitoring"]["monitoringGap"])
    backlog = queue_health.get("monitoring", {}).get("backlogBytes", 0)
    if backlog:
        warnings.append(f"Asterisk diagnostic log backlog: {backlog} bytes; current warning coverage incomplete.")
    late = queue_health.get("monitoring", {}).get("lateSignals", {}).get("counts", {})
    if late:
        warnings.append("Asterisk diagnostic catch-up found historical warnings (not a current stall): " +
                        ", ".join(f"{key}={value}" for key, value in sorted(late.items())))
    if queue_health["persistentChannels"]:
        warnings.append("Asterisk has a persistent unconsumed audio queue; investigate IAXLink and app_rpt before TX hangs.")
    if queue_health.get("stall", {}).get("suspected"):
        warnings.append("Asterisk IAX2 stall signature in the last 5 minutes (" +
                        ", ".join(queue_health["stall"]["reasons"]) + "); links may be dropping.")
    unloaded = node_unloaded_warning(state)
    if unloaded: warnings.append(unloaded)
    recovery = recover(sample, rows, state) if allow_recovery else None
    atomic(STATE, state, 0o600)
    record = {"sample": sample, "warnings": warnings, "snapshot": rows[:30] if warnings else [], "recovery": recovery}
    with LOG.open("a", encoding="utf-8") as fh: fh.write(json.dumps(record, separators=(",", ":")) + "\n")
    os.chmod(LOG, 0o640); rotate(epoch)
    atomic(STATUS, {"ok": True, "retentionHours": 48, "sample": sample, "warnings": warnings,
                    "recovery": recovery, "evidencePolicy": "Process attribution requires recorded PSS evidence."}, 0o644)
    return record

def self_test():
    import tempfile
    assert PROTECTED.search("asterisk") and not service_for({"name":"asterisk"})
    assert service_for({"name":"apache2"}) == "apache2.service"
    assert aggregate([{"name":"apache2","pssKb":60},{"name":"apache2","pssKb":70}])[0]["pssKb"] == 130
    st = {}; assert warning_for({"memAvailableKb":LOW_RAM_KB-1,"swapUsedKb":0}, st) == ["Available RAM is low."]
    st = {"lastSwapUsedKb":0}; warning_for({"memAvailableKb":LOW_RAM_KB+1,"swapUsedKb":SWAP_RISE_KB+1}, st)
    assert "Swap use is rising" in warning_for({"memAvailableKb":LOW_RAM_KB+1,"swapUsedKb":2*SWAP_RISE_KB+2}, st)[0]
    assert "secret" not in sanitize_text("token=secret")
    assert offender([{"name":"asterisk","pssKb":999999}]) is None
    calls=[]
    class R: returncode=0
    def fake(cmd, **kwargs): calls.append(cmd); return R()
    state={"counts":{"apache2.service":2},"lastRecovery":{}}
    rec=recover({"epoch":COOLDOWN+1,"memAvailableKb":CRITICAL_RAM_KB-1}, [{"name":"apache2","pssKb":100*1024}], state, fake, lambda _:None)
    assert rec and rec["serviceReady"] and rec["endToEndAudioConfirmed"] is False and all("asterisk" not in " ".join(c) for c in calls)
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); old_state, old_log = globals()["STATE_DIR"], globals()["LOG"]
        globals()["STATE_DIR"], globals()["LOG"] = root, root/"flight-recorder.jsonl"
        globals()["LOG"].write_bytes(b"x"*(ROTATE_BYTES+1)); rotate(int(time.time()))
        assert list(root.glob("*.gz")) and sum(p.stat().st_size for p in root.iterdir()) <= TOTAL_CAP_BYTES
        globals()["STATE_DIR"], globals()["LOG"] = old_state, old_log
    # Node-not-loaded warning: two failing checks in a row, recovery clears it,
    # unknown (Asterisk unreachable) never warns.
    class Out:
        def __init__(self, text, rc=0): self.stdout, self.stderr, self.returncode = text, "", rc
    assert node_loaded("1234", lambda *a, **k: Out("1234\n5678\n")) is True
    assert node_loaded("1234", lambda *a, **k: Out("5678\n")) is False
    assert node_loaded("1234", lambda *a, **k: Out("Unable to connect to remote asterisk")) is None
    assert node_loaded("1234", lambda *a, **k: Out("", 1)) is None
    st = {}
    assert node_unloaded_warning(st, "1234", False) is None
    msg = node_unloaded_warning(st, "1234", False)
    assert msg and "1234" in msg and "not loaded" in msg and len(msg) <= 160
    assert node_unloaded_warning(st, "1234", None) is None and st["nodeUnloadedCount"] == 0
    assert node_unloaded_warning(st, "1234", False) is None
    assert node_unloaded_warning(st, "1234", True) is None and st["nodeUnloadedCount"] == 0
    assert node_unloaded_warning(st, "", False) is None
    print("node diagnostics self-test: PASS")

def main():
    parser=argparse.ArgumentParser(); parser.add_argument("--self-test", action="store_true"); parser.add_argument("--no-recovery", action="store_true")
    args=parser.parse_args()
    if args.self_test: self_test(); return
    sample_once(not args.no_recovery)
if __name__ == "__main__": main()
