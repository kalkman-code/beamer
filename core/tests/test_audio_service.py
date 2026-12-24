"""Authenticated synthetic control and UDP; no desktop settings or native capture."""

import json
import socket
import struct
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from core import audio_product, i18n, protocol
from core.audio_engine import AudioMixer
from core.tests import made_up_time
from core.tests.test_audio_security import pair, A, B

try:
    from core.audio_service import AudioService, DROP_TRACE_INTERVAL
except ImportError:
    AudioService = None
    DROP_TRACE_INTERVAL = 60.0


class Capture:
    def __init__(self):
        self.closed = False
        self.reads = 0
        self.next_frame = time.monotonic()

    def read_frame(self, timeout):
        self.reads += 1
        self.next_frame += .01
        time.sleep(max(0, self.next_frame - time.monotonic()))
        if self.closed:
            raise EOFError('closed')
        return time.monotonic_ns(), struct.pack('<960h', *([2000] * 960))

    def close(self):
        self.closed = True


class Player:
    def __init__(self):
        self.frames = []
        self.closed = False

    def write_frame(self, pcm, deadline):
        self.frames.append((pcm, deadline))

    def close(self):
        self.closed = True


class Adapter:
    def __init__(self):
        self.players = []
        self.captures = []
        self.selected = ()

    def snapshot(self):
        return dict(capture_available=True, playback_available=True, permission='ready',
                    route='pinned', outputs=[dict(id='phones', name='Headphones', available=True)])

    def set_sources(self, sources):
        self.selected = sources

    def capture(self, sources):
        worker = Capture()
        self.captures.append(worker)
        return worker

    def playback(self, output):
        if output != 'phones':
            raise ValueError('unknown output')
        player = Player()
        self.players.append(player)
        return player


class SyntheticCodec:
    def encode(self, pcm):
        return bytes(60)

    def decode(self, payload):
        return bytes(1920)

    def close(self):
        pass


class SyntheticMixer(AudioMixer):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('decoder_factory', SyntheticCodec)
        super().__init__(*args, **kwargs)


@made_up_time.each_test
class AudioServiceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic-test-codec'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def test_overview_snapshot_never_requests_device_or_source_discovery(self):
        service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        with service.lock:
            service._sources_at = 0
            service._sources_thread = None
            service._outputs_viewed_at = 123
            with mock.patch('core.audio_service.threading.Thread') as thread, \
                    mock.patch.object(service.events, 'put_nowait') as queued:
                snapshot = service.snapshot(discover=False)
            self.assertTrue(snapshot['status'])
            self.assertEqual(service._outputs_viewed_at, 123)
            thread.assert_not_called()
            queued.assert_not_called()

    def test_refused_offer_exposes_only_the_negotiated_reason(self):
        service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        from core.audio_service import Attachment
        ident = protocol.id_text(bytes([3]) * 16)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        session = SimpleNamespace(_media_revoked=False)
        link = Attachment(session, protocol.id_text(B), '127.0.0.1', lambda _message: True)
        service.configure(dict(destination=link.peer))
        link.pending[ident] = sock, {}, time.monotonic()
        service.links['link'] = link
        service._control('link', dict(type='audio_stop', stream=ident))
        self.assertEqual(link.pending, {})
        self.assertIn('did not accept audio', service.snapshot()['status'])
        self.assertIn('Audio page', service.snapshot()['status'])
        with mock.patch.object(service.adapter, 'snapshot') as snapshot, \
                mock.patch.object(service.events, 'put_nowait') as queued:
            tray = service.tray_snapshot()
        self.assertEqual(tray['refused'], link.peer)
        self.assertEqual(tray['refusal_reason'], '')
        self.assertEqual(tray['destinations'], {link.peer})
        snapshot.assert_not_called()
        queued.assert_not_called()
        second = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(second.close)
        link.pending[ident] = second, {}, time.monotonic()
        service._control('link', dict(type='audio_stop', stream=ident, reason='output_not_selected'))
        self.assertEqual(service.tray_snapshot()['refusal_reason'], 'output_not_selected')
        self.assertIn('no output is selected', service.snapshot()['status'])
        service.resume()
        self.assertFalse(service.tray_snapshot()['refused'])

    def test_only_losing_the_chosen_output_invalidates_on_device_changes(self):
        adapter = Adapter()
        outputs = [dict(id='phones', name='Headphones', available=True)]
        adapter.snapshot = lambda: dict(capture_available=True, playback_available=True, permission='ready',
                                        route=tuple(sorted(o['id'] for o in outputs)), outputs=list(outputs))
        service = AudioService(adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        service.configure(dict(enabled=True, output='phones', sources=[protocol.id_text(B)]))
        service.resume()
        generation = service._generation
        outputs.append(dict(id='tv', name='TV', available=True))
        service._refresh_snapshot(active=True)
        outputs.pop()
        service._refresh_snapshot(active=True)
        self.assertEqual(service._generation, generation)
        self.assertEqual(service._error, '')
        self.assertFalse(service.product._paused)
        outputs.clear()
        service._refresh_snapshot(active=True)
        self.assertGreater(service._generation, generation)
        self.assertTrue(service.product._paused)
        self.assertIn('saved Output device is unavailable', service.snapshot(discover=False)['status'])
        generation = service._generation
        outputs.append(dict(id='phones', name='Headphones', available=True))
        service._refresh_snapshot(active=True)
        self.assertEqual(service._generation, generation)
        self.assertEqual(service._error, '')

    def test_output_loss_reason_only_reaches_the_sender_of_the_affected_stream(self):
        from core.audio_service import Attachment
        service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        messages = []
        session = type('Session', (), {'_media_revoked': False})()
        link = Attachment(session, protocol.id_text(B), '127.0.0.1', messages.append,
                          peer_caps=frozenset(('audio_refusal_v1',)))
        send_id = protocol.id_text(bytes([3]) * 16)
        receive_id = protocol.id_text(bytes([4]) * 16)
        link.streams[send_id] = 'send', time.monotonic()
        link.streams[receive_id] = 'receive', time.monotonic()
        service._stop_link(link, reason='output_unavailable')
        self.assertNotIn('reason', next(message for message in messages if message['stream'] == send_id))
        self.assertEqual(next(message for message in messages if message['stream'] == receive_id)['reason'],
                         'output_unavailable')

    def test_peer_refusal_hold_clears_on_successful_receive_across_links(self):
        from core.audio_service import Attachment
        service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        peer = protocol.id_text(B)
        session = type('Session', (), {'_media_revoked': False})()
        service.links['one'] = Attachment(session, peer, '127.0.0.1', lambda _message: True)
        service.links['two'] = Attachment(session, peer, '127.0.0.1', lambda _message: True)
        service._hold_peer(peer, 'The destination refused audio.')
        service._clear_peer_hold(peer)
        self.assertEqual(service.links['one'].held, '')
        self.assertEqual(service.links['two'].held, '')
        self.assertNotIn(peer, service._peer_holds)

    def test_failed_capture_permission_is_visible_on_the_shared_page_snapshot(self):
        adapter = Adapter()
        adapter.request_permission = lambda: 'denied'
        service = AudioService(adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service.configure(dict(enabled=True, capture_consent=True,
                               destination=protocol.id_text(B)))
        service.select_sources(pids=(42,))
        self.assertFalse(service.request_capture_permission(confirmed=True))
        self.assertIn('permission was not granted', service.snapshot()['status'])
        adapter.last_error = 'Selected source has no Core Audio process object'
        self.assertFalse(service.request_capture_permission(confirmed=True))
        self.assertIn('not playing audio yet', service.snapshot()['status'])
        adapter.last_error = 'Capture clock device exposes physical inputs; microphone capture is refused'
        self.assertFalse(service.request_capture_permission(confirmed=True))
        self.assertIn('microphone input', service.snapshot()['status'])

    def test_ui_reads_stay_responsive_while_source_enumeration_waits(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        sources = [dict(id='123', name='Synthetic source', available=True)]

        class SlowAdapter(Adapter):
            def enumerate_sources(self):
                calls.append(threading.current_thread().name)
                started.set()
                release.wait(2)
                return sources

        service = AudioService(adapter=SlowAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        self.assertEqual(service.snapshot()['sources'], [])
        self.assertTrue(started.wait(1))
        with mock.patch.object(service.adapter, 'snapshot', side_effect=AssertionError('native UI read')):
            self.assertTrue(service.available)
            self.assertEqual(service.snapshot()['sources'], [])
        handled = threading.Event()
        with mock.patch.object(service, '_control', side_effect=lambda *_: handled.set()):
            service._enqueue(('control', 'synthetic', {}))
            self.assertTrue(handled.wait(.5), 'source discovery blocked audio controls')
        release.set()
        end = time.monotonic() + 1
        while time.monotonic() < end:
            state = service.snapshot()
            if state['sources']:
                break
            time.sleep(.01)
        self.assertEqual(state['sources'], sources)
        self.assertEqual(calls, ['audio-sources'])

    def test_settings_poll_uses_reusable_source_discovery_when_available(self):
        adapter = Adapter()
        rows = [dict(id='123', name='Active', available=True)]
        adapter.poll_sources = mock.Mock(return_value=rows)
        adapter.enumerate_sources = mock.Mock(side_effect=AssertionError('one-shot discovery'))
        service = AudioService(adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service._refresh_sources()
        self.assertEqual(service.snapshot(discover=False)['sources'], rows)
        adapter.poll_sources.assert_called_once_with()
        adapter.enumerate_sources.assert_not_called()

    def test_close_discards_pending_source_discovery_and_never_restarts_it(self):
        started, release = threading.Event(), threading.Event()

        class SlowAdapter(Adapter):
            def enumerate_sources(self):
                started.set()
                release.wait(2)
                return [dict(id='123', name='Synthetic source', available=True)]

        service = AudioService(adapter=SlowAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        service.snapshot()
        self.assertTrue(started.wait(1))
        closing = threading.Thread(target=service.close)
        closing.start()
        self.assertTrue(service.stop.wait(1))
        release.set()
        closing.join(1)
        self.assertFalse(closing.is_alive())
        self.assertEqual(service.snapshot()['sources'], [])
        self.assertIsNone(service._sources_thread)

    def test_drop_trace_logs_counts_and_timing_without_peer_identity(self):
        service = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        service.backend.hub = SimpleNamespace(
            lock=threading.RLock(), streams={}, stop=threading.Event(),
            close=lambda: None, dropped=2, max_iteration_ms=21.75,
            render_late_ms=[2.5, 4.0],
            mixer=SimpleNamespace(source_stats={
                'private-peer-id': dict(late=3, lost=1, shed=5, silence=2, resets=1,
                                         quality='degraded'),
            }),
        )
        hub = service.backend.hub
        hub.observation = lambda: dict(sources=hub.mixer.source_stats, dropped=hub.dropped,
            max_iteration_ms=hub.max_iteration_ms, render_late_ms=list(hub.render_late_ms))
        class ForbiddenLock:
            def __enter__(self):
                raise AssertionError('status or drop observer acquired playback lock')
        hub.lock = ForbiddenLock()

        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()

        line = next(line for line in captured.output if 'audio_drop_trace ' in line)
        trace = json.loads(line.split('audio_drop_trace ', 1)[1])
        self.assertEqual(trace['native_submission_drops'], 2)
        self.assertEqual(trace['late_frames'], 3)
        self.assertEqual(trace['shed_frames'], 5)
        self.assertEqual(trace['max_iteration_ms'], 21.75)
        self.assertNotIn('private-peer-id', line)

        service._drop_trace_at = time.monotonic() - DROP_TRACE_INTERVAL - 1
        service.backend.hub.mixer.source_stats = {
            'remaining-peer': dict(late=3, lost=1, shed=5, silence=2, resets=1,
                                  quality='degraded'),
        }
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()
        self.assertTrue(any('audio_drop_trace ' in item for item in captured.output))

        service._drop_trace_at = time.monotonic() - DROP_TRACE_INTERVAL - 1
        service.backend.hub.mixer.source_stats['remaining-peer']['late'] = 4
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()
        line = next(item for item in captured.output if 'audio_drop_trace ' in item)
        self.assertEqual(json.loads(line.split('audio_drop_trace ', 1)[1])['late_frames'], 4)

    def test_receiver_trace_reports_concealment_and_holds_without_loss(self):
        service = AudioService(platform='windows', adapter=Adapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        mixer = SyntheticMixer()
        self.addCleanup(mixer.close)
        mixer.add_source('synthetic-peer', delay=.040)
        mixer.push('synthetic-peer', (0, 0, 1, b'opus'), 0.)
        mixer.render(.04)
        mixer.render(.05)
        service.backend.hub = SimpleNamespace(
            lock=threading.RLock(), streams={}, stop=threading.Event(),
            close=lambda: None, dropped=0, max_iteration_ms=1., render_late_ms=[], mixer=mixer)
        hub = service.backend.hub
        hub.observation = lambda: dict(sources=hub.mixer.source_stats, dropped=hub.dropped,
            max_iteration_ms=hub.max_iteration_ms, render_late_ms=list(hub.render_late_ms))
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()
        trace = json.loads(captured.output[-1].split('audio_drop_trace ', 1)[1])
        self.assertEqual(trace.get('concealed_frames'), 1)
        self.assertEqual(trace.get('buffer_holds'), 1)
        self.assertEqual(trace.get('missing_frames'), 0)
        self.assertEqual(trace['lost_frames'], 0)
        self.assertNotIn('synthetic-peer', captured.output[-1])
        mixer.render(.06)
        service._drop_trace_at = time.monotonic() - DROP_TRACE_INTERVAL - 1
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()
        trace = json.loads(captured.output[-1].split('audio_drop_trace ', 1)[1])
        self.assertEqual(trace['buffer_holds'], 2)
        self.assertEqual(trace['concealed_frames'], 2)

    def test_repeated_renewal_preserves_workers_decoder_and_global_sequence(self):
        with mock.patch('core.audio_service.RENEW_SECONDS', .15):
            left, right, qa, qb, pump = self.connected_pair()
            pump(until=lambda: left.links['out'].streams)
            hub = right.backend.hub
            self.assertIsNotNone(hub)
            stream = next(iter(left.links['out'].streams))
            channel = left.links['out'].handles[stream]
            # Ten renewals take about two seconds at this interval (each one needs a loop tick
            # and a pump round trip), so the bound only guards against a stalled renewal.
            end = time.monotonic() + 10
            while channel.epoch < 10 and time.monotonic() < end:
                pump()
            self.assertGreaterEqual(channel.epoch, 10)
            self.assertIs(right.backend.hub, hub)
            self.assertEqual(len(left.adapter.captures), 1)
            self.assertEqual(len(right.adapter.players), 1)
            self.assertGreater(channel._sent, 50)
            self.assertEqual(hub.mixer.source_stats[protocol.id_text(A)]['resets'], 0)
            self.assertEqual(len(left.links['out'].handles), 1)
            self.assertFalse(left.links['out'].renewing)
            self.assertFalse(left._error)

    def test_renewal_reply_delayed_past_the_key_overlap_keeps_the_stream(self):
        # A receiver starved of CPU for a few seconds answered late; that
        # must not end a live stream while its current epoch is still valid.
        left, right, qa, qb, pump = self.connected_pair()
        pump(until=lambda: left.links['out'].streams)
        link = left.links['out']
        ident = next(iter(link.streams))
        channel = link.handles[ident]
        with left.lock:
            direction, _ = link.streams[ident]
            link.streams[ident] = direction, time.monotonic() - 45
            left._renew(link, time.monotonic())
        time.sleep(3)
        self.assertTrue(left.product.streams)
        pump()
        deadline = time.monotonic() + 1
        while channel.epoch < 2 and time.monotonic() < deadline:
            pump()
        self.assertEqual(channel.epoch, 2)
        self.assertTrue(left.product.streams)
        self.assertFalse(link.renewing)
        self.assertFalse(left._error)

    def test_renewal_is_not_dropped_while_another_reader_holds_admission(self):
        # The app reads one peer's controls on two links; a renewal arriving while the other
        # reader is inside handle() used to be dropped, which ends the stream once its reply is due.
        left, right, qa, qb, pump = self.connected_pair()
        pump(until=lambda: left.links['out'].streams)
        ident = next(iter(left.links['out'].streams))
        with left.lock:
            offer = left.links['out'].session.audio_renew(protocol.read_id(ident))
        held, release = threading.Event(), threading.Event()
        def other_reader():
            with right.admission_lock:
                held.set()
                release.wait(1)
        reader = threading.Thread(target=other_reader)
        reader.start()
        self.assertTrue(held.wait(1))
        threading.Timer(.2, release.set).start()
        try:
            self.assertTrue(right.handle('in', offer))
        finally:
            release.set()
            reader.join(1)

    def test_dropped_renewal_reply_stops_instead_of_reusing_old_key(self):
        self.enterContext(mock.patch('core.audio_wire.RENEW_REPLY_SECONDS', .5, create=True))
        left, right, qa, qb, pump = self.connected_pair()
        pump(until=lambda: left.links['out'].streams)
        link = left.links['out']
        ident = next(iter(link.streams))
        channel = link.handles[ident]
        with left.lock:
            direction, _ = link.streams[ident]
            link.streams[ident] = direction, time.monotonic() - 45
            left._renew(link, time.monotonic())
        deadline = time.monotonic() + 3
        while left.product.streams and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(left.product.streams)
        self.assertIsNone(channel._key)
        self.assertEqual(channel.epoch, 1)

    def test_stop_during_renewal_cannot_be_undone_by_queued_acceptance(self):
        left, right, qa, qb, pump = self.connected_pair()
        pump(until=lambda: left.links['out'].streams)
        link = left.links['out']
        ident = next(iter(link.streams))
        with left.lock:
            direction, _ = link.streams[ident]
            link.streams[ident] = direction, time.monotonic() - 45
            left._renew(link, time.monotonic())
        left.configure(dict(left.raw, send_muted=True), [])
        pump()
        self.assertFalse(left.product.streams)
        self.assertTrue(all(channel._key is None for channel in link.handles.values()))

    def make_service(self, **kwargs):
        self.assertIsNotNone(AudioService, 'missing production audio dispatcher')
        service = AudioService(adapter=kwargs.pop('adapter', Adapter()), feature_enabled=True, **kwargs)
        self.addCleanup(service.close)
        return service

    def test_audio_stop_reason_is_a_bounded_allowlisted_extension(self):
        stop = dict(type='audio_stop', version=1, stream=protocol.id_text(A), sequence=1)
        self.assertIsNone(protocol.read_audio_stop(stop))
        self.assertTrue(AudioService._valid(stop))
        refusal = dict(stop, reason='output_unavailable')
        self.assertEqual(protocol.read_audio_stop(refusal), 'output_unavailable')
        self.assertTrue(AudioService._valid(refusal))
        for invalid in (dict(stop, reason='native exception: device id 123'),
                        dict(stop, reason='output_unavailable', device='private-id'),
                        dict(stop, sequence=2**32 + 1)):
            with self.subTest(invalid=invalid):
                with self.assertRaises(protocol.ProtocolError):
                    protocol.read_audio_stop(invalid)
                self.assertFalse(AudioService._valid(invalid))

    def settings(self, destination='', sources=()):
        return dict(enabled=True, capture_consent=True, muted=False, output='phones',
                    destination=destination, sources=list(sources))

    def connected_pair(self, left_adapter=None, right_adapter=None, *, right_platform='macos'):
        left = self.make_service(**({'adapter': left_adapter} if left_adapter is not None else {}))
        right = self.make_service(platform=right_platform, **({'adapter': right_adapter} if right_adapter is not None else {}))
        a, b = pair()
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        qa, qb = [], []
        left.attach('out', a, protocol.id_text(B), '127.0.0.1', ['audio_follow_v1'], lambda m: qb.append(m) or True)
        right.attach('in', b, protocol.id_text(A), '127.0.0.1', ['audio_follow_v1'], lambda m: qa.append(m) or True)
        right.configure(self.settings(sources=[protocol.id_text(A)]), [])
        left.select_sources(pids=(123,))
        left.configure(self.settings(destination=protocol.id_text(B)), [])
        left.resume()
        right.resume()
        deadline = time.monotonic() + 1
        while not qb and time.monotonic() < deadline:
            time.sleep(.002)
        def pump(until=None):
            # A 100 ms quiet window alone ends early when a loaded host delays the
            # service's reply, so a test that needs the handshake done names it.
            quiet = time.monotonic() + .1
            deadline = time.monotonic() + 5
            while time.monotonic() < quiet or (
                    until is not None and not until() and time.monotonic() < deadline):
                while qb:
                    right.handle('in', b.open(a.seal(qb.pop(0))[4:]))
                    quiet = time.monotonic() + .1
                while qa:
                    left.handle('out', a.open(b.seal(qa.pop(0))[4:]))
                    quiet = time.monotonic() + .1
                time.sleep(.002)
        return left, right, qa, qb, pump

    def test_reason_code_from_a_peer_without_the_extension_is_refused(self):
        _left, right, _qa, _qb, _pump = self.connected_pair()
        message = dict(type='audio_stop', version=1, stream=protocol.id_text(A),
                       sequence=1, reason='output_unavailable')
        self.assertFalse(right.links['in'].refusal_capable)
        self.assertFalse(right.handle('in', message))
        message.pop('reason')
        self.assertTrue(right.handle('in', message))

    def test_windows_resume_waits_for_output_open_and_tries_current_default(self):
        tv = 'LGCX (NVIDIA High Definition Audio)'
        entered, release = threading.Event(), threading.Event()

        class UnavailableOutput(Adapter):
            def __init__(self):
                super().__init__()
                self.opens = []
                self.block = False
                self.allow_default = False

            def snapshot(self):
                state = super().snapshot()
                state['outputs'].append(dict(id='tv', name=tv, available=True))
                state['default_output'] = 'phones'
                return state

            def playback(self, output):
                self.opens.append(output)
                if self.block and output == 'tv':
                    entered.set()
                    release.wait(3)
                if output == 'tv' or not self.allow_default:
                    raise OSError('Simulated WASAPI endpoint open failure')
                return super().playback(output)

        adapter = UnavailableOutput()
        left, right, _, _, pump = self.connected_pair(right_adapter=adapter, right_platform='windows')
        self.addCleanup(release.set)
        right.configure(dict(right.raw, output='tv'))
        pump(until=lambda: right.tray_snapshot()['fault'])
        self.assertTrue(right.tray_snapshot()['fault'])
        first_status = right.snapshot(discover=False)['status']
        adapter.block = True
        right.resume()
        left.resume()
        pump(until=entered.is_set)
        self.assertTrue(entered.is_set())
        self.assertEqual(right.snapshot(discover=False)['status'], 'Starting…',
                         f'Output failure disappeared during a blocked retry: {first_status}')
        release.set()
        pump(until=lambda: right.tray_snapshot()['fault'])
        self.assertIn(tv, right.snapshot(discover=False)['status'])
        self.assertEqual(adapter.opens, ['tv', 'phones', 'tv', 'phones'])

        adapter.allow_default = True
        right.resume()
        left.resume()
        pump(until=lambda: bool(adapter.players and adapter.players[0].frames))
        self.assertTrue(adapter.players[0].frames)
        self.assertFalse(right.tray_snapshot()['fault'])
        fallback_status = right.snapshot(discover=False)['status']
        self.assertIn(tv, fallback_status)
        self.assertIn('Headphones', fallback_status)
        self.assertEqual(right.raw['output'], 'tv')
        self.assertEqual(adapter.opens[-2:], ['tv', 'phones'])

    def test_changing_output_during_live_receive_pauses_until_resume(self):
        class TwoOutputs(Adapter):
            def snapshot(self):
                state = super().snapshot()
                state['outputs'] = state['outputs'] + [dict(id='phones2', name='Headphones 2', available=True)]
                return state
            def playback(self, output):
                player = Player()
                self.players.append(player)
                return player
        left, right, qa, qb, pump = self.connected_pair(right_adapter=TwoOutputs())
        pump()
        self.assertIn(('receive', protocol.id_text(A)), right.product.streams)
        right.configure(dict(right.raw, output='phones2'), [])
        self.assertEqual(right.product.streams, {})
        self.assertTrue(right.product._paused)

    def test_changing_destination_during_live_send_pauses_before_reoffering(self):
        left, right, qa, qb, pump = self.connected_pair()
        pump()
        self.assertIn(('send', protocol.id_text(B)), left.product.streams)
        left.configure(dict(left.raw, destination=''), [])
        left.configure(dict(left.raw, destination=protocol.id_text(B)), [])
        time.sleep(.2)
        self.assertTrue(left.product._paused)
        self.assertFalse(any(link.pending for link in left.links.values()))

    def test_disabled_service_never_enumerates_or_opens_audio(self):
        self.assertIsNotNone(AudioService, 'missing production audio dispatcher')
        class Forbidden:
            def snapshot(self):
                raise AssertionError('off switch touched native adapter')
        with mock.patch('core.audio_service.library_path', side_effect=AssertionError('off switch resolved Opus')):
            service = AudioService(adapter=Forbidden(), feature_enabled=False)
        self.addCleanup(service.close)
        service.configure(self.settings(), [])
        self.assertFalse(service.available)
        self.assertEqual(service.snapshot()['outputs'], [])

    def test_missing_codec_does_not_advertise_attach_or_start_native_audio(self):
        adapter = mock.Mock()
        with mock.patch('core.audio_service.library_path', return_value=None):
            service = self.make_service(adapter=adapter)
        service.configure(self.settings(destination=protocol.id_text(B)), [])
        a, _b = pair()
        a.bind_media_peer(A, B)
        self.assertFalse(service.available)
        self.assertFalse(service.attach('out', a, protocol.id_text(B), '127.0.0.1',
                                        ['audio_follow_v1'], lambda message: True))
        self.assertFalse(service.select_sources(pids=(123,)))
        self.assertFalse(service.request_capture_permission(confirmed=True))
        self.assertEqual(service.snapshot()['status'], 'Beamer is missing a part it needs to share sound. Reinstall Beamer on this computer.')
        self.assertIsNone(service.thread)
        adapter.snapshot.assert_not_called()
        adapter.capture.assert_not_called()
        adapter.playback.assert_not_called()

    def test_output_fallback_takes_priority_over_playback_quality(self):
        service = self.make_service(platform='windows')
        hub = mock.Mock()
        hub.observation.return_value = dict(sources={'left': dict(quality='degraded')})
        with service.lock, mock.patch.object(service.backend, 'hub', hub), \
                mock.patch.object(service, '_trace_drop_counts'), \
                mock.patch.dict(service.product.streams, {('receive', 'left'): mock.Mock()}):
            service._fallback_output = ('TV', 'Headphones')
            view = service.snapshot(discover=False)
            self.assertEqual(view['quality'], 'degraded')
            self.assertTrue(view['output_status'])
            self.assertIn('TV', view['status'])
            self.assertIn('Headphones', view['status'])

            service._fallback_output = None
            view = service.snapshot(discover=False)
            self.assertFalse(view['output_status'])
            self.assertEqual(view['status'], 'Audio is breaking up. Check the connection.')

    def test_snapshot_translates_raw_diagnostics_once_and_preserves_product_status(self):
        adapter = mock.Mock()
        missing = 'Beamer is missing a part it needs to share sound. Reinstall Beamer on this computer.'
        failed = "Audio is busy. Resume audio to try again."
        with mock.patch('core.audio_service.library_path', return_value=None), \
                mock.patch.object(i18n, '_translations', i18n.load('qps')), \
                mock.patch('core.audio_service.tr', wraps=i18n.tr) as translate:
            service = AudioService(platform='linux', adapter=adapter, feature_enabled=True)
            self.addCleanup(service.close)
            self.assertEqual(service._unavailable_reason, missing)
            self.assertEqual(service.snapshot()['status'], i18n.tr(missing))
            translate.assert_called_once_with(missing)
            service._unavailable_reason = ''
            service._error = failed
            translate.reset_mock()
            self.assertEqual(service.snapshot()['status'], i18n.tr(failed))
            self.assertEqual(service._error, failed)
            translate.assert_called_once_with(failed)
            service._error = ''
            translate.reset_mock()
            self.assertEqual(service.snapshot()['status'], service.product.status)
            translate.assert_not_called()
            self.assertIsNone(service.thread)
            adapter.snapshot.assert_not_called()

    def test_flatpak_without_scoped_pipewire_remote_stays_unavailable(self):
        # An empty runtime dir keeps a Linux host's own pipewire-0 socket out of the sandbox check.
        with tempfile.TemporaryDirectory() as runtime_dir, mock.patch.dict('os.environ', {
                'FLATPAK_ID': 'synthetic.audio.test', 'PIPEWIRE_REMOTE': '',
                'PIPEWIRE_RUNTIME_DIR': runtime_dir, 'XDG_RUNTIME_DIR': runtime_dir}):
            service = AudioService(platform='linux', feature_enabled=True)
        self.addCleanup(service.close)
        self.assertFalse(service.available)
        self.assertIn('unavailable in Flatpak', service.snapshot()['status'])
        self.assertFalse(service.product.streams)

    def test_encrypted_offer_accept_drives_real_udp_and_mixer_then_mute_revokes(self):
        left, right, qa, qb, pump = self.connected_pair()
        pump()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and (not right.adapter.players or not right.adapter.players[0].frames
                                               or not right.tray_snapshot()['receiving']):
            time.sleep(.01)
        self.assertTrue(right.adapter.players, right.snapshot())
        self.assertGreater(len(right.adapter.players[0].frames), 0)
        self.assertEqual(left.tray_snapshot()['sending'], protocol.id_text(B))
        self.assertEqual(right.tray_snapshot()['receiving'], (protocol.id_text(A),))
        worker = left.adapter.captures[0]
        left.configure(dict(left.product.settings, send_muted=True), [])
        pump()
        self.assertTrue(worker.closed)
        self.assertFalse(left.product.streams)
        self.assertFalse(right.product.streams)
        self.assertFalse(left.tray_snapshot()['sending'])
        self.assertFalse(right.tray_snapshot()['receiving'])

    def test_failed_stop_notification_does_not_leave_capture_worker_running(self):
        left, right, _qa, _qb, pump = self.connected_pair()
        self.addCleanup(right.close)
        pump()
        self.assertTrue(left.adapter.captures)
        worker = left.adapter.captures[0]
        left.links['out'].post = lambda _message: (_ for _ in ()).throw(OSError('link closed'))

        left.close()

        self.assertTrue(worker.closed)
        self.assertFalse(left.product.streams)

    def test_receiver_grant_and_explicit_selected_process_are_required(self):
        left, right, qa, qb, pump = self.connected_pair()
        right.configure(self.settings(), [])
        pump()
        self.assertEqual(left.adapter.captures, [])
        self.assertEqual(right.adapter.players, [])
        self.assertFalse(right.product.streams)

    def test_controls_refuse_extra_keys_replayed_stops_and_foreign_link(self):
        left, right, qa, qb, pump = self.connected_pair()
        offer = dict(qb[0])
        self.assertFalse(right.handle('in', dict(offer, host='8.8.8.8')))
        self.assertFalse(right.handle('foreign', offer))
        pump()
        stop = dict(type='audio_stop', version=1, stream=offer['stream'], sequence=1)
        self.assertTrue(right.handle('in', stop))
        self.assertFalse(right.handle('in', stop))
        self.assertFalse(right.handle('in', offer))

    def test_disconnect_cancels_pending_offer_and_never_starts_capture(self):
        left, right, qa, qb, pump = self.connected_pair()
        left.detach('out')
        pump()
        self.assertEqual(left.adapter.captures, [])
        self.assertFalse(left.product.streams)

    def test_mute_and_input_admission_do_not_wait_for_blocked_capture_start(self):
        class BlockingCapture(Adapter):
            def __init__(self):
                super().__init__()
                self.entered, self.release = threading.Event(), threading.Event()

            def capture(self, sources):
                self.entered.set()
                if not self.release.wait(3):
                    raise TimeoutError('synthetic native startup was not released')
                return super().capture(sources)

        adapter = BlockingCapture()
        self.addCleanup(adapter.release.set)
        left, right, _qa, _qb, pump = self.connected_pair(left_adapter=adapter)
        pump()
        self.assertTrue(adapter.entered.wait(1), 'capture startup was not reached')
        ident = next(iter(left.links['out'].handles))
        began = time.monotonic()
        self.assertTrue(left.handle('out', dict(type='audio_stop', version=1, stream=ident, sequence=1)))
        left.configure(dict(left.raw, send_muted=True), [])
        self.assertLess(time.monotonic() - began, .2)
        self.assertIsNone(left.links['out'].handles[ident]._key)
        adapter.release.set()
        deadline = time.monotonic() + 1
        while (not adapter.captures or not adapter.captures[0].closed) and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertTrue(adapter.captures and adapter.captures[0].closed)
        self.assertEqual(adapter.captures[0].reads, 0)
        self.assertFalse(left.product.streams)
        self.assertFalse(any(player.frames for player in right.adapter.players))

    def test_source_revocation_does_not_wait_for_blocked_native_output(self):
        class BlockingPlayback(Adapter):
            def __init__(self):
                super().__init__()
                self.entered, self.release = threading.Event(), threading.Event()

            def playback(self, output):
                self.entered.set()
                if not self.release.wait(3):
                    raise TimeoutError('synthetic native startup was not released')
                return super().playback(output)

        adapter = BlockingPlayback()
        self.addCleanup(adapter.release.set)
        left, right, _qa, _qb, pump = self.connected_pair(right_adapter=adapter)
        pump()
        self.assertTrue(adapter.entered.wait(1), 'playback startup was not reached')
        began = time.monotonic()
        right.configure(self.settings(), [])
        self.assertLess(time.monotonic() - began, .2)
        self.assertTrue(all(channel._key is None for channel in right.links['in'].handles.values()))
        adapter.release.set()
        deadline = time.monotonic() + 1
        while (not adapter.players or not adapter.players[0].closed) and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertTrue(adapter.players and adapter.players[0].closed)
        self.assertFalse(right.product.streams)
        self.assertFalse(adapter.players[0].frames)
        self.assertFalse(left.adapter.captures)

    def test_receiver_allows_bounded_native_capture_startup_before_first_frame(self):
        class SlowCapture(Adapter):
            def capture(self, sources):
                time.sleep(.9)
                return super().capture(sources)

        class SlowPlayer(Player):
            def write_frame(self, pcm, deadline):
                time.sleep(.002)
                super().write_frame(pcm, deadline)

        left, right, _qa, _qb, pump = self.connected_pair(left_adapter=SlowCapture())
        self.enterContext(mock.patch(f'{__name__}.Player', SlowPlayer))
        pump()
        deadline = time.monotonic() + 2
        while (not right.adapter.players or not right.adapter.players[0].frames) and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(right.adapter.players and right.adapter.players[0].frames)
        hub = right.backend.hub
        self.assertGreater(hub.submitted, 0)
        self.assertTrue(hub.submissions)
        self.assertTrue(hub.render_late_ms)
        self.assertGreaterEqual(hub.max_iteration_ms, 1)
        self.assertTrue(all(submitted >= captured for submitted, captured in hub.submissions))
        self.assertTrue(left.product.streams)

    def test_receiver_startup_deadline_is_not_extended_by_invalid_udp(self):
        class SlowCapture(Adapter):
            def capture(self, sources):
                time.sleep(.6)
                return super().capture(sources)

        with mock.patch('core.audio_runtime.STARTUP_SECONDS', .25):
            left, right, _qa, _qb, pump = self.connected_pair(left_adapter=SlowCapture())
            pump()
            hub = right.backend.hub
            self.assertIsNotNone(hub)
            stream = next(iter(hub.streams.values()))
            target = ('127.0.0.1', stream.sock.getsockname()[1])
            attempts = 0
            deadline = time.monotonic() + .3
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as noise:
                while right.product.streams and time.monotonic() < deadline:
                    noise.sendto(b'invalid', target)
                    attempts += 1
                    time.sleep(.005)
            self.assertGreater(attempts, 0)
            self.assertFalse(right.product.streams)
            self.assertFalse(any(player.frames for player in right.adapter.players))

    def test_local_mute_emits_mute_without_changing_receiver_preferences(self):
        left, right, _qa, qb, _pump = self.connected_pair()
        original = dict(right.raw)
        left.configure(dict(left.raw, send_muted=True), [])
        messages = list(qb)
        self.assertTrue(any(message['type'] == 'audio_mute' for message in messages))
        for message in messages:
            right.handle('in', message)
        time.sleep(.05)
        self.assertEqual(right.raw, original)

    def test_unrelated_mutes_keep_authenticated_udp_workers_and_renewal_alive(self):
        left, right, _qa, _qb, pump = self.connected_pair()
        pump()
        sender = next(iter(left.product.streams.values()))
        receiver = next(iter(right.product.streams.values()))
        channel = sender.channel
        captures, players = len(left.adapter.captures), len(right.adapter.players)
        left.configure(dict(left.raw, playback_muted=True))
        right.configure(dict(right.raw, send_muted=True))
        pump()
        self.assertIs(next(iter(left.product.streams.values())), sender)
        self.assertIs(next(iter(right.product.streams.values())), receiver)
        self.assertFalse(left.adapter.captures[0].closed)
        self.assertFalse(right.adapter.players[0].closed)
        before = len(right.adapter.players[0].frames)
        time.sleep(.06)
        self.assertGreater(len(right.adapter.players[0].frames), before)
        with left.lock:
            ident, (direction, _) = next(iter(left.links['out'].streams.items()))
            left.links['out'].streams[ident] = direction, time.monotonic() - 46
            left._renew(left.links['out'], time.monotonic())
        pump()
        self.assertIs(sender.channel, channel)
        self.assertFalse(left.links['out'].renewing)
        self.assertEqual(len(left.adapter.captures), captures)
        self.assertEqual(len(right.adapter.players), players)

    def test_incoming_mute_preserves_pending_outbound_negotiation(self):
        left, right, _qa, _qb, pump = self.connected_pair()
        pending = dict(left.links['out'].pending)
        self.assertTrue(pending)
        left.configure(dict(left.raw, playback_muted=True))
        self.assertEqual(left.links['out'].pending, pending)
        pump()
        self.assertTrue(left.product.streams)
        self.assertTrue(right.product.streams)

    def test_outgoing_mute_rejects_a_delayed_acceptance_without_starting_capture(self):
        left, right, qa, qb, pump = self.connected_pair()
        offer = qb.pop(0)
        # Let the receiver accept the offer, but hold its authenticated reply in transit.
        a, b = left.links['out'].session, right.links['in'].session
        self.assertTrue(right.handle('in', b.open(a.seal(offer)[4:])))
        deadline = time.monotonic() + 1
        while not qa and time.monotonic() < deadline:
            time.sleep(.002)
        self.assertTrue(qa)
        self.assertTrue(right.product.streams)
        left.configure(dict(left.raw, send_muted=True))
        self.assertFalse(left.links['out'].pending)
        pump()
        self.assertEqual(left.adapter.captures, [])
        self.assertFalse(left.product.streams)
        self.assertFalse(right.product.streams)

    def test_playback_mute_stops_receive_without_changing_remote_settings(self):
        left, right, _qa, _qb, pump = self.connected_pair()
        pump()
        original = dict(left.raw)
        receiver = next(iter(right.product.streams.values()))
        right.configure(dict(right.raw, playback_muted=True))
        self.assertIsNone(receiver.channel._key)
        self.assertFalse(right.product.streams)
        pump()
        self.assertFalse(left.product.streams)
        self.assertEqual(left.raw, original)
        right.configure(dict(right.raw, playback_muted=False))
        left.resume()
        pump()
        self.assertTrue(right.product.streams)

    def test_only_affected_mute_revokes_blocked_native_start(self):
        for direction in ('send', 'receive'):
            with self.subTest(direction=direction):
                entered, release = threading.Event(), threading.Event()

                class BlockingAdapter(Adapter):
                    def capture(self, sources):
                        if direction == 'send':
                            entered.set()
                            if not release.wait(4):
                                raise TimeoutError('capture was not released')
                        return super().capture(sources)

                    def playback(self, output):
                        if direction == 'receive':
                            entered.set()
                            if not release.wait(4):
                                raise TimeoutError('playback was not released')
                        return super().playback(output)

                self.addCleanup(release.set)
                adapter = BlockingAdapter()
                left, right, _qa, _qb, pump = self.connected_pair(
                    left_adapter=adapter if direction == 'send' else None,
                    right_adapter=adapter if direction == 'receive' else None)
                pump()
                self.assertTrue(entered.wait(1))
                service = left if direction == 'send' else right
                with service.lock:
                    channel, _sock, _direction = next(iter(service._opening.values()))
                unrelated = 'playback_muted' if direction == 'send' else 'send_muted'
                affected = 'send_muted' if direction == 'send' else 'playback_muted'
                service.configure(dict(service.raw, **{unrelated: True}))
                self.assertIsNotNone(channel._key)
                began = time.monotonic()
                service.configure(dict(service.raw, **{affected: True}))
                self.assertLess(time.monotonic() - began, .2)
                self.assertIsNone(channel._key)
                service.configure(dict(service.raw, **{affected: False}))
                release.set()
                deadline = time.monotonic() + 1
                while service._opening and time.monotonic() < deadline:
                    time.sleep(.005)
                self.assertFalse(service._opening)
                workers = adapter.captures if direction == 'send' else adapter.players
                self.assertTrue(workers)
                self.assertTrue(workers[0].closed)
                self.assertFalse(service.product.streams)
                left.close()
                right.close()

    def test_source_selection_refreshes_capability_before_explicit_permission(self):
        class SelectedAdapter(Adapter):
            def snapshot(self):
                state = super().snapshot()
                state.update(capture_available=bool(self.selected), route=self.selected)
                return state
            def request_permission(self):
                return 'ready'
        service = self.make_service(adapter=SelectedAdapter())
        service.configure(self.settings(), [])
        service.select_sources(pids=(123,))
        self.assertTrue(service.request_capture_permission(confirmed=True))
        self.assertFalse(service.product._paused)

    def test_disabling_a_connected_peer_stops_media_before_transport_detaches(self):
        left, _right, _qa, _qb, pump = self.connected_pair()
        pump()
        self.assertTrue(left.product.streams)
        left.configure(left.raw, [dict(id=protocol.id_text(B), in_use=False)])
        self.assertFalse(left.product.streams)

    def test_periodic_snapshot_does_not_cancel_source_selection_in_progress(self):
        entered, release = threading.Event(), threading.Event()
        class SlowSelection(Adapter):
            def snapshot(self):
                if threading.current_thread().name == 'synthetic-selection':
                    entered.set()
                    if not release.wait(2):
                        raise TimeoutError('test selection was not released')
                return super().snapshot()
        service = self.make_service(adapter=SlowSelection())
        result = []
        selector = threading.Thread(target=lambda: result.append(service.select_sources(pids=(123,))),
                                    name='synthetic-selection')
        selector.start()
        try:
            self.assertTrue(entered.wait(1))
            with service.lock:
                service._last_snapshot = 0
            began = time.monotonic()
            service._enqueue(('tick',))
            while service._last_snapshot < began and time.monotonic() - began < 1:
                time.sleep(.002)
            self.assertGreaterEqual(service._last_snapshot, began)
        finally:
            release.set()
            selector.join(2)
        self.assertEqual(result, [True])
        self.assertEqual(service.selected, (123,))

    def test_snapshot_started_during_selection_cannot_overwrite_completed_selection(self):
        selecting, snapshot_started, finish_selection, finish_snapshot = (threading.Event() for _ in range(4))
        class SelectionAdapter(Adapter):
            def snapshot(self):
                state = super().snapshot()
                if threading.current_thread().name == 'synthetic-selection':
                    selecting.set()
                    finish_selection.wait(2)
                    return dict(state, route='new-route')
                if threading.current_thread().name == 'audio-control' and selecting.is_set():
                    snapshot_started.set()
                    finish_snapshot.wait(2)
                return state
        service = self.make_service(adapter=SelectionAdapter())
        result = []
        selector = threading.Thread(target=lambda: result.append(service.select_sources(pids=(123,))),
                                    name='synthetic-selection')
        selector.start()
        try:
            self.assertTrue(selecting.wait(1))
            with service.lock:
                service._last_snapshot = 0
            service._enqueue(('tick',))
            self.assertTrue(snapshot_started.wait(1))
            finish_selection.set()
            selector.join(1)
            self.assertEqual(result, [True])
            with service.lock:
                generation = service._generation
            finish_snapshot.set()
            deadline = time.monotonic() + .25
            while service._last_snapshot == 0 and time.monotonic() < deadline:
                time.sleep(.002)
            self.assertEqual(service._generation, generation)
            self.assertEqual(service._state['route'], 'new-route')
        finally:
            finish_selection.set()
            finish_snapshot.set()
            selector.join(2)

    def test_snapshot_before_permission_cannot_revoke_completed_approval(self):
        snapshot_started, finish_snapshot = threading.Event(), threading.Event()
        class PermissionAdapter(Adapter):
            approved = False
            armed = False
            def snapshot(self):
                state = dict(super().snapshot(), permission='ready' if self.approved else 'not_determined')
                if self.armed and threading.current_thread().name == 'audio-control':
                    self.armed = False
                    snapshot_started.set()
                    finish_snapshot.wait(2)
                return state
            def request_permission(self):
                self.approved = True
                return 'ready'
        adapter = PermissionAdapter()
        service = self.make_service(adapter=adapter)
        service.configure(self.settings(), [])
        self.assertTrue(service.select_sources(pids=(123,)))
        try:
            adapter.armed = True
            with service.lock:
                service._last_snapshot = 0
            service._enqueue(('tick',))
            self.assertTrue(snapshot_started.wait(1))
            self.assertTrue(service.request_capture_permission(confirmed=True))
            finish_snapshot.set()
            deadline = time.monotonic() + .25
            while service._last_snapshot == 0 and time.monotonic() < deadline:
                time.sleep(.002)
            self.assertEqual(service._state['permission'], 'ready')
            self.assertFalse(service.product._paused)
        finally:
            finish_snapshot.set()

    def _automatic_mac_pair(self, mac_adapter):
        from collections import deque
        from core.audio_product import CAPABILITY, desktop_preferences

        class WinAdapter(Adapter):
            def snapshot(self):
                return dict(super().snapshot(), default_output='phones', default_mic='mic',
                            virtual_mic_output='virtual', sound_capture_endpoint='system',
                            mic_capture_available=True, mic_playback_available=True, mic_permission='ready')

            def capture_mic(self):
                return Capture()

            def playback_mic(self, output):
                return Player()

        win = AudioService(platform='windows', adapter=WinAdapter(), feature_enabled=True)
        mac = AudioService(platform='macos', adapter=mac_adapter, feature_enabled=True)
        self.addCleanup(win.close)
        self.addCleanup(mac.close)
        sa, sb = pair()
        sa.bind_media_peer(A, B)
        sb.bind_media_peer(B, A)
        to_win, to_mac, sent_from_mac = deque(), deque(), []
        a_id, b_id = protocol.id_text(A), protocol.id_text(B)
        caps = (CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)

        def post_to_mac(message):
            to_mac.append(sa.seal(message)[4:])
            return True

        def post_to_win(message):
            sent_from_mac.append(dict(message))
            to_win.append(sb.seal(message)[4:])
            return True

        self.assertTrue(win.attach('a', sa, b_id, '127.0.0.1', caps, post_to_mac))
        self.assertTrue(mac.attach('b', sb, a_id, '127.0.0.1', caps, post_to_win))
        win.configure(desktop_preferences(dict(hear_controlled=True, mic_enabled=False)))
        mac.configure(desktop_preferences(dict(hear_controlled=True, mic_enabled=False)))

        def until(condition):
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                for key, service, session, box in (('a', win, sa, to_win), ('b', mac, sb, to_mac)):
                    while box:
                        service.handle(key, session.open(box.popleft()))
                if condition():
                    return
                time.sleep(.01)
            self.fail('Automatic audio pair did not reach the expected state')

        self.assertTrue(win.approvals.request(b_id))
        until(lambda: mac.approvals.snapshot(a_id).state == 'incoming')
        req = mac.approvals.snapshot(a_id).request
        self.assertTrue(mac.respond_to_audio_approval(a_id, req, allow=True))
        until(lambda: win.approvals.active_grant('a') and mac.approvals.active_grant('b'))
        self.assertTrue(win.confirm_control('a', sa, 1, role='controller'))
        self.assertTrue(mac.confirm_control('b', sb, 1, role='controlled'))
        return win, mac, a_id, b_id, sent_from_mac, until

    def test_mac_unsupported_tap_format_maps_to_audio_page_blocker_and_stays_wire_safe(self):
        from core.audio_macos import UnsupportedTapFormatError
        from core.audio_page_model import audio_page_model

        class MacFormatAdapter(Adapter):
            def __init__(self):
                super().__init__()
                self.bad_format = True

            def snapshot(self):
                return dict(super().snapshot(), default_output='phones', default_mic='mic',
                            virtual_mic_output='virtual', sound_capture_endpoint='speakers',
                            automatic_permission='ready', mic_capture_available=True,
                            mic_playback_available=True, mic_permission='ready')

            def capture_automatic(self, endpoint, *, mute_local_speaker=False, tap_only_clock=False):
                if self.bad_format:
                    raise UnsupportedTapFormatError('Tap format is not stereo float PCM: 6 ch')
                worker = Capture()
                self.captures.append(worker)
                return worker

        adapter = MacFormatAdapter()
        win, mac, a_id, b_id, sent_from_mac, until = self._automatic_mac_pair(adapter)
        until(lambda: mac.automatic_status()['rows'].get('sound', {}).get('reason') == 'unsupported_sound_format'
              and win.automatic_status()['rows'].get('sound', {}).get('reason') == 'worker_failed')

        self.assertEqual(mac.automatic_status()['rows']['sound'],
                         dict(state='blocked', reason='unsupported_sound_format', owner='local'))
        self.assertEqual(win.automatic_status()['rows']['sound'],
                         dict(state='blocked', reason='worker_failed', owner='remote'))

        mac_settings = dict(audio_follow=mac.raw, peers=[dict(id=a_id, name='Studio PC', platform='windows')])
        sound = audio_page_model(mac_settings, mac)[2]
        self.assertEqual((sound.reason, sound.owner, sound.action, sound.label),
                         ('unsupported_sound_format', 'local', 'fix', 'Try again'))
        self.assertTrue(sound.needs_attention)
        self.assertIn('stereo format', sound.message)
        self.assertIn('Sound settings', sound.message)
        self.assertNotIn('audio connection failed', sound.message)

        status_messages = [msg for msg in sent_from_mac
                           if msg.get('type') == 'audio_follows_status' and msg.get('row') == 'sound'
                           and msg.get('state') == 'blocked']
        self.assertTrue(status_messages)
        for msg in status_messages:
            self.assertEqual(msg['reason'], 'worker_failed')
            self.assertTrue(protocol.read_audio_status(msg))

        self.assertTrue(win.show_remote_audio_fix('sound'))
        highlights = []
        until(lambda: (task := mac.take_audio_fix_highlight()) and highlights.append(task) is None)
        self.assertEqual(highlights, [(a_id, 'sound', 'unsupported_sound_format')])

        adapter.bad_format = False
        self.assertTrue(mac.retry_automatic('sound'))
        until(lambda: mac.automatic_status()['rows']['sound']['state'] == 'live'
              and win.automatic_status()['rows']['sound']['state'] == 'live')

    def test_mac_runtime_unsupported_capture_format_maps_to_audio_page_blocker(self):
        from core.audio_macos import UnsupportedTapFormatError
        from core.audio_page_model import audio_page_model

        class FailingFormatCapture(Capture):
            def read_frame(self, timeout):
                raise UnsupportedTapFormatError('Capture format is not 48 kHz stereo float PCM')

        class MacRuntimeFormatAdapter(Adapter):
            def snapshot(self):
                return dict(super().snapshot(), default_output='phones', default_mic='mic',
                            virtual_mic_output='virtual', sound_capture_endpoint='speakers',
                            automatic_permission='ready', mic_capture_available=True,
                            mic_playback_available=True, mic_permission='ready')

            def capture_automatic(self, endpoint, *, mute_local_speaker=False, tap_only_clock=False):
                return FailingFormatCapture()

        win, mac, a_id, _b_id, sent_from_mac, until = self._automatic_mac_pair(MacRuntimeFormatAdapter())
        until(lambda: mac.automatic_status()['rows'].get('sound', {}).get('reason') == 'unsupported_sound_format'
              and win.automatic_status()['rows'].get('sound', {}).get('reason') == 'worker_failed')

        mac_settings = dict(audio_follow=mac.raw, peers=[dict(id=a_id, name='Studio PC', platform='windows')])
        sound = audio_page_model(mac_settings, mac)[2]
        self.assertEqual(sound.reason, 'unsupported_sound_format')
        self.assertIn('stereo format', sound.message)
        status_messages = [msg for msg in sent_from_mac
                           if msg.get('type') == 'audio_follows_status' and msg.get('row') == 'sound'
                           and msg.get('state') == 'blocked']
        self.assertTrue(status_messages)
        self.assertTrue(all(msg['reason'] == 'worker_failed' and protocol.read_audio_status(msg)
                            for msg in status_messages))

    def test_mac_manual_unsupported_tap_format_reports_stereo_blocker_status(self):
        from core.audio_macos import UnsupportedTapFormatError

        class ManualFormatAdapter(Adapter):
            def capture(self, sources):
                raise UnsupportedTapFormatError('Tap format is not stereo float PCM: 6 ch')

        left, _right, _qa, _qb, pump = self.connected_pair(left_adapter=ManualFormatAdapter())
        pump()
        status = left.snapshot(discover=False)['status']
        self.assertIn('stereo format', status)
        self.assertIn('Sound settings', status)

    def test_mac_request_capture_permission_maps_unsupported_tap_format_to_stereo_blocker(self):
        from core.audio_status_copy import BLOCKER_COPY

        class FormatPermissionAdapter(Adapter):
            def __init__(self):
                super().__init__()
                self.permission = 'not_determined'
                self.last_error = ''

            def snapshot(self):
                return dict(super().snapshot(), permission=self.permission,
                            capture_available=bool(self.selected), route=self.selected)

            def request_permission(self):
                self.last_error = 'Tap format is not stereo float PCM: 1 ch'
                return self.permission

        adapter = FormatPermissionAdapter()
        service = self.make_service(platform='macos', adapter=adapter)
        service.configure(self.settings(), [])
        self.assertTrue(service.select_sources(pids=(123,)))
        self.assertFalse(service.request_capture_permission(confirmed=True))
        snap = service.snapshot(discover=False)
        self.assertEqual(snap['permission'], 'not_determined')
        self.assertEqual(snap['status'], BLOCKER_COPY['unsupported_sound_format'])
        self.assertNotIn('permission was not granted', snap['status'])

    def test_cancelled_in_flight_manual_open_error_does_not_record_error_hold(self):
        entered, release = threading.Event(), threading.Event()

        class FailingCancelledAdapter(Adapter):
            def capture(self, sources):
                entered.set()
                if not release.wait(4):
                    raise TimeoutError('capture was not released')
                raise OSError('capture interrupted by mute')

        self.addCleanup(release.set)
        left, right, qa, _qb, pump = self.connected_pair(left_adapter=FailingCancelledAdapter())
        pump()
        self.assertTrue(entered.wait(1))
        qa.clear()
        left.configure(dict(left.raw, send_muted=True))
        release.set()
        deadline = time.monotonic() + 1
        while left._opening and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(left._opening)
        self.assertEqual(left._error, '')
        self.assertFalse(left.product._paused)
        sent = [right.links['b'].session.open(frame) for frame in list(qa)]
        self.assertFalse(any(msg.get('type') == 'audio_device_change' for msg in sent))

    def test_unanswered_approval_reports_didnt_answer_notice_not_declined(self):
        from collections import deque
        from unittest.mock import patch
        from core.audio_product import CAPABILITY, desktop_preferences
        from core.tests.test_audio_security import A, B, pair

        notices = []
        win = self.make_service(platform='windows', adapter=Adapter(), notice=notices.append)
        mac = self.make_service(platform='macos', adapter=Adapter())
        sa, sb = pair()
        sa.bind_media_peer(A, B)
        sb.bind_media_peer(B, A)
        a_id, b_id = map(protocol.id_text, (A, B))
        caps = (CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        to_mac, to_win = deque(), deque()
        win.configure(desktop_preferences(dict(hear_controlled=True, mic_enabled=False)),
                      [{'id': b_id, 'name': 'MacBook'}])
        mac.configure(desktop_preferences(dict(hear_controlled=True, mic_enabled=False)),
                      [{'id': a_id, 'name': 'Studio PC'}])
        self.assertTrue(win.attach('a', sa, b_id, '127.0.0.1', caps, lambda m: to_mac.append(sa.seal(m)[4:]) or True))
        self.assertTrue(mac.attach('b', sb, a_id, '127.0.0.1', caps, lambda m: to_win.append(sb.seal(m)[4:]) or True))
        with patch('core.audio_approval.monotonic', return_value=100) as clock:
            self.assertTrue(win.approvals.request(b_id))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and mac.approvals.snapshot(a_id).state != 'incoming':
                while to_mac:
                    mac.handle('b', sb.open(to_mac.popleft()))
                time.sleep(.01)
            self.assertEqual(mac.approvals.snapshot(a_id).state, 'incoming')
            clock.return_value = 120
            mac.approvals.refresh()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not notices:
                while to_win:
                    win.handle('a', sa.open(to_win.popleft()))
                time.sleep(.01)
        self.assertEqual(win.approvals.snapshot(b_id).state, 'expired')
        self.assertEqual(notices, ['MacBook didn’t answer. Try again from Audio.'])

    def test_mac_not_determined_permission_reports_permission_needed_notice(self):
        from collections import deque
        from core.audio_product import CAPABILITY, desktop_preferences
        from core.tests.test_audio_security import A, B, pair

        class UndeterminedMacAdapter(Adapter):
            def system_audio_permission(self):
                return 'not_determined'

        notices = []
        win = self.make_service(platform='windows', adapter=Adapter(), notice=notices.append)
        mac = self.make_service(platform='macos', adapter=UndeterminedMacAdapter())
        sa, sb = pair()
        sa.bind_media_peer(A, B)
        sb.bind_media_peer(B, A)
        a_id, b_id = map(protocol.id_text, (A, B))
        caps = (CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        to_mac, to_win = deque(), deque()
        win.configure(desktop_preferences(dict(hear_controlled=True, mic_enabled=False)),
                      [{'id': b_id, 'name': 'MacBook'}])
        mac.configure(desktop_preferences(dict(hear_controlled=True, mic_enabled=False)),
                      [{'id': a_id, 'name': 'Studio PC'}])
        self.assertTrue(win.attach('a', sa, b_id, '127.0.0.1', caps, lambda m: to_mac.append(sa.seal(m)[4:]) or True))
        self.assertTrue(mac.attach('b', sb, a_id, '127.0.0.1', caps, lambda m: to_win.append(sb.seal(m)[4:]) or True))
        self.assertTrue(win.approvals.request(b_id))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not notices:
            while to_mac:
                mac.handle('b', sb.open(to_mac.popleft()))
            while to_win:
                win.handle('a', sa.open(to_win.popleft()))
            time.sleep(.01)
        self.assertEqual(win.approvals.snapshot(b_id).state, 'permission_needed')
        self.assertEqual(notices, [
            'Permission needed on MacBook. Open Audio or Readiness on MacBook to allow system audio recording.'
        ])

    def test_stale_macos_permission_detected_from_earlier_grant_or_user_report(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from core import first_setup

        class StaleMacAdapter(Adapter):
            def __init__(self):
                super().__init__()
                self.perm = 'not_determined'

            def system_audio_permission(self):
                return self.perm

        with TemporaryDirectory() as root:
            record = first_setup.SetupRecord(Path(root) / 'setup.json')
            adapter = StaleMacAdapter()
            service = self.make_service(platform='macos', adapter=adapter, setup_record=record)
            with service.lock:
                service._state = dict(service._state, sound_setup_permission='not_determined')
            fix = service.sound_capture_setup()
            self.assertIsNotNone(fix)
            self.assertEqual(fix['action'], 'request_permission')
            self.assertNotIn('stale', fix)
            # User reports it is already turned on in System Settings.
            service.report_sound_permission_already_on()
            with service.lock:
                service._state = dict(service._state, sound_setup_permission='not_determined')
            stale_fix = service.sound_capture_setup()
            self.assertTrue(stale_fix.get('stale'))
            self.assertIn('minus button', stale_fix['message'])
            self.assertEqual(stale_fix['action'], 'open_url')
            self.assertIn('Privacy_AudioCapture', stale_fix['url'])
            # After re-adding, preflight reports ready and clears stale claim while remembering grant.
            adapter.perm = 'ready'
            with service.lock:
                service._state = dict(service._state, sound_setup_permission='ready')
            self.assertIsNone(service.sound_capture_setup())
            self.assertIn('system_audio', record.granted)
            self.assertNotIn('system_audio', record.stale_claimed)
            # A later build swap drops preflight to denied -> automatically detected as stale.
            adapter.perm = 'denied'
            service2 = self.make_service(platform='macos', adapter=adapter,
                                         setup_record=first_setup.SetupRecord(Path(root) / 'setup.json'))
            with service2.lock:
                service2._state = dict(service2._state, sound_setup_permission='denied')
            reinstalled_fix = service2.sound_capture_setup()
            self.assertTrue(reinstalled_fix.get('stale'))
            self.assertIn('minus button', reinstalled_fix['message'])
    def test_control_event_failure_logs_warning_and_pauses(self):
        service = self.make_service()
        failed = threading.Event()
        original = service._drain_retired

        def boom():
            if not failed.is_set():
                failed.set()
                raise RuntimeError('synthetic control loop error')
            return original()

        with mock.patch.object(service, '_drain_retired', side_effect=boom), \
                self.assertLogs('core.audio_service', level='WARNING') as captured:
            service._enqueue(('refresh',))
            deadline = time.monotonic() + 2
            while not service.product._paused and time.monotonic() < deadline:
                time.sleep(.01)
        self.assertTrue(service.product._paused)
        self.assertTrue(any('Audio control event failed' in line for line in captured.output), captured.output)
        self.assertTrue(any('Audio paused: control_event_failed' in line for line in captured.output), captured.output)

    def test_attach_refusals_log_warning_without_leaking_peer_or_host(self):
        peer_text = protocol.id_text(B)
        other_id = bytes([3]) * 16
        other_text = protocol.id_text(other_id)
        peer_ip = '198.51.100.7'
        session = SimpleNamespace(_media_peer=(A, B), _media_revoked=False)
        caps = (audio_product.CAPABILITY,)

        disabled = AudioService(adapter=Adapter(), feature_enabled=False)
        self.addCleanup(disabled.close)
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            self.assertFalse(disabled.attach('k', session, peer_text, peer_ip, caps, lambda _m: True))
        self.assertTrue(any('audio disabled' in line for line in captured.output))
        self.assertFalse(any(peer_text in line or peer_ip in line for line in captured.output))

        service = self.make_service()
        cases = (
            ('missing_cap', lambda: service.attach('k1', session, peer_text, peer_ip, (), lambda _m: True),
             'peer lacks audio_follow_v1 capability'),
            ('bad_peer', lambda: service.attach('k2', session, 'not-a-peer', peer_ip, caps, lambda _m: True),
             'invalid peer id'),
            ('bad_post', lambda: service.attach('k3', session, peer_text, peer_ip, caps, None),
             'post callback is not callable'),
            ('unbound', lambda: service.attach('k4', SimpleNamespace(_media_peer=None, _media_revoked=False),
                                               peer_text, peer_ip, caps, lambda _m: True),
             'session has no bound peer'),
            ('mismatch', lambda: service.attach('k5', SimpleNamespace(_media_peer=(A, other_id), _media_revoked=False),
                                                peer_text, peer_ip, caps, lambda _m: True),
             'session peer mismatch'),
            ('revoked', lambda: service.attach('k6', SimpleNamespace(_media_peer=(A, B), _media_revoked=True),
                                               peer_text, peer_ip, caps, lambda _m: True),
             'session media revoked'),
        )
        for name, call, expected in cases:
            with self.subTest(case=name), self.assertLogs('core.audio_service', level='WARNING') as captured:
                self.assertFalse(call())
            self.assertTrue(any(expected in line for line in captured.output), captured.output)
            self.assertFalse(any(peer_text in line or other_text in line or peer_ip in line
                                 for line in captured.output))

        self.assertTrue(service.attach('dup', session, peer_text, peer_ip, caps, lambda _m: True))
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            self.assertFalse(service.attach('dup', session, peer_text, peer_ip, caps, lambda _m: True))
        self.assertTrue(any('link key already attached' in line for line in captured.output))

        service.stop.set()
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            self.assertFalse(service.attach('stopped', session, peer_text, peer_ip, caps, lambda _m: True))
        self.assertTrue(any('audio service stopped' in line for line in captured.output))

    def test_pause_transitions_log_warning_once_and_product_snapshot_failure_logs(self):
        service = self.make_service()
        service.stop.set()
        service.events.put_nowait(('stop',))
        service.thread.join(5)
        self.assertFalse(service.thread.is_alive())
        service.stop.clear()
        while not service.events.full():
            service.events.put_nowait(('tick',))
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            self.assertFalse(service._enqueue(('tick',)))
            self.assertFalse(service._enqueue(('tick',)))
        pause_lines = [line for line in captured.output if 'Audio paused: control_queue_full' in line]
        self.assertEqual(len(pause_lines), 1)
        while not service.events.empty():
            service.events.get_nowait()
        service.resume()
        self.assertFalse(service.product._paused)

        broken = AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(broken.close)
        broken.stop.set()
        broken.events.put_nowait(('stop',))
        broken.thread.join(5)
        self.assertFalse(broken.thread.is_alive())
        broken._state = {}
        with self.assertLogs('core.audio_product', level='WARNING') as captured:
            broken.product.configure(dict(enabled=True), [])
        self.assertTrue(broken.product._paused)
        self.assertTrue(any('Audio paused: snapshot_invalid' in line for line in captured.output))

    def test_tray_snapshot_offers_resume_for_paused_per_computer_routes(self):
        peer_text = protocol.id_text(B)
        service = self.make_service()
        service.stop.set()
        service.thread.join(1)
        service.stop.clear()
        peers = [dict(id=peer_text, name='Studio PC', platform='windows', in_use=True)]

        # Default Follow-only route with no active visit does not offer tray Resume when paused.
        default_prefs = audio_product.desktop_preferences(None)
        service.configure(default_prefs, peers)
        service._pause('test_default')
        self.assertFalse(service.tray_snapshot()['resume'])
        service.resume()

        # Per-computer send route offers tray Resume when paused, and clears after Resume.
        send_prefs = audio_product.set_local_route(default_prefs, peer_text)
        service.configure(send_prefs, peers)
        self.assertFalse(service.tray_snapshot()['resume'])
        service._pause('test_send')
        self.assertTrue(service.tray_snapshot()['resume'])
        from core.tray_audio import apply_audio_action, audio_menu
        settings = dict(peers=peers, audio_follow=send_prefs)
        status, rows = audio_menu(settings, service, [peer_text])
        self.assertEqual(status, 'Audio is paused')
        self.assertEqual(rows[0].action, 'resume')
        self.assertEqual(rows[0].title, 'Resume audio')
        self.assertTrue(apply_audio_action(settings, service, [peer_text], 'resume', None, lambda _r: True))
        self.assertFalse(service.product._paused)
        self.assertFalse(service.tray_snapshot()['resume'])

        # Muted per-computer send route does not offer tray Resume.
        muted_send = audio_product.set_local_mix(send_prefs, muted=True)
        service.configure(muted_send, peers)
        service._pause('test_muted_send')
        self.assertFalse(service.tray_snapshot()['resume'])
        service.resume()

        # Per-computer receive route offers tray Resume when paused, even with hear_controlled off.
        recv_prefs = audio_product.set_peer_route(dict(hear_controlled=False), peer_text,
                                                  play_on=audio_product.ROUTE_LOCAL)
        service.configure(recv_prefs, peers)
        service._pause('test_receive')
        self.assertTrue(service.tray_snapshot()['resume'])
        recv_settings = dict(peers=peers, audio_follow=recv_prefs)
        status, rows = audio_menu(recv_settings, service, [peer_text])
        self.assertEqual(status, 'Audio is paused')
        self.assertEqual(rows[0].action, 'resume')
        service.resume()
        self.assertFalse(service.tray_snapshot()['resume'])


if __name__ == '__main__':
    unittest.main()
