import importlib.util, json, pathlib, os, tempfile, time, unittest
from unittest.mock import patch
from types import SimpleNamespace
p=pathlib.Path(__file__).with_name("asr-host-bridge-clients.py")
s=importlib.util.spec_from_file_location("collector",p); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
class Test(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
  self.d=pathlib.Path(self.tmp.name); self.now=int(time.time())
  self.roster=self.d/"dmr-clients.json"; self.health=self.d/"tgif-health"
  self.roster.write_text(json.dumps({"clients":[{"connected":True,"callsign":"N7TEST","last_seen_epoch":self.now}]," _unused":0,"_asr_meta":{"clients":{"kind":"current"}}}))
  self.spec={"mode":"dmr","source":{"type":"json_file","path":str(self.roster),"healthPath":str(self.health)}}
  self.inv="a"*32
 def check(self,msg,age=0,active=True):
  a=SimpleNamespace(stdout=f"ActiveState={'active' if active else 'failed'}\nSubState=running\nInvocationID={self.inv}\n")
  b=SimpleNamespace(stdout=json.dumps({"__REALTIME_TIMESTAMP":str((self.now-age)*1000000),"MESSAGE":msg}))
  return patch.object(m.subprocess,"run",side_effect=[a,b])
 def test_missing_health_explicit_outage(self):
  with self.check("DMR, Connection to the master has timed out, retrying connection"):
   with self.assertRaises(m.UpstreamUnavailable):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_missing_health_online_is_failure(self):
  with self.check("TGIF DMR session configured and online"):
   with self.assertRaises(FileNotFoundError):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_stale_outage_evidence(self):
  with self.check("TGIF DMR socket lost",age=151):
   with self.assertRaises(FileNotFoundError):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_dead_service(self):
  with self.check("TGIF DMR socket lost",active=False):
   with self.assertRaises(FileNotFoundError):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_stale_roster(self):
  os.utime(self.roster,(self.now-91,self.now-91))
  with self.check("TGIF DMR socket lost"):
   with self.assertRaises(FileNotFoundError):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_corrupt_roster(self):
  self.roster.write_text("not json")
  with self.check("TGIF DMR socket lost"):
   with self.assertRaises(FileNotFoundError):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_unsafe_health(self):
  self.health.symlink_to(self.roster)
  with self.check("TGIF DMR socket lost"):
   with self.assertRaisesRegex(m.CollectorError,"unsafe"):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_recovery(self):
  self.health.touch()
  self.assertEqual(m.collect_bridge("dmr_1001",self.spec,self.now,180)["clients"][0]["callsign"],"N7TEST")
 def test_stale_health_explicit_outage(self):
  self.health.touch(); os.utime(self.health,(self.now-181,self.now-181))
  with self.check("TGIF DMR socket lost"):
   with self.assertRaises(m.UpstreamUnavailable):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_stale_health_no_evidence(self):
  self.health.touch(); os.utime(self.health,(self.now-181,self.now-181))
  with self.check("TGIF DMR session configured and online"):
   with self.assertRaisesRegex(m.CollectorError,"stale"):m.collect_bridge("dmr_1001",self.spec,self.now,180)
 def test_run_prolonged_outage_recovery_and_real_failure(self):
  import contextlib,io
  out=self.d/"out"; out.mkdir(); out.chmod(0o755)
  old=pathlib.Path.lstat
  def stat_out(p):
   st=old(p)
   if p==out:
    return SimpleNamespace(st_mode=st.st_mode,st_uid=0)
   return st
  def write(p,payload):p.write_text(json.dumps(payload))
  config={"bridges":{"dmr_1001":self.spec,"ysf_1002":{"mode":"ysf"}}}
  def collect(bridge,spec,now,age):
   if bridge=="dmr_1001" and state[0]=="offline":raise m.UpstreamUnavailable("TGIF")
   if bridge=="dmr_1001" and state[0]=="broken":raise m.CollectorError("local producer broken")
   return {"schema":1,"bridgeId":bridge,"mode":spec["mode"],"updatedEpoch":now,"clients":[]}
  state=["online"]; logs=io.StringIO(); errors=io.StringIO()
  with patch.object(m,"DEFAULT_OUTPUT",out),patch.object(m,"load_config",return_value=config),patch.object(pathlib.Path,"lstat",stat_out),patch.object(m,"atomic_json",side_effect=write),patch.object(m,"collect_bridge",side_effect=collect),contextlib.redirect_stdout(logs),contextlib.redirect_stderr(errors):
   self.assertEqual(m.run(self.d/"cfg",self.now),0)
   self.assertTrue((out/"dmr_1001.json").exists())
   state[0]="offline"
   for i in range(229):
    self.assertEqual(m.run(self.d/"cfg",self.now+20*i),0)
    self.assertFalse((out/"dmr_1001.json").exists())
    self.assertTrue((out/"ysf_1002.json").exists())
   self.assertEqual(logs.getvalue().count("upstream unavailable"),1)
   state[0]="online"
   self.assertEqual(m.run(self.d/"cfg",self.now+4580),0)
   self.assertTrue((out/"dmr_1001.json").exists())
   self.assertEqual(logs.getvalue().count("roster recovered"),1)
   state[0]="broken"
   self.assertEqual(m.run(self.d/"cfg",self.now+4600),1)
   self.assertFalse((out/"dmr_1001.json").exists())
   self.assertTrue((out/"ysf_1002.json").exists())
   self.assertIn("local producer broken",errors.getvalue())
if __name__=="__main__":unittest.main(verbosity=2)
