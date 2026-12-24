import unittest
import favorites_sync as f

A = '[general]\n\nlabel[] = "A one"\ncmd[] = "rpt cmd %node% ilink 3 1"\n\nlabel[] = "B two"\ncmd[] = "rpt cmd %node% ilink 3 2"\n'

class T(unittest.TestCase):
    def test_roundtrip_and_fingerprint(self):
        e = f.parse(A)
        self.assertEqual(len(e), 2)
        self.assertEqual(f.parse(f.render(e)), e)
        self.assertEqual(f.fingerprint(e), f.fingerprint(f.parse(A)))
        self.assertNotEqual(f.fingerprint(e), f.fingerprint(e[:1]))
    def test_malformed(self):
        for bad in ('label[] = "x"\n', 'cmd[] = "x"\n', 'junk\n', 'label[] = "a"\nlabel[] = "b"\n',
                    'label[] = "a\x01"\ncmd[] = "b"\n', 'label[] = "%s"\ncmd[] = "c"\n' % ('x' * 301)):
            with self.assertRaises(ValueError): f.parse(bad)
        with self.assertRaises(ValueError):
            f.parse(''.join('label[] = "l%d"\ncmd[] = "c"\n' % i for i in range(501)))
    def test_state_and_diff(self):
        m = f.parse(A); n = [m[0], ('B two', 'other'), ('C', 'c')]
        self.assertEqual(f.sync_state(m, None), 'offline')
        self.assertEqual(f.sync_state(m, m), 'in_sync')
        self.assertEqual(f.sync_state(m, n), 'differs')
        d = f.diff(m, n)
        self.assertEqual(d['only_node'], [('C', 'c')])
        self.assertEqual(d['changed'], [('B two', m[1][1], 'other')])
    def test_reconcile(self):
        m = f.parse(A); n = [m[0], ('B two', 'other'), ('C', 'c')]
        self.assertEqual(f.reconcile(m, n), m)
        self.assertEqual(f.reconcile(m, n, use='node'), n)
        self.assertEqual(f.reconcile(m, n, {'B two': 'node', 'C': 'master'}, 'merge'), [m[0], ('B two', 'other')])
        self.assertEqual(f.reconcile(m, n, {'C': 'node'}, 'merge'), m + [('C', 'c')])
        self.assertEqual(f.reconcile(m, n, {'A one': 'drop'}, 'merge')[0], m[1])
        with self.assertRaises(ValueError): f.reconcile(m, n, {'A one': 'x'}, 'merge')
    def test_offline_catchup_no_silent_overwrite(self):
        m = f.parse(A); old = m[:1]; edited = [m[0], ('Local', 'x')]
        ack = {'stale': f.fingerprint(old), 'edited': f.fingerprint(old)}
        r = f.pending_push(m, {'stale': old, 'edited': edited, 'ok': m, 'down': None}, ack)
        self.assertEqual(r, {'push': ['stale'], 'hold': ['edited']})
if __name__ == '__main__': unittest.main()
