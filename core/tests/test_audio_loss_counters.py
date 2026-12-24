import json
import logging
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from core import audio_runtime, audio_service, audio_windows
from core.audio_engine import AudioMixer, MAX_PROGRAMME_QUEUE, OutputLead, SourceBusMixer
from core.audio_runtime import BusCapture, PlaybackHub, SendStream
from core.audio_service import AudioService
from core.audio_wire import AudioRateLimitError
from core.tests import waiting

SILENCE = bytes(1920)


class Decoder:
    def decode(self, payload):
        return SILENCE

    def encode(self, pcm):
        return b'opus'

    def close(self):
        pass


def frame(seq):
    return seq, seq * 480, seq + 1, b'opus'


def played(arrivals, until):
    mixer = AudioMixer(decoder_factory=Decoder)
    mixer.add_source('peer', delay=.040)
    pending = sorted(arrivals)
    for step in range(round(until * 500)):
        now = step * .002
        while pending and pending[0][0] <= now:
            mixer.push('peer', frame(pending.pop(0)[1]), now)
        mixer.render(now, max_lateness=.015)
    return mixer.stats('peer')


class ReceiverCountTests(unittest.TestCase):
    def test_a_stream_that_stops_is_counted_as_a_stall(self):
        stats = played([(seq * .01, seq) for seq in range(100)], 3)
        self.assertGreater(stats['missing'], 0)
        self.assertEqual(stats['stalled'], stats['missing'])

    def test_a_packet_missing_between_others_is_not_a_stall(self):
        stats = played([(seq * .01, seq) for seq in range(100) if seq != 50], .98)
        self.assertEqual(stats['missing'], 1)
        self.assertEqual(stats['stalled'], 0)

    def hub(self):
        self.enterContext(mock.patch('core.audio_engine.Opus', Decoder))
        player = SimpleNamespace(write_frame=lambda pcm, deadline: True, close=lambda: None)
        with mock.patch.object(audio_runtime, 'AudioMixer',
                               lambda **options: AudioMixer(decoder_factory=Decoder, **options)):
            hub = PlaybackHub(player, lambda peer: None, start=False)
        self.addCleanup(hub.close)
        return hub

    def arrive(self, order, rejected=0):
        hub = self.hub()
        frames, drained = queue.Queue(), threading.Event()
        for item in [ValueError('replayed')] * rejected + [frame(seq) for seq in order]:
            frames.put(item)

        def receive(sock):
            try:
                item = frames.get_nowait()
            except queue.Empty:
                drained.set()
                raise BlockingIOError from None
            if isinstance(item, ValueError):
                raise item
            return item

        channel = SimpleNamespace(receive=receive, revoke=lambda: None, epoch=1)
        hub.add('peer', channel, SimpleNamespace(close=lambda: None))
        hub.start()
        waiting.until(drained.is_set)
        published = hub._snapshot_at
        waiting.until(lambda: hub._snapshot_at > published)
        return hub.observation()['sources']['peer']

    def test_sequence_gaps_are_counted_on_arrival(self):
        self.assertEqual(self.arrive([5, 6, 9, 10])['sequence_gaps'], 2)

    def test_reordered_packets_are_not_a_gap(self):
        state = self.arrive([5, 7, 6, 8])
        self.assertEqual(state['sequence_gaps'], 0)

    def test_rejected_packets_are_counted_apart(self):
        state = self.arrive([5, 6], rejected=3)
        self.assertEqual((state['rejected'], state['sequence_gaps']), (3, 0))


class SenderCountTests(unittest.TestCase):
    def stream(self, outcomes, capture=None):
        outcomes = list(outcomes)
        finished = threading.Event()

        def send(*_):
            if not outcomes:
                finished.set()
                return
            outcome = outcomes.pop(0)
            if outcome is not None:
                raise outcome

        capture = capture or SimpleNamespace(
            read_frame=lambda timeout: (time.sleep(.001), (1, SILENCE))[1], close=lambda: None)
        channel = SimpleNamespace(kind='playback', send=send, revoke=lambda: None)
        self.enterContext(mock.patch.object(audio_runtime, 'Opus', Decoder))
        worker = SendStream(channel, SimpleNamespace(close=lambda: None), capture, lambda: None)
        self.addCleanup(worker.close)
        waiting.happened(finished)
        return worker

    def test_socket_and_rate_drops_are_separate(self):
        counts = self.stream([None, BlockingIOError(), AudioRateLimitError(), BlockingIOError()]).counters()
        self.assertEqual((counts['dropped'], counts['socket_blocked'], counts['rate_limited']), (3, 2, 1))

    def test_native_sender_counts_come_from_its_status(self):
        worker = SendStream.__new__(SendStream)
        worker.native_sender = object()
        worker.sent, worker.dropped, worker.capture = 200, 4, SimpleNamespace()
        self.assertEqual(worker.counters(), dict(sent=200, dropped=4, late_sends=0, max_capture_to_send_ms=0))
        worker.native_metrics = dict(late_frames=3, max_capture_to_send_ns=25_400_000)
        self.assertEqual(worker.counters(),
                         dict(sent=200, dropped=4, late_sends=3, max_capture_to_send_ms=25))

    def test_bus_queue_evictions_are_counted(self):
        bus = BusCapture('peer', maxsize=2)
        for index in range(5):
            bus.push_frame(index, SILENCE)
        self.assertEqual(bus.queue_drops(), dict(bus_queue_drops=3))

    def test_programme_evictions_survive_programme_removal(self):
        mixer = SourceBusMixer()
        mixer.add_input('app', 'peer')
        for _ in range(MAX_PROGRAMME_QUEUE + 2):
            mixer.push('app', SILENCE)
        for _ in range(MAX_PROGRAMME_QUEUE + 1):
            mixer.push('app', SILENCE, helper_id='helper')
        mixer.remove_input('app')
        self.assertEqual(mixer.dropped, 3)


class ServiceTraceTests(unittest.TestCase):
    def service(self):
        adapter = SimpleNamespace(supported=True, set_outputs_changed=lambda _: None, close=lambda: None,
            snapshot=lambda active=True: dict(capture_available=True, playback_available=True,
                permission='ready', route=(), outputs=[], mic_capture_available=False,
                mic_playback_available=False, mic_permission='unavailable', mic_outputs=[], mic_inputs=[]))
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        service = AudioService(platform='windows', adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        return service

    def trace(self, service, name):
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service._trace_drop_counts()
        line = next(item for item in captured.output if name + ' ' in item)
        self.assertNotIn('private-peer', line)
        return json.loads(line.split(name + ' ', 1)[1])

    def test_receiver_trace_names_each_kind_of_loss(self):
        service = self.service()
        output = dict(queue_full=4, past_deadline=0, expired=1, native_expired=2, native_underruns=1,
                      endpoint_capacity=2400, endpoint_padding=1900, max_loop_ms=81)
        service.backend.hub = SimpleNamespace(streams={'private-peer': object()}, close=lambda: None,
            observation=lambda: dict(dropped=4, max_iteration_ms=1., render_late_ms=[], native_detail=output,
                sources={'private-peer': dict(missing=9, stalled=6, sequence_gaps=3, rejected=2)}))
        trace = self.trace(service, 'audio_drop_trace')
        self.assertEqual(trace['stalled_frames'], 6)
        self.assertEqual(trace['sequence_gap_frames'], 3)
        self.assertEqual(trace['rejected_packets'], 2)
        self.assertEqual(trace['native_expired_frames'], 3)
        self.assertEqual(trace['native_output'], output)

    def test_sender_trace_reports_drops_once(self):
        service = self.service()
        counts = dict(sent=100, dropped=2, socket_blocked=2, rate_limited=0, bus_queue_drops=1)
        worker = SimpleNamespace(counters=lambda: dict(counts))
        service.product.streams[('send', 'private-peer')] = SimpleNamespace(worker=worker, close=lambda: None)
        self.addCleanup(service.product.streams.clear)
        self.assertEqual(self.trace(service, 'audio_send_trace'), counts)
        now = time.monotonic()
        self.enterContext(mock.patch.object(audio_service.time, 'monotonic',
                                            lambda: now + audio_service.DROP_TRACE_INTERVAL + 1))
        counts['sent'] = 200
        with self.assertNoLogs('core.audio_service', level='WARNING'):
            service._trace_drop_counts()
        counts['bus_queue_drops'] = 2
        self.assertEqual(self.trace(service, 'audio_send_trace')['bus_queue_drops'], 2)


class WindowsOutputCountTests(unittest.TestCase):
    def worker(self, programme):
        launch = subprocess.Popen

        def start(command, **options):
            options.pop('creationflags')
            return launch([sys.executable, '-u', '-c',
                           "import sys, time; sys.stdout.reconfigure(newline='\\n'); " + programme], **options)

        with mock.patch.object(audio_windows.subprocess, 'Popen', side_effect=start):
            worker = audio_windows.WindowsPlaybackWorker('helper.exe', 'endpoint')
        self.addCleanup(worker.close)
        return worker

    def until(self, check):
        waiting.until(check)

    def test_a_refused_record_keeps_the_endpoint_state(self):
        worker = self.worker("print('ready', flush=True); print('status 2400 1920 5 2 7 81', flush=True); time.sleep(20)")
        self.until(lambda: worker.playback_counters()['detail'].get('endpoint_capacity'))
        while worker.write_frame(SILENCE, time.monotonic_ns() + 59_000_000):
            pass
        worker.write_frame(SILENCE, time.monotonic_ns() - 1)
        detail = worker.playback_counters()['detail']
        self.assertGreaterEqual(detail['queue_full'], 1)
        self.assertEqual(detail['past_deadline'], 1)
        self.assertEqual((detail['endpoint_capacity'], detail['endpoint_padding']), (2400, 1920))
        self.assertEqual((detail['native_expired'], detail['native_underruns']), (5, 2))
        self.assertEqual((detail['max_hold_ms'], detail['max_loop_ms']), (7, 81))
        self.assertEqual(detail['drop_endpoint_padding'], 1920)
        self.assertEqual(detail['drop_endpoint_capacity'], 2400)
        self.assertIn('drop_expired', detail)

    def test_unreadable_status_does_not_stop_playback(self):
        worker = self.worker("print('ready', flush=True); print('status 24', flush=True); "
                             "print('status 2400 x 0 0 0 0', flush=True); "
                             "print('status 2400 480 0 0 0 1', flush=True); time.sleep(20)")
        self.until(lambda: worker.playback_counters()['detail'].get('endpoint_padding') == 480)
        self.assertTrue(worker.write_frame(SILENCE, time.monotonic_ns() + 30_000_000))

    def test_an_invalidated_device_is_one_plain_warning(self):
        failures = []
        for hresult, level in (('0x88890004', logging.WARNING), ('0x80070005', logging.ERROR)):
            with self.subTest(hresult=hresult):
                worker = self.worker("print('ready', flush=True); sys.stdin.buffer.read(1); "
                    "sys.stderr.write('{\"stage\":\"playback GetCurrentPadding\",\"hresult\":\"" + hresult
                    + "\"}\\n'); sys.exit(1)")
                with mock.patch.object(audio_runtime, 'AudioMixer',
                                       lambda **options: AudioMixer(decoder_factory=Decoder, **options)):
                    hub = PlaybackHub(worker, failures.append, start=False)
                self.addCleanup(hub.close)
                source = iter(range(10_000))
                channel = SimpleNamespace(receive=lambda sock: frame(next(source)), revoke=lambda: None, epoch=1)
                hub.add('peer', channel, SimpleNamespace(close=lambda: None))
                failures.clear()
                lead = OutputLead(audio_runtime.WINDOWS_PLAYBACK_LEAD, audio_runtime.WINDOWS_PLAYBACK_LEAD)
                with self.assertLogs('core.audio_runtime', level='WARNING') as captured, \
                        mock.patch.object(audio_runtime, '_output_lead', return_value=lead):
                    hub.start()
                    worker.process.stdin.write(b'x')
                    self.until(lambda: failures)
                self.assertEqual(failures, [None])
                self.assertEqual([record.levelno for record in captured.records], [level])
                self.assertEqual(captured.records[0].exc_info is None, level == logging.WARNING)

    def test_a_slowly_read_reason_still_names_the_invalidated_device(self):
        drain = audio_windows.WindowsPlaybackWorker._drain_stderr
        noticed = threading.Event()

        def late(worker):
            waiting.happened(noticed)
            time.sleep(.3)
            drain(worker)

        self.enterContext(mock.patch.object(audio_windows, 'HELPER_REASON_SECONDS', waiting.HANG_SECONDS, create=True))
        with mock.patch.object(audio_windows.WindowsPlaybackWorker, '_drain_stderr', late):
            worker = self.worker("print('ready', flush=True); sys.stdin.buffer.read(1); "
                "sys.stderr.write('{\"stage\":\"playback GetCurrentPadding\",\"hresult\":\"0x88890004\"}\\n'); sys.exit(1)")
        worker.process.stdin.write(b'x')
        waiting.ended(worker.process)
        noticed.set()
        with self.assertRaises(audio_windows.OutputInvalidatedError):
            worker.write_frame(SILENCE, time.monotonic_ns() + 30_000_000)


if __name__ == '__main__':
    unittest.main()
