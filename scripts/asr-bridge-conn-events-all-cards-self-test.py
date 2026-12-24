#!/usr/bin/env python3
"""Every bridge card must record connect AND disconnect in Recent Activity (#777 follow-up).

Drives the real standard_live_payload twice per card: roster cards via a
changing client roster, link-only cards (DMR without a feed, Zello, non-XLX
D-Star) via the card's AllStar link going down and up.
"""
import importlib.util
import time
from pathlib import Path

source = Path(__file__).with_name('asr_bridge_status.py')
spec = importlib.util.spec_from_file_location('asr_bridge_status', source)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ROSTER_MODES = ('dmr', 'ysf', 'p25', 'nxdn', 'm17')
LINK_MODES = ('dmr', 'zello', 'dstar')
orig = (m.astapi_bridge_evidence, m.bridge_autopatch_active)


def evidence(link_up):
    return lambda local, nodes, now, cache: {
        'keyed': {n: False for n in nodes}, 'connected': {n: link_up for n in nodes},
        'caller': '', 'caller_node': '', 'caller_started_epoch': 0}


def kinds(entry):
    return {(r['event'], r['callsign']) for r in entry.get('client_events', [])}


failures = []
try:
    m.bridge_autopatch_active = lambda node: False
    # Roster cards: a user joins, then leaves.
    for index, mode in enumerate(ROSTER_MODES):
        bid = f'{mode}_audit'
        cfg = {'node': '674982', 'callsign': 'KE7WIL', 'bridges': [
            dict(id=bid, mode=mode, node=str(1001 + index), cardType='standard',
                 backendMode='managed', dmrNetwork='bm' if mode == 'dmr' else None)]}
        now, states = int(time.time()), {}
        m.astapi_bridge_evidence = evidence(True)
        for step, roster in enumerate((['W1AW'], ['W1AW', 'N5TEST'], ['W1AW'])):
            out = m.standard_live_payload(cfg, states, [], now + step * 10,
                                          cache_dir=Path('/nonexistent'),
                                          client_snapshots={bid: roster})
        got = kinds(out['bridges'][bid])
        for want in (('connect', 'N5TEST'), ('disconnect', 'N5TEST')):
            if want not in got:
                failures.append(f'{mode} roster card missing {want[0]}: {sorted(got)}')
    # Link-only cards: the card's own link drops and returns.
    for index, mode in enumerate(LINK_MODES):
        bid = f'{mode}_link'
        cfg = {'node': '674982', 'callsign': 'KE7WIL', 'bridges': [
            dict(id=bid, mode=mode, node=str(1011 + index), cardType='standard',
                 backendMode='managed', dmrNetwork='bm' if mode == 'dmr' else None)]}
        now, states = int(time.time()), {}
        for step, up in enumerate((True, False, True)):
            m.astapi_bridge_evidence = evidence(up)
            out = m.standard_live_payload(cfg, states, [], now + step * 10,
                                          cache_dir=Path('/nonexistent'))
        events = {r['event'] for r in out['bridges'][bid].get('client_events', [])}
        if events != {'connect', 'disconnect'}:
            failures.append(f'{mode} link-only card events: {sorted(events)}')
finally:
    m.astapi_bridge_evidence, m.bridge_autopatch_active = orig

assert not failures, '\n'.join(failures)
print('All bridge cards record connect/disconnect: PASS')
