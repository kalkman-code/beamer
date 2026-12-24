"""Idle refresh must not read unchanged files or replace an unchanged picker."""
import math
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import sys
_WIN_APP = Path(__file__).resolve().parents[1]
_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_WIN_APP), str(_REPO_ROOT)]
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QFileSystemWatcher, QObject, QPoint, QRect, QTimer
from PySide6.QtGui import QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidgetItem
import app_config
import kvm_bridge_win as kvm
from feature_ledger import CapabilityLedgerPage
import theme
from core import protocol
from core.desktop_context import DesktopContextFeed
from core.return_edge import Rect
from core.tests import responder_harness
from core.tests import waiting
from phone_features_fixture import phone_features
from actions_on_fixture import actions_on_for


def _no_service_but_group_keyring(thread):
    # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Groups are not
    # under test here, so that setup is left pending; any other service is still a failure.
    if thread.name != "Beamer-groups":
        raise AssertionError("service started")


class IdleRefreshTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.enterContext(phone_features())
        actions_on_for(self, "test_local_action_timer_tracks_runtime_demand",
                       "test_beam_arming_reaches_the_page_with_gesture_feedback_off")
        # British spelling, whatever region the machine running the suite is set to.
        us_region = patch("core.locale.is_us_region", return_value=False)
        us_region.start()
        self.addCleanup(us_region.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "idle-fixture.json"
        saved = app_config.load_settings(self.path)
        saved["check_updates"] = False
        app_config.write_settings(self.path, saved)
        self.blockers = [
            patch.object(threading.Thread, "start", _no_service_but_group_keyring),
            patch.object(kvm.feature_flags, "AUDIO_FOLLOW_ENABLED", False),
            patch.object(kvm.WindowsApplication, "_make_pairing", lambda self: None),
            patch.object(DesktopContextFeed, "start", return_value=None),
            patch.object(kvm.autostart_win, "installed_exe", return_value=None),
        ]
        if sys.platform == "win32":
            # SSH has no input desktop; these fixtures model an unlocked offscreen window.
            self.blockers.append(patch.object(kvm.secure_desktop_win, "input_desktop_name", return_value="Default"))
            self.blockers.append(patch("file_drag_win.NativeFileDrag", return_value=Mock(
                handing_off=False, native_running=threading.Event())))
        for blocker in self.blockers:
            blocker.start()
            self.addCleanup(blocker.stop)
        self.window = kvm.WindowsApplication(self.path)
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window.show()
        self.app.processEvents()
        for _ in range(8):
            self.window._refresh_window()

    def test_input_settings_reads_use_the_cached_snapshot_without_file_stat(self):
        cached = self.window._window_settings()
        with patch.object(Path, "stat", side_effect=AssertionError("input read stat-ed settings")), \
             patch.object(app_config, "load_settings", side_effect=AssertionError("input read settings file")):
            self.assertIs(self.window._window_settings(), cached)

    def tearDown(self):
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.hide()
        self.window.deleteLater()
        # processEvents alone leaves old windows for the next test's first qWait.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        import shiboken6
        self.assertFalse(shiboken6.isValid(self.window), "test window survived teardown")

    def _settle_window(self):
        window = self.window

        class LayoutActivity(QObject):
            serial = 0

            def eventFilter(self, watched, event):
                target = watched
                while target is not None and target is not window:
                    target = target.parent()
                if target is window and event.type() in (
                        QEvent.Type.Resize, QEvent.Type.LayoutRequest, QEvent.Type.UpdateRequest,
                        QEvent.Type.Paint, QEvent.Type.Timer):
                    self.serial += 1
                return False

        activity = LayoutActivity()
        self.app.installEventFilter(activity)
        quiet_turns = turns = 0
        try:
            while quiet_turns < 2 and turns < 200:
                turns += 1
                self.assertTrue(window.isVisible())
                self.assertTrue(window.stack.currentWidget().isVisible())
                before = activity.serial
                self.app.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()
                pending = any(timer.isActive() and timer.interval() == 0
                              for timer in window.findChildren(QTimer))
                quiet_turns = quiet_turns + 1 if activity.serial == before and not pending else 0
            self.assertEqual(quiet_turns, 2, "Visible window layout must settle within 200 turns")
        finally:
            self.app.removeEventFilter(activity)

    def test_unchanged_ticks_do_not_read_settings_or_replace_model(self):
        model = self.window.design_follow_choice.model()
        with patch.object(app_config, "load_settings", side_effect=AssertionError("idle read")):
            for _ in range(8):
                self.window._refresh_window()
        self.assertIs(self.window.design_follow_choice.model(), model)

    def test_idle_files_capabilities_use_the_watched_peer_snapshot(self):
        with patch.object(self.window.book, "peers", side_effect=AssertionError("idle peer read")):
            self.window._refresh_window()

    def test_settings_file_event_refreshes_peer_settings(self):
        self.assertIn(str(self.path), self.window.settings_watcher.files())
        saved = app_config.load_settings(self.path)
        saved["same_before_sync"] = {"saved_at": int(time.time()), "groups": ["crossing"],
                                     "values": {"resistance_px": 80}}
        app_config.write_settings(self.path, saved)
        self.window.settings_watcher.fileChanged.emit(str(self.path))
        self.assertFalse(self.window.same_revert.isHidden())

    def test_directory_change_rearms_settings_file_watch(self):
        # The macOS watcher can reject removePath while its parent folder is watched.
        # Start with a real empty watcher so this tests Beamer's rearm, not Qt's removal backend.
        self.window.settings_watcher.blockSignals(True)
        self.window.settings_watcher.deleteLater()
        self.window.settings_watcher = QFileSystemWatcher([str(self.path.parent)], self.window)
        self.window.settings_watcher.directoryChanged.connect(self.window._refresh_settings_from_disk)
        self.window.settings_watcher.fileChanged.connect(self.window._refresh_settings_from_disk)
        self.assertNotIn(str(self.path), self.window.settings_watcher.files())
        self.window.settings_watcher.directoryChanged.emit(str(self.path.parent))
        self.assertIn(str(self.path), self.window.settings_watcher.files())
        legacy = app_config.legacy_config_path(self.path)
        legacy.write_text("{}", encoding="utf-8")
        self.window._watch_settings_file()
        self.assertIn(str(legacy), self.window.settings_watcher.files())

    def test_beam_arming_reaches_the_page_with_gesture_feedback_off(self):
        page = self.window.beam_settings_page
        self.window._config.beam_show_feedback = False
        with patch.object(page, "capture_armed") as armed:
            self.window._beam_capture._on_armed()
            QCoreApplication.processEvents()
        armed.assert_called_once_with()

    def test_hidden_window_does_not_poll_or_refresh_widgets(self):
        self.window.hide()
        model = self.window.design_follow_choice.model()
        self.window.sender.crossing_paused = True
        self.assertFalse(self.window.refresh_timer.isActive())
        with patch.object(app_config, "load_settings", side_effect=AssertionError("idle read")):
            for _ in range(8):
                self.window.refresh_timer.timeout.emit()
        self.assertEqual(self.window.pause_action.text(), "Pause crossing")
        self.assertIs(self.window.design_follow_choice.model(), model)

    def test_undo_deadline_uses_one_callback_instead_of_idle_polling(self):
        from core import settings_sync
        now = [100.0]
        self.window.same_undo.clock = lambda: now[0]
        self.window.same_undo.offer("crossing", {"resistance_px": 120})
        self.window._show_same()
        timer = self.window.same_undo_timer
        self.assertTrue(timer.isSingleShot(), "Undo must schedule its deadline, not poll it")
        self.assertTrue(timer.isActive())
        self.assertEqual(timer.interval(), settings_sync.UNDO_SECONDS * 1000)
        calls = []
        timer.timeout.connect(lambda: calls.append(now[0]))
        loop = QEventLoop()
        QTimer.singleShot(600, loop.quit)
        loop.exec()
        self.assertEqual(calls, [], "An unchanged Undo offer has a zero-callback idle budget")
        now[0] += settings_sync.UNDO_SECONDS
        timer.timeout.emit()
        self.assertEqual(calls, [now[0]])
        self.assertFalse(timer.isActive())
        self.assertIsNone(self.window.same_undo.group)
        self.assertTrue(self.window.same_markers["crossing"].undo.isHidden())

    def test_undo_hidden_and_minimised_windows_have_no_deadline_clock(self):
        from core import settings_sync
        now = [100.0]
        self.window.same_undo.clock = lambda: now[0]
        self.window.same_undo.offer("crossing", {"resistance_px": 120})
        self.window._show_same()
        self.window.hide()
        self.assertFalse(self.window.same_undo_timer.isActive())
        with patch.object(self.window, "_show_same", side_effect=AssertionError("hidden refresh")):
            self.window.same_undo_timer.timeout.emit()
        now[0] += 5
        self.window.show()
        self.app.processEvents()
        self.assertTrue(self.window.same_undo_timer.isActive())
        self.assertEqual(self.window.same_undo_timer.interval(), (settings_sync.UNDO_SECONDS - 5) * 1000)
        self.window.showMinimized()
        self.assertFalse(self.window.same_undo_timer.isActive())
        self.app.processEvents()
        if self.app.platformName() == "wayland":
            # xdg-shell never reports a minimised state, so Qt hands the window back as normal
            # and the deadline clock resumes as for any visible window.
            self.assertFalse(self.window.isMinimized())
            self.assertTrue(self.window.same_undo_timer.isActive())
        else:
            self.assertFalse(self.window.same_undo_timer.isActive())
        now[0] += settings_sync.UNDO_SECONDS
        self.window.showNormal()
        self.app.processEvents()
        self.assertFalse(self.window.same_undo_timer.isActive())
        self.assertIsNone(self.window.same_undo.group)
        self.assertTrue(self.window.same_markers["crossing"].undo.isHidden())

    def test_replacement_and_early_undo_deadlines_preserve_the_latest_offer(self):
        now = [100.0]
        self.window.same_undo.clock = lambda: now[0]
        self.window.same_undo.offer("crossing", {"resistance_px": 120})
        self.window._show_same()
        now[0] += 10
        self.window.same_undo.offer("names", {"names": {"synthetic": "Previous name"}})
        self.window._show_same()
        now[0] += 20
        self.window.same_undo_timer.stop()
        self.window._same_undo_expired()
        self.assertEqual(self.window.same_undo.group, "names")
        self.assertTrue(self.window.same_undo_timer.isActive())
        self.assertEqual(self.window.same_undo_timer.interval(), 10000)
        self.window.same_undo.clear()
        self.window._show_same()
        self.assertFalse(self.window.same_undo_timer.isActive())

    def test_watched_hidden_fullscreen_ticks_do_not_reread_phone_settings(self):
        self.window.hide()
        with patch.object(app_config, "load_settings", side_effect=AssertionError("idle read")), \
                patch.object(self.window.sender, "check_display_peer_viewers"):
            for _ in range(30):
                self.window._check_full_screen()

    def test_mobile_services_are_synchronised_before_the_first_show(self):
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.hide()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        with patch.object(kvm.WindowsApplication, "_sync_mobile_services") as sync:
            self.window = kvm.WindowsApplication(self.path)
            self.assertFalse(self.window.isVisible())
            sync.assert_called_once_with()

    def test_coming_to_the_front_checks_sound_permissions_again(self):
        self.window.audio_service = service = Mock(spec=["recheck_permissions"])
        self.addCleanup(setattr, self.window, "audio_service", None)
        for active, calls in ((False, 0), (True, 1)):
            with patch.object(self.window, "isActiveWindow", return_value=active):
                self.window.changeEvent(QEvent(QEvent.Type.ActivationChange))
            self.assertEqual(service.recheck_permissions.call_count, calls)

    def test_corrupt_settings_notification_stops_mobile_services(self):
        context, zone = Mock(), Mock()
        self.window.desktop_context, self.window.phone_zone = context, zone
        self.path.write_text('{invalid', encoding='utf-8')
        self.window.settings_watcher.fileChanged.emit(str(self.path))
        context.stop.assert_called_once_with()
        zone.close.assert_called_once_with()
        self.assertIsNone(self.window.desktop_context)
        self.assertIsNone(self.window.phone_zone)

    def test_status_event_burst_refreshes_once_then_returns_to_idle(self):
        self.app.processEvents()
        ticks = []
        self.window.refresh_timer.timeout.connect(lambda: ticks.append(True))
        for index in range(30):
            self.window._set_status(kvm.ServerState.ERROR, f"Synthetic error {index}")
        self.app.processEvents()
        self.assertEqual(self.window.status_detail.text(), "Synthetic error 29")
        self.assertEqual(len(ticks), 1)
        self.assertFalse(self.window.refresh_timer.isActive())

    def test_hidden_events_are_reflected_on_restore_without_idle_polling(self):
        self.window.hide()
        self.window._set_status(kvm.ServerState.ERROR, "Changed while hidden")
        self.app.processEvents()
        self.assertFalse(self.window.refresh_timer.isActive())
        self.window.show()
        self._settle_window()
        self.assertEqual(self.window.status_detail.text(), "Changed while hidden")
        self.assertFalse(self.window.refresh_timer.isActive())

    def test_pause_action_updates_when_toggled_while_hidden(self):
        self.window.hide()
        button_text = self.window.pause_button.text()
        self.window.toggle_pause()
        self.assertEqual(self.window.pause_action.text(), "Resume crossing")
        self.assertEqual(self.window.pause_button.text(), button_text)

    def test_show_keeps_the_secure_desktop_refresh_guard(self):
        self.window.hide()
        self.app.processEvents()
        previous = self.window.status_detail.text()
        self.window._status_detail = "Changed on the secure desktop"
        with patch.object(kvm, "_NATIVE_PLATFORM", "win32"), \
             patch.object(kvm, "secure_desktop_win", SimpleNamespace(
                 input_desktop_name=lambda: "Winlogon"), create=True):
            self.window.show()
            self.assertEqual(self.window.status_detail.text(), previous)
            self.assertFalse(self.window.refresh_timer.isActive())

    def test_sending_event_updates_redirect_controls_when_hidden(self):
        self.window.hide()
        with patch.object(self.window, "_redirect_text", return_value="Send input"):
            self.window._on_sending(False, "Not connected")
        self.assertFalse(self.window.redirect_action.isVisible())
        self.assertFalse(self.window.redirect_action.isEnabled())

    def test_settings_event_reconciles_displays_while_hidden(self):
        self.window.hide()
        self.window._own_display_map = {"probe": Rect(0, 0, 1920, 1080)}
        self.window._refresh_settings_from_disk()
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["layout"][saved["machine_id"]]["displays"]["probe"]["w"], 1920)

    def test_hidden_settings_event_defers_peer_rows_until_show(self):
        self.window.hide()
        saved = app_config.load_settings(self.path)
        saved["same_before_sync"] = {"saved_at": int(time.time()), "groups": ["crossing"],
                                     "values": {"resistance_px": 80}}
        app_config.write_settings(self.path, saved)
        with patch.object(self.window, "_set_machine_peers", wraps=self.window._set_machine_peers) as set_peers:
            self.window._refresh_settings_from_disk()
            set_peers.assert_not_called()
            self.assertTrue(self.window._settings_ui_dirty)
            self.window.show()
            set_peers.assert_called()
        self.assertFalse(self.window._settings_ui_dirty)

    def test_legacy_phone_layout_messages_are_ignored_cleanly_and_refresh_visible_mobile_page(self):
        phone = protocol.id_text(responder_harness.B)
        self.window.hide()
        self.window._page = "mobile"
        with patch.object(self.window.mobile_page, "refresh") as refresh_page:
            self.window._on_phone_layout(phone, {"type": "phone_layout_manifest", "request_id": "00000000-0000-4000-8000-000000000001"})
            refresh_page.assert_not_called()
        self.window.show()
        self.window._page = "mobile"
        with patch.object(self.window.mobile_page, "refresh") as refresh_page:
            self.window._on_phone_layout(phone, {"type": "phone_layout_changed"})
            refresh_page.assert_called_once()

    def test_show_refreshes_once_after_a_fresh_hidden_state_read(self):
        self.window.hide()
        saved = app_config.load_settings(self.path)
        saved["same_before_sync"] = {"saved_at": int(time.time()), "groups": ["crossing"],
                                     "values": {"resistance_px": 80}}
        app_config.write_settings(self.path, saved)
        with patch.object(app_config, "load_settings", wraps=app_config.load_settings) as load:
            self.window.show()
            self.assertGreaterEqual(load.call_count, 1)
        self.app.processEvents()
        self.assertFalse(self.window.refresh_timer.isActive())
        self.assertFalse(self.window.same_revert.isHidden())

    def test_minimising_stops_refresh_and_restore_refreshes_immediately(self):
        self.window.showMinimized()
        self.assertFalse(self.window.refresh_timer.isActive())
        self.window._sending_detail = "Connected after minimising"
        self.window.showNormal()
        self.assertEqual(self.window.send_hint.text(), "Connected after minimising")
        turns = 0
        while self.window.refresh_timer.isActive() and turns < 20:
            turns += 1
            self.assertTrue(self.window.refresh_timer.isSingleShot())
            self.assertEqual(self.window.refresh_timer.interval(), 0)
            self.app.processEvents()
        self.assertFalse(self.window.refresh_timer.isActive())

    def test_local_action_timer_tracks_runtime_demand(self):
        self.window._config.virtual_desktops = {"accept_remote": False, "actions": []}
        self.window.local_actions.replace(self.window._config.virtual_desktops)
        self.window._sync_local_action_timer()
        self.assertFalse(self.window.local_action_timer.isActive())
        self.window._config.virtual_desktops = {"accept_remote": True, "actions": []}
        self.window.local_actions.replace(self.window._config.virtual_desktops)
        self.window._sync_local_action_timer()
        self.assertFalse(self.window.local_action_timer.isActive())
        from core.tests.test_local_actions import Backend
        with patch.object(self.window.local_actions, "backend", Backend()):
            self.window.local_actions.motion(1, 0)
        self.app.processEvents()
        should_run = not kvm.platform_parts.WAYLAND
        self.assertEqual(self.window.local_action_timer.isActive(), should_run)
        self.window._config.virtual_desktops = {"accept_remote": False, "actions": []}
        self.window.local_actions.replace(self.window._config.virtual_desktops)
        self.window._sync_local_action_timer()
        self.assertFalse(self.window.local_action_timer.isActive())

    def test_design_model_changes_when_a_link_or_name_changes(self):
        peer = protocol.id_text(responder_harness.B)
        saved = app_config.load_settings(self.path)
        saved["peers"] = [responder_harness.entry(responder_harness.B, "Peer", send=False)]
        app_config.write_settings(self.path, saved)
        self.window._design_peer_caps = lambda: {peer: {"design_sync", "layout"}}
        self.window._refresh_settings_from_disk()
        choice = self.window.design_follow_choice
        self.assertEqual(choice.count(), 2)
        self.assertEqual(choice.itemText(1), "Peer")
        self.assertFalse(choice.model().item(1).isEnabled())
        self.window._design_states[peer] = {}
        self.window._refresh_window()
        self.assertTrue(choice.model().item(1).isEnabled())
        saved["peers"][0]["name"] = "Renamed peer"
        app_config.write_settings(self.path, saved)
        self.window._refresh_settings_from_disk()
        self.assertEqual(choice.itemText(1), "Renamed peer")
        self.window._design_peer_caps = lambda: {}
        self.window._refresh_window()
        self.assertEqual(choice.count(), 1)

    def test_a_temporary_read_failure_retries_and_keeps_last_good_snapshot(self):
        saved = app_config.load_settings(self.path)
        saved["same_before_sync"] = {"saved_at": int(time.time()), "groups": ["crossing"],
                                     "values": {"resistance_px": 80}}
        app_config.write_settings(self.path, saved)
        with patch.object(app_config, "load_settings", side_effect=OSError("temporary failure")):
            self.window._refresh_settings_from_disk()
        self.assertTrue(self.window.same_revert.isHidden())
        self.window._refresh_settings_from_disk()
        self.assertFalse(self.window.same_revert.isHidden())

    def test_column_fit_does_not_set_an_unchanged_width(self):
        self._settle_window()
        fitter = self.window.stack.currentWidget().column_fit
        self.assertTrue(fitter.scroll.isVisible())
        fitter.fit()
        with patch.object(fitter.column, "setFixedWidth", wraps=fitter.column.setFixedWidth) as setter:
            fitter.fit()
            setter.assert_not_called()
            viewport_width = fitter.scroll.viewport().width()
            self.window.resize(self.window.width() + 200, self.window.height())
            self._settle_window()
            self.assertGreater(fitter.scroll.viewport().width(), viewport_width)
            fitter.fit()
            self.assertGreaterEqual(setter.call_count, 1)
            self.assertEqual(setter.call_args.args[0], fitter.column.width())
            setter.reset_mock()
            fitter.fit()
            setter.assert_not_called()

    def test_pair_a_machine_brings_every_method_button_into_view_once_layout_has_settled(self):
        self.window._select_page("readiness")
        self.window.resize(900, 640)
        self._settle_window()
        self.window.machines.pair_button.click()
        QTest.qWait(300)
        self._settle_window()
        scroll = self.window.stack.currentWidget()
        buttons = [button for button in self.window.sheet.findChildren(QAbstractButton)
                   if button.isVisibleTo(self.window)]
        self.assertTrue(buttons)
        bottom = buttons[-1].mapTo(scroll.widget(), QPoint(0, 0)).y() + buttons[-1].height()
        shown = scroll.verticalScrollBar().value() + scroll.viewport().height()
        self.assertLessEqual(bottom, shown, "the pairing methods sit below the visible page")

    def test_nearby_candidate_stays_fully_visible_in_readiness_page_without_scrolling(self):
        self._check_nearby_arrivals()

    def test_nearby_burst_reveals_the_current_first_row_without_scrolling(self):
        self._check_nearby_arrivals(burst=True)

    def test_nearby_candidate_stays_fully_visible_in_compact_readiness_inspector(self):
        self._check_nearby_arrivals(height=640)

    def test_nearby_burst_reveals_the_current_first_row_in_compact_readiness_inspector(self):
        self._check_nearby_arrivals(burst=True, height=640)

    def test_nearby_burst_keeps_a_wrapped_candidate_visible_after_layout_settles(self):
        self._check_nearby_arrivals(burst=True, height=640, name="Studio PC on the upstairs landing")

    def _check_nearby_arrivals(self, burst=False, height=900, name="Nearby PC"):
        original_pairing = self.window.pairing
        pairing = SimpleNamespace(
            code=None,
            nearby_status={"state": "searching", "seconds_left": 60, "peers": [], "peer": None},
            machines=lambda: [],
        )
        self.window.pairing = pairing
        try:
            self.window.resize(1100, height)
            self.window._open_pairing_sheet()
            self._settle_window()

            ledger = self.window._page_ledgers["readiness"]
            scroll = self.window.stack.currentWidget()
            self.assertTrue(scroll.isVisible())
            self.window._refresh_pairing()
            self._settle_window()
            if height == 640:
                self.assertGreater(scroll.verticalScrollBar().maximum(), 0,
                                   "The compact inspector must have real content to scroll")
            nearby = self.window.sheet.nearby_box
            nearby_top = nearby.mapTo(scroll.widget(), QPoint(0, 0)).y()
            desired_scroll = max(0, nearby_top + nearby.height() - scroll.viewport().height() + 5)
            scroll.verticalScrollBar().setValue(desired_scroll)
            self.app.processEvents()
            idle_scroll_position = scroll.verticalScrollBar().value()

            peer = {"id": "nearby", "nearby": "window", "name": name, "platform": "windows",
                    "address": "192.0.2.51"}
            pairing.nearby_status = {"state": "choosing", "seconds_left": 55,
                                     "peers": [peer], "peer": None}
            self.window._refresh_window()
            if burst:
                pairing.nearby_status["peers"].append(dict(peer, id="second", name="Second PC"))
                self.window._refresh_pairing()

            row = self.window.sheet.nearby_group.buttons()[0]
            paints = []

            class PaintObserver(QObject):
                def eventFilter(self, watched, event):
                    if event.type() == QEvent.Type.Paint:
                        paints.append(event.rect())
                    return False

            observer = PaintObserver(row)
            row.installEventFilter(observer)

            def fully_visible():
                rect = QRect(row.mapTo(scroll.viewport(), QPoint(0, 0)), row.size())
                return (row.isVisible() and row.height() > 0
                        and scroll.viewport().rect().contains(rect)
                        and QRegion(row.rect()).subtracted(row.visibleRegion()).isEmpty() and bool(paints))

            # Layout fitting and its deferred reveal need separate event-loop turns.
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while not fully_visible() and time.monotonic() < deadline:
                QTest.qWait(10)
            self.assertTrue(fully_visible(), "candidate did not become visible and paint while idle")
            row_rect = QRect(row.mapTo(scroll.viewport(), QPoint(0, 0)), row.size())
            self.assertTrue(row.isVisible())
            self.assertGreater(row.height(), 0)
            self.assertTrue(scroll.viewport().rect().contains(row_rect),
                            f"row={row_rect}, viewport={scroll.viewport().rect()}, "
                            f"scroll={scroll.verticalScrollBar().value()}/{scroll.verticalScrollBar().maximum()}, "
                            f"document={scroll.widget().size()}, ledger={self.window._page_ledgers['readiness'].size()}, "
                            f"sheet={self.window.sheet.size()}, nearby={self.window.sheet.nearby_box.size()}")
            self.assertTrue(QRegion(row.rect()).subtracted(row.visibleRegion()).isEmpty())
            scroll_delta = scroll.verticalScrollBar().value() - idle_scroll_position
            self.assertGreaterEqual(scroll_delta, 0)
            self.assertLessEqual(scroll_delta, row.height())

            QTest.qWait(100)
            self.assertTrue(fully_visible())
            scroll.verticalScrollBar().setValue(max(0, scroll.verticalScrollBar().value() - 120))
            QTest.qWait(100)
            user_position = scroll.verticalScrollBar().value()
            pairing.nearby_status["peers"].append(dict(peer, id="third", name="Third PC"))
            self.window._refresh_pairing()
            QTest.qWait(300)
            self.assertEqual(scroll.verticalScrollBar().value(), user_position,
                             "later candidates must not pull the user back to the first result")
        finally:
            self.window.pairing = original_pairing

    def test_nearby_reveal_does_not_scroll_to_a_retained_sheet_after_page_switch(self):
        original_pairing = self.window.pairing
        pairing = SimpleNamespace(
            code=None,
            nearby_status={"state": "searching", "seconds_left": 60, "peers": [], "peer": None},
            machines=lambda: [],
        )
        self.window.pairing = pairing
        try:
            self.window._open_pairing_sheet()
            self._settle_window()
            scroll = self.window.stack.currentWidget()
            self.assertTrue(scroll.isVisible())
            scroll.verticalScrollBar().setValue(40)
            self.app.processEvents()

            peer = {"id": "nearby", "nearby": "window", "name": "Nearby PC", "platform": "windows",
                    "address": "192.0.2.51"}
            pairing.nearby_status = {"state": "choosing", "seconds_left": 55,
                                     "peers": [peer], "peer": None}
            self.window._refresh_pairing()
            row = self.window.sheet.nearby_group.buttons()[0]
            self.window._select_page("readiness")
            scroll_position = scroll.verticalScrollBar().value()
            QTest.qWait(20)

            self.assertFalse(row.isVisible())
            self.assertEqual(scroll.verticalScrollBar().value(), scroll_position)
        finally:
            self.window.pairing = original_pairing

    def test_nearby_reveal_is_cancelled_when_search_ends_before_layout(self):
        original_pairing = self.window.pairing
        pairing = SimpleNamespace(
            code=None, machines=lambda: [],
            nearby_status={"state": "searching", "seconds_left": 60, "peers": []},
        )
        self.window.pairing = pairing
        try:
            self.window._open_pairing_sheet()
            self._settle_window()
            scroll = self.window.stack.currentWidget()
            self.assertTrue(scroll.isVisible())
            scroll.verticalScrollBar().setValue(0)
            pairing.nearby_status = {"state": "choosing", "peers": [
                {"id": "nearby", "name": "Nearby PC", "platform": "windows", "address": "192.0.2.51"}]}
            self.window._refresh_pairing()
            pairing.nearby_status = {"state": "expired", "peers": []}
            self.window._refresh_pairing()
            QTest.qWait(300)
            self.assertTrue(self.window.sheet.nearby_choices.isHidden())
            self.assertEqual(scroll.verticalScrollBar().value(), 0)
        finally:
            self.window.pairing = original_pairing

    def test_pointer_selection_selects_once(self):
        sidebar = self.window.sidebar
        self.window._select_page("design")
        self.window._select_page("app")
        saved_mode = app_config.load_config(self.path, unpaired_ok=True).input_mode
        with patch.object(sidebar, "select", wraps=sidebar.select) as select:
            sidebar._pointer_select("features")
            select.assert_called_once_with("features")
        self.assertEqual(self.window._page, "features")
        self.assertEqual(self.window.stack.currentIndex(), self.window._page_indexes["features"])
        grouped = not hasattr(self.window.features_page, "register")
        if grouped:
            self.assertEqual(self.window.features_page._active_capability.key, "input-mode")
            self.assertEqual(self.window._inspector_source, "keyboard")
        else:
            self.assertIsNone(self.window.features_page._active_capability)
            self.assertEqual(self.window._inspector_source, "")
        self.assertEqual(self.window._active_inspector, "input-mode" if grouped else "features")
        self.assertTrue(self.window.features_page.isVisible())
        self.assertTrue(self.window.input_mode_choice.view.isVisibleTo(self.window.features_page))
        ledger = self.window.features_page
        item, capability = next(record for record in ledger._records if record[1].key == "input-mode")
        if grouped:
            self.assertIs(capability.controls, item)
            self.assertTrue(item.isAncestorOf(self.window.input_mode_choice.view))
        else:
            self.assertIs(capability.controls, self.window.input_mode_module)
            body = ledger._inline_detail_containers[item.data(0, kvm.Qt.ItemDataRole.UserRole + 3)]
            self.assertTrue(body.isAncestorOf(self.window.input_mode_choice.view))
        self.assertEqual(app_config.load_config(self.path, unpaired_ok=True).input_mode, saved_mode)

    def test_design_destination_selects_the_design_page_once(self):
        sidebar = self.window.sidebar
        with patch.object(sidebar, "select", wraps=sidebar.select) as select:
            self.window._select_page("design")
            select.assert_called_once_with("design")
        self.assertEqual(self.window._page, "design")

    def test_unchanged_peer_row_skips_setters_but_changed_row_is_shown(self):
        saved = app_config.load_settings(self.path)
        saved["peers"] = [responder_harness.entry(responder_harness.B, "Peer", send=False)]
        app_config.write_settings(self.path, saved)
        self.window._refresh_settings_from_disk()
        self.window._refresh_window()
        row = next(iter(self.window.machines.rows.values()))
        with patch.object(row.left_out, "setChecked", wraps=row.left_out.setChecked) as setter:
            self.window._refresh_window()
            setter.assert_not_called()
            self.window._peer_entries[0]["left_out"] = True
            self.window._refresh_window()
            self.assertTrue(row.left_out.isChecked())
            setter.assert_called_once()

    def test_hidden_file_change_is_reflected_when_shown(self):
        self.window.hide()
        saved = app_config.load_settings(self.path)
        saved["same_before_sync"] = {"saved_at": int(time.time()), "groups": ["crossing"],
                                     "values": {"resistance_px": 80}}
        app_config.write_settings(self.path, saved)
        self.window._refresh_window()
        self.window.show()
        self.assertFalse(self.window.same_revert.isHidden())

    def test_non_window_handle_during_show_does_not_interrupt_refresh(self):
        handle = self.window._settings_window_handle
        self.window.hide()
        with patch.object(self.window, "windowHandle", return_value=Mock(spec=QWidgetItem)):
            self.window.show()
            self.assertFalse(self.window._settings_window_active())
            self.assertIs(self.window._settings_window_handle, handle)

    def test_show_refreshes_all_state_before_processing_paint_events(self):
        self.window.hide()
        self.app.processEvents()
        self.assertFalse(self.window.windowHandle().isExposed())
        saved = app_config.load_settings(self.path)
        peer = protocol.id_text(responder_harness.B)
        saved["peers"] = [responder_harness.entry(responder_harness.B, "New peer", send=False)]
        app_config.write_settings(self.path, saved)
        self.window._paired = True
        self.window._config.same_groups = ["design"]
        self.window._config.same_on_both = True
        self.window._status = kvm.ServerState.CONNECTED
        self.window._status_detail = "New connection"
        self.window._sending_detail = "Connected to the new peer"
        self.window.sender.crossing_paused = True
        self.window._design_peer_caps = lambda: {peer: {"design_sync", "layout"}}
        self.window._design_states[peer] = {}
        self.window.show()
        self.assertEqual(self.window.status_heading.text(), kvm.STATUS_TITLES[kvm.ServerState.CONNECTED])
        self.assertEqual(self.window.status_detail.text(), "New connection")
        self.assertEqual(self.window.send_hint.text(), "Connected to the new peer")
        self.assertEqual(self.window.pause_button.text(), "Resume crossing")
        self.assertTrue(self.window.same_checks["design"].isChecked())
        self.assertTrue(self.window.same_master_switch.isEnabled())
        self.assertEqual(self.window.design_follow_choice.itemText(1), "New peer")
        self.assertEqual(next(iter(self.window.machines.rows.values())).name.text(), "New peer")

    def test_display_geometry_change_is_reconciled_without_a_file_edit(self):
        self.window._own_display_map = {"probe": Rect(0, 0, 1920, 1080)}
        self.window._reconcile_displays()
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["layout"][saved["machine_id"]]["displays"]["probe"],
                         {"x": 0, "y": 0, "w": 1920, "h": 1080})
        self.window._own_display_map = {"probe": Rect(0, 0, 2560, 1440)}
        self.window._reconcile_displays()
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["layout"][saved["machine_id"]]["displays"]["probe"]["w"], 2560)

    def test_display_signal_refreshes_hardware_before_reconciling(self):
        def changed_geometry():
            self.window._own_display_map = {"probe": Rect(0, 0, 2560, 1440)}

        with patch.object(self.window, "_refresh_own_displays", side_effect=changed_geometry) as refresh:
            self.app.primaryScreen().geometryChanged.emit(self.app.primaryScreen().geometry())
        refresh.assert_called_once()
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["layout"][saved["machine_id"]]["displays"]["probe"]["w"], 2560)

    def test_restore_refreshes_state_without_waiting_for_a_tick(self):
        self.window.showMinimized()
        self.window._sending_detail = "Connected after minimising"
        self.window.showNormal()
        self.assertEqual(self.window.send_hint.text(), "Connected after minimising")

    def test_unrelated_setting_change_settles_without_endless_disk_reads(self):
        saved = app_config.load_settings(self.path)
        saved["volume"] = 75
        app_config.write_settings(self.path, saved)
        # The settings watcher consumes the file change.
        self.window._refresh_settings_from_disk()
        # Subsequent ticks are settled and idle: must not load settings from disk
        with patch.object(app_config, "load_settings", side_effect=AssertionError("idle read")):
            for _ in range(8):
                self.window._refresh_window()

    def test_readiness_layout_settles_after_resize_and_stays_idle(self):
        self.window._select_page('readiness')
        for width in (900, 640, 1300):
            self.window.resize(width, 800)
            self._settle_window()
            timers = self.window.stack.currentWidget().findChildren(QTimer)
            fired = []
            for timer in timers:
                timer.timeout.connect(lambda: fired.append(True))
            QTest.qWait(150)
            self.assertEqual(fired, [], 'Settled readiness must not schedule further layout work')

    def test_visible_ledgers_do_not_repeat_adaptation_after_layout_settles(self):
        self._settle_window()
        pages = [self.window.features_page, *self.window._page_ledgers.values()]
        grouped_pages = [page for page in pages if not hasattr(page, "register") and page.isVisible()]
        if grouped_pages:
            from grouped_settings import OptionRow
            rows = [row for page in grouped_pages for row in page.findChildren(OptionRow)
                    if row.isVisibleTo(page)]
            self.assertTrue(rows, 'The shown Grouped settings pages must contain visible option rows')
            fired = {row: 0 for row in rows}
            reflow = OptionRow.reflow

            def count_reflow(row, *args):
                if row in fired:
                    fired[row] += 1
                return reflow(row, *args)

            with patch.object(OptionRow, "reflow", new=count_reflow):
                QTest.qWait(150)
            self.assertTrue(all(count <= 1 for count in fired.values()),
                            f'Settled Grouped rows must not repeat layout adaptation: {fired}')
        else:
            ledgers = [page for page in self.window.findChildren(CapabilityLedgerPage) if page.isVisible()]
            self.assertTrue(ledgers, 'The shown settings window must have a visible capability ledger')
            fired = {page: 0 for page in ledgers}
            for page in ledgers:
                page._adapt_timer.timeout.connect(lambda page=page: fired.__setitem__(page, fired[page] + 1))
            QTest.qWait(150)
            self.assertTrue(all(count <= 1 for count in fired.values()),
                            f'Settled ledgers must not spin their layout timers: {fired}')

    def test_hidden_ledgers_do_not_schedule_layout_adaptation(self):
        # Visit both grouped pages so their deferred rows and column fits exist.
        pages = []
        for key in ("app", "transfers"):
            self.window._select_page(key)
            ledger = self.window._page_ledgers[key]
            self.assertTrue(ledger.isVisible(), key)
            fit = self.window.stack.currentWidget().column_fit
            fit.timer.stop()  # Discard any request from showing the page.
            QCoreApplication.sendEvent(fit.column, QEvent(QEvent.Type.LayoutRequest))
            self.assertTrue(fit.timer.isActive(), key)
            pages.append((key, ledger, fit))

        self.window.hide()
        self.app.processEvents()
        for key, ledger, fit in pages:
            with self.subTest(page=key):
                self.assertFalse(ledger.isVisible())
                self.assertFalse(fit.timer.isActive())
                ledger.refresh_states()
                QCoreApplication.sendEvent(fit.column, QEvent(QEvent.Type.LayoutRequest))
                self.assertFalse(fit.timer.isActive(), "Hidden pages must defer layout adaptation")

    def test_idle_window_bounds_timer_fires_and_generates_zero_paints(self):
        window = self.window
        class PaintTimerCounter(QObject):
            def __init__(self):
                super().__init__()
                self.paints = 0
                self.timers = 0
            def eventFilter(self, watched, event):
                target = watched
                while target is not None and target is not window:
                    target = target.parent()
                if target is not window:
                    return False
                if event.type() == QEvent.Type.Paint:
                    self.paints += 1
                elif event.type() == QEvent.Type.Timer:
                    self.timers += 1
                return False

        self._settle_window()
        counter = PaintTimerCounter()
        self.app.installEventFilter(counter)
        ticks = []
        on_tick = lambda: ticks.append(True)
        window.refresh_timer.timeout.connect(on_tick)
        try:
            self.assertTrue(window.isVisible())
            self.assertTrue(window.stack.currentWidget().column_fit.scroll.isVisible())
            window.refresh_timer.start()
            self.assertTrue(window.refresh_timer.isActive())
            loop = QEventLoop()
            deadline = QTimer()
            deadline.setSingleShot(True)
            deadline.setTimerType(kvm.Qt.TimerType.PreciseTimer)
            start = time.monotonic()

            def finish_observation():
                remaining = start + 0.5 - time.monotonic()
                if remaining > 0:
                    deadline.start(max(1, math.ceil(remaining * 1000)))
                else:
                    loop.quit()

            deadline.timeout.connect(finish_observation)
            deadline.start(500)
            loop.exec()
            self.assertGreaterEqual(time.monotonic() - start, 0.5)
            self.assertTrue(window.isVisible())
            self.assertTrue(window.stack.currentWidget().column_fit.scroll.isVisible())
            self.assertEqual(len(ticks), 1, "The idle refresh timer must fire once")
            self.assertFalse(window.refresh_timer.isActive())
            self.assertEqual(counter.paints, 0, "Idle window must generate zero paint events")
            self.assertLessEqual(counter.timers, 6, "Idle window timers must be bounded")
        finally:
            window.refresh_timer.stop()
            window.refresh_timer.timeout.disconnect(on_tick)
            self.app.removeEventFilter(counter)

    def test_atlas_canvas_skips_update_and_geometry_on_unchanged_tiles(self):
        if not hasattr(self.window, "atlas_canvas"):
            return
        canvas = self.window.atlas_canvas
        canvas.set_tiles(canvas.tiles, canvas.labels, canvas.states, canvas.selected,
                         canvas.cycle_mode, canvas.cycle, canvas.capable, canvas.own_id,
                         canvas.rename_values)
        canvas.set_left_out(canvas.left_out_ids, canvas.in_use)
        with patch.object(canvas, "update", wraps=canvas.update) as updater, \
             patch.object(canvas, "_geometry", wraps=canvas._geometry) as geometry:
            canvas.set_tiles(canvas.tiles, canvas.labels, canvas.states, canvas.selected,
                             canvas.cycle_mode, canvas.cycle, canvas.capable, canvas.own_id,
                             canvas.rename_values)
            updater.assert_not_called()
            geometry.assert_not_called()
            canvas.set_left_out(canvas.left_out_ids, canvas.in_use)
            updater.assert_not_called()
            geometry.assert_not_called()
