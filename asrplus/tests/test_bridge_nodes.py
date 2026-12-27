"""Digital bridge node numbers come from ASR's config, not fixed 1001-1005."""
import importlib.machinery
import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))


def load():
    loader = importlib.machinery.SourceFileLoader("asrplus_status_nodes_test", str(ROOT / "controller/asrplus-status"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


STATUS = load()


class BridgeNodeTests(unittest.TestCase):
    def tearDown(self):
        STATUS.load_bridge_nodes({})

    def test_stock_numbers_without_config(self):
        self.assertEqual(STATUS.load_bridge_nodes({}), {"dmr": "1001", "ysf": "1002", "p25": "1003", "m17": "1004", "nxdn": "1005", "dstar": "1007"})

    def test_config_node_numbers_win(self):
        nodes = STATUS.load_bridge_nodes({"bridges": [
            {"id": "dmr", "mode": "dmr", "node": "1101"},
            {"id": "m17", "mode": "m17", "node": "1104"},
            {"id": "net", "mode": "dmr", "cardType": "unified_net", "node": "1999"}]})
        self.assertEqual((nodes["dmr"], nodes["m17"], nodes["ysf"]), ("1101", "1104", "1002"))

    def test_dstar_card_gets_its_own_configured_node(self):
        nodes = STATUS.load_bridge_nodes({"bridges": [{"id": "dstar", "mode": "dstar", "node": "1106"}]})
        self.assertEqual(nodes["dstar"], "1106")
        self.assertIn("dstar", STATUS.BRIDGE_ORDER)

    def test_bad_or_duplicate_numbers_keep_stock_map(self):
        for bridges in ([{"mode": "dmr", "node": "1002"}], [{"mode": "dmr", "node": "9; x"}], [{"mode": "dmr", "node": "1999"}]):
            self.assertEqual(STATUS.load_bridge_nodes({"bridges": bridges})["dmr"], "1001")


if __name__ == "__main__":
    unittest.main()
