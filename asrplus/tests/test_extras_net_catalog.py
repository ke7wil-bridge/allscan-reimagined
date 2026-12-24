#!/usr/bin/env python3
"""Optional destination catalog: names only, fixed-bridge destinations left out."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "extras" / "net-catalog"))
import net_catalog  # noqa: E402


class CatalogTest(unittest.TestCase):
    def test_filters_fixed_encrypted_and_address_details(self):
        config = {"bridges": [
            {"mode": "ysf", "cardType": "standard", "fixedDestination": "12345"},
            {"mode": "m17", "cardType": "standard", "m17Reflector": "M17-ABC", "m17Module": "A"},
        ]}
        data = net_catalog.build(config, {
            "ysf": "12345;Home;x;127.0.0.1;42000\n54321;Other;x;192.0.2.1;42000\n",
            "m17": json.dumps({"reflectors": [{"designator": "M17-ABC", "modules": ["A", "B", "C"],
                                               "encrypted": ["C"], "ipv4": "192.0.2.2"}]}),
            "p25": json.dumps({"reflectors": [{"designator": 1234, "ipv4": "192.0.2.3"},
                                              {"designator": 10999}]}),
        })
        self.assertEqual(data["modes"]["ysf"], [{"value": "54321", "label": "Other"}])
        self.assertEqual(data["modes"]["m17"], [{"value": "M17-ABC B", "label": "M17-ABC B"}])
        self.assertEqual(data["modes"]["p25"], [{"value": "1234", "label": "1234"}])
        self.assertEqual(data["modes"]["dmr"], [])
        self.assertNotIn("192.0.2.", json.dumps(data))


if __name__ == "__main__":
    unittest.main()
