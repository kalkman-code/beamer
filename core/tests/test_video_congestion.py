"""Local scheduling policies, synthetic sockets, no native or GUI imports."""

import unittest

from core.tests import test_video_security as fixture
from core.video_congestion import VideoBudget, VideoRate, VideoSender, VideoPump
from core.video_playout import VideoReceiver


A, B, C, D, E = [str(i) * 32 for i in range(1, 6)]


class BudgetTests(unittest.TestCase):
    def test_aggregate_caps_reduce_other_views_and_reject_fourth(self):
        budget = VideoBudget()
        for stream, source, profile in ((A, A, 'maximised'), (B, B, 'small'), (C, C, 'small')):
            budget.add(stream, source, D, profile)
        shares = budget.allocations()
        self.assertLessEqual(sum(shares.values()), 10_000_000)
        self.assertGreater(shares[A], shares[B])
        self.assertLess(shares[B], 1_200_000)
        with self.assertRaises(ValueError):
            budget.add(D, E, D, 'small')

    def test_two_way_and_longer_cycles_are_rejected_then_removal_frees_route(self):
        budget = VideoBudget()
        budget.add(A, A, B, 'small')
        with self.assertRaises(ValueError):
            budget.add(B, B, A, 'small')
        budget.add(B, B, C, 'small')
        with self.assertRaises(ValueError):
            budget.add(C, C, A, 'small')
        budget.remove(A)
        budget.add(C, C, A, 'small')

    def test_packet_pacing_has_no_awdl_resume_burst_and_honours_priority(self):
        budget = VideoBudget()
        budget.add(A, A, B, 'small')
        self.assertTrue(budget.allow(A, 1000, 1200, 1.))
        self.assertFalse(budget.allow(A, 1000, 1200, 1.))
        self.assertTrue(budget.allow(A, 1000, 1200, 1.08))
        self.assertFalse(budget.allow(A, 1000, 1200, 1.08))
        for pressure in ({'input_pending': True}, {'audio_pending': True},
                         {'input_delay_ms': 5.1}, {'audio_ok': False}):
            budget.priority(**pressure)
            self.assertFalse(budget.allow(A, 1000, 1200, 2.))
        budget.priority()
        self.assertTrue(budget.allow(A, 1000, 1200, 2.))

    def test_authenticated_ingress_has_aggregate_byte_cap_across_views(self):
        budget = VideoBudget()
        for stream, source in ((A, A), (B, B), (C, C)):
            budget.add(stream, source, D, 'maximised')
        accepted = 0
        for index in range(1000):
            stream = (A, B, C)[index % 3]
            accepted += budget.receive(stream, 1000, 1141, 1.)
        self.assertEqual(accepted, 524)
        self.assertTrue(budget.receive(A, 1000, 1141, 1.001))

    def test_sparse_feedback_never_earns_healthy_recovery(self):
        rate = VideoRate('maximised')
        rate.observe(1., received=90, lost=10, delay_ms=90)
        for now in (2., 7., 12., 17., 22.):
            target = rate.observe(now, received=100, lost=0, delay_ms=0)
        self.assertEqual(target.bitrate, 6_000_000)

    def test_bitrate_before_tier_and_slow_healthy_recovery(self):
        rate = VideoRate('maximised')
        first = rate.observe(1., received=90, lost=10, delay_ms=80)
        self.assertEqual(first.profile, 'maximised')
        self.assertLess(first.bitrate, 8_000_000)
        for tick in range(2, 15):
            result = rate.observe(float(tick), received=90, lost=10, delay_ms=90)
        self.assertEqual(result.profile, 'low')
        for tick in range(15, 25):
            self.assertEqual(rate.observe(float(tick), received=100, lost=0, delay_ms=0).profile, 'low')
        self.assertIn(rate.observe(25., received=100, lost=0, delay_ms=0).profile, ('low', 'small'))


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.VideoTests()
        self.fixture.setUp()
        self.clock = self.fixture.clock
        self.budget = VideoBudget()
        self.sender = VideoSender(self.fixture.tx, self.budget, clock=self.clock)

    class Socket:
        def __init__(self):
            self.packets = []

        def gettimeout(self):
            return 0.

        def sendto(self, packet, endpoint):
            self.packets.append((packet, endpoint))
            return len(packet)

    def test_video_only_sends_one_paced_datagram_per_step(self):
        sock = self.Socket()
        self.assertTrue(self.sender.queue(0, 0, b'x' * 4000, keyframe=True))
        self.assertTrue(self.sender.step(sock))
        self.assertFalse(self.sender.step(sock))
        self.clock.now += .01
        self.assertTrue(self.sender.step(sock))
        self.assertEqual(len(sock.packets), 2)

    def test_priority_stall_expires_frame_and_requires_idr(self):
        sock = self.Socket()
        self.sender.queue(0, 0, b'x' * 4000, keyframe=True)
        self.budget.priority(audio_pending=True)
        self.assertFalse(self.sender.step(sock))
        self.clock.now += .16
        self.budget.priority()
        self.assertFalse(self.sender.step(sock))
        self.assertTrue(self.sender.needs_keyframe)
        self.assertFalse(self.sender.queue(1, 0, b'delta', keyframe=False))
        self.assertEqual(sock.packets, [])

    def test_revoke_drops_pending_packets_and_budget_route(self):
        self.sender.queue(0, 0, b'x' * 4000, keyframe=True)
        self.fixture.tx.revoke()
        self.assertEqual(self.sender.pending_bytes, 0)
        self.assertEqual(self.budget.allocations(), {})
        self.assertFalse(self.sender.step(self.Socket()))

    def test_authenticated_feedback_updates_allocator_and_limits_idr_requests(self):
        feedback = dict({k: self.fixture.offer[k] for k in fixture.v.COMMON - {'type'}},
                        type='video_feedback', serial=1, received=90, lost=10,
                        delay_ms=90, keyframe=True)
        self.sender.feedback(feedback)
        self.assertLess(self.budget.allocations()[self.sender.stream], 8_000_000)
        self.assertTrue(self.sender.keyframe_due())
        self.assertFalse(self.sender.keyframe_due())
        self.clock.now += .5
        self.assertTrue(self.sender.keyframe_due())
        with self.assertRaises(ValueError):
            self.sender.feedback(feedback)

    def test_keyframe_request_does_not_abort_idr_already_being_sent(self):
        self.sender.queue(0, 0, b'x' * 4000, keyframe=True)
        self.sender.step(self.Socket())
        waiting = self.sender.pending_bytes
        feedback = dict({k: self.fixture.offer[k] for k in fixture.v.COMMON - {'type'}},
                        type='video_feedback', serial=1, received=0, lost=0,
                        delay_ms=0, keyframe=True)
        self.sender.feedback(feedback)
        self.assertEqual(self.sender.pending_bytes, waiting)

    def test_missing_feedback_reduces_video_without_changing_audio(self):
        self.clock.now += .75
        self.fixture.tx.observe(fixture.state(self.fixture.offer, 2))
        self.clock.now += .3
        self.sender.tick()
        self.assertLess(self.budget.allocations()[self.sender.stream], 8_000_000)

    def test_dropped_waiting_delta_breaks_reference_chain(self):
        sock = self.Socket()
        self.sender.queue(0, 0, b'key', keyframe=True)
        self.sender.step(sock)
        self.clock.now += .04
        self.assertTrue(self.sender.queue(1, 0, b'x' * 4000, keyframe=False))
        self.clock.now += .04
        self.assertFalse(self.sender.queue(2, 0, b'delta', keyframe=False))
        self.assertEqual(self.sender.pending_bytes, 0)
        self.assertTrue(self.sender.needs_keyframe)

    def test_receiver_and_sender_share_admission_and_reject_reverse_view(self):
        with self.assertRaises(ValueError):
            # Same process allocator already owns source->viewer; reverse is a cycle.
            self.budget.add('f' * 32, self.sender.binding['destination'],
                            self.sender.binding['source'], 'small')
        viewer_budget = VideoBudget()
        VideoReceiver(self.fixture.rx, viewer_budget, clock=self.clock)
        self.assertEqual(len(viewer_budget.allocations()), 1)
        self.fixture.rx.revoke()
        self.assertEqual(viewer_budget.allocations(), {})

    def test_pump_keeps_input_audio_first_and_does_idle_housekeeping(self):
        pump = VideoPump(self.budget)
        sock = self.Socket()
        pump.add_sender(self.sender, sock)
        self.sender.queue(0, 0, b'x' * 4000, keyframe=True)
        self.assertFalse(pump.tick(input_pending=True))
        self.assertFalse(pump.tick(audio_pending=True))
        self.assertTrue(pump.tick())
        self.clock.now += 1.
        self.assertFalse(pump.tick())
        self.assertEqual(self.sender.pending_bytes, 0)
        self.assertEqual(self.budget.allocations(), {})

    def test_reconfigured_sender_preserves_slow_recovery_state(self):
        self.sender.rate.observe(1., received=90, lost=10, delay_ms=90)
        target = self.sender.rate.target
        offer = self.fixture.av.reconfigure('small', 24830)
        self.fixture.tx, self.fixture.rx, self.fixture.offer = self.fixture.negotiate(offer)
        replacement = VideoSender(self.fixture.tx, self.budget, clock=self.clock, rate=self.sender.rate)
        self.assertEqual(replacement.target, target)
        self.assertEqual(self.budget.allocations()[replacement.stream], 1_200_000)

    def test_revoke_between_priority_admission_and_send_is_a_safe_stop(self):
        self.sender.queue(0, 0, b'key', keyframe=True)
        self.budget.allow = lambda *args: (self.fixture.tx.revoke() or True)
        self.assertFalse(self.sender.step(self.Socket()))
        self.assertEqual(self.sender.pending_bytes, 0)

    def test_revoke_during_seal_cannot_repopulate_stopped_queue(self):
        seal = self.fixture.tx.seal_frame

        def revoke_after_seal(*args, **kwargs):
            packets = seal(*args, **kwargs)
            self.fixture.tx.revoke()
            return packets

        self.fixture.tx.seal_frame = revoke_after_seal
        self.assertFalse(self.sender.queue(0, 0, b'key', keyframe=True))
        self.assertEqual(self.sender.pending_bytes, 0)

    def test_revoke_during_worker_attachment_fails_with_clean_route(self):
        f = fixture.VideoTests()
        f.setUp()
        budget = VideoBudget()
        attach = f.tx.attach_worker

        def attach_then_revoke(*args, **kwargs):
            attach(*args, **kwargs)
            f.tx.revoke()

        f.tx.attach_worker = attach_then_revoke
        with self.assertRaises(ValueError):
            VideoSender(f.tx, budget, clock=f.clock)
        self.assertEqual(budget.allocations(), {})


class TierTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.VideoTests()
        self.f.setUp()

    def test_same_grant_reconfigure_flushes_old_epoch_and_retains_original_ceiling(self):
        old_tx, old_rx = self.f.tx, self.f.rx
        offer = self.f.av.reconfigure('small', 24830)
        self.assertEqual(offer['grant'], self.f.offer['grant'])
        self.assertNotEqual(offer['config'], self.f.offer['config'])
        self.f.tx, self.f.rx, self.f.offer = self.f.negotiate(offer)
        with self.assertRaises(ValueError):
            old_tx.check_live()
        with self.assertRaises(ValueError):
            old_rx.check_live()
        self.f.negotiate(self.f.av.reconfigure('maximised', 24830))

    def test_upgrade_beyond_original_approval_or_late_safety_cannot_reconfigure(self):
        offer = self.f.av.offer('synthetic', 'small', 24830, approved=True, safe=True)
        self.f.tx, self.f.rx, self.f.offer = self.f.negotiate(offer)
        with self.assertRaises(ValueError):
            self.f.av.reconfigure('maximised', 24830)
        self.f.clock.now += 1.
        with self.assertRaises(ValueError):
            self.f.av.reconfigure('low', 24830)

    def test_reconfiguration_cannot_change_display_or_reuse_configuration(self):
        offer = self.f.av.reconfigure('small', 24830)
        for changed in (dict(offer, display='different'),
                        dict(offer, config=self.f.offer['config'])):
            with self.assertRaises(ValueError):
                self.f.bv.accept(changed, peer_host='127.0.0.1', port=24831)
        self.f.negotiate(offer)

    def test_reconfiguration_preserves_old_safety_deadline(self):
        offer = self.f.av.reconfigure('small', 24830)
        rx, accepted = self.f.bv.accept(offer, peer_host='127.0.0.1', port=24831)
        self.f.clock.now += 1.
        with self.assertRaises(ValueError):
            self.f.av.finish(accepted, peer_host='127.0.0.1')
        with self.assertRaises(ValueError):
            rx.observe(fixture.state(offer))


class AggregatePumpTests(unittest.TestCase):
    def test_three_saturated_senders_are_fair_and_remain_inside_aggregate_budgets(self):
        budget = VideoBudget()
        pump = VideoPump(budget)
        fixtures = [fixture.VideoTests() for _ in range(3)]
        sockets, senders = [], []
        for f in fixtures:
            f.setUp()
            sender = VideoSender(f.tx, budget, clock=f.clock)
            senders.append(sender)
            sock = SenderTests.Socket()
            sockets.append(sock)
            pump.add_sender(sender, sock)
        for sender in senders:
            self.assertTrue(sender.queue(0, 0, b'x' * 40000, keyframe=True))
        for tick in range(600):
            for f in fixtures:
                f.clock.now = 1. + tick * .00025
            pump.tick()
        counts = [len(sock.packets) for sock in sockets]
        self.assertEqual(counts, [38, 38, 38])
        self.assertTrue(all(sender.pending_bytes == 0 for sender in senders))
        wire_bytes = sum(len(packet) for sock in sockets for packet, _ in sock.packets)
        self.assertLessEqual(wire_bytes, 226200)
        self.assertLessEqual(sum(budget.allocations().values()), 10_000_000)
