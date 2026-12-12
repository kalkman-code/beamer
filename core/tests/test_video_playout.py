"""Synthetic authenticated access units; no native decoder or user configuration."""

import unittest

from core.tests import test_video_security as fixture
from core.video_playout import VideoReceiver
from core.video_congestion import VideoBudget


class PlayoutTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.VideoTests()
        self.fixture.setUp()
        self.clock = self.fixture.clock
        self.tx, self.rx, self.offer = self.fixture.tx, self.fixture.rx, self.fixture.offer
        self.player = VideoReceiver(self.rx, VideoBudget(), clock=self.clock)

    def packets(self, *args):
        return self.fixture.packets(*args)

    def feed(self, frame, *, key=False, payload=b'synthetic'):
        for packet in self.packets(frame, payload, key):
            self.player.open(packet, ('127.0.0.1', 24830))

    def decode(self):
        ticket = self.player.begin_decode()
        self.assertIsNotNone(ticket)
        self.assertTrue(self.player.finish_decode(ticket))
        return ticket

    def test_delta_without_reference_requests_limited_keyframe_feedback(self):
        self.feed(1)
        self.assertIsNone(self.player.begin_decode())
        first = self.player.feedback()
        self.assertTrue(first['keyframe'])
        self.tx.feedback(first)
        self.assertIsNone(self.player.feedback())
        self.clock.now += .25
        self.assertTrue(self.player.feedback()['keyframe'])

    def test_reordered_frames_wait_for_reference_and_decode_in_order(self):
        self.feed(0, key=True)
        self.decode()
        self.clock.now += .04
        one = self.packets(1, b'one', False)
        self.clock.now += .04
        two = self.packets(2, b'two', False)
        for packet in two:
            self.player.open(packet, ('127.0.0.1', 24830))
        self.assertIsNone(self.player.begin_decode())
        for packet in one:
            self.player.open(packet, ('127.0.0.1', 24830))
        self.assertEqual(self.decode().frame.frame, 1)
        self.assertEqual(self.decode().frame.frame, 2)

    def test_loss_expiry_recovers_at_idr_without_corrupt_delta(self):
        self.feed(0, key=True)
        self.decode()
        self.clock.now += .04
        partial = self.packets(1, b'x' * 4000, False)
        self.player.open(partial[0], ('127.0.0.1', 24830))
        self.clock.now += .04
        self.feed(2)
        self.clock.now += .151
        self.player.tick()
        self.assertTrue(self.player.needs_keyframe)
        self.assertEqual(self.rx.buffered_bytes, 0)
        self.assertIsNone(self.player.begin_decode())
        self.feed(3, key=True)
        self.assertEqual(self.decode().frame.frame, 3)
        self.assertFalse(self.player.needs_keyframe)

    def test_slow_decoder_deadline_and_single_worker(self):
        self.feed(0, key=True)
        ticket = self.player.begin_decode()
        self.assertIsNone(self.player.begin_decode())
        self.clock.now += .16
        self.assertFalse(self.player.finish_decode(ticket))
        self.assertTrue(self.player.needs_keyframe)
        self.assertIsNone(self.player.begin_decode())

    def test_revoke_flushes_and_late_decoder_completion_cannot_present(self):
        self.feed(0, key=True)
        ticket = self.player.begin_decode()
        self.clock.now += .04
        self.feed(1)
        self.rx.observe(fixture.state(self.offer, 2, False))
        self.assertFalse(self.player.finish_decode(ticket))
        self.assertEqual(self.rx.buffered_bytes, 0)
        self.assertIsNone(self.player.begin_decode())

    def test_idle_tick_expires_safety_and_fences_worker(self):
        self.feed(0, key=True)
        ticket = self.player.begin_decode()
        self.clock.now += 1.
        self.player.tick()
        self.assertFalse(self.player.finish_decode(ticket))
        self.assertIsNone(self.player.feedback())

    def test_revoke_between_tick_and_pop_cannot_escape_worker(self):
        self.feed(0, key=True)
        pop = self.rx.pop_frame

        def revoke_then_pop(*args):
            self.rx.revoke()
            return pop(*args)

        self.rx.pop_frame = revoke_then_pop
        self.assertIsNone(self.player.begin_decode())
