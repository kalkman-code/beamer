"""A settings.json this build cannot read must not crash the window or be touched; run offscreen,
one module per process. The file here is synthetic: a newer schema number and made-up ids, no
real pairing token."""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_crossing_page_parity as fixture
import app_config
import kvm_bridge_win as kvm
from kvm_bridge_win import ServerState
from PySide6.QtWidgets import QApplication


NEWER = {
    "schema": app_config.SCHEMA + 1,
    "machine_id": "ab" * 16,
    "name": "Preview PC",
    "peers": [{"id": "cd" * 16, "name": "Somewhere", "token": "not-a-real-token"}],
    "zones": [],
    "preview_only_section": {"anything": [1, 2, 3]},
}


class UnreadableSettingsTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        patches = [patch.object(kvm.platform_parts, "WAYLAND", False)]
        if sys.platform == "win32":
            patches.append(patch("file_drag_win.NativeFileDrag", return_value=Mock(
                handing_off=False, native_running=threading.Event())))
        if sys.platform.startswith("linux"):
            import capture_x11
            patches.append(patch.object(kvm, "capture_win", capture_x11))
        for name, value in (("installed_exe", lambda: Path("Beamer.exe")),
                            ("is_enabled", lambda: False),
                            ("can_run_for_current_user", lambda: False)):
            patches.append(patch.object(kvm.autostart_win, name, value))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        root = Path(__file__).resolve().parents[1] / ".test-tmp"
        root.mkdir(parents=True, exist_ok=True)
        tempdir = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(tempdir.cleanup)
        self.path = Path(tempdir.name) / "settings.json"
        self.path.write_text(json.dumps(NEWER, indent=2) + "\n", encoding="utf-8")
        self.before = self.path.read_bytes()
        self.failed_peer_reads = []
        snapshot = app_config.ReadFallbackPeerBook.snapshot

        def read_peers(book):
            try:
                return snapshot(book)
            except app_config.SettingsFileError as error:
                self.failed_peer_reads.append(error)
                raise

        self.enterContext(patch.object(app_config.ReadFallbackPeerBook, "snapshot",
                                      autospec=True, side_effect=read_peers))
        # Queued refreshes read the same deliberately invalid file after construction.
        self.logged = self.enterContext(self.assertLogs(kvm.LOGGER, level="ERROR"))
        self.addCleanup(self._assert_settings_errors)
        self.window = kvm.WindowsApplication(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.addCleanup(self.window.close)

    def _assert_settings_errors(self):
        self.assertGreaterEqual(len(self.failed_peer_reads), 1)
        messages = ["Pairing is unavailable: the settings could not be read"]
        messages += ["The peers could not be read"] * len(self.failed_peer_reads)
        self.assertEqual(
            [(r.name, r.levelname, r.msg, r.args, r.exc_info[0], str(r.exc_info[1]))
             for r in self.logged.records],
            [("kvm_bridge_win", "ERROR", message, (), app_config.SettingsFileError,
              f"{self.path} is not a version {app_config.SCHEMA} Beamer settings file, and is left as it is")
             for message in messages])
        for record in self.logged.records:
            traceback = record.exc_info[2]
            while traceback.tb_next is not None:
                traceback = traceback.tb_next
            self.assertIs(traceback.tb_frame.f_code, app_config.load_settings.__code__)
        for record, error in zip(self.logged.records[1:], self.failed_peer_reads):
            self.assertIs(record.exc_info[1], error)

    def test_window_opens_and_the_crossing_page_builds(self):
        fixture.settle(self.window)
        self.window._reflect_ways()
        self.assertEqual(self.window._layout_capable(), set())
        self.assertFalse(self.window.audio_page.isEnabled())

    def test_the_message_says_what_happened_and_how_to_recover(self):
        self.assertEqual(self.window._status, ServerState.ERROR)
        detail = self.window._status_detail
        self.assertIn("newer", detail)
        self.assertIn("left as it is", detail)

    def test_the_file_is_untouched_by_launch_and_by_every_writer(self):
        fixture.settle(self.window)
        with self.assertRaises(app_config.SettingsFileError):
            app_config.write_settings(self.path, dict(NEWER))
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["settings.json"])

    def test_the_setting_toggles_do_not_write_over_it(self):
        fixture.settle(self.window)
        self.window._set_show_in_tray(False)
        self.window._set_check_updates(False)
        self.assertEqual(self.path.read_bytes(), self.before)


if __name__ == "__main__":
    unittest.main()
