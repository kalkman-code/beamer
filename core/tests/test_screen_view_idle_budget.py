"""An unused screen-view service must park, but requests must wake its worker."""

import threading
import unittest

from core import screen_view_contract
from core.screen_view_service import ScreenViewService
from core.tests import made_up_time
from core.tests.test_screen_view_service import _Decoder, _Session, _Source


class ObservedEvent(threading.Event):
    def __init__(self):
        super().__init__()
        self.waiting = threading.Event()
        self.timeouts = []
        self.before_wait = None

    def wait(self, timeout=None):
        self.timeouts.append(timeout)
        self.waiting.set()
        callback, self.before_wait = self.before_wait, None
        if callback is not None:
            callback()
        return super().wait(timeout)


@made_up_time.each_test
class ScreenViewIdleBudgetTests(unittest.TestCase):
    def make_service(self, *, linked=False, source=None, before_wait=None):
        service = ScreenViewService(source=source, decoder=lambda _profile: _Decoder(),
                                    start_worker=False)
        self.addCleanup(service.close)
        service._wake = ObservedEvent()
        peer = b'p' * 16
        if linked:
            caps = ('video-v1', screen_view_contract.CAPABILITY)
            self.assertTrue(service.attach(peer, _Session(b'l' * 16, peer), '127.0.0.1',
                                           caps, caps, lambda _message: True))
        if before_wait is not None:
            service._wake.before_wait = lambda: before_wait(service, peer)
        service._worker = threading.Thread(target=service._run, daemon=True)
        service._worker.start()
        return service, peer

    def test_idle_worker_has_no_periodic_wake_with_or_without_a_link(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                service, _peer = self.make_service(linked=linked)
                self.assertTrue(service._wake.waiting.wait(.3), 'worker did not park on its activity event')
                self.assertEqual(service._wake.timeouts, [None], 'idle budget is zero timed wakeups')
                service.close()
                self.assertFalse(service._worker.is_alive(), 'close must wake a parked worker')

    def test_outgoing_request_wakes_worker_and_keeps_its_expiry(self):
        service, peer = self.make_service(linked=True)
        self.assertTrue(service._wake.waiting.wait(.3))
        service._wake.waiting.clear()
        self.assertIsNotNone(service.request(peer))
        self.assertTrue(service._wake.waiting.wait(.3), 'request did not wake parked worker')
        self.assertIn(.05, service._wake.timeouts, 'pending approval must retain bounded expiry checks')

    def test_incoming_request_wakes_worker_and_keeps_its_expiry(self):
        service, peer = self.make_service(linked=True, source=_Source())
        self.assertTrue(service._wake.waiting.wait(.3))
        service._wake.waiting.clear()
        from core.screen_view_service import request_message
        self.assertTrue(service.handle(peer, request_message('1' * 32, 'expanded')))
        self.assertTrue(service._wake.waiting.wait(.3), 'incoming approval did not wake parked worker')
        self.assertIn(.05, service._wake.timeouts)

    def test_request_between_idle_snapshot_and_wait_is_not_lost_and_expires(self):
        expired = threading.Event()
        requests = []

        def request_at_wait(service, peer):
            now = [100.0]
            service.clock = lambda: now[0]
            service.on_state = lambda _ident, status, reason, **_extra: (
                expired.set() if status == 'stopped' and reason == 'request-timeout' else None)
            requests.append(service.request(peer))
            now[0] += screen_view_contract.REQUEST_TIMEOUT_SECONDS + 1

        service, _peer = self.make_service(linked=True, before_wait=request_at_wait)
        self.assertTrue(expired.wait(.3), 'request wake was lost between idle snapshot and wait')
        self.assertIsNotNone(requests[0])
        self.assertIsNone(service._wake.timeouts[0])

    def test_decoder_cleanup_wakes_a_parked_worker(self):
        service, peer = self.make_service(linked=True)
        self.assertTrue(service._wake.waiting.wait(.3))
        closed = threading.Event()
        decoder = _Decoder()
        decoder.close = closed.set
        with service.lock:
            item = service.peers[peer.hex()]
            item.decoder = decoder
            service._close_decoder(item)
        self.assertTrue(closed.wait(.3), 'decoder cleanup did not wake the idle worker')


if __name__ == '__main__':
    unittest.main()
