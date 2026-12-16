"""Post-merge Direction B journeys in an unordered synthetic Mac window."""

import unittest
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
import settings_ledger


class Polish16MTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.tile_hover.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_first_empty_destination_is_named_and_recovers_after_disconnect(self):
        control = self.control
        control._select_page("transfers")
        peer = bytes([19]) * 16
        with mock.patch.object(control.controller, "file_peers", return_value=[]):
            control._refresh_files()
            self.assertEqual(control.files_peer.titleOfSelectedItem(), "No supported device connected")
            self.assertFalse(control.files_peer.isEnabled())
            self.assertIsNone(control._selected_file_peer())
        with mock.patch.object(control.controller, "file_peers", return_value=[(peer, "Synthetic desktop")]):
            control._refresh_files()
            self.assertEqual(control.files_peer.titleOfSelectedItem(), "Synthetic desktop")
            self.assertTrue(control.files_peer.isEnabled())
            self.assertEqual(control._selected_file_peer(), peer)
        with mock.patch.object(control.controller, "file_peers", return_value=[]):
            control._refresh_files()
            self.assertEqual(control.files_peer.titleOfSelectedItem(), "No supported device connected")
            self.assertFalse(control.files_peer.isEnabled())
            self.assertTrue(all(not button.view.isEnabled() for button in control.files_send_buttons))

    def test_short_inline_summary_keeps_its_control_on_the_same_row(self):
        control = self.control
        control._select_page("features")
        root = control.feature_modules["idle-pointer"]
        row = getattr(root, "list_row_owner", None) or root.arrangedSubviews()[0].list_row_owner
        self.assertIs(row.control, control.pointer_box.view)
        for width in (640, 900, 1300, 640):
            control.window.setContentSize_((width, 720))
            control.windowDidResize_(None)
            settle(control.window)
            with self.subTest(width=width):
                self.assertEqual(row.line.orientation(), AppKit.NSUserInterfaceLayoutOrientationHorizontal)
                title = row.title.view.convertRect_toView_(row.title.view.bounds(), row.line)
                control_rect = row.control.convertRect_toView_(row.control.bounds(), row.line)
                self.assertFalse(AppKit.NSIntersectsRect(title, control_rect))
                block = row.reading.convertRect_toView_(row.reading.bounds(), row.line)
                self.assertAlmostEqual(AppKit.NSMidY(block), AppKit.NSMidY(control_rect), delta=1)
                self.assertLessEqual(max(block.size.height, control_rect.size.height), 80)
                self.assertGreaterEqual(row.view.bounds().size.height, settings_ledger.SETTINGS_ROW_HEIGHT)
                self.assertLessEqual(row.view.bounds().size.height, 80)
                self.assertFalse(control.window.isVisible())


if __name__ == "__main__":
    unittest.main()
