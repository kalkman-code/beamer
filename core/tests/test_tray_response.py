"""Ping-driven tray updates stay bounded without a polling clock."""

from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest import mock

from core import protocol, receiver, tray_response
from core.response_time import ResponseTime
from core.tests.responder_harness import B, HERE, Settings, entry


class TrayResponseTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.calls = []
        self.counter = tray_response.TrayResponseCounter(
            lambda: self.calls.append(self.now), clock=lambda: self.now)

    def test_default_off_does_not_read_clock_or_notify(self):
        clock = mock.Mock(side_effect=AssertionError('disabled counter read its clock'))
        callback = mock.Mock()
        counter = tray_response.TrayResponseCounter(callback, clock=clock)
        self.assertFalse(counter.enabled)
        self.assertFalse(counter.request(B))
        self.assertIsNone(counter.sample(5, True))
        callback.assert_not_called()

    def test_ping_burst_posts_at_most_one_callback_per_second(self):
        self.counter.set_enabled(True)
        for moment in (0, .01, .2, .999, 1, 1.1, 1.999, 2):
            self.now = moment
            self.counter.request(B)
        self.assertEqual(self.calls, [0, 1, 2])

    def test_no_ping_events_mean_no_periodic_callbacks(self):
        self.counter.set_enabled(True)
        self.now = 60
        self.assertEqual(self.calls, [])
        for _ in range(600):
            self.counter.request()
        self.assertEqual(self.calls, [60])

    def test_simultaneous_peer_pings_share_one_callback_budget(self):
        self.counter.set_enabled(True)
        barrier = threading.Barrier(8)

        def request(_):
            barrier.wait(timeout=5)
            return self.counter.request()

        with ThreadPoolExecutor(max_workers=8) as pool:
            accepted = list(pool.map(request, range(8)))
        self.assertEqual(sum(accepted), 1)
        self.assertEqual(self.calls, [0])

    def test_callback_can_disable_counter_without_holding_its_lock(self):
        counter = tray_response.TrayResponseCounter(lambda: counter.set_enabled(False))
        counter.set_enabled(True)
        self.assertTrue(counter.request())
        self.assertFalse(counter.enabled)

    def test_display_has_separate_budget_from_queued_request(self):
        self.counter.set_enabled(True)
        self.assertTrue(self.counter.request())
        self.assertEqual(self.counter.sample(5, True), 5)
        self.now = .5
        self.assertEqual(self.counter.sample(18, True), 5)
        self.now = 1
        self.assertEqual(self.counter.sample(18, True), 18)
        self.assertEqual(self.calls, [0])

    def test_disconnect_clears_immediately_and_reconnect_reads_new_sample(self):
        self.counter.set_enabled(True)
        self.assertEqual(self.counter.sample(5, True), 5)
        self.now = .1
        self.assertIsNone(self.counter.sample(5, False))
        self.assertEqual(self.counter.sample(24, True), 24)

    def test_toggle_resets_budgets_but_same_setting_does_not(self):
        self.counter.set_enabled(True)
        self.counter.request()
        self.counter.sample(5, True)
        self.now = .1
        self.counter.set_enabled(True)
        self.assertFalse(self.counter.request())
        self.assertEqual(self.counter.sample(24, True), 5)
        self.counter.set_enabled(False)
        self.assertIsNone(self.counter.sample(24, True))
        self.counter.set_enabled(True)
        self.assertTrue(self.counter.request())
        self.assertEqual(self.counter.sample(24, True), 24)

    def test_missing_measurement_replaces_cached_number_on_next_budget(self):
        self.counter.set_enabled(True)
        self.assertEqual(self.counter.sample(0, True), 0)
        self.now = 1
        self.assertIsNone(self.counter.sample(None, True))


class IncomingResponseNotificationTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        settings = Settings([entry(B, 'Peer')])
        book = receiver.PeerBook(settings.load, settings.save)
        self.samples = []
        self.responder = receiver.LinkResponder(book, lambda: {}, status_callback=None,
            response_time_callback=lambda *_: self.samples.append(self.link.response_time_ms))
        self.link = receiver._Link(mock.Mock(spec=['shutdown']), mock.Mock(spec=['revoke_media']),
            B, None, 'localhost', 'Peer', ['ping_rtt'], HERE, ['ping_rtt'], True)
        self.link.response_time = ResponseTime(clock=lambda: self.now)
        self.addCleanup(self.link.close)

    def test_result_is_notified_after_measurement_for_both_dispatch_paths(self):
        for endpoint in (None, object()):
            with self.subTest(server_endpoint=endpoint is not None):
                self.responder.server_endpoint = endpoint
                probe = self.link.response_time.new_probe()
                self.link.response_time.sent(probe)
                self.now += .005
                self.responder._dispatch(self.link, protocol.ping_msg(echo=probe))
                self.assertEqual(self.samples[-1], 5)
        self.assertEqual(self.samples, [5, 5])

    def test_incoming_probe_notifies_expired_sample_without_new_timer(self):
        probe = self.link.response_time.new_probe()
        self.link.response_time.sent(probe)
        self.now += .005
        self.responder._on_ping(self.link, protocol.ping_msg(echo=probe))
        self.now += 3.001
        self.responder._on_ping(self.link, protocol.ping_msg(probe=7))
        self.assertEqual(self.samples, [5, None])
        self.assertEqual(list(self.link.outbox)[-1], protocol.ping_msg(echo=7))

    def test_invalid_or_legacy_ping_does_not_notify(self):
        self.responder._on_ping(self.link, {'type': protocol.MSG_PING, 'data': {'echo': 'bad'}})
        self.link.response_time_enabled = False
        self.responder._on_ping(self.link, protocol.ping_msg(probe=7))
        self.assertEqual(self.samples, [])

    def test_absent_callback_preserves_ping_echo(self):
        self.responder._callbacks['response_time'] = None
        self.responder._on_ping(self.link, protocol.ping_msg(probe=7))
        self.assertEqual(list(self.link.outbox), [protocol.ping_msg(echo=7)])


if __name__ == '__main__':
    unittest.main()
