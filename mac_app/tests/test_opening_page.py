"""The setup override picks the opening page once, on the run's first open; later opens keep the page.
Offscreen only: nothing is ordered front or activated."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window


class OpeningPageTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        real_window = self.control.window

        class Unshown:
            def __getattr__(self, name):
                return getattr(real_window, name)

            def makeKeyAndOrderFront_(self, sender):
                pass

        patches = [
            mock.patch.object(kvm_bridge_app, "accessibility_granted", return_value=False),
            mock.patch.object(kvm_bridge_app, "post_event_granted", return_value=True),
            mock.patch.object(kvm_bridge_app, "input_monitoring_granted", return_value=True),
            mock.patch.object(self.control, "window", Unshown()),
            mock.patch.object(AppKit, "NSApp", mock.Mock()),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_view_menu_page_is_not_overridden_when_setup_is_incomplete(self):
        sender = mock.Mock()
        sender.tag.return_value = kvm_bridge_app.pages.KEYS.index("design")
        self.control.showPage_(sender)
        self.assertEqual(self.control.page, "design")

    def test_a_later_open_keeps_the_page_the_window_was_on(self):
        self.control.show()
        self.control._select_page("design")
        self.control.show()
        self.assertEqual(self.control.page, "design")

    def test_the_first_open_still_starts_on_readiness_when_setup_is_incomplete(self):
        self.control.opened = False
        self.control._select_page("design")
        self.control.show()
        self.assertEqual(self.control.page, "readiness")

    def test_a_paired_phone_counts_as_paired(self):
        phone = [{"id": "p", "port": 0, "platform": "ios"}]
        with mock.patch.object(self.control.controller.book, "read", return_value=phone), \
                mock.patch.object(kvm_bridge_app, "accessibility_granted", return_value=True):
            self.assertEqual(self.control._opening_page("design"), "design")


if __name__ == "__main__":
    unittest.main()
