"""Headless checks of the Mac window's paired settings and live status hosts."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import TestCase
from unittest.mock import Mock, patch

from core import audio_product, feature_flags, protocol, setup_once
from core.tests.app_methods import load_methods
from settings_store import SettingsError, SettingsStore


def setUpModule():
    if not feature_flags.PAIRED_SETUP_ENABLED:
        raise AssertionError('PAIRED_SETUP_ENABLED must default to True')


class MacSetupTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.widgets = Mock()
        window = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow",
                              ["_mount_paired_setup", "_reflect_paired_setup", "_paired_setup_apply",
                               "_set_pinned_portal", "_pinned_portal_config", "_save_files"],
                              dict(setup_once=setup_once, SettingsError=SettingsError, widgets=self.widgets))
        self.window = window()
        self.store = self.window.settings_store = SettingsStore(Path(directory.name) / "local.json")
        self.store.load()
        self.setup = Mock()
        self.setup.media_access.return_value = ()
        self.window.controller = SimpleNamespace(paired_setup=self.setup, files_settings_changed=Mock())
        self.window._tick_pinned_portal = Mock()
        self.peer = protocol.id_text(b"p" * 16)

    def test_portal_and_file_settings_persist_without_echoing_or_copying_display(self):
        self.store.set_pinned_portal({"screen_id": "local"})
        self.store.set_files(files_receive=False)
        values = setup_once.portal_preferences(dict(size="large", position="top", enabled=True))
        self.assertTrue(self.window._paired_setup_apply(self.peer, "portal", values))
        raw = self.store.current()
        self.assertEqual(raw["pinned_portal"]["peer_id"], self.peer)
        self.assertEqual(raw["pinned_portal"]["screen_id"], "local")
        self.assertEqual(setup_once.portal_preferences(raw["pinned_portal"]), values)
        self.assertFalse(raw["files_receive"])
        self.assertTrue(self.window._paired_setup_apply(self.peer, "files_receive", True))
        self.assertTrue(self.store.current()["files_receive"])
        self.setup.portal_changed.assert_not_called()
        self.setup.change.assert_not_called()

    def test_offline_notice_and_revocation_attach_to_retained_heading(self):
        header = Mock()
        self.widgets.stack.return_value.arrangedSubviews.return_value = []
        body = Mock()
        body.arrangedSubviews.return_value = [header]
        self.setup.status.return_value = "Waiting for Desk"
        self.setup.queue.grants.return_value = (self.peer,)
        self.setup.label.return_value = "Desk"
        self.window._mount_paired_setup("computers", body)
        note = self.widgets.note.return_value
        self.widgets.add.assert_any_call(header, note.view)
        self.widgets.add.assert_any_call(header, self.widgets.stack.return_value)
        note.set.assert_called_once_with("Waiting for Desk")
        note.view.setHidden_.assert_called_with(False)
        self.widgets.stack.return_value.setHidden_.assert_called_with(False)
        self.setup.queue.grants.return_value = ()
        self.setup.status.return_value = ""
        self.window._reflect_paired_setup()
        note.view.setHidden_.assert_called_with(True)
        self.widgets.stack.return_value.setHidden_.assert_called_with(True)

    def test_consent_return_key_declines_and_withdrawal_ends_the_same_sheet(self):
        import setup_once_ui

        alert = setup_once_ui.consent_alert("Desk", "screen_view")
        turn_on, later = alert.buttons()
        self.assertEqual(turn_on.keyEquivalent(), "")
        self.assertEqual(later.keyEquivalent(), "\r")
        window, answer, sheet = Mock(), Mock(), Mock()
        sheet.accessoryView.return_value = None
        sheet.buttons.return_value = ()
        window.isVisible.return_value = True
        window.attachedSheet.return_value = None
        with patch.object(setup_once_ui, "consent_alert", return_value=sheet):
            window.isVisible.return_value = False
            self.assertFalse(setup_once_ui.show(window, "Desk", "screen_view", answer))
            sheet.runModal.assert_not_called()
            answer.assert_not_called()
            window.isVisible.return_value = True
            dismiss = setup_once_ui.show(window, "Desk", "screen_view", answer)
        sheet.window().orderFrontRegardless.assert_called_once_with()
        dismiss()
        sheet.window().orderOut_.assert_called_once_with(None)
        answer.assert_called_once_with(False)

    def test_play_on_clears_only_this_source_mute_and_preserves_output(self):
        raw = audio_product.set_peer_route(dict(output="speakers"), self.peer, muted=True, volume=29)
        other = protocol.id_text(b"z" * 16)
        raw = audio_product.set_peer_route(raw, other, muted=True)
        self.store.set_audio_follow(raw)
        self.assertTrue(self.window._paired_setup_apply(self.peer, "audio_switch_receive", True))
        updated = self.store.current()["audio_follow"]
        self.assertEqual(updated, audio_product.set_peer_route(raw, self.peer, muted=False))
