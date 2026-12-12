"""Repeatable synthetic Wi-Fi stalls; no network settings or real media involved."""

import unittest
import heapq

from core.tests import test_video_security as fixture
from core.video_playout import VideoReceiver
from core.video_congestion import VideoBudget, VideoSender, VideoPump


class JitterTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.VideoTests()
        self.f.setUp()
        self.receiver = VideoReceiver(self.f.rx, VideoBudget(), clock=self.f.clock)

    def test_eighty_ms_awdl_gaps_twice_per_second_with_fragment_reorder(self):
        events = []
        # 30 fps, 80 ms radio absences starting at .2/.7 of each second.
        # Arrival stamps are local. The huge foreign capture stamp is opaque.
        for frame in range(90):
            emitted = 1. + frame / 30 + frame * .000001
            self.f.clock.now = emitted
            if frame % 7 == 0:
                serial = frame // 7 + 2
                self.f.tx.observe(fixture.state(self.f.offer, serial))
            packets = self.f.tx.seal_frame(frame, 10**18 + frame, b'x' * 2200, keyframe=frame % 15 == 0)
            phase = (emitted - 1.) % .5
            delay = .2 + .08 - phase if .2 <= phase < .28 else .005
            for index, packet in enumerate(reversed(packets)):
                # Queued radio traffic drains in AU order; fragments are reversed
                # inside each AU. Separate cases exercise whole-frame reorder.
                events.append((emitted + delay + frame * .0003 + index * .0001, packet))
        self.f.clock.now = 1.
        decoded = []
        next_heartbeat = 1.1
        for at, packet in sorted(events, key=lambda e: e[0]):
            self.f.clock.now = at
            if at >= next_heartbeat:
                self.f.rx.observe(fixture.state(self.f.offer, round(at * 1000)))
                next_heartbeat = at + .2
            self.receiver.open(packet, ('127.0.0.1', 24830))
            while (ticket := self.receiver.begin_decode()) is not None:
                if self.receiver.finish_decode(ticket):
                    decoded.append(ticket.frame.frame)
            self.assertLessEqual(self.f.rx.inflight, 2)
            self.assertLessEqual(self.f.rx.buffered_bytes, 524288)
        self.assertGreaterEqual(len(decoded), 80)
        self.assertEqual(decoded, sorted(set(decoded)))
        self.assertEqual(decoded[-1], 89)

    def test_audq2_113_ms_arrival_gap_and_lost_reference_recover_at_next_idr(self):
        for packet in self.f.packets(0, b'key', True):
            self.receiver.open(packet, ('127.0.0.1', 24830))
        self.assertTrue(self.receiver.finish_decode(self.receiver.begin_decode()))
        self.f.clock.now += .04
        missing = self.f.packets(1, b'x' * 4000, False)
        self.receiver.open(missing[0], ('127.0.0.1', 24830))
        self.f.clock.now += .113
        for packet in self.f.packets(2, b'delta', False):
            self.receiver.open(packet, ('127.0.0.1', 24830))
        self.assertIsNone(self.receiver.begin_decode())
        self.f.clock.now += .04
        for packet in self.f.packets(3, b'new-idr', True):
            self.receiver.open(packet, ('127.0.0.1', 24830))
        ticket = self.receiver.begin_decode()
        self.assertEqual(ticket.frame.payload, b'new-idr')
        self.assertTrue(self.receiver.finish_decode(ticket))

    def test_repeated_slow_decoder_has_one_worker_and_bounded_queues(self):
        active = None
        for frame in range(100):
            self.f.clock.now += .04
            if frame % 6 == 0:
                self.f.tx.observe(fixture.state(self.f.offer, frame + 2))
                self.f.rx.observe(fixture.state(self.f.offer, frame + 2))
            for packet in self.f.packets(frame, b'x' * 4000, frame % 10 == 0):
                self.receiver.open(packet, ('127.0.0.1', 24830))
            if active is None:
                active = self.receiver.begin_decode()
                started = self.f.clock.now
            else:
                self.assertIsNone(self.receiver.begin_decode())
                if self.f.clock.now - started >= .2:
                    self.assertFalse(self.receiver.finish_decode(active))
                    active = None
            self.assertLessEqual(self.f.rx.inflight, 2)
            self.assertLessEqual(self.f.rx.buffered_bytes, 8000)

    def test_full_frame_reorder_within_awdl_gap_does_not_request_idr(self):
        for packet in self.f.packets(0, b'key', True):
            self.receiver.open(packet, ('127.0.0.1', 24830))
        self.assertTrue(self.receiver.finish_decode(self.receiver.begin_decode()))
        self.f.clock.now += .04
        one = self.f.packets(1, b'one', False)
        self.f.clock.now += .04
        two = self.f.packets(2, b'two', False)
        for packet in two + one:
            self.receiver.open(packet, ('127.0.0.1', 24830))
        for expected in (1, 2):
            ticket = self.receiver.begin_decode()
            self.assertEqual(ticket.frame.frame, expected)
            self.assertTrue(self.receiver.finish_decode(ticket))
        self.assertFalse(self.receiver.feedback()['keyframe'])

    def test_paced_megabit_stream_feedback_awdl_loss_and_input_audio_priority(self):
        budget = VideoBudget()
        sender = VideoSender(self.f.tx, budget, clock=self.f.clock)
        pump = VideoPump(budget)
        arrivals = []
        counts = dict(packets=0, bytes=0, lost=0, decoded=0, input=0, audio=0)
        clock = self.f.clock

        class Radio:
            def gettimeout(self):
                return 0.

            def sendto(self, packet, endpoint):
                counts['packets'] += 1
                counts['bytes'] += len(packet)
                phase = (clock.now - 1.) % .5
                delay = .28 - phase if .2 <= phase < .28 else .005
                if .9 < clock.now - 1. < .91 and not counts['lost']:
                    counts['lost'] += 1
                else:
                    heapq.heappush(arrivals, (clock.now + delay, counts['packets'], packet))
                return len(packet)

        pump.add_sender(sender, Radio())
        frame = 0
        active = None
        max_waiting = max_pending = 0
        generations = set()
        # 4,000 deterministic media-loop turns/s; capture 25 fps. High-tier
        # payload starts at 5.2 Mbit/s, leaving room for priority scheduling.
        for tick in range(16000):
            clock.now = 1. + tick * .00025
            if tick % 800 == 0:
                message = fixture.state(self.f.offer, tick // 800 + 2)
                self.f.tx.observe(message)
                self.f.rx.observe(self.f.b.open(self.f.a.seal(message)[4:]))
            if tick % 160 == 0:
                key = sender.keyframe_due() or frame % 25 == 0
                payload_size = int(budget.allocations()[sender.stream] * .65 / 8 / 25)
                sender.queue(frame, 10**18 + frame, b'x' * payload_size, keyframe=key)
                frame += 1
            input_work, audio_work = tick % 40 == 0, tick % 40 == 1
            counts['input'] += input_work
            counts['audio'] += audio_work
            emitted = pump.tick(input_pending=input_work, audio_pending=audio_work)
            if input_work or audio_work:
                self.assertFalse(emitted)
            while arrivals and arrivals[0][0] <= clock.now:
                _, _, packet = heapq.heappop(arrivals)
                self.receiver.open(packet, ('127.0.0.1', 24830))
            self.receiver.tick()
            if active is not None and clock.now >= active[1]:
                ticket, _ = active
                if self.receiver.finish_decode(ticket):
                    counts['decoded'] += 1
                    generations.add(ticket.generation)
                active = None
            if active is None:
                ticket = self.receiver.begin_decode()
                if ticket is not None:
                    active = ticket, clock.now + .003
            feedback = self.receiver.feedback()
            if feedback:
                sender.feedback(self.f.a.open(self.f.b.seal(feedback)[4:]))
            max_waiting = max(max_waiting, self.f.rx.inflight)
            max_pending = max(max_pending, sender.pending_bytes)
            self.assertLess(len(arrivals), 400)
        print('Synthetic 4s AWDL/loss/priority:', counts,
              'max_assemblies=', max_waiting, 'max_waiting_wire_bytes=', max_pending,
              'target=', sender.target)
        self.assertGreater(counts['bytes'], 1_000_000)
        self.assertGreater(counts['decoded'], 60)
        self.assertEqual(counts['lost'], 1)
        self.assertEqual((counts['input'], counts['audio']), (400, 400))
        self.assertLessEqual(max_waiting, 2)
        self.assertLessEqual(max_pending, 30000)
        self.assertGreater(len(generations), 1)
        self.assertLess(sender.target.bitrate, 8_000_000)
