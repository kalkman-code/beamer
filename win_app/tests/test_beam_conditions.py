import os
import sys
import unittest

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from beam_conditions import time_values


class BeamConditionTimeTests(unittest.TestCase):
    def test_string_predicates_use_safe_hidden_time_defaults(self):
        for condition in ({"kind": "machine", "is": "computer"},
                          {"kind": "last_result", "is": "success"}):
            with self.subTest(condition=condition):
                self.assertEqual(time_values(condition), (540, 1020))

    def test_local_time_preserves_valid_minutes_and_replaces_invalid_values(self):
        self.assertEqual(time_values({"kind": "local_time", "is": 0, "end": 1439}), (0, 1439))
        self.assertEqual(time_values({"kind": "local_time", "is": "success", "end": 1440}), (540, 1020))


if __name__ == "__main__":
    unittest.main()
