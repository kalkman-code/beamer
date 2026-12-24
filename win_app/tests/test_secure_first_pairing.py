"""The first-pairing secure desktop offer and setup step with synthetic authority."""
import time
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from secure_settings import Status
from tests.q17_fixture import FIRST, SECOND, Scene, fixture
from core.tests import waiting


class FirstPairingOffer(Scene):
    def entry(self, ident):
        settings = fixture.app_config.load_settings(self.window.config_path)
        return next(peer for peer in settings["peers"] if peer["id"] == ident)

    def test_pairing_does_not_prompt_or_grant_secure_input_on_either_side(self):
        entry = self.entry(FIRST)
        with patch.object(self.window, '_after_peers_edit'), patch.object(self.window, 'sheet'):
            self.window._on_pair_finished(entry, None)
            self.window._on_paired(entry)
        fixture.settle(self.app)
        self.assertEqual(self.confirmations, [])
        self.assertFalse(self.backend.calls)
        self.assertEqual(self.panel.rows[FIRST][1].text(), 'Approve secure input…')

    def test_manual_approval_still_uses_a_modeless_confirmation(self):
        self.panel.confirm = self.panel._confirm
        seen = []

        def answer():
            dialog = next((box for box in self.panel.findChildren(QMessageBox) if box.isVisible()), None)
            if dialog is None:
                return
            timer.stop()
            allow = dialog.button(QMessageBox.StandardButton.Yes)
            seen.append((dialog.isModal(), dialog.defaultButton().text(), dialog.informativeText()))
            QTest.mouseClick(allow, Qt.MouseButton.LeftButton)

        timer = QTimer(self.panel)
        timer.timeout.connect(answer)
        timer.start(10)
        self.panel._change(FIRST)
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while time.monotonic() < deadline and self.panel.busy:
            self.app.processEvents()
            time.sleep(.005)
        timer.stop()
        modal, default, detail = seen[0]
        self.assertFalse(modal)
        self.assertEqual(default, 'Not now')
        self.assertIn('Expires in 0:20', detail)
        self.assertEqual(self.backend.calls, [('Approve', FIRST, str(self.window.config_path))])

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
