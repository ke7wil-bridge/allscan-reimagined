import unittest
import favorites_service as s
import favorites_sync as f

M = [('A', 'a'), ('B', 'b')]

class T(unittest.TestCase):
    def test_payload_roundtrip(self):
        p = s.build_payload(M, True, 5)
        e, ack = s.apply_payload(p, [], 4)
        self.assertEqual(e, M); self.assertTrue(ack['ok'] and ack['applied'])
        self.assertEqual(ack['fingerprint'], f.fingerprint(M))
    def test_disabled_sends_no_list(self):
        p = s.build_payload(M, False, 1)
        self.assertNotIn('entries', p)
        e, ack = s.apply_payload(p, [('X', 'x')], 0)
        self.assertIsNone(e); self.assertFalse(ack['applied'])
    def test_refuses_bad_input(self):
        cur = [('X', 'x')]
        for p in ({}, {'key': s.SETTING_KEY, 'seq': 'a'}, None,
                  {**s.build_payload(M, True, 2), 'fingerprint': 'bad'},
                  {**s.build_payload(M, True, 2), 'entries': [['A']]},
                  {**s.build_payload(M, True, 2), 'entries': [['A', 'x' * 400]], 'fingerprint': f.fingerprint([('A', 'x' * 400)])}):
            e, ack = s.apply_payload(p, cur)
            self.assertIsNone(e); self.assertFalse(ack['ok'])
    def test_replay_refused(self):
        e, ack = s.apply_payload(s.build_payload(M, True, 3), [], 3)
        self.assertIsNone(e); self.assertEqual(ack['error'], 'Replay')
    def test_status_off_by_default(self):
        self.assertEqual(s.status(M, {'n': M}, {}, False), {'enabled': False, 'nodes': [], 'prompt': None})
    def test_status_lights_and_prompt(self):
        edited = [M[0], ('Local', 'x')]
        nodes = {'ok': M, 'down': None, 'stale': M[:1], 'edited': edited}
        ack = {'stale': f.fingerprint(M[:1]), 'edited': f.fingerprint(M[:1])}
        st = s.status(M, nodes, ack, True)
        lights = {r['node']: r['light'] for r in st['nodes']}
        self.assertEqual(lights, {'ok': 'green', 'down': 'grey', 'stale': 'amber', 'edited': 'amber'})
        self.assertEqual(st['prompt']['nodes'], ['edited'])
        self.assertTrue([r for r in st['nodes'] if r['node'] == 'stale'][0]['will_push'])
        self.assertEqual(st['prompt']['diffs']['edited']['only_node'], [['Local', 'x']])
    def test_resolve(self):
        n = [M[0], ('B', 'z')]
        self.assertEqual(s.resolve(M, n, 'node'), n)
        self.assertEqual(s.resolve(M, n, 'merge', {'B': 'node'}), n)
if __name__ == '__main__': unittest.main()
