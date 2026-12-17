#!/usr/bin/python3
import importlib.util
from pathlib import Path
import tempfile
import unittest
import uuid
import runpy
import time
import json
import os
from unittest.mock import patch

def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+".py"))
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    return mod

m=load("asr-maintenance-m17-adapter")
core=load("asr-maintenance-coordinator")
BOOT="a"*32
TARGET={"reflector":"M17-ABC","module":"C"}
FULL={**TARGET,"host":"127.0.0.1","port":17000,"encrypted":False}
STAMP=123456789

class Tests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.c=core.Coordinator(Path(t.name)/"state");self.c.initialize()
        self.sent=[];self.refs=[]

    def send(self,command,stamp):
        self.assertEqual(self.c.status()["state"],"busy")
        self.sent.append((command,stamp))

    def submit(self,prepare=lambda:True,observe=None,send=None):
        return m.submit(self.c,"m17_test","connect",FULL,BOOT,prepare,
                        send or self.send,observe or self.observe,created_ns=STAMP)

    def observe(self,ref):
        self.refs.append(ref)
        return False

    def test_exact_binding_and_recovery_no_replay(self):
        self.assertEqual(self.submit()["status"],"awaiting_verification")
        self.assertEqual(self.sent,[(format(STAMP,"x"),STAMP)])
        self.assertEqual(m.decode(self.refs[0]),(BOOT,"m17_test",format(STAMP,"x"),STAMP,"connect",TARGET,m.endpoint_digest(FULL)))
        self.assertEqual(self.c.status()["state"],"recovery_required")
        with self.assertRaises(core.Blocked):
            self.submit()
        def handler(ref):
            return m.recover(ref,BOOT,lambda b:{"requestedTarget":FULL,"confirmedTarget":FULL},lambda b:True,
                             lambda b,t:t==TARGET,lambda s,b,c,n,a,t:c==format(STAMP,"x") and n==STAMP)
        self.assertEqual(self.c.recover_verified({"configuration_write":handler},only_kind="configuration_write"),"succeeded")
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.c.status()["state"],"ready")
        with self.assertRaises(core.Blocked):
            self.submit()
        self.assertEqual(len(self.sent),1)

    def test_busy_and_preflight_refuse_without_mutation(self):
        with self.c.admit("backup",str(uuid.uuid4())) as op:
            op.start()
            with self.assertRaises(core.Blocked):
                self.submit()
            op.finish_verified()
        self.assertEqual(self.submit(prepare=lambda:False)["status"],"not_started")
        self.assertEqual(self.sent,[])
        self.assertEqual(self.c.status()["state"],"ready")

    def test_lost_send_retains_exact_reference(self):
        def lost(c,n):
            self.send(c,n)
            raise RuntimeError("lost acknowledgement")
        with self.assertRaises(RuntimeError):
            self.submit(send=lost)
        self.assertEqual(self.c.status()["state"],"recovery_required")
        with self.assertRaises(core.Blocked):
            self.c.recover_verified({"configuration_write":lambda ref:None})
        self.assertEqual(len(self.sent),1)

    def test_recovery_requires_boot_absent_queue_and_selection(self):
        ref=m.binding("m17_test","disconnect",None,BOOT,STAMP)
        for boot,absent,selected in (("b"*32,True,True),(BOOT,False,True),(BOOT,True,False)):
            self.assertIsNone(m.recover(ref,boot,lambda b:self.fail("read unsafe state"),
                lambda b:absent,lambda b,t:selected,lambda *args:True))
        self.assertIsNone(m.recover(ref,BOOT,lambda b:{},lambda b:True,lambda b,t:True,lambda *args:False))
        queue=iter((True,False))
        self.assertIsNone(m.recover(ref,BOOT,lambda b:{},lambda b:next(queue),lambda b,t:True,lambda *args:True))

    def test_immediate_verified_completion(self):
        self.assertEqual(self.submit(observe=lambda ref:True)["status"],"verified")
        self.assertEqual(self.c.status()["state"],"ready")

    def test_fixed_queue_writer_keeps_exact_durable_reference(self):
        control=load("asr-m17-bridge-control")
        adapter=runpy.run_path(str(Path(__file__).with_name("asr-maintenance-m17-adapter.py")))
        root=Path(self.c.directory).parent
        bridge={"id":"m17_test","permission":"approved",
                "commandPath":root/"command.json","selectionPath":root/"selection.json"}
        target={**TARGET,"host":"127.0.0.1","port":17000,"encrypted":False}
        proof={"read_state":lambda _:{"bridgeId":"m17_test","audioReady":True,
                "updatedEpoch":time.time(),"connectorStartedNs":time.time_ns()-1_000_000_000},
                "verified":lambda *args:False}
        with patch.object(control,"audit"):
            result=control.bound_m17_control(self.c,adapter,proof,bridge,"connect",target,"fixture",BOOT,observe_seconds=0)
            self.assertTrue(result["queued"])
            self.assertEqual(result["maintenanceStatus"],"awaiting_verification")
            queued=json.loads(bridge["commandPath"].read_text())
            self.assertEqual(queued["commandId"],result["commandId"])
            self.assertEqual(queued["createdNs"],result["createdNs"])
            self.assertEqual(control.saved_destination(bridge,expected_uid=os.geteuid()),target)
            self.assertEqual(self.c.status()["state"],"recovery_required")
            before=bridge["commandPath"].read_bytes()
            with self.assertRaises(core.Blocked):
                control.bound_m17_control(self.c,adapter,proof,bridge,"disconnect",None,"fixture",BOOT,observe_seconds=0)
            self.assertEqual(bridge["commandPath"].read_bytes(),before)

    def test_bounded_wait_verifies_connector_confirmation_in_request(self):
        control=load("asr-m17-bridge-control")
        adapter=runpy.run_path(str(Path(__file__).with_name("asr-maintenance-m17-adapter.py")))
        root=Path(self.c.directory).parent
        bridge={"id":"m17_test","permission":"approved",
                "commandPath":root/"command.json","selectionPath":root/"selection.json"}
        sleeps=[]
        def connector_consumes(_seconds):
            # The connector consumes the command during the second wait.
            sleeps.append(1)
            if len(sleeps) == 2:
                bridge["commandPath"].unlink()
        proof={"read_state":lambda _:{"bridgeId":"m17_test","audioReady":True,
                "updatedEpoch":time.time(),"connectorStartedNs":time.time_ns()-1_000_000_000},
                "verified":lambda *args:True}
        with patch.object(control,"audit"), patch.object(control.time,"sleep",side_effect=connector_consumes):
            result=control.bound_m17_control(self.c,adapter,proof,bridge,"disconnect",None,"fixture",BOOT,
                                             observe_seconds=5)
        self.assertFalse(result["queued"])
        self.assertEqual(result["maintenanceStatus"],"verified")
        self.assertEqual(self.c.status()["state"],"ready")
        self.assertEqual(len(sleeps),2)

    def test_actual_recovery_dispatcher_checks_selection_and_full_endpoint(self):
        control=load("asr-m17-bridge-control")
        adapter=runpy.run_path(str(Path(__file__).with_name("asr-maintenance-m17-adapter.py")))
        proof=runpy.run_path(str(Path(__file__).with_name("asr-maintenance-m17-proof.py")))
        root=Path(self.c.directory).parent
        full={**TARGET,"host":"127.0.0.1","port":17000,"encrypted":False}
        bridge={"id":"m17_test","permission":"approved","cardType":"m17_net",
                "approvedDestinations":[full],
                "commandPath":root/"command.json","selectionPath":root/"selection.json"}
        start=time.time_ns()-1_000_000_000
        state={"schema":1,"bridgeId":"m17_test","audioReady":True,
               "updatedEpoch":time.time(),"connectorStartedNs":start}
        proof["read_state"]=lambda _:state
        with patch.object(control,"audit"), patch.object(control,"saved_destination",
                side_effect=lambda b:json.loads(b["selectionPath"].read_text())["target"]):
            result=control.bound_m17_control(self.c,adapter,proof,bridge,"connect",full,"fixture",BOOT,observe_seconds=0)
            bridge["commandPath"].unlink()
            state.update(linkState="linked",digitalLinked=True,allstarLinked=True,
                         requestedTarget=full,confirmedTarget=dict(full,port=17001),
                         updatedEpoch=time.time(),commandReceipt={
                             "commandId":result["commandId"],"createdNs":result["createdNs"],
                             "action":"connect","disposition":"consumed"})
            recover=lambda:control.recover_m17_maintenance(self.c,adapter,proof,BOOT,lambda _:bridge)
            with self.assertRaises(core.Blocked):
                recover()
            self.assertEqual(self.c.status()["state"],"recovery_required")
            state["confirmedTarget"]=full
            # Even a consistently changed endpoint in current settings,
            # persistent selection and fresh connector state is not original proof.
            altered=dict(full,port=17001)
            bridge["approvedDestinations"]=[altered]
            control.persist_destination(bridge,altered)
            state.update(requestedTarget=altered,confirmedTarget=altered)
            with self.assertRaises(core.Blocked):
                recover()
            bridge["approvedDestinations"]=[full]
            control.persist_destination(bridge,full)
            state.update(requestedTarget=full,confirmedTarget=full)
            self.assertEqual(recover(),"succeeded")
            self.assertEqual(self.c.status()["state"],"ready")
            self.assertEqual(recover(),"nothing_pending")

    def test_invalid_reference(self):
        for ref in ("broker-unknown","m17:"+BOOT+":bad/name:1:d","m17:"+BOOT+":m17_test:01:d",
                    "m17:"+BOOT+":m17_test:1:c:M17-ABC:AA"):
            with self.assertRaises(ValueError):
                m.decode(ref)

if __name__=="__main__":
    unittest.main(verbosity=2)
