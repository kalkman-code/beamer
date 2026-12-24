"""Demand-driven tray clock with synthetic input and no native display link."""

import sys
import threading
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import kvm_bridge_app as app
from core import local_actions
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from core.tests.test_local_actions import Backend, config
from core.tests import waiting


class RecordingClock:
    def __init__(self, widget, callback, *, max_rate):
        self.callback = callback
        self.max_rate = max_rate
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


class LocalActionClockTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.backend = Backend()
        self.backend.point = (50, 50)
        self.backend.observed_at = 0
        self.backend.refresh = mock.Mock()
        self.runtime = local_actions.Runtime(self.backend, config(), clock=lambda: self.now)
        self.controller = SimpleNamespace(
            local_actions=self.runtime, local_actions_backend=self.backend,
            _display_peer_confirmed=False, _display_peer_observed_at=0,
            clock=lambda: self.now, refresh_display_peers=mock.Mock())
        self.tray = SimpleNamespace(controller=self.controller, logger=mock.Mock())
        for name in ("_sync_local_action_clock", "_local_action_tick"):
            setattr(self.tray, name, MethodType(getattr(app.TrayApp, name), self.tray))
        self.callbacks = []
        patches = (
            mock.patch.object(app, "FrameClock", RecordingClock),
            mock.patch.object(app.AppHelper, "callAfter", side_effect=self.callbacks.append),
            mock.patch.object(app.time, "monotonic", side_effect=lambda: self.now),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        app.TrayApp._create_local_action_clock(self.tray)

    def drain_callbacks(self):
        while self.callbacks:
            self.callbacks.pop(0)()

    def test_idle_clock_stops_after_warm_window_and_activity_restarts_it(self):
        self.assertFalse(self.tray.local_action_clock.running)
        self.assertEqual(self.tray.local_action_clock.max_rate, 30)
        worker = threading.Thread(target=lambda: self.runtime.motion(1, 0))
        worker.start()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.tray.local_action_clock.running)
        self.assertEqual(len(self.callbacks), 1)
        self.drain_callbacks()
        self.assertTrue(self.tray.local_action_clock.running)
        self.now = 2.0
        self.tray.local_action_clock.callback()
        self.assertFalse(self.tray.local_action_clock.running)
        self.runtime.motion(0, 1)
        self.drain_callbacks()
        self.assertTrue(self.tray.local_action_clock.running)

    def test_display_peer_keeps_clock_on_and_observation_at_ten_hertz(self):
        self.controller._display_peer_confirmed = True
        self.tray._sync_local_action_clock()
        self.assertTrue(self.tray.local_action_clock.running)
        self.now = .09
        self.tray.local_action_clock.callback()
        self.controller.refresh_display_peers.assert_not_called()
        self.now = .1
        self.tray.local_action_clock.callback()
        self.controller.refresh_display_peers.assert_called_once_with(observe=True)
        self.now = 3
        self.tray.local_action_clock.callback()
        self.assertTrue(self.tray.local_action_clock.running)
        self.controller._display_peer_confirmed = False
        self.tray._sync_local_action_clock()
        self.assertFalse(self.tray.local_action_clock.running)

    def test_confirming_a_display_peer_wakes_a_stopped_clock(self):
        self.assertFalse(self.tray.local_action_clock.running)
        self.controller._display_peer_confirmed = True
        self.controller.on_display_peer_changed()
        self.assertEqual(len(self.callbacks), 1)
        self.drain_callbacks()
        self.assertTrue(self.tray.local_action_clock.running)

    def test_tick_failure_still_rechecks_clock_demand(self):
        self.runtime.motion(1, 0)
        self.drain_callbacks()
        self.now = 2
        self.backend.refresh.side_effect = RuntimeError("synthetic observation failure")
        self.tray.local_action_clock.callback()
        self.assertFalse(self.tray.local_action_clock.running)


if __name__ == "__main__":
    unittest.main()
