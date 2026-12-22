"""The Mac's support export: aggregate connection events, consent, frozen preview and the file it saves.
Built as the README's screenshots build it, never put on screen, starting no network."""

import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import AppKit  # noqa: E402

AppKit.NSApplication.sharedApplication()

import kvm_bridge_app  # noqa: E402
import settings_store  # noqa: E402
import support_export  # noqa: E402
from bridge_fakes import FakeClipboard, FakeQuartz, stop_controller  # noqa: E402
from fake_link import FakeLink  # noqa: E402
from wake import WakingController  # noqa: E402

SYNTHETIC_ADDRESS = "192.0.2.20"


class DiagnosticSourceTests(unittest.TestCase):
    def source(self):
        return support_export.DiagnosticSource("1.5.0-rc.1")

    def events(self, source):
        return source.export(True)["diagnostics"]["events"]

    def test_metadata_comes_from_the_running_app_and_build_is_unknown_from_source(self):
        with mock.patch.dict(support_export.os.environ, {}, clear=False):
            support_export.os.environ.pop("RESOURCEPATH", None)
            producer = self.source().export()["producer"]
        self.assertEqual(
            (producer["platform"], producer["app_version"], producer["app_build"], producer["wire_version"]),
            ("macos", "1.5.0-rc.1", None, 6))
        self.assertRegex(producer["os_version"], r"^\d+\.\d+(\.\d+)?$")
        self.assertNotIn("diagnostics", self.source().export())

    def test_the_packaged_build_comes_from_the_bundle(self):
        with mock.patch.object(support_export, "packaged_build", return_value="1234"):
            self.assertEqual(self.source().export()["producer"]["app_build"], "1234")

    def test_either_direction_keeps_the_mac_connected_and_unchanged_states_add_nothing(self):
        source = self.source()
        source.note(False, None)
        source.note(True, None)
        source.note(False, "connected")
        source.note(False, "connected")
        source.note(False, None)
        states = [(e["from_state"], e["to_state"]) for e in self.events(source)]
        self.assertEqual(states, [("disconnected", "connected"), ("connected", "disconnected")])
        self.assertEqual(source.export()["producer"]["last_connection_outcome"], "disconnected")

    def test_a_listener_error_is_the_fixed_unknown_category(self):
        source = self.source()
        source.note(False, "error")
        event = self.events(source)[0]
        self.assertEqual((event["to_state"], event["error"]), ("unknown", "unknown"))
        self.assertEqual(source.export()["producer"]["last_connection_outcome"], "failed")

    def test_export_never_contains_token_fragments_from_synthetic_settings(self):
        token = "SyntheticPairingSecret_0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        settings = {"peers": [{"token": token, "name": "Office PC"}]}
        saved_token = settings["peers"][0]["token"]
        source = support_export.DiagnosticSource(saved_token)
        source.note(False, "error")
        payload = json.dumps(source.export(True), sort_keys=True)
        self.assertEqual(len(source.export(True)["diagnostics"]["events"]), 1)
        for start in range(len(saved_token) - 5):
            self.assertNotIn(saved_token[start:start + 6], payload)


class SupportExportPanelTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        source = support_export.DiagnosticSource("1.5.0-rc.1")
        source.note(True, None)
        self.panel = support_export.SupportExportPanel.alloc().initWithSnapshot_(source.export(True))
        self.target = Path(self.directory.name) / "Beamer £ report.json"

    def tearDown(self):
        self.directory.cleanup()

    def test_diagnostics_start_off_and_toggling_adds_and_removes_the_attachment(self):
        self.assertFalse(self.panel.include.value)
        self.assertTrue(self.panel.scroll.isHidden())
        self.assertEqual(self.panel.summary.text, "Diagnostics: not included")
        self.panel._show_json(True)
        self.assertFalse(self.panel.scroll.isHidden())
        self.assertNotIn("diagnostics", json.loads(self.panel.text.string()))
        self.panel.include.value = True
        self.panel._refresh()
        self.assertIn("diagnostics", json.loads(self.panel.text.string()))
        self.assertEqual(self.panel.summary.text, "Connection events: 1")
        self.panel.include.value = False
        self.panel._refresh()
        self.assertNotIn("diagnostics", json.loads(self.panel.text.string()))

    def test_cancelling_writes_nothing(self):
        self.panel.choose_path = lambda: None
        self.panel.write = mock.Mock()
        self.panel.save()
        self.panel.write.assert_not_called()

    def test_closing_discards_the_report_even_when_diagnostics_were_selected(self):
        self.panel.include.value = True
        self.panel._refresh()
        self.assertIn("diagnostics", json.loads(self.panel.text.string()))
        self.panel.window.close()
        self.assertEqual(self.panel._snapshot, {})
        self.assertEqual(self.panel.text.string(), "")

    def test_saving_writes_exactly_the_selected_path_with_the_previewed_text(self):
        self.panel.include.value = True
        self.panel.choose_path = lambda: str(self.target)
        self.panel.save()
        self.assertEqual(self.target.read_text(encoding="utf-8"), self.panel.preview_text())
        self.assertEqual(list(Path(self.directory.name).iterdir()), [self.target])
        self.assertIn("Nothing has been sent", self.panel.status.view.stringValue())

    def test_a_failed_write_says_so_without_the_path_and_can_retry(self):
        self.panel.choose_path = lambda: str(Path(self.directory.name) / "missing" / SYNTHETIC_ADDRESS / "r.json")
        self.panel.save()
        shown = self.panel.status.view.stringValue()
        self.assertEqual(shown, support_export.SAVE_FAILED)
        self.assertNotIn(SYNTHETIC_ADDRESS, shown)
        self.panel.choose_path = lambda: str(self.target)
        self.panel.save()
        self.assertTrue(self.target.exists())

    def test_the_preview_is_frozen_against_later_events(self):
        source = support_export.DiagnosticSource("1.5.0-rc.1")
        panel = support_export.SupportExportPanel.alloc().initWithSnapshot_(source.export(True))
        source.note(True, None)
        panel.include.value = True
        panel._refresh()
        self.assertEqual(json.loads(panel.text.string())["diagnostics"]["events"], [])


class SupportEntryPointTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "config.json"
        raw = settings_store.config_to_raw(settings_store.editable_default_config())
        raw.update(
            host=SYNTHETIC_ADDRESS,
            auth_token="synthetic",
            files_destination=str(Path(self.directory.name) / "Downloads" / "Beamer"),
        )
        path.write_text(json.dumps(raw))
        store = settings_store.SettingsStore(path)
        logger = logging.getLogger("test-support-export")
        controller = WakingController(store.load(), logger=logger, quartz=FakeQuartz,
                                     clipboard=FakeClipboard(), link_factory=FakeLink,
                                     desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, controller)
        controller.start_input_capture = mock.Mock()
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=[])
        self.window = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
            controller, store, logger)

    def tearDown(self):
        self.window.appearance_watch.stop()

    def test_overview_offers_the_report_without_a_connection_and_it_opens_a_closed_default_off_preview(self):
        self.window._select_page('app')
        self.assertTrue(self.window.support_button.view)
        with mock.patch.object(support_export.SupportExportPanel, "show") as show:
            self.window.show_support_export()
        show.assert_called_once()
        self.assertFalse(self.window.support_panel.include.value)

    def test_the_status_tick_feeds_both_directions(self):
        self.window.windows_input = SimpleNamespace(state=kvm_bridge_app.ServerState.CONNECTED)
        self.window.note_connection()
        self.assertEqual(self.window.diagnostics.state, "connected")
        self.window.windows_input = SimpleNamespace(state=kvm_bridge_app.ServerState.WAITING)
        self.window.note_connection()
        self.assertEqual(self.window.diagnostics.state, "disconnected")


if __name__ == "__main__":
    unittest.main()
