"""Offscreen paired setup through real settings pages and synthetic peers."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from core import feature_flags, protocol, setup_once
from core.tests import responder_harness
from win_app.tests import test_settings_ledger as fixture
import theme


def setUpModule():
    unittest.enterModuleContext(patch.object(feature_flags, 'PAIRED_SETUP_ENABLED', True))


class DesktopSetupTests(unittest.TestCase):
    activate_offscreen_window = False
    tearDown = fixture.SettingsLedgerJourneys.tearDown
    settle = fixture.SettingsLedgerJourneys.settle

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise RuntimeError("Requires the offscreen Qt platform")
        theme.init_fonts()

    def setUp(self):
        self.enterContext(patch.object(responder_harness, "free_port", return_value=24820))
        fixture.SettingsLedgerJourneys.setUp(self)
        self.peer = protocol.id_text(responder_harness.B)
        self.key = setup_once.pairing(setup_once.paired_entry(self.window.book.peers(), self.peer))
        self.assertIsNotNone(self.key)

    def test_offline_notes_are_on_the_active_pages(self):
        window = self.window
        for page, features, feature in (("transfers", setup_once.TRANSFER_FEATURES, "file_staging"),
                                        ("computers", setup_once.COMPUTER_FEATURES, "screen_view"),
                                        ("features", setup_once.CONTROL_FEATURES, "shared_pointer")):
            with self.subTest(page=page):
                window._select_page(page)
                self.settle()
                window.paired_setup.change(feature, True, peer=self.peer)
                self.settle()
                note = window._paired_setup_notes[features]
                self.assertIn("Will set up on", note.text())
                self.assertTrue(note.isVisibleTo(window))
                self.assertTrue(window.isAncestorOf(note))

    def test_consent_defaults_to_not_now_and_only_applies_once_without_echo(self):
        window = self.window
        window._select_page("transfers")
        self.settle()
        self.assertTrue(window._save_files_setting("clipboard_file_paste", False))
        message = setup_once.Setup._message("set", "file_staging", 1, value=True)
        window._receive_paired_setup(self.peer, self.key, message)
        self.settle()
        prompts = [d for d in window.findChildren(QMessageBox) if d.isVisible()]
        self.assertEqual(len(prompts), 1)
        prompt = prompts[0]
        self.assertEqual(prompt.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn("copied-file staging", prompt.text())
        self.assertEqual(prompt.defaultButton().text(), "Not now")
        self.assertTrue(window.server._screen_suppressed())
        self.assertFalse(window._config.clipboard_file_paste)
        next(button for button in prompt.buttons() if button.text() == "Turn on").click()
        self.settle()
        self.assertFalse(window.server._screen_suppressed())
        self.assertTrue(window._config.clipboard_file_paste)
        window._receive_paired_setup(self.peer, self.key, message)
        self.settle()
        self.assertFalse(any(d.isVisible() for d in window.findChildren(QMessageBox)))
        self.assertFalse(window.paired_setup.queue.pending(setup_once.TRANSFER_FEATURES))

    def test_screen_access_can_be_revoked_from_the_grouped_computers_page(self):
        window = self.window
        window._select_page("computers")
        self.settle()
        with patch.object(window.screen_view_feature.capture, "main_display_binding", return_value="screen"):
            message = setup_once.Setup._message("set", "screen_view", 1, value=True)
            window._receive_paired_setup(self.peer, self.key, message)
            self.settle()
            prompt = next(d for d in window.findChildren(QMessageBox) if d.isVisible())
            next(button for button in prompt.buttons() if button.text() == "Turn on").click()
            self.settle()
        self.assertTrue(window.paired_setup.queue.granted(self.peer, "screen_view"))
        button = window._paired_setup_screen_revokes.itemAt(0).widget()
        self.assertTrue(button.isVisibleTo(window))
        button.click()
        self.settle()
        self.assertFalse(window.paired_setup.queue.granted(self.peer, "screen_view"))
        self.assertEqual(window._paired_setup_screen_revokes.count(), 0)
