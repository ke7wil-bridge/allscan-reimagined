"""Shared favorites service (#326): orchestration with injected I/O.

Off by default. No transport here: the signed settings channel (#312) will
provide `send` / `read_node`. Everything below is pure and testable.
"""
import json
import favorites_sync as f

SETTING_KEY = 'sharedFavorites'


def build_payload(master, enabled, seq):
    """Settings payload the master signs and pushes. Disabled -> no list sent."""
    if not enabled:
        return {'key': SETTING_KEY, 'enabled': False, 'seq': int(seq)}
    entries = [list(e) for e in master]
    return {'key': SETTING_KEY, 'enabled': True, 'seq': int(seq), 'entries': entries,
            'fingerprint': f.fingerprint(master)}


def apply_payload(payload, current, last_seq=0):
    """Node side. Returns (new_entries_or_None, ack). Never raises on bad input:
    a malformed or replayed payload is refused and the node list stays as is."""
    try:
        if payload.get('key') != SETTING_KEY or not isinstance(payload.get('seq'), int):
            raise ValueError('Bad payload')
        if payload['seq'] <= last_seq:
            raise ValueError('Replay')
        if not payload.get('enabled'):
            return None, {'ok': True, 'applied': False, 'seq': payload['seq'], 'fingerprint': f.fingerprint(current)}
        entries = [tuple(e) for e in payload['entries']]
        f.parse(f.render(entries))  # same limits as a file on disk
        if f.fingerprint(entries) != payload.get('fingerprint'):
            raise ValueError('Fingerprint mismatch')
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return None, {'ok': False, 'error': str(exc) or 'Bad payload', 'fingerprint': f.fingerprint(current)}
    return entries, {'ok': True, 'applied': True, 'seq': payload['seq'], 'fingerprint': f.fingerprint(entries)}


def status(master, nodes, acknowledged, enabled):
    """View model for the ASRPlus page: one light per node plus the reconcile prompt."""
    if not enabled:
        return {'enabled': False, 'nodes': [], 'prompt': None}
    plan = f.pending_push(master, nodes, acknowledged)
    rows = []
    for name in sorted(nodes):
        state = f.sync_state(master, nodes[name])
        held = name in plan['hold']
        rows.append({'node': name, 'state': state, 'light': {'in_sync': 'green', 'differs': 'amber', 'offline': 'grey'}[state],
                     'held': held, 'will_push': name in plan['push']})
    held = [r['node'] for r in rows if r['held']]
    prompt = None
    if held:
        prompt = {'nodes': held, 'diffs': {n: _jsonable(f.diff(master, nodes[n])) for n in held},
                  'choices': ['master', 'node', 'merge']}
    return {'enabled': True, 'nodes': rows, 'prompt': prompt}


def _jsonable(d):
    return json.loads(json.dumps(d))


def resolve(master, node, use, choices=None):
    """Admin's reconcile answer -> list to push to ALL nodes (and master copy)."""
    return f.reconcile(master, node, choices, use)
