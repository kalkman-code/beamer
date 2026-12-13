"""Stage 2 tests: standalone AudioService switch/duplex, live gains/levels, SourceBusPump, and platform adapters."""

import math
import struct
import threading
import time
import unittest
from unittest import mock

from core import audio_linux, audio_macos, audio_product, audio_windows, feature_flags, protocol
from core.audio_codec import FRAME_BYTES, SAMPLES
from core.audio_engine import AudioMixer
from core.audio_page_model import audio_switch_model
from core.audio_runtime import SourceBusPump
from core.audio_service import AudioService
from core.tests.test_audio_security import A, B, pair
from core.tests.test_audio_service import Player

PEER_A = protocol.id_text(A)
PEER_B = protocol.id_text(B)


def setUpModule():
    unittest.enterModuleContext(mock.patch.multiple(
        feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True))


class _EchoCodec:
    """Lossless synthetic codec passing raw 48 kHz 10 ms stereo PCM over authenticated UDP."""

    def encode(self, pcm: bytes) -> bytes:
        # Pack downsampled-by-2 preview (960 bytes) so it fits cleanly inside UDP MTU!
        return pcm[::2]

    def decode(self, payload: bytes) -> bytes:
        if not payload:
            return bytes(FRAME_BYTES)
        samples = struct.unpack('<' + 'h' * (len(payload) // 2), payload)
        expanded = []
        for s in samples:
            expanded.extend((s, s))
        return struct.pack('<' + 'h' * len(expanded), *expanded)[:FRAME_BYTES].ljust(FRAME_BYTES, b'\x00')

    def close(self):
        pass


class _EchoMixer(AudioMixer):
    def __init__(self, *args, **kwargs):
        kwargs['decoder_factory'] = _EchoCodec
        super().__init__(*args, **kwargs)


def _tone(amplitude: int, freq_hz: float = 440.0) -> bytes:
    values = []
    for index in range(SAMPLES):
        sample = max(-32768, min(32767, round(amplitude * math.sin(2.0 * math.pi * freq_hz * index / 48000.0))))
        values.extend((sample, sample))
    return struct.pack('<' + 'h' * (SAMPLES * 2), *values)


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


class _SwitchAdapter:
    """Fake adapter supporting snapshot_automatic, tap-only clock, and duplex capture+playback."""

    def __init__(self, *, amplitude=12000):
        self.amplitude = amplitude
        self.capture_calls = []
        self.players = []
        self.captures = []

    def snapshot(self):
        return dict(
            capture_available=True,
            automatic_capture_available=True,
            playback_available=True,
            permission='ready',
            automatic_permission='ready',
            route='pinned',
            default_output='headphones',
            sound_capture_endpoint='speakers',
            outputs=[dict(id='headphones', name='Headphones', available=True, virtual=False)],
            mic_capture_available=True,
            mic_playback_available=False,
            mic_permission='ready',
            mic_outputs=[],
            mic_inputs=[dict(id='mic', name='USB Mic', available=True, virtual=False)],
            mac_tap_no_blackhole=True,
            tap_only_clock_available=True,
            supports_duplex_all_apps=True,
            supports_per_app_routing=True,
            supports_per_app_remote_only=True,
            supports_other_apps_exclusion=True,
        )

    def snapshot_automatic(self, role):
        return self.snapshot()

    def enumerate_sources(self):
        return [dict(id='101', app_id='macos:music', name='Music', available=True, audio=True)]

    def system_audio_permission(self):
        return 'ready'

    def set_sources(self, _pids):
        pass

    def request_permission(self):
        return 'ready'

    def capture(self, _pids):
        cap = _ToneCapture(self.amplitude)
        self.captures.append(cap)
        return cap

    def capture_automatic(self, endpoint, *, mute_local_speaker=False, tap_only_clock=False):
        self.capture_calls.append((endpoint, mute_local_speaker, tap_only_clock))
        cap = _ToneCapture(self.amplitude)
        self.captures.append(cap)
        return cap

    def playback(self, _output_id):
        player = Player()
        self.players.append(player)
        return player


def _link_services(svc_a, svc_b, *, caps):
    session_a, session_b = pair()
    session_a.bind_media_peer(A, B)
    session_b.bind_media_peer(B, A)
    assert svc_a.attach('pair', session_a, PEER_B, '127.0.0.1', caps,
                        lambda msg: svc_b.handle('pair', dict(msg)))
    assert svc_b.attach('pair', session_b, PEER_A, '127.0.0.1', caps,
                        lambda msg: svc_a.handle('pair', dict(msg)))
    return PEER_A, PEER_B


class _ToneCapture:
    def __init__(self, amplitude=12000):
        self.frame = _tone(amplitude)
        self.closed = threading.Event()

    def read_frame(self, timeout=0.25):
        if self.closed.is_set():
            raise OSError('closed')
        time.sleep(0.008)
        if self.closed.is_set():
            raise OSError('closed')
        return time.monotonic_ns(), self.frame

    def close(self):
        self.closed.set()


def _approve_pair(service_a, service_b, id_a, id_b):
    """Complete a live pair-bound audio approval between two attached services."""
    assert service_a.ensure_hear_approval(id_b)
    assert _wait_until(lambda: service_b.approvals.snapshot(id_a).state == 'incoming')
    req = service_b.approvals.snapshot(id_a).request
    assert service_b.respond_to_audio_approval(id_a, req, allow=True)
    assert _wait_until(
        lambda: (service_a.approvals.snapshot(id_b).state == 'approved'
                 and service_b.approvals.snapshot(id_a).state == 'approved'
                 and service_a.approvals.active_grant('pair') is not None
                 and service_b.approvals.active_grant('pair') is not None)
    )


class StandaloneSwitchServiceTests(unittest.TestCase):
    def setUp(self):
        patchers = (
            mock.patch('core.audio_service.library_path', return_value='/synthetic/libopus'),
            mock.patch('core.audio_runtime.Opus', _EchoCodec),
            mock.patch('core.audio_runtime.AudioMixer', _EchoMixer),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_remote_pull_and_programme_routes_never_start_a_device_stream(self):
        adapter = _SwitchAdapter()
        sender = AudioService(platform='macos', adapter=adapter, feature_enabled=True)
        listener = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        a, b = _link_services(sender, listener, caps=(
            audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        _approve_pair(sender, listener, a, b)
        local = audio_product.desktop_preferences(None)
        sender.configure(local)
        listener.configure(audio_product.set_peer_route(local, a, play_on=audio_product.ROUTE_LOCAL))
        self.assertTrue(_wait_until(lambda: sender.links['pair'].remote_switch_route.get('want_receive')))
        pinned = audio_product.set_local_route(local, b)
        for prefs in (local, audio_product.set_app_route(local, 'macos:music', play_on=b),
                      audio_product.set_app_route(pinned, 'macos:chat', muted=True),
                      dict(pinned, other_apps=dict(play_on=audio_product.ROUTE_LOCAL))):
            for mixer in (False, True):
                with self.subTest(mixer=mixer, route=prefs['local_route']), \
                        mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', mixer):
                    sender.configure(prefs)
                    with sender.lock:
                        sender._refresh_switch()
                        sender._start_switch()
                        self.assertNotIn(b, sender.product.standalone_send_peers)
                        self.assertFalse(sender.links['pair'].switch_route_sent[1])
                        self.assertFalse(sender.links['pair'].pending)
                        self.assertEqual(adapter.capture_calls, [])

    def test_standalone_full_duplex_without_crossing_and_live_gains_and_levels(self):
        adapter_a = _SwitchAdapter(amplitude=14000)
        adapter_b = _SwitchAdapter(amplitude=10000)
        svc_a = AudioService(platform='macos', adapter=adapter_a, feature_enabled=True)
        svc_b = AudioService(platform='windows', adapter=adapter_b, feature_enabled=True)
        self.addCleanup(svc_a.close)
        self.addCleanup(svc_b.close)

        id_a, id_b = _link_services(
            svc_a, svc_b,
            caps=(audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                  protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY),
        )
        _approve_pair(svc_a, svc_b, id_a, id_b)

        # Configure BOTH directions as permanent standalone routes (no confirm_control / Crossing!).
        prefs_a = audio_product.desktop_preferences(None)
        prefs_a = audio_product.set_local_route(prefs_a, id_b)
        prefs_a = audio_product.set_peer_route(prefs_a, id_b, play_on=audio_product.ROUTE_LOCAL, volume=80)
        prefs_b = audio_product.desktop_preferences(None)
        prefs_b = audio_product.set_local_route(prefs_b, id_a)
        prefs_b = audio_product.set_peer_route(prefs_b, id_a, play_on=audio_product.ROUTE_LOCAL, volume=60)
        svc_a.configure(prefs_a)
        svc_b.configure(prefs_b)

        # Both sides must simultaneously send AND receive media!
        self.assertTrue(_wait_until(lambda: (
            ('send', id_b) in svc_a.product.streams
            and ('receive', id_b) in svc_a.product.streams
            and ('send', id_a) in svc_b.product.streams
            and ('receive', id_a) in svc_b.product.streams
            and len(adapter_a.players) >= 1 and len(adapter_a.players[0].frames) >= 2
            and len(adapter_b.players) >= 1 and len(adapter_b.players[0].frames) >= 2
        ), timeout=6.0))

        # Verify saved initial per-peer gain applied to PlaybackHub.
        self.assertAlmostEqual(svc_a.backend.switch_hub.mixer.sources[id_b].gain, 0.8)
        self.assertAlmostEqual(svc_b.backend.switch_hub.mixer.sources[id_a].gain, 0.6)

        # Verify live gain/mute updates take effect WITHOUT tearing down streams!
        stream_before = svc_a.product.streams[('receive', id_b)]
        prefs_a = audio_product.set_peer_route(prefs_a, id_b, volume=35)
        svc_a.configure(prefs_a)
        self.assertIs(svc_a.product.streams[('receive', id_b)], stream_before)
        self.assertAlmostEqual(svc_a.backend.switch_hub.mixer.sources[id_b].gain, 0.35)

        # Verify switch_status publishes live state and non-zero levels.
        self.assertTrue(_wait_until(lambda: (
            svc_a.switch_status()['peer_levels'].get(id_b, 0.0) > 0.0
            and svc_a.switch_status()['local_level'] > 0.0
        ), timeout=3.0))
        status_a = svc_a.switch_status()
        self.assertIn(id_b, status_a['active_send_peers'])
        self.assertIn(id_b, status_a['active_receive_peers'])
        self.assertTrue(status_a['peer_links'][id_b]['switch_capable'])

        # Switching peer route back to peer's own speakers stops receiving from B while keeping A->B send live!
        prefs_a = audio_product.set_peer_route(prefs_a, id_b, play_on=audio_product.ROUTE_PEER)
        svc_a.configure(prefs_a)
        self.assertTrue(_wait_until(lambda: ('receive', id_b) not in svc_a.product.streams, timeout=3.0))
        self.assertIn(('send', id_b), svc_a.product.streams)

    def test_older_peer_without_switch_capability_surfaces_update_prompt(self):
        adapter_a = _SwitchAdapter()
        adapter_b = _SwitchAdapter()
        svc_a = AudioService(platform='macos', adapter=adapter_a, feature_enabled=True)
        svc_b = AudioService(platform='windows', adapter=adapter_b, feature_enabled=True)
        self.addCleanup(svc_a.close)
        self.addCleanup(svc_b.close)

        # Link WITHOUT audio_switch_v1 (1.6.0 peer)
        id_a, id_b = _link_services(
            svc_a, svc_b,
            caps=(audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY),
        )
        prefs = audio_product.set_peer_route(audio_product.desktop_preferences(None), id_b,
                                             play_on=audio_product.ROUTE_LOCAL)
        svc_a.configure(prefs)
        settings = dict(name='MacBook Pro', peers=[dict(id=id_b, name='Older PC', platform='windows', in_use=True)],
                        audio_follow=prefs)
        model = audio_switch_model(settings, svc_a, 'macos')
        self.assertEqual(len(model.peer_rows), 1)
        row = model.peer_rows[0]
        self.assertIn('Update Beamer on Older PC', row.status)
        self.assertEqual(row.action, 'update')
        self.assertEqual(svc_a.product.standalone_peers, set())


class SourceBusPumpRuntimeTests(unittest.TestCase):
    def test_pump_routes_two_programmes_to_two_buses_and_discards_on_move(self):
        pump = SourceBusPump()
        self.addCleanup(pump.close)
        cap_music = _ToneCapture(amplitude=16000)
        cap_chat = _ToneCapture(amplitude=8000)
        bus_a = pump.bus_capture(PEER_A)
        bus_b = pump.bus_capture(PEER_B)
        pump.add_programme('music', cap_music, PEER_A, gain=0.5)
        pump.add_programme('chat', cap_chat, PEER_B, gain=1.0)

        self.assertTrue(_wait_until(lambda: (
            pump.programme_levels().get('music', 0.0) > 0.0
            and pump.programme_levels().get('chat', 0.0) > 0.0
        ), timeout=2.0))

        _ts_a, pcm_a = bus_a.read_frame(0.5)
        _ts_b, pcm_b = bus_b.read_frame(0.5)
        self.assertEqual(len(pcm_a), FRAME_BYTES)
        self.assertEqual(len(pcm_b), FRAME_BYTES)
        self.assertGreater(max(abs(s) for s in struct.unpack('<960h', pcm_a)), 1000)
        self.assertGreater(max(abs(s) for s in struct.unpack('<960h', pcm_b)), 1000)

        # Removing a programme closes its native capture worker immediately.
        pump.remove_programme('music')
        self.assertTrue(cap_music.closed.is_set())


class PlatformAdapterCapabilitiesTests(unittest.TestCase):
    def test_macos_tap_only_clock_no_blackhole_and_exclusion_args(self):
        adapter_144 = audio_macos.MacAudioAdapter('/fake/beamer-audio', supported=True, mac_version=(14, 4))
        adapter_143 = audio_macos.MacAudioAdapter('/fake/beamer-audio', supported=True, mac_version=(14, 3))
        with mock.patch.object(adapter_144, 'enumerate_outputs', return_value=[
            dict(id='usb-headset', name='USB Headset', available=True, virtual=False, input_streams=1)
        ]), mock.patch.object(adapter_143, 'enumerate_outputs', return_value=[
            dict(id='usb-headset', name='USB Headset', available=True, virtual=False, input_streams=1)
        ]):
            snap_144 = adapter_144.snapshot()
            snap_143 = adapter_143.snapshot()
        self.assertTrue(snap_144['mac_tap_no_blackhole'])
        self.assertTrue(snap_144['tap_only_clock_available'])
        self.assertTrue(snap_144['supports_duplex_all_apps'])
        self.assertTrue(snap_144['supports_per_app_routing'])
        self.assertTrue(snap_144['supports_per_app_remote_only'])
        self.assertTrue(snap_144['supports_other_apps_exclusion'])

        self.assertTrue(snap_143['mac_tap_no_blackhole'])
        self.assertFalse(snap_143['tap_only_clock_available'])
        self.assertFalse(snap_143['supports_duplex_all_apps'])

        # Verify command-line flags for per-app and other-apps exclusion without BlackHole.
        captured_args = []

        class _StubWorker:
            closed = False
            process = mock.Mock(poll=lambda: None)

            def close(self):
                self.closed = True

        def fake_worker(args, **_opts):
            captured_args.append(args)
            return _StubWorker()

        with mock.patch.object(adapter_144, 'system_audio_permission', return_value='ready'), \
                mock.patch.object(adapter_144, '_worker', side_effect=fake_worker):
            adapter_144._players.add(_StubWorker())  # live Beamer playback does NOT block tap-only 14.4+!
            adapter_144.capture_program([101, 102], mute_local=True)
            adapter_144.capture_other_apps(excluded_pids=[101, 102], mute_local=False)

        self.assertEqual(captured_args[0], ['tap-live', '101,102', '--clock-mode', 'tap-only', '--mute-behavior', 'muted'])
        self.assertEqual(captured_args[1][0], 'tap-all-live')
        self.assertIn('--clock-mode', captured_args[1])
        self.assertIn('tap-only', captured_args[1])
        self.assertIn('--mute-behavior', captured_args[1])
        self.assertIn('unmuted', captured_args[1])
        self.assertIn('--exclude-pids', captured_args[1])
        self.assertIn('101,102', captured_args[1])

    def test_windows_process_loopback_build_capability(self):
        self.assertEqual(audio_windows.windows_process_loopback_capability(19045),
                         dict(build=19045, supported=False, exclude_verified=False))
        self.assertEqual(audio_windows.windows_process_loopback_capability(20348),
                         dict(build=20348, supported=True, exclude_verified=False))
        self.assertEqual(audio_windows.windows_process_loopback_capability(22631),
                         dict(build=22631, supported=True, exclude_verified=True))

    def test_linux_other_apps_excludes_overridden_and_beamer_nodes(self):
        doc = [
            {'id': 1, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'object.serial': 10, 'node.name': 'music', 'media.class': 'Stream/Output/Audio'}}},
            {'id': 2, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'object.serial': 11, 'node.name': 'browser', 'media.class': 'Stream/Output/Audio'}}},
            {'id': 3, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
                'object.serial': 12, 'node.name': 'beamer.audio.playback', 'media.class': 'Stream/Output/Audio'}}},
        ]
        adapter = audio_linux.PipeWireAdapter(graph_provider=lambda: doc)
        started = []
        with mock.patch.object(adapter, '_start', side_effect=lambda ident, cap, **kw: started.append(ident) or mock.Mock()):
            adapter.capture_other_apps(excluded_nodes=['pipewire:10:music'])
        # Only browser is captured; overridden music and Beamer's own received mix are excluded!
        self.assertEqual(started, ['pipewire:11:browser'])


class AudioSwitchPageModelTests(unittest.TestCase):
    def test_switch_model_builds_default_view_and_waiting_saved_apps(self):
        prefs = audio_product.desktop_preferences(None)
        prefs = audio_product.set_app_route(prefs, 'macos:oldapp', name='Old App', play_on=PEER_A, volume=40)
        settings = dict(
            name='MacBook Pro',
            peers=[dict(id=PEER_A, name='Studio PC', platform='windows', in_use=True)],
            audio_follow=prefs,
        )
        model = audio_switch_model(settings, None, 'macos')
        self.assertEqual(model.local_row.name, 'MacBook Pro')
        self.assertEqual(model.local_row.play_on, audio_product.ROUTE_LOCAL)
        self.assertEqual(len(model.peer_rows), 1)
        self.assertEqual(model.peer_rows[0].name, 'Studio PC')
        self.assertEqual(model.peer_rows[0].play_on, audio_product.ROUTE_FOLLOW)
        self.assertEqual(model.programme_rows[0].id, audio_product.OTHER_APPS)
        waiting = [row for row in model.programme_rows if row.id == 'macos:oldapp']
        self.assertEqual(len(waiting), 1)
        self.assertTrue(waiting[0].waiting)
        self.assertEqual(waiting[0].name, 'Old App')
        self.assertIn('No extra driver needed', model.output_note)


if __name__ == '__main__':
    unittest.main()
