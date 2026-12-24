"""Tests for Beamer 1.6.1 standalone audio switch model, protocol, and source-bus mixer."""

import math
import struct
import unittest
from unittest import mock

from core import audio_product as audio
from core import feature_flags, protocol
from core.audio_codec import FRAME_BYTES, SAMPLES
from core.audio_engine import AudioMixer, SourceBusMixer, pcm_level
from core.audio_wire import STREAM_KIND_PLAYBACK, make_stream_id

PEER_A = protocol.id_text(bytes([1]) * 16)
PEER_B = protocol.id_text(bytes([2]) * 16)
PEER_C = protocol.id_text(bytes([3]) * 16)


def setUpModule():
    unittest.enterModuleContext(mock.patch.multiple(
        feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True))


def _tone(amplitude: int, freq_hz: float = 440.0) -> bytes:
    values = []
    for index in range(SAMPLES):
        sample = max(-32768, min(32767, round(amplitude * math.sin(2.0 * math.pi * freq_hz * index / 48000.0))))
        values.extend((sample, sample))
    return struct.pack('<' + 'h' * (SAMPLES * 2), *values)


def _const(value: int) -> bytes:
    return struct.pack('<' + 'h' * (SAMPLES * 2), *([value] * (SAMPLES * 2)))


def _peak(pcm: bytes) -> int:
    samples = struct.unpack('<' + 'h' * (SAMPLES * 2), pcm)
    return max(abs(s) for s in samples)


class _DummyDecoder:
    def decode(self, payload: bytes) -> bytes:
        return payload if len(payload) == FRAME_BYTES else bytes(FRAME_BYTES)

    def close(self):
        pass


class _FakeStream:
    def __init__(self):
        self.channel = self
        self.events = []

    def revoke(self):
        self.events.append('revoke')

    def close(self):
        self.events.append('close')


class _FakeBackend:
    def __init__(self, *, duplex=True, tap_only=False, unsafe=False):
        self.duplex = duplex
        self.tap_only = tap_only
        self.unsafe = unsafe
        self.permission = 'ready'
        self.calls = []

    def snapshot(self):
        blockers = {'send': 'unsafe_sound_capture'} if self.unsafe else {}
        return dict(
            capture_available=True,
            automatic_capture_available=True,
            playback_available=True,
            permission=self.permission,
            automatic_permission=self.permission,
            default_output='phones',
            sound_capture_endpoint='' if self.unsafe else 'speakers',
            outputs=({'id': 'phones', 'name': 'Headphones', 'available': True, 'virtual': False},),
            automatic_blockers=blockers,
            supports_duplex_all_apps=self.duplex,
            tap_only_clock_available=self.tap_only,
        )

    def start_send(self, peer):
        self.calls.append(('send', peer))
        return _FakeStream()

    def start_receive(self, peer, output):
        self.calls.append(('receive', peer, output))
        return _FakeStream()


class SwitchPreferencesTests(unittest.TestCase):
    def test_output_levels_start_at_unity_and_survive_switching_devices(self):
        prefs = audio.desktop_preferences(None)
        self.assertEqual(audio.output_mix(prefs), (100, 100, False, ''))
        self.assertNotIn('mute_shared_here', prefs)
        first = audio.set_output_mix(prefs, volume=47, limit=72, muted=True, only=PEER_B)
        self.assertEqual(prefs['output_levels'], {})
        phones = audio.set_output_device(first, 'phones')
        self.assertEqual(audio.output_mix(phones), (47, 72, True, PEER_B))
        phones = audio.set_output_mix(phones, volume=90)
        self.assertEqual(audio.output_mix(phones).volume, 72)
        phones = audio.set_output_mix(phones, limit=10)
        phones = audio.set_output_mix(phones, limit=98)
        self.assertEqual(audio.output_mix(phones), (10, 98, True, PEER_B))
        again = audio.set_output_device(audio.desktop_preferences(phones), '')
        self.assertEqual(audio.output_mix(again), (47, 72, True, PEER_B))
        again = audio.set_output_mix(again, muted=False, only='')
        self.assertEqual(audio.output_mix(audio.set_output_device(again, 'phones')), (10, 98, False, ''))
        self.assertEqual(audio.desktop_preferences(again), again)

    def test_new_device_inherits_the_actual_limit_without_replacing_a_saved_device(self):
        prefs = audio.desktop_preferences(dict(output='tv', output_levels={
            'tv': dict(volume=90, limit=95), 'phones': dict(volume=12, limit=20)}))
        dock = audio.set_output_device(prefs, 'dock', current_limit=20)
        self.assertEqual(audio.output_mix(dock), (20, 20, False, ''))
        self.assertEqual(audio.output_mix(audio.set_output_device(dock, 'phones', current_limit=20)),
                         (12, 20, False, ''))
        self.assertEqual(audio.output_mix(audio.set_output_device(dock, 'tv', current_limit=20)),
                         (90, 95, False, ''))
        defaults = audio.set_output_device({}, 'dock', current_limit=0)
        self.assertEqual(audio.output_mix(defaults), (0, 0, False, ''))

    def test_level_history_is_bounded_and_bad_input_cannot_exceed_a_saved_limit(self):
        levels = {'\n': {}, 6: {}, 'bad': 3, '': {'volume': 30}, 'spare': {}}
        levels.update({str(i): {'volume': 10} for i in range(100)})
        levels['phones'] = {'volume': float('inf'), 'limit': 20}
        prefs = audio.desktop_preferences(dict(output_levels=levels, output='phones', incoming_muted=1,
                                               listen_only='bad', mute_shared_here='yes'))
        self.assertEqual(len(prefs['output_levels']), audio.MAX_OUTPUT_LEVELS)
        self.assertIn('', prefs['output_levels'])
        self.assertNotIn('\n', prefs['output_levels'])
        self.assertNotIn('bad', prefs['output_levels'])
        self.assertNotIn('mute_shared_here', prefs)
        self.assertEqual(audio.output_mix(prefs), (20, 20, False, ''))
        self.assertEqual(audio.set_output_device(prefs, 'bad\0device'), prefs)
        self.assertEqual(audio.set_output_mix(prefs, volume=False, only='bad'), prefs)
        self.assertEqual(audio.output_mix(audio.set_output_mix(prefs, limit=-1)).volume, 0)

    def test_solo_and_master_do_not_overwrite_individual_mutes_or_grant_access(self):
        prefs = audio.set_local_mix({}, muted=True, volume=66, mute_shared_here=True)
        prefs = audio.set_peer_route(prefs, PEER_A, muted=True, volume=27)
        prefs = audio.set_peer_route(prefs, PEER_B, volume=34)
        solo = audio.set_output_mix(prefs, only=PEER_A, volume=32, muted=True)
        mix = audio.output_mix(solo)
        self.assertEqual(mix.source(solo, PEER_A), (.27, True))
        self.assertEqual(mix.source(solo, PEER_B), (.34, True))
        self.assertEqual(audio.audio_setup_changes(prefs, solo), ())
        self.assertEqual(solo['peer_routes'], prefs['peer_routes'])
        restored = audio.set_output_mix(audio.desktop_preferences(solo), only='', muted=False)
        self.assertEqual(audio.output_mix(restored).source(restored, PEER_B), (.34, False))
        self.assertEqual(audio.output_mix(restored).source(restored, PEER_A), (.27, True))
        self.assertEqual(audio.local_gain(restored), 0.)
        self.assertTrue(restored['mute_shared_here'])
        self.assertEqual(audio.local_gain(audio.set_local_mix(restored, muted=False)), .66)

    def test_mixer_disabled_keeps_preferences_dormant_and_preserves_mac_follow_default(self):
        self.assertTrue(audio.shared_here_muted({}, 'macos', following=True))
        self.assertFalse(audio.shared_here_muted({}, 'windows', following=True))
        self.assertFalse(audio.shared_here_muted({}, 'macos'))
        prefs = audio.set_local_mix({}, mute_shared_here=False)
        self.assertFalse(audio.shared_here_muted(prefs, 'macos', following=True))
        prefs = audio.set_output_mix(prefs, volume=12, only=PEER_A, muted=True)
        with mock.patch.object(feature_flags, 'AUDIO_MIXER_ENABLED', False):
            self.assertTrue(audio.MIX_FIELDS.isdisjoint(audio.runtime_preferences(prefs)))
            self.assertEqual(audio.desktop_preferences(prefs), prefs)
        self.assertEqual(audio.output_mix(audio.runtime_preferences(prefs)), (12, 100, True, PEER_A))

    def test_editing_a_saved_follow_level_does_not_turn_on_hearing_for_every_peer(self):
        prefs = audio.set_peer_route({}, PEER_A, play_on=audio.ROUTE_FOLLOW)
        prefs['hear_controlled'] = False
        prefs = audio.set_peer_route(prefs, PEER_A, volume=31, muted=True)
        self.assertFalse(prefs['hear_controlled'])
        self.assertEqual(audio.effective_peer_route(prefs, PEER_B)['play_on'], audio.ROUTE_PEER)

    def test_first_local_mute_or_volume_never_reroutes_an_app_or_unmutes_it(self):
        prefs = audio.set_local_route({}, PEER_A)
        prefs = audio.set_other_apps_route(prefs, play_on=PEER_B, volume=38, muted=True)
        route = audio.effective_app_route(prefs, 'music')
        self.assertEqual((route['destination'], route['volume'], route['muted']), (PEER_B, 38, True))
        self.assertFalse(route['overridden'])
        muted = audio.set_app_route(prefs, 'music', local_muted=True)
        adjusted = audio.set_app_route(muted, 'music', volume=41)
        self.assertEqual(audio.standalone_send_targets(adjusted), set())
        self.assertEqual(audio.effective_app_route(adjusted, 'music')['destination'], PEER_B)
        self.assertEqual(audio.set_app_route(muted, 'music', local_muted=False), prefs)
        restored = audio.set_app_route(prefs, 'music', play_on=audio.ROUTE_INHERIT, volume=100, muted=False)
        self.assertEqual(audio.standalone_send_targets(restored), {PEER_A})
        self.assertEqual(audio.reset_app_route(restored, 'music'), prefs)

    def test_normalise_keeps_legacy_defaults_minimal(self):
        base = audio.normalise(None)
        for key in ('local_route', 'local_volume', 'local_muted', 'peer_routes', 'app_routes', 'other_apps'):
            self.assertNotIn(key, base)

    def test_desktop_preferences_defaults_are_fail_closed_and_idempotent(self):
        defaults = audio.desktop_preferences(None)
        self.assertEqual(defaults['local_route'], audio.ROUTE_LOCAL)
        self.assertEqual(defaults['local_volume'], 100)
        self.assertFalse(defaults['local_muted'])
        self.assertEqual(defaults['peer_routes'], {})
        self.assertEqual(defaults['app_routes'], {})
        self.assertEqual(defaults['other_apps'], dict(play_on=audio.ROUTE_INHERIT, volume=100, muted=False))
        self.assertFalse(defaults['capture_consent'])
        self.assertEqual(audio.desktop_preferences(defaults), defaults)

    def test_legacy_migration_does_not_turn_destination_into_standalone_route(self):
        legacy = dict(enabled=True, capture_consent=True, destination=PEER_A, sources=[PEER_A], output='phones')
        prefs = audio.desktop_preferences(legacy)
        self.assertEqual(prefs['local_route'], audio.ROUTE_LOCAL)
        self.assertFalse(prefs['capture_consent'])
        self.assertEqual(prefs['peer_routes'], {})
        self.assertEqual(audio.standalone_send_targets(prefs, {PEER_A}), set())
        self.assertEqual(audio.standalone_receive_sources(prefs, {PEER_A}), set())

    def test_invalid_mixer_values_sanitise_safely(self):
        raw = dict(
            hear_controlled=True,
            local_route='not-a-peer',
            local_volume=True,
            local_muted='yes',
            peer_routes={
                'bad': {'play_on': 'local', 'volume': 50, 'muted': False},
                PEER_A: {'play_on': 'invalid', 'volume': 250, 'muted': 1},
                PEER_B: {'play_on': 'local', 'volume': -10, 'muted': True},
            },
            app_routes={
                'all': {'play_on': PEER_A, 'volume': 50, 'muted': False},
                'other': {'play_on': PEER_A, 'volume': 50, 'muted': False},
                'bad\napp': {'play_on': PEER_A, 'volume': 50, 'muted': False},
                'macos:music': {'name': '  Music  ', 'play_on': PEER_A, 'volume': 65.4, 'muted': False},
            },
            other_apps={'play_on': 'garbage', 'volume': float('nan'), 'muted': True},
        )
        prefs = audio.desktop_preferences(raw)
        self.assertEqual(prefs['local_route'], audio.ROUTE_LOCAL)
        self.assertEqual(prefs['local_volume'], 100)
        self.assertFalse(prefs['local_muted'])
        self.assertEqual(set(prefs['peer_routes']), {PEER_A, PEER_B})
        self.assertEqual(prefs['peer_routes'][PEER_A], dict(play_on=audio.ROUTE_PEER, volume=100, muted=False))
        self.assertEqual(prefs['peer_routes'][PEER_B], dict(play_on=audio.ROUTE_LOCAL, volume=0, muted=True))
        self.assertEqual(set(prefs['app_routes']), {'macos:music'})
        self.assertEqual(prefs['app_routes']['macos:music'], dict(
            name='Music', play_on=PEER_A, volume=65, muted=False))
        self.assertEqual(prefs['other_apps'], dict(play_on=audio.ROUTE_INHERIT, volume=100, muted=True))

    def test_route_and_mixer_mutations_both_directions_and_per_app(self):
        prefs = audio.desktop_preferences(None)
        prefs = audio.set_local_route(prefs, PEER_A)
        prefs = audio.set_local_mix(prefs, volume=80, muted=False)
        prefs = audio.set_peer_route(prefs, PEER_A, play_on=audio.ROUTE_LOCAL, volume=70, muted=False)
        prefs = audio.set_app_route(prefs, 'macos:browser', name='Browser', play_on=PEER_B, volume=50)
        prefs = audio.set_app_route(prefs, 'macos:chat', name='Chat', play_on=audio.ROUTE_LOCAL, muted=True)

        self.assertEqual(audio.standalone_send_targets(prefs, {PEER_A, PEER_B}), {PEER_A, PEER_B})
        self.assertEqual(audio.standalone_receive_sources(prefs, {PEER_A, PEER_B}), {PEER_A})
        self.assertEqual(audio.follow_receive_sources(prefs, {PEER_A, PEER_B}), {PEER_B})
        self.assertAlmostEqual(audio.peer_gain(prefs, PEER_A), 0.7)
        self.assertAlmostEqual(audio.local_gain(prefs), 0.8)

        browser = audio.effective_app_route(prefs, 'macos:browser')
        self.assertEqual(browser['destination'], PEER_B)
        self.assertTrue(browser['overridden'])
        self.assertFalse(browser['inherited'])

        prefs = audio.reset_app_route(prefs, 'macos:browser')
        self.assertNotIn('macos:browser', prefs['app_routes'])
        self.assertEqual(audio.standalone_send_targets(prefs, {PEER_A, PEER_B}), {PEER_A})

        # Setting an app back to inherit + 100% + unmuted removes the saved override cleanly.
        prefs = audio.set_app_route(prefs, 'macos:chat', play_on=audio.ROUTE_INHERIT, volume=100, muted=False)
        self.assertNotIn('macos:chat', prefs['app_routes'])

        # Muting the computer silences outbound standalone targets.
        muted = audio.set_local_mix(prefs, muted=True)
        self.assertEqual(audio.standalone_send_targets(muted, {PEER_A, PEER_B}), set())
        self.assertEqual(audio.local_gain(muted), 0.0)


class StandaloneProductPolicyTests(unittest.TestCase):
    def test_full_duplex_standalone_allows_send_and_receive_without_crossing(self):
        backend = _FakeBackend(duplex=True, tap_only=True, unsafe=True)
        product = audio.AudioProduct(backend, platform='macos', feature_enabled=True)
        prefs = audio.set_local_route(audio.desktop_preferences(None), PEER_A)
        prefs = audio.set_peer_route(prefs, PEER_A, play_on=audio.ROUTE_LOCAL, volume=85)
        product.standalone_peers = {PEER_A}
        product.standalone_send_peers = {PEER_A}
        product.standalone_receive_peers = {PEER_A}
        peers = [dict(id=PEER_A, connected=True, in_use=True, platform='windows',
                      caps=[audio.CAPABILITY, audio.SWITCH_CAPABILITY])]
        product.configure(prefs, peers)

        self.assertEqual(product.standalone_blocker('send', PEER_A), '')
        self.assertEqual(product.standalone_blocker('receive', PEER_A), '')
        self.assertTrue(product.start_send(PEER_A))
        self.assertTrue(product.start_receive(PEER_A))
        self.assertEqual(backend.calls, [('send', PEER_A), ('receive', PEER_A, 'phones')])

    def test_duplex_blocked_when_adapter_forbids_all_apps_duplex(self):
        backend = _FakeBackend(duplex=False)
        product = audio.AudioProduct(backend, platform='macos', feature_enabled=True)
        prefs = audio.set_local_route(audio.desktop_preferences(None), PEER_A)
        prefs = audio.set_peer_route(prefs, PEER_A, play_on=audio.ROUTE_LOCAL)
        product.standalone_peers = {PEER_A}
        product.standalone_send_peers = {PEER_A}
        product.standalone_receive_peers = {PEER_A}
        peers = [dict(id=PEER_A, connected=True, in_use=True, platform='macos',
                      caps=[audio.CAPABILITY, audio.SWITCH_CAPABILITY])]
        product.configure(prefs, peers)
        self.assertTrue(product.start_send(PEER_A))
        self.assertEqual(product.standalone_blocker('receive', PEER_A), 'unsafe_sound_capture')
        self.assertFalse(product.start_receive(PEER_A))

    def test_peer_route_set_to_peer_blocks_crossing_receive(self):
        backend = _FakeBackend(duplex=True)
        product = audio.AudioProduct(backend, platform='macos', feature_enabled=True)
        prefs = audio.set_peer_route(audio.desktop_preferences(None), PEER_A, play_on=audio.ROUTE_PEER)
        product.automatic = (PEER_A, 'controller')
        product.automatic_peers = {PEER_A}
        peers = [dict(id=PEER_A, connected=True, in_use=True, platform='windows', caps=[audio.CAPABILITY])]
        product.configure(prefs, peers)
        self.assertEqual(product.automatic_blocker('receive', PEER_A), 'muted')


class SourceBusMixerTests(unittest.TestCase):
    def test_per_programme_gain_mute_and_multi_destination_buses(self):
        mixer = SourceBusMixer()
        mixer.add_input('music', PEER_A, gain=0.5)
        mixer.add_input('browser', PEER_A, gain=0.25)
        mixer.add_input('discord', PEER_B, gain=1.0)
        mixer.add_input('muted_app', PEER_A, gain=1.0, muted=True)

        mixer.push('music', _const(4000))
        mixer.push('browser', _const(4000))
        mixer.push('discord', _const(6000))
        mixer.push('muted_app', _const(10000))

        buses = mixer.render_buses(master_gain=1.0, master_muted=False)
        self.assertEqual(set(buses), {PEER_A, PEER_B})
        # PEER_A receives 4000*0.5 + 4000*0.25 + 0 = 3000 in ONE stereo bus.
        self.assertEqual(_peak(buses[PEER_A]), 3000)
        self.assertEqual(_peak(buses[PEER_B]), 6000)
        levels = mixer.input_levels()
        self.assertGreater(levels['music'], 0.0)
        self.assertGreater(levels['discord'], 0.0)
        self.assertEqual(levels['muted_app'], 0.0)

    def test_helper_processes_merge_before_programme_gain_and_clipping(self):
        mixer = SourceBusMixer()
        mixer.add_input('browser', PEER_A, gain=0.5)
        mixer.push('browser', _const(20000), helper_id='pid-1')
        mixer.push('browser', _const(20000), helper_id='pid-2')
        buses = mixer.render_buses()
        # Sibling helpers clip at 32767 when merged, then scale by 0.5 -> ~16384.
        self.assertAlmostEqual(_peak(buses[PEER_A]), 16384, delta=1)

    def test_destination_change_discards_queued_frames(self):
        mixer = SourceBusMixer()
        mixer.add_input('music', PEER_A, gain=1.0)
        mixer.push('music', _tone(12000, 440.0))
        mixer.push('music', _tone(12000, 440.0))
        mixer.set_route('music', destination=PEER_B)
        # Old queued frames must be discarded so neither PEER_A nor PEER_B receives stale frames.
        self.assertEqual(mixer.render_buses(), {})
        mixer.push('music', _tone(12000, 880.0))
        buses = mixer.render_buses()
        self.assertEqual(set(buses), {PEER_B})
        self.assertGreater(_peak(buses[PEER_B]), 10000)

    def test_master_mute_silences_remote_buses_but_keeps_local_bus(self):
        mixer = SourceBusMixer()
        mixer.add_input('music', 'local', gain=1.0)
        mixer.add_input('browser', PEER_A, gain=1.0)
        mixer.push('music', _const(5000))
        mixer.push('browser', _const(5000))
        buses = mixer.render_buses(master_gain=1.0, master_muted=True, local_destination='local')
        self.assertEqual(_peak(buses['local']), 5000)
        self.assertEqual(_peak(buses[PEER_A]), 0)

    def test_audio_mixer_tracks_per_source_levels_and_gain(self):
        mixer = AudioMixer(decoder_factory=_DummyDecoder)
        mixer.add_source(PEER_A, delay=0.02, gain=1.0)
        mixer.add_source(PEER_B, delay=0.02, gain=0.0)
        mixer.push(PEER_A, (0, 0, 1000, _tone(16000, 440.0)), 0.0)
        mixer.push(PEER_B, (0, 0, 1000, _tone(16000, 880.0)), 0.0)
        out = mixer.render(0.025)
        self.assertIsNotNone(out)
        self.assertGreater(pcm_level(out), 0.5)
        levels = mixer.source_levels()
        self.assertGreater(levels[PEER_A], 0.3)
        self.assertEqual(levels[PEER_B], 0.0)
        mixer.set_gain(PEER_B, 0.5)
        mixer.push(PEER_B, (1, SAMPLES, 2000, _tone(16000, 880.0)), 0.03)
        mixer.render(0.035)
        self.assertGreater(mixer.source_levels()[PEER_B], 0.1)
        mixer.close()


class SwitchProtocolTests(unittest.TestCase):
    def test_switch_capability_is_extension_only_and_desktop_only(self):
        caps = ['audio_follow_v1', 'audio_refusal_v1', protocol.AUDIO_APPROVAL_CAPABILITY,
                protocol.AUDIO_SWITCH_CAPABILITY]
        self.assertNotIn(protocol.AUDIO_SWITCH_CAPABILITY, protocol.caps_for_peer(caps, 'windows', extended=False))
        self.assertIn(protocol.AUDIO_SWITCH_CAPABILITY, protocol.caps_for_peer(caps, 'windows', extended=True))
        self.assertNotIn(protocol.AUDIO_SWITCH_CAPABILITY, protocol.caps_for_peer(caps, 'ios', extended=True))

    def test_switch_messages_validate_strictly(self):
        valid_route = dict(type='audio_switch_route', version=1, sequence=1,
                           want_receive=True, want_send=False, duplex=True, per_app=True)
        self.assertIsNotNone(protocol.read_audio_switch_route(valid_route))
        self.assertIsNone(protocol.read_audio_switch_route(dict(valid_route, extra=1)))
        self.assertIsNone(protocol.read_audio_switch_route(dict(valid_route, want_receive=1)))

        stream_id = protocol.id_text(b'BAUDSWCH' + (2).to_bytes(8, 'big'))
        valid_state = dict(type='audio_switch_state', version=1, sequence=2,
                           row='sound', state='started', stream=stream_id)
        self.assertIsNotNone(protocol.read_audio_switch_state(valid_state))
        self.assertIsNone(protocol.read_audio_switch_state(dict(valid_state, state='blocked')))
        self.assertIsNotNone(protocol.read_audio_switch_state(
            dict(type='audio_switch_state', version=1, sequence=3, row='sound', state='blocked', reason='muted')))

    def test_switch_stream_lifecycle_offer_accept_renew_and_retire(self):
        token = protocol.id_text(bytes(range(32)))
        a = protocol.LinkSession(token, protocol.ROLE_INITIATOR)
        b = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
        b.accept_preamble(a.preamble())
        a.accept_preamble(b.preamble())
        b.open(a.seal({'type': 'hello'})[4:])
        a.open(b.seal({'type': 'welcome'})[4:])
        id_a = bytes([1]) * 16
        id_b = bytes([2]) * 16
        a.bind_media_peer(id_a, id_b)
        b.bind_media_peer(id_b, id_a)

        offer = a.audio_offer(make_stream_id(STREAM_KIND_PLAYBACK), 40001, switch_route=1)
        self.assertEqual(offer['switch_route'], 1)
        self.assertNotIn('control_route', offer)
        recv_chan, accept = b.accept_audio_offer(offer, peer_host='127.0.0.1', port=40002)
        send_chan = a.finish_audio_offer(offer, accept, peer_host='127.0.0.1')
        stream_bytes = protocol.read_id(offer['stream'])
        self.assertEqual(stream_bytes[:8], b'BAUDSWCH')

        renew = a.audio_renew(stream_bytes)
        renew_ok = b.accept_audio_renew(renew)
        a.finish_audio_renew(renew_ok)
        self.assertEqual(send_chan.epoch, 2)
        self.assertEqual(recv_chan.epoch, 2)

        a.retire_switch_audio(offer['stream'])
        b.retire_switch_audio(offer['stream'])
        self.assertEqual(len(a._switch_audio_ids), 0)
        self.assertEqual(len(b._switch_audio_ids), 0)

        with self.assertRaises(protocol.ProtocolError):
            a.audio_offer(make_stream_id(STREAM_KIND_PLAYBACK), 40003, control_route=1, switch_route=1)

    def test_blocker_copy_explains_cause_and_omits_open_audio_on_page(self):
        from core.audio_status_copy import BLOCKER_COPY, route_problem

        for key in ('output_missing', 'pipewire_access', 'backend_unavailable', 'worker_failed', 'sound_timeout'):
            text = BLOCKER_COPY[key]
            self.assertIn('because', text, key)
            self.assertNotIn('Open Audio', text, key)

        self.assertNotIn('Open Audio', route_problem('Studio PC', 'worker_failed', 'local'))
        self.assertNotIn('Open Audio', route_problem('Studio PC', 'pipewire_access', 'local'))
        self.assertIn('Open Audio', route_problem('Studio PC', 'worker_failed', 'local', notice=True))
        self.assertIn('Open Audio', route_problem('Studio PC', 'pipewire_access', 'local', notice=True))

    def test_a_pair_made_by_a_group_cannot_be_chosen_for_sound(self):
        from core.tests.audio_page_fixture import PEER, AudioFixture
        from core.audio_page_model import audio_switch_model
        for extra, usable in (({'group_id': 'g'}, False), ({'group_id': 'g', 'group_existing': True}, True)):
            with self.subTest(extra=extra):
                fixture = AudioFixture(platform='macos')
                fixture.settings['peers'] = [dict(peer, **extra) if peer['id'] == PEER else peer
                                             for peer in fixture.settings['peers']]
                model = audio_switch_model(fixture.settings, fixture, 'macos')
                row = next(row for row in model.peer_rows if row.id == PEER)
                self.assertEqual(usable, row.available)
                self.assertEqual(usable, PEER in dict(model.local_row.play_on_choices))
                for programme in model.programme_rows:
                    self.assertEqual(usable, PEER in dict(programme.play_on_choices))

    def test_switch_receive_blocker_uses_local_automatic_fix_label(self):
        from core.audio_page_model import audio_switch_model
        from core.tests.audio_page_fixture import AudioFixture, PEER

        for platform, blocker, expected_action, expected_label in (
                ('linux', 'pipewire_access', 'fix', 'View Linux audio setup'),
                ('macos', 'output_missing', 'choose', 'Choose a device'),
                ('macos', 'playback_permission_denied', 'fix', 'Try again'),
                ('macos', 'worker_failed', 'fix', 'Try again')):
            with self.subTest(platform=platform, blocker=blocker):
                fixture = AudioFixture(platform=platform)
                fixture.product = audio.AudioProduct(platform=platform, backend=_FakeBackend(), feature_enabled=True)
                fixture.settings['audio_follow']['peer_routes'] = {
                    PEER: dict(play_on=audio.ROUTE_LOCAL, volume=100, muted=False),
                }
                fixture.switch_model['peer_links'][PEER]['receive_blocker'] = blocker
                model = audio_switch_model(fixture.settings, fixture, platform)
                row = model.peer_rows[0]
                self.assertEqual((row.action, row.action_label, row.action_reason, row.action_owner),
                                 (expected_action, expected_label, blocker, 'local'))
                self.assertNotIn('Open Audio', row.status)


if __name__ == '__main__':
    unittest.main()
