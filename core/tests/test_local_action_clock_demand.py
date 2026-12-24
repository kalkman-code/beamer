"""Clock demand follows real input and unfinished local actions, without native input."""

import threading
import unittest

from core import local_actions
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from core.tests.test_local_actions import Backend, config
from core.tests import waiting


class ClockDemandTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.backend = Backend()
        self.backend.point = (50, 50)
        self.runtime = self.make(config())

    def make(self, settings, **kwargs):
        return local_actions.Runtime(self.backend, settings, clock=lambda: self.now, **kwargs)

    def test_noted_activity_warms_once_and_is_ignored_when_disabled(self):
        woken = []
        self.runtime.on_activity = lambda: woken.append(True)
        self.runtime.note_activity()
        self.runtime.note_activity()
        self.assertTrue(self.runtime.needs_clock())
        self.assertEqual(woken, [True])
        self.now = 2.0
        self.assertFalse(self.runtime.needs_clock())
        disabled = self.make({"accept_remote": False, "actions": []}, on_activity=lambda: woken.append(False))
        disabled.note_activity()
        self.assertFalse(disabled.needs_clock())
        self.assertEqual(woken, [True])

    def test_enabled_idle_runtime_and_timer_ticks_do_not_need_a_clock(self):
        self.assertTrue(self.runtime.enabled)
        self.assertFalse(self.runtime.needs_clock())
        self.runtime.tick()
        self.assertFalse(self.runtime.needs_clock())

    def test_motion_keeps_clock_warm_for_two_seconds_after_last_real_move(self):
        self.runtime.motion(1, 0)
        self.assertTrue(self.runtime.needs_clock())
        self.now = 1.5
        self.runtime.motion(0, 1)
        self.now = 3.49
        self.runtime.tick()
        self.assertTrue(self.runtime.needs_clock())
        self.now = 3.5
        self.assertFalse(self.runtime.needs_clock())

    def test_explicit_pointer_is_activity_but_zero_delta_refresh_is_not(self):
        self.runtime.motion(0, 0, pointer=(50, 50))
        self.assertTrue(self.runtime.needs_clock())
        self.now = 2.0
        self.runtime.motion(0, 0, refresh=True)
        self.assertFalse(self.runtime.needs_clock())

    def test_dwell_survives_the_warm_window_and_still_uses_half_a_second(self):
        self.runtime = self.make(dict(actions=[dict(
            id="escape", display="screen", shape="rectangle", rect=[0, 0, 1, 1],
            action="escape", target="previous", enabled=True)]))
        self.backend.flags["fullscreen"] = "confirmed"
        self.runtime.motion(1, 0)
        self.now = 2.1
        self.assertTrue(self.runtime.needs_clock())
        self.runtime.tick()
        self.assertEqual(len(self.backend.switches), 1)

    def test_pending_switch_is_serviced_past_the_warm_window(self):
        self.runtime = self.make(dict(accept_remote=True))
        self.backend.status = "queued"
        self.assertTrue(self.runtime.command("next"))
        self.now = 1.5
        self.runtime.tick()
        self.now = 2.1
        self.assertTrue(self.runtime.needs_clock())
        self.now = 3.5
        self.runtime.tick()
        self.assertEqual(self.runtime.last_decision.kind, "failed_unknown")
        self.assertFalse(self.runtime.needs_clock())

    def test_arrival_guard_alone_lets_the_clock_stop(self):
        self.backend.point = (0, 50)
        self.runtime.motion(-20, 0)
        self.now = 2.1
        self.runtime.tick()
        self.assertIsNotNone(self.runtime.engine._guard)
        self.now = 4.2
        self.assertFalse(self.runtime.needs_clock())
        self.runtime.motion(-1, 0)
        self.assertIsNotNone(self.runtime.engine._guard)

    def hotkey_runtime(self):
        return self.make(dict(actions=[dict(id="key", display="screen", shape="hotkey", action="next",
                                           hotkey="ctrl+shift+right", enabled=True)]))

    def test_queued_hotkey_keeps_clock_until_expired(self):
        self.runtime = self.hotkey_runtime()
        self.backend.hotkey_released = lambda chord: False
        self.assertTrue(self.runtime.queue_hotkey("ctrl+shift+right"))
        self.now = 2.1
        self.assertTrue(self.runtime.needs_clock())
        self.runtime.tick()
        self.assertEqual(self.backend.switches, [])
        self.assertFalse(self.runtime.needs_clock())

    def test_queued_hotkey_polls_release_and_is_serviced_once(self):
        self.runtime = self.hotkey_runtime()
        self.backend.status = "observed"
        self.backend.hotkey_released = lambda chord: self.now >= 1
        self.assertTrue(self.runtime.queue_hotkey("ctrl+shift+right"))
        self.runtime.tick()
        self.assertEqual(self.backend.switches, [])
        self.now = 1
        self.runtime.tick()
        self.assertEqual(len(self.backend.switches), 1)
        self.now = 2.1
        self.assertFalse(self.runtime.needs_clock())

    def test_activity_callback_fires_only_on_cold_to_warm_transition_outside_lock(self):
        notifications = []

        def activity():
            completed = threading.Event()
            worker = threading.Thread(target=lambda: (self.runtime.needs_clock(), completed.set()))
            worker.start()
            unlocked = completed.wait(waiting.HANG_SECONDS)
            notifications.append(unlocked)
            waiting.ended(worker)

        self.runtime.on_activity = activity
        self.runtime.motion(1, 0)
        self.runtime.motion(1, 0)
        self.runtime.tick()
        self.assertEqual(notifications, [True])
        self.now = 2
        self.runtime.motion(0, 1)
        self.assertEqual(notifications, [True, True])

    def test_successful_commands_and_hotkeys_notify_once_and_rejections_do_not(self):
        for mode in ("command", "hotkey"):
            with self.subTest(mode=mode):
                self.now = 0
                self.runtime = self.make(dict(accept_remote=True)) if mode == "command" else self.hotkey_runtime()
                notifications = []
                self.runtime.on_activity = lambda: notifications.append(self.runtime.needs_clock())
                queue = ((lambda: self.runtime.command("next")) if mode == "command"
                         else (lambda: self.runtime.queue_hotkey("ctrl+shift+right")))
                self.assertTrue(queue())
                self.assertFalse(queue())
                self.assertEqual(notifications, [True])
                self.now = 2.1
                self.runtime.tick()
                self.assertFalse(self.runtime.needs_clock())
                self.assertTrue(queue())
                self.assertEqual(notifications, [True, True])

    def test_disabled_runtime_never_needs_clock_or_notifies(self):
        notifications = []
        self.runtime = self.make({}, on_activity=lambda: notifications.append(True))
        self.runtime.motion(1, 0, pointer=(0, 0))
        self.assertFalse(self.runtime.command("next"))
        self.assertFalse(self.runtime.queue_hotkey("ctrl+shift+right"))
        self.runtime.tick()
        self.assertFalse(self.runtime.needs_clock())
        self.assertEqual(notifications, [])
        self.assertEqual(self.backend.feedbacks, [])


if __name__ == "__main__":
    unittest.main()
