"""Stage 2 tests: standalone AudioService switch/duplex, live gains/levels, SourceBusPump, and platform adapters."""

import math
import os
import struct
import threading
import time
import unittest
from unittest import mock

from core import audio_linux, audio_macos, audio_product, audio_windows, feature_flags, protocol, setup_once
from core.audio_codec import FRAME_BYTES, SAMPLES
from core.audio_engine import AudioMixer, pcm_level
from core.audio_page_model import audio_switch_model
from core.audio_runtime import SourceBusPump
from core.audio_service import AudioService
from core.audio_wire import STREAM_KIND_MIC, make_stream_id
from core.tests import made_up_time, test_link
from core.tests.test_audio_control_visits import AutomaticAdapter
from core.tests.test_audio_security import A, B, C, TOKEN, pair
from core.tests.test_audio_service import Player, SyntheticCodec, SyntheticMixer

PEER_A = protocol.id_text(A)
PEER_B = protocol.id_text(B)
PEER_C = protocol.id_text(C)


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
        self.outputs = [dict(id='headphones', name='Headphones', available=True, virtual=False)]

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
            outputs=list(self.outputs),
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

    def playback(self, output_id):
        player = Player()
        player.output_id = output_id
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


class _SharedApps(_SwitchAdapter):
    """Record only the per-process guards. A system or device mute would be a test failure."""

    def __init__(self):
        super().__init__()
        self.apps = {'music': 101, 'chat': 202}

    def enumerate_sources(self):
        return [dict(id=str(pid), app_id=name, name=name.title(), audio=True)
                for name, pid in self.apps.items()]

    def capture_program(self, ids, *, mute_local):
        capture = _ToneCapture()
        capture.frame = struct.pack('<hh', 2566, 2566) * SAMPLES
        self.captures.append((ids[0], mute_local, capture))
        return capture

    def monitors(self):
        programmes = (item for item in self.captures if isinstance(item, tuple))
        return {pid: muted for pid, muted, worker in programmes if not worker.closed.is_set()}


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


@made_up_time.each_test
class PairedPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))
        self.ends = {}
        self.peers = {}
        for own, other in ((PEER_A, PEER_B), (PEER_B, PEER_A)):
            self.peers[own] = [dict(id=other, token=TOKEN, platform='windows')]
            def send(target, message, source=own):
                self.ends[target].receive(source, protocol.key_id(TOKEN), message)
                return True
            self.ends[own] = setup_once.Setup(
                mock.Mock(load=lambda: {}), lambda ident=own: self.peers[ident], send,
                lambda *_: True, lambda *_: False, own_id=own)

    def connect(self, adapter):
        a = AudioService(adapter=adapter(), feature_enabled=True)
        b = AudioService(adapter=adapter(), feature_enabled=True)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        _link_services(a, b, caps=(audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY, protocol.MEDIA_SETUP_CAPABILITY,
                                   protocol.AUDIO_SWITCH_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY))
        return a, b

    def configure(self, service, own, prefs):
        service.configure(prefs, self.peers[own], own_id=own, setup=self.ends[own])

    def test_pinning_one_app_during_follow_waits_for_consent_then_shares_the_same_stream(self):
        pc, mac = self.connect(_SharedApps)
        pc.platform = pc.product.platform = 'windows'
        mac.platform = mac.product.platform = 'macos'
        follow = audio_product.set_local_route({}, 'follow')
        hearing = audio_product.set_peer_route({}, PEER_A, play_on='follow')
        send = audio_product.set_local_mix(follow, mute_shared_here=True)
        self.configure(pc, PEER_A, send)
        self.configure(mac, PEER_B, hearing)
        _approve_pair(pc, mac, PEER_A, PEER_B)
        sa, sb = pc.links['pair'].session, mac.links['pair'].session
        self.assertTrue(mac.confirm_control('pair', sb, 1, role='controller'))
        self.assertTrue(pc.confirm_control('pair', sa, 1, role='controlled'))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True, 202: True}))
        self.assertTrue(pc.product.streams['send', PEER_B].automatic)
        pinned = audio_product.set_app_route(send, 'music', play_on=PEER_B)
        self.assertTrue(self.ends[PEER_A].change_many(audio_product.audio_setup_changes(send, pinned)))
        self.configure(pc, PEER_A, pinned)
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {202: True}))
        self.assertTrue(self.ends[PEER_B].answer(PEER_A, 'audio_switch_receive', True))
        self.configure(mac, PEER_B, hearing)
        self.configure(pc, PEER_A, pinned)
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True, 202: True}))
        self.assertTrue(pc.product.streams['send', PEER_B].switch)
        self.assertTrue(pc.end_control('pair', sa))
        self.assertTrue(mac.end_control('pair', sb))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True}))
        self.assertTrue(pc.product.streams['send', PEER_B].switch)

    def test_outgoing_permission_alone_does_not_leave_incoming_sound_connecting(self):
        mac, pc = self.connect(_SwitchAdapter)
        prefs = audio_product.set_peer_route(dict(local_route=PEER_A), PEER_A,
                                              play_on=audio_product.ROUTE_LOCAL)
        self.ends[PEER_B].change_many(audio_product.audio_setup_changes({}, prefs))
        self.assertTrue(self.ends[PEER_A].answer(PEER_B, 'audio_switch_receive', True))
        self.configure(pc, PEER_B, prefs)
        settings = dict(audio_follow=prefs, peers=[dict(id=PEER_A, name='Laptop')])
        row = audio_switch_model(settings, pc, 'windows').peer_rows[0]
        self.assertEqual(row.action, 'ask', row.status)
        self.assertIn('approval', row.status)

    def test_setup_only_receiver_reports_missing_sound_and_sender_stops_retrying(self):
        mac, pc = self.connect(_SwitchAdapter)
        send = audio_product.desktop_preferences(dict(local_route=PEER_B))
        receive = audio_product.desktop_preferences(dict(hear_controlled=False))
        self.ends[PEER_A].change_many(audio_product.audio_setup_changes({}, send))
        self.assertTrue(self.ends[PEER_B].answer(PEER_A, 'audio_switch_receive', True))
        settings = dict(audio_follow=receive, peers=[dict(id=PEER_A, name='Laptop')])
        self.configure(pc, PEER_B, receive)
        with mock.patch('core.audio_runtime.STARTUP_SECONDS', .25), \
                mock.patch('core.audio_wire.AudioChannel.send', return_value=0):
            self.configure(mac, PEER_A, send)
            self.assertTrue(_wait_until(lambda: pc.adapter.players and pc.adapter.players[0].closed))
            row = audio_switch_model(settings, pc, 'windows').peer_rows[0]
            self.assertIn('No sound arrived', row.status)
            self.assertEqual(row.action_label, 'Try again')
            self.assertTrue(_wait_until(lambda: mac.switch_status()['peer_links'][PEER_B]['remote_blocker']))
            with mac.lock:
                mac._switch_retry_at = 0
                mac._start_switch()
                self.assertFalse(mac.links['pair'].pending)
        pc.resume()
        self.assertTrue(_wait_until(lambda: pc.adapter.players[-1].frames))

    def test_explicit_routes_only_and_withdraw_last_mixer_target(self):
        prefs = audio_product.desktop_preferences(dict(local_route=PEER_B, mic_enabled=True,
                                                app_routes={'music': {'play_on': PEER_B}}))
        with mock.patch.object(feature_flags, 'AUDIO_SWITCH_ENABLED', False):
            self.assertEqual(audio_product.audio_setup_changes({}, prefs), ())
        with mock.patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True):
            self.assertEqual(audio_product.audio_setup_changes({}, prefs), ((PEER_B, 'audio_switch_receive', True),))
            app_only = audio_product.set_local_route(prefs, audio_product.ROUTE_LOCAL)
            self.assertEqual(audio_product.audio_setup_changes(prefs, app_only), ())
            self.assertEqual(audio_product.audio_setup_changes(app_only, audio_product.reset_app_route(app_only, 'music')),
                             ((PEER_B, 'audio_switch_receive', False),))
        self.assertEqual(audio_product.audio_setup_changes({}, dict(destination=PEER_B)), ())

    def test_consent_starts_playback_only_on_this_pair_and_revoke_stops_it(self):
        a, b = self.connect(AutomaticAdapter)
        send = dict(capture_consent=True, destination=PEER_B, mic_enabled=True, mic_destination=PEER_B)
        receive = dict(enabled=False, destination=PEER_A, capture_consent=True, mic_enabled=True,
                       mic_destination=PEER_A)
        self.assertTrue(self.ends[PEER_A].change_many(audio_product.audio_setup_changes({}, send)))
        self.configure(b, PEER_B, receive)
        a.select_sources(pids=(42,))
        self.configure(a, PEER_A, send)
        self.assertFalse(a.product._allowed('send', PEER_B))
        self.assertFalse(a.product._allowed('mic_send', PEER_B))
        for feature, direction in (('audio_receive', 'receive'), ('mic_playback', 'mic_receive')):
            self.assertTrue(self.ends[PEER_B].answer(PEER_A, feature, True))
            self.configure(b, PEER_B, receive)
            self.configure(a, PEER_A, send)
            self.assertTrue(_wait_until(lambda: (direction, PEER_A) in b.product.streams))
        self.assertFalse(b.raw['enabled'])
        self.assertFalse(b.raw['sources'])
        self.assertFalse(b.raw['output'])
        self.assertFalse(b.product._allowed('send', PEER_A))
        self.assertFalse(b.product._allowed('mic_send', PEER_A))
        self.assertTrue(self.ends[PEER_B].revoke(PEER_A, 'audio_receive'))
        self.configure(b, PEER_B, receive)
        self.assertNotIn(('receive', PEER_A), b.product.streams)
        self.assertIn(('mic_receive', PEER_A), b.product.streams)
        self.peers[PEER_B][0]['token'] = protocol.id_text(b'z' * 32)
        self.configure(b, PEER_B, receive)
        self.assertFalse(b.product.streams)

    def test_declined_pc_to_mac_route_needs_review_as_well_as_unmute(self):
        pc, mac = self.connect(_SwitchAdapter)
        sender, receiver = self.ends[PEER_A], self.ends[PEER_B]
        feature = 'audio_switch_receive'
        send = audio_product.set_local_route({}, PEER_B)
        hear = audio_product.set_peer_route({}, PEER_A, play_on='local', muted=True)
        settings = dict(name='MacBook', peers=[dict(id=PEER_A, name='Desk PC', platform='windows')])

        def row(prefs):
            self.configure(mac, PEER_B, prefs)
            return audio_switch_model(dict(settings, audio_follow=prefs), mac, 'macos').peer_rows[0]

        self.assertTrue(sender.change_many(audio_product.audio_setup_changes({}, send)))
        self.assertTrue(receiver.answer(PEER_A, feature, False))
        self.assertEqual(sender.decision(PEER_B, feature), 'declined')
        self.configure(pc, PEER_A, send)
        muted = row(hear)
        self.assertTrue(muted.muted)
        self.assertIn('Sound from Desk PC is muted on MacBook', muted.status)
        self.assertIn('review', muted.status)
        self.assertFalse(pc.adapter.capture_calls)
        self.assertFalse(mac.adapter.players)

        hear = audio_product.set_peer_route(hear, PEER_A, muted=False)
        blocked = row(hear)
        self.assertFalse(blocked.muted)
        self.assertEqual(blocked.action, 'review_playback')
        self.assertFalse(pc.product.standalone_send_peers)
        self.assertTrue(receiver.review(PEER_A, feature))
        receiver.tick()
        sender.tick()
        self.assertFalse(row(hear).action)
        self.assertFalse(pc.adapter.capture_calls)
        self.assertTrue(receiver.answer(PEER_A, feature, True))
        row(hear)
        self.configure(pc, PEER_A, send)
        self.assertTrue(_wait_until(lambda: ('send', PEER_B) in pc.product.streams
                                    and ('receive', PEER_A) in mac.product.streams))
        self.assertTrue(pc.adapter.capture_calls)
        self.assertFalse(mac.adapter.capture_calls)
        self.assertEqual(mac.adapter.players[0].output_id, 'headphones')

    def test_switch_needs_only_paired_playback_and_does_not_authorise_the_reverse_route(self):
        a, b = self.connect(_SwitchAdapter)
        send = audio_product.desktop_preferences(dict(local_route=PEER_B))
        receive = audio_product.desktop_preferences(dict(local_route=PEER_A, hear_controlled=False))
        self.assertTrue(self.ends[PEER_A].change_many(audio_product.audio_setup_changes({}, send)))
        self.configure(a, PEER_A, send)
        settings = dict(audio_follow=send, peers=[dict(id=PEER_B, name='Desk', platform='windows')])
        row = audio_switch_model(settings, a, 'windows').local_row
        self.assertIn('Waiting for Desk', row.status)
        self.assertFalse(row.action)
        self.assertTrue(self.ends[PEER_B].answer(PEER_A, 'audio_switch_receive', True))
        self.configure(b, PEER_B, receive)
        self.configure(a, PEER_A, send)
        self.assertTrue(_wait_until(lambda: ('receive', PEER_A) in b.product.streams))
        self.assertEqual(b.adapter.players[0].output_id, 'headphones')
        self.assertFalse(b.adapter.capture_calls)
        self.assertIsNone(b.approvals.active_grant('pair'))
        muted = audio_product.set_peer_route(receive, PEER_A, muted=True)
        self.configure(b, PEER_B, muted)
        self.assertNotIn(('receive', PEER_A), b.product.streams)
        self.configure(b, PEER_B, receive)
        self.assertTrue(_wait_until(lambda: ('receive', PEER_A) in b.product.streams))
        self.assertTrue(self.ends[PEER_B].revoke(PEER_A, 'audio_switch_receive'))
        self.configure(b, PEER_B, receive)
        self.configure(a, PEER_A, send)
        self.assertFalse(b.product.streams)
        row = audio_switch_model(settings, a, 'windows').local_row
        self.assertIn('Desk declined audio', row.status)
        self.assertFalse(row.action)


@made_up_time.each_test
class StandaloneSwitchServiceTests(unittest.TestCase):
    def mixer_pair(self):
        pc = AudioService(platform='windows', adapter=_SharedApps(), feature_enabled=True)
        mac = AudioService(platform='macos', adapter=_SharedApps(), feature_enabled=True)
        self.addCleanup(pc.close)
        self.addCleanup(mac.close)
        a, b = _link_services(pc, mac, caps=(
            audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        _approve_pair(pc, mac, a, b)
        return pc, mac

    def test_meter_ticks_read_only_published_levels_and_skip_busy_routing(self):
        pc, mac = self.mixer_pair()
        pc.configure(audio_product.set_local_route({}, PEER_B))
        mac.configure(audio_product.set_peer_route({}, PEER_A, play_on='local'))
        self.assertTrue(_wait_until(lambda: mac.switch_status()['master_level'] > 0))
        with pc.lock, mac.lock:
            capture = pc.product.streams['send', PEER_B].worker.capture
            with mock.patch.object(capture, 'programme_levels', wraps=capture.programme_levels) as read_apps:
                self.assertGreater(pc.mixer_levels()['local_level'], 0)
                read_apps.assert_not_called()
                levels = pc.mixer_levels(include_programmes=True)
                self.assertGreater(levels['programme_levels']['music'], 0)
                self.assertEqual(levels['active_send_peers'], [PEER_B])
                read_apps.assert_called_once()
            incoming = mac.mixer_levels()
            self.assertGreater(incoming['peer_levels'][PEER_A], 0)
            self.assertGreater(incoming['master_level'], 0)
            self.assertEqual(incoming['active_receive_peers'], [PEER_A])
            result = []
            tick = threading.Thread(target=lambda: result.append(pc.mixer_levels()))
            tick.start()
            tick.join(timeout=1)
            self.assertEqual(result, [None])

    def test_default_and_fallback_respect_the_actual_device_limit_at_open_and_live(self):
        pc, mac = self.mixer_pair()
        hearing = audio_product.set_peer_route({}, PEER_A, play_on='local')
        hearing['output_levels'] = {'headphones': dict(volume=10, limit=20),
                                    'tv': dict(volume=90, limit=95), '': dict(volume=60, limit=70)}
        pc.configure(audio_product.set_local_route({}, PEER_B))
        for output in ('tv', ''):
            with self.subTest(output=output):
                prefs = audio_product.set_output_device(hearing, output)
                mac.configure(prefs)
                self.assertTrue(_wait_until(lambda: mac.backend.switch_hub and
                                           mac.backend.switch_hub.player.frames))
                hub = mac.backend.switch_hub
                self.assertEqual(hub.output_id, 'headphones')
                self.assertEqual(hub.mixer.master_gain, .20)
                mac.configure(audio_product.set_output_mix(prefs, volume=65))
                self.assertEqual(hub.mixer.master_gain, .20)
                settings = dict(audio_follow=mac.raw, peers=[dict(id=PEER_A, name='PC')])
                model = audio_switch_model(settings, mac, 'macos')
                self.assertEqual(model.output_selected, output)
                self.assertEqual(model.mix.volume, 20)
                self.assertEqual(model.mix.limit, 20)
                self.assertEqual(model.mix.configured_limit, 95 if output else 70)
                self.assertIn('Headphones', model.mix.note)
                self.assertEqual(mac.raw['output_levels']['headphones'], dict(volume=10, limit=20))

    def test_follow_and_fixed_listeners_share_one_output_ceiling(self):
        caps = (audio_product.CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY)
        listener = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(listener.close)
        senders = []
        for key, identity, peer in (('fixed', A, PEER_A), ('visit', B, PEER_B)):
            sender = AudioService(platform='windows', adapter=_SharedApps(), feature_enabled=True)
            self.addCleanup(sender.close)
            senders.append(sender)
            client, host = pair()
            client.bind_media_peer(C, identity)
            host.bind_media_peer(identity, C)
            self.assertTrue(listener.attach(key, client, peer, '127.0.0.1', caps,
                                            lambda msg, s=sender: s.handle('pair', dict(msg))))
            self.assertTrue(sender.attach('pair', host, PEER_C, '127.0.0.1', caps,
                                          lambda msg, k=key: listener.handle(k, dict(msg))))
            self.assertTrue(listener.ensure_hear_approval(peer))
            self.assertTrue(_wait_until(lambda: sender.approvals.snapshot(PEER_C).state == 'incoming'))
            request = sender.approvals.snapshot(PEER_C).request
            self.assertTrue(sender.respond_to_audio_approval(PEER_C, request, allow=True))
            self.assertTrue(_wait_until(lambda: listener.approvals.active_grant(key)
                                        and sender.approvals.active_grant('pair')))
        fixed, visit = senders
        prefs = audio_product.set_peer_route({}, PEER_A, play_on='local')
        prefs = audio_product.set_output_mix(prefs, volume=60, limit=70)
        listener.configure(prefs)
        fixed.configure(audio_product.set_local_route({}, PEER_C))
        self.assertTrue(_wait_until(lambda: listener.backend.switch_hub is not None))
        pinned = listener.backend.switch_hub
        self.assertEqual(pinned.mixer.master_gain, .6)
        visit.configure(audio_product.set_local_route({}, 'follow'))
        client, host = listener.links['visit'].session, visit.links['pair'].session
        self.assertTrue(listener.confirm_control('visit', client, 1, role='controller'))
        self.assertTrue(visit.confirm_control('pair', host, 1, role='controlled'))
        self.assertTrue(_wait_until(lambda: listener.backend.automatic_hub is not None))
        followed = listener.backend.automatic_hub
        self.assertEqual(followed.output_id, pinned.output_id)
        self.assertEqual((pinned.mixer.master_gain, followed.mixer.master_gain), (.35, .35))
        listener.configure(audio_product.set_output_mix(prefs, limit=50))
        self.assertEqual((pinned.mixer.master_gain, followed.mixer.master_gain), (.25, .25))
        self.assertTrue(listener.end_control('visit', client))
        self.assertTrue(visit.end_control('pair', host))
        self.assertIs(listener.backend.switch_hub, pinned)
        self.assertEqual(pinned.mixer.master_gain, .5)

    def test_only_route_edits_clear_holds_on_the_affected_direction(self):
        pc, mac = self.mixer_pair()
        mac.configure(audio_product.desktop_preferences(None))
        prefs = audio_product.set_peer_route({}, PEER_B, play_on='local')
        pc.configure(prefs)
        link = pc.links['pair']
        self.assertTrue(_wait_until(lambda: link.remote_switch_route))
        with pc.lock:
            holds = dict(send='worker_failed', receive='sound_timeout')
            link.switch_holds.update(holds)
            prefs = audio_product.set_peer_route(prefs, PEER_B, volume=21)
            pc.configure(prefs)
            pc.configure(audio_product.set_local_mix(prefs, mute_shared_here=True))
            pc.configure(audio_product.set_output_mix(prefs, muted=True, limit=21, only=PEER_B))
            self.assertEqual(link.switch_holds, holds)
            pc.configure(audio_product.set_peer_route(prefs, PEER_B, muted=True))
            self.assertEqual(link.switch_holds, {'send': 'worker_failed'})
            link.switch_holds.update(holds)
            pc.configure(audio_product.set_local_route(pc.raw, PEER_B))
            self.assertEqual(link.switch_holds, {'receive': 'sound_timeout'})
            link.switch_holds.update(holds)
            pc._control('pair', dict(link.remote_switch_route, type='audio_switch_route',
                                     version=1, sequence=99, want_send=True))
            self.assertEqual(link.switch_holds, {'send': 'worker_failed'})

    def test_shared_mute_keeps_both_streams_live_and_restores_individual_choices(self):
        pc, mac = self.mixer_pair()
        pairs = ((pc, PEER_B), (mac, PEER_A))
        for service, peer in pairs:
            prefs = audio_product.set_local_route({}, peer)
            prefs = audio_product.set_peer_route(prefs, peer, play_on='local')
            service.configure(audio_product.set_app_route(prefs, 'chat', local_muted=True))
        self.assertTrue(_wait_until(lambda: all(
            svc.adapter.monitors() == {101: False, 202: True} and svc.switch_status()['master_level'] > 0
            for svc, _ in pairs)))
        for service, peer in pairs:
            with self.subTest(platform=service.platform):
                send = service.product.streams['send', peer].worker
                hear = service.product.streams['receive', peer]
                saved = audio_product.set_local_mix(service.raw, mute_shared_here=True, volume=50)
                service.configure(saved)
                self.assertTrue(_wait_until(lambda: service.adapter.monitors() == {101: True, 202: True}))
                service.adapter.apps['new'] = 303
                self.assertTrue(_wait_until(lambda: service.adapter.monitors().get(303)))
                with mock.patch.object(send.codec, 'encode', wraps=send.codec.encode) as encoded:
                    self.assertTrue(_wait_until(lambda: any(
                        struct.unpack_from('<hh', c.args[0]) == (3849, 3849) for c in encoded.call_args_list)))
                service.configure(audio_product.set_local_mix(saved, mute_shared_here=False))
                self.assertTrue(_wait_until(lambda: service.adapter.monitors() ==
                                           {101: False, 202: True, 303: False}))
                self.assertIs(service.product.streams['send', peer].worker, send)
                self.assertIs(service.product.streams['receive', peer], hear)
                self.assertFalse(service.adapter.capture_calls)
                # A quiet send has a quiet send meter even when individual apps are loud.
                service.configure(audio_product.set_local_mix(saved, volume=0))
                self.assertTrue(_wait_until(lambda: service.switch_status()['local_level'] == 0))
                self.assertGreater(service.switch_status()['programme_levels']['chat'], 0)

    def test_master_solo_and_direction_mutes_while_sending_both_ways(self):
        pc, mac = self.mixer_pair()
        pairs = ((pc, PEER_B), (mac, PEER_A))
        for service, peer in pairs:
            prefs = audio_product.set_peer_route({}, peer, play_on='local', volume=70)
            service.configure(audio_product.set_local_route(prefs, peer))
        for service, peer in pairs:
            with self.subTest(platform=service.platform):
                self.assertTrue(_wait_until(lambda: all(svc.switch_status()['master_level'] > 0
                                                       for svc, _ in pairs)))
                send = service.product.streams['send', peer]
                hear = service.product.streams['receive', peer]
                hub = service.backend.switch_hub
                frames = service.adapter.players[-1].frames
                before = service.links['pair'].switch_route_sent
                prefs = audio_product.set_output_mix(service.raw, volume=82, limit=45, muted=True)
                service.configure(prefs)
                self.assertEqual(hub.mixer.master_gain, .45)
                self.assertTrue(hub.mixer.master_muted)
                count = len(frames)
                self.assertTrue(_wait_until(lambda: len(frames) > count + 5))
                self.assertFalse(any(any(pcm) for pcm, _ in frames[count + 2:]))
                self.assertGreater(service.switch_status()['peer_levels'][peer], 0.)
                service.configure(audio_product.set_output_mix(prefs, only=PEER_C, muted=False))
                self.assertEqual(hub.mixer.sources[peer].gain, 0)
                prefs = audio_product.set_output_mix(prefs, muted=False)
                service.configure(prefs)
                self.assertEqual(hub.mixer.sources[peer].gain, .7)
                self.assertIs(service.product.streams['receive', peer], hear)
                self.assertIs(service.product.streams['send', peer], send)
                self.assertEqual(service.links['pair'].switch_route_sent, before)
                self.assertTrue(_wait_until(lambda: any(any(pcm) for pcm, _ in frames[count + 6:])))
                service.configure(audio_product.set_local_mix(prefs, muted=True))
                self.assertTrue(_wait_until(lambda: not service.adapter.monitors()))
                self.assertNotIn(('send', peer), service.product.streams)
                self.assertIs(service.product.streams['receive', peer], hear)
                service.configure(prefs)
                self.assertTrue(_wait_until(lambda: ('send', peer) in service.product.streams))
                resumed = service.product.streams['send', peer]
                service.configure(audio_product.set_peer_route(prefs, peer, muted=True))
                self.assertTrue(_wait_until(lambda: ('receive', peer) not in service.product.streams))
                self.assertIs(service.product.streams['send', peer], resumed)
                service.configure(prefs)
                self.assertTrue(_wait_until(lambda: ('receive', peer) in service.product.streams))
                self.assertEqual(service.backend.switch_hub.mixer.master_gain, .45)
                self.assertEqual(service.backend.switch_hub.mixer.sources[peer].gain, .7)

    def test_pending_output_open_uses_latest_master_and_peer_gain_before_first_sample(self):
        pc, mac = self.mixer_pair()
        opened, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        playback = mac.adapter.playback

        def delayed(device):
            opened.set()
            resume.wait(5.)
            return playback(device)

        mac.adapter.playback = delayed
        mac.configure(audio_product.set_peer_route({}, PEER_A, play_on='local'))
        pc.configure(audio_product.set_local_route({}, PEER_B))
        self.assertTrue(opened.wait(4.0))
        prefs = audio_product.set_peer_route(mac.raw, PEER_A, volume=28)
        mac.configure(audio_product.set_output_mix(prefs, muted=True, limit=41))
        resume.set()
        self.assertTrue(_wait_until(lambda: mac.adapter.players and len(mac.adapter.players[0].frames) > 5))
        mixer = mac.backend.switch_hub.mixer
        self.assertTrue(mixer.master_muted)
        self.assertEqual(mixer.master_gain, .41)
        self.assertEqual(mixer.sources[PEER_A].gain, .28)
        self.assertFalse(any(any(pcm) for pcm, _ in mac.adapter.players[0].frames))

    def test_follow_app_joins_fixed_send_only_for_the_approved_visit(self):
        pc, mac = self.mixer_pair()
        prefs = audio_product.set_app_route(dict(local_route=PEER_B), 'chat', play_on='follow')
        pc.configure(audio_product.set_local_mix(prefs, mute_shared_here=True))
        mac.configure(audio_product.set_peer_route({}, PEER_A, play_on='local'))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True}))
        pinned = pc.product.streams['send', PEER_B]
        sa, sb = pc.links['pair'].session, mac.links['pair'].session
        self.assertTrue(mac.confirm_control('pair', sb, 1, role='controller'))
        self.assertTrue(pc.confirm_control('pair', sa, 1, role='controlled'))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True, 202: True}))
        self.assertTrue(mac.end_control('pair', sb))
        self.assertTrue(pc.end_control('pair', sa))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True}))
        self.assertIs(pc.product.streams['send', PEER_B], pinned)

    def test_changing_local_monitoring_during_plain_follow_keeps_the_same_approved_visit(self):
        for platform in ('windows', 'macos'):
            with self.subTest(platform=platform):
                pc, mac = self.mixer_pair()
                sender, listener = (pc, mac) if platform == 'windows' else (mac, pc)
                sender.configure(audio_product.set_local_route({}, 'follow'))
                listener.configure(audio_product.desktop_preferences(None))
                self.assertTrue(listener.confirm_control('pair', listener.links['pair'].session, 1,
                                                         role='controller'))
                self.assertTrue(sender.confirm_control('pair', sender.links['pair'].session, 1,
                                                       role='controlled'))
                self.assertTrue(_wait_until(lambda: listener.switch_status()['master_level'] > 0))
                self.assertEqual(len(sender.adapter.capture_calls), 1)
                original = sender.adapter.captures[0]
                visit = sender._automatic
                for local_mute in (platform == 'windows', platform != 'windows'):
                    sender.configure(audio_product.set_local_mix(sender.raw, mute_shared_here=local_mute))
                    self.assertTrue(_wait_until(lambda: sender.adapter.monitors() == {
                        101: local_mute, 202: local_mute}))
                    self.assertTrue(original.closed.is_set())
                    self.assertTrue(_wait_until(lambda: listener.switch_status()['master_level'] > 0))
                    self.assertEqual(sender._automatic, visit)
                self.assertEqual(len(sender.adapter.capture_calls), 1)

    def test_follow_without_the_switch_preserves_the_chosen_app_when_muting_here(self):
        pc = AudioService(platform='windows', adapter=_SharedApps(), feature_enabled=True)
        mac = AudioService(platform='macos', adapter=_SharedApps(), feature_enabled=True)
        self.addCleanup(pc.close)
        self.addCleanup(mac.close)
        a, b = _link_services(pc, mac, caps=(audio_product.CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY))
        _approve_pair(pc, mac, a, b)
        mac.configure(audio_product.desktop_preferences(None))
        pc.configure(audio_product.set_local_mix(dict(capture_app='music'), mute_shared_here=True))
        self.assertTrue(mac.confirm_control('pair', mac.links['pair'].session, 1, role='controller'))
        self.assertTrue(pc.confirm_control('pair', pc.links['pair'].session, 1, role='controlled'))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: True}))
        pc.configure(audio_product.set_local_mix(pc.raw, mute_shared_here=False))
        self.assertTrue(_wait_until(lambda: pc.adapter.monitors() == {101: False}))
        self.assertTrue(_wait_until(lambda: mac.switch_status()['master_level'] > 0))
        self.assertEqual({pid for pid, _, _ in pc.adapter.captures}, {101})
        self.assertFalse(pc.adapter.capture_calls)

    def mac_to_windows(self):
        mac = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        pc = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(mac.close)
        self.addCleanup(pc.close)
        a, b = _link_services(mac, pc, caps=(audio_product.CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        mac.configure(audio_product.set_local_route({}, b))
        prefs = audio_product.set_peer_route({}, a, play_on=audio_product.ROUTE_LOCAL)
        pc.configure(prefs)
        settings = dict(audio_follow=prefs, peers=[dict(id=a, name='Laptop')])
        return mac, pc, settings

    def test_missing_offer_times_out_and_retry_allows_a_fresh_connection(self):
        mac, pc, settings = self.mac_to_windows()
        post = mac.links['pair'].post
        mac.links['pair'].post = lambda msg: msg['type'] == 'audio_offer' or post(msg)

        def row():
            return audio_switch_model(settings, pc, 'windows').peer_rows[0]

        with mock.patch('core.audio_service.OFFER_SECONDS', .4):
            _approve_pair(mac, pc, PEER_A, PEER_B)
            self.assertTrue(_wait_until(lambda: row().status == 'Connecting sound…'))
            self.assertTrue(_wait_until(lambda: row().action_label == 'Try again', 1), row().status)
            self.assertIn('No sound arrived', row().status)
            self.assertTrue(_wait_until(lambda: mac.switch_status()['peer_links'][PEER_B]['send_blocker']
                                        == 'connection_timeout', 1))
        mac.links['pair'].post = post
        pc.resume()
        self.assertTrue(_wait_until(lambda: row().live))

    def test_windows_opens_the_negotiated_udp_return_path_before_accepting(self):
        mac, pc, _ = self.mac_to_windows()
        post = pc.links['pair'].post
        probes = []

        def accept(message):
            if message['type'] == 'audio_accept':
                sock = mac.links['pair'].pending[message['stream']][0]
                try:
                    probes.append(sock.recvfrom(1024))
                except BlockingIOError:
                    probes.append(None)
            return post(message)

        pc.links['pair'].post = accept
        _approve_pair(mac, pc, PEER_A, PEER_B)
        self.assertTrue(_wait_until(lambda: pc.adapter.players and pc.adapter.players[0].frames))
        port = pc.product.streams['receive', PEER_A].worker.sock.getsockname()[1]
        self.assertEqual(probes, [(b'', ('127.0.0.1', port))])

    def test_windows_switch_accepts_absent_saved_output_and_plays_physical_fallback_when_default_is_virtual(self):
        from core import audio_windows

        mac = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        pc_adapter = _SwitchAdapter()
        cable = dict(available=True, interface_name='VB-Audio Virtual Cable',
                     container_id='{0A1B2C3D-0000-0000-0000-000000000001}')
        outputs = [
            dict(id='rog', name='ROG PG348Q', available=True, default=False,
                 interface_name='NVIDIA High Definition Audio'),
            dict(id='arctis', name='Arctis Nova Pro Wireless', available=True, default=False,
                 interface_name='Arctis Nova Pro Wireless'),
            dict(cable, id='cable-16ch', name='CABLE In 16ch', default=False),
            dict(cable, id='cable-in', name='CABLE Input', default=True),
        ]
        opened = []
        base_snapshot = pc_adapter.snapshot

        def win_snapshot():
            state = base_snapshot()
            state['outputs'] = list(outputs)
            state['default_output'] = audio_windows._windows_default_output(outputs)
            return state

        def playback(endpoint):
            player = Player()
            player.output_id = endpoint
            opened.append((endpoint, player))
            pc_adapter.players.append(player)
            return player

        pc_adapter.snapshot = win_snapshot
        pc_adapter.snapshot_automatic = lambda _role: win_snapshot()
        pc_adapter.playback = playback

        pc = AudioService(platform='windows', adapter=pc_adapter, feature_enabled=True)
        self.addCleanup(mac.close)
        self.addCleanup(pc.close)
        a, b = _link_services(mac, pc, caps=(audio_product.CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        mac.configure(audio_product.set_local_route({}, b))
        pc_prefs = audio_product.set_peer_route(dict(output='missing-tv'), a, play_on=audio_product.ROUTE_LOCAL)
        pc.configure(pc_prefs)
        _approve_pair(mac, pc, a, b)

        self.assertTrue(_wait_until(lambda: opened and opened[0][1].frames), pc.switch_status())
        self.assertEqual(opened[0][0], 'arctis')
        self.assertEqual(pc.raw['output'], 'missing-tv')
        self.assertEqual(pc.product.standalone_blocker('receive', a), '')
        self.assertTrue(pc.snapshot(discover=False)['output_fallback_available'])

        # Reconnecting the saved TV switches back to it automatically.
        outputs.append(dict(id='missing-tv', name='LG TV SSCR2', available=True, default=True,
                            interface_name='NVIDIA High Definition Audio'))
        pc._outputs_changed()
        self.assertTrue(_wait_until(lambda: len(opened) == 2 and opened[0][1].closed and opened[1][1].frames))
        self.assertEqual(opened[1][0], 'missing-tv')

    def test_sender_sees_the_receivers_route_then_output_blocker_and_recovery(self):
        sender = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        listener = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        a, b = _link_services(sender, listener, caps=(audio_product.CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        prefs = audio_product.set_local_route({}, b)
        settings = dict(name='Laptop', peers=[dict(id=b, name='Studio PC')], audio_follow=prefs)
        sender.configure(prefs)
        listener.configure(audio_product.desktop_preferences(None))
        _approve_pair(sender, listener, a, b)

        def row():
            return audio_switch_model(settings, sender, 'macos').local_row

        self.assertTrue(_wait_until(lambda: 'Studio PC is not listening' in row().status))
        self.assertIn('set Play on for Laptop to This computer', row().status)
        with mock.patch.object(listener.adapter, 'playback', side_effect=PermissionError('private device')):
            listener.configure(audio_product.set_peer_route({}, a, play_on=audio_product.ROUTE_LOCAL))
            self.assertTrue(_wait_until(lambda: 'Audio playback is blocked' in row().status))
            self.assertIn('Studio PC', row().status)
            self.assertNotIn('private device', row().status)
        listener.resume()
        self.assertTrue(_wait_until(lambda: row().live))
        self.assertEqual(row().status, 'Playing on Studio PC')

    def setUp(self):
        patchers = (
            mock.patch('core.audio_service.library_path', return_value='/synthetic/libopus'),
            mock.patch('core.audio_runtime.Opus', _EchoCodec),
            mock.patch('core.audio_runtime.AudioMixer', _EchoMixer),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_pin_pc_during_visit_survives_return_to_mac(self):
        sink = _SwitchAdapter()
        mac = AudioService(platform='macos', adapter=sink, feature_enabled=True)
        pc = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(mac.close)
        self.addCleanup(pc.close)
        a, b = _link_services(mac, pc, caps=(
            audio_product.CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        _approve_pair(mac, pc, a, b)
        follow = audio_product.set_local_route({}, audio_product.ROUTE_FOLLOW)
        mac.configure(audio_product.set_peer_route(follow, b, play_on=audio_product.ROUTE_FOLLOW))
        pc.configure(follow)
        sa, sb = mac.links['pair'].session, pc.links['pair'].session
        self.assertTrue(mac.confirm_control('pair', sa, 1, role='controller'))
        self.assertTrue(pc.confirm_control('pair', sb, 1, role='controlled'))
        self.assertTrue(_wait_until(lambda: sink.players and sink.players[-1].frames))
        self.assertTrue(mac.product.streams['receive', b].automatic)

        pinned_pc = audio_product.set_peer_route(follow, b, play_on=audio_product.ROUTE_LOCAL)
        mac.configure(pinned_pc)
        self.assertNotIn(('receive', b), mac.product.streams)
        self.assertEqual(mac.product.automatic_blocker('receive', b), 'muted')
        pc.configure(audio_product.set_local_route(follow, a))
        self.assertEqual(pc.product.automatic_blocker('send', a), 'muted')
        self.assertTrue(_wait_until(lambda: mac.backend.switch_hub and sink.players[-1].frames))
        pinned = mac.product.streams['receive', b]
        self.assertTrue(pinned.switch)
        self.assertTrue(mac.end_control('pair', sa))
        self.assertTrue(pc.end_control('pair', sb))
        frames = sink.players[-1].frames
        count = len(frames)
        self.assertTrue(_wait_until(lambda: any(any(pcm) for pcm, _ in frames[count + 3:])))
        mac.configure(audio_product.set_local_route(pinned_pc, audio_product.ROUTE_LOCAL))
        self.assertTrue(mac.confirm_control('pair', sa, 2, role='controller'))
        self.assertTrue(pc.confirm_control('pair', sb, 2, role='controlled'))
        count = len(frames)
        self.assertTrue(_wait_until(lambda: any(any(pcm) for pcm, _ in frames[count + 3:])))
        self.assertIs(mac.product.streams['receive', b], pinned)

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

    def test_approved_programmes_use_distinct_inputs_and_never_fall_back_to_device_capture(self):
        class Programmes(_SwitchAdapter):
            chat_pid = 202

            def enumerate_sources(self):
                return super().enumerate_sources() + [
                    dict(id=str(self.chat_pid), app_id='macos:chat', name='Chat', audio=True)]

            def capture_program(self, ids, *, mute_local):
                capture = _ToneCapture()
                # Use different channels so the outgoing mix can be checked by effect.
                samples = (6000, 0) if ids == (101,) else (0, 4000)
                capture.frame = struct.pack('<hh', *samples) * SAMPLES
                self.captures.append((ids, mute_local, capture))
                return capture

        adapter = Programmes()
        sender = AudioService(platform='macos', adapter=adapter, feature_enabled=True)
        listener = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        a, b = _link_services(sender, listener, caps=(
            audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        prefs = audio_product.set_app_route({}, 'macos:music', play_on=b)
        prefs = audio_product.set_app_route(prefs, 'macos:chat', play_on=b)
        listener.configure(audio_product.set_peer_route({}, a, play_on=audio_product.ROUTE_LOCAL))
        sender.configure(prefs)
        self.assertFalse(adapter.captures)
        _approve_pair(sender, listener, a, b)

        def has_levels():
            levels = sender.switch_status()['programme_levels']
            return all(levels.get(name, 0.) > 0 for name in ('macos:music', 'macos:chat'))

        self.assertTrue(_wait_until(has_levels))
        self.assertTrue(_wait_until(lambda: listener.adapter.players and listener.adapter.players[0].frames))
        stream = sender.product.streams['send', b].worker
        with mock.patch.object(stream.codec, 'encode', wraps=stream.codec.encode) as encoded:
            def check_sample(left, right):
                encoded.reset_mock()
                self.assertTrue(_wait_until(lambda: any(
                    struct.unpack_from('<hh', call.args[0]) == (left, right)
                    for call in encoded.call_args_list)))

            check_sample(6000, 4000)
            prefs = audio_product.set_app_route(prefs, 'macos:music', volume=25)
            sender.configure(prefs)
            check_sample(1500, 4000)
            prefs = audio_product.set_app_route(prefs, 'macos:chat', muted=True)
            sender.configure(prefs)
            check_sample(1500, 0)
            self.assertTrue(_wait_until(lambda: all(c.closed.is_set() for ids, _, c in adapter.captures
                                                   if ids == (202,))))
            prefs = audio_product.set_app_route(prefs, 'macos:chat', muted=False, local_muted=True)
            sender.configure(prefs)
            self.assertTrue(_wait_until(lambda: any(mute for ids, mute, _ in adapter.captures if ids == (202,))))
            check_sample(1500, 4000)
            prefs = audio_product.set_local_route(prefs, b)
            prefs = audio_product.set_app_route(prefs, 'macos:chat', play_on=audio_product.ROUTE_LOCAL)
            sender.configure(prefs)
            adapter.chat_pid = 303
            check_sample(1500, 0)
            self.assertTrue(_wait_until(lambda: 'macos:chat' not in sender.switch_status()['programme_levels']))
            self.assertFalse(any(ids == (303,) for ids, _, _ in adapter.captures))
            self.assertFalse(adapter.capture_calls)

        sender.detach('pair')
        listener.detach('pair')
        self.assertFalse(sender.switch_status()['programme_levels'])
        self.assertTrue(_wait_until(lambda: all(c.closed.is_set() for _, _, c in adapter.captures)))
        saved = audio_product.desktop_preferences(prefs)
        sender.configure(saved)
        _link_services(sender, listener, caps=(
            audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
            protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY))
        self.assertTrue(_wait_until(lambda: sender.switch_status()['programme_levels'].get('macos:music', 0) > 0))
        self.assertFalse(any(ids == (303,) for ids, _, _ in adapter.captures))
        self.assertFalse(adapter.capture_calls)
        # Resetting the last exception keeps an individual meter for each active app.
        sender.configure(audio_product.set_local_route({}, b))
        self.assertTrue(_wait_until(has_levels))
        self.assertFalse(adapter.capture_calls)
        sender.configure(audio_product.set_local_mix(prefs, muted=True))
        self.assertTrue(_wait_until(lambda: all(c.closed.is_set() for _, _, c in adapter.captures)))
        self.assertFalse(sender.switch_status()['programme_levels'])

    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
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

        mic = svc_a.links['pair'].session.audio_offer(make_stream_id(STREAM_KIND_MIC), 40001, switch_route=1)
        self.assertFalse(svc_b.handle('pair', mic))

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
        self.assertFalse(status_a['capabilities']['supports_per_app_routing'])
        self.assertFalse(status_a['peer_links'][id_b]['remote_route']['per_app'])
        self.assertEqual(set(svc_a.product.streams), {('send', id_b), ('receive', id_b)})
        send_stream = svc_a.product.streams[('send', id_b)]
        prefs_a = audio_product.set_local_mix(prefs_a, volume=25)
        svc_a.configure(prefs_a)
        self.assertIs(svc_a.product.streams[('send', id_b)], send_stream)
        expected = pcm_level(_tone(3500))
        self.assertTrue(_wait_until(lambda: abs(svc_a.switch_status()['local_level'] - expected) < .01))

        # Switching peer route back to peer's own speakers stops receiving from B while keeping A->B send live!
        prefs_a = audio_product.set_peer_route(prefs_a, id_b, play_on=audio_product.ROUTE_PEER)
        svc_a.configure(prefs_a)
        self.assertTrue(_wait_until(lambda: ('receive', id_b) not in svc_a.product.streams, timeout=3.0))
        self.assertIn(('send', id_b), svc_a.product.streams)
        self.assertTrue(_wait_until(lambda: ('send', id_a) not in svc_b.product.streams
                                    and not svc_b.links['pair'].remote_switch_route['want_receive']))

    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
    def test_switch_moves_to_default_and_back_then_recovers_saved_approval(self):
        source, sink = _SwitchAdapter(), _SwitchAdapter()
        usb = dict(id='usb', name='USB DAC', available=True, virtual=False)
        sink.outputs.append(usb)
        sender = AudioService(platform='windows', adapter=source, feature_enabled=True)
        listener = AudioService(platform='macos', adapter=sink, feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        caps = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY)
        a, b = _link_services(sender, listener, caps=caps)
        _approve_pair(sender, listener, a, b)
        local = audio_product.desktop_preferences(None)
        hear = audio_product.set_peer_route(local, a, play_on=audio_product.ROUTE_LOCAL)
        listener.configure(hear)
        sender.configure(audio_product.set_local_route(local, b))

        def playing(output):
            live = [player for player in sink.players if not player.closed]
            return (len(live) == 1 and live[0].output_id == output
                    and any(any(pcm) for pcm, _ in live[0].frames))

        self.assertTrue(_wait_until(lambda: playing('headphones')))
        hear = dict(hear, output='usb')
        listener.configure(hear)
        self.assertTrue(_wait_until(lambda: playing('usb')))
        sink.outputs.remove(usb)
        listener._outputs_changed()
        self.assertTrue(_wait_until(lambda: playing('headphones')))
        model = audio_switch_model(dict(audio_follow=hear), listener, 'macos')
        self.assertIn('USB DAC', model.output_note)
        self.assertIn('Headphones', model.output_note)
        self.assertEqual(model.output_selected, 'usb')
        sink.outputs.append(usb)
        listener._outputs_changed()
        self.assertTrue(_wait_until(lambda: playing('usb')))
        self.assertFalse(listener.snapshot(discover=False)['output_status'])

        listener.configure(audio_product.set_peer_route(hear, a, muted=True))
        self.assertTrue(_wait_until(lambda: not sender.product.streams and not listener.product.streams
                                    and all(p.closed for p in sink.players)))
        self.assertFalse(listener.switch_status()['peer_levels'])
        self.assertFalse(listener.links['pair'].switch_streams)
        listener.configure(hear)
        self.assertTrue(_wait_until(lambda: playing('usb')))
        sender.detach('pair')
        listener.detach('pair')
        self.assertFalse(listener.switch_status()['peer_levels'])
        self.assertEqual(sender.switch_status()['local_level'], 0)
        _link_services(sender, listener, caps=caps)
        self.assertTrue(_wait_until(lambda: playing('usb')
                                    and len([c for c in source.captures if not c.closed.is_set()]) == 1))
        self.assertFalse(sink.captures)

    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
    def test_standalone_route_and_audio_use_the_authenticated_desktop_link(self):
        sender = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        listener = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        caps = [*test_link.CAPS, audio_product.CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY,
                protocol.AUDIO_SWITCH_CAPABILITY]
        machine = test_link.machine_with_peer(caps=caps)
        self.addCleanup(machine.stop)
        machine.responder._audio_service = listener
        side = test_link.Side(machine)
        side.identity = lambda: test_link.Side.identity(side, caps=caps)
        link = side.link(audio_service=sender)
        self.addCleanup(link.stop)
        link.start()
        a, b = protocol.id_text(side.own), protocol.id_text(machine.own)
        self.assertTrue(_wait_until(lambda: sender.links and listener.links))
        self.assertTrue(sender.ensure_hear_approval(b))
        self.assertTrue(_wait_until(lambda: listener.approvals.snapshot(a).state == 'incoming'))
        self.assertTrue(listener.respond_to_audio_approval(a, listener.approvals.snapshot(a).request, allow=True))
        local = audio_product.desktop_preferences(None)
        sender.configure(audio_product.set_local_route(local, b))
        listener.configure(audio_product.set_peer_route(local, a, play_on=audio_product.ROUTE_LOCAL))
        self.assertTrue(_wait_until(lambda: sender.switch_status()['peer_links'][b]['remote_route'].get('want_receive')
                                    and listener.switch_status()['peer_links'][a]['remote_route'].get('want_send')))
        self.assertTrue(_wait_until(lambda: listener.switch_status()['peer_levels'].get(a, 0) > 0))
        self.assertFalse(any(msg.get('type') in protocol.AUDIO_SWITCH_TYPES for msg in side.messages))

    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
    def test_second_link_for_same_peer_needs_its_own_confirmation(self):
        sender = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        listener = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        caps = (audio_product.CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY)
        a, b = _link_services(sender, listener, caps=caps)
        _approve_pair(sender, listener, a, b)
        second, _ = pair()
        second.bind_media_peer(A, B)
        sent = []
        self.assertTrue(sender.attach('second', second, b, '127.0.0.1', caps,
                                     lambda message: sent.append(message['type']) or True))
        sender.configure(audio_product.set_local_route(audio_product.desktop_preferences(None), b))
        self.assertTrue(_wait_until(lambda: 'audio_approval_sync' in sent))
        self.assertIsNone(sender.approvals.active_grant('second'))
        self.assertNotIn('audio_switch_route', sent)
        self.assertNotIn('audio_offer', sent)

    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
    def test_older_peer_without_switch_capability_surfaces_update_prompt(self):
        adapter_a = _SwitchAdapter()
        adapter_b = _SwitchAdapter()
        svc_a = AudioService(platform='macos', adapter=adapter_a, feature_enabled=True)
        svc_b = AudioService(platform='windows', adapter=adapter_b, feature_enabled=True)
        self.addCleanup(svc_a.close)
        self.addCleanup(svc_b.close)

        # The 1.6.1 release advertises approval and Follow without standalone sound.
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

        _approve_pair(svc_a, svc_b, id_a, id_b)
        svc_a.configure(audio_product.desktop_preferences({'hear_controlled': True}))
        svc_b.configure(audio_product.desktop_preferences(None))
        session_a, session_b = svc_a.links['pair'].session, svc_b.links['pair'].session
        self.assertTrue(svc_a.confirm_control('pair', session_a, 1, role='controller'))
        self.assertTrue(svc_b.confirm_control('pair', session_b, 1, role='controlled'))
        self.assertTrue(_wait_until(lambda: adapter_a.players and adapter_a.players[0].frames))
        self.assertEqual(set(svc_a.product.streams), {('receive', id_b)})
        self.assertEqual(set(svc_b.product.streams), {('send', id_a)})
        svc_a.end_control('pair', session_a)
        svc_b.end_control('pair', session_b)
        self.assertTrue(_wait_until(lambda: not svc_a.product.streams and not svc_b.product.streams))


@made_up_time.each_test
class SourceBusPumpRuntimeTests(unittest.TestCase):
    def test_visit_grant_never_includes_a_fixed_app_for_the_same_peer(self):
        from core.audio_programmes import ProgrammeCapture

        adapter = _SharedApps()
        prefs = audio_product.set_local_mix(dict(local_route=PEER_B), mute_shared_here=True)
        prefs = audio_product.set_app_route(prefs, 'music', play_on='follow')
        visit = ProgrammeCapture(adapter, 'windows', PEER_B, prefs, following=True)
        self.addCleanup(visit.close)
        visit.refresh()
        self.assertEqual(visit.inputs, {'music': ((101,), True)})

    def test_local_mute_guard_moves_between_destinations_and_releases_even_if_discovery_fails(self):
        from core.audio_programmes import ProgrammeCapture

        adapter = _SharedApps()
        prefs = audio_product.set_local_mix(dict(local_route=PEER_B), mute_shared_here=True)
        prefs = audio_product.set_app_route(prefs, 'music', play_on=PEER_A)
        old = ProgrammeCapture(adapter, 'windows', PEER_A, prefs)
        self.addCleanup(old.close)
        old.refresh()
        fixed = ProgrammeCapture(adapter, 'windows', PEER_B, prefs)
        self.addCleanup(fixed.close)
        fixed.refresh()
        self.assertEqual(fixed.inputs, {'chat': ((202,), True)})
        # The new destination is visited first. Its guard must see the old one closed.
        previous = next(worker for pid, _, worker in adapter.captures if pid == 101)
        moved = audio_product.set_app_route(prefs, 'music', play_on=PEER_B)
        fixed.configure(moved)
        old.configure(moved)
        service = mock.Mock(lock=threading.RLock())
        service.product.streams = {
            ('send', PEER_B): mock.Mock(worker=mock.Mock(capture=fixed)),
            ('send', PEER_A): mock.Mock(worker=mock.Mock(capture=old)),
        }
        capture = adapter.capture_program

        def acquire(ids, *, mute_local):
            self.assertTrue(previous.closed.is_set())
            return capture(ids, mute_local=mute_local)

        adapter.capture_program = acquire
        AudioService._refresh_programmes(service)
        self.assertFalse(old.inputs)
        self.assertEqual(set(fixed.inputs), {'music', 'chat'})
        fixed.configure(audio_product.set_app_route(moved, 'music', play_on='local'))
        adapter.enumerate_sources = mock.Mock(side_effect=OSError())
        AudioService._refresh_programmes(service)
        self.assertEqual(adapter.monitors(), {202: True})
        self.assertEqual(adapter.enumerate_sources.call_count, 4)

    def test_late_discovery_cannot_open_an_app_in_a_new_selection(self):
        from core.audio_programmes import ProgrammeCapture
        adapter = _SharedApps()
        prefs = audio_product.set_local_route({}, PEER_B)
        mix = ProgrammeCapture(adapter, 'windows', PEER_B, prefs)
        self.addCleanup(mix.close)
        discover = adapter.enumerate_sources

        def during_discovery():
            mix.configure(audio_product.set_local_mix(prefs, mute_shared_here=True))
            return discover()

        adapter.enumerate_sources = during_discovery
        mix.refresh()
        self.assertFalse(adapter.captures)
        mix.refresh()
        self.assertEqual(adapter.monitors(), {101: True, 202: True})

    def test_continuous_sine_survives_coarse_sender_wakes(self):
        from core import audio_runtime

        # A 15.625 ms Windows wake can cover two 10 ms capture frames.
        with mock.patch.object(threading.Thread, 'start'):
            pump = SourceBusPump()
        self.addCleanup(pump.close)
        pump.mixer.add_input('music', PEER_B)
        bus = pump.bus_capture(PEER_B)
        sent = []
        bus.push_frame = lambda stamp, pcm: sent.append(pcm)
        captured = []
        tick = 0

        def wake(timeout):
            nonlocal tick
            if tick == 32:
                return True
            tick += 1
            while len(captured) < tick * 100 // 64:
                start = len(captured) * SAMPLES
                samples = [round(16000 * math.sin(2 * math.pi * 997 * i / 48000))
                           for i in range(start, start + SAMPLES)]
                pcm = struct.pack('<960h', *(v for s in samples for v in (s, -s)))
                captured.append(pcm)
                pump.mixer.push('music', pcm)
            return False

        with mock.patch.object(pump._stop, 'wait', wake), \
                mock.patch.object(audio_runtime, 'sys', platform='win32'), \
                mock.patch.object(audio_runtime, 'WindowsAudioTask') as task, \
                mock.patch.object(audio_runtime.ctypes, 'WinDLL', create=True) as dll, \
                mock.patch.object(audio_runtime, 'time') as clock:
            dll.return_value.timeBeginPeriod.return_value = 0
            clock.monotonic.side_effect = lambda: tick / 64
            clock.monotonic_ns.side_effect = lambda: tick * 15_625_000
            pump._run_pump()
        dll.return_value.timeBeginPeriod.assert_called_once_with(1)
        dll.return_value.timeEndPeriod.assert_called_once_with(1)
        task.return_value.close.assert_called_once_with()
        self.assertEqual(len(sent), 50)
        self.assertTrue(sent == captured, 'sine frames dropped, reordered or replaced by silence')

    def test_discovery_retries_without_widening_a_single_app_or_publishing_retired_inputs(self):
        from core.audio_programmes import ProgrammeCapture

        source = _SwitchAdapter()
        rows = source.enumerate_sources() + [dict(id='102', app_id='macos:chat', name='Chat', audio=True)]
        source.enumerate_sources = mock.Mock(side_effect=[
            OSError(), rows, OSError(), OSError(), rows])
        source.capture_program = mock.Mock(side_effect=lambda *args, **kwargs: _ToneCapture())
        prefs = audio_product.set_local_route(dict(capture_app='macos:music'), PEER_B)
        mix = ProgrammeCapture(source, 'macos', PEER_B, prefs)
        self.addCleanup(mix.close)
        mix.refresh()
        source.capture_program.assert_called_once_with((101,), mute_local=False)
        self.assertEqual(source.enumerate_sources.call_count, 2)
        mix.refresh()
        self.assertEqual(source.enumerate_sources.call_count, 4)
        self.assertEqual(list(mix.inputs), ['macos:music'])
        mix.configure(audio_product.set_app_route(prefs, 'macos:music', local_muted=True))
        stale = _ToneCapture()
        def revoked(*args, **kwargs):
            mix.cancel()
            return stale
        source.capture_program.side_effect = revoked
        mix.refresh()
        self.assertTrue(stale.closed.is_set())
        self.assertFalse(mix.inputs)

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

    def test_pump_preserves_10ms_cadence_under_windows_15ms_timer_overshoot(self):
        from core.audio_codec import PERIOD, SAMPLES
        from core.audio_engine import AudioMixer

        class FakeOpus:
            def decode(self, payload):
                return bytes(FRAME_BYTES)

            def close(self):
                pass

        mixer = AudioMixer(decoder_factory=FakeOpus, spare_frames=4)
        self.addCleanup(mixer.close)
        mixer.add_source(PEER_B, delay=0.140, reserve_frames=14)

        # Simulate Windows' default 15.625 ms timer tick: every wait overshoots 10 ms.
        now = 0.0
        next_tick = PERIOD
        seq = 0
        render_at = 0.0
        while now < 5.0:
            now += 0.015625
            due, next_tick = SourceBusPump._pump_ticks(now, next_tick)
            for _ in range(due):
                mixer.push(PEER_B, (seq, seq * SAMPLES, int(now * 1e9), b'x'), now)
                seq += 1
            while render_at + PERIOD <= now + 1e-9:
                render_at += PERIOD
                mixer.render(render_at)

        self.assertEqual(seq, 500)
        stats = mixer.stats(PEER_B)
        self.assertEqual(stats['resets'], 0)
        self.assertEqual(stats['late'], 0)
        self.assertEqual(stats['missing'], 0)
        self.assertEqual(stats['buffer_holds'], 0)
        self.assertEqual(SourceBusPump._pump_ticks(0.005, 0.010), (0, 0.010))
        self.assertEqual(SourceBusPump._pump_ticks(5.0, 0.010), (1, 5.0 + PERIOD))

    def test_pump_sustains_100fps_wall_clock_cadence(self):
        pump = SourceBusPump()
        self.addCleanup(pump.close)
        bus = pump.bus_capture(PEER_B)
        start = time.monotonic()
        frames = 0
        while time.monotonic() - start < 2.0:
            bus.read_frame(0.1)
            frames += 1
        elapsed = time.monotonic() - start
        rate = frames / elapsed
        self.assertGreaterEqual(rate, 88.0)
        self.assertLessEqual(rate, 112.0)

    def test_pump_requests_windows_1ms_timer_and_pro_audio_task(self):
        from core import audio_runtime

        winmm = mock.Mock()
        winmm.timeBeginPeriod.return_value = 0
        task = mock.Mock()
        with mock.patch.object(audio_runtime.sys, 'platform', 'win32'), \
                mock.patch.object(audio_runtime.ctypes, 'WinDLL', return_value=winmm, create=True) as dll, \
                mock.patch.object(audio_runtime, 'WindowsAudioTask', return_value=task) as audio_task:
            pump = SourceBusPump()
            bus = pump.bus_capture(PEER_B)
            bus.read_frame(0.25)
            pump.close()
        dll.assert_called_once_with('winmm')
        winmm.timeBeginPeriod.assert_called_once_with(1)
        winmm.timeEndPeriod.assert_called_once_with(1)
        audio_task.assert_called_once_with()
        task.close.assert_called_once_with()

    def test_mix_pcm_frames_skips_silent_inputs_on_single_active_source(self):
        from core.audio_engine import _mix_pcm_frames

        tone = struct.pack('<960h', *([1200] * 960))
        silence = bytes(FRAME_BYTES)
        mixed = _mix_pcm_frames([(tone, 1.0), (silence, 1.0), (silence, 0.5)])
        self.assertIs(mixed, tone)

    def test_switch_hub_reports_playback_stats_and_drop_trace(self):
        from types import SimpleNamespace

        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        service = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        stats = {
            PEER_B: dict(late=12, lost=2, missing=4, plc=3, buffer_holds=38,
                         shed=0, silence=9, resets=5, quality='degraded'),
        }
        hub = SimpleNamespace(
            streams={PEER_B: object()},
            observation=lambda: dict(sources=stats, dropped=1, max_iteration_ms=3.5, render_late_ms=[1.2]),
        )
        service.backend.switch_hub = hub
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            status = service.snapshot()
        self.assertEqual(status['quality'], 'degraded')
        self.assertEqual(status['playback'][PEER_B]['resets'], 5)
        line = next(item for item in captured.output if 'audio_drop_trace ' in item)
        self.assertIn('"resets":5', line)
        self.assertIn('"buffer_holds":38', line)

    def test_programme_capture_propagates_permission_and_tap_format_errors_and_backs_off(self):
        from core.audio_macos import UnsupportedTapFormatError
        from core.audio_programmes import ProgrammeCapture

        prefs = audio_product.set_local_route(dict(capture_app='macos:music'), PEER_B)

        for error_cls, message in (
            (PermissionError, 'System audio permission denied'),
            (UnsupportedTapFormatError, 'Tap format is not stereo float PCM: 6 ch'),
        ):
            with self.subTest(error=error_cls.__name__):
                source = _SwitchAdapter()
                source.capture_program = mock.Mock(side_effect=error_cls(message))
                mix = ProgrammeCapture(source, 'macos', PEER_B, prefs)
                self.addCleanup(mix.close)
                with self.assertRaises(error_cls):
                    mix.refresh()
                self.assertTrue(mix.closed)
                self.assertTrue(mix.bus._closed.is_set())
                with self.assertRaises(error_cls):
                    mix.read_frame(0.1)
                # Subsequent refreshes must not respawn failing helpers.
                mix.refresh()
                self.assertEqual(source.capture_program.call_count, 1)

        # Transient open failures back off exponentially and reset when the target changes.
        now = [10.0]
        source = _SwitchAdapter()
        source.capture_program = mock.Mock(side_effect=OSError('app busy'))
        mix = ProgrammeCapture(source, 'macos', PEER_B, prefs)
        self.addCleanup(mix.close)
        with mock.patch('core.audio_programmes.time.monotonic', side_effect=lambda: now[0]):
            mix.refresh()
            self.assertEqual(source.capture_program.call_count, 1)
            # Within the 1 s backoff window: skipped.
            now[0] = 10.5
            mix.refresh()
            self.assertEqual(source.capture_program.call_count, 1)
            # After 1 s: second attempt fails, backing off to 2 s.
            now[0] = 11.1
            mix.refresh()
            self.assertEqual(source.capture_program.call_count, 2)
            now[0] = 12.5
            mix.refresh()
            self.assertEqual(source.capture_program.call_count, 2)
            # Changing target PID clears backoff immediately.
            source.enumerate_sources = mock.Mock(return_value=[
                dict(id='202', app_id='macos:music', name='Music', available=True, audio=True),
            ])
            source.capture_program.side_effect = lambda *args, **kwargs: _ToneCapture()
            mix.refresh()
            self.assertEqual(source.capture_program.call_count, 3)
            self.assertIn('macos:music', mix.inputs)

    def test_programme_capture_fatal_error_surfaces_blocker_in_audio_service(self):
        from core.audio_macos import UnsupportedTapFormatError

        caps = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                protocol.AUDIO_SWITCH_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        for error, expected_blocker in (
            (PermissionError('System audio permission denied'), 'sound_permission_denied'),
            (UnsupportedTapFormatError('Tap format is not stereo float PCM: 6 ch'), 'unsupported_sound_format'),
        ):
            with self.subTest(blocker=expected_blocker):
                with mock.patch('core.audio_service.library_path', return_value='synthetic'), \
                        mock.patch('core.audio_runtime.Opus', _EchoCodec), \
                        mock.patch('core.audio_runtime.AudioMixer', _EchoMixer):
                    sender_adapter = _SwitchAdapter()
                    sender_adapter.capture_program = mock.Mock(side_effect=error)
                    receiver_adapter = _SwitchAdapter()
                    sender = AudioService(platform='macos', adapter=sender_adapter, feature_enabled=True)
                    receiver = AudioService(platform='windows', adapter=receiver_adapter, feature_enabled=True)
                    self.addCleanup(sender.close)
                    self.addCleanup(receiver.close)
                    id_a, id_b = _link_services(sender, receiver, caps=caps)
                    _approve_pair(sender, receiver, id_a, id_b)
                    sender.configure(
                        audio_product.set_local_route(dict(capture_app='macos:music'), id_b),
                        [dict(id=id_b, name='PC')],
                    )
                    receiver.configure(
                        audio_product.set_peer_route({}, id_a, play_on=audio_product.ROUTE_LOCAL),
                        [dict(id=id_a, name='Mac')],
                    )
                    self.assertTrue(_wait_until(
                        lambda: sender.links['pair'].switch_holds.get('send') == expected_blocker,
                        timeout=4.0,
                    ), f'expected {expected_blocker}, got {sender.links["pair"].switch_holds}')
                    self.assertFalse(sender.product._paused)
                    calls_after_hold = sender_adapter.capture_program.call_count
                    time.sleep(0.15)
                    self.assertEqual(sender_adapter.capture_program.call_count, calls_after_hold)

    def test_switch_hub_peer_b_starvation_isolates_peer_a(self):
        caps = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                protocol.AUDIO_SWITCH_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        with mock.patch('core.audio_service.library_path', return_value='synthetic'), \
                mock.patch('core.audio_runtime.Opus', _EchoCodec), \
                mock.patch('core.audio_runtime.AudioMixer', _EchoMixer):
            listener = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
            sender_a = AudioService(platform='windows', adapter=_SwitchAdapter(amplitude=12000), feature_enabled=True)
            sender_b = AudioService(platform='windows', adapter=_SwitchAdapter(amplitude=9000), feature_enabled=True)
            self.addCleanup(listener.close)
            self.addCleanup(sender_a.close)
            self.addCleanup(sender_b.close)

            # Link Peer A first so Peer A creates listener.backend.switch_hub.
            sess_ca, sess_ac = pair()
            sess_ca.bind_media_peer(C, A)
            sess_ac.bind_media_peer(A, C)
            self.assertTrue(listener.attach('link_a', sess_ca, PEER_A, '127.0.0.1', caps,
                                            lambda msg: sender_a.handle('link_a', dict(msg))))
            self.assertTrue(sender_a.attach('link_a', sess_ac, PEER_C, '127.0.0.1', caps,
                                            lambda msg: listener.handle('link_a', dict(msg))))

            sess_cb, sess_bc = pair()
            sess_cb.bind_media_peer(C, B)
            sess_bc.bind_media_peer(B, C)
            self.assertTrue(listener.attach('link_b', sess_cb, PEER_B, '127.0.0.1', caps,
                                            lambda msg: sender_b.handle('link_b', dict(msg))))
            self.assertTrue(sender_b.attach('link_b', sess_bc, PEER_C, '127.0.0.1', caps,
                                            lambda msg: listener.handle('link_b', dict(msg))))

            for sender, peer_id, link_key in ((sender_a, PEER_A, 'link_a'), (sender_b, PEER_B, 'link_b')):
                self.assertTrue(listener.ensure_hear_approval(peer_id))
                self.assertTrue(_wait_until(lambda s=sender: s.approvals.snapshot(PEER_C).state == 'incoming'))
                req = sender.approvals.snapshot(PEER_C).request
                self.assertTrue(sender.respond_to_audio_approval(PEER_C, req, allow=True))
                self.assertTrue(_wait_until(
                    lambda s=sender, p=peer_id, k=link_key: (
                        listener.approvals.active_grant(k) is not None
                        and s.approvals.active_grant(k) is not None)))

            prefs_listener = audio_product.set_peer_route(
                audio_product.set_peer_route({}, PEER_A, play_on=audio_product.ROUTE_LOCAL),
                PEER_B, play_on=audio_product.ROUTE_LOCAL,
            )
            listener.configure(prefs_listener, [dict(id=PEER_A, name='PC A'), dict(id=PEER_B, name='PC B')])
            sender_a.configure(audio_product.set_local_route({}, PEER_C), [dict(id=PEER_C, name='Mac')])
            self.assertTrue(_wait_until(
                lambda: ('receive', PEER_A) in listener.product.streams and listener.backend.switch_hub is not None))
            shared_hub = listener.backend.switch_hub

            sender_b.configure(audio_product.set_local_route({}, PEER_C), [dict(id=PEER_C, name='Mac')])
            self.assertTrue(_wait_until(
                lambda: ('receive', PEER_B) in listener.product.streams
                and PEER_A in shared_hub.streams and PEER_B in shared_hub.streams))

            # Peer B starves on the shared hub: only Peer B must stop and hold; Peer A stays healthy.
            shared_hub.failed(PEER_B)
            self.assertTrue(_wait_until(
                lambda: listener.links['link_b'].switch_holds.get('receive') in ('worker_failed', 'sound_timeout')
                and ('receive', PEER_B) not in listener.product.streams))
            self.assertIn(('receive', PEER_A), listener.product.streams)
            self.assertIs(listener.backend.switch_hub, shared_hub)
            self.assertNotIn('receive', listener.links['link_a'].switch_holds)

    def test_switch_hub_handles_second_peer_and_output_failure_after_first_peer_leaves(self):
        caps = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                protocol.AUDIO_SWITCH_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        for failure_peer in (PEER_B, None):
            with self.subTest(failure_peer=failure_peer):
                with mock.patch('core.audio_service.library_path', return_value='synthetic'), \
                        mock.patch('core.audio_runtime.Opus', _EchoCodec), \
                        mock.patch('core.audio_runtime.AudioMixer', _EchoMixer):
                    listener = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
                    sender_a = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
                    sender_b = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
                    self.addCleanup(listener.close)
                    self.addCleanup(sender_a.close)
                    self.addCleanup(sender_b.close)

                    sess_ca, sess_ac = pair()
                    sess_ca.bind_media_peer(C, A)
                    sess_ac.bind_media_peer(A, C)
                    listener.attach('link_a', sess_ca, PEER_A, '127.0.0.1', caps,
                                    lambda msg: sender_a.handle('link_a', dict(msg)))
                    sender_a.attach('link_a', sess_ac, PEER_C, '127.0.0.1', caps,
                                    lambda msg: listener.handle('link_a', dict(msg)))

                    sess_cb, sess_bc = pair()
                    sess_cb.bind_media_peer(C, B)
                    sess_bc.bind_media_peer(B, C)
                    listener.attach('link_b', sess_cb, PEER_B, '127.0.0.1', caps,
                                    lambda msg: sender_b.handle('link_b', dict(msg)))
                    sender_b.attach('link_b', sess_bc, PEER_C, '127.0.0.1', caps,
                                    lambda msg: listener.handle('link_b', dict(msg)))

                    for sender, peer_id, link_key in ((sender_a, PEER_A, 'link_a'), (sender_b, PEER_B, 'link_b')):
                        listener.ensure_hear_approval(peer_id)
                        self.assertTrue(_wait_until(lambda s=sender: s.approvals.snapshot(PEER_C).state == 'incoming'))
                        req = sender.approvals.snapshot(PEER_C).request
                        sender.respond_to_audio_approval(PEER_C, req, allow=True)
                        self.assertTrue(_wait_until(
                            lambda s=sender, k=link_key: (
                                listener.approvals.active_grant(k) is not None
                                and s.approvals.active_grant(k) is not None)))

                    prefs_listener = audio_product.set_peer_route(
                        audio_product.set_peer_route({}, PEER_A, play_on=audio_product.ROUTE_LOCAL),
                        PEER_B, play_on=audio_product.ROUTE_LOCAL,
                    )
                    listener.configure(prefs_listener, [dict(id=PEER_A, name='PC A'), dict(id=PEER_B, name='PC B')])
                    sender_a.configure(audio_product.set_local_route({}, PEER_C), [dict(id=PEER_C, name='Mac')])
                    self.assertTrue(_wait_until(
                        lambda: ('receive', PEER_A) in listener.product.streams and listener.backend.switch_hub is not None))
                    shared_hub = listener.backend.switch_hub

                    sender_b.configure(audio_product.set_local_route({}, PEER_C), [dict(id=PEER_C, name='Mac')])
                    self.assertTrue(_wait_until(
                        lambda: ('receive', PEER_B) in listener.product.streams
                        and PEER_B in shared_hub.streams))

                    # Peer A stops cleanly while Peer B remains on the shared switch_hub.
                    sender_a.configure(audio_product.set_local_route({}, audio_product.ROUTE_LOCAL),
                                       [dict(id=PEER_C, name='Mac')])
                    self.assertTrue(_wait_until(
                        lambda: ('receive', PEER_A) not in listener.product.streams
                        and ('receive', PEER_B) in listener.product.streams))
                    self.assertIs(listener.backend.switch_hub, shared_hub)

                    # Peer B starves or the local output device dies: Peer B must stop and retire the dead hub.
                    shared_hub.failed(failure_peer)
                    self.assertTrue(_wait_until(
                        lambda: listener.links['link_b'].switch_holds.get('receive') == 'worker_failed'
                        and ('receive', PEER_B) not in listener.product.streams
                        and listener.backend.switch_hub is None))

    def test_refresh_snapshot_drops_stale_non_standalone_snapshot_after_switch_edit(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        adapter = _SwitchAdapter()
        service = AudioService(platform='macos', adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        service.stop.clear()

        full_state = adapter.snapshot()
        with service.lock:
            service._state = dict(full_state)
            service.product.snapshot = dict(full_state)
            service.product.standalone_send_peers = set()
            service.product.standalone_receive_peers = set()
            service._reset_switch_output = mock.Mock()

        incomplete_state = dict(outputs=[], capture_available=False, playback_available=False)

        def concurrent_non_standalone_snapshot(*, active):
            # Simulate a concurrent switch_only configure() enabling a standalone route
            # without bumping self._generation while _adapter_snapshot runs unlocked.
            with service.lock:
                service.product.standalone_receive_peers = {PEER_B}
            return incomplete_state

        with mock.patch.object(service, '_adapter_snapshot', side_effect=concurrent_non_standalone_snapshot):
            service._refresh_snapshot(active=False)

        with service.lock:
            self.assertEqual(service._state, full_state)
            self.assertEqual(service.product.snapshot, full_state)
        service._reset_switch_output.assert_not_called()
        queued = []
        while not service.events.empty():
            queued.append(service.events.get_nowait())
        self.assertIn(('refresh',), queued)

    def test_failed_switch_handles_missing_stream_entry_without_crashing(self):
        from types import SimpleNamespace

        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        service = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        service.stop.clear()

        session_a, _ = pair()
        session_a.bind_media_peer(A, B)
        caps = (audio_product.CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY)
        self.assertTrue(service.attach('pair', session_a, PEER_B, '127.0.0.1', caps, lambda _msg: True))
        link = service.links['pair']

        for missing_from in ('link_streams', 'product_streams'):
            with self.subTest(missing_from=missing_from):
                channel = mock.Mock()
                ident = 'switch-ident-' + missing_from
                with service.lock:
                    link.switch_streams.add(ident)
                    link.handles[ident] = channel
                    link.streams.clear()
                    link.switch_holds.clear()
                    service.product.streams.clear()
                    service.product._paused = False
                    if missing_from == 'link_streams':
                        # Channel present in product.streams so stale check passes, but missing from link.streams.
                        service.product.streams[('send', PEER_B)] = SimpleNamespace(channel=channel, worker=None)
                    else:
                        # Present in link.streams, channel installed under another key, missing from ('receive', PEER_B).
                        link.streams[ident] = ('receive', time.monotonic())
                        service.product.streams[('send', PEER_B)] = SimpleNamespace(channel=channel, worker=None)

                events = iter([('failure', 'pair', PEER_B, channel)])
                def next_event(timeout=None):
                    try:
                        return next(events)
                    except StopIteration:
                        service.stop.set()
                        return ('tick',)

                with mock.patch.object(service.events, 'get', side_effect=next_event), \
                        mock.patch.object(service, '_refresh_snapshot'), \
                        mock.patch.object(service, '_refresh_programmes'):
                    service.stop.clear()
                    service._run_media()

                self.assertFalse(service.product._paused)
                if missing_from == 'product_streams':
                    self.assertEqual(link.switch_holds.get('receive'), 'worker_failed')
                self.assertNotIn(ident, link.switch_streams)


@made_up_time.each_test
class PlatformAdapterCapabilitiesTests(unittest.TestCase):
    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
    def test_headset_tap_uses_no_input_or_mixer_and_requires_permission(self):
        headset = dict(id='usb', name='Headset', default=True, available=True, virtual=False, input_streams=1)
        for version, expected in [((14, 3), 'unavailable'), ((14, 4), 'ready')]:
            adapter = audio_macos.MacAudioAdapter('/fake/beamer-audio', supported=True, mac_version=version)
            adapter.enumerate_outputs = mock.Mock(return_value=[headset])
            adapter.system_audio_permission = mock.Mock(return_value='ready')
            adapter._worker = mock.Mock()
            with mock.patch.object(adapter, '_preflight') as preflight:
                state = adapter.snapshot_standalone()
                preflight.assert_not_called()
            self.assertEqual(state['default_output'], 'usb')
            self.assertEqual(state['automatic_permission'], expected)
            self.assertEqual(state['sound_capture_endpoint'], '')
            self.assertEqual(state['automatic_blockers']['send'], 'unsafe_sound_capture')
            if version < (14, 4):
                with self.assertRaises(OSError):
                    adapter.capture_automatic('tap-only', tap_only_clock=True)
                adapter._worker.assert_not_called()
                continue
            adapter.capture_automatic('tap-only', tap_only_clock=True)
            self.assertEqual(adapter._worker.call_args.args[0][2:],
                             ['--clock-mode', 'tap-only', '--mute-behavior', 'muted'])
            adapter.capture_approved_app([101], 'tap-only', tap_only_clock=True)
            adapter._worker.assert_called_with(['tap-live', '101', '--clock-mode', 'tap-only'])
            adapter.system_audio_permission.return_value = 'denied'
            with self.assertRaises(PermissionError):
                adapter.capture_automatic('tap-only', tap_only_clock=True)
            self.assertEqual(adapter._worker.call_count, 2)

    @mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False)
    def test_windows_switch_requires_verified_process_tree_exclusion(self):
        adapter = audio_windows.WindowsAudioAdapter('synthetic.exe')
        adapter._available = lambda: True
        adapter.enumerate_outputs = lambda: []
        adapter.enumerate_mic_inputs = lambda: []
        with mock.patch.object(audio_windows, 'WindowsCaptureWorker') as worker:
            for build in (None, 19045, 20348, 22631):
                with self.subTest(build=build), mock.patch.object(audio_windows, 'windows_build_number', return_value=build):
                    state = adapter.snapshot_automatic('controlled')
                    self.assertEqual(state['supports_duplex_all_apps'], build == 22631)
                    self.assertEqual(state['automatic_capture_available'], build == 22631)
                    if build == 22631:
                        adapter.capture_automatic('wasapi-all-apps')
                        self.assertTrue(worker.call_args.kwargs['exclude_tree'])
                    else:
                        with self.assertRaises(OSError):
                            adapter.capture_automatic('wasapi-all-apps')
                        worker.assert_not_called()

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
            adapter_144.capture_program([102], mute_local=False)
            self.assertEqual(captured_args[-1][-2:], ['--mute-behavior', 'unmuted'])
            for invalid in ([101, False], [0], [2**31], range(1, 66)):
                with self.assertRaises(ValueError):
                    adapter_144.capture_other_apps(excluded_pids=invalid)
            self.assertEqual(len(captured_args), 3)

        self.assertEqual(captured_args[0], ['tap-live', '101,102', '--clock-mode', 'tap-only', '--mute-behavior', 'muted'])
        self.assertEqual(captured_args[1][0], 'tap-all-live')
        self.assertIn('--clock-mode', captured_args[1])
        self.assertIn('tap-only', captured_args[1])
        self.assertIn('--mute-behavior', captured_args[1])
        self.assertIn('unmuted', captured_args[1])
        self.assertIn('--exclude-pids', captured_args[1])
        self.assertIn('101,102', captured_args[1])

    def test_windows_mixer_uses_session_pids_and_excludes_overlapping_process_trees(self):
        adapter = audio_windows.WindowsAudioAdapter('synthetic.exe')
        adapter._available = lambda: True
        adapter.enumerate_outputs = lambda: []
        adapter.enumerate_mic_inputs = lambda: []
        self.enterContext(mock.patch.object(audio_windows, 'windows_build_number', return_value=22631))
        state = adapter.snapshot()
        self.assertTrue(state['supports_other_apps_exclusion'])
        self.assertTrue(state['supports_per_app_remote_only'])
        parents = {310001: 0, 310002: 310001, 310003: 310002, 310004: 0, 310005: 0}
        images = {310001: 'parent.exe', 310003: 'Chat.exe', 310004: 'Music.exe', 310005: 'Beamer.exe'}
        self.enterContext(mock.patch.object(audio_windows, '_audio_pids', return_value=set(images)))
        self.enterContext(mock.patch.object(audio_windows, '_process_parents', return_value=parents))
        self.enterContext(mock.patch.object(audio_windows, '_process_app',
                                            side_effect=lambda pid: (images[pid], images[pid])))
        self.assertEqual([row['app_id'] for row in adapter.mixer_sources()],
                         ['windows:chat.exe', 'windows:music.exe'])
        with mock.patch.object(audio_windows, 'WindowsCaptureWorker') as worker:
            adapter.capture_program([310004], mute_local=True)
            worker.assert_called_once_with(adapter.helper, 310004)
            worker.return_value.mute_programme.assert_called_once_with(adapter.helper, 310004, level=0)
        with mock.patch.object(audio_windows, 'windows_build_number', return_value=20348):
            self.assertFalse(adapter.snapshot()['supports_other_apps_exclusion'])
            with self.assertRaises(OSError):
                adapter.capture_program([310004], mute_local=True)

    def test_windows_mixer_excludes_beamer_descendants_and_helper_image(self):
        adapter = audio_windows.WindowsAudioAdapter(r'C:\Users\example\AppData\Local\Beamer\Runtime\windows_audio.exe')
        self_pid = os.getpid()
        parents = {
            self_pid: 100,
            320001: self_pid,   # direct child helper (windows_audio.exe capture-live)
            320002: 320001,     # grandchild under Beamer
            320003: 0,          # stray windows_audio.exe by image name
            320004: 0,          # legitimate app (chrome.exe)
        }
        images = {
            320001: (r'C:\Users\example\AppData\Local\Beamer\Runtime\windows_audio.exe', 'windows_audio'),
            320002: (r'C:\Some\NestedHelper.exe', 'NestedHelper'),
            320003: (r'C:\Temp\windows_audio.exe', 'windows_audio'),
            320004: (r'C:\Program Files\Google\Chrome\Application\chrome.exe', 'Google Chrome'),
        }
        self.enterContext(mock.patch.object(audio_windows, '_audio_pids', return_value=set(images)))
        self.enterContext(mock.patch.object(audio_windows, '_process_parents', return_value=parents))
        self.enterContext(mock.patch.object(audio_windows, '_process_app',
                                            side_effect=lambda pid: images[pid]))
        self.assertEqual([row['id'] for row in adapter.mixer_sources()], ['320004'])
        with mock.patch.object(audio_windows.sys, 'platform', 'win32'), \
                mock.patch.object(adapter, '_application_processes', return_value=[
                    dict(id='320001', app_id=images[320001][0], name='windows_audio', audio=True, window=False),
                    dict(id='320004', app_id=images[320004][0], name='Google Chrome', audio=True, window=True),
                ]):
            self.assertEqual([row['id'] for row in adapter.enumerate_sources()], ['320004'])

    def test_windows_programme_mute_control_releases_by_eof(self):
        with mock.patch.object(audio_windows.subprocess, 'Popen') as start:
            owner = audio_windows._LocalPlayback('helper', 1234, 5678)
            self.assertEqual(start.call_args.args[0], ['helper', 'local-playback', '1234', '5678'])
            owner.close()
            start.return_value.stdin.close.assert_called_once()
            start.return_value.wait.assert_called_once()
            start.return_value.terminate.assert_not_called()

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


@made_up_time.each_test
class AudioSwitchPageModelTests(unittest.TestCase):
    def test_labels_follow_the_direction_and_live_output_without_hiding_a_blocker(self):
        from core.tests.audio_page_fixture import AudioFixture, PEER, PEER_TWO
        pc = AudioFixture(platform='windows')
        pc.settings['name'] = 'Desk'
        pc.settings['peers'].append(dict(id=PEER_TWO, name='Office PC', platform='windows', in_use=True))
        pc.switch_model['capabilities']['supports_per_app_remote_only'] = True
        pc.switch_model.update(active_receive_peers=[PEER], active_send_peers=[PEER], master_level=.52)
        prefs = audio_product.set_local_mix(dict(local_route=PEER), mute_shared_here=True)
        prefs = audio_product.set_peer_route(prefs, PEER_TWO, play_on='local')
        pc.settings['audio_follow'] = audio_product.set_output_mix(prefs, only=PEER_TWO, limit=75)
        model = audio_switch_model(pc.settings, pc, 'windows')
        local = model.local_row
        self.assertEqual(local.scope, 'Send from this PC')
        self.assertEqual(local.mute_title, 'Mute send')
        self.assertIn('Desk', local.mute_accessibility)
        self.assertTrue(local.can_mute_here and local.muted_here)
        by_id = {row.id: row for row in model.peer_rows}
        self.assertEqual(by_id[PEER].scope, 'Listen on this PC')
        self.assertEqual(by_id[PEER].status, 'Only Office PC')
        self.assertTrue(by_id[PEER].silenced)
        self.assertFalse(by_id[PEER].muted)
        self.assertEqual(by_id[PEER_TWO].solo_label, 'Hear all')
        self.assertEqual(by_id[PEER_TWO].action, 'computers')
        self.assertEqual(model.mix.note, 'Only Office PC · Volume limit 75%')
        pc.settings['audio_follow'] = audio_product.set_output_mix(prefs, muted=True, volume=68)
        model = audio_switch_model(pc.settings, pc, 'windows')
        self.assertEqual(model.mix.level, 0.)
        self.assertEqual(model.mix.volume, 68)
        self.assertEqual(next(r.status for r in model.peer_rows if r.id == PEER), 'Incoming audio is muted.')

    def test_mac_follow_starts_quiet_and_local_app_settings_stay_separate(self):
        from core.tests.audio_page_fixture import AudioFixture, PEER
        mac = AudioFixture()
        mac.switch_model['active_send_peers'] = [PEER]
        mac.settings['audio_follow'] = audio_product.set_local_route({}, 'follow')
        model = audio_switch_model(mac.settings, mac, 'macos')
        self.assertEqual(model.local_row.scope, 'Send from this Mac')
        self.assertTrue(model.local_row.muted_here)
        self.assertEqual(model.peer_rows[0].solo_label, '')
        mac.settings['audio_follow'] = audio_product.set_other_apps_route({}, play_on=PEER, volume=42)
        model = audio_switch_model(mac.settings, mac, 'macos')
        self.assertFalse(model.local_row.muted_here)
        self.assertEqual(model.local_row.status, 'Playing on Studio PC')
        music = next(r for r in model.programme_rows if r.id == 'music')
        self.assertEqual(music.destination, PEER)
        self.assertEqual(music.volume, 42)
        self.assertTrue(music.can_mute_local)
        self.assertFalse(music.overridden)
    def test_muted_playback_does_not_show_connecting_sound(self):
        from core.tests.audio_page_fixture import AudioFixture, PEER

        pc = AudioFixture(platform='windows')
        pc.settings['audio_follow'] = audio_product.set_peer_route({}, PEER, play_on=audio_product.ROUTE_LOCAL)
        pc.switch_model['peer_links'][PEER]['receive_blocker'] = 'muted'
        row = audio_switch_model(pc.settings, pc, 'windows').peer_rows[0]
        self.assertEqual(row.status, 'Muted here')

    def test_listener_pin_waits_for_sender_even_while_local_sound_follows(self):
        from core.tests.audio_page_fixture import AudioFixture, PEER

        mac = AudioFixture(platform='macos')
        follow = audio_product.set_local_route({}, audio_product.ROUTE_FOLLOW)
        mac.settings['audio_follow'] = audio_product.set_peer_route(follow, PEER, play_on=audio_product.ROUTE_LOCAL)
        mac.switch_model['peer_links'][PEER]['remote_route'] = dict(want_send=False)
        model = audio_switch_model(mac.settings, mac, 'macos')
        self.assertEqual(model.local_row.play_on, audio_product.ROUTE_FOLLOW)
        self.assertEqual(model.peer_rows[0].play_on, audio_product.ROUTE_LOCAL)
        self.assertEqual(model.peer_rows[0].status,
                         'Studio PC is not sending sound. On Studio PC, set Play on to MacBook Pro and unmute it.')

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
        self.assertEqual(model.peer_rows[0].play_on_choices, (
            (audio_product.ROUTE_LOCAL, 'This Mac'), (audio_product.ROUTE_PEER, 'Studio PC'),
            (audio_product.ROUTE_FOLLOW, 'Follow keyboard and mouse')))
        for row in (model.local_row, *model.programme_rows):
            self.assertEqual(dict(row.play_on_choices)[audio_product.ROUTE_LOCAL], 'This Mac')
        self.assertEqual(model.programme_rows[0].id, audio_product.OTHER_APPS)
        waiting = [row for row in model.programme_rows if row.id == 'macos:oldapp']
        self.assertEqual(len(waiting), 1)
        self.assertTrue(waiting[0].waiting)
        self.assertEqual(waiting[0].name, 'Old App')
        self.assertIn('No extra driver needed', model.output_note)

    def test_saved_output_fallback_surfaces_in_switch_model(self):
        from core.tests.audio_page_fixture import AudioFixture

        pc = AudioFixture(platform='windows')
        pc.settings['audio_follow'] = dict(pc.settings['audio_follow'], output='missing-tv')
        state = dict(
            pc.devices,
            output_fallback_available=True,
            output_status=True,
            status='Saved output unavailable. Playing on Desk headphones.',
        )
        model = audio_switch_model(pc.settings, pc, 'windows', state=state)
        self.assertEqual(model.output_note, 'Saved output unavailable. Playing on Desk headphones.')

        idle_state = dict(pc.devices, output_fallback_available=True)
        idle_model = audio_switch_model(pc.settings, pc, 'windows', state=idle_state)
        self.assertEqual(idle_model.output_note, 'System default')

    def test_hide_addresses_redacts_local_computer_name_across_desktops(self):
        for platform in ('macos', 'windows', 'linux'):
            with self.subTest(platform=platform):
                shown = audio_switch_model(
                    dict(name='Fixture-Desktop.example', hide_addresses=False, peers=[]),
                    None, platform, state={},
                )
                hidden = audio_switch_model(
                    dict(name='Fixture-Desktop.example', hide_addresses=True, peers=[]),
                    None, platform, state={},
                )
                self.assertEqual(shown.local_row.name, 'Fixture-Desktop.example')
                self.assertEqual(hidden.local_row.name, 'This computer')
                self.assertNotIn('fixture-desktop.example', hidden.local_row.volume_accessibility.casefold())
                self.assertNotIn('fixture-desktop.example', hidden.local_row.mute_accessibility.casefold())

    def test_older_161_and_160_peers_degrade_cleanly_with_mixer_enabled(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.assertTrue(feature_flags.AUDIO_SWITCH_ENABLED)
        self.assertTrue(feature_flags.AUDIO_MIXER_ENABLED)
        for label, peer_caps, follow_works in (
            ('Older 1.6.1 PC', (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                                protocol.AUDIO_APPROVAL_CAPABILITY), True),
            ('Legacy 1.6.0 PC', (audio_product.CAPABILITY,), False),
        ):
            with self.subTest(label=label):
                adapter_a = _SwitchAdapter()
                adapter_b = _SwitchAdapter()
                svc_a = AudioService(platform='macos', adapter=adapter_a, feature_enabled=True)
                svc_b = AudioService(platform='windows', adapter=adapter_b, feature_enabled=True)
                self.addCleanup(svc_a.close)
                self.addCleanup(svc_b.close)
                sent_types = []
                id_a, id_b = _link_services(svc_a, svc_b, caps=peer_caps)
                orig_post = svc_a.links['pair'].post
                def spy_post(message, _orig=orig_post):
                    sent_types.append(message.get('type'))
                    return _orig(message)
                svc_a.links['pair'].post = spy_post

                prefs = audio_product.set_local_route(audio_product.desktop_preferences(None), id_b)
                prefs = audio_product.set_peer_route(prefs, id_b, play_on=audio_product.ROUTE_LOCAL)
                prefs = audio_product.set_app_route(prefs, 'macos:music', name='Music', play_on=id_b)
                svc_a.configure(prefs)
                settings = dict(
                    name='MacBook Pro',
                    peers=[dict(id=id_b, name=label, platform='windows', in_use=True)],
                    audio_follow=prefs,
                )
                state = dict(svc_a.snapshot(discover=False), sources=[dict(id='macos:music', name='Music')])
                model = audio_switch_model(settings, svc_a, 'macos', state=state)
                expected = f'Update Beamer on {label} to route audio directly'
                self.assertEqual(model.local_row.status, expected)
                self.assertEqual(model.local_row.action, 'update')
                self.assertEqual(model.peer_rows[0].status, expected)
                self.assertEqual(model.peer_rows[0].action, 'update')
                music_row = next(row for row in model.programme_rows if row.id == 'macos:music')
                self.assertEqual(music_row.status, expected)
                self.assertEqual(svc_a.product.standalone_peers, set())
                self.assertNotIn('audio_switch_route', sent_types)
                self.assertNotIn('audio_switch_state', sent_types)

                if not follow_works:
                    follow_prefs = audio_product.desktop_preferences({'hear_controlled': True})
                    svc_a.configure(follow_prefs)
                    session_a = svc_a.links['pair'].session
                    self.assertTrue(svc_a.confirm_control('pair', session_a, 1, role='controller'))
                    follow_model = audio_switch_model(dict(settings, audio_follow=follow_prefs), svc_a, 'macos')
                    self.assertEqual(follow_model.peer_rows[0].status,
                                     f'Update Beamer on {label} for automatic audio')
                    self.assertEqual(follow_model.peer_rows[0].action, 'update')
                    svc_a.end_control('pair', session_a)


if __name__ == '__main__':
    unittest.main()
