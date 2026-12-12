"""A queued update result must respect the setting when the main thread handles it."""

from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import kvm_bridge_app
import test_crossing_page_machines as fixture


class QueuedUpdateTests(fixture.Page):
    def _tray(self, window):
        tray = SimpleNamespace(controller=self.controller, control_window=window, update_url=None,
                               update_notice=None, tray_menu=mock.Mock())
        window.update_notice_handler = lambda notice: kvm_bridge_app.TrayApp._refresh_update_header(tray, notice)
        return tray

    def test_disabling_checks_clears_an_existing_update_without_a_later_check(self):
        window = self.build([])
        tray = self._tray(window)
        window.update_checker = kvm_bridge_app.updates.Checker(
            kvm_bridge_app.VERSION, lambda: self.controller.cfg.check_updates,
            lambda found: kvm_bridge_app.TrayApp._update_found(tray, found),
        )
        kvm_bridge_app.TrayApp._update_found(tray, ("99.0.0", "https://example.invalid/new-release"))
        self.assertIsNotNone(tray.update_url)
        tray.tray_menu.refresh.reset_mock()
        with mock.patch.object(window, "show_update", wraps=window.show_update) as show_update:
            window._set_check_updates(False)
        show_update.assert_called_once_with(None, manual=False)

        self.assertFalse(self.controller.cfg.check_updates)
        self.assertIsNone(tray.update_url)
        self.assertIsNone(tray.update_notice)
        tray.tray_menu.refresh.assert_called_once_with()
        self.assertIsNone(window.update_url)
        self.assertTrue(window.update_notice.view.isHidden())

    def test_a_queued_new_release_cannot_restore_download_after_checks_are_disabled(self):
        window = self.build([])
        self.controller.update_config(replace(self.controller.cfg, check_updates=False))
        tray = self._tray(window)
        tray.update_url = "https://example.invalid/previous-release"

        with mock.patch.object(window, "show_update", wraps=window.show_update) as show_update:
            kvm_bridge_app.TrayApp._update_found(tray, ("99.0.0", "https://example.invalid/new-release"))
        show_update.assert_called_once_with(None, manual=False)

        self.assertIsNone(tray.update_url)
        self.assertIsNone(tray.update_notice)
        tray.tray_menu.refresh.assert_called_once_with()
        self.assertIsNone(window.update_url)
        self.assertTrue(window.update_notice.view.isHidden())


if __name__ == "__main__":
    import unittest
    unittest.main()
