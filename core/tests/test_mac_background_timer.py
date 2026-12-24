"""Mac background consumers and capture recovery, without importing native frameworks.

Set IDLECPU4_BASELINE_SHA to run these behaviours against an earlier source revision.
"""

import ast
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from core.tests.test_ui_refresh_scheduling import Timer


ROOT = Path(__file__).resolve().parents[2]


def methods(path, owner, names, namespace):
    baseline = os.environ.get("IDLECPU4_BASELINE_SHA")
    source = (subprocess.run(["git", "show", f"{baseline}:{path}"], cwd=ROOT,
                             check=True, text=True, encoding="utf-8", capture_output=True).stdout
              if baseline else (ROOT / path).read_text(encoding="utf-8"))
    tree = ast.parse(source)
    body = next(node.body for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner)
    selected = [node for node in body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in selected:
        node.decorator_list = []
    exec(compile(ast.Module(body=selected, type_ignores=[]), path, "exec"), namespace)
    return {name: namespace[name] for name in names if name in namespace}


class BackgroundTimerTests(unittest.TestCase):
    def setUp(self):
        self.methods = methods("mac_app/kvm_bridge_app.py", "TrayApp",
            {"_background_tick", "_sync_background_timer", "refresh_status", "check_full_screen"}, dict(
                feature_flags=SimpleNamespace(VM_DISPLAY_ENABLED=False)))

    def tray(self):
        controller = SimpleNamespace(input_ready=True, full_screen_app=None,
            _display_peer_fullscreen_display=None, cfg=SimpleNamespace(crossing={}, hide_addresses=False),
            audio_settings_changed=mock.Mock(), crossing=SimpleNamespace(armed=False),
            redirecting=False, receiving=False, peer_label=None, crossing_paused=False)
        portal = {"enabled": False, "receive_enabled": False}
        window = SimpleNamespace(_pinned_portal_config=lambda: portal,
            _tick_pinned_portal=mock.Mock(), _settings_window_active=lambda: False,
            settle_presence=mock.Mock(), note_connection=mock.Mock(), retry_capture=mock.Mock())
        tray = SimpleNamespace(controller=controller, control_window=window, display_watch=object(),
            full_screen_timer=Timer(), _quitting=False, _notch_failed=False,
            measure_notch=mock.Mock(), request_status_refresh=mock.Mock(),
            _sync_mobile_services=mock.Mock(), windows_input=SimpleNamespace(sync=mock.Mock()),
            gesture_overlay=SimpleNamespace(sync=mock.Mock()), home_pill=SimpleNamespace(sync=mock.Mock()),
            tray_menu=SimpleNamespace(refresh=mock.Mock()))
        for name in ("set_menu_bar_symbol", "_refresh_tray_state", "_sync_status_timer"):
            setattr(tray, name, mock.Mock())
        # The old tick can run unmodified; its missing synchroniser leaves a live timer running.
        tray._sync_background_timer = lambda: None
        for name, method in self.methods.items():
            setattr(tray, name, method.__get__(tray))
        return tray, portal

    def test_dormant_tick_stops_the_periodic_timer(self):
        tray, _ = self.tray()
        tray.full_screen_timer.start()
        tray._background_tick(None)
        self.assertFalse(tray.full_screen_timer.is_alive())
        tray.measure_notch.assert_not_called()
        tray.control_window.retry_capture.assert_not_called()

    def test_each_background_consumer_starts_from_an_event_refresh(self):
        for consumer in ("capture", "displays", "crossing-hold", "local-hold", "portal", "receive", "diagnostics"):
            with self.subTest(consumer=consumer):
                tray, portal = self.tray()
                if consumer == "capture":
                    tray.controller.input_ready = False
                elif consumer == "displays":
                    tray.display_watch = None
                elif consumer in ("crossing-hold", "local-hold"):
                    key = "hold_full_screen" if consumer == "crossing-hold" else "own_screens_hold_full_screen"
                    tray.controller.cfg.crossing[key] = True
                elif consumer in ("portal", "receive"):
                    portal["enabled" if consumer == "portal" else "receive_enabled"] = True
                else:
                    tray.response_diagnostics = True
                tray.check_full_screen = mock.Mock()
                tray.refresh_status(None)
                self.assertTrue(tray.full_screen_timer.is_alive())
                tray.refresh_status(None)
                self.assertEqual(tray.full_screen_timer.starts, 1)

    def test_removing_consumers_hides_the_portal_and_clears_fullscreen_before_stopping(self):
        tray, _ = self.tray()
        tray.full_screen_timer.start()
        tray.controller.full_screen_app = "Previous full-screen app"
        tray.controller._display_peer_fullscreen_display = "display"
        events = []
        tray.control_window._tick_pinned_portal = lambda: events.append("portal")
        stop = tray.full_screen_timer.stop
        tray.full_screen_timer.stop = lambda: (events.append("stop"), stop())
        tray.refresh_status(None)
        self.assertEqual(events, ["portal", "stop"])
        self.assertIsNone(tray.controller.full_screen_app)
        self.assertIsNone(tray.controller._display_peer_fullscreen_display)
        self.assertFalse(tray.full_screen_timer.is_alive())

    def test_failed_notch_polling_and_quitting_do_not_keep_a_timer(self):
        for quitting in (False, True):
            with self.subTest(quitting=quitting):
                tray, _ = self.tray()
                tray.display_watch = None
                tray._notch_failed = True
                tray._quitting = quitting
                tray.full_screen_timer.start()
                tray._background_tick(None)
                self.assertFalse(tray.full_screen_timer.is_alive())

    def test_capture_becoming_ready_stops_retries_on_the_next_tick(self):
        tray, _ = self.tray()
        tray.controller.input_ready = False
        tray.refresh_status(None)
        self.assertTrue(tray.full_screen_timer.is_alive())
        tray.controller.input_ready = True
        tray._background_tick(None)
        self.assertFalse(tray.full_screen_timer.is_alive())


class CaptureStatusTests(unittest.TestCase):
    def capture(self):
        loaded = methods("mac_app/bridge.py", "KVMController",
            {"_input_thread_entry", "_capture_ready_watcher", "_capture_status_changed", "_run_event_tap"},
            dict(threading=threading, gestures=SimpleNamespace(GESTURE_EVENT_TYPES=()),
                 media_keys=SimpleNamespace(NX_SYSDEFINED_EVENT_TYPE=14),
                 tr=lambda text, *_a, **_k: text, N_=lambda text: text))
        capture = SimpleNamespace(logger=mock.Mock(), _return_local=mock.Mock(),
            started=True, _waiting_for_interior_motion=False,
            capture_lock=threading.Lock(), capture_thread=threading.current_thread(),
            _capture_activation_lock=threading.Lock(),
            _capture_permissions_changed=False, tap_ready=threading.Event(),
            responder=SimpleNamespace(cancel_key_routes=mock.Mock()), input_error=None,
            _capture_status_changed=lambda: None)
        for name, method in loaded.items():
            setattr(capture, name, method.__get__(capture))
        return capture

    def test_capture_failure_notifies_after_releasing_the_capture_lock(self):
        capture = self.capture()
        capture._event_tap_worker = mock.Mock(side_effect=RuntimeError("Synthetic capture failure"))
        notified = []
        def changed():
            acquired = capture.capture_lock.acquire(blocking=False)
            notified.append((capture.input_error, capture.capture_thread, acquired))
            if acquired:
                capture.capture_lock.release()
        capture.on_status_change = changed
        capture._input_thread_entry()
        self.assertEqual(notified, [("Synthetic capture failure", None, True)])

    def test_capture_timeout_notifies_the_retry_scheduler(self):
        capture = self.capture()
        capture.tap_ready.wait = lambda **_: False
        def force_local(_reason):
            self.assertTrue(capture._capture_activation_lock.locked())
            self.assertFalse(capture.capture_lock.locked())
        capture._force_local = mock.Mock(side_effect=force_local)
        capture.on_status_change = mock.Mock()
        capture._capture_ready_watcher(capture.tap_ready)
        self.assertIn("two seconds", capture.input_error)
        capture._force_local.assert_called_once_with(capture.input_error)
        capture.on_status_change.assert_called_once_with()

    def test_previous_watchdog_cannot_fail_a_new_attempt(self):
        capture = self.capture()
        expired = SimpleNamespace(wait=lambda **_: False)
        capture._force_local = mock.Mock()
        capture.on_status_change = mock.Mock()
        capture._capture_ready_watcher(expired)
        self.assertIsNone(capture.input_error)
        capture._force_local.assert_not_called()
        capture.on_status_change.assert_not_called()

    def test_watchdog_ignores_previous_permissions(self):
        capture = self.capture()
        capture._capture_permissions_changed = True
        capture.tap_ready.wait = lambda **_: False
        capture._force_local = mock.Mock()
        capture._capture_ready_watcher(capture.tap_ready)
        self.assertIsNone(capture.input_error)
        capture._force_local.assert_not_called()

    def test_capture_success_notifies_without_a_native_event_loop(self):
        capture = self.capture()
        class Quartz:
            def __getattr__(self, name):
                return 0
        quartz = Quartz()
        live, released = [], []
        for name in ("CGEventMaskBit", "CFRunLoopAddSource", "CFRunLoopRemoveSource", "CGEventTapEnable"):
            setattr(quartz, name, lambda *_: None)
        quartz.CGEventMaskBit = lambda *_: 0
        tap = object()
        quartz.CGEventTapCreate = lambda *_: tap
        quartz.CFMachPortCreateRunLoopSource = lambda *_: object()
        quartz.CFRunLoopGetCurrent = lambda: object()
        quartz.CFRunLoopRun = lambda: live.append(capture.event_tap)
        quartz.CFMachPortInvalidate = released.append
        capture.quartz = quartz
        capture.tap_callback_ref = object()
        capture.tap_ready = threading.Event()
        capture.stop_event = SimpleNamespace(is_set=lambda: True)
        capture._drag19_install_annotated_tap = lambda *_: None
        capture._drag19_annotated_source = capture._drag19_annotated_tap = None
        capture.on_status_change = mock.Mock()
        capture._run_event_tap()
        self.assertEqual(live, [tap])
        self.assertEqual(released, [tap])
        self.assertTrue(capture.tap_ready.is_set())
        capture.on_status_change.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
