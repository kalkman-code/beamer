import ast
from collections import OrderedDict, deque
import json
import logging
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

from core import audio_service, crash_log, link_trace, log_repeat, protocol
from core.tests.app_methods import load_methods

ROOT = Path(__file__).resolve().parents[2]


class _FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now


class AudioDropTraceCollapseTests(unittest.TestCase):
    def _service(self, obs_ref):
        adapter = SimpleNamespace(
            supported=True,
            snapshot=lambda active=True: dict(
                capture_available=True, playback_available=True, permission='ready',
                route=(), outputs=[], mic_capture_available=False, mic_playback_available=False,
                mic_permission='unavailable', mic_outputs=[], mic_inputs=[],
            ),
            set_outputs_changed=lambda _cb: None,
            close=lambda: None,
        )
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        service = audio_service.AudioService(platform='windows', adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        service.backend.hub = SimpleNamespace(
            streams={'peer-a': object()},
            observation=lambda: dict(obs_ref[0]),
            close=lambda: None,
        )
        return service

    def test_first_emits_immediately_and_repeats_collapse_with_worst_values(self):
        clock = _FakeClock(1000.0)
        obs = [dict(
            sources={'peer-a': dict(late=1, lost=0, missing=0, plc=0, buffer_holds=0, shed=0, silence=0, resets=0)},
            dropped=0, max_iteration_ms=10.5, render_late_ms=[2.5],
        )]
        service = self._service(obs)
        with mock.patch.object(audio_service.time, 'monotonic', side_effect=clock):
            with self.assertLogs('core.audio_service', level='WARNING') as first:
                service._trace_drop_counts()
            self.assertEqual(len(first.output), 1)
            first_data = json.loads(first.output[0].split('audio_drop_trace ', 1)[1])
            self.assertEqual(first_data['late_frames'], 1)
            self.assertNotIn('collapsed_updates', first_data)

            with self.assertNoLogs('core.audio_service', level='WARNING'):
                clock.now += 5.0
                obs[0] = dict(
                    sources={'peer-a': dict(late=2, lost=0, missing=0, plc=0, buffer_holds=1, shed=0, silence=0, resets=0)},
                    dropped=1, max_iteration_ms=42.25, render_late_ms=[18.75],
                )
                service._trace_drop_counts()
                clock.now += 10.0
                obs[0] = dict(
                    sources={'peer-a': dict(late=3, lost=0, missing=0, plc=0, buffer_holds=2, shed=0, silence=0, resets=0)},
                    dropped=1, max_iteration_ms=12.0, render_late_ms=[4.0],
                )
                service._trace_drop_counts()

            clock.now += audio_service.DROP_TRACE_INTERVAL
            with self.assertLogs('core.audio_service', level='WARNING') as summary:
                service._trace_drop_counts()
            self.assertEqual(len(summary.output), 1)
            data = json.loads(summary.output[0].split('audio_drop_trace ', 1)[1])
            self.assertEqual(data['collapsed_updates'], 2)
            self.assertEqual(data['late_frames'], 3)
            self.assertEqual(data['buffer_holds'], 2)
            self.assertEqual(data['max_iteration_ms'], 42.25)
            self.assertEqual(data['max_render_late_ms'], 18.75)
            self.assertNotIn('peer-a', summary.output[0])


    def _hub(self, state):
        return SimpleNamespace(
            streams={'peer-a': object()}, close=lambda: None,
            observation=lambda: dict(dropped=0, max_iteration_ms=1.0, render_late_ms=[], **state))

    def _traces(self, records, name='audio_drop_trace'):
        return [json.loads(line.split(name + ' ', 1)[1]) for line in records.output if name + ' ' in line]

    def test_running_totals_are_written_before_a_reconnected_source_restarts_them(self):
        clock = _FakeClock()
        state = dict(sources={'peer-a': dict(late=1)}, native_detail=dict(native_expired=1, queue_full=1))
        service = self._service([{}])
        service.backend.hub = self._hub(state)
        with mock.patch.object(audio_service.time, 'monotonic', side_effect=clock), \
                self.assertLogs('core.audio_service', level='WARNING') as captured:
            service._trace_drop_counts()
            clock.now += 5
            state.update(sources={'peer-a': dict(late=40, sequence_gaps=7, stalled=3)},
                         native_detail=dict(native_expired=9, queue_full=4))
            service._trace_drop_counts()
            clock.now += 5
            state['sources'] = {'peer-a': dict(late=0)}
            service._trace_drop_counts()
        traces = self._traces(captured)
        self.assertEqual(len(traces), 2)
        self.assertEqual((traces[1]['late_frames'], traces[1]['sequence_gap_frames'], traces[1]['stalled_frames']),
                         (40, 7, 3))
        self.assertEqual(traces[1]['native_expired_frames'], 9)
        self.assertEqual(traces[1]['native_output'], dict(native_expired=9, queue_full=4))

    def test_late_packets_that_fill_a_gap_stay_in_the_held_summary(self):
        clock = _FakeClock()
        state = dict(sources={'peer-a': dict(late=1)})
        service = self._service([{}])
        service.backend.hub = self._hub(state)
        with mock.patch.object(audio_service.time, 'monotonic', side_effect=clock), \
                self.assertLogs('core.audio_service', level='WARNING') as captured:
            for step in range(50):
                state['sources'] = {'peer-a': dict(late=1 + step, received=100 * step, sequence_gaps=step % 2)}
                service._trace_drop_counts()
                clock.now += 1
        self.assertEqual(len(self._traces(captured)), 1)

    def test_hub_switch_writes_the_held_totals_then_the_new_hub_at_once(self):
        clock = _FakeClock()
        first, second = (dict(sources={'peer-a': dict(late=1)}) for _ in range(2))
        service = self._service([{}])
        service.backend.hub = self._hub(first)
        with mock.patch.object(audio_service.time, 'monotonic', side_effect=clock), \
                self.assertLogs('core.audio_service', level='WARNING') as captured:
            service._trace_drop_counts()
            clock.now += 5
            first['sources'] = {'peer-a': dict(late=30)}
            service._trace_drop_counts()
            service.backend.switch_hub = self._hub(second)
            service._trace_drop_counts()
        self.assertEqual([trace['late_frames'] for trace in self._traces(captured)], [1, 30, 1])

    def test_quit_writes_held_receiver_and_sender_totals_even_when_teardown_fails(self):
        clock = _FakeClock()
        state = dict(sources={'peer-a': dict(late=1)})
        service = self._service([{}])
        service.backend.hub = self._hub(state)
        counts = dict(sent=10, dropped=1, bus_queue_drops=0)
        service.product.streams[('send', 'peer-a')] = SimpleNamespace(
            worker=SimpleNamespace(counters=lambda: dict(counts)), close=lambda: None)
        with mock.patch.object(audio_service.time, 'monotonic', side_effect=clock), \
                self.assertLogs('core.audio_service', level='WARNING') as captured:
            service._trace_drop_counts()
            clock.now += 5
            state['sources'] = {'peer-a': dict(late=25)}
            counts.update(sent=500, dropped=8, bus_queue_drops=6)
            service._trace_drop_counts()
            with mock.patch.object(service, '_invalidate', side_effect=RuntimeError('teardown failed')), \
                    self.assertRaisesRegex(RuntimeError, 'teardown failed'):
                service.close()
        service.product.streams.clear()
        self.assertEqual([trace['late_frames'] for trace in self._traces(captured)], [1, 25])
        sends = self._traces(captured, 'audio_send_trace')
        self.assertEqual(sends[1], dict(sent=500, dropped=8, bus_queue_drops=6, collapsed_updates=1))

    def test_each_sender_first_loss_is_immediate_and_a_stopped_sender_keeps_its_total(self):
        clock = _FakeClock()
        service = self._service([{}])
        service.backend.hub = None
        losses = {'peer-a': 1, 'peer-b': 0}

        def stream(peer):
            return SimpleNamespace(close=lambda: None, worker=SimpleNamespace(
                counters=lambda: dict(dropped=losses[peer])))

        for peer in losses:
            service.product.streams[('send', peer)] = stream(peer)
        self.addCleanup(service.product.streams.clear)
        with mock.patch.object(audio_service.time, 'monotonic', side_effect=clock), \
                self.assertLogs('core.audio_service', level='WARNING') as captured:
            service._trace_drop_counts()
            clock.now += 1
            losses['peer-b'] = 3
            service._trace_drop_counts()
            clock.now += 1
            losses['peer-a'] = 9
            service._trace_drop_counts()
            clock.now += 1
            del service.product.streams[('send', 'peer-a')]
            service._trace_drop_counts()
        self.assertEqual([trace['dropped'] for trace in self._traces(captured, 'audio_send_trace')], [1, 3, 9])
        self.assertNotIn('peer-', ''.join(captured.output))
        self.assertEqual(list(service._send_traces), [('send', 'peer-b')])


class LinkStallCollapseTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("_active", weakref.WeakSet()), ("_closed", deque(maxlen=16)),
                            ("_faults", OrderedDict()), ("_seen", OrderedDict()),
                            ("_last_dump", OrderedDict())):
            patcher = mock.patch.object(link_trace, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.peer = protocol.id_text(bytes([9]) * 16)

    def test_first_stall_dumps_full_and_repeats_emit_periodic_summary_with_worst_metrics(self):
        clock = _FakeClock(2000.0)
        trace = link_trace.LinkTrace("outbound", clock=lambda: int(clock.now * 1e9))
        trace.bind(self.peer, "conn-1")
        self.addCleanup(trace.close)
        trace._queue = 4096
        trace.event("recv", {"type": "ping", "data": {}}, began=int((clock.now - 0.05) * 1e9))

        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "no_answer")
            first_calls = [call.args for call in log.call_args_list]
            self.assertTrue(any(args[0] == "link stall %s" for args in first_calls))
            log.reset_mock()

            clock.now += link_trace.FAULT_SECONDS + 1.0
            trace._queue = 32768
            trace.event("recv", {"type": "ping", "data": {}}, began=int((clock.now - 0.25) * 1e9))
            link_trace.dump_peer(self.peer, "no_answer")
            log.assert_not_called()

            clock.now += link_trace.SUMMARY_REPORT_SECONDS
            trace._queue = 1024
            link_trace.dump_peer(self.peer, "no_answer")
            self.assertEqual(log.call_count, 1)
            fmt, raw = log.call_args.args
            self.assertEqual(fmt, "link stall summary %s")
            summary = json.loads(raw)
            self.assertEqual(summary["count"], 2)
            self.assertEqual(summary["reasons"], {"no_answer": 2})
            self.assertEqual(summary["worst_queue_bytes"], 32768)
            self.assertGreaterEqual(summary["worst_duration_ns"], 200_000_000)
            self.assertNotIn(self.peer, raw)
            log.reset_mock()

            clock.now += link_trace.DUMP_SUMMARY_SECONDS
            link_trace.dump_peer(self.peer, "no_answer")
            self.assertTrue(any(call.args[0] == "link stall %s" for call in log.call_args_list))

    def _summaries(self, log):
        return [json.loads(call.args[1]) for call in log.call_args_list if call.args[0] == "link stall summary %s"]

    def _bound(self, clock, peer=None):
        trace = link_trace.LinkTrace("outbound", clock=lambda: int(clock.now * 1e9))
        trace.bind(peer or self.peer, "conn-1")
        self.addCleanup(trace.close)
        return trace

    def test_repeated_notice_of_one_fault_is_counted_once(self):
        clock = _FakeClock()
        self._bound(clock)
        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "no_answer")
            for _ in range(20):
                clock.now += .1
                link_trace.dump_peer(self.peer, "no_answer", fault="0123456789abcdef")
            link_trace.flush_summaries()
        self.assertEqual([item["count"] for item in self._summaries(log)], [1])

    def test_held_summary_survives_expiry_and_the_next_full_dump(self):
        clock = _FakeClock()
        self._bound(clock)
        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            for gap in (0, 30, link_trace.DUMP_SUMMARY_SECONDS + 50):
                clock.now += gap
                link_trace.dump_peer(self.peer, "no_answer")
            self.assertEqual([item["count"] for item in self._summaries(log)], [1])

    def test_held_summary_survives_a_repeated_notice_after_the_window(self):
        clock = _FakeClock()
        self._bound(clock)
        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "no_answer")
            clock.now += link_trace.DUMP_SUMMARY_SECONDS - 90
            link_trace.dump_peer(self.peer, "no_answer")
            clock.now += 40
            link_trace.dump_peer(self.peer, "no_answer", fault="0123456789abcdef")
            clock.now += 51
            link_trace.dump_peer(self.peer, "no_answer", fault="0123456789abcdef")
            link_trace.flush_summaries()
        self.assertEqual([item["count"] for item in self._summaries(log)], [1, 1])

    def test_a_new_kind_of_stall_is_written_at_once(self):
        clock = _FakeClock()
        self._bound(clock)
        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "no_answer")
            fault = json.loads(log.call_args.args[1])["fault"]
            clock.now += 10
            link_trace.dump_peer(self.peer, "tap_unresponsive")
            [summary] = self._summaries(log)
            self.assertEqual((summary["reasons"], summary["fault"]), ({"tap_unresponsive": 1}, fault))
            clock.now += 10
            link_trace.dump_peer(self.peer, "tap_unresponsive")
            self.assertEqual(len(self._summaries(log)), 1)

    def test_worst_wait_excludes_the_stall_already_dumped(self):
        clock = _FakeClock()
        trace = self._bound(clock)
        trace.event("recv", began=int((clock.now - 9) * 1e9))
        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            link_trace.dump_peer(self.peer, "no_answer")
            clock.now += 20
            trace.event("recv", began=int((clock.now - .5) * 1e9))
            link_trace.dump_peer(self.peer, "no_answer")
            link_trace.flush_summaries()
        self.assertAlmostEqual(self._summaries(log)[0]["worst_duration_ns"], 5e8, delta=1e6)

    def test_many_peers_stay_bounded_and_no_held_summary_is_lost(self):
        clock = _FakeClock()
        with mock.patch.object(link_trace.time, "monotonic", side_effect=clock), \
                mock.patch.object(link_trace.LOGGER, "info") as log:
            peers = [protocol.id_text(index.to_bytes(16, "big")) for index in range(1, 201)]
            for peer in peers:
                link_trace.dump_peer(peer, "no_answer")
                link_trace.dump_peer(peer, "no_answer")
            self.assertLessEqual(len(link_trace._last_dump), 64)
            log_repeat.flush_all()
            summaries = self._summaries(log)
            self.assertEqual(sum(item["count"] for item in summaries), 200)
            log.reset_mock()
            log_repeat.flush_all()
            log.assert_not_called()


class MacTargetAndLocalActionCollapseTests(unittest.TestCase):
    def _target_log(self, clock, logger):
        cls = load_methods(
            "mac_app/file_drag_mac.py", "TargetLog",
            ["__init__", "targets", "held", "timed_out", "flush", "_repeated", "_write_due", "_write"],
            {"time": SimpleNamespace(monotonic=clock), "LOGGER": logger, "DRAG_END_WAIT_S": 2.0,
             "threading": threading, "log_repeat": log_repeat})
        cls.SUMMARY_SECONDS = 60.0
        return cls()

    def test_native_file_drag_targets_write_each_first_reason_then_collapse(self):
        clock = _FakeClock(3000.0)
        logger = mock.Mock()
        log = self._target_log(clock, logger)
        shown, hidden = (((0, 0), (2, 100), True),), (((0, 0), (2, 100), False),)
        log.targets("armed", shown)
        clock.now += 2.0
        log.targets("left-button-up", hidden)
        self.assertEqual([call.args[1:] for call in logger.info.call_args_list],
                         [("armed", shown), ("left-button-up", hidden)])
        logger.info.reset_mock()

        for _ in range(5):
            clock.now += 2.0
            log.targets("armed", shown * 2)
            log.targets("left-button-up", hidden)
        logger.info.assert_not_called()

        clock.now += 60.0
        log.targets("armed", shown)
        [call] = logger.info.call_args_list
        fmt, count, reasons, max_targets, held, timeouts, worst_wait, frames = call.args
        self.assertIn("Native file drag Mac targets summary:", fmt)
        self.assertEqual((count, reasons, max_targets), (11, "armed:6,left-button-up:5", 2))
        self.assertEqual((held, timeouts, worst_wait, frames), (0, 0, 0.0, shown))

    def test_native_file_drag_holds_and_timeouts_are_counted_and_flushed(self):
        clock = _FakeClock(0.0)
        logger = mock.Mock()
        log = self._target_log(clock, logger)
        log.held("handoff")
        log.timed_out(2.0)
        self.assertEqual(logger.info.call_count, 2)
        logger.info.reset_mock()
        log.held("handoff")
        log.timed_out(3.5)
        logger.info.assert_not_called()
        log_repeat.flush_all()
        self.assertEqual(logger.info.call_args.args[4:7], (1, 1, 3.5))
        log.flush()
        self.assertEqual(logger.info.call_count, 1)

    def _backend(self, clock, logger):
        cls = load_methods(
            "mac_app/local_actions_mac.py", "Backend",
            ["__init__", "_rate_limited_logger", "_log_blocked", "flush_blocked"],
            {"time": SimpleNamespace(monotonic=clock), "threading": threading, "log_repeat": log_repeat})
        cls.LOG_INTERVAL = 300.0
        return cls(SimpleNamespace(logger=logger))

    def test_local_action_blocked_keeps_first_and_summarises_repeat_counts(self):
        clock = _FakeClock(4000.0)
        logger = mock.Mock()
        backend = self._backend(clock, logger)
        backend.suspended = True
        message = "local action blocked: session is locked or suspended (suspended=%s)"
        backend._log_blocked("locked", message, True)
        logger.info.assert_called_once_with(message, True)
        logger.info.reset_mock()

        for _ in range(5):
            clock.now += 10.0
            backend._log_blocked("locked", message, True)
        logger.info.assert_not_called()

        clock.now += 300.0
        backend._log_blocked("locked", message, True)
        self.assertEqual(logger.info.call_count, 1)
        rendered = logger.info.call_args.args[0] % logger.info.call_args.args[1:]
        self.assertEqual(rendered, message % True + " (repeated=5 in 350s, suspended_count=5)")

    def test_local_action_repeats_are_written_when_beamer_quits(self):
        clock = _FakeClock(4000.0)
        logger = mock.Mock()
        backend = self._backend(clock, logger)
        for _ in range(4):
            backend._log_blocked("permission", "blocked")
        clock.now += 20
        logger.info.reset_mock()
        log_repeat.flush_all()
        rendered = logger.info.call_args.args[0] % logger.info.call_args.args[1:]
        self.assertIn("reason=permission repeated=3 in 20s", rendered)
        self.assertEqual(backend._suppressed, {})


class FlushAllTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(log_repeat, "_flushers", []))

    def test_a_failing_summary_is_logged_and_does_not_stop_the_others(self):
        written = []

        def fails():
            raise ValueError("synthetic")

        def works():
            written.append(True)

        log_repeat.register(fails)
        log_repeat.register(works)
        with self.assertLogs("Beamer", level="ERROR") as captured:
            log_repeat.flush_all()
        self.assertEqual(written, [True])
        self.assertIn("ValueError: synthetic", captured.output[0])

    def test_registration_does_not_keep_its_owner_alive(self):
        class Owner:
            def flush(self):
                pass

        for _ in range(100):
            log_repeat.register(Owner().flush)
        self.assertLessEqual(len(log_repeat._flushers), 1)

    def test_main_thread_crash_writes_held_summaries_before_the_handlers_flush(self):
        order = []

        def held():
            order.append("summary")

        log_repeat.register(held)
        logger = logging.Logger("crash-summary-test")
        handler = logging.NullHandler()
        handler.flush = lambda: order.append("handler")
        logger.addHandler(handler)
        self.enterContext(mock.patch.object(threading, "excepthook"))
        self.enterContext(mock.patch.object(sys, "excepthook", lambda *_args: None))
        with tempfile.TemporaryDirectory() as directory:
            crash_log.install(directory, logger, fatal_signals=False)
            sys.excepthook(ValueError, ValueError("synthetic"), None)
        self.assertEqual(order, ["summary", "handler"])


class LogDiskCapTests(unittest.TestCase):
    def _rotating_limits(self, relpath):
        tree = ast.parse((ROOT / relpath).read_text(encoding="utf-8"), filename=relpath)
        found = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "RotatingFileHandler":
                continue
            kw = {item.arg: ast.literal_eval(item.value) for item in node.keywords
                  if item.arg in ("maxBytes", "backupCount")}
            found.append((kw["maxBytes"], kw["backupCount"]))
        return found

    def test_mac_and_windows_beamer_log_caps_stay_at_or_under_10_mb(self):
        for relpath in ("mac_app/kvm_bridge_app.py", "win_app/kvm_bridge_win.py"):
            with self.subTest(path=relpath):
                limits = self._rotating_limits(relpath)
                self.assertEqual(len(limits), 1)
                max_bytes, backups = limits[0]
                total = max_bytes * (backups + 1)
                self.assertGreaterEqual(total, 8_000_000)
                self.assertLessEqual(total, 10_000_000)


if __name__ == "__main__":
    unittest.main()
