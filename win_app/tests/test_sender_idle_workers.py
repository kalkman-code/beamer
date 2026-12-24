"""Sender worker scheduling with fake links and desktop; no native capture or sockets."""

import ast
from pathlib import Path
import queue
import threading
import time
import unittest
import sys
from types import SimpleNamespace
from unittest import mock

from core import owner, protocol
from core.tests import made_up_time, waiting
from links_rig import B, Rig
import sender


made_up_time.also.add(sender)


def observed_event():
    event = threading.Event()
    event.waiting = threading.Event()
    event.timeouts = []
    event.before_wait = None
    original_wait = event.wait

    def wait(timeout=None):
        event.timeouts.append(timeout)
        event.waiting.set()
        callback, event.before_wait = event.before_wait, None
        if callback is not None:
            callback()
        return original_wait(timeout)

    event.wait = wait
    return event


def observed_queue():
    outbound = queue.Queue(maxsize=sender.SEND_QUEUE_SIZE)
    outbound.waiting = threading.Event()
    outbound.timeouts = []
    original_wait = outbound.not_empty.wait

    def wait(timeout=None):
        outbound.timeouts.append(timeout)
        outbound.waiting.set()
        return original_wait(timeout)

    outbound.not_empty.wait = wait
    return outbound


def since(start):
    return round(time.monotonic() - start, 6)


@made_up_time.each_test
class SenderIdleWorkerTests(unittest.TestCase):
    def make_sender(self, *, linked=False):
        rig = Rig() if linked else Rig(entries=[], zones=[], up=())
        subject = rig.sender
        subject._outbound = observed_queue()
        subject._stop_event = observed_event()
        subject._tick_event = observed_event()
        subject._followed_at = subject._clock()
        self.addCleanup(subject.stop)
        return rig, subject

    def worker(self, subject, target):
        thread = threading.Thread(target=target, daemon=True)
        subject._threads.append(thread)
        thread.start()
        return thread

    def tick_waiting(self, subject):
        waiting.happened(subject._tick_event.waiting)

    def test_empty_outbound_queue_blocks_without_periodic_timeout(self):
        _rig, subject = self.make_sender()
        self.worker(subject, subject._outbound_worker)
        self.assertTrue(waiting.happened(subject._outbound.waiting))
        self.assertEqual(subject._outbound.timeouts, [None])

    def test_stop_wakes_empty_outbound_and_tick_workers(self):
        _rig, subject = self.make_sender()
        outbound = self.worker(subject, subject._outbound_worker)
        tick = self.worker(subject, subject._tick_worker)
        self.assertTrue(waiting.happened(subject._outbound.waiting))
        self.tick_waiting(subject)
        started = time.monotonic()
        subject.stop()
        self.assertEqual(since(started), 0)
        self.assertFalse(outbound.is_alive())
        self.assertFalse(tick.is_alive())
        self.assertEqual(subject._outbound.unfinished_tasks, 0)

    def test_queue_wakes_outbound_and_preserves_input_order_and_task_count(self):
        rig, subject = self.make_sender(linked=True)
        delivered = threading.Event()
        original = subject._deliver

        def deliver(action):
            original(action)
            if action.message.get("type") == protocol.MSG_KEYUP:
                delivered.set()

        subject._deliver = deliver
        self.worker(subject, subject._outbound_worker)
        self.assertTrue(waiting.happened(subject._outbound.waiting))
        with subject._lock:
            subject._queue([owner.Send(B, protocol.key_msg("keydown", "a")),
                            owner.Send(B, protocol.key_msg("keyup", "a"))])
        self.assertTrue(waiting.happened(delivered))
        subject.stop()
        self.assertEqual([message["type"] for _peer, message in rig.links.input],
                         [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP])
        self.assertEqual(subject._outbound.unfinished_tasks, 0)

    def test_stop_during_delivery_does_not_leave_a_wake_task(self):
        _rig, subject = self.make_sender()
        entered, release = threading.Event(), threading.Event()

        def deliver(_action):
            entered.set()
            release.wait()

        subject._deliver = deliver
        subject._queue([owner.Send(B, protocol.key_msg("keydown", "a"))])
        worker = self.worker(subject, subject._outbound_worker)
        self.assertTrue(waiting.happened(entered))
        stopper = threading.Thread(target=subject.stop)
        stopper.start()
        try:
            self.assertTrue(waiting.happened(subject._stop_event))
        finally:
            release.set()
            waiting.ended(stopper)
        self.assertFalse(stopper.is_alive())
        self.assertFalse(worker.is_alive())
        self.assertEqual(subject._outbound.unfinished_tasks, 0)

    def test_bad_outbound_action_does_not_stop_following_input(self):
        _rig, subject = self.make_sender()
        recovered, delivered = threading.Event(), threading.Event()

        def deliver(action):
            if action.message["type"] == protocol.MSG_KEYDOWN:
                raise ValueError("synthetic bad input")
            delivered.set()

        subject._deliver = deliver
        subject._lost = recovered.set
        subject._queue([owner.Send(B, protocol.key_msg("keydown", "a")),
                        owner.Send(B, protocol.key_msg("keyup", "a"))])
        with self.assertLogs(sender.LOGGER, level="ERROR"):
            self.worker(subject, subject._outbound_worker)
            self.assertTrue(waiting.happened(delivered))
        self.assertTrue(recovered.is_set())
        subject.stop()
        self.assertEqual(subject._outbound.unfinished_tasks, 0)

    def test_idle_ticks_keep_discovery_at_one_second_without_display_churn(self):
        _rig, subject = self.make_sender()
        refreshed, followed = [], []
        subject._refresh_display_peers = lambda: refreshed.append(time.monotonic())
        subject.links.follow = lambda machines: followed.append(machines)
        subject.machines = lambda: ["synthetic beacon"]
        started = time.monotonic()
        self.worker(subject, subject._tick_worker)
        time.sleep(1.12)
        subject.stop()
        self.assertEqual(followed, [["synthetic beacon"]])
        self.assertEqual([round(at - started, 6) for at in refreshed], [1.0])

    def test_empty_queue_wake_honours_owner_expiry_before_idle_interval(self):
        _rig, subject = self.make_sender(linked=True)
        expired = threading.Event()
        original_tick = subject.tick

        def tick():
            original_tick()
            if B not in subject._owner._left_out:
                expired.set()

        subject.tick = tick
        self.worker(subject, subject._tick_worker)
        self.tick_waiting(subject)
        started = time.monotonic()
        with subject._lock:
            subject._owner._left_out[B] = subject._clock() + .035
            subject._queue([])
        self.assertTrue(waiting.happened(expired))
        self.assertEqual(since(started), .035, "owner deadline slept until a periodic tick")

    def test_crossing_hold_deadline_is_scheduled_when_input_stays_local(self):
        _rig, subject = self.make_sender(linked=True)
        subject._owner._crossing_wait = (B, {}, subject._clock() + .035)
        expired = threading.Event()
        original_tick = subject.tick

        def tick():
            original_tick()
            if subject._owner._crossing_wait is None:
                expired.set()

        subject.tick = tick
        started = time.monotonic()
        self.worker(subject, subject._tick_worker)
        self.assertTrue(waiting.happened(expired))
        self.assertEqual(since(started), .035, "crossing confirmation deadline was delayed")

    def test_queue_wake_between_schedule_and_wait_is_not_lost(self):
        _rig, subject = self.make_sender(linked=True)
        expired = threading.Event()
        original_tick = subject.tick

        def tick():
            original_tick()
            if B not in subject._owner._left_out:
                expired.set()

        def change():
            with subject._lock:
                subject._owner._left_out[B] = subject._clock() + .035
                subject._queue([])

        subject.tick = tick
        subject._tick_event.before_wait = change
        started = time.monotonic()
        self.worker(subject, subject._tick_worker)
        self.assertTrue(waiting.happened(expired))
        self.assertEqual(since(started), .035, "wake in the schedule/wait gap was lost")
        self.assertIsNone(subject._tick_event.before_wait)

    def test_frequent_input_wakes_do_not_postpone_clipboard_polling(self):
        _rig, subject = self.make_sender(linked=True)
        subject.set_redirecting(True)
        # The test owns delivery, so discard this fixture's initial focus/clipboard actions.
        subject._outbound = observed_queue()
        subject._owner._wait = None
        polls = []
        started = time.monotonic()
        subject._note_clipboard = lambda: polls.append(since(started)) or False
        self.worker(subject, subject._tick_worker)
        while since(started) < .34:
            with subject._lock:
                subject._queue([])
            time.sleep(.008)
        self.assertEqual(polls, [.1, .2, .3])

    def test_notifications_at_an_expired_deadline_do_not_starve_owner_tick(self):
        _rig, subject = self.make_sender(linked=True)
        subject._owner._left_out[B] = subject._clock() - 1
        notifications = []
        original_wait = subject._tick_event.wait
        original_tick = subject.tick

        def notify_on_wait(timeout=None):
            notifications.append(timeout)
            subject._tick_event.set()
            if len(notifications) >= 5:
                subject._stop_event.set()
            return original_wait(timeout)

        def tick():
            original_tick()
            subject._stop_event.set()

        subject._tick_event.wait = notify_on_wait
        subject.tick = tick
        worker = self.worker(subject, subject._tick_worker)
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertNotIn(B, subject._owner._left_out)
        self.assertEqual(len(notifications), 1)

    def test_headless_install_wakes_idle_worker_and_keeps_active_cadence(self):
        _rig, subject = self.make_sender()
        ticks = []
        started = time.monotonic()
        runtime = SimpleNamespace(begin=lambda: None, tick=lambda: ticks.append(since(started)),
                                  emergency=lambda _reason: None)
        self.worker(subject, subject._tick_worker)
        self.tick_waiting(subject)
        with mock.patch.object(sender.feature_flags, "HEADLESS_ENABLED", True):
            self.assertTrue(subject.install_headless_viewer(runtime))
        time.sleep(.25)
        self.assertEqual(ticks, [.1, .2])

    def test_active_cadence_is_a_fixed_rate_when_every_wake_is_late(self):
        _rig, subject = self.make_sender()
        subject.headless_service = object()
        now = [100.0]
        subject._clock = lambda: now[0]
        ticks = []

        def late_wait(timeout=None):
            # The wake arrives 30 ms after its deadline, as a loaded host delivers it.
            now[0] += (timeout or 0.0) + .03
            return False

        def tick():
            ticks.append(round(now[0] - 100.0, 3))
            if len(ticks) == 6:
                subject._stop_event.set()

        subject._tick_event.wait = late_wait
        subject.tick = tick
        worker = self.worker(subject, subject._tick_worker)
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        # Six ticks fall within 0.63 s: 0.1 s apart, never 0.13 s.
        self.assertLessEqual(ticks[-1], .63)

    def test_coordinated_headless_service_keeps_cadence_without_ticking_viewer(self):
        _rig, subject = self.make_sender()
        subject.headless_service = object()
        runtime = mock.Mock()
        subject._headless_runtime = runtime
        refreshed = []
        started = time.monotonic()
        subject._refresh_display_peers = lambda: refreshed.append(since(started))
        self.worker(subject, subject._tick_worker)
        time.sleep(.25)
        self.assertEqual(refreshed, [.1, .2])
        runtime.tick.assert_not_called()

    def test_configuring_headless_service_wakes_an_already_running_sender(self):
        # Execute the app's real method without importing Qt or creating an application.
        path = Path(sender.__file__).with_name("kvm_bridge_win.py")
        tree = ast.parse(path.read_text())
        app = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "WindowsApplication")
        method = next(node for node in app.body
                      if isinstance(node, ast.FunctionDef) and node.name == "_configure_headless_session")
        # The method reads platform_parts.WAYLAND on Linux, so the namespace needs the app's module too.
        import platform_parts
        namespace = dict(feature_flags=sender.feature_flags, sys=sys, platform_parts=platform_parts,
                         _X11_THREADS_READY=True, LOGGER=sender.LOGGER)
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
        _rig, subject = self.make_sender()
        subject._tick_event.clear()
        window = SimpleNamespace(
            sender=subject, server=SimpleNamespace(), _identity=lambda: {"caps": []},
            create_headless_viewer_runtime=mock.Mock(), install_headless_viewer=mock.Mock(),
            _headless_route=mock.Mock(), bridge=SimpleNamespace(headless_callback=mock.Mock()),
            headless_timer=mock.Mock(),
        )
        config = SimpleNamespace(headless_viewer_enabled=True,
                                 headless_session={"peer_id": "synthetic", "mode": {}})
        with mock.patch.object(sender.feature_flags, "HEADLESS_ENABLED", True), \
                mock.patch("core.headless_runtime.SessionCoordinator") as coordinator:
            self.assertTrue(namespace["_configure_headless_session"](window, config))
        self.assertIs(subject.headless_service, coordinator.return_value)
        self.assertTrue(subject._tick_event.is_set())
        window.headless_timer.start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
