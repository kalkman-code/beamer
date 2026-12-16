"""Offscreen paired setup through real settings pages and synthetic peers."""
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

from core import audio_product, feature_flags, protocol, setup_once
from core.tests import responder_harness
from win_app.tests import test_settings_ledger as fixture
import app_config
import theme


def setUpModule():
    if not feature_flags.PAIRED_SETUP_ENABLED:
        raise AssertionError('PAIRED_SETUP_ENABLED must default to True')


class ConsentTimerTests(unittest.TestCase):
    def test_visible_countdown_preserves_other_windows_input_and_declines_at_deadline(self):
        import setup_once_ui

        app = QApplication.instance() or QApplication([])
        other = QWidget()
        prompt = QDialog(other)
        self.addCleanup(other.close)
        self.addCleanup(prompt.close)
        layout = QVBoxLayout(other)
        field = QLineEdit(other)
        button = QPushButton('Test click', other)
        layout.addWidget(field)
        layout.addWidget(button)
        clicked, answers = [], []
        button.clicked.connect(lambda: clicked.append(True))
        prompt.finished.connect(answers.append)
        QVBoxLayout(prompt)
        other.show()

        with patch.object(setup_once_ui, 'monotonic', return_value=100) as clock:
            setup_once_ui.time_dialog(prompt)
            prompt.show()
            app.processEvents()
            self.assertTrue(prompt.isVisible())
            self.assertEqual(prompt.layout().itemAt(0).widget().text(), 'Expires in 0:20')
            self.assertIsNone(app.activeModalWidget())
            self.assertIsNone(QWidget.keyboardGrabber())
            self.assertIsNone(QWidget.mouseGrabber())
            QTest.keyClicks(field, 'local input')
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.assertEqual(field.text(), 'local input')
            self.assertEqual(clicked, [True])

            clock.return_value = 119.1
            QTest.qWait(150)
            self.assertEqual(prompt.layout().itemAt(0).widget().text(), 'Expires in 0:01')
            self.assertTrue(prompt.isVisible())
            clock.return_value = 120
            QTest.qWait(150)
            self.assertFalse(prompt.isVisible())
            self.assertEqual(answers, [QDialog.DialogCode.Rejected])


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

    @patch.object(feature_flags, "PAIRED_SETUP_ENABLED", False)
    def test_media_sync_never_releases_input_and_revoke_stops_only_this_pair(self):
        window = self.window
        setup = window.paired_setup
        self.enterContext(patch.object(setup, "_route", return_value=(True, Mock())))
        window._select_page("computers")
        original = window._config.media_policy
        message = setup_once.Setup._message("set", "media_receive", 1, value=True)
        with patch.object(window.server, "_release_locked") as release:
            for _ in range(2):
                window._receive_paired_setup(self.peer, self.key, message)
                self.settle()
                self.assertFalse(getattr(window.book, "setup_consent_active", False))
                self.assertFalse(any(d.isVisible() for d in window.findChildren(QMessageBox)))
            release.assert_not_called()
        self.assertTrue(setup.media_allowed(self.peer, self.key))
        self.assertFalse(setup.media_allowed(self.peer, b"wrong pairing"))
        self.assertEqual(window._config.media_policy, original)
        self.assertFalse(getattr(window.book, "setup_consent_active", False))
        revoke = window._paired_setup_screen_revokes.itemAt(0).widget()
        self.assertIn("Turn off media keys", revoke.text())
        revoke.click()
        self.settle()
        self.assertFalse(setup.media_allowed(self.peer, self.key))
        self.assertIn("Review media keys", window._paired_setup_screen_revokes.itemAt(0).widget().text())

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

    def test_paired_edit_applies_once_without_dialog_or_echo(self):
        window = self.window
        self.enterContext(patch.object(window.paired_setup, "_route", return_value=(True, Mock())))
        window._select_page("transfers")
        self.settle()
        self.assertTrue(window._save_files_setting("clipboard_file_paste", False, author=False))
        message = setup_once.Setup._message("set", "file_staging", 1, value=True)
        window._receive_paired_setup(self.peer, self.key, message)
        self.settle()
        self.assertFalse(any(d.isVisible() for d in window.findChildren(QMessageBox)))
        self.assertFalse(getattr(window.book, "setup_consent_active", False))
        self.assertTrue(window._config.clipboard_file_paste)
        window._receive_paired_setup(self.peer, self.key, message)
        self.settle()
        self.assertFalse(any(d.isVisible() for d in window.findChildren(QMessageBox)))
        self.assertFalse(window.paired_setup.queue.pending(setup_once.TRANSFER_FEATURES))

    def test_off_and_late_replay_never_block_input(self):
        window = self.window
        self.enterContext(patch.object(window.paired_setup, "_route", return_value=(True, Mock())))
        self.assertTrue(window._save_files_setting("clipboard_file_paste", False, author=False))
        for revision, value, expected in ((1, True, True), (2, False, False), (1, True, False)):
            message = setup_once.Setup._message("set", "file_staging", revision, value=value)
            window._receive_paired_setup(self.peer, self.key, message)
            self.settle()
            visible = any(d.isVisible() for d in window.findChildren(QMessageBox))
            self.assertEqual(visible, getattr(window.book, "setup_consent_active", False))
            self.assertFalse(visible)
            self.assertEqual(window._config.clipboard_file_paste, expected)
        self.assertFalse(visible)
        self.assertFalse(window.paired_setup.queue.prompts())

    def test_each_local_permission_is_independent_and_leaves_audio_alone(self):
        window = self.window
        post = Mock(return_value=True)
        self.enterContext(patch.object(window.paired_setup, "_route", return_value=(True, post)))
        self.enterContext(patch.object(window, "_sync_sending"))
        audio = app_config.set_audio_follow(self.path, dict(
            enabled=True, output="local-speakers", mic_enabled=False, mic_output="local-mic"))
        paired = setup_once.paired_entry(window.book.peers(), self.peer)
        self.assertTrue(window._edit_peer(paired["token"], send=False, allow_drive=False))
        window._after_peers_edit()
        self.assertTrue(window.set_clipboard_settings(author=False, send_enabled=False, receive_enabled=False))
        self.assertTrue(window._save_files_setting("files_receive", False, author=False))
        self.assertTrue(window._save_files_setting("clipboard_file_paste", False, author=False))
        accepted = set()
        for feature in setup_once.LOCAL_FIELDS:
            with self.subTest(feature=feature):
                message = setup_once.Setup._message("set", feature, 1, value=True)
                window._receive_paired_setup(self.peer, self.key, message)
                self.settle()
                self.assertFalse(any(d.isVisible() for d in window.findChildren(QMessageBox)))
                self.assertFalse(getattr(window.book, "setup_consent_active", False))
                accepted.add(feature)
                self.assertEqual({name for name in setup_once.LOCAL_FIELDS
                                  if window._paired_setup_satisfied(self.peer, name)}, accepted)
                self.assertEqual(app_config.load_settings(self.path)["audio_follow"], audio)
        self.assertTrue(all(call.args[0]["data"]["kind"] == "ack" for call in post.call_args_list))

    def test_portal_preserves_local_display_and_legacy_peer_keeps_manual_controls(self):
        window = self.window
        route = self.enterContext(patch.object(window.paired_setup, "_route", return_value=(True, Mock())))
        self.enterContext(patch.object(window, "_tick_pinned_portal"))
        self.assertTrue(window._set_pinned_portal(author=False, screen_id="local"))
        values = setup_once.portal_preferences(dict(enabled=True, position="bottom_left", size="large",
                                                     idle_opacity=80))
        window._receive_paired_setup(self.peer, self.key, setup_once.Setup._message("set", "portal", 1, value=values))
        current = window._pinned_portal_config()
        self.assertEqual(setup_once.portal_preferences(current), values)
        self.assertEqual(current["screen_id"], "local")
        route.return_value = (True, None)
        self.assertFalse(window.paired_setup.setup_screen(self.peer))
        self.assertTrue(window._save_files_setting("clipboard_file_paste", False, author=False))
        window._receive_paired_setup(self.peer, self.key, setup_once.Setup._message(
            "set", "file_staging", 1, value=True))
        self.settle()
        self.assertFalse(any(d.isVisible() for d in window.findChildren(QMessageBox)))
        self.assertFalse(window._config.clipboard_file_paste)
        self.assertTrue(window._save_files_setting("clipboard_file_paste", True))
        self.assertTrue(window._config.clipboard_file_paste)

    def test_screen_access_can_be_revoked_from_the_grouped_computers_page(self):
        window = self.window
        self.enterContext(patch.object(window.paired_setup, "_route", return_value=(True, Mock())))
        window._select_page("computers")
        self.settle()
        with patch.object(window.screen_view_feature.capture, "main_display_binding", return_value="screen"):
            message = setup_once.Setup._message("set", "screen_view", 1, value=True)
            window._receive_paired_setup(self.peer, self.key, message)
            self.settle()
            prompt = next(d for d in window.findChildren(QMessageBox) if d.isVisible())
            self.assertFalse(prompt.isModal())
            self.assertEqual(prompt.defaultButton().text(), "Not now")
            next(button for button in prompt.buttons() if button.text() == "Turn on").click()
            self.settle()
        self.assertTrue(window.paired_setup.queue.granted(self.peer, "screen_view"))
        button = window._paired_setup_screen_revokes.itemAt(0).widget()
        self.assertTrue(button.isVisibleTo(window))
        button.click()
        self.settle()
        self.assertFalse(window.paired_setup.queue.granted(self.peer, "screen_view"))
        self.assertEqual(window._paired_setup_screen_revokes.count(), 0)

    def test_play_on_clears_only_this_source_mute_and_preserves_output(self):
        raw = audio_product.set_peer_route(dict(output="speakers"), self.peer, muted=True, volume=29)
        other = protocol.id_text(b"z" * 16)
        raw = audio_product.set_peer_route(raw, other, muted=True)
        app_config.set_audio_follow(self.path, raw)
        self.assertTrue(self.window._paired_setup_apply(self.peer, "audio_switch_receive", True))
        updated = app_config.load_settings(self.path)["audio_follow"]
        self.assertEqual(updated, audio_product.set_peer_route(raw, self.peer, muted=False))
