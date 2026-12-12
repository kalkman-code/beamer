"""Real Qt computer rows display each link's own fresh response and jitter."""

import sys
import tempfile
from time import monotonic
from pathlib import Path
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication
import app_config
import kvm_bridge_win as kvm
import theme
from core import protocol
from core.response_time import ResponseTime
from core.tests.responder_harness import token
from win_app.tests.test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


class SampleLink:
    def __init__(self, clock):
        self.samples = ResponseTime(clock=clock)
        self.peer_samples = ResponseTime(clock=clock)
        self.connected = True
        self.caps = frozenset()
        self.kind = "connected"

    def live(self):
        return self.connected

    def stop(self, wait=True):
        self.connected = False

    def drop(self, reason):
        self.stop()

    @property
    def response_time_ms(self):
        return self.samples.response_time_ms

    @property
    def response_jitter_ms(self):
        return self.samples.jitter_ms

    @property
    def peer_response_time_ms(self):
        return self.peer_samples.response_time_ms


class ComputerResponseBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.assertTrue(self.app.font().family().lower().startswith("hanken"),
                        "geometry requires the bundled Hanken Grotesk font")
        self.enterContext(mock.patch.object(kvm.capture_win, "Hooks", autospec=True))
        self.enterContext(mock.patch("sender.LinkSet.sync"))
        self.enterContext(mock.patch("pinned_portal_safety.SessionSafety.start"))
        if kvm.platform_parts.WAYLAND:
            self.enterContext(mock.patch.object(kvm.global_shortcut_portal.GlobalShortcut, "start"))
        if kvm._NATIVE_PLATFORM == "win32":
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag._start_helper"))
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag.tick"))
        if hasattr(kvm.platform_parts.injector, "stop"):
            self.enterContext(mock.patch.object(kvm.platform_parts.injector, "stop"))
        self.folder = tempfile.TemporaryDirectory()
        self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window._select_page("computers")
        self.window.show()

    def tearDown(self):
        self.window.server.stop()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def refresh(self):
        self.window._set_machine_peers(self.entries)
        self.app.processEvents()
        return [self.window.machines.rows[entry["token"]] for entry in self.entries]


class ComputerResponseMetricsTests(ComputerResponseBase):
    def setUp(self):
        super().setUp()
        self.now = 10.0
        self.first, self.second = SampleLink(lambda: self.now), SampleLink(lambda: self.now)
        self.entries = self.window.book.peers()
        self.first_id, self.second_id = [protocol.read_id(entry["id"]) for entry in self.entries]
        self.enterContext(mock.patch.object(self.window.sender.links, "_link",
            side_effect=lambda peer: self.first if peer == self.first_id else None))
        self.enterContext(mock.patch.object(self.window.sender.links, "up",
            side_effect=lambda peer: peer == self.first_id and self.first.connected))
        self.enterContext(mock.patch.object(self.window.server, "links",
            side_effect=lambda: {self.second_id} if self.second.connected else set()))
        self.enterContext(mock.patch.object(self.window.server, "response_time_ms",
            side_effect=lambda peer: self.second.response_time_ms if peer == self.second_id else None))
        self.enterContext(mock.patch.object(self.window.server, "response_jitter_ms",
            side_effect=lambda peer: self.second.response_jitter_ms if peer == self.second_id else None))
        self.enterContext(mock.patch.object(self.window.server, "peer_response_time_ms",
            side_effect=lambda peer: self.second.peer_response_time_ms if peer == self.second_id else None))

    def test_outgoing_link_does_not_hide_receiver_listener_error(self):
        detail = "The local input listener could not start"
        self.window._status = kvm.ServerState.ERROR
        self.window._status_detail = detail

        self.window._refresh_response_time()

        self.assertEqual(self.window.sidebar.link_word.text(), "Error")
        self.assertEqual(" ".join(self.window.sidebar.link_peer.text().split()), detail)
        self.assertEqual(self.window.sidebar.link_led.tone, theme.state_tone("error"))

    def echo(self, link, milliseconds):
        identifier = link.samples.new_probe()
        link.samples.sent(identifier)
        self.now += milliseconds / 1000
        self.assertTrue(link.samples.echoed(identifier))

    def assert_metrics(self, row, expected):
        wrapped = expected.replace(": ", ":\u00a0").replace(" · ", "\u00a0·\u00a0")
        self.assertEqual(row.response_metrics.text(), wrapped)
        self.assertEqual(row.response_metrics.isVisibleTo(row), bool(expected))

    def test_periodic_clock_updates_each_computer_and_expires_old_metrics(self):
        self.window._peer_entries = self.entries
        self.window._status = kvm.ServerState.CONNECTED
        self.window._status_detail = "Synthetic linked computers"
        self.echo(self.first, 12)
        self.echo(self.second, 31)
        with mock.patch.object(self.window, "_settings_window_active", return_value=True):
            self.window._refresh_window()
            first = self.window.machines.rows[self.entries[0]["token"]]
            self.echo(self.first, 20)
            with mock.patch.object(self.window, "_show_same") as static_settings, \
                    self.assertNoLogs(kvm.LOGGER, level="ERROR"):
                self.window.refresh_timer.start(1000)
                self.window._refresh_window_tick()
                self.assert_metrics(first, "Here: 20 ms · Variation: 8 ms")
                self.now += 3.001
                self.window.refresh_timer.start(1000)
                self.window._refresh_window_tick()
                self.assert_metrics(first, "")
            static_settings.assert_not_called()
        self.window.refresh_timer.stop()

    def test_two_computers_refresh_independently_without_replacing_rows(self):
        self.echo(self.first, 12)
        self.echo(self.first, 20)
        self.echo(self.second, 31)
        self.echo(self.second, 31)
        self.first.peer_samples.report(42)
        self.second.peer_samples.report(37)
        first, second = self.refresh()
        self.assert_metrics(first, "Here: 20 ms · Other computer: 42 ms · Variation: 8 ms")
        self.assert_metrics(second, "Here: 31 ms · Other computer: 37 ms · Variation: 0 ms")
        self.echo(self.first, 15)
        updated = self.refresh()
        self.assertIs(updated[0], first)
        self.assertIs(updated[1], second)
        self.assert_metrics(first, "Here: 15 ms · Other computer: 42 ms · Variation: 5 ms")
        self.assert_metrics(second, "Here: 31 ms · Other computer: 37 ms · Variation: 0 ms")
        self.assertIn("round trip", first.response_metrics.toolTip())
        self.assertIn("round trip", first.response_metrics.accessibleDescription())

    def test_pending_expired_and_disconnected_links_have_no_stale_measurement(self):
        self.echo(self.first, 0)
        first, second = self.refresh()
        self.assert_metrics(first, "Here: 0 ms")
        self.assert_metrics(second, "")
        self.now += 3.001
        self.refresh()
        self.assert_metrics(first, "")
        self.echo(self.first, 10)
        self.first.connected = False
        self.refresh()
        self.assert_metrics(first, "")


class ComputerResponseGeometryTests(ComputerResponseBase):
    def test_one_and_five_computers_keep_the_readout_inside_the_narrow_row(self):
        from core.tests.responder_harness import entry

        link = SampleLink(lambda: 10.0)
        self.assertTrue(link.samples.report(25))
        self.assertTrue(link.peer_samples.report(42))
        self.enterContext(mock.patch.object(self.window.sender.links, '_link', return_value=link))
        original = self.window.book.peers() + [entry(bytes([value]) * 16,
            "A synthetic computer with an exceptionally long name", token=token(value)) for value in (41, 42, 43)]
        for count in (1, 5):
            self.entries = original[:count]
            settings = app_config.load_settings(self.window.config_path)
            settings["peers"] = self.entries
            app_config.write_settings(self.window.config_path, settings)
            self.window._refresh_peers()
            for appearance in ("dark", "light"):
                self.window._apply_appearance(appearance)
                for width in (640, 900):
                    with self.subTest(computers=count, appearance=appearance, width=width):
                        self.window.resize(width, 700)
                        rows = self.refresh()
                        for _ in range(8):
                            self.app.processEvents()
                        self.assertEqual(len(rows), count)
                        for row in rows:
                            self.assertIn("Here:\u00a025 ms", row.response_metrics.text())
                            # Grouped cards show the readout on its own line under the facts (c12a99f6a).
                            for label in (row.facts, row.response_metrics):
                                self.assertTrue(label.isVisibleTo(row))
                                rect = label.rect()
                                rect.moveTopLeft(label.mapTo(row, QPoint()))
                                self.assertGreaterEqual(rect.left(), 0)
                                self.assertLessEqual(rect.right(), row.width())
                                self.assertGreaterEqual(rect.top(), 0)
                                self.assertLessEqual(rect.bottom(), row.height())
                                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))


class WholeWindowReconciliationTests(ComputerResponseBase):
    def test_hidden_addresses_keep_a_raw_status_cache_for_periodic_refresh(self):
        detail = "Could not reach 198.51.100.20"
        self.window._config.hide_addresses = True
        self.window._status = kvm.ServerState.ERROR
        self.window._status_detail = detail
        with mock.patch.object(self.window, "_settings_window_active", return_value=True):
            self.window._refresh_window()
            self.assertEqual(self.window._clock_state, (kvm.ServerState.ERROR, detail))
            self.assertNotEqual(self.window.status_detail.text(), detail)
            with mock.patch.object(self.window, "_show_same") as static_settings, \
                    self.assertNoLogs(kvm.LOGGER, level="ERROR"):
                self.window.refresh_timer.start(1000)
                self.window._refresh_window_tick()
            static_settings.assert_not_called()
        self.window.refresh_timer.stop()

    def test_watcher_delivery_settles_without_rewriting_an_external_edit(self):
        from PySide6.QtTest import QSignalSpy, QTest

        peers = self.window.book.peers()
        self.enterContext(mock.patch.object(self.window, "_design_peer_caps",
            return_value={peers[0]["id"]: frozenset()}))
        self.app.processEvents()
        directory_changes = QSignalSpy(self.window.settings_watcher.directoryChanged)
        file_changes = QSignalSpy(self.window.settings_watcher.fileChanged)
        saved = app_config.load_settings(self.window.config_path)
        saved["name"] = "Changed by synthetic external writer"
        with mock.patch.object(app_config, "_write_json", wraps=app_config._write_json) as write:
            app_config.write_settings(self.window.config_path, saved)
            if sys.platform == "darwin" and self.app.platformName() == "offscreen":
                # The macOS offscreen sandbox receives no FSEvents. Exercise the real
                # watcher connection here while checking native delivery on Windows/Linux.
                self.window.settings_watcher.directoryChanged.emit(str(self.window.config_path.parent))
            else:
                # Atomic replacement may notify the file or its parent.
                deadline = monotonic() + 2
                while not (directory_changes.count() or file_changes.count()) and monotonic() < deadline:
                    QTest.qWait(20)
                self.assertGreater(directory_changes.count() + file_changes.count(), 0,
                                   "the real watcher must deliver the edit")
            self.assertEqual(write.call_count, 1, "only the external writer should save")
            self.assertEqual(self.window._window_settings()["name"], saved["name"])

    def test_announce_persists_capability_transitions_without_a_refresh_loop(self):
        self.window.settings_watcher.blockSignals(True)
        peers = self.window.book.peers()
        first, second = [protocol.read_id(peer["id"]) for peer in peers]
        self.enterContext(mock.patch.object(self.window, "_send_to"))
        for capabilities in (frozenset(), frozenset({"layout"}),
                             frozenset({"layout", "settings"}), frozenset()):
            with self.subTest(capabilities=capabilities), \
                    mock.patch.object(self.window, "_peer_caps", return_value={first: capabilities, second: {"layout"}}), \
                    mock.patch.object(self.window, "_design_peer_caps",
                        return_value={peers[0]["id"]: capabilities, peers[1]["id"]: {"layout"}}):
                self.window._announce(first)
                saved = app_config.load_settings(self.window.config_path)
                self.assertEqual(saved["peers"][0]["caps"], sorted(capabilities))
                self.window._refresh_settings_from_disk()
                with mock.patch.object(app_config, "_write_json", wraps=app_config._write_json) as write:
                    for _ in range(4):
                        self.window._refresh_settings_from_disk()
                    write.assert_not_called()

    def test_live_capabilities_do_not_make_disk_refresh_rewrite_the_same_zones(self):
        self.window.settings_watcher.blockSignals(True)
        peers = self.window.book.peers()
        self.enterContext(mock.patch.object(self.window, "_design_peer_caps",
            return_value={peers[0]["id"]: frozenset()}))
        self.window._refresh_settings_from_disk()
        before = self.window.config_path.read_bytes()
        with mock.patch.object(app_config, "_write_json", wraps=app_config._write_json) as write:
            for _ in range(4):
                self.window._refresh_settings_from_disk()
            self.assertEqual(write.call_count, 0, "unchanged disk refresh must reach a fixed point")
        self.assertEqual(self.window.config_path.read_bytes(), before)

    def test_saved_legacy_capabilities_and_changed_displays_still_reconcile(self):
        from core.return_edge import Rect

        self.window.settings_watcher.blockSignals(True)
        saved = app_config.load_settings(self.window.config_path)
        saved["peers"][0]["caps"] = []
        saved["peers"][1]["caps"] = ["layout"]
        app_config.write_settings(self.window.config_path, saved)
        self.window._own_display_map = {"probe": Rect(0, 0, 1920, 1080)}
        self.window._refresh_settings_from_disk()
        loaded = app_config.load_settings(self.window.config_path)
        self.assertEqual(loaded["layout"][loaded["machine_id"]]["displays"]["probe"]["w"], 1920)
        legacy = [zone for zone in loaded["zones"] if zone["peer"] == saved["peers"][0]["id"]]
        modern = [zone for zone in loaded["zones"] if zone["peer"] == saved["peers"][1]["id"]]
        self.assertTrue(legacy)
        self.assertTrue(all("display" not in zone for zone in legacy))
        self.assertTrue(any(zone.get("display") == "probe" for zone in modern))
        with mock.patch.object(app_config, "_write_json", wraps=app_config._write_json) as write:
            for _ in range(4):
                self.window._refresh_settings_from_disk()
            write.assert_not_called()
