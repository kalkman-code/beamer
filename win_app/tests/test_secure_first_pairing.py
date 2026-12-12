"""The first-pairing secure desktop offer and setup step with synthetic authority."""
import time
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from secure_settings import Status
from tests.q17_fixture import FIRST, SECOND, Scene, fixture


class FirstPairingOffer(Scene):
    def entry(self, ident):
        settings = fixture.app_config.load_settings(self.window.config_path)
        return next(peer for peer in settings["peers"] if peer["id"] == ident)

    def offer(self, entry):
        self.window._offer_secure_input(entry)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not self.confirmations or self.panel.busy):
            self.app.processEvents()
            time.sleep(.005)
        fixture.settle(self.app)

    def test_pairing_offers_the_new_computer_and_approves_through_the_existing_path(self):
        self.offer(self.entry(FIRST))
        self.assertEqual(self.confirmations[0][1], "Offer")
        self.assertEqual(self.backend.calls, [("Approve", FIRST, str(self.window.config_path))])
        self.assertEqual(self.panel.rows[FIRST][1].text(), "Remove permission")
        self.assertEqual(self.panel.rows[SECOND][1].text(), "Approve secure input…")

    def test_not_now_changes_nothing(self):
        self.confirm_answer = False
        self.offer(self.entry(FIRST))
        self.assertEqual([action for _name, action in self.confirmations], ["Offer"])
        self.assertFalse(self.backend.calls)

    def test_an_approved_ineligible_or_phone_entry_is_not_offered(self):
        self.backend.value = Status(installed=True, approved=(FIRST,))
        self.window._offer_secure_input(self.entry(FIRST))
        self.window._offer_secure_input(dict(self.entry(SECOND), platform="ios", port=0))
        self.window._offer_secure_input(dict(self.entry(SECOND), id="not an id"))
        self.backend.value = Status()
        self.window._offer_secure_input(self.entry(SECOND))
        deadline = time.monotonic() + .3
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertEqual(self.confirmations, [])
        self.assertFalse(self.backend.calls)

    def test_no_offer_without_the_service_widget(self):
        self.window.secure_input_settings = None
        self.window._offer_secure_input(self.entry(FIRST))
        self.app.processEvents()
        self.assertEqual(self.confirmations, [])

    def test_real_offer_dialog_defaults_to_not_now_and_allow_approves(self):
        self.panel.confirm = self.panel._confirm
        seen = []

        def answer():
            dialog = QApplication.activeModalWidget()
            if not isinstance(dialog, QMessageBox):
                return
            timer.stop()
            allow = dialog.button(QMessageBox.StandardButton.Yes)
            seen.append((dialog.text(), allow.text(), dialog.defaultButton().text()))
            QTest.mouseClick(allow, Qt.MouseButton.LeftButton)

        timer = QTimer(self.panel)
        timer.timeout.connect(answer)
        timer.start(10)
        self.window._offer_secure_input(self.entry(FIRST))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not self.backend.calls or self.panel.busy):
            self.app.processEvents()
            time.sleep(.005)
        timer.stop()
        name = self.panel.rows[FIRST][0].title.text()
        self.assertEqual(seen, [(f"Let {name} control permission prompts and the lock screen?", "Allow…", "Not now")])
        self.assertEqual(self.backend.calls, [("Approve", FIRST, str(self.window.config_path))])

    def test_setup_step_shows_only_while_the_service_is_missing(self):
        with patch.object(self.window, "_setup_platform", return_value="windows"), \
                patch.object(fixture.layout_fixture.kvm.feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", True):
            self.backend.value = Status()
            self.assertTrue(self.window._setup_needs(False)["secure_desktop"])
            self.backend.value = Status(installed=True)
            self.assertFalse(self.window._setup_needs(False)["secure_desktop"])
            self.backend.value = Status(error=True)
            self.assertFalse(self.window._setup_needs(False)["secure_desktop"])
        with patch.object(fixture.layout_fixture.kvm.feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False):
            self.assertNotIn("secure_desktop", self.window._setup_needs(False))
