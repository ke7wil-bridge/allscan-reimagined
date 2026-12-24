#!/usr/bin/env python3
"""Shared favorites master job (#326). Off unless the config says enabled.

Each pass: read master + node lists, push the master list to nodes that are
safe to update (offline catch-up included), hold nodes edited locally, write
the status file the web page shows, and apply one admin reconcile request.
Transport is injected (`io`); the CLI wires it to configured argv commands
(no shell). Nodes never get a list the admin has not chosen when it differs
from their last acknowledged copy.
"""
import json, os, subprocess, sys, tempfile
import favorites_service as svc
import favorites_sync as f

REQUEST_KEYS = {'node', 'use', 'choices'}


def _atomic(path, data):
    d = os.path.dirname(path) or '.'
    fd, tmp = tempfile.mkstemp(dir=d)
    with os.fdopen(fd, 'w') as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def valid_request(req):
    return (isinstance(req, dict) and set(req) <= REQUEST_KEYS and isinstance(req.get('node'), str)
            and req.get('use') in ('master', 'node', 'merge')
            and isinstance(req.get('choices', {}), dict))


def run_once(cfg, io, state, request=None):
    """cfg {'enabled'}; io: read_master()->text, read_node(n)->text|None, write_master(text), send(n,payload)->ack.
    state {'seq','acked':{node:fp}} is mutated. Returns the status view."""
    if not cfg.get('enabled'):
        return svc.status([], {}, {}, False)
    master = f.parse(io.read_master())
    nodes = {}
    for n in cfg['nodes']:
        try:
            raw = io.read_node(n)
            nodes[n] = None if raw is None else f.parse(raw)
        except ValueError:
            nodes[n] = None  # unreadable list: shown offline, never overwritten
    if valid_request(request) and nodes.get(request['node']) is not None:
        try:
            win = svc.resolve(master, nodes[request['node']], request['use'], request.get('choices'))
        except ValueError:
            win = None
        if win is not None:
            io.write_master(f.render(win)); master = win
            # the admin chose: the reconciled node may now be overwritten with the winner
            state['acked'][request['node']] = f.fingerprint(nodes[request['node']])
    plan = f.pending_push(master, nodes, state['acked'])
    for n in plan['push']:
        state['seq'] += 1
        ack = io.send(n, svc.build_payload(master, True, state['seq']))
        if ack and ack.get('ok') and ack.get('fingerprint') == f.fingerprint(master):
            nodes[n] = list(master)
    mfp = f.fingerprint(master)
    for n, e in nodes.items():  # remember only copies known to match the network list
        if e is not None and f.fingerprint(e) == mfp:
            state['acked'][n] = mfp
    return svc.status(master, nodes, state['acked'], True)


class CliIO:
    def __init__(self, cfg):
        self.c = cfg
    def _run(self, key, node, stdin=None):
        argv = [a.replace('{node}', node) for a in self.c[key]]
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=30)
        return r
    def read_master(self):
        return open(self.c['master_file']).read()
    def write_master(self, text):
        _atomic_text(self.c['master_file'], text)
    def read_node(self, n):
        r = self._run('read_cmd', n)
        return r.stdout if r.returncode == 0 else None
    def send(self, n, payload):
        r = self._run('send_cmd', n, json.dumps(payload))
        try:
            return json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            return None


def _atomic_text(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, 'w') as fh:
        fh.write(text)
    os.replace(tmp, path)


def main(argv):
    cfg_path = argv[1] if len(argv) > 1 else '/etc/asrplus/shared-favorites.json'
    status_path = '/run/allscan-reimagined/shared-favorites.json'
    req_path = '/run/allscan-reimagined/shared-favorites-request.json'
    state_path = '/var/lib/asrplus/shared-favorites-state.json'
    try:
        cfg = json.load(open(cfg_path))
    except (OSError, ValueError):
        cfg = {'enabled': False}
    if not cfg.get('enabled'):
        _atomic(status_path, {'enabled': False}); return 0
    try:
        state = json.load(open(state_path))
    except (OSError, ValueError):
        state = {'seq': 0, 'acked': {}}
    request = None
    try:
        request = json.load(open(req_path)); os.unlink(req_path)
    except (OSError, ValueError):
        pass
    view = run_once(cfg, CliIO(cfg), state, request)
    view['canResolve'] = True
    _atomic(status_path, view)
    _atomic(state_path, state)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
