"""Shared favorites core (#326): parse, fingerprint, diff, reconcile plan.

Pure functions, no I/O. Entries are (label, cmd) pairs from favorites.ini.
Off by default; transport is the signed settings channel (#312).
"""
import hashlib
import re

MAX_ENTRIES = 500
MAX_LEN = 300
_LINE = re.compile(r'^(label|cmd)\[\]\s*=\s*"(.*)"\s*$')
_BAD = re.compile(r'[\x00-\x1f\x7f"]')


def parse(text):
    """Return a list of (label, cmd). Raise ValueError on a malformed list."""
    entries, label = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((';', '#', '[')):
            continue
        m = _LINE.match(line)
        if not m:
            raise ValueError('Malformed line')
        kind, value = m.groups()
        if len(value) > MAX_LEN or _BAD.search(value):
            raise ValueError('Bad value')
        if kind == 'label':
            if label is not None:
                raise ValueError('Label without cmd')
            label = value
        else:
            if label is None:
                raise ValueError('Cmd without label')
            entries.append((label, value)); label = None
    if label is not None:
        raise ValueError('Label without cmd')
    if len(entries) > MAX_ENTRIES:
        raise ValueError('Too many entries')
    return entries


def render(entries):
    out = ['[general]', '']
    for label, cmd in entries:
        out += ['label[] = "%s"' % label, 'cmd[] = "%s"' % cmd, '']
    return '\n'.join(out)


def fingerprint(entries):
    h = hashlib.sha256()
    for label, cmd in entries:
        h.update(('%s\x1f%s\x1e' % (label, cmd)).encode())
    return h.hexdigest()


def sync_state(master, node):
    """node is None when offline."""
    if node is None:
        return 'offline'
    return 'in_sync' if fingerprint(master) == fingerprint(node) else 'differs'


def diff(master, node):
    m, n = dict(master), dict(node)
    return {
        'only_master': [e for e in master if e[0] not in n],
        'only_node': [e for e in node if e[0] not in m],
        'changed': [(l, m[l], n[l]) for l in m if l in n and m[l] != n[l]],
    }


def reconcile(master, node, choices=None, use='master'):
    """Plan the winning list. use='master'|'node' picks a whole list;
    use='merge' applies per-label choices {label: 'master'|'node'|'drop'}.
    Unlisted labels in a merge default to master (never a silent node overwrite)."""
    if use == 'master':
        return list(master)
    if use == 'node':
        return list(node)
    if use != 'merge':
        raise ValueError('Invalid choice')
    choices = choices or {}
    if any(v not in ('master', 'node', 'drop') for v in choices.values()):
        raise ValueError('Invalid choice')
    m, n = dict(master), dict(node)
    out = []
    for label in list(m) + [l for l in n if l not in m]:
        pick = choices.get(label, 'master')
        if pick == 'drop':
            continue
        src = n if pick == 'node' else m
        if label in src:
            out.append((label, src[label]))
        elif label in (m if src is n else n) and label not in choices:
            out.append((label, (m if src is n else n)[label]))
    return out


def pending_push(master, nodes, acknowledged):
    """Offline catch-up: nodes (name -> entries|None) needing the master list.
    A node whose list differs from both master and its last acknowledged
    fingerprint was edited locally and is held for the reconcile prompt."""
    push, hold = [], []
    mfp = fingerprint(master)
    for name, entries in nodes.items():
        if entries is None:
            continue
        fp = fingerprint(entries)
        if fp == mfp:
            continue
        (push if acknowledged.get(name) == fp else hold).append(name)
    return {'push': sorted(push), 'hold': sorted(hold)}
