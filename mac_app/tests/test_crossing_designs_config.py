import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config


def load(extra):
    raw = {"host": "192.0.2.3", "port": 24820, "auth_token": "t", **extra}
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "config.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(raw, handle)
        return config.load_config(path)


class CrossingDesignsConfigTests(unittest.TestCase):
    def test_a_file_from_before_per_crossing_designs_keeps_its_one_design_as_the_default(self):
        cfg = load({"crossing": {"glow_style": "beam", "glow_colour": "sunset"}})
        self.assertEqual(cfg.crossing["crossing_designs"], {})
        self.assertEqual((cfg.crossing["glow_style"], cfg.crossing["glow_colour"]), ("beam", "sunset"))

    def test_saved_overrides_load_and_invalid_ones_are_dropped(self):
        good = {"AAAAAAAAAAAAAAAAAAAAAA:notch": {"glow_style": "beam"}}
        cfg = load({"crossing": {"crossing_designs": {**good, "bad": {"glow_style": "nope"}}}})
        self.assertEqual(cfg.crossing["crossing_designs"], good)


if __name__ == "__main__":
    unittest.main()
