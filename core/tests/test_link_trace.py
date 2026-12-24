"""Stall evidence uses clocks and synthetic sockets, never desktop input."""

import json
from collections import OrderedDict, deque
import os
from pathlib import Path
import socket
import time
import unittest
import weakref
from unittest import mock

from core import protocol
from core import link_trace
from core.tests import made_up_time


class Clock:
    def __init__(self, now=100_000_000_000):
        self.now = now

    def __call__(self):
        return self.now


@made_up_time.each_test
class TraceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.trace = link_trace.LinkTrace("outbound", clock=self.clock)

    def test_memory_is_bounded_and_payload_is_never_retained(self):
        message = {"type": "keydown", "data": {"seq": 7, "key": "PRIVATE-CONTENT"}}
        for counter in range(link_trace.EVENT_LIMIT + 90):
            self.trace.event("rx", message, counter=counter)
        snapshot = self.trace.snapshot("no_answer", "abc")
        self.assertEqual(snapshot["overwritten"], 90)
        self.assertLessEqual(len(self.trace.events), link_trace.EVENT_LIMIT)
        self.assertLessEqual(len(json.dumps(snapshot)), link_trace.DUMP_BYTES)
        self.assertNotIn("PRIVATE-CONTENT", json.dumps(snapshot))
        self.assertEqual(snapshot["columns"][0], "mono_ns")

    def test_clock_exchange_uses_four_timestamps_and_reports_uncertainty(self):
        peer_clock = Clock(self.clock.now + 5_000_000_000)
        peer = link_trace.LinkTrace("inbound", clock=peer_clock)
        request = self.trace.prepare(protocol.ping_msg(probe=1))
        self.assertIn("link_clock", request["data"])
        peer_clock.now += 10_000_000
        peer.received(request, counter=1)
        peer_clock.now += 20_000_000
        answer = peer.prepare(protocol.ping_msg(echo=1))
        self.clock.now += 40_000_000
        self.trace.received(answer, counter=2)
        calibration = self.trace.snapshot("link_lost", "abc")["clock"]
        self.assertEqual(calibration["peer_minus_local_ns"], 5_000_000_000)
        self.assertEqual(calibration["uncertainty_ns"], 10_000_000)
        self.assertEqual(calibration["age_ns"], 0)
        self.assertEqual(len(calibration["timestamps_ns"]), 4)
        self.assertEqual(protocol.read_ping(answer)["echo"], 1)

    def test_clock_metadata_does_not_change_quiet_classification_or_add_traffic(self):
        from core import idle_quiet
        first = self.trace.prepare(protocol.ping_msg(probe=1))
        self.assertFalse(idle_quiet.real(first))
        self.assertNotIn("link_clock", self.trace.prepare(protocol.ping_msg(probe=2))["data"])
        self.clock.now += int(link_trace.CLOCK_SECONDS * 1e9)
        self.assertIn("link_clock", self.trace.prepare(protocol.ping_msg(probe=3))["data"])
        self.assertEqual(self.trace.prepare(protocol.ping_msg())["data"], {})

    def test_malformed_or_unsolicited_clock_metadata_does_not_poison_liveness(self):
        for value in (None, "private", [], [True], [-1], [1, 2], [1, 2, 3, 4], [1e100]):
            message = protocol.ping_msg(echo=1)
            message["data"]["link_clock"] = value
            self.trace.received(message, counter=1)
            self.assertIsNone(self.trace.snapshot("no_answer", "abc")["clock"])
            self.assertEqual(protocol.read_ping(message)["echo"], 1)

    def test_replayed_echo_cannot_replace_calibration(self):
        request = self.trace.prepare(protocol.ping_msg(probe=1))
        t1 = request["data"]["link_clock"][0]
        answer = protocol.ping_msg(echo=1)
        answer["data"]["link_clock"] = [t1, t1 + 10, t1 + 20]
        self.clock.now += 40
        self.trace.received(answer, counter=2)
        before = self.trace.snapshot("no_answer", "abc")["clock"]
        self.clock.now += 100
        self.trace.received(answer, counter=3)
        after = self.trace.snapshot("no_answer", "abc")["clock"]
        self.assertEqual(before["timestamps_ns"], after["timestamps_ns"])

    def test_bad_clock_echo_does_not_consume_the_outstanding_valid_probe(self):
        request = self.trace.prepare(protocol.ping_msg(probe=1))
        t1 = request["data"]["link_clock"][0]
        self.clock.now += 40
        answer = protocol.ping_msg(echo=1)
        answer["data"]["link_clock"] = [t1 + 1, t1 + 10, t1 + 20]
        self.trace.received(answer, counter=2)
        self.assertIsNone(self.trace.snapshot("no_answer", "abc")["clock"])
        answer["data"]["link_clock"][0] = t1
        self.trace.received(answer, counter=3)
        self.assertIsNotNone(self.trace.snapshot("no_answer", "abc")["clock"])

    def test_invalid_normal_ping_does_not_control_diagnostics(self):
        message = protocol.ping_msg(probe=-1)
        message["data"]["link_clock"] = [self.clock.now]
        message["data"]["link_fault"] = ["0123456789abcdef", "link_lost"]
        with mock.patch.object(link_trace, "dump_peer") as dump:
            self.trace.received(message, counter=1)
            dump.assert_not_called()
        self.assertEqual(self.trace.prepare(protocol.ping_msg(echo=-1))["data"], {"echo": -1})

    def test_malformed_fault_reason_is_ignored(self):
        for reason in ([], {}, None, True, 3, "unknown"):
            with self.subTest(reason=reason), mock.patch.object(link_trace, "dump_peer") as dump:
                message = protocol.ping_msg(probe=1)
                message["data"]["link_fault"] = ["0123456789abcdef", reason]
                self.trace.received(message)
                dump.assert_not_called()

    def test_receive_marks_syscall_start_end_and_platform_limit(self):
        sock = mock.Mock(spec=["recv"])
        def receive(size):
            self.clock.now += 12_000
            return b"data"
        sock.recv.side_effect = receive
        self.assertEqual(self.trace.recv(sock, 20), b"data")
        snapshot = self.trace.snapshot("link_lost", "abc")
        event = snapshot["events"][-1]
        self.assertEqual(event[1], "recv")
        self.assertEqual(event[-1], 12_000)
        self.assertIn("kernel_rx", snapshot["support"])

    def test_queue_sampling_is_rate_limited_and_unsupported_socket_is_safe(self):
        sock = mock.Mock(spec=["getsockopt"])
        sock.getsockopt.return_value = 37
        with mock.patch.object(link_trace.sys, "platform", "darwin"):
            self.assertEqual(self.trace.queue_depth(sock), 37)
            for _ in range(1000):
                self.trace.queue_depth(sock)
            self.assertEqual(sock.getsockopt.call_count, 1)
            self.clock.now += 100_000_001
            self.trace.queue_depth(sock)
            self.assertEqual(sock.getsockopt.call_count, 2)
        with mock.patch.object(link_trace.sys, "platform", "win32"):
            other = link_trace.LinkTrace("inbound", clock=self.clock)
            self.assertIsNone(other.queue_depth(sock))

    def test_real_tcp_socket_records_bytes_and_queue_without_changing_framing(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        sender = socket.create_connection(listener.getsockname())
        self.addCleanup(sender.close)
        receiver, _ = listener.accept()
        self.addCleanup(receiver.close)
        sender.sendall(protocol.legacy_frame({"type": "ping", "data": {}}))
        frame = protocol.recv_frame(receiver, trace=self.trace)
        self.assertEqual(json.loads(frame), {"type": "ping", "data": {}})
        depth = self.trace.queue_depth(sender)
        self.assertTrue(depth is None or depth >= 0)
        self.assertGreater(len(self.trace.events), 0)


@made_up_time.each_test
class FaultTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("_active", weakref.WeakSet()), ("_closed", deque(maxlen=16)),
                            ("_faults", OrderedDict()), ("_seen", OrderedDict()),
                            ("_last_dump", OrderedDict())):
            replacement = mock.patch.object(link_trace, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.peer = protocol.id_text(bytes([2]) * 16)
        self.clock = Clock()
        self.trace = link_trace.LinkTrace("outbound", clock=self.clock)
        self.trace.bind(self.peer, "aabbcc")
        self.addCleanup(self.trace.close)
        self.trace.event("tx_begin", {"type": "focus", "data": {}}, counter=2)

    def test_only_safety_faults_dump_and_fault_notice_is_deduplicated(self):
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "asked")
            log.assert_not_called()
            link_trace.dump_peer(self.peer, "no_answer")
            self.assertTrue(log.called)
            count = log.call_count
            notice = self.trace.prepare(protocol.ping_msg(probe=1))
            self.assertEqual(notice["data"]["link_fault"][1], "no_answer")
            self.trace.received(notice, counter=3)
            self.trace.received(notice, counter=4)
            self.assertEqual(log.call_count, count)

    def test_closed_connection_retains_evidence_for_peer_fault_after_reconnect(self):
        self.trace.close()
        current = link_trace.LinkTrace("inbound", clock=self.clock)
        current.bind(self.peer, "ddeeff")
        self.addCleanup(current.close)
        message = protocol.ping_msg(probe=8)
        message["data"]["link_fault"] = ["0123456789abcdef", "link_lost"]
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            current.received(message, counter=1)
        lines = "\n".join(call.args[1] for call in log.call_args_list)
        self.assertIn("aabbcc", lines)
        self.assertIn("ddeeff", lines)

    def test_tap_safety_reason_is_recorded_and_accepted_on_the_reverse_link(self):
        reverse = link_trace.LinkTrace("inbound", clock=self.clock)
        reverse.bind(self.peer, "reverse")
        self.addCleanup(reverse.close)
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "tap_unresponsive")
            self.assertTrue(log.called)
            notice = self.trace.prepare(protocol.ping_msg(probe=1))
            self.assertEqual(notice["data"]["link_fault"][1], "tap_unresponsive")
            self.assertEqual(self.trace.prepare(protocol.ping_msg())["data"], {},
                             "legacy empty pings must stay empty even after an incident")
            directions = {json.loads(call.args[1])["direction"] for call in log.call_args_list}
            self.assertEqual(directions, {"outbound", "inbound"})
        with mock.patch.object(link_trace, "dump_peer") as dump:
            reverse.received(notice)
            dump.assert_called_once_with(self.peer, "tap_unresponsive",
                                         fault=notice["data"]["link_fault"][0])

    def test_distinct_remote_faults_are_rate_limited_and_registry_memory_is_bounded(self):
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            for index in range(200):
                link_trace.dump_peer(self.peer, "no_answer", fault=f"{index:016x}")
            # A busy/malformed peer cannot turn every liveness frame into a ring dump.
            self.assertEqual(sum('"part":1,' in call.args[1] for call in log.call_args_list), 1)
        for index in range(100):
            trace = link_trace.LinkTrace("inbound", clock=self.clock)
            trace.bind(protocol.id_text((index + 10).to_bytes(16, "big")), str(index))
            trace.close()
        self.assertLessEqual(len(link_trace._closed), 16)

    def test_rate_limited_local_fault_does_not_advertise_an_incident_without_a_dump(self):
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "link_lost", fault="0123456789abcdef")
            count = log.call_count
            self.assertGreater(count, 0)
            link_trace.dump_peer(self.peer, "no_answer")
            self.assertEqual(log.call_count, count)
            self.assertNotIn("link_fault", self.trace.prepare(protocol.ping_msg(probe=1))["data"])

    def test_missing_retained_ring_emits_an_explicit_incident_record(self):
        peer = protocol.id_text(bytes([3]) * 16)
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(peer, "no_answer")
        record = json.loads(log.call_args.args[1])
        self.assertEqual(record["unavailable"], "no_retained_connection")
        self.assertEqual(record["reason"], "no_answer")
        self.assertIsNone(record["connection"])
        fresh = link_trace.LinkTrace("outbound", clock=self.clock)
        fresh.bind(peer, "new")
        self.addCleanup(fresh.close)
        notice = fresh.prepare(protocol.ping_msg(probe=1))["data"]["link_fault"]
        self.assertEqual(notice, [record["fault"], "no_answer"])

    def test_reconnect_churn_does_not_evict_the_older_live_reverse_connection(self):
        for index in range(7):
            self.clock.now += 1_000_000_000
            old = link_trace.LinkTrace("inbound", clock=self.clock)
            old.bind(self.peer, f"closed-{index}")
            old.close()
        current = link_trace.LinkTrace("inbound", clock=self.clock)
        current.bind(self.peer, "live-new")
        self.addCleanup(current.close)
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "link_lost")
        connections = {json.loads(call.args[1])["connection"] for call in log.call_args_list}
        self.assertIn("aabbcc", connections)
        self.assertIn("live-new", connections)
        self.assertLessEqual(len(connections), 4)


@made_up_time.each_test
class WindowsQueueTests(unittest.TestCase):
    def test_estats_reads_enabled_output_queue_with_correct_abi_and_endpoint(self):
        import ctypes
        link_trace._windows_queue_reader.cache_clear()
        self.addCleanup(link_trace._windows_queue_reader.cache_clear)
        sock = mock.Mock(spec=["getsockname", "getpeername"])
        sock.getsockname.return_value = ("127.0.0.1", 12345)
        sock.getpeername.return_value = ("127.0.0.2", 24820)
        enabled = [True]
        def query(row, kind, rw, version, rw_size, ros, ros_version, ros_size, rod, rod_version, rod_size):
            self.assertEqual(kind, 4)
            self.assertEqual(ctypes.sizeof(row._obj), 20)
            self.assertEqual(rod_size, 4 * ctypes.sizeof(ctypes.c_size_t))
            self.assertEqual(type(rod._obj).app.offset, 2 * ctypes.sizeof(ctypes.c_size_t))
            self.assertEqual(row._obj.local_port, socket.htons(12345))
            self.assertEqual(row._obj.remote_port, socket.htons(24820))
            self.assertEqual(row._obj.local, int.from_bytes(socket.inet_aton("127.0.0.1"), "little"))
            self.assertIsNone(ros)
            rw._obj.value = enabled[0]
            rod._obj.app = 456
            rod._obj.retx = 111
            return 0
        api = mock.Mock()
        api.GetPerTcpConnectionEStats.side_effect = query
        with mock.patch.object(ctypes, "WinDLL", return_value=api, create=True):
            read = link_trace._windows_queue_reader()
            self.assertEqual(read(sock), 567)
            enabled[0] = False
            with self.assertRaises(OSError):
                read(sock)
            self.assertFalse(api.SetPerTcpConnectionEStats.called)


@made_up_time.each_test
class LoopbackTraceTests(unittest.TestCase):
    def test_reconnect_publishes_its_new_recorder_before_callbacks_can_enqueue(self):
        from types import SimpleNamespace
        from core.tests.test_link import Side
        from core.tests.responder_harness import HERE
        class Observed(Exception):
            pass
        outbound = Side(None).link()
        self.addCleanup(outbound._close)
        old = outbound._timing
        def watch(_callback):
            self.assertTrue(outbound.live())
            self.assertIsNot(outbound._timing, old)
            raise Observed()
        outbound.beam_endpoint = SimpleNamespace(watch=watch, unwatch=mock.Mock())
        outbound._dialled_to, outbound._dialled_port = "127.0.0.1", 24820
        session = mock.Mock(spec=["revoke_media"])
        fields = {"session": session, "caps": [], "id": HERE, "name": "Peer", "platform": "windows", "accepts": True}
        with self.assertRaises(Observed):
            outbound._serve(mock.Mock(), fields)

    def connect(self):
        from core.tests.test_link import Side, machine_with_peer
        from core.tests.responder_harness import B, wait_for
        machine = machine_with_peer()
        self.addCleanup(machine.stop)
        outbound = Side(machine).link(reconnect_seconds=30)
        self.addCleanup(outbound.stop)
        outbound.start()
        self.assertTrue(wait_for(lambda: outbound.live() and B in machine.responder.links(), 5.0))
        inbound = machine.responder._links[B]
        self.assertTrue(wait_for(lambda: outbound._timing.trace._calibration is not None
                               and inbound.timing.trace._calibration is not None, 5.0))
        return machine, outbound, inbound

    def test_real_links_align_clock_exchange_and_authenticated_frame_counters(self):
        machine, outbound, inbound = self.connect()
        tx, rx = outbound._timing.trace, inbound.timing.trace
        self.assertNotEqual(tx.connection, "unavailable")
        self.assertEqual(tx.connection, rx.connection)
        self.assertEqual(tx.peer, protocol.id_text(inbound.own_id))
        self.assertEqual(rx.peer, protocol.id_text(inbound.peer_id))
        left = tx.snapshot("no_answer", "test")
        right = rx.snapshot("no_answer", "test")
        written = {event[3] for event in left["events"] if event[1] == "tx_done"}
        received = {event[3] for event in right["events"] if event[1] == "rx"}
        self.assertTrue(written & received)
        self.assertEqual(len(left["clock"]["timestamps_ns"]), 4)
        self.assertEqual(machine.injected(), [])

    def test_simulated_ack_stall_emits_a_bounded_dump_without_desktop_input(self):
        from core import receiver
        from core.tests.responder_harness import wait_for
        from core.tests.test_link import Side
        machine, outbound, inbound = self.connect()
        trace = outbound._timing.trace
        # The receiver still reads and answers pings, but deliberately stops input ACK progress.
        with mock.patch.object(link_trace.LOGGER, "info") as log:
            with mock.patch.object(receiver._Link, "dealt_with", return_value=None):
                for seq in range(1, 33):
                    self.assertTrue(outbound.send_input(protocol.mousemove_msg(1, 0)))
                    self.assertTrue(wait_for(lambda: outbound._written_seq >= seq, 1.0))
                self.assertTrue(wait_for(lambda: outbound.kind == "stalled", 5.0))
            self.assertEqual(outbound._written_seq, 32)
            self.assertFalse(outbound.live())
            self.assertEqual(machine.injected(), [])
            outbound.stop()
            # A new authenticated link carries the incident on its existing first probe.
            fresh = Side(machine).link(reconnect_seconds=30)
            self.addCleanup(fresh.stop)
            fresh.start()
            def records():
                return [json.loads(call.args[1]) for call in log.call_args_list
                        if call.args[0] == "link stall %s"]
            self.assertTrue(wait_for(lambda: any(row["connection"] == trace.connection
                                      and row["direction"] == "inbound"
                                      and row["part"] == row["parts"] for row in records()), 5.0))
        samples = {}
        for direction in ("outbound", "inbound"):
            fragments = [row for row in records() if row["connection"] == trace.connection
                         and row["direction"] == direction]
            sample = json.loads("".join(row["json"] for row in sorted(fragments, key=lambda row: row["part"])))
            self.assertEqual(sample["reason"], "link_lost")
            self.assertLess(len(json.dumps(sample)), link_trace.DUMP_BYTES)
            samples[direction] = sample
        self.assertEqual(samples["outbound"]["fault"], samples["inbound"]["fault"])
        deadline = next(event for event in samples["outbound"]["events"] if event[1] == "ack_deadline")
        self.assertEqual(deadline[4], 1)
        self.assertIsNone(deadline[3], "input sequence is not an authenticated frame counter")
        self.assertTrue(any(event[1] == "tx_done" and event[2] == "mousemove"
                            for event in samples["outbound"]["events"]))
        self.assertTrue(any(event[1] == "rx" and event[2] == "ping"
                            for event in samples["outbound"]["events"]))
        self.assertTrue(any(event[1] == "dispatch_done" and event[2] == "mousemove"
                            for event in samples["inbound"]["events"]))
        self.assertFalse(any(event[1] == "input_dealt" for event in samples["inbound"]["events"]))
        self.assertEqual(machine.injected(), [])
        destination = os.environ.get("PERFLAG2_SAMPLE")
        if destination:
            Path(destination).write_text(json.dumps(samples, indent=2) + "\n", encoding="utf-8")


@made_up_time.each_test
class AdapterTraceTests(unittest.TestCase):
    def test_tap_watchdog_dumps_after_releasing_input_with_its_actual_reason(self):
        import threading
        from types import SimpleNamespace
        from core.tests.app_methods import load_methods
        import math
        adapter = load_methods("mac_app/bridge.py", "KVMController",
                               ["_check_tap_watchdog", "_seconds_since_tap_input"],
                               {"TAP_HID_CLOCK_SLACK_SECONDS": .05, "TAP_HID_STALL_SECONDS": 2.0,
                                "TAP_HID_EVENT_LABELS": (("kCGEventMouseMoved", "mouse_moved"),),
                                "math": math})
        item = adapter()
        peer = protocol.id_text(bytes([2]) * 16)
        item.owner = SimpleNamespace(on=peer)
        item._owner_lock = threading.RLock()
        item.redirecting = True
        item.clock = lambda: 100.0
        item._last_tap_event_at = 90.0
        item._hid_unseen_since = 95.0
        item.logger = mock.Mock()
        item.event_tap = None
        item._check_away_allowed = lambda: None
        item._tap_enabled = lambda _tap: None
        item.quartz = SimpleNamespace(CGEventSourceSecondsSinceLastEventType=lambda *_args: 0.0,
                                     kCGEventSourceStateHIDSystemState=0, kCGAnyInputEventType=0)
        def release():
            item.redirecting = False
            item.owner.on = None
        item._return_local = release
        def dump(got_peer, reason):
            self.assertFalse(item.redirecting)
            self.assertEqual((got_peer, reason), (peer, "tap_unresponsive"))
        with mock.patch.object(link_trace, "dump_peer", side_effect=dump) as emitted:
            item._check_tap_watchdog()
            emitted.assert_called_once()

    def test_safety_dump_runs_after_each_platform_releases_input(self):
        from types import SimpleNamespace
        from core import owner
        from core.tests.test_crossing_diagnostics import CrossingDiagnosticsTests
        peer = protocol.id_text(bytes([2]) * 16)
        for platform in ("mac", "pc"):
            name = "_on_moved" if platform == "mac" else "_moved"
            item, _namespace = CrossingDiagnosticsTests().adapter(platform, (name,))
            released = []
            item._display_peer_visit = None
            item.beam_capture = SimpleNamespace(context=None)
            item._local_cleanup = lambda: released.append(True)
            item._pending_windows_key = None
            item._pin_point = None
            item._ignore_gate = SimpleNamespace(reset=mock.Mock())
            import threading
            item._lock = threading.RLock()
            item._arm_locked = mock.Mock()
            item._models = []
            item._report_redirecting = lambda _value: released.append(True)
            item._report_arrival = mock.Mock()
            item._arrive = mock.Mock()
            def dump(got_peer, reason):
                self.assertTrue(released, platform)
                self.assertEqual((got_peer, reason), (peer, "link_lost"))
            with mock.patch.object(link_trace, "dump_peer", side_effect=dump) as emitted:
                getattr(item, name)(owner.Moved(None, peer, "link_lost"))
                emitted.assert_called_once()


if __name__ == "__main__":
    unittest.main()
