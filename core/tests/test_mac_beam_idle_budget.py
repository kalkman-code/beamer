"""Hold the Mac Beam queue's idle wake budget without importing native frameworks."""
import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core.tests.app_methods import load_methods


class Waiting(BaseException):
    pass


class MacBeamIdleBudgetTests(unittest.TestCase):
    def test_outbound_idle_wait_is_untimed_but_live_deadlines_keep_fifty_ms_checks(self):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['_outbound_timeout'],
                           dict(OUTBOUND_TICK_SECONDS=.05))
        controller = cls()
        controller.redirecting = False
        controller.headless_service = controller._headless_runtime = None
        controller.owner = SimpleNamespace(deadline=lambda: None)
        self.assertIsNone(controller._outbound_timeout())
        for attribute in ('redirecting', 'headless_service', '_headless_runtime', 'owner'):
            with self.subTest(active=attribute):
                controller.redirecting = False
                controller.headless_service = controller._headless_runtime = None
                controller.owner = SimpleNamespace(deadline=lambda: None)
                setattr(controller, attribute, SimpleNamespace(deadline=lambda: 20) if attribute == 'owner' else True)
                self.assertEqual(controller._outbound_timeout(), .05)

    def worker(self, *, deadline=None, captured=None):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['_beam_results_worker'],
                           dict(queue=queue))
        controller = cls()
        controller.stop_event = threading.Event()
        controller.clock = lambda: 10
        controller.beam_capture = SimpleNamespace(context=captured,
            gate=SimpleNamespace(deadline=deadline, rearm_deadline=None))
        controller._beam_context = lambda _point: captured
        waits = []

        class Results(queue.Queue):
            def get(self, block=True, timeout=None):
                if not block:
                    raise queue.Empty
                waits.append(timeout)
                raise Waiting

        controller._beam_results = Results()
        with self.assertRaises(Waiting):
            controller._beam_results_worker()
        return waits

    def test_no_capture_or_deadline_has_zero_timed_wakeups(self):
        self.assertEqual(self.worker(), [None])

    def test_capture_and_deadline_keep_the_existing_safety_cadence(self):
        self.assertEqual(self.worker(deadline=10.05), [10.05 - 10])
        self.assertEqual(self.worker(captured=SimpleNamespace(anchor=(0, 0))), [.1])

    def test_shutdown_enqueues_wake_even_before_the_worker_marks_itself_resting(self):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['stop', '_clear_stopped_retry'],
                           dict(time=time, threading=threading, queue=queue,
                                _OUTBOUND_WAKE={'type': '_outbound_wake'}))
        controller = cls()
        for name in ('video_service', 'screen_stream_service', 'headless_service',
                     '_headless_session_state', 'beam_endpoint', 'audio_service', 'tap_run_loop'):
            setattr(controller, name, None)
        for name in ('_headless_emergency', 'cancel_beam_capture', '_return_local'):
            setattr(controller, name, Mock())
        controller._clip_wait = controller._pasteboard_busy = False
        controller._beam_results_resting = False
        controller.local_actions = controller.idle_pointer = SimpleNamespace(cancel=lambda: None)
        controller.file_transfers = SimpleNamespace(close=lambda: None)
        controller.links = {}
        controller._links_lock = threading.Lock()
        retry = Mock()
        controller._stopped_retry = {'peer': {'timer': retry}}
        controller.stop_event = threading.Event()
        controller._beam_results = queue.Queue()
        controller.outbound = queue.Queue()
        controller.threads = []
        controller.stop()
        self.assertTrue(controller.stop_event.is_set())
        retry.cancel.assert_called_once_with()
        self.assertFalse(controller._stopped_retry)
        self.assertEqual(controller._beam_results.get_nowait(), ('wake',))
        self.assertEqual(controller.outbound.get_nowait(), {'type': '_outbound_wake'})


if __name__ == '__main__':
    unittest.main()
