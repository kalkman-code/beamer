"""The controller's worker threads rest while nothing is timed and wake when something starts.

Run one module only: cd mac_app && PYTHONPATH=tests:.. python -m unittest tests.test_idle_workers
"""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bridge
from core.tests import made_up_time
from test_bridge import make_controller

made_up_time.also.add(bridge)


def wait_until(condition, seconds=1.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.005)
    return condition()


@made_up_time.each_test
class OutboundWorkerRestTests(unittest.TestCase):
    def setUp(self):
        self.controller = make_controller(time.monotonic, cleanup=self.addCleanup)
        self.ticks = []
        original = self.controller._owner_tick
        self.controller._owner_tick = lambda: (self.ticks.append(time.monotonic()), original())[1]
        self.processed = []
        self.controller._process_outbound = self.processed.append
        self.thread = threading.Thread(target=self.controller._outbound_worker, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.controller.outbound.put_nowait, bridge._OUTBOUND_WAKE)
        self.addCleanup(self.controller.stop_event.set)

    def test_idle_worker_rests_instead_of_ticking_twenty_times_a_second(self):
        time.sleep(0.1)
        before = len(self.ticks)
        time.sleep(0.5)
        self.assertLessEqual(len(self.ticks) - before, 1)
        self.assertEqual(self.processed, [])

    def test_a_new_owner_deadline_wakes_it_and_ticks_resume(self):
        time.sleep(0.1)
        due = time.monotonic() + 0.3
        with mock.patch.object(self.controller.owner, "deadline", return_value=due):
            before = len(self.ticks)
            self.controller._execute([])
            self.assertTrue(wait_until(lambda: len(self.ticks) > before, 0.2))
            time.sleep(0.25)
            self.assertGreaterEqual(len(self.ticks) - before, 3)
        self.assertEqual(self.processed, [])

    def test_sending_input_elsewhere_wakes_the_tap_watchdog(self):
        time.sleep(0.1)
        before = len(self.ticks)
        self.controller.redirecting = True
        self.addCleanup(setattr, self.controller, "redirecting", False)
        time.sleep(0.25)
        self.assertGreaterEqual(len(self.ticks) - before, 3)

    def test_queued_input_is_still_processed_while_resting(self):
        time.sleep(0.1)
        message = {"type": "move", "data": {}}
        self.controller.outbound.put_nowait(message)
        self.assertTrue(wait_until(lambda: self.processed == [message], 0.2))
        self.assertNotIn(bridge._OUTBOUND_WAKE, self.processed)


@made_up_time.each_test
class BeamResultsWorkerRestTests(unittest.TestCase):
    def setUp(self):
        self.controller = make_controller(time.monotonic, cleanup=self.addCleanup)
        self.waits = []
        results = self.controller._beam_results
        original_get = results.get

        def get(block=True, timeout=None):
            if block:
                self.waits.append(timeout)
            return original_get(block, timeout)
        results.get = get
        self.thread = threading.Thread(target=self.controller._beam_results_worker, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.controller._beam_results.put_nowait, ('wake',))
        self.addCleanup(self.controller.stop_event.set)

    def test_idle_worker_has_no_timed_wakeups(self):
        self.assertTrue(wait_until(lambda: self.waits, 0.2))
        time.sleep(0.3)
        self.assertEqual(self.waits, [None])

    def test_a_capture_deadline_wakes_it_before_the_rest_ends(self):
        self.assertTrue(wait_until(lambda: self.waits, 0.2))
        time.sleep(0.05)
        gate = self.controller.beam_capture.gate
        expired = []
        with mock.patch.object(type(gate), "deadline", new_callable=mock.PropertyMock,
                               return_value=time.monotonic() + 0.05) as deadline, \
                mock.patch.object(self.controller.beam_capture, "expire",
                                  side_effect=lambda now: (expired.append(now),
                                                           setattr(deadline, "return_value", None))), \
                mock.patch.object(self.controller, "_report_beam_capture_result"):
            self.controller._wake_beam_results()
            self.assertTrue(wait_until(lambda: expired, 0.3))


if __name__ == "__main__":
    unittest.main()
