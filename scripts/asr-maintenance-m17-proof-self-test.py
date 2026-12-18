#!/usr/bin/python3
import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location("proof",Path(__file__).with_name("asr-maintenance-m17-proof.py"))
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
NOW=1000
CREATED=999_000_000_000
TARGET={"reflector":"M17-ABC","module":"A"}


class Tests(unittest.TestCase):
    def state(self,action="connect"):
        connected=action=="connect"
        return {"schema":1,"bridgeId":"m17_test","audioReady":True,
                "updatedEpoch":999.5,"connectorStartedNs":990_000_000_000,
                "commandReceipt":{"commandId":"abc","createdNs":CREATED,"action":action,"disposition":"consumed"},
                "linkState":"linked" if connected else "disconnected",
                "digitalLinked":connected,"allstarLinked":connected,
                "requestedTarget":TARGET if connected else None,"confirmedTarget":TARGET if connected else None}

    def check(self,state,action="connect"):
        return p.verified(state,"m17_test","abc",CREATED,action,TARGET if action=="connect" else None,now=NOW)

    def test_connect_and_disconnect(self):
        self.assertTrue(self.check(self.state()))
        self.assertTrue(self.check(self.state("disconnect"),"disconnect"))

    def test_queued_or_partial_is_not_completion(self):
        for changed in ({"linkState":"connecting"},{"digitalLinked":False},{"allstarLinked":None},
                        {"confirmedTarget":{"reflector":"M17-ABC","module":"B"}},
                        {"commandReceipt":None}):
            self.assertFalse(self.check(dict(self.state(),**changed)))

    def test_stale_discarded_or_wrong_invocation(self):
        for changed in ({"updatedEpoch":990},{"updatedEpoch":1001},{"updatedEpoch":float("nan")},
                        {"connectorStartedNs":CREATED},{"bridgeId":"other_bridge"}):
            self.assertFalse(self.check(dict(self.state(),**changed)))
        for changed in ({"commandId":"def"},{"createdNs":CREATED-1},{"disposition":"discarded"},{"action":"disconnect"}):
            state=self.state()
            state["commandReceipt"].update(changed)
            self.assertFalse(self.check(state))

    def test_disconnect_requires_both_links_down(self):
        for changed in ({"allstarLinked":True},{"digitalLinked":True},{"linkState":"disconnecting"},
                        {"confirmedTarget":TARGET}):
            self.assertFalse(self.check(dict(self.state("disconnect"),**changed),"disconnect"))


if __name__=="__main__":
    unittest.main(verbosity=2)
