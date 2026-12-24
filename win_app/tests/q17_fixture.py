"""Synthetic two-Mac fixture in the real Readiness page, with no native authority."""
from dataclasses import replace
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea, QApplication, QMessageBox
import test_qtport_pages as fixture
from core import protocol
from core.tests.responder_harness import B, C
from core.tests import waiting
from secure_settings import Status
from secure_settings_ui import SecureInputSettings

FIRST, SECOND = protocol.id_text(B), protocol.id_text(C)


class Backend:
    def __init__(self):
        self.value = Status(installed=True)
        self.calls = []
        self.error = False

    def status(self):
        return self.value

    def change(self, action, ident, path):
        self.calls.append((action, ident, str(path)))
        if self.error:
            raise OSError("Synthetic administrator cancellation")
        approved = set(self.value.approved)
        approved.add(ident) if action == "Approve" else approved.remove(ident)
        self.value = replace(self.value, running=bool(approved), approved=tuple(sorted(approved)))


class Scene(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.QtPortPages.setUpClass.__func__(cls)

    def setUp(self):
        self.backend = Backend()
        self.confirm_answer = True
        self.confirmations = []
        overview = fixture.layout_fixture.kvm.WindowsApplication._overview_page

        def with_secure_settings(owner, layout, current):
            overview(owner, layout, current)
            owner.secure_input_settings = SecureInputSettings(owner.config_path,
                lambda: fixture.app_config.load_settings(owner.config_path), backend=self.backend,
                confirm=self.confirm)
            layout.addWidget(owner.secure_input_settings)

        self.enterContext(patch.object(fixture.layout_fixture.kvm.WindowsApplication, "_overview_page", with_secure_settings))
        fixture.QtPortPages.setUp(self)
        self.window.resize(900, 900)
        self.settings_before = Path(self.window.config_path).read_bytes()
        self.navigate("readiness")
        self.panel = self.window.secure_input_settings

    def confirm(self, name, action):
        self.confirmations.append((name, action))
        return self.confirm_answer

    def navigate(self, page):
        button = self.window.sidebar._buttons[page]
        self.window.sidebar.navigation_scroll.ensureWidgetVisible(button)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        assert self.window._page == page

    def click(self, ident):
        button = self.panel.rows[ident][1]
        scroll = self.window.stack.currentWidget().findChild(QScrollArea)
        if isinstance(self.window.stack.currentWidget(), QScrollArea):
            scroll = self.window.stack.currentWidget()
        if scroll:
            scroll.ensureWidgetVisible(button)
        fixture.settle(self.app)
        assert button.isVisibleTo(self.window) and button.isEnabled()
        if scroll:
            assert scroll.viewport().rect().contains(button.mapTo(scroll.viewport(), button.rect().center()))
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while self.panel.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        fixture.settle(self.app)
        assert not self.panel.busy

    def dispose(self):
        fixture.QtPortPages.dispose(self)


class SecureSettingsInteraction(Scene):
    def test_real_confirmation_cancel_is_the_default_and_requests_no_change(self):
        self.panel.confirm = self.panel._confirm
        observed = []
        errors = []
        attempted = False
        deadline = time.monotonic() + waiting.HANG_SECONDS

        def cancel_dialog():
            nonlocal attempted
            dialog = QApplication.activeModalWidget() or next(
                (w for w in QApplication.topLevelWidgets() if isinstance(w, QMessageBox) and w.isVisible()), None)
            try:
                if not isinstance(dialog, QMessageBox):
                    if attempted:
                        timer.stop()
                    return
                if time.monotonic() >= deadline:
                    errors.append("Confirmation did not close within five seconds")
                    dialog.reject()
                    timer.stop()
                elif not attempted:
                    attempted = True
                    observed.append(dialog.defaultButton() == dialog.button(QMessageBox.StandardButton.Cancel))
                    QTest.mouseClick(dialog.button(QMessageBox.StandardButton.Cancel), Qt.MouseButton.LeftButton)
            except Exception as error:
                errors.append(type(error).__name__)
                if isinstance(dialog, QMessageBox):
                    dialog.reject()
                timer.stop()

        timer = QTimer(self.panel)
        timer.timeout.connect(cancel_dialog)
        timer.start(10)
        self.click(FIRST)
        self.assertEqual(observed, [True])
        self.assertEqual(errors, [])
        self.assertFalse(self.backend.calls)

    def test_individual_approval_removal_and_delayed_refresh_preserve_pairing(self):
        self.click(FIRST)
        self.assertEqual(self.backend.value.approved, (FIRST,))
        self.assertEqual(self.panel.rows[FIRST][1].text(), "Remove permission")
        self.click(SECOND)
        self.click(FIRST)
        self.assertEqual(self.backend.value.approved, (SECOND,))
        self.navigate("computers")
        self.navigate("readiness")
        self.panel.refresh()
        self.assertEqual(self.panel.rows[SECOND][1].text(), "Remove permission")
        self.assertEqual(Path(self.window.config_path).read_bytes(), self.settings_before)
        self.click(SECOND)
        self.assertFalse(self.backend.value.running)
        self.assertEqual(len(self.backend.calls), 4)

    def test_local_confirmation_and_admin_cancellation_never_claim_approval(self):
        self.confirm_answer = False
        self.click(FIRST)
        self.assertFalse(self.backend.calls)
        self.confirm_answer = True
        self.backend.error = True
        self.click(FIRST)
        self.assertEqual(self.backend.value.approved, ())
        self.assertEqual(self.panel.rows[FIRST][1].text(), "Approve secure input…")
        self.assertIn("not updated", self.panel.result.text())

    def test_unavailable_and_disabled_peers_cannot_request_elevation(self):
        self.backend.value = Status()
        self.panel.refresh()
        self.assertTrue(all(not button.isEnabled() for _, button, _ in self.panel.rows.values()))
        self.backend.value = Status(error=True)
        self.panel.refresh()
        self.assertTrue(all(not button.isEnabled() for _, button, _ in self.panel.rows.values()))
        self.assertFalse(self.backend.calls)
        self.backend.value = Status(installed=True)
        settings = fixture.app_config.load_settings(self.window.config_path)
        settings["peers"][0]["allow_drive"] = False
        fixture.app_config.write_settings(self.window.config_path, settings)
        self.panel.refresh()
        self.assertFalse(self.panel.rows[FIRST][1].isEnabled())
        self.assertTrue(self.panel.rows[SECOND][1].isEnabled())
        self.backend.value = Status(installed=True, approved=(FIRST,))
        self.panel.refresh()
        self.assertTrue(self.panel.rows[FIRST][1].isEnabled(), "Revocation must remain available for a disabled peer")
