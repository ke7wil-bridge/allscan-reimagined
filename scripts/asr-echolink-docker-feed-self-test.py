import importlib.machinery,importlib.util,json,unittest,tempfile,os,stat
from pathlib import Path
from unittest.mock import patch

def load(name):
    p=Path(__file__).with_name(name+'.py'); l=importlib.machinery.SourceFileLoader(name,str(p)); s=importlib.util.spec_from_loader(l.name,l); m=importlib.util.module_from_spec(s); l.exec_module(m); return m
w=load('asr-echolink-docker-feed-writer'); t=load('asr-echolink-docker-transport')
class Feed(unittest.TestCase):
    def setUp(self):
        self.p=dict(schema=1,authority='asr_echolink_session',node='641890',generated=100,current={},sessions={})
    def raw(self): return json.dumps(self.p).encode()
    def test_valid(self): self.assertEqual(w.validate(self.raw(),102),self.p)
    def test_invalid(self):
        for k,v in [('schema',True),('node','674982'),('generated',95),('generated',101),('current',[]),('authority','bad')]:
            with self.subTest(k=k,v=v),self.assertRaises(ValueError): w.validate(json.dumps(dict(self.p,**{k:v})).encode(),100)
        with self.assertRaises(ValueError): w.validate(b'x'*(w.LIMIT+1),100)
    def test_disabled_no_write(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'out'
            with self.assertRaises(PermissionError): w.write_feed(self.raw(),root,os.getgid(),100,lambda:False)
            self.assertFalse(root.exists())
    def test_flag_symlink_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            flag=Path(d)/'flag'; flag.write_bytes(b'1\n'); flag.chmod(0o666); self.assertFalse(w.enabled(flag)); link=Path(d)/'link';link.symlink_to(flag); self.assertFalse(w.enabled(link))
    def test_handoff(self):
        with patch.object(t,'_exec') as x:
            t.publish_snapshot(self.p); args,kw=x.call_args; self.assertEqual(args[0],t.WEB); self.assertEqual(json.loads(kw['data']),self.p)
            with self.assertRaises(ValueError): t.publish_snapshot(dict(self.p,node='674982'))
            self.assertEqual(x.call_count,1)
    def test_invalidate_handoff(self):
        with patch.object(t,'_exec') as x:
            t.invalidate_feed()
            args,_=x.call_args
            self.assertEqual(args[0],t.WEB)
            self.assertEqual(args[1][-1],'--invalidate-feed')
    def test_invalidate_feed_only(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'out';root.mkdir(mode=0o750)
            feed=root/'sessions.json';feed.write_text('old');feed.chmod(0o640)
            marker=Path(d)/'enabled';marker.write_text('1')
            # Use fixture ownership, not host root.
            with patch.object(w,'trusted',side_effect=lambda m,k,gid=None: stat.S_IFMT(m.st_mode)==k and m.st_uid==os.geteuid() and not m.st_mode&0o022):
                w.invalidate_feed(root)
                w.invalidate_feed(root)
                self.assertFalse(feed.exists())
                self.assertTrue(marker.exists())
                feed.symlink_to(marker)
                with self.assertRaises(PermissionError):w.invalidate_feed(root)
                self.assertEqual(marker.read_text(),'1')
    def test_failure_not_advanced(self):
        with patch.object(t,'build_snapshot',return_value=self.p),patch.object(t,'publish_snapshot',side_effect=OSError):
            with self.assertRaises(OSError): t.publish_once({})
    @unittest.skipUnless(os.geteuid()==0,'root-only filesystem assertions; run in authorized existing container separately')
    def test_atomic_and_disable_race(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'out'; w.write_feed(self.raw(),root,os.getgid(),100,lambda:True); f=root/'sessions.json'; old=f.read_bytes(); self.assertEqual(stat.S_IMODE(f.stat().st_mode),0o640)
            self.p['generated']=101; active=iter([True,False]);
            with self.assertRaises(PermissionError): w.write_feed(self.raw(),root,os.getgid(),101,lambda:next(active))
            self.assertEqual(f.read_bytes(),old); self.assertEqual(list(root.iterdir()),[f])
    @unittest.skipUnless(os.geteuid()==0,'root-only filesystem assertions')
    def test_symlink_directory(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'out'; target=Path(d)/'target'; target.mkdir();root.symlink_to(target)
            with self.assertRaises(OSError):w.write_feed(self.raw(),root,os.getgid(),100,lambda:True)
            self.assertEqual(list(target.iterdir()),[])
if __name__=='__main__':unittest.main()
