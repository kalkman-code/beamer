"""Tests for follow-input audio routing, full-duplex, microphone sharing, Linux Flatpak/All-apps, and local speaker mute."""

import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from core import audio_apps, audio_linux, audio_macos, audio_product, audio_windows, audio_wire, protocol
from core.audio_service import AudioService
from core.tests.test_audio_security import A, B, pair
from core.tests.test_audio_service import Capture, Player, SyntheticCodec, SyntheticMixer


PEER_A = protocol.id_text(A)
PEER_B = protocol.id_text(B)
PEER_C = protocol.id_text(bytes((9,)) * 16)
OWN = protocol.id_text(bytes((10,)) * 16)


def wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class DuplexMicAdapter:
    """Synthetic full-duplex + microphone adapter for service-level tests."""

    def __init__(self, *, mic_permission='ready', mic_outputs=None):
        self.players = []
        self.captures = []
        self.mic_captures = []
        self.mic_players = []
        self.mute_local_calls = []
        self.selected = ()
        self.mic_permission = mic_permission
        self._mic_outputs = (list(mic_outputs) if mic_outputs is not None
                             else [dict(id='vmic', name='BlackHole 2ch', available=True, virtual=True)])

    def snapshot(self):
        return dict(
            capture_available=True,
            playback_available=True,
            permission='ready',
            route='pinned',
            outputs=[dict(id='phones', name='Headphones', available=True)],
            mic_capture_available=True,
            mic_playback_available=bool(self._mic_outputs),
            mic_permission=self.mic_permission,
            mic_outputs=list(self._mic_outputs),
        )

    def set_sources(self, sources):
        self.selected = sources

    def request_permission(self):
        return 'ready'

    def request_mic_permission(self):
        self.mic_permission = 'ready'
        return 'ready'

    def capture(self, sources, *, mute_local_speaker=False):
        self.mute_local_calls.append(mute_local_speaker)
        worker = Capture()
        self.captures.append(worker)
        return worker

    def playback(self, output):
        if output != 'phones':
            raise ValueError('unknown output')
        player = Player()
        self.players.append(player)
        return player

    def capture_mic(self):
        if self.mic_permission != 'ready':
            raise PermissionError('mic permission required')
        worker = Capture()
        self.mic_captures.append(worker)
        return worker

    def playback_mic(self, output):
        if not any(item['id'] == output and item['available'] for item in self._mic_outputs):
            raise ValueError('unknown virtual mic')
        player = Player()
        self.mic_players.append(player)
        return player


class _DummyStream:
    def __init__(self):
        self.revoked = False
        self.closed = False
        self.channel = SimpleNamespace(revoke=self._revoke)

    def _revoke(self):
        self.revoked = True

    def close(self):
        self.closed = True


class _ProductBackend:
    def __init__(self, *, mic_permission='ready', mic_outputs=None):
        self.mic_permission = mic_permission
        self.mic_outputs = (list(mic_outputs) if mic_outputs is not None
                            else [dict(id='vmic', name='BlackHole 2ch', available=True)])
        self.started = []

    def snapshot(self):
        return dict(
            capture_available=True,
            playback_available=True,
            permission='ready',
            route='pinned',
            outputs=[dict(id='phones', name='Headphones', available=True)],
            mic_capture_available=True,
            mic_playback_available=bool(self.mic_outputs),
            mic_permission=self.mic_permission,
            mic_outputs=list(self.mic_outputs),
        )

    def request_mic_permission(self):
        return self.mic_permission

    def start_send(self, peer):
        stream = _DummyStream()
        self.started.append(('send', peer, stream))
        return stream

    def start_receive(self, peer, output):
        stream = _DummyStream()
        self.started.append(('receive', peer, output, stream))
        return stream

    def start_mic_send(self, peer):
        stream = _DummyStream()
        self.started.append(('mic_send', peer, stream))
        return stream

    def start_mic_receive(self, peer, output):
        stream = _DummyStream()
        self.started.append(('mic_receive', peer, output, stream))
        return stream


class AudioWireStreamKindTests(unittest.TestCase):
    def test_stream_ids_encode_and_classify_playback_vs_mic(self):
        playback_id = audio_wire.make_stream_id(audio_wire.STREAM_KIND_PLAYBACK)
        mic_id = audio_wire.make_stream_id(audio_wire.STREAM_KIND_MIC)
        self.assertEqual(len(playback_id), 16)
        self.assertEqual(len(mic_id), 16)
        self.assertFalse(playback_id.startswith(audio_wire.MIC_STREAM_TAG))
        self.assertTrue(mic_id.startswith(audio_wire.MIC_STREAM_TAG))
        self.assertEqual(audio_wire.stream_kind(playback_id), audio_wire.STREAM_KIND_PLAYBACK)
        self.assertEqual(audio_wire.stream_kind(mic_id), audio_wire.STREAM_KIND_MIC)
        self.assertEqual(audio_wire.stream_kind(protocol.id_text(playback_id)), audio_wire.STREAM_KIND_PLAYBACK)
        self.assertEqual(audio_wire.stream_kind(protocol.id_text(mic_id)), audio_wire.STREAM_KIND_MIC)
        with self.assertRaises(ValueError):
            audio_wire.make_stream_id('unknown')

    def test_audio_channel_infers_stream_kind_and_rejects_invalid_kind(self):
        lock = threading.Lock()
        mic_id = audio_wire.make_stream_id(audio_wire.STREAM_KIND_MIC)
        channel = audio_wire.AudioChannel(b'\x11' * 32, mic_id, A, B, True, ('127.0.0.1', 5000), lock, time.monotonic)
        self.assertEqual(channel.kind, audio_wire.STREAM_KIND_MIC)
        self.assertEqual(channel.stream_id, mic_id)
        with self.assertRaises(ValueError):
            audio_wire.AudioChannel(b'\x11' * 32, mic_id, A, B, True, ('127.0.0.1', 5000),
                                    lock, time.monotonic, kind='bad')


class FollowInputAndFullDuplexProductTests(unittest.TestCase):
    def _peers(self):
        return [
            dict(id=PEER_A, connected=True, in_use=True, platform='desktop', caps=[audio_product.CAPABILITY]),
            dict(id=PEER_B, connected=True, in_use=True, platform='desktop', caps=[audio_product.CAPABILITY]),
        ]

    def test_follow_input_switches_allowed_receive_peer_and_stops_previous_stream(self):
        backend = _ProductBackend()
        product = audio_product.AudioProduct(backend, platform='macos', feature_enabled=True)
        product.configure(dict(enabled=True, output='phones', sources=[PEER_A, PEER_B], follow_input=True),
                          self._peers())
        # Focus starts local (None): neither remote peer may stream in follow-input mode.
        self.assertFalse(product.start_receive(PEER_A))
        self.assertIn('Follow input is on', product.status)
        # Invalid focus peer id is ignored cleanly.
        self.assertFalse(product.set_focused_peer('not-a-peer-id'))
        # Focus moves to Peer A -> Peer A allowed, Peer B refused.
        self.assertTrue(product.set_focused_peer(PEER_A))
        self.assertTrue(product.start_receive(PEER_A))
        self.assertFalse(product.start_receive(PEER_B))
        stream_a = backend.started[-1][-1]
        # Focus moves to Peer B -> Peer A's stream is revoked/closed, Peer B is now allowed.
        self.assertTrue(product.set_focused_peer(PEER_B))
        self.assertTrue(stream_a.revoked)
        self.assertTrue(stream_a.closed)
        self.assertTrue(product.start_receive(PEER_B))
        stream_b = backend.started[-1][-1]
        # Focus returns local -> Peer B's stream stops.
        self.assertTrue(product.set_focused_peer('local'))
        self.assertTrue(stream_b.revoked)
        self.assertTrue(stream_b.closed)
        self.assertEqual(product.streams, {})

    def test_follow_input_sender_sends_only_while_local_has_focus(self):
        backend = _ProductBackend()
        product = audio_product.AudioProduct(backend, platform='macos', feature_enabled=True)
        product.configure(dict(enabled=True, capture_consent=True, destination=PEER_A, follow_input=True),
                          self._peers())
        self.assertTrue(product.start_send(PEER_A))
        send_stream = backend.started[-1][-1]
        self.assertTrue(product.set_focused_peer(PEER_A))
        self.assertTrue(send_stream.revoked)
        self.assertFalse(product.start_send(PEER_A))
        self.assertIn('Follow input is on', product.status)
        self.assertTrue(product.set_focused_peer(None))
        self.assertTrue(product.start_send(PEER_A))

    def test_full_duplex_lifts_half_duplex_exclusion_and_supports_concurrent_mic(self):
        backend = _ProductBackend()
        product = audio_product.AudioProduct(backend, platform='macos', feature_enabled=True)
        base = dict(enabled=True, capture_consent=True, destination=PEER_A, output='phones', sources=[PEER_A],
                    mic_enabled=True, mic_destination=PEER_A, mic_output='vmic', mic_sources=[PEER_A])
        # Half-duplex default: playback send blocks playback receive, but mic runs concurrently.
        product.configure(base, self._peers())
        self.assertTrue(product.start_send(PEER_A))
        self.assertFalse(product.start_receive(PEER_A))
        self.assertTrue(product.start_mic_send(PEER_A))
        self.assertTrue(product.start_mic_receive(PEER_A))
        # Full-duplex enabled: playback send and playback receive run concurrently with mic.
        product.configure(dict(base, full_duplex=True), self._peers())
        self.assertTrue(product.start_receive(PEER_A))
        self.assertEqual(set(product.streams), {
            ('send', PEER_A), ('receive', PEER_A), ('mic_send', PEER_A), ('mic_receive', PEER_A),
        })

    def test_mic_destination_follows_focused_peer_when_explicit_destination_empty(self):
        backend = _ProductBackend()
        product = audio_product.AudioProduct(backend, platform='macos', feature_enabled=True)
        product.configure(dict(enabled=True, follow_input=True, mic_enabled=True, mic_destination=''),
                          self._peers())
        self.assertFalse(product.start_mic_send(PEER_A))
        product.set_focused_peer(PEER_A)
        self.assertTrue(product.start_mic_send(PEER_A))
        mic_stream = backend.started[-1][-1]
        product.set_focused_peer(PEER_B)
        self.assertTrue(mic_stream.revoked)
        self.assertTrue(product.start_mic_send(PEER_B))

    def test_mic_status_explains_missing_virtual_driver_per_platform(self):
        self.assertIn('BlackHole', audio_product.mic_status('macos', {}, '', ()))
        self.assertIn('VB-CABLE', audio_product.mic_status('windows', {}, '', ()))
        self.assertIn('PipeWire', audio_product.mic_status('linux', {}, '', ()))
        self.assertIn('unavailable', audio_product.mic_status('macos', {}, 'old', {'other'}))
        self.assertIn('ready', audio_product.mic_status('macos', {}, 'vmic', {'vmic'}))
        self.assertIn('permission', audio_product.mic_status('macos', {'mic_permission': 'denied'}, '', {'vmic'}).lower())
        self.assertIn('system settings', audio_product.mic_status(
            'macos', {'mic_permission': 'denied'}, '', ()).lower())


class AudioServiceFollowAndDuplexTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic-opus'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def _pair_services(self, adapter_a, adapter_b):
        session_a, session_b = pair()
        session_a.bind_media_peer(A, B)
        session_b.bind_media_peer(B, A)
        svc_a = AudioService(platform='macos', adapter=adapter_a, feature_enabled=True)
        svc_b = AudioService(platform='macos', adapter=adapter_b, feature_enabled=True)
        self.addCleanup(svc_a.close)
        self.addCleanup(svc_b.close)
        caps = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY)
        self.assertTrue(svc_a.attach('link-a', session_a, PEER_B, '127.0.0.1', caps,
                                     lambda msg: svc_b.handle('link-b', msg)))
        self.assertTrue(svc_b.attach('link-b', session_b, PEER_A, '127.0.0.1', caps,
                                     lambda msg: svc_a.handle('link-a', msg)))
        return svc_a, svc_b

    def test_service_follow_input_stops_and_restarts_on_focus_transitions(self):
        adapter_a, adapter_b = DuplexMicAdapter(), DuplexMicAdapter()
        svc_a, svc_b = self._pair_services(adapter_a, adapter_b)
        svc_a.select_sources(pids=(42,))
        svc_a.configure(dict(enabled=True, capture_consent=True, destination=PEER_B, follow_input=True))
        svc_b.configure(dict(enabled=True, output='phones', sources=[PEER_A], follow_input=True))
        # Move focus on receiver B to Peer A (sender A already has local focus = None).
        self.assertTrue(svc_b.on_focus_changed(PEER_A))
        self.assertTrue(wait_until(lambda: ('receive', PEER_A) in svc_b.product.streams
                                   and ('send', PEER_B) in svc_a.product.streams))
        self.assertTrue(wait_until(lambda: adapter_b.players and len(adapter_b.players[-1].frames) >= 2))
        # Focus moves away from A onto B: both sides stop cleanly.
        self.assertTrue(svc_a.on_focus_changed(PEER_B))
        self.assertTrue(svc_b.on_focus_changed(None))
        self.assertTrue(wait_until(lambda: ('send', PEER_B) not in svc_a.product.streams
                                   and ('receive', PEER_A) not in svc_b.product.streams))
        # Focus moves back to A: stream resumes automatically without manual Resume.
        self.assertTrue(svc_b.on_focus_changed(PEER_A))
        self.assertTrue(svc_a.on_focus_changed(None))
        self.assertTrue(wait_until(lambda: ('send', PEER_B) in svc_a.product.streams
                                   and ('receive', PEER_A) in svc_b.product.streams))

    def test_service_full_duplex_and_concurrent_microphone_streams_exchange_audio(self):
        adapter_a, adapter_b = DuplexMicAdapter(), DuplexMicAdapter()
        svc_a, svc_b = self._pair_services(adapter_a, adapter_b)
        svc_a.select_sources(pids=(42,))
        svc_b.select_sources(pids=(43,))
        svc_a.configure(dict(
            enabled=True, capture_consent=True, destination=PEER_B, output='phones', sources=[PEER_B],
            full_duplex=True, mute_local_speaker=True,
            mic_enabled=True, mic_destination=PEER_B, mic_output='vmic', mic_sources=[PEER_B],
        ))
        svc_b.configure(dict(
            enabled=True, capture_consent=True, destination=PEER_A, output='phones', sources=[PEER_A],
            full_duplex=True,
            mic_enabled=True, mic_destination=PEER_A, mic_output='vmic', mic_sources=[PEER_A],
        ))
        self.assertTrue(wait_until(lambda: {
            ('send', PEER_B), ('receive', PEER_B), ('mic_send', PEER_B), ('mic_receive', PEER_B)
        }.issubset(set(svc_a.product.streams))))
        self.assertTrue(wait_until(lambda: {
            ('send', PEER_A), ('receive', PEER_A), ('mic_send', PEER_A), ('mic_receive', PEER_A)
        }.issubset(set(svc_b.product.streams))))
        self.assertTrue(wait_until(lambda: adapter_a.players and len(adapter_a.players[-1].frames) >= 2
                                   and adapter_b.players and len(adapter_b.players[-1].frames) >= 2
                                   and adapter_a.mic_players and len(adapter_a.mic_players[-1].frames) >= 2
                                   and adapter_b.mic_players and len(adapter_b.mic_players[-1].frames) >= 2))
        self.assertEqual(adapter_a.mute_local_calls, [True])
        self.assertEqual(adapter_b.mute_local_calls, [False])
        # Muting microphone on A stops only A's mic_send and keeps playback active.
        svc_a.configure(dict(
            enabled=True, capture_consent=True, destination=PEER_B, output='phones', sources=[PEER_B],
            full_duplex=True, mute_local_speaker=True,
            mic_enabled=True, mic_muted=True, mic_destination=PEER_B, mic_output='vmic', mic_sources=[PEER_B],
        ))
        self.assertTrue(wait_until(lambda: ('mic_send', PEER_B) not in svc_a.product.streams))
        self.assertIn(('send', PEER_B), svc_a.product.streams)
        self.assertIn(('receive', PEER_B), svc_a.product.streams)


class LinuxFlatpakAllAppsAndMuteTests(unittest.TestCase):
    def test_flatpak_manifest_exposes_pipewire_socket_and_builds_libopus(self):
        manifest = json.loads((Path(__file__).resolve().parents[2] / 'uk.co.kalkman.beamer.json').read_text(encoding='utf-8'))
        finish_args = manifest['finish-args']
        self.assertIn('--filesystem=xdg-run/pipewire-0', finish_args)
        self.assertIn('--env=AUD1_OPUS_LIBRARY=/app/lib/libopus.so.0', finish_args)
        module_names = [m['name'] for m in manifest['modules'] if isinstance(m, dict) and 'name' in m]
        self.assertIn('libopus', module_names)

    @unittest.skipUnless(hasattr(socket, 'AF_UNIX'), 'Flatpak PipeWire probe needs a Unix domain socket')
    def test_flatpak_pipewire_probe_allows_live_socket_and_refuses_absent_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / 'pipewire-0'
            with mock.patch.dict(os.environ, {'FLATPAK_ID': 'uk.co.kalkman.beamer',
                                              'XDG_RUNTIME_DIR': tmp}, clear=False):
                self.assertFalse(audio_linux.flatpak_pipewire_available())
                with self.assertRaisesRegex(RuntimeError, 'PipeWire socket access'):
                    audio_linux.PipeWireAdapter(graph_provider=lambda: [])
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                srv.bind(str(sock_path))
                with mock.patch.dict(os.environ, {'FLATPAK_ID': 'uk.co.kalkman.beamer',
                                                  'XDG_RUNTIME_DIR': tmp}, clear=False):
                    self.assertTrue(audio_linux.flatpak_pipewire_available())
                    adapter = audio_linux.PipeWireAdapter(graph_provider=lambda: [])
                    adapter.close()
            finally:
                srv.close()

    def test_linux_all_apps_default_sink_monitor_and_service_selection(self):
        self.assertEqual(audio_apps.capture_choice({}, 'linux'), audio_apps.ALL_APPS)
        self.assertEqual(audio_apps.capture_choices([], 'linux'), [(audio_apps.ALL_APPS, 'All apps')])
        graph = [
            {'id': 1, 'type': 'PipeWire:Interface:Metadata', 'metadata': [
                {'key': 'default.audio.sink', 'value': {'name': 'alsa_output.headphones'}},
                {'key': 'default.audio.source', 'value': {'name': 'alsa_input.usb_mic'}},
            ]},
            {'id': 10, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'node.name': 'alsa_output.headphones', 'node.description': 'Headphones',
                'media.class': 'Audio/Sink', 'object.serial': 101,
            }}},
            {'id': 11, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'node.name': 'alsa_input.usb_mic', 'node.description': 'USB Mic',
                'media.class': 'Audio/Source', 'object.serial': 202,
            }}},
        ]
        adapter = audio_linux.PipeWireAdapter(graph_provider=lambda: graph)
        self.addCleanup(adapter.close)
        adapter.set_sources((audio_apps.ALL_APPS,))
        state = adapter.snapshot()
        self.assertTrue(state['capture_available'])
        self.assertTrue(state['mic_capture_available'])
        self.assertTrue(state['mic_playback_available'])
        self.assertEqual(state['mic_outputs'][0]['id'], audio_linux.VIRTUAL_MIC_ID)
        service = AudioService(platform='linux', adapter=adapter, feature_enabled=False)
        self.addCleanup(service.close)
        with mock.patch.object(service, 'select_sources', return_value=True) as select:
            self.assertTrue(service.select_app(audio_apps.ALL_APPS))
        select.assert_called_once_with(all_apps=True)

    def test_linux_local_speaker_mute_acquires_and_restores_without_touching_existing_mute(self):
        calls = []
        def runner_unmuted(cmd, **_kwargs):
            calls.append(cmd)
            if cmd[:2] == ['wpctl', 'get-volume']:
                return SimpleNamespace(returncode=0, stdout='Volume: 0.75\n')
            return SimpleNamespace(returncode=0, stdout='')
        mute = audio_linux._LinuxLocalSpeakerMute(runner=runner_unmuted, which=lambda name: name == 'wpctl')
        self.assertTrue(mute.acquire())
        self.assertTrue(mute.restore())
        self.assertFalse(mute.restore())  # Idempotent.
        self.assertEqual(calls, [
            ['wpctl', 'get-volume', '@DEFAULT_AUDIO_SINK@'],
            ['wpctl', 'set-mute', '@DEFAULT_AUDIO_SINK@', '1'],
            ['wpctl', 'set-mute', '@DEFAULT_AUDIO_SINK@', '0'],
        ])
        # Already muted speaker must never be unmuted on restore.
        calls_muted = []
        def runner_already_muted(cmd, **_kwargs):
            calls_muted.append(cmd)
            return SimpleNamespace(returncode=0, stdout='Volume: 0.75 [MUTED]\n')
        mute2 = audio_linux._LinuxLocalSpeakerMute(runner=runner_already_muted, which=lambda name: name == 'wpctl')
        self.assertFalse(mute2.acquire())
        self.assertFalse(mute2.restore())
        self.assertEqual(calls_muted, [['wpctl', 'get-volume', '@DEFAULT_AUDIO_SINK@']])


class WindowsAndMacMicAndMuteAdapterTests(unittest.TestCase):
    def test_windows_local_speaker_mute_and_restore_on_worker_close_and_failure(self):
        calls = []
        def runner(cmd, **_kwargs):
            calls.append(cmd)
            if cmd[1] == 'mute-local-get':
                return SimpleNamespace(returncode=0, stdout='{"muted":false}\n')
            return SimpleNamespace(returncode=0, stdout='{"muted":true}\n')
        guard_obj = audio_windows._WindowsLocalSpeakerMute('win.exe', runner=runner)
        self.assertTrue(guard_obj.acquire())
        self.assertTrue(guard_obj.restore())
        self.assertFalse(guard_obj.restore())
        self.assertEqual(calls, [
            ['win.exe', 'mute-local-get'],
            ['win.exe', 'mute-local-set', '1'],
            ['win.exe', 'mute-local-set', '0'],
        ])
        # Pre-existing mute is preserved.
        calls2 = []
        def runner_muted(cmd, **_kwargs):
            calls2.append(cmd)
            return SimpleNamespace(returncode=0, stdout='{"muted":true}\n')
        guard_obj2 = audio_windows._WindowsLocalSpeakerMute('win.exe', runner=runner_muted)
        self.assertFalse(guard_obj2.acquire())
        self.assertFalse(guard_obj2.restore())
        self.assertEqual(calls2, [['win.exe', 'mute-local-get']])

        # Adapter restores mute on startup failure and on worker close.
        mute_mock = mock.Mock()
        adapter = audio_windows.WindowsAudioAdapter(helper='win.exe', local_mute_factory=lambda: mute_mock)
        adapter._available = lambda: True
        adapter.enumerate_sources = lambda: [dict(id='42', name='player.exe', available=True)]
        proc_guard = mock.Mock()
        proc_guard.alive.return_value = True
        with mock.patch('core.audio_windows._ProcessGuard', return_value=proc_guard):
            adapter.set_sources((42,))
            self.assertEqual(adapter.request_permission(), 'ready')
            with mock.patch('core.audio_windows.WindowsCaptureWorker', side_effect=OSError('boom')):
                with self.assertRaises(OSError):
                    adapter.capture((42,), mute_local_speaker=True)
            mute_mock.acquire.assert_called_once()
            mute_mock.restore.assert_called_once()
            mute_mock.reset_mock()
            with mock.patch('core.audio_windows.WindowsCaptureWorker') as worker_cls:
                adapter.capture((42,), mute_local_speaker=True)
                self.assertEqual(worker_cls.call_args.kwargs['on_close'], mute_mock.restore)
            adapter.close()

    def test_windows_virtual_mic_detection_and_mic_workers(self):
        self.assertTrue(audio_windows.is_virtual_mic_device('CABLE Input (VB-Audio Virtual Cable)'))
        self.assertTrue(audio_windows.is_virtual_mic_device('VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)'))
        self.assertFalse(audio_windows.is_virtual_mic_device('Speakers (Realtek High Definition Audio)'))
        adapter = audio_windows.WindowsAudioAdapter(helper='win.exe')
        adapter._available = lambda: True
        outputs = [
            dict(id='spk', name='Speakers (Realtek)', available=True),
            dict(id='vbcable', name='CABLE Input (VB-Audio Virtual Cable)', available=True),
        ]
        adapter.enumerate_outputs = lambda: outputs
        state = adapter.snapshot()
        self.assertEqual([d['id'] for d in state['mic_outputs']], ['vbcable'])
        self.assertTrue(state['mic_capture_available'])
        self.assertTrue(state['mic_playback_available'])
        with mock.patch('core.audio_windows.WindowsCaptureWorker') as cap_cls, \
                mock.patch('core.audio_windows.WindowsPlaybackWorker') as play_cls:
            adapter.capture_mic()
            cap_cls.assert_called_once_with('win.exe', os.getpid(), mic=True)
            adapter.playback_mic('vbcable')
            play_cls.assert_called_once_with('win.exe', 'vbcable')
        adapter.close()

    def test_mac_virtual_mic_detection_and_mic_permission_and_workers(self):
        self.assertTrue(audio_macos.is_virtual_mic_device('BlackHole 2ch'))
        self.assertTrue(audio_macos.is_virtual_mic_device('Loopback Audio'))
        self.assertFalse(audio_macos.is_virtual_mic_device('MacBook Pro Speakers'))
        self.assertFalse(audio_macos.is_virtual_mic_device('AirPods Pro'))
        adapter = audio_macos.MacAudioAdapter(helper='/synthetic/beamer-audio', supported=True)
        outputs = [
            dict(id='airpods', name='AirPods Pro', available=True, input_streams=1),
            dict(id='bh2', name='BlackHole 2ch', available=True, input_streams=1),
        ]
        with mock.patch.object(adapter, 'enumerate_outputs', return_value=outputs):
            state = adapter.snapshot()
            self.assertEqual([d['id'] for d in state['mic_outputs']], ['bh2'])
            self.assertEqual(state['mic_permission'], 'not_determined')
            with self.assertRaises(PermissionError):
                adapter.capture_mic()
            probe = mock.Mock(closed=False)
            probe.process.poll.return_value = 0
            with mock.patch.object(adapter, '_worker', return_value=probe) as start:
                self.assertEqual(adapter.request_mic_permission(), 'ready')
                start.assert_called_once_with(['mic-permission'])
                probe.close.assert_called_once()
                start.reset_mock()
                mic_cap = mock.Mock(closed=False)
                mic_cap.process.poll.return_value = None
                start.return_value = mic_cap
                self.assertIs(adapter.capture_mic(), mic_cap)
                start.assert_called_once_with(['mic-live'])
                start.reset_mock()
                mic_play = mock.Mock(closed=False)
                mic_play.process.poll.return_value = None
                start.return_value = mic_play
                self.assertIs(adapter.playback_mic('bh2'), mic_play)
                start.assert_called_once_with(['playback-device', 'bh2'])
        adapter.close()
        mic_cap.close.assert_called_once()
        mic_play.close.assert_called_once()



if __name__ == '__main__':
    unittest.main()
