"""Qt demand timer and queued hook-thread wake-up using synthetic local input."""

import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread
from PySide6.QtWidgets import QApplication

import kvm_bridge_win as app
from core import local_actions
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from core.tests.test_local_actions import Backend, config
from core.tests import waiting


class TimerHarness(QObject):
    _create_local_action_timer = app.WindowsApplication._create_local_action_timer
    _sync_local_action_timer = app.WindowsApplication._sync_local_action_timer
    _tick_local_actions = app.WindowsApplication._tick_local_actions
    _connect_headless_callback = app.WindowsApplication._connect_headless_callback
    _run_headless_callback = app.WindowsApplication._run_headless_callback


class LocalActionTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patch = mock.patch.object(app.platform_parts, "WAYLAND", False)
        patch.start()
        self.addCleanup(patch.stop)
        self.now = 0.0
        self.backend = Backend()
        self.backend.point = (50, 50)
        self.backend.poll = mock.Mock()
        self.runtime = local_actions.Runtime(self.backend, config(), clock=lambda: self.now)
        self.window = TimerHarness()
        self.window._config = object()
        self.window._closing = False
        self.window.local_actions = self.runtime
        self.window.local_action_backend = self.backend
        self.window.bridge = app.StatusBridge(self.window)
        self.window._connect_headless_callback()
        self.window._create_local_action_timer()
        self.window._sync_local_action_timer()

    def tearDown(self):
        self.window.local_action_timer.stop()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_enabled_idle_timer_is_off_then_motion_wakes_and_cools_it(self):
        self.assertFalse(self.window.local_action_timer.isActive())
        self.assertEqual(self.window.local_action_timer.interval(), 33)
        self.runtime.motion(1, 0)
        self.app.processEvents()
        self.assertTrue(self.window.local_action_timer.isActive())
        self.now = 2
        self.window._tick_local_actions()
        self.assertFalse(self.window.local_action_timer.isActive())
        self.runtime.motion(0, 1)
        self.app.processEvents()
        self.assertTrue(self.window.local_action_timer.isActive())

    def test_hook_thread_activity_waits_for_gui_event_loop_before_starting_timer(self):
        worker = threading.Thread(target=lambda: self.runtime.motion(1, 0))
        worker.start()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertTrue(self.runtime.needs_clock())
        self.assertFalse(self.window.local_action_timer.isActive())
        self.app.processEvents()
        self.assertTrue(self.window.local_action_timer.isActive())
        self.assertEqual(self.window.local_action_timer.thread(), QThread.currentThread())

    def test_wayland_and_missing_config_keep_a_warm_timer_off(self):
        self.runtime.motion(1, 0)
        with mock.patch.object(app.platform_parts, "WAYLAND", True):
            self.app.processEvents()
            self.window._sync_local_action_timer()
            self.assertFalse(self.window.local_action_timer.isActive())
        self.window._config = None
        self.window._sync_local_action_timer()
        self.assertFalse(self.window.local_action_timer.isActive())

    def test_tick_failure_still_rechecks_clock_demand(self):
        self.runtime.motion(1, 0)
        self.app.processEvents()
        self.now = 2
        self.backend.poll.side_effect = RuntimeError("synthetic observation failure")
        with self.assertLogs(app.LOGGER, level="ERROR"):
            self.window._tick_local_actions()
        self.assertFalse(self.window.local_action_timer.isActive())


if __name__ == "__main__":
    unittest.main()
