"""Native update notice, built offscreen with synthetic settings."""

from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import kvm_bridge_app as kvm
import settings_store
import test_crossing_page_machines as fixture
from core import updates


FOUND = updates.Release("1.5.11", "https://github.com/kalkman-code/beamer/releases/tag/v1.5.11")


class UpdateNoticeTest(fixture.Page):
    def _attach_tray(self, window):
        tray = SimpleNamespace(controller=self.controller, control_window=window,
                               tray_menu=mock.Mock(), update_notice=None, update_url=None)
        window.update_handler = lambda found, manual=False: kvm.TrayApp._update_found(tray, found, manual=manual)
        window.update_notice_handler = lambda notice: kvm.TrayApp._refresh_update_header(tray, notice)
        return tray
    def test_hidden_notice_does_not_keep_a_width_link_to_the_window(self):
        window = self.build([])
        notice = window.update_notice.view

        def window_width_links():
            pending = [window.window.contentView()]
            links = []
            while pending:
                view = pending.pop()
                pending.extend(view.subviews())
                links.extend(constraint for constraint in view.constraints()
                             if constraint.isActive() and constraint.firstItem() == notice
                             and constraint.firstAttribute() == kvm.AppKit.NSLayoutAttributeWidth
                             and constraint.secondAttribute() == kvm.AppKit.NSLayoutAttributeWidth)
            return links

        self.assertTrue(notice.isHidden())
        self.assertEqual(window_width_links(), [])
        window.show_update(FOUND)
        self.assertFalse(notice.isHidden())
        self.assertEqual(len(window_width_links()), 1)
        window.dismissUpdate_(None)
        self.assertTrue(notice.isHidden())
        self.assertEqual(window_width_links(), [])
        window.show_update_check("available", FOUND)
        self.assertFalse(notice.isHidden())
        self.assertEqual(len(window_width_links()), 1)

    def test_failure_from_the_last_run_is_shown_with_a_way_to_download(self):
        window = self.build([])
        failed = kvm.update_runtime.status_text("failed")
        tray = SimpleNamespace(control_window=window, notices=mock.Mock())
        kvm.TrayApp._show_previous_update_failure(tray, FOUND)
        tray.notices.post.assert_called_once()
        self.assertEqual(tray.notices.post.call_args.args[1], failed)
        window.show_update(FOUND)
        self.assertEqual(window.update_status.view.stringValue(), failed)
        self.assertFalse(window.update_page_notes.view.isHidden())
        self.assertTrue(window.update_button.view.isEnabled())

    def test_quiet_patch_stays_on_updates_page_even_when_explicitly_requested(self):
        window = self.build([])
        quiet = updates.newer_release("1.5.10", {"tag_name": "v1.5.12"})
        window.show_update(quiet)
        self.assertTrue(window.update_notice.view.isHidden())
        self.assertFalse(window.update_button.view.isHidden())
        self.assertFalse(window.update_page_notes.view.isHidden())
        self.assertIn("1.5.12", window.update_status.view.stringValue())
        window._set_check_updates(False)
        window.show_update_check("available", quiet)
        self.assertTrue(window.update_notice.view.isHidden())
        self.assertIn("1.5.12", window.update_status.view.stringValue())

    def test_quiet_patch_does_not_change_menu_header_but_important_release_does_once(self):
        window = self.build([])
        tray = self._attach_tray(window)
        window.update_handler(updates.newer_release("1.5.10", {"tag_name": "v1.5.11"}))
        self.assertIsNone(tray.update_notice)
        important = updates.newer_release("1.5.10", {
            "tag_name": "v1.5.12", "body": "<!-- beamer-notify: important -->"})
        window.update_handler(important)
        self.assertEqual(tray.update_notice[:2], important[:2])
        window.dismissUpdate_(None)
        window.update_handler(important)
        self.assertTrue(window.update_notice.view.isHidden())
        self.assertIsNone(tray.update_notice)

    def test_explicit_check_resurfaces_a_dismissed_action_until_dismissed_again(self):
        window = self.build([])
        window.show_update(FOUND)
        window.dismissUpdate_(None)
        window._set_check_updates(False)
        window.show_update_check("available", FOUND)
        self.assertFalse(window.update_notice.view.isHidden())
        window.dismissUpdate_(None)
        self.assertTrue(window.update_notice.view.isHidden())

    def test_manual_check_is_visible_and_works_when_automatic_checks_are_off(self):
        window = self.build([])
        window._set_check_updates(False)
        window.update_checker = mock.Mock()
        self.assertFalse(window.check_updates_button.view.isHidden())
        self.assertEqual(window.check_updates_button.view.title(), "Check for updates")
        window.check_updates_button.view.performClick_(None)
        window.update_checker.check_now.assert_called_once_with(manual=True)
        self.assertFalse(self.controller.cfg.check_updates)
        self.assertFalse(window.check_updates_button.view.isEnabled())
        window.show_update_check("available", FOUND)
        self.assertFalse(window.update_notice.view.isHidden())
        self.assertFalse(window.update_button.view.isHidden())
        self.assertIn("1.5.11", window.update_status.view.stringValue())
        self.assertTrue(window.check_updates_button.view.isEnabled())

    def test_manual_check_reports_no_update_and_retryable_failure(self):
        window = self.build([])
        window.show_update_check("current", None)
        self.assertIn("up to date", window.update_status.view.stringValue())
        window.show_update_check("checking", None)
        self.assertFalse(window.check_updates_button.view.isEnabled())
        window.show_update_check("failed", None)
        self.assertIn("try again", window.update_status.view.stringValue())
        self.assertTrue(window.check_updates_button.view.isEnabled())

    def test_update_notice_has_an_explicit_update_action(self):
        window = self.build([])
        workspace = mock.Mock()
        with mock.patch.object(kvm.AppKit, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: workspace)):
            window.show_update(FOUND)
            window.update_action.view.performClick_(None)
        self.assertEqual(workspace.openURL_.call_args.args[0].absoluteString(), FOUND[1])

    def test_dismissal_survives_rebuilding_and_other_settings_changes(self):
        window = self.build([])
        window.show_update(FOUND, manual=True)
        self.assertFalse(window.update_notice.view.isHidden())
        self.assertFalse(window.window.isVisible())
        window.dismissUpdate_(None)
        self.assertTrue(window.update_notice.view.isHidden())
        self.assertEqual(self.store.current()["dismissed_update_version"], "1.5.11")
        cfg = self.store.save(settings_store.config_to_raw(self.controller.cfg))
        self.controller.update_config(cfg)
        self.store._cache = None
        window = self.build([])
        window.show_update(FOUND)
        self.assertTrue(window.update_notice.view.isHidden())
        window.show_update(updates.Release("1.5.12", FOUND[1]))
        self.assertFalse(window.update_notice.view.isHidden())

    def test_switching_off_hides_the_notice_and_late_answers(self):
        window = self.build([])
        window.show_update(FOUND)
        window._set_check_updates(False)
        self.assertFalse(self.controller.cfg.check_updates)
        self.assertTrue(window.update_notice.view.isHidden())
        window.show_update(FOUND)
        self.assertTrue(window.update_notice.view.isHidden())
        self.assertIsNone(window.update_url)

    def test_switching_off_clears_the_tray_download_action(self):
        window = self.build([])
        tray = self._attach_tray(window)
        window.update_handler(FOUND)
        self.assertEqual(tray.update_notice[:2], FOUND[:2])
        window._set_check_updates(False)
        self.assertIsNone(tray.update_url)
        self.assertIsNone(tray.update_notice)
        window.update_handler(FOUND)
        self.assertIsNone(tray.update_notice)

    def test_dismissal_clears_global_actions_but_keeps_the_manually_found_download(self):
        for automatic in (True, False):
            with self.subTest(automatic=automatic):
                window = self.build([])
                window.controller.update_config(replace(window.controller.cfg, check_updates=automatic))
                tray = self._attach_tray(window)
                window.update_checker = SimpleNamespace(check_now=mock.Mock())
                window.checkForUpdates_(None)
                window.update_checker.check_now.assert_called_once_with(manual=True)
                window.show_update_check("available", FOUND)
                self.assertFalse(window.update_notice.view.isHidden())
                self.assertEqual(tray.update_notice[:2], FOUND[:2])
                window.update_checker.check_now.reset_mock()
                window.dismissUpdate_(None)
                self.assertTrue(window.update_notice.view.isHidden())
                self.assertFalse(window._manual_update)
                self.assertIsNone(tray.update_notice)
                self.assertIsNone(tray.update_url)
                self.assertEqual(window._update, FOUND)
                self.assertEqual(window.update_url, FOUND[1])
                self.assertFalse(window.update_button.view.isHidden())
                self.assertIn(FOUND[0], window.update_status.text)
                window.update_checker.check_now.assert_not_called()
                workspace = mock.Mock()
                with mock.patch.object(kvm.AppKit, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: workspace)):
                    window.update_button.view.performClick_(None)
                self.assertEqual(workspace.openURL_.call_args.args[0].absoluteString(), FOUND[1])

    def test_whats_new_opens_the_release_only_on_a_click(self):
        window = self.build([])
        workspace = mock.Mock()
        with mock.patch.object(kvm.AppKit, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: workspace)):
            window.show_update(FOUND)
            self.assertEqual(workspace.openURL_.call_count, 0)
            window.update_notes.view.performClick_(None)
        self.assertEqual(workspace.openURL_.call_args.args[0].absoluteString(), FOUND[1])

    def test_failed_save_keeps_the_notice_available(self):
        window = self.build([])
        tray = self._attach_tray(window)
        window.update_handler(FOUND, manual=True)
        with mock.patch.object(self.store, "save", side_effect=settings_store.SettingsError("read only")):
            window.dismissUpdate_(None)
        self.assertFalse(window.update_notice.view.isHidden())
        self.assertTrue(window._manual_update)
        self.assertEqual(tray.update_notice[:2], FOUND[:2])
        self.assertEqual(tray.update_url, FOUND[1])

    def test_manual_check_runs_with_automatic_checks_off(self):
        window = self.build([])
        window.controller.update_config(replace(window.controller.cfg, check_updates=False))
        window.update_checker = SimpleNamespace(check_now=mock.Mock())
        with mock.patch.object(window.update_checker, "check_now") as check:
            window.checkForUpdates_(None)
        check.assert_called_once_with(manual=True)
        self.assertIn("Checking", window.update_status.text)

    def test_quiet_patch_does_not_show_a_global_notice(self):
        window = self.build([])
        tray = self._attach_tray(window)
        window.show_update(updates.Release("1.6.1", FOUND[1], False))
        self.assertTrue(window.update_notice.view.isHidden())
        self.assertIsNone(tray.update_notice)
