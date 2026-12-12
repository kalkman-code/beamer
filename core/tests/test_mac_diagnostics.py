"""Check support-preview disposal without loading the Mac GUI."""

import unittest
from types import SimpleNamespace

from core.tests.app_methods import load_methods


class MacDiagnosticDisposalTests(unittest.TestCase):
    def test_closing_discards_the_snapshot_and_displayed_report(self):
        panel_type = load_methods(
            "mac_app/support_export.py", "SupportExportPanel", ["windowWillClose_"], {})
        panel = panel_type()
        panel._snapshot = {"diagnostics": {"events": [{"code": "connection_transition"}]}}
        displayed = ["synthetic report"]
        panel.text = SimpleNamespace(setString_=lambda text: displayed.__setitem__(0, text))
        panel.windowWillClose_(None)
        self.assertEqual(panel._snapshot, {})
        self.assertEqual(displayed[0], "")
        panel.windowWillClose_(None)
        self.assertEqual(panel._snapshot, {})


if __name__ == "__main__":
    unittest.main()
