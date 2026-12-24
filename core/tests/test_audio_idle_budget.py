"""Keep dormant audio maintenance bounded without delaying queued control work."""
import threading
import time
import unittest
from unittest.mock import patch

from core.audio_service import AudioService
from core.tests import made_up_time
from core.tests.test_audio_service import Adapter
from core.tests.test_audio_security import pair, A, B
from core import protocol


@made_up_time.each_test
class AudioIdleBudgetTests(unittest.TestCase):
    def make_service(self):
        with patch('core.audio_service.library_path', return_value='synthetic-codec'):
            service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        return service

    def test_unattached_control_worker_does_not_tick_twenty_times_a_second(self):
        service = self.make_service()
        calls = []
        original = service.product.configure
        def configure(*args, **kwargs):
            calls.append(time.monotonic())
            return original(*args, **kwargs)
        service.product.configure = configure
        time.sleep(.8)
        self.assertLessEqual(len(calls), 3, 'No admitted audio link needs the 50 ms media deadline')

    def test_queued_settings_wake_an_idle_worker_immediately(self):
        service = self.make_service()
        delivered = threading.Event()
        original = service._start
        def start():
            delivered.set()
            return original()
        service._start = start
        service.configure(None)
        self.assertTrue(delivered.wait(.2), 'Settings changes must wake the queue, not wait for a tick')

    def test_admitted_but_idle_link_has_the_same_dormant_work_budget(self):
        service = self.make_service()
        session, _ = pair()
        session.bind_media_peer(A, B)
        self.assertTrue(service.attach('idle', session, protocol.id_text(B), '127.0.0.1',
                                       ['audio_follow_v1'], lambda _message: True))
        calls = []
        original = service.product.configure
        def configure(*args, **kwargs):
            calls.append(time.monotonic())
            return original(*args, **kwargs)
        service.product.configure = configure
        time.sleep(.8)
        self.assertLessEqual(len(calls), 3, 'An idle paired session has no active media deadline')

    def test_close_wakes_the_dormant_queue_without_waiting_for_a_snapshot(self):
        service = self.make_service()
        waiting = threading.Event()
        original = service.events.get
        def get(*args, **kwargs):
            waiting.set()
            return original(*args, **kwargs)
        with patch.object(service.events, 'get', side_effect=get):
            service.events.put(('tick',))
            self.assertTrue(waiting.wait(1))
            started = time.monotonic()
            service.close()
        self.assertLess(time.monotonic() - started, .2)
        self.assertFalse(service.thread.is_alive())

    def test_pending_offer_retains_the_media_deadline(self):
        from types import SimpleNamespace
        with patch('core.audio_service.library_path', return_value='synthetic-codec'), \
                patch.object(threading.Thread, 'start'):
            service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.thread = None
        session, _ = pair()
        session.bind_media_peer(A, B)
        self.assertTrue(service.attach('pending', session, protocol.id_text(B), '127.0.0.1',
                                       ['audio_follow_v1'], lambda _message: True))
        service.links['pending'].pending['offer'] = (SimpleNamespace(close=lambda: None), {}, time.monotonic())
        waits = []
        def get(timeout):
            waits.append(timeout)
            service.stop.set()
            return ('tick',)
        with patch.object(service.events, 'get', side_effect=get):
            service._run()
        self.assertEqual(waits, [.05])

    def test_early_control_event_does_not_postpone_the_device_deadline(self):
        with patch('core.audio_service.library_path', return_value='synthetic-codec'), \
                patch.object(threading.Thread, 'start'):
            service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.thread = None
        service._outputs_viewed_at = float('-inf')
        service._last_snapshot = time.monotonic() - .5
        waits = []
        def get(timeout):
            waits.append(timeout)
            service.stop.set()
            return ('tick',)
        with patch.object(service.events, 'get', side_effect=get):
            service._run()
        self.assertEqual(len(waits), 1)
        self.assertGreater(waits[0], 1.4)
        self.assertLessEqual(waits[0], 1.5)


if __name__ == '__main__':
    unittest.main()
