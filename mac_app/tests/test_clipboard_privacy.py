import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import clipboard, settings_sync
from core.i18n import tr
from settings_store import SettingsError, SettingsStore, config_to_raw
from core.tests.app_methods import load_methods


class ClipboardPrivacySettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        self.store = SettingsStore(self.path)

    def test_default_directions_are_on_and_password_managers_are_excluded(self):
        prefs = self.store.clipboard_settings()
        self.assertTrue(prefs["send_enabled"])
        self.assertTrue(prefs["receive_enabled"])
        self.assertEqual(prefs["excluded_apps"], list(clipboard.DEFAULT_EXCLUSIONS))
        prefs["excluded_apps"].clear()
        self.assertTrue(self.store.clipboard_settings()["excluded_apps"])

    def test_privacy_round_trips_and_unrelated_flat_saves_keep_it(self):
        saved = self.store.set_clipboard_settings(send_enabled=False, receive_enabled=True, excluded_apps=["Private App"])
        self.store.save(config_to_raw(self.store.load()))
        self.assertEqual(SettingsStore(self.path).clipboard_settings(), saved)
        self.assertEqual(saved, {"send_enabled": False, "receive_enabled": True, "excluded_apps": ["Private App"]})

    def test_invalid_privacy_leaves_saved_settings_untouched(self):
        before = self.store.clipboard_settings()
        for changes in ({"send_enabled": "yes"}, {"receive_enabled": 0}, {"excluded_apps": "secret.exe"},
                        {"excluded_apps": ["bad\x00app"]}, {"excluded_apps": [""]}, {"unknown": False}):
            with self.subTest(changes=changes), self.assertRaises(SettingsError):
                self.store.set_clipboard_settings(**changes)
            self.assertEqual(self.store.clipboard_settings(), before)

    def test_same_on_all_machines_message_never_contains_privacy(self):
        self.store.set_clipboard_settings(send_enabled=False, receive_enabled=False, excluded_apps=["Private App"])
        raw = config_to_raw(self.store.load())
        shared = settings_sync.mac_values(raw)
        self.assertFalse(any("clipboard" in key for key in shared))


class ClipboardStatusTests(unittest.TestCase):
    def setUp(self):
        window = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ["_refresh_clipboard"], {"tr": tr})()
        self.status = {"state": "idle", "done": 0, "total": 0, "detail": ""}
        self.prefs = {"send_enabled": True, "receive_enabled": True, "excluded_apps": ["Private App"]}
        window.settings_store = SimpleNamespace(clipboard_settings=lambda: self.prefs)
        window.controller = SimpleNamespace(clipboard_status=lambda: self.status)
        window.clipboard_send = SimpleNamespace(value=False)
        window.clipboard_receive = SimpleNamespace(value=False)
        window.clipboard_exclusions = mock.Mock()
        window.clipboard_status = mock.Mock()
        window.clipboard_feedback = SimpleNamespace(text="")
        window.clipboard_progress = mock.Mock()
        window._clipboard_prefs = None
        window._file_size = lambda value: f"{value} B"
        self.window = window

    def test_activity_progress_is_bounded_and_disappears_when_idle(self):
        self.status.update(state="sending", direction="send", done=15, total=10)
        self.window._refresh_clipboard()
        self.window.clipboard_progress.setHidden_.assert_called_with(False)
        self.window.clipboard_progress.setDoubleValue_.assert_called_with(1)
        self.assertIn("Sending clipboard", self.window.clipboard_status.set.call_args.args[0])
        self.status.update(state="idle", done=0, total=0)
        self.window._refresh_clipboard()
        self.window.clipboard_progress.setHidden_.assert_called_with(True)
        self.assertEqual(self.window.clipboard_status.set.call_args.args[0], "Clipboard ready")

    def test_privacy_and_errors_have_explicit_status(self):
        self.prefs.update(send_enabled=False, receive_enabled=False)
        self.window._refresh_clipboard()
        self.assertEqual(self.window.clipboard_status.set.call_args.args[0], "Clipboard sharing is off")
        for state, tone in (("blocked", "amber"), ("error", "fault")):
            self.status.update(state=state, detail="Try again after reconnecting")
            self.window._refresh_clipboard()
            self.assertIn(self.status["detail"], self.window.clipboard_status.set.call_args.args[0])
            self.assertEqual(self.window.clipboard_status.set.call_args.kwargs["ink"], tone)


if __name__ == "__main__":
    unittest.main()
