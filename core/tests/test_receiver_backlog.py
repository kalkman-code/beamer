"""Receiver backpressure and input ordering over authenticated encrypted loopback sockets."""

import itertools
import socket
import threading
import unittest
from unittest import mock

from core import protocol, receiver, screen_ink
from core.tests.responder_harness import B, Initiator, Machine, entry, wait_for
from core.tests import waiting
from tools import pointer_delay_sim as simulated


BEND = ((2, 0), (1, 2), (-2, 1), (-1, -2), (2, -1))


def flood(messages, *, hz, injector_delay, drag=False):
    with simulated.Simulation(cost=injector_delay, paths=False) as sim:
        sim.schedule_ack = lambda: None
        first_seq = 1
        if drag:
            sim.arrive({"type": "mousedown", "data": {"button": "left", "seq": 1}})
            sim.serve()
            first_seq = 2
        sent, completed, peak = {}, [], 0
        dispatch = sim.responder._dispatch

        def measured(inbound, message):
            dispatch(inbound, message)
            completed.append((message["data"]["seq"], sim.now))

        def deliver(seq, message):
            nonlocal peak
            sent[seq] = sim.now
            message["data"]["seq"] = seq
            sim.arrive(message)
            highest = completed[-1][0] if completed else first_seq - 1
            peak = max(peak, seq - highest)

        sim.responder._dispatch = measured
        start = sim.now + 1.0
        for index, message in enumerate(messages):
            sim.at(start + index / hz, lambda seq=first_seq + index, message=message: deliver(seq, message))
        sim.settle()
        last_seq = first_seq + len(messages) - 1
        if completed[-1][0] != last_seq or sim.inbound.inbox:
            raise AssertionError(("the receiver did not finish", completed[-1], last_seq))
        if drag:
            sim.arrive({"type": "mouseup", "data": {"button": "left", "seq": last_seq + 1}})
            sim.serve()
        delays = sorted(done - sent[seq] for seq, done in completed if seq in sent)
        return {
            "calls": list(sim.calls),
            "peak_pending": peak,
            "latency_p95_ms": round(delays[int((len(delays) - 1) * .95)] * 1000, 2),
            "final_latency_ms": round(next(done for seq, done in completed if seq == last_seq) * 1000
                                      - sent[last_seq] * 1000, 2),
        }


class ReceiverBacklogTests(unittest.TestCase):
    def owner(self):
        machine = Machine([entry(B, "Driver")]).start()
        self.addCleanup(machine.stop)
        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake()
        route = link.take()
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        return machine, link

    def test_1000_hz_motion_stays_current_with_a_slow_injector(self):
        self.assert_current(self.motion(drag=False))

    def test_1000_hz_drag_stays_current_and_releases_the_button(self):
        self.assert_current(self.motion(drag=True))

    def test_1000_hz_bending_hand_drag_stays_current(self):
        # GH15c: a real hand bends on almost every 1000 Hz sample; 1.5.10 replayed each bend natively
        # and fell seconds behind.
        self.assert_current(self.motion(drag=True, path=BEND))

    def test_120_ms_injector_stall_trips_the_backlog_limit(self):
        result = self.motion(drag=True, path=BEND, injector_delay=0.120)
        self.assertGreaterEqual(result["peak_pending"], 100, result)
        with self.assertRaises(AssertionError):
            self.assert_current(result)

    def test_high_rate_scroll_stays_current_with_a_slow_injector(self):
        result = flood([protocol.scroll_msg(-3.5, 1.25, "pixel") for _ in range(240)], hz=240, injector_delay=0.006)
        scrolls = [call for call in result["calls"] if call[0] == "scroll"]
        self.assertAlmostEqual(sum(call[1] for call in scrolls), -3.5 * 240)
        self.assertAlmostEqual(sum(call[2] for call in scrolls), 1.25 * 240)
        self.assertTrue(all(call[3] == "pixel" for call in scrolls))
        self.assertLess(result["final_latency_ms"], 100, result)
        self.assertLess(result["latency_p95_ms"], 100, result)
        self.assertLess(len(scrolls), 200, result)

    def motion(self, drag, path=((1, 0),), injector_delay=0.004):
        result = flood([protocol.mousemove_msg(*path[index % len(path)]) for index in range(400)],
                       hz=1000, injector_delay=injector_delay, drag=drag)
        moves = result["moves"] = [call for call in result["calls"] if call[0] == "mouse_move"]
        self.assertEqual(sum(call[1] for call in moves), sum(path[index % len(path)][0] for index in range(400)))
        self.assertEqual(sum(call[2] for call in moves), sum(path[index % len(path)][1] for index in range(400)))
        if drag:
            self.assertEqual(result["calls"][0], ("mouse_button", "left", True))
            self.assertEqual(result["calls"][-1], ("mouse_button", "left", False))
        return result

    def assert_current(self, result):
        self.assertLess(result["final_latency_ms"], 200, result)
        self.assertLess(result["latency_p95_ms"], 100, result)
        self.assertLess(result["peak_pending"], 100, result)
        self.assertLess(len(result["moves"]), 200, result)

    def test_pending_moves_merge_without_crossing_input_or_focus_barriers(self):
        machine, link = self.owner()
        entered, release = threading.Event(), threading.Event()
        original = machine.injector.inject_mouse_move

        def blocked(dx, dy):
            if not entered.is_set():
                entered.set()
                release.wait(3)
            original(dx, dy)

        machine.injector.inject_mouse_move = blocked
        self.addCleanup(release.set)
        link.move(1, 0)
        self.assertTrue(waiting.happened(entered))
        link.move(2, 0)
        link.move(4, 0)
        link.input({"type": "mousedown", "data": {"button": "left"}})
        link.move(3, 2)
        link.move(5, 4)
        link.input(protocol.scroll_msg(2, -1))
        link.key("keydown", "a")
        link.move(-2, 1)
        link.move(-3, 2)
        link.key("keyup", "a")
        link.input({"type": "mouseup", "data": {"button": "left"}})
        last = link.move(20, 30)
        # The blocked native call must not also stop frame receipt.
        inbound = machine.responder._links[B]
        self.assertTrue(wait_for(lambda: inbound.inbox and
                                 inbound.inbox[-1][0].get("type") == "mousedown", 1))
        self.assertLess(inbound.dealt, last)
        release.set()
        self.assertIsNotNone(link.acked(last))
        link.let_go()
        dropped = link.move(20, 30)
        self.assertIsNotNone(link.acked(dropped))
        calls = machine.injected()
        self.assertEqual(calls[:2], [("move", 1, 0), ("move", 6, 0)])
        grouped = []
        for moves, group in itertools.groupby(calls, key=lambda call: call[0] == "move"):
            values = list(group)
            if moves:
                grouped.append(("move", sum(call[1] for call in values), sum(call[2] for call in values)))
            else:
                grouped.extend(values)
        self.assertEqual(grouped, [
            ("move", 7, 0), ("button", "left", True),
            ("move", 8, 6), ("scroll", 2, -1, "line"), ("key", "a", True),
            ("move", -5, 3), ("key", "a", False), ("button", "left", False), ("move", 20, 30),
        ])

    def test_focus_then_large_clipboard_uses_ordered_ownership(self):
        machine, link = self.owner()
        link.let_go()
        self.assertTrue(wait_for(lambda: not machine.responder.driven))
        entered, release = threading.Event(), threading.Event()
        focus = machine.responder._on_focus

        def delayed(inbound, message):
            entered.set()
            release.wait(2)
            focus(inbound, message)

        machine.responder._on_focus = delayed
        self.addCleanup(release.set)
        route = link.take()
        self.assertTrue(waiting.happened(entered))
        text = "x" * (protocol.SMALL_MESSAGE_BYTES + 1)
        message = protocol.clipboard_msg(text)
        self.assertGreater(len(protocol.dumps_message(message)), protocol.SMALL_MESSAGE_BYTES)
        link.send(message)
        release.set()
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: (text, None) in machine.clipboard.set_calls))

    def test_half_close_drains_motion_and_key_releases_before_cleanup(self):
        machine, link = self.owner()
        entered, release = threading.Event(), threading.Event()
        original = machine.injector.inject_mouse_move

        def blocked(dx, dy):
            if not entered.is_set():
                entered.set()
                release.wait(2)
            original(dx, dy)

        machine.injector.inject_mouse_move = blocked
        self.addCleanup(release.set)
        link.move(1, 0)
        self.assertTrue(waiting.happened(entered))
        link.move(2, 0)
        link.move(3, 0)
        link.key("keydown", "a")
        link.key("keyup", "a")
        link.sock.shutdown(socket.SHUT_WR)
        inbound = machine.responder._links[B]
        self.assertTrue(wait_for(lambda: inbound.inbox and
                                 inbound.inbox[-1][0].get("type") == "keydown"))
        release.set()
        self.assertTrue(wait_for(lambda: machine.links and machine.links[-1] == (B, False)))
        self.assertEqual(machine.injected(), [
            ("move", 1, 0), ("move", 5, 0), ("key", "a", True), ("key", "a", False),
        ])
        self.assertFalse(machine.responder.driven)

    def test_close_while_the_reader_waits_for_focus_ends_both_threads(self):
        machine, link = self.owner()
        entered, release, reader_done = threading.Event(), threading.Event(), threading.Event()
        focus = machine.responder._on_focus
        read_ahead = machine.responder._read_ahead

        def delayed(inbound, message):
            entered.set()
            release.wait(2)
            focus(inbound, message)

        def read(inbound):
            try:
                read_ahead(inbound)
            finally:
                reader_done.set()

        # A replacement connection lets this test observe its exact reader's lifetime.
        machine.responder._on_focus = delayed
        machine.responder._read_ahead = read
        self.addCleanup(release.set)
        replacement = Initiator(machine, B)
        self.addCleanup(replacement.close)
        replacement.handshake()
        self.assertTrue(wait_for(lambda: machine.responder._links.get(B) is not None and
                                 machine.responder._links[B].sock.getpeername() == replacement.sock.getsockname()))
        inbound = machine.responder._links[B]
        replacement.take()
        self.assertTrue(waiting.happened(entered))
        inbound.close()
        self.assertTrue(waiting.happened(reader_done))
        release.set()
        self.assertTrue(wait_for(lambda: not machine.responder.links()))
        self.assertFalse(machine.responder.driven)


class InboxTests(unittest.TestCase):
    def setUp(self):
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        session = mock.Mock(spec=["revoke_media"])
        self.link = receiver._Link(left, session, B, None, "127.0.0.1", "Driver", [], None, [], True)
        self.addCleanup(self.link.close)

    def test_closed_socket_during_quiet_selector_registration_finishes_the_reader(self):
        self.link.quiet.enabled = True
        responder = mock.Mock(_max_frame_bytes=protocol.MAX_FRAME_BYTES)
        poller = receiver.selectors.DefaultSelector()
        self.addCleanup(poller.close)
        register = poller.register

        def close_before_registration(sock, events):
            self.link.close()
            sock.close()
            return register(sock, events)

        with mock.patch.object(receiver.selectors, 'DefaultSelector', return_value=poller), \
                mock.patch.object(poller, 'register', side_effect=close_before_registration), \
                mock.patch.object(poller, 'close', wraps=poller.close) as close:
            receiver.LinkResponder._read_ahead(responder, self.link)
        close.assert_called_once_with()
        self.assertTrue(self.link.read_done)

    def test_live_selector_registration_value_error_is_not_suppressed(self):
        self.link.quiet.enabled = True
        responder = mock.Mock(_max_frame_bytes=protocol.MAX_FRAME_BYTES)
        poller = receiver.selectors.DefaultSelector()
        self.addCleanup(poller.close)
        with mock.patch.object(receiver.selectors, 'DefaultSelector', return_value=poller), \
                mock.patch.object(poller, 'register', side_effect=ValueError('synthetic live registration')), \
                self.assertRaisesRegex(ValueError, 'synthetic live registration'):
            receiver.LinkResponder._read_ahead(responder, self.link)
        self.assertFalse(self.link.closed.is_set())
        self.assertTrue(self.link.read_done)

    def test_timeout_after_link_closes_does_not_warn_in_a_later_visit(self):
        responder = mock.Mock(_max_frame_bytes=protocol.MAX_FRAME_BYTES)

        def timed_out(*_args, **_kwargs):
            self.link.close()
            raise socket.timeout()

        with mock.patch.object(protocol, "recv_frame", side_effect=timed_out), \
                self.assertNoLogs("core.receiver", level="WARNING"):
            receiver.LinkResponder._read_ahead(responder, self.link)
        self.assertTrue(self.link.read_done)

    def test_timeout_on_a_live_link_still_warns(self):
        responder = mock.Mock(_max_frame_bytes=protocol.MAX_FRAME_BYTES)
        with mock.patch.object(protocol, "recv_frame", side_effect=socket.timeout()), \
                self.assertLogs("core.receiver", level="WARNING") as logs:
            receiver.LinkResponder._read_ahead(responder, self.link)
        self.assertEqual(len(logs.records), 1)
        self.assertTrue(self.link.read_done)

    def _read_large_mobile_frame(self, kind):
        self.link.platform = "android"
        self.link.caps = frozenset(("video-v1", "screen-view-v1", "screen-ink-v1"))
        self.link.own_caps = self.link.caps
        prefix = b'{"type":"' + kind.encode("ascii") + b'","data":{}}'
        plain = prefix + b" " * (screen_ink.MAX_MESSAGE_BYTES - len(prefix))
        self.link.session = mock.Mock(spec=["revoke_media", "open_raw"])
        self.link.session.open_raw.return_value = plain
        message = {"type": kind, "data": {}}
        received = []

        def receive(parsed, size):
            received.append((parsed, size))
            self.link.closed.set()
            return True

        self.link.receive = receive
        responder = mock.Mock(_max_frame_bytes=protocol.MAX_FRAME_BYTES, _owner=None)
        responder._screen_stream_allowed.return_value = True
        responder._screen_allowed.return_value = False
        responder._file_v2_frame_allowed.return_value = False
        with mock.patch.object(protocol, "recv_frame", side_effect=[b"frame", socket.timeout()]), \
                mock.patch.object(protocol, "parse_message", return_value=message):
            receiver.LinkResponder._read_ahead(responder, self.link)
        return received, len(plain)

    def test_128_kib_mobile_screen_ink_frame_is_admitted(self):
        received, size = self._read_large_mobile_frame("screen_ink")
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0]["type"], "screen_ink")
        self.assertEqual(received[0][1], size)

    def test_large_screen_view_control_keeps_the_small_message_limit(self):
        received, _size = self._read_large_mobile_frame("screen_view_request")
        self.assertEqual(received, [])

    def moves(self, values):
        for dx, dy, seq in values:
            self.assertTrue(self.link.receive(protocol.mousemove_msg(dx, dy, seq), 80))
        return [(read["dx"], read["dy"], read["seq"])
                for read in (protocol.read_input(item[0]) for item in self.link.inbox)]

    def test_relative_travel_is_preserved_with_the_latest_sequence(self):
        self.assertEqual(self.moves([(2, 0, 1), (3, 0, 2), (4, 0, 3)]), [(9, 0, 3)])

    def test_mixed_axes_and_diagonal_jitter_merge_without_losing_travel(self):
        self.assertEqual(self.moves([(2, 0, 1), (0, 3, 2), (4, 1, 3)]), [(6, 4, 3)])

    def test_reversals_retain_their_geometry_samples(self):
        self.assertEqual(self.moves([(120, 0, 1), (0, 120, 2), (0, -120, 3)]),
                         [(120, 0, 3)])
        self.assertEqual(self.link.inbox[0][0]["data"]["samples"], [[120, 0], [0, 120], [0, -120]])

    def test_delta_overflow_and_decreasing_sequences_stay_separate(self):
        self.assertEqual(self.moves([(65535, 0, 2), (1, 0, 3), (2, 0, 1)]),
                         [(65535, 0, 2), (1, 0, 3), (2, 0, 1)])

    def test_both_queue_limits_block_and_close_wakes_the_reader(self):
        for cap, value in (("INBOX_LIMIT", 1), ("INBOX_BYTES", 100)):
            with self.subTest(cap=cap), mock.patch.object(receiver, cap, value):
                self.link.closed.clear()
                self.link.inbox.clear()
                self.link.inbox_bytes = 0
                self.link.receive(protocol.mousemove_msg(protocol.MOVE_MAX, 0, 1), 80)
                result = []
                entered = threading.Event()

                def receive():
                    entered.set()
                    result.append(self.link.receive(protocol.mousemove_msg(1, 0, 2), 80))

                reader = threading.Thread(target=receive)
                reader.start()
                self.assertTrue(waiting.happened(entered))
                reader.join(.03)
                self.assertTrue(reader.is_alive())
                self.assertEqual(len(self.link.inbox), 1)
                self.link.close()
                waiting.ended(reader)
                self.assertFalse(reader.is_alive())
                self.assertEqual(result, [False])


if __name__ == "__main__":
    unittest.main()
