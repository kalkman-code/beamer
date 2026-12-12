import unittest

from core.readiness import input_capture


class InputCaptureReadiness(unittest.TestCase):
    def test_missing_permission_copy_matches_the_remaining_count(self):
        one_missing = input_capture(False, False, False, "", 1).text
        both_missing = input_capture(False, False, False, "", 2).text
        self.assertIn("remaining permission", one_missing)
        self.assertNotIn("keyboard", one_missing.casefold())
        self.assertIn("control this Mac", one_missing)
        self.assertIn("both permissions separately", both_missing)
