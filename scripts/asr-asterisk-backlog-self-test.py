#!/usr/bin/env python3
"""Warning-storm regression: bounded input, exact counts, late evidence."""
import datetime
import importlib.util
import os
from pathlib import Path
import tempfile
import time

spec=importlib.util.spec_from_file_location("diag", Path(__file__).with_name("asr-node-diagnostics.py"))
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
now=datetime.datetime(2026,12,5,5,20,50,tzinfo=datetime.timezone.utc).timestamp()
def line(second, text):
    return f"[2026-12-05 05:20:{second:02d}.001] WARNING[1] {text}\n"
jb="chan_iax2.c: Resyncing the jb"
orphan="chan_iax2.c: Silently dropping frame without existent call number: 236"
retry="chan_iax2.c: Max retries exceeded to host synthetic"
discard="logger: Log queue threshold (1000) exceeded. Discarding new messages."
burst=(line(1,jb)*15+line(2,orphan)*80067+line(24,retry)*204+line(48,discard)*14).encode()
with tempfile.TemporaryDirectory() as td:
    os.environ["ASR_ASTERISK_CURSOR_DIR"]=td
    os.environ["ASR_ASTERISK_LOG_TZ"]="utc"
    log=Path(td)/"messages.log"
    log.write_text("")
    mod.asterisk_queue_health(log,now)
    log.write_bytes(burst)
    start=time.process_time()
    n=0
    while True:
        result=mod.asterisk_queue_health(log,now)
        n+=1
        coverage=result["monitoring"]
        assert coverage["bytesRead"]<=mod.LOG_CATCHUP_LIMIT
        if not coverage["backlogBytes"]:break
        assert coverage["coverageLimited"]
        assert n<12
    elapsed=time.process_time()-start
    assert result["stall"]["droppedFrames"]==80067,result
    assert result["stall"]["maxRetries"]==204
    assert result["stall"]["jbResyncMaxPerSecond"]==15
    assert result["stall"]["loggerDiscards"]==14 and result["stall"]["suspected"]
    assert not coverage["coverageLimited"],coverage
    state=next(Path(td).glob("asterisk-cursor-*.json"))
    assert state.stat().st_size<4000,state.stat().st_size
    repeated=mod.asterisk_queue_health(log,now)
    assert repeated["stall"]==result["stall"] and repeated["monitoring"]["bytesRead"]==0
    print(f"Native {len(burst):,} bytes, {n} bounded passes, CPU {elapsed:.3f}s, compact cursor {state.stat().st_size} bytes")
    # The same historical burst must not masquerade as current or vanish.
    late=Path(td)/"late.log"
    late.write_bytes(b"")
    mod.asterisk_queue_health(late,now+600)
    late.write_bytes(burst)
    totals={}
    while True:
        r=mod.asterisk_queue_health(late,now+600)
        assert not r["stall"]["suspected"]
        for key,value in r["monitoring"]["lateSignals"]["counts"].items():
            totals[key]=totals.get(key,0)+value
        if not r["monitoring"]["backlogBytes"]:break
    assert totals=={"jbResyncs":15,"droppedFrames":80067,"maxRetries":204,"loggerDiscards":14},totals
    assert not mod.asterisk_queue_health(late,now+600)["monitoring"]["lateSignals"]["counts"]
    # Container follows the same bounded aggregation rules.
    os.environ["ASR_ASTERISK_LOG_CONTAINER"]="synthetic"
    blob=bytearray()
    class Result:
        def __init__(self, data):self.returncode=0;self.stdout=data
    def run(argv,**kwargs):
        assert kwargs["timeout"]==4
        if argv[3]=="stat":return Result(f"1:123:{len(blob)}".encode())
        start=int(argv[-3])-1;limit=int(argv[-1])
        assert limit<=mod.LOG_CATCHUP_LIMIT
        return Result(bytes(blob[start:start+limit]))
    missing=Path(td)/"missing"
    mod.asterisk_queue_health(missing,now,run)
    blob.extend(burst)
    while True:
        r=mod.asterisk_queue_health(missing,now,run)
        assert r["monitoring"]["bytesRead"]<=mod.LOG_CATCHUP_LIMIT
        if not r["monitoring"]["backlogBytes"]:break
    assert r["stall"]==result["stall"],r
print("Native and container storm/backlog/late evidence regression: PASS")
