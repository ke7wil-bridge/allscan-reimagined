"""Source-only exact M17 admission and recovery contract.

The caller must retain the existing local authorization, validate the
destination and use the fixed queue writer. No background polling, replay,
or production entry point is introduced here.
"""
import re
import hashlib
import json
import time
import uuid

BRIDGE = re.compile(r"[a-z][a-z0-9_-]{1,31}")
REFLECTOR = re.compile(r"M17-[A-Z0-9]{3}")
MODULE = re.compile(r"[A-Z]")
BOOT = re.compile(r"[a-f0-9]{32}")
STAMP = re.compile(r"[a-f0-9]{1,16}")
NAMESPACE = uuid.UUID("a82aec0d-c282-4b50-b865-c2e066621b70")


def endpoint_digest(target):
    if (not isinstance(target,dict) or set(target)!={"reflector","module","host","port","encrypted"}
            or not isinstance(target["host"],str) or not target["host"]
            or type(target["port"]) is not int or not 1<=target["port"]<=65535
            or target["encrypted"] is not False):
        raise ValueError("Invalid complete M17 endpoint")
    return hashlib.sha256(json.dumps(target,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def binding(bridge, action, target, boot, created_ns, *, digest=None):
    if (not isinstance(bridge,str) or not BRIDGE.fullmatch(bridge)
            or not isinstance(boot,str) or not BOOT.fullmatch(boot)
            or type(created_ns) is not int or not 0 < created_ns < 2**64):
        raise ValueError("Invalid M17 operation identity")
    if action == "connect":
        if (not isinstance(target,dict) or not isinstance(target.get("reflector"),str)
                or not REFLECTOR.fullmatch(target["reflector"])
                or not isinstance(target.get("module"),str) or not MODULE.fullmatch(target["module"])):
            raise ValueError("Invalid M17 target")
        if digest is None:
            digest=endpoint_digest(target)
        if not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest):
            raise ValueError("Invalid M17 endpoint digest")
        suffix = "c:"+target["reflector"]+":"+target["module"]+":"+digest
    elif action == "disconnect" and target is None and digest is None:
        suffix = "d"
    else:
        raise ValueError("Invalid M17 action")
    return "m17:"+boot+":"+bridge+":"+format(created_ns,"x")+":"+suffix


def decode(reference):
    if not isinstance(reference,str):
        raise ValueError("Invalid M17 operation reference")
    parts = reference.split(":")
    if len(parts) not in (5,8) or parts[0]!="m17" or not STAMP.fullmatch(parts[3]):
        raise ValueError("Invalid M17 operation reference")
    _,boot,bridge,command,verb,*extra=parts
    action = "connect" if verb=="c" and len(extra)==3 else "disconnect" if verb=="d" and not extra else None
    target = dict(zip(("reflector","module"),extra[:2])) if action=="connect" else None
    digest=extra[2] if action=="connect" else None
    created_ns=int(command,16)
    if binding(bridge,action,target,boot,created_ns,digest=digest)!=reference:
        raise ValueError("Noncanonical M17 operation reference")
    return boot,bridge,command,created_ns,action,target,digest


def completion(reference, boot, reader, queue_absent, selection_matches, proof):
    expected_boot,bridge,command,stamp,action,target,digest=decode(reference)
    if boot!=expected_boot or not queue_absent(bridge) or not selection_matches(bridge,target):
        return False
    state=reader(bridge)
    if action=="connect":
        try:
            if any(endpoint_digest(state.get(key))!=digest for key in ("requestedTarget","confirmedTarget")):
                return False
        except (ValueError,AttributeError,TypeError):
            return False
    return (proof(state,bridge,command,stamp,action,target) is True
            and queue_absent(bridge) and selection_matches(bridge,target))


def recover(reference, boot, reader, queue_absent, selection_matches, proof):
    # No write, service restart, queued command replay or inferred success.
    try:
        return "succeeded" if completion(reference,boot,reader,queue_absent,selection_matches,proof) else None
    except (OSError,ValueError,RuntimeError,TypeError):
        return None


def submit(coordinator, bridge, action, target, boot, prepare, send, observe,
           *, created_ns=None):
    """Durably bind before queue or selection mutation; keep unresolved on loss.

    prepare is a read-only preflight; send must publish the supplied exact
    command identity and retain all existing control checks. observe performs
    one operation-specific completion check (not a recurring monitor).
    """
    stamp=time.time_ns() if created_ns is None else created_ns
    reference=binding(bridge,action,target,boot,stamp)
    command=format(stamp,"x")
    request = str(uuid.uuid5(NAMESPACE,reference))
    with coordinator.admit("configuration_write",request,reference=reference) as op:
        if prepare() is not True:
            op.cancel_before_start()
            return {"ok":False,"status":"not_started"}
        op.start()
        send(command,stamp)
        if observe(reference) is True:
            op.finish_verified()
            return {"ok":True,"status":"verified"}
        # The exact running record stays durable after the local guard exits.
        return {"ok":False,"status":"awaiting_verification"}
