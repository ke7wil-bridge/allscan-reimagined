#!/usr/bin/env python3
"""Offline five-hub rollout simulator (#311). Pure in-memory: no VM, SSH, hub or network.

Models the Netoholics five hubs and the rehearsal plan's per-hub gate so the
rollout rules and failure cases can be tested before any real install.
"""
import json
import sys

HUBS = (("KY1", 674982, "controller"), ("AZ", 641894, "member"), ("UK", 674985, "member"),
        ("TX", 674984, "member"), ("KY2", 674980, "member"))  # real install order: master first
OUT_OF_SCOPE = (623121, 623122, 623123, 674981)  # Johnny's nodes and Thomas's node
MAINT_START, MAINT_END = 15, 16  # 3-4 PM Central, hour of day


class Refused(Exception):
    pass


class Hub:
    def __init__(self, name, node, role, revision="8.9.6"):
        self.name, self.node, self.role = name, node, role
        self.revision = revision
        self.installed = False
        self.reachable = True
        self.failed_units = 0
        self.links = frozenset({node + 1, node + 2})
        self.idle_mode = "off"
        self.exempt_revision = None
        self.snapshot = False
        self.install_ok = True
        self.rollback_ok = True


def make_fleet():
    return {n: Hub(n, node, role) for n, node, role in HUBS}


def gate(hub, fleet, *, target_revision, when_hour, links_before, controller_up=True):
    """Per-hub gate from the rehearsal plan. Returns a list of failure reasons."""
    bad = []
    if hub.node in OUT_OF_SCOPE:
        raise Refused(f"node {hub.node} is out of scope")
    if MAINT_START <= when_hour < MAINT_END:
        bad.append("inside the 3-4 PM Central maintenance window")
    if not hub.reachable:
        bad.append("hub unreachable")
    if not hub.snapshot:
        bad.append("no snapshot taken")
    if hub.failed_units:
        bad.append(f"{hub.failed_units} failed units")
    if hub.links != links_before:
        bad.append("node links changed")
    if hub.idle_mode == "enforce":
        bad.append("idle disconnect enforcement is on")
    if hub.role == "member" and not controller_up:
        bad.append("controller not reachable")
    if hub.installed and hub.revision != target_revision:
        bad.append(f"revision {hub.revision} does not match {target_revision}")
    return bad


def rollout(fleet, *, order=None, target_revision="8.9.7", when_hour=10, exempt_revision=None):
    """Install one hub at a time, master first, stop on the first failure.

    A failed install is rolled back; if rollback also fails the run is marked
    'needs-human'. Hubs after the failure are never touched.
    """
    order = list(order or [n for n, _, _ in HUBS])
    names = [h.name for h in fleet.values()]
    if sorted(order) != sorted(names) or len(set(order)) != 5:
        raise Refused("all five hubs required, each once")
    if fleet[order[0]].role != "controller":
        raise Refused("controller (master) must be installed first")
    log, controller_up = [], True
    for name in order:
        hub = fleet[name]
        before = hub.links
        reasons = gate(hub, fleet, target_revision=target_revision, when_hour=when_hour,
                       links_before=before, controller_up=controller_up)
        if reasons:
            log.append({"hub": name, "node": hub.node, "result": "blocked", "reasons": reasons})
            return {"status": "stopped", "stopped_at": name, "log": log, "fleet": snapshot(fleet)}
        old_rev = hub.revision
        if not hub.install_ok:
            ok = hub.rollback_ok
            hub.revision = old_rev
            log.append({"hub": name, "node": hub.node, "result": "install-failed",
                        "rollback": "ok" if ok else "failed"})
            return {"status": "needs-human" if not ok else "stopped", "stopped_at": name,
                    "log": log, "fleet": snapshot(fleet)}
        hub.revision, hub.installed = target_revision, True
        if exempt_revision is not None:
            hub.exempt_revision = exempt_revision
        post = gate(hub, fleet, target_revision=target_revision, when_hour=when_hour,
                    links_before=before)
        if post:
            hub.revision, hub.installed = old_rev, False
            log.append({"hub": name, "node": hub.node, "result": "health-failed", "reasons": post})
            return {"status": "stopped", "stopped_at": name, "log": log, "fleet": snapshot(fleet)}
        log.append({"hub": name, "node": hub.node, "result": "installed"})
    revs = {h.exempt_revision for h in fleet.values()}
    if len(revs) != 1:
        return {"status": "stopped", "stopped_at": None, "log": log,
                "reasons": ["exemption list revisions differ across hubs"], "fleet": snapshot(fleet)}
    return {"status": "complete", "log": log, "fleet": snapshot(fleet)}


def take_snapshots(fleet):
    for h in fleet.values():
        h.snapshot = True


def snapshot(fleet):
    return {n: {"revision": h.revision, "installed": h.installed} for n, h in fleet.items()}


def controller_loss(fleet, limit=2):
    """Members must keep enforcing the capacity cap while the controller is down."""
    out = {}
    for h in fleet.values():
        if h.role == "member":
            out[h.name] = "enforcing" if h.installed and h.reachable else "not enforcing"
    return out


if __name__ == "__main__":
    f = make_fleet()
    take_snapshots(f)
    json.dump(rollout(f, when_hour=10, exempt_revision=1), sys.stdout, indent=1, sort_keys=True)
    print()
