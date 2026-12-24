"""Readiness opens with Allow, Pair, Cross until setup is done.

Run it again with QT_SCALE_FACTOR=1.5 for the 150% case; Qt reads the scale before QApplication exists."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton

import app_config
import kvm_bridge_win as kvm
import pages_win
import theme
from input_blocker import ForegroundBlocker
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings

WIDTH, HEIGHT = 900, 640


class CardBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    # The setup steps follow the platform; pinned, so the same cases run on a Windows host.
    PLATFORM = "linux"

    def setUp(self):
        platform = mock.patch.object(SyntheticWindow, "_setup_platform", return_value=self.PLATFORM)
        platform.start()
        self.addCleanup(platform.stop)
        grants = mock.patch.object(SyntheticWindow, "_grants_in", return_value=True)
        grants.start()
        self.addCleanup(grants.stop)
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-first-run-")
        self.path = write_synthetic_settings(Path(self.folder.name))
        self.paired = app_config.load_settings(self.path)
        self.window = SyntheticWindow(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.resize(WIDTH, HEIGHT)
        self.window.show()
        self.window._select_page("readiness")
        self.settle()

    def tearDown(self):
        self.close_window(self.window)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def close_window(self, window):
        window.server.stop()
        endpoint = getattr(window, "beam_endpoint", None)
        runtime = getattr(endpoint, "runtime", None)
        if runtime is not None:
            runtime.close()
        window.close()
        window.deleteLater()

    def settle(self):
        for _ in range(7):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def pair(self, paired):
        settings = dict(self.paired)
        if not paired:
            settings.update(peers=[], zones=[])
        app_config.write_settings(self.path, settings)
        self.window._refresh_peers()
        self.settle()

    def scroll(self):
        return self.window.stack.currentWidget()

    def click(self, button):
        self.assertTrue(button.isVisible() and button.isEnabled(), button.text())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.settle()


class FirstRunCardTests(CardBase):
    def test_keyboard_mouse_sidebar_label_stays_on_one_line_at_both_sizes(self):
        button = self.window.sidebar._buttons["features"]
        for width, height in ((1227, 1333), (680, 540), (640, 540)):
            self.window.resize(width, height)
            self.settle()
            self.assertEqual(button.accessibleName(), "Keys & mouse")
            if width < 680:
                self.assertTrue(button._rail)
            else:
                self.assertEqual(button.text(), "Keys & mouse")
                self.assertEqual(button._caption_layout(button._text_rect().width()).lineCount(), 1)

    def test_setup_card_matches_the_grouped_card_treatment(self):
        self.assertEqual(self.window.setup_card.property("grouped"), "card")

    def test_the_card_shows_before_setup(self):
        self.pair(False)
        self.assertTrue(self.window.setup_card.isVisible())

    def test_the_card_goes_once_a_machine_is_paired(self):
        self.pair(False)
        self.pair(True)
        self.assertFalse(self.window.setup_card.isVisible())

    def test_the_card_stays_while_a_portal_grant_is_missing(self):
        self.pair(True)
        with mock.patch.object(self.window, "_grants_in", return_value=False):
            self.window._refresh_setup_card()
            self.settle()
        self.assertTrue(self.window.setup_card.isVisible())

    def test_a_paired_window_builds_without_the_card(self):
        self.pair(True)
        rebuilt = SyntheticWindow(self.path)
        try:
            self.assertFalse(rebuilt.setup_card.isVisibleTo(rebuilt))
            self.assertEqual(rebuilt._opening_page(None), "overview")
        finally:
            self.close_window(rebuilt)
            self.settle()

    def test_the_card_sits_above_the_ledger(self):
        self.pair(False)
        ledger = self.window._page_ledgers["readiness"]
        page = self.scroll().widget()
        self.assertLess(self.window.setup_card.mapTo(page, QPoint()).y(), ledger.mapTo(page, QPoint()).y())

    def test_its_buttons_are_in_the_first_screenful(self):
        self.pair(False)
        scroll, page = self.scroll(), self.scroll().widget()
        self.assertEqual(scroll.verticalScrollBar().value(), 0)
        self.assertTrue(self.window.setup_nearby.isHidden())
        buttons = [self.window.setup_pair]
        for button in buttons:
            self.assertTrue(button.isVisible())
            bottom = button.mapTo(page, QPoint()).y() + button.height()
            self.assertLessEqual(bottom, scroll.viewport().height(), "below the fold")
            self.assertLessEqual(bottom, HEIGHT, "past the first 640 px")

    def test_the_pairing_link_opens_its_owner_without_starting_nearby_pairing(self):
        self.pair(False)
        with mock.patch.object(self.window, "_open_pairing_sheet") as sheet, \
             mock.patch.object(self.window, "_start_nearby") as nearby:
            self.window.setup_pair.click()
        sheet.assert_called_once_with()
        self.assertEqual(self.window._page, 'computers')
        nearby.assert_not_called()

    def test_without_portal_rows_there_is_no_allow_step(self):
        self.pair(False)
        self.assertEqual(self.window._setup_view.key, "pair")
        self.assertEqual(self.window.setup_count.text(), "Step 1 of 1")
        self.assertEqual(self.window.setup_admin.text(), "Run Beamer as administrator…")
        self.assertFalse(self.window.setup_steps["portal"].isVisible())
        self.assertTrue(self.window.setup_steps["pair"].isVisible())

    def test_skip_hides_the_card_and_is_remembered_after_a_restart(self):
        self.pair(False)
        self.click(self.window.setup_skip)
        self.assertFalse(self.window.setup_card.isVisible())
        rebuilt = SyntheticWindow(self.path)
        try:
            self.assertFalse(rebuilt.setup_card.isVisibleTo(rebuilt))
            self.assertEqual(rebuilt._opening_page(None), "overview")
        finally:
            self.close_window(rebuilt)
            self.settle()

    def test_run_setup_again_reopens_a_skipped_step(self):
        self.pair(False)
        self.click(self.window.setup_skip_all)
        self.assertFalse(self.window.setup_card.isVisible())
        self.click(self.window.setup_again_button)
        self.assertTrue(self.window.setup_card.isVisible())
        self.assertEqual(self.window.setup_step_title.text(), "Pair")
        self.assertFalse(self.window.setup_again_note.isVisible())

    def test_run_setup_again_on_a_set_up_computer_says_so(self):
        self.pair(True)
        self.click(self.window.setup_again_button)
        self.assertFalse(self.window.setup_card.isVisible())
        self.assertTrue(self.window.setup_again_note.isVisible())
        self.assertEqual(self.window.setup_again_note.text(), "This computer is set up.")


class WindowsSetupTests(CardBase):
    """The Windows steps, on the shared Qt window: firewall, administrator windows, then pairing."""

    PLATFORM = "windows"
    # The installer selects the service by default; a missing one adds its own step.
    SECURE = None

    def setUp(self):
        import secure_settings
        self.secure_status = self.SECURE or secure_settings.Status(installed=True)
        status = mock.patch.object(secure_settings, "status", side_effect=lambda: self.secure_status)
        status.start()
        self.addCleanup(status.stop)
        super().setUp()
        import firewall_win
        # The steps are pinned to Windows, so the firewall wording must be the Windows advice too; on
        # Linux the app's firewall part is the stand-in that cannot check a firewall at all.
        advise = mock.patch.object(kvm.firewall_win, "advise", firewall_win.advise)
        advise.start()
        self.addCleanup(advise.stop)
        self.window.admin_note = QLabel("Beamer will run as administrator on this PC.")
        self.window.admin_switch = QCheckBox()
        self.window.admin_restart = QPushButton()
        self.window._admin_limited = False
        self.window._admin_mode_enabled, self.window._admin_reason = False, ""
        status = firewall_win.FirewallStatus(24820, True, False, ("Public",), (), False, (("Wi-Fi", 7),), False)
        self.window._on_firewall(status)
        self.settle()

    def test_steps_run_in_order_with_their_own_controls(self):
        self.pair(False)
        window = self.window
        self.assertEqual((window.setup_step_title.text(), window.setup_count.text()), ("Windows Firewall", "Step 1 of 3"))
        self.assertIn("public", window.setup_step_text.text())
        self.assertTrue(window.setup_network.isVisible())
        with mock.patch.object(window, "_check_firewall") as check:
            self.click(window.setup_firewall_check)
        check.assert_called_once_with()
        with mock.patch.object(kvm.QDesktopServices, "openUrl") as opened:
            self.click(window.setup_network)
        self.assertEqual(opened.call_args.args[0].toString(), "ms-settings:network-status")
        self.click(window.setup_skip)
        self.assertEqual((window.setup_step_title.text(), window.setup_count.text()),
                         ("Run Beamer as administrator", "Step 2 of 3"))
        self.assertEqual(window.setup_step_text.text(), "Beamer will run as administrator on this PC.")
        with mock.patch.object(window, "_set_admin_mode") as admin:
            self.click(window.setup_admin)
        admin.assert_called_once_with(True)
        self.click(window.setup_skip)
        self.assertEqual((window.setup_step_title.text(), window.setup_count.text()), ("Pair", "Step 3 of 3"))

    def test_a_firewall_fault_is_shown_once_with_one_check_again_at_both_sizes(self):
        from PySide6.QtWidgets import QPushButton
        self.pair(False)
        self.assertEqual(self.window._setup_view.key, "firewall")
        for size in ((640, 540), (1227, 800)):
            self.window.resize(*size)
            self.settle()
            page = self.scroll()
            titles = [label for label in page.findChildren(QLabel)
                      if label.isVisible() and label.text() == "Windows Firewall"]
            again = [button for button in page.findChildren(QPushButton)
                     if button.isVisible() and button.text() == "Check again"]
            self.assertEqual(len(titles), 1, size)
            self.assertEqual(len(again), 1, size)

    def test_turn_on_is_disabled_while_windows_asks_and_back_after_a_refusal(self):
        self.pair(False)
        self.click(self.window.setup_skip)
        with mock.patch.object(kvm.threading.Thread, "start") as start:
            self.click(self.window.setup_admin)
        start.assert_called_once_with()
        self.assertFalse(self.window.setup_admin.isEnabled())
        self.assertEqual(self.window.setup_step_text.text(), "Waiting for Windows permission…")
        self.window._on_admin_mode_changed(OSError("Administrator permission was cancelled."))
        self.settle()
        self.assertTrue(self.window.setup_admin.isEnabled())
        self.assertEqual(self.window.setup_step_text.text(), "Administrator permission was cancelled.")

    def test_firewall_step_stays_current_while_rechecking(self):
        self.pair(False)
        window = self.window
        previous = window._firewall_status
        with mock.patch.object(kvm.threading.Thread, "start") as start:
            self.click(window.setup_firewall_check)
        start.assert_called_once_with()
        self.assertEqual(window._setup_view.key, "firewall")
        self.assertEqual(window.setup_count.text(), "Step 1 of 3")
        readiness = window._page_ledgers["readiness"]
        self.assertTrue(readiness.firewall_row.isHidden())
        self.assertTrue(readiness.setup_row.isHidden())
        self.assertEqual(window.setup_step_text.text(), window.firewall_note.text())
        self.assertNotIn("public", window.setup_step_text.text())
        self.assertFalse(window.setup_firewall_check.isEnabled())
        self.assertFalse(window.setup_network.isVisible())

        window._on_firewall(previous)
        self.assertIn("public", window.setup_step_text.text())
        self.assertTrue(window.setup_firewall_check.isEnabled())
        self.assertTrue(window.setup_network.isVisible())

    def test_a_paired_pc_gets_only_the_admin_offer_and_can_reopen_setup_from_app(self):
        self.pair(True)
        self.assertEqual(self.window.setup_step_title.text(), "Run Beamer as administrator")
        self.assertEqual(self.window.setup_count.text(), "Step 1 of 1")
        self.assertIn("admin_windows", self.window._setup_flow.record.asked)
        self.click(self.window.setup_admin_later)
        self.assertFalse(self.window.setup_card.isVisible())
        self.assertNotIn("admin_windows", self.window._setup_flow.record.skipped)
        self.window._select_page("app")
        self.settle()
        self.click(self.window.app_setup_again_button)
        self.assertEqual(self.window._page, "readiness")
        self.assertEqual(self.window.setup_step_title.text(), "Windows Firewall")
        self.assertEqual(self.window.setup_count.text(), "Step 1 of 2")

    def test_blocked_administrator_input_offers_the_existing_approval(self):
        window = self.window
        blocker = ForegroundBlocker(hwnd=1)
        with mock.patch.object(kvm.blocked_input, "still_blocking", return_value=True), \
                mock.patch.object(window, "blocked_input", create=True) as guard, \
                mock.patch.object(window, "_set_admin_mode") as admin:
            guard.blocked.return_value = True
            window._on_input_blocked(blocker, "system")
            self.assertIsNone(getattr(window, "_admin_input_offer", None))
            window._on_input_blocked(blocker, "admin")
            offer = window._admin_input_offer
            self.assertEqual(offer.text(), "This window needs administrator control")
            window._on_input_blocked(blocker, "admin")
            self.assertIs(window._admin_input_offer, offer)
            admin.assert_not_called()
            self.click(offer.escapeButton())
            self.assertIsNone(window._admin_input_offer)
            admin.assert_not_called()
            window._on_input_blocked(blocker, "admin")
            offer = window._admin_input_offer
            turn_on = next(button for button in offer.buttons() if button.text() == "Turn on")
            self.click(turn_on)
            admin.assert_called_once_with(True)

    def test_launch_prompt_routes_turn_on_through_existing_approval(self):
        window = self.window
        with mock.patch.object(kvm.platform_parts.firewall, "is_elevated", return_value=False), \
                mock.patch.object(window, "_set_admin_mode") as admin:
            window._offer_admin_on_launch("1.6.0/100")
            self.settle()
            offer = window._admin_input_offer
            self.assertEqual(offer.text(), "Run Beamer as administrator")
            self.assertEqual(offer.informativeText().splitlines(), [
                "Let Beamer control admin windows too?",
                "Windows stops apps from controlling programs that run as administrator, such as Task Manager or installers.",
                "",
                "Expires in 0:20",
            ])
            self.assertFalse(offer.isModal())
            self.assertTrue(offer.isVisible())
            self.assertEqual(offer.checkBox().text(), "Don't ask again")
            self.assertEqual(offer.defaultButton().text(), "Not now")
            admin.assert_not_called()
            render = os.environ.get("BEAMER_ADMIN_PROMPT_RENDER")
            if render:
                self.assertTrue(offer.grab().save(render))
            turn_on = next(button for button in offer.buttons() if button.text() == "Turn on")
            self.click(turn_on)
            admin.assert_called_once_with(True)
            self.assertIsNone(window._admin_input_offer)

    def test_launch_prompt_is_silent_when_already_elevated(self):
        window = self.window
        with mock.patch.object(kvm.platform_parts.firewall, "is_elevated", return_value=True):
            window._offer_admin_on_launch("1.6.0/100")
        self.assertIsNone(getattr(window, "_admin_input_offer", None))
        self.assertEqual(window._setup_flow.record.admin_prompt_release, "")

    def test_launch_not_now_is_per_build_and_opt_out_survives_updates(self):
        window = self.window
        flow = window._setup_flow
        with mock.patch.object(kvm.platform_parts.firewall, "is_elevated", return_value=False), \
                mock.patch.object(window, "_set_admin_mode") as admin:
            window._offer_admin_on_launch("1.6.0/100")
            self.click(window._admin_input_offer.escapeButton())
            flow.record = kvm.first_setup.SetupRecord(flow.record.path)
            window._offer_admin_on_launch("1.6.0/100")
            self.assertIsNone(window._admin_input_offer)
            window._offer_admin_on_launch("1.6.0/101")
            offer = window._admin_input_offer
            self.click(offer.checkBox())
            self.click(offer.escapeButton())
            flow.record = kvm.first_setup.SetupRecord(flow.record.path)
            window._offer_admin_on_launch("1.6.1/102")
            self.assertIsNone(window._admin_input_offer)
            admin.assert_not_called()

    def test_a_healthy_firewall_and_administrator_mode_leave_only_pairing(self):
        import firewall_win
        healthy = firewall_win.FirewallStatus(24820, True, False, ("Private",), ("Private",), True, (), False)
        self.window._on_firewall(healthy)
        self.window._admin_mode_enabled = True
        self.pair(False)
        self.assertEqual((self.window._setup_view.key, self.window._setup_view.total), ("pair", 1))

    def test_a_missing_service_is_its_own_step_before_pairing(self):
        import secure_settings
        self.secure_status = secure_settings.Status()
        self.pair(False)
        window = self.window
        self.assertEqual(window.setup_count.text(), "Step 1 of 4")
        self.click(window.setup_skip)
        self.click(window.setup_skip)
        self.assertEqual((window.setup_step_title.text(), window.setup_count.text()),
                         ("Secure input", "Step 3 of 4"))
        panel = window.secure_input_settings
        self.assertTrue(window.setup_steps["secure_desktop"].isAncestorOf(panel))
        self.assertNotIn("Review Secure desktop below", window.setup_step_text.text())
        self.assertIn("Secure input is off. No computer is approved.", panel.state.text())
        self.click(window.setup_skip)
        self.assertEqual((window.setup_step_title.text(), window.setup_count.text()), ("Pair", "Step 4 of 4"))
        self.assertTrue(window._page_ledgers["readiness"].secure_input_row.isAncestorOf(panel))

    def test_readiness_offers_per_computer_approval(self):
        readiness = self.window._page_ledgers["readiness"]
        text = " ".join(label.text() for label in readiness.secure_input_row.findChildren(QLabel))
        self.assertIn("Secure desktop", text)
        panel = self.window.secure_input_settings
        self.assertIsNotNone(panel)
        text = " ".join(label.text() for label in panel.findChildren(QLabel))
        self.assertIn("Allow paired computers to control permission prompts and the lock screen", text)
        self.assertIn("Sign-in typing has not been verified in this version", text)
        self.assertNotIn("experimental", text)
        self.assertNotIn("Not available in this build", text)

    def test_the_portable_build_says_the_service_is_not_in_it(self):
        portable = mock.patch.object(kvm.portable_runtime, "enabled", return_value=True)
        portable.start()
        window = None
        try:
            window = SyntheticWindow(self.path)
            window.full_screen_timer.stop()
            window.refresh_timer.stop()
            self.assertIsNone(window.secure_input_settings)
            self.assertNotIn("secure_desktop", window._setup_needs(False))
            row = window._page_ledgers["readiness"].secure_input_row
            self.assertIsNotNone(row)
            self.assertEqual(row.title.text(), "")
            text = " ".join(label.text() for label in row.findChildren(QLabel))
            self.assertIn("Secure desktop", text)
            self.assertIn("Not available in this build", text)
        finally:
            if window is not None:
                self.close_window(window)
                self.settle()
            portable.stop()


if __name__ == "__main__":
    unittest.main()
