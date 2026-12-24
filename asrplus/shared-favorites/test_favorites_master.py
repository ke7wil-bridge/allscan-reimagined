import unittest
import favorites_master as m
import favorites_sync as f

M = [('A', '1'), ('B', '2')]
class IO:
    def __init__(s, master, nodes):
        s.master = f.render(master); s.nodes = {k: (None if v is None else f.render(v)) for k, v in nodes.items()}; s.sent = []
    def read_master(s): return s.master
    def write_master(s, t): s.master = t
    def read_node(s, n): return s.nodes[n]
    def send(s, n, p):
        s.sent.append(n); s.nodes[n] = f.render([tuple(e) for e in p['entries']])
        return {'ok': True, 'fingerprint': p['fingerprint']}
def st(): return {'seq': 0, 'acked': {}}
CFG = {'enabled': True, 'nodes': ['x', 'y']}

class T(unittest.TestCase):
    def test_off(self):
        self.assertFalse(m.run_once({'enabled': False}, None, st())['enabled'])
    def test_first_contact_holds_differing_node(self):
        io = IO(M, {'x': M, 'y': [('A', '9')]})
        v = m.run_once(CFG, io, st())
        self.assertEqual(io.sent, []); self.assertEqual(v['prompt']['nodes'], ['y'])
    def test_master_edit_pushed(self):
        s = st(); io = IO(M, {'x': M, 'y': M}); m.run_once(CFG, io, s)
        io.master = f.render(M + [('C', '3')])
        v = m.run_once(CFG, io, s)
        self.assertEqual(sorted(io.sent), ['x', 'y']); self.assertIsNone(v['prompt'])
        self.assertTrue(all(r['state'] == 'in_sync' for r in v['nodes']))
    def test_local_edit_held_not_overwritten(self):
        s = st(); io = IO(M, {'x': M, 'y': M}); m.run_once(CFG, io, s)
        io.nodes['y'] = f.render([('A', '1')])
        v = m.run_once(CFG, io, s)
        self.assertEqual(io.sent, []); self.assertEqual(v['prompt']['nodes'], ['y'])
    def test_offline_catches_up(self):
        s = st(); io = IO(M, {'x': M, 'y': M}); m.run_once(CFG, io, s)
        io.nodes['y'] = None; io.master = f.render(M + [('C', '3')])
        v = m.run_once(CFG, io, s); self.assertEqual(io.sent, ['x'])
        io.nodes['y'] = f.render(M)
        m.run_once(CFG, io, s); self.assertEqual(io.sent, ['x', 'y'])
    def test_malformed_node_list_is_offline(self):
        io = IO(M, {'x': M, 'y': M}); io.nodes['y'] = 'junk'
        v = m.run_once(CFG, io, st()); self.assertEqual([r['state'] for r in v['nodes']], ['in_sync', 'offline'])
    def test_resolve_node_wins_then_pushes_all(self):
        s = st(); io = IO(M, {'x': M, 'y': [('Z', '7')]})
        m.run_once(CFG, io, s)
        v = m.run_once(CFG, io, s, {'node': 'y', 'use': 'node'})
        self.assertEqual(f.parse(io.master), [('Z', '7')]); self.assertEqual(io.sent, ['x']); self.assertIsNone(v['prompt'])
    def test_resolve_master_pushes_to_held_node(self):
        s = st(); io = IO(M, {'x': M, 'y': [('Z', '7')]}); m.run_once(CFG, io, s)
        m.run_once(CFG, io, s, {'node': 'y', 'use': 'master'})
        self.assertEqual(io.sent, ['y']); self.assertEqual(f.parse(io.nodes['y']), M)
    def test_bad_request_ignored(self):
        s = st(); io = IO(M, {'x': M, 'y': [('Z', '7')]})
        v = m.run_once(CFG, io, s, {'node': 'y', 'use': 'evil'}); self.assertEqual(io.master, f.render(M))
        self.assertEqual(v['prompt']['nodes'], ['y'])
if __name__ == '__main__': unittest.main()
