"""An offer that arrives while the Mobile page is open redraws the phone rows at once (1.6 review)."""

import unittest
from types import SimpleNamespace
from unittest import mock

from core import receiver
import kvm_bridge_win


class OfferRefreshTests(unittest.TestCase):
    def window(self, page="mobile", visible=True, minimized=False):
        return SimpleNamespace(_page=page, isVisible=lambda: visible, isMinimized=lambda: minimized,
                               mobile_page=mock.Mock())

    def test_open_mobile_page_redraws_its_phone_rows(self):
        window = self.window()
        kvm_bridge_win.WindowsApplication._on_reverse_offers_changed(window)
        window.mobile_page.refresh_reverse_controls.assert_called_once_with()

    def test_other_page_or_hidden_window_waits_for_the_next_open(self):
        for window in (self.window(page="crossing"), self.window(visible=False), self.window(minimized=True)):
            kvm_bridge_win.WindowsApplication._on_reverse_offers_changed(window)
            window.mobile_page.refresh_reverse_controls.assert_not_called()

    def test_bridge_has_the_signal_and_the_responder_takes_the_callback(self):
        self.assertTrue(hasattr(kvm_bridge_win.StatusBridge, "reverse_offers_changed"))
        import inspect
        self.assertIn("reverse_status", inspect.signature(receiver.LinkResponder.__init__).parameters)


if __name__ == "__main__":
    unittest.main()
