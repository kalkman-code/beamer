import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import settings_ledger


class StateActivityTests(unittest.TestCase):
    def test_negative_states_stay_inactive(self):
        self.assertFalse(settings_ledger.state_is_active("Not paired"))
        self.assertFalse(settings_ledger.state_is_active("0 actions"))
        self.assertFalse(settings_ledger.state_is_active("Send on · receive off"))
        self.assertFalse(settings_ledger.state_is_active("Back button on · forward button off"))

    def test_design_section_starts_collapsed_and_refreshes_its_state_without_opening(self):
        import widgets

        state = ["Off"]
        content = widgets.stack()
        section = settings_ledger.CapabilitySection(
            "On screen", "Choose whether this screen animates crossings.",
            "design-on-screen", content, lambda: state[0])
        self.assertTrue(content.isHidden())
        self.assertEqual(section.row.state.text, "Off")
        state[0] = "On"
        section.refresh()
        self.assertEqual(section.row.state.text, "On")
        self.assertTrue(content.isHidden())
        section.toggle()
        self.assertFalse(content.isHidden())
        self.assertTrue(section.row.expanded)
        section.collapse()
        self.assertTrue(content.isHidden())
        self.assertFalse(section.row.expanded)
        self.assertEqual(section.row.state.text, "On")

    def test_a_secondary_zero_does_not_hide_an_active_state(self):
        self.assertTrue(settings_ledger.state_is_active(
            "1 of 1 phone connected · context shared with 0"))


if __name__ == "__main__":
    unittest.main()
