"""A switch or way tile that starts off must say so to VoiceOver. Hide addresses had no
accessibility value until first toggled because nothing assigned its initial state."""

import unittest

from tools.onerow_mac_inventory import AppKit, widgets


class SwitchAccessibilityValueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_a_new_switch_reports_off(self):
        switch = widgets.Switch("A switch")
        self.assertEqual(switch.view.accessibilityValue(), 0)

    def test_assigning_off_to_an_off_switch_keeps_reporting_off(self):
        switch = widgets.Switch("A switch")
        switch.value = False
        self.assertEqual(switch.view.accessibilityValue(), 0)
        switch.value = True
        self.assertEqual(switch.view.accessibilityValue(), 1)

    def test_a_new_way_tile_reports_unticked(self):
        tile = widgets.WayTile("A way in")
        self.assertEqual(tile.view.accessibilityValue(), 0)


if __name__ == "__main__":
    unittest.main()
