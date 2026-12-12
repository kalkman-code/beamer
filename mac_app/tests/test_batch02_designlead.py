"""Design controls and preview behaviour with synthetic settings."""

import importlib
import unittest


def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for module in ("test_designlead_styles", "test_designlead_state", "test_designlead_colours",
                   "test_designlead_shared"):
        suite.addTests(loader.loadTestsFromModule(importlib.import_module(f"mac_app.tests.{module}")))
    return suite


if __name__ == "__main__":
    unittest.main()
