"""App sharing consent and lifecycle with inert capture, timer and executor boundaries."""
import threading
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import app_beam_feature as feature

CONSOLE_KEY = getattr(feature.Quartz, 'kCGSessionOnConsoleKey', 'kCGSSessionOnConsoleKey')
LOGIN_KEY = getattr(feature.Quartz, 'kCGSessionLoginDoneKey', 'kCGSessionLoginDoneKey')


class AppBeamFeatureTests(unittest.TestCase):
    def setUp(self):
        self.capture = self.enterContext(mock.patch.object(feature, "AppWindowCapture")).return_value
        self.service = self.enterContext(mock.patch.object(feature.app_beam, "Service")).return_value
        timer = self.enterContext(mock.patch.object(feature, "AppTimer"))
        self.timer = timer.return_value
        self.pool = self.enterContext(mock.patch.object(feature, "ThreadPoolExecutor")).return_value
        self.session = self.enterContext(mock.patch.object(feature.Quartz, "CGSessionCopyCurrentDictionary",
            return_value={CONSOLE_KEY: True, LOGIN_KEY: True}))
        self.runtime = mock.Mock()
        self.runtime.physical_serial.return_value = 41
        self.runtime.local_approval.return_value = True
        self.controller = NS(receiving=False, redirecting=False, owner=NS(away=False),
                             stop_event=threading.Event(), beam_endpoint=NS(runtime=self.runtime))
        self.settings = {"peers": [{"id": "peer", "platform": "windows", "port": 24820}]}
        self.feature = feature.AppBeamFeature(self.controller, lambda: self.settings)
        self.addCleanup(self.feature.close)
        timer.assert_called_once_with(self.feature.tick, .2)
        self.timer.start.assert_called_once_with()

    def test_only_an_active_paired_desktop_can_share(self):
        self.assertTrue(self.feature.allowed("peer"))
        for changes in ({"platform": "ios", "port": 0}, {"in_use": False}, {"port": 0},
                        {"group_id": "group", "group_existing": False}):
            with self.subTest(changes=changes):
                peer = {"id": "peer", "platform": "windows", "port": 24820, **changes}
                self.settings["peers"] = [peer]
                self.assertFalse(self.feature.allowed("peer"))
        self.settings["peers"] = [{"id": "peer", "platform": "linux", "port": 24820,
                                    "group_id": "group", "group_existing": True}]
        self.assertTrue(self.feature.allowed("peer"))
        self.assertFalse(self.feature.allowed("unknown"))

    def test_capture_requires_an_unlocked_local_session_and_local_input(self):
        self.assertTrue(self.feature.safe())
        for session in (None, {}, {CONSOLE_KEY: True},
                        {CONSOLE_KEY: True, LOGIN_KEY: True,
                         "CGSSessionScreenIsLocked": True}):
            self.session.return_value = session
            self.assertFalse(self.feature.safe())
        self.session.return_value = {CONSOLE_KEY: True, LOGIN_KEY: True}
        for attr in ("receiving", "redirecting"):
            setattr(self.controller, attr, True)
            self.assertFalse(self.feature.safe())
            setattr(self.controller, attr, False)
        self.controller.owner.away = True
        self.assertFalse(self.feature.safe())
        self.controller.owner.away = False
        self.controller.stop_event.set()
        self.assertFalse(self.feature.safe())

    def test_session_query_failure_refuses_capture_without_escaping_to_timer(self):
        self.session.side_effect = RuntimeError("WindowServer unavailable")
        self.assertFalse(self.feature.safe())

    def test_capture_adapter_failure_refuses_capture_without_escaping_to_timer(self):
        self.capture._adapter.side_effect = OSError("capture service unavailable")
        self.assertFalse(self.feature.safe())

    def test_start_requires_fresh_local_approval_and_a_current_window(self):
        self.feature.windows = [("window-1", "Editor")]
        self.assertFalse(self.feature.start("link", "window-1", "Editor", "balanced"))
        self.service.offer.assert_not_called()
        self.feature.arm_approval()
        self.assertFalse(self.feature.start("link", "closed", "Editor", "balanced"))
        self.service.offer.assert_not_called()
        self.service.offer.return_value = True
        self.assertTrue(self.feature.start("link", "window-1", "Editor", "balanced"))
        self.service.offer.assert_called_once_with("link", "window-1", "Editor", "balanced")
        self.runtime.local_approval.assert_called_with(41)
        self.service.offer.return_value = False
        self.assertFalse(self.feature.start("link", "window-1", "Editor", "balanced"))
        self.assertIn("Reconnect", self.feature.status)

    def test_remote_approval_is_refused_but_decline_remains_available(self):
        self.feature.decide(True)
        self.service.decide.assert_not_called()
        self.feature.decide(False)
        self.service.decide.assert_called_once_with(False)
        self.feature.arm_approval()
        self.feature.decide(True)
        self.service.decide.assert_called_with(True)

    def test_permission_prompt_is_never_queued_without_local_approval(self):
        self.feature.refresh_windows(permission=True)
        self.pool.submit.assert_not_called()
        self.feature.arm_approval()
        self.feature.refresh_windows(permission=True)
        self.pool.submit.assert_called_once_with(self.feature._list_windows, True)
        self.feature.refresh_windows()
        self.pool.submit.assert_called_once()

    def test_listing_resets_busy_state_after_permission_failure_and_after_success(self):
        self.capture.request_permission.side_effect = OSError("permission unavailable")
        self.feature._listing = True
        self.feature._list_windows(True)
        self.assertEqual(self.feature.windows, [])
        self.assertFalse(self.feature._listing)
        self.assertIn("unavailable", self.feature.status)
        self.capture.windows.return_value = [("window-1", "Editor")]
        self.feature._list_windows(False)
        self.assertEqual(self.feature.windows, [("window-1", "Editor")])
        self.assertIn("Choose", self.feature.status)
        self.capture.windows.return_value = []
        self.feature._list_windows(False)
        self.assertIn("No windows", self.feature.status)

    def test_new_incoming_stream_rearms_consent_once_and_stopping_updates_status(self):
        self.service.snapshot.return_value = {"state": "offered", "incoming": {"stream": "one"}}
        self.feature.tick()
        self.feature.tick()
        self.runtime.physical_serial.assert_called_once()
        self.service.snapshot.return_value = {"state": "idle", "incoming": None}
        self.feature.tick()
        self.assertIn("stopped", self.feature.status)
        self.assertEqual(self.runtime.physical_serial.call_count, 2)

    def test_close_is_idempotent_and_disables_further_capture_or_permission_work(self):
        self.feature.close()
        self.feature.close()
        self.timer.stop.assert_called_once_with()
        self.service.close.assert_called_once_with()
        self.pool.shutdown.assert_called_once_with(wait=True, cancel_futures=True)
        self.capture.close.assert_called_once_with()
        self.assertFalse(self.feature.safe())
        self.feature.refresh_windows(permission=True)
        self.pool.submit.assert_not_called()

    def test_absent_beam_runtime_cannot_supply_local_approval(self):
        self.controller.beam_endpoint = None
        self.feature.arm_approval()
        self.assertFalse(self.feature.local_action())
