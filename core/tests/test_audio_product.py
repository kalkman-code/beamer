"""Product policy with synthetic identities, devices and streams; no native imports."""

import unittest
from unittest import mock

from core import audio_product as audio
from core import i18n


A = 'YWFhYWFhYWFhYWFhYWFhYQ'
B = 'YmJiYmJiYmJiYmJiYmJiYg'


class Stream:
    def __init__(self):
        self.channel = self
        self.events = []

    def revoke(self):
        self.events.append('revoke')

    def close(self):
        self.events.append('close')


class Backend:
    capture_available = True
    playback_available = True
    permission = 'ready'
    route = 'route-1'
    outputs = ({'id': 'headphones', 'name': 'Headphones', 'available': True},)

    def __init__(self):
        self.calls = []
        self.fail = False

    def snapshot(self):
        return dict(capture_available=self.capture_available,
                    playback_available=self.playback_available, permission=self.permission,
                    route=self.route, outputs=self.outputs)

    def request_permission(self):
        self.calls.append('permission')
        return self.permission

    def start_send(self, peer):
        self.calls.append(('send', peer))
        if self.fail:
            raise OSError('device lost')
        return Stream()

    def start_receive(self, peer, output):
        self.calls.append(('receive', peer, output))
        return Stream()


class AudioProductTests(unittest.TestCase):
    def test_consent_text_says_the_microphone_is_captured_only_with_mic_sharing_on(self):
        # GitHub #23: 1.6 ships microphone sharing, so the consent text may not deny mic capture.
        for text in (audio.USAGE_DESCRIPTION, audio.CONSENT_EXPLANATION):
            with self.subTest(text=text[:40]):
                self.assertNotIn('does not capture your microphone', text)
                self.assertNotIn('No microphone audio is captured', text)
                self.assertIn('only when you turn on microphone sharing', text)

    def test_capture_hint_does_not_deny_mic_sharing(self):
        # The hint shows on the Audio page next to Share microphone, so it may be read with mic
        # sharing on; "No microphone audio is shared" would then be false.
        for platform in ('macos', 'windows', 'linux'):
            for selected in (audio.ALL_APPS, 'app.one'):
                with self.subTest(platform=platform, selected=selected):
                    text = audio.capture_hint(platform, selected, {audio.ALL_APPS, 'app.one'})
                    self.assertNotIn('No microphone audio is shared', text)
                    self.assertTrue(text.endswith(
                        'Microphone audio is shared only when you turn on microphone sharing.'), text)

    def test_page_status_matches_pause_and_output_state(self):
        ready = audio.RoutingState(True, True, 'Choose connected headphones. Audio will not fall back to speakers.')
        paused = audio.page_status(ready, {'paused': True}, 'phones', {'phones'})
        self.assertEqual(paused, 'Audio is paused.')
        unavailable = audio.page_status(ready, {}, 'missing', {'phones'})
        self.assertIn('Saved output unavailable', unavailable)
        self.assertIn('Speakers stay off', unavailable)
        selected = audio.page_status(ready, {}, 'phones', {'phones'})
        self.assertIn('Audio is ready', selected)
        self.assertNotIn('Choose connected headphones', selected)

    def test_page_status_keeps_forwarding_off_with_a_saved_output(self):
        snapshot = dict(available=True)
        routing = audio.routing_state(False, snapshot, 'macos')
        for paused in (False, True):
            with self.subTest(paused=paused):
                status = audio.page_status(routing, dict(snapshot, paused=paused), 'missing', {'phones'})
                self.assertEqual(status, 'Audio forwarding is off.')

    def test_page_status_keeps_paused_recovery_instructions(self):
        self.configure()
        self.backend.fail = True
        self.assertFalse(self.product.start_send(A))
        for recovery in (self.product.status, 'Audio session ended. Resume audio to try again.'):
            with self.subTest(recovery=recovery):
                snapshot = dict(available=True, paused=True, status=recovery)
                routing = audio.routing_state(True, snapshot, 'macos')
                status = audio.page_status(routing, snapshot, 'headphones', {'headphones'})
                self.assertEqual(status, recovery)

    def test_page_status_recognises_the_translated_output_prompt(self):
        with mock.patch.object(i18n, '_translations', i18n.load('qps')):
            snapshot = dict(available=True)
            routing = audio.routing_state(True, snapshot, 'macos')
            status = audio.page_status(routing, snapshot, 'headphones', {'headphones'})
            self.assertEqual(status, i18n.tr('Audio is ready. Speakers are not used automatically.'))

    def test_unavailable_forwarding_cannot_show_routing_on(self):
        for platform in ('macos', 'windows', 'linux'):
            for configured in (False, True):
                for discovered in (False, True):
                    for reason in ('', 'Audio forwarding is unavailable because the codec is missing.'):
                        state = dict(available=discovered, unavailable_reason=reason,
                                     status=audio.platform_status(platform))
                        with self.subTest(platform=platform, configured=configured, state=state):
                            routing = audio.routing_state(configured, state, platform)
                            available = discovered and not reason
                            self.assertEqual(routing.available, available)
                            self.assertEqual(routing.on, configured and available)
                            if not available:
                                self.assertEqual(routing.status, reason or audio.platform_status(platform))
                            if routing.on:
                                self.assertNotIn('unavailable', routing.status)

    def setUp(self):
        self.backend = Backend()
        self.product = audio.AudioProduct(self.backend, feature_enabled=True)
        self.settings = dict(enabled=True, capture_consent=True, destination=A,
                             output='headphones', sources=[A], muted=False)
        self.peers = [dict(id=A, connected=True, caps=['audio_follow_v1'], in_use=True)]

    def configure(self):
        self.product.configure(self.settings, self.peers)

    def test_windows_saved_output_fallback_requires_an_available_physical_default(self):
        self.product.platform = 'windows'
        self.settings = audio.desktop_preferences(dict(hear_controlled=True, output='tv', mic_input='saved-mic'))
        self.configure()
        phones = dict(id='headphones', available=True)
        state = dict(default_output='headphones', default_mic='other-mic', outputs=[phones])
        self.assertEqual(self.product.automatic_endpoint('receive', state), 'headphones')
        self.assertEqual(self.product.automatic_endpoint('mic_send', state), '')
        for rows in ([], [dict(phones, virtual=True)], [dict(phones, available=False)],
                     [dict(phones, id='another')]):
            with self.subTest(rows=rows):
                self.assertEqual(self.product.automatic_endpoint('receive', dict(state, outputs=rows)), '')
        self.assertEqual(self.product.automatic_endpoint('receive', dict(state, default_output='')), '')
        self.product.platform = 'macos'
        self.assertEqual(self.product.automatic_endpoint('receive', state), '')

    def test_sender_without_local_output_explains_app_authorisation(self):
        self.backend.playback_available = False
        self.backend.outputs = ()
        self.backend.permission = 'not_determined'
        self.settings['output'] = ''
        self.configure()
        self.assertFalse(self.product.start_send(A))
        self.assertIn('App to share in Audio', self.product.status)
        self.assertNotIn('Choose connected headphones', self.product.status)

    def test_receiver_without_playback_reports_the_missing_adapter(self):
        self.backend.playback_available = False
        self.backend.outputs = ()
        self.settings.update(destination='', capture_consent=False, output='')
        self.configure()
        self.assertFalse(self.product.start_receive(A))
        self.assertIn('Receiving audio is unavailable', self.product.status)
        self.assertEqual(self.backend.calls, [])

    def test_denied_capture_permission_remains_visible_after_refresh(self):
        self.backend.permission = 'denied'
        self.configure()
        self.configure()
        self.assertFalse(self.product.start_send(A))
        self.assertIn('permission was not granted', self.product.status)

    def test_sender_with_no_destination_gets_a_destination_instruction(self):
        self.settings.update(destination='', sources=[])
        self.configure()
        # The sentence names the row as the Audio page labels it.
        self.assertIn('under Play on in Audio', self.product.status)

    def test_disconnected_destination_is_reported_before_native_capture(self):
        self.peers = []
        self.configure()
        self.assertFalse(self.product.start_send(A))
        self.assertIn('destination is not connected', self.product.status)
        self.assertEqual(self.backend.calls, [])

    def test_defaults_and_invalid_values_never_grant_consent(self):
        self.assertEqual(audio.normalise(None), dict(enabled=True, capture_consent=False,
                         destination='', output='', muted=False, send_muted=False, playback_muted=False, sources=[]))
        config = audio.normalise(dict(enabled=1, capture_consent='yes', sources=[A, A, B, 'bad'],
                                      destination='bad', output='\x00', muted='no'))
        self.assertFalse(config['enabled'])
        self.assertFalse(config['capture_consent'])
        self.assertEqual(config['sources'], [A, B])
        self.assertEqual(config['destination'], '')
        self.assertEqual(config['output'], '')
        self.assertTrue(config['muted'])

    def test_legacy_mute_migrates_without_losing_either_protection(self):
        for legacy in (True, False):
            raw = audio.normalise(dict(muted=legacy))
            self.assertEqual(raw['send_muted'], legacy)
            self.assertEqual(raw['playback_muted'], legacy)
            self.assertEqual(audio.normalise(raw), raw)
        raw = audio.normalise(dict(muted=True, send_muted=False, playback_muted=True))
        self.assertFalse(raw['send_muted'])
        self.assertTrue(raw['playback_muted'])
        self.assertTrue(raw['muted'])  # safe downgrade to an older combined-mute build
        for field in ('send_muted', 'playback_muted'):
            for invalid in (None, 0, 1, 'false', [], {}):
                self.assertTrue(audio.normalise({field: invalid})[field])

    def test_each_mute_blocks_only_its_direction_and_preserves_the_other_worker(self):
        for active, mute, blocked in (('send', 'playback_muted', 'receive'),
                                      ('receive', 'send_muted', 'send')):
            with self.subTest(active=active):
                self.product.close()
                self.product = audio.AudioProduct(self.backend, feature_enabled=True)
                self.configure()
                self.assertTrue(self.product._start(active, A))
                worker = self.product.streams[(active, A)]
                self.settings[mute] = True
                self.configure()
                self.assertIs(self.product.streams[(active, A)], worker)
                self.assertEqual(worker.events, [])
                self.assertFalse(self.product._allowed(blocked, A))
                self.settings[mute] = False

    def test_each_mute_revokes_its_active_worker_and_can_be_cleared(self):
        for active, field in (('send', 'send_muted'), ('receive', 'playback_muted')):
            with self.subTest(active=active):
                self.product.close()
                self.product = audio.AudioProduct(self.backend, feature_enabled=True)
                self.configure()
                self.assertTrue(self.product._start(active, A))
                worker = self.product.streams[(active, A)]
                self.settings[field] = True
                self.configure()
                self.assertEqual(worker.events, ['revoke', 'close'])
                self.assertFalse(self.product._start(active, A))
                self.settings[field] = False
                self.configure()
                self.assertTrue(self.product._start(active, A))

    def test_default_build_can_start_a_consented_receive_stream(self):
        product = audio.AudioProduct(self.backend)
        product.configure(self.settings, self.peers)
        self.assertTrue(product.start_receive(A))
        self.assertEqual(self.backend.calls, [('receive', A, 'headphones')])

    def test_explicitly_disabled_build_cannot_be_bypassed_by_saved_enabled(self):
        product = audio.AudioProduct(self.backend, feature_enabled=False)
        product.configure(self.settings, self.peers)
        self.assertFalse(product.start_send(A))
        self.assertFalse(product.start_receive(A))
        self.assertEqual(self.backend.calls, [])

    def test_off_switch_does_not_even_probe_a_native_backend(self):
        probes = []
        self.backend.snapshot = lambda: probes.append('native probe')
        product = audio.AudioProduct(self.backend, feature_enabled=False)
        product.configure(self.settings, self.peers)
        self.product.configure(dict(self.settings, enabled=False), self.peers)
        self.assertEqual(probes, [])

    def test_malformed_capability_and_native_snapshot_fail_closed(self):
        self.product.configure(self.settings, [dict(self.peers[0], caps=None)])
        self.assertFalse(self.product.start_receive(A))
        self.backend.snapshot = lambda: dict(route='bad', outputs=None)
        self.configure()
        self.assertFalse(self.product.start_receive(A))
        self.assertEqual(self.product.status, 'Audio stopped. Check your headphones and choose the output again.')

    def test_only_explicit_destination_can_send_after_local_consent(self):
        self.configure()
        self.assertFalse(self.product.start_send(B))
        self.assertTrue(self.product.start_send(A))
        self.assertEqual(self.backend.calls, [('send', A)])

    def test_local_capture_consent_is_separate_from_receiving_permission(self):
        self.settings['capture_consent'] = False
        self.configure()
        self.assertFalse(self.product.start_send(A))
        self.assertTrue(self.product.start_receive(A))

    def test_receiving_requires_whitelist_and_pinned_available_output(self):
        for changes in ({'sources': []}, {'output': ''}, {'output': 'missing'}):
            with self.subTest(changes=changes):
                self.product.configure(dict(self.settings, **changes), self.peers)
                self.assertFalse(self.product.start_receive(A))
        self.assertEqual(self.backend.calls, [])

    def test_stale_unpaired_disabled_mobile_or_incapable_peer_is_refused(self):
        for changes in ({'connected': False}, {'in_use': False}, {'caps': []},
                        {'platform': 'ios'}, {'platform': 'android'}):
            with self.subTest(changes=changes):
                self.product.configure(self.settings, [dict(self.peers[0], **changes)])
                self.assertFalse(self.product.start_send(A))
                self.assertFalse(self.product.start_receive(A))

    def test_star_topology_refuses_capture_while_receiving(self):
        self.configure()
        self.assertTrue(self.product.start_receive(A))
        self.assertFalse(self.product.start_send(A))
        self.assertEqual(len(self.backend.calls), 1)

    def test_star_topology_refuses_receiving_while_capturing(self):
        self.configure()
        self.assertTrue(self.product.start_send(A))
        self.assertFalse(self.product.start_receive(A))

    def test_duplicate_offer_does_not_replace_or_leak_stream(self):
        self.configure()
        self.assertTrue(self.product.start_receive(A))
        self.assertFalse(self.product.start_receive(A))
        self.assertEqual(len(self.backend.calls), 1)

    def test_revoking_source_stops_and_revokes_before_native_close(self):
        self.configure()
        self.product.start_receive(A)
        stream = self.product.streams[('receive', A)]
        self.settings['sources'] = []
        self.configure()
        self.assertEqual(stream.events, ['revoke', 'close'])
        self.assertEqual(self.product.streams, {})

    def test_mute_disable_consent_or_disconnect_stops_stream(self):
        for field, value in (('muted', True), ('enabled', False), ('capture_consent', False)):
            with self.subTest(field=field):
                self.product = audio.AudioProduct(self.backend, feature_enabled=True)
                self.product.configure(self.settings, self.peers)
                self.product.start_send(A)
                stream = self.product.streams[('send', A)]
                self.product.configure(dict(self.settings, **{field: value}), self.peers)
                self.assertEqual(stream.events, ['revoke', 'close'])
        self.configure()
        self.product.start_send(A)
        stream = self.product.streams[('send', A)]
        self.product.configure(self.settings, [])
        self.assertEqual(stream.events, ['revoke', 'close'])

    def test_device_unplug_never_falls_back_to_speakers(self):
        self.configure()
        self.product.start_receive(A)
        stream = self.product.streams[('receive', A)]
        self.backend.outputs = ({'id': 'speakers', 'name': 'Speakers', 'available': True},)
        self.configure()
        self.assertEqual(stream.events, ['revoke', 'close'])
        self.assertFalse(self.product.start_receive(A))
        self.assertIn('headphones', self.product.status.lower())

    def test_saved_settings_arriving_after_defaults_do_not_pause(self):
        # Every app start configures defaults first (no output, no destination), then the saved settings.
        saved = self.settings
        self.settings = audio.normalise(None)
        self.configure()
        self.settings = saved
        self.configure()
        self.assertTrue(self.product.start_receive(A))

    def test_choosing_an_output_while_idle_does_not_need_resume(self):
        self.settings['output'] = ''
        self.configure()
        self.settings['output'] = 'headphones'
        self.configure()
        self.assertTrue(self.product.start_receive(A))

    def test_unrelated_output_change_keeps_the_stream(self):
        self.configure()
        self.product.start_receive(A)
        stream = self.product.streams[('receive', A)]
        self.backend.route = 'tv-asleep'
        self.backend.outputs = self.backend.outputs + (
            {'id': 'tv', 'name': 'TV', 'available': True},)
        self.configure()
        self.assertEqual(stream.events, [])
        self.assertIs(self.product.streams[('receive', A)], stream)

    def test_changing_the_chosen_output_while_playing_pauses_until_resume(self):
        self.backend.outputs = self.backend.outputs + (
            {'id': 'speakers', 'name': 'Speakers', 'available': True},)
        self.configure()
        self.product.start_receive(A)
        stream = self.product.streams[('receive', A)]
        self.settings['output'] = 'speakers'
        self.configure()
        self.assertEqual(stream.events, ['revoke', 'close'])
        self.assertFalse(self.product.start_receive(A))
        self.configure()
        self.assertFalse(self.product.start_receive(A))
        self.product.resume()
        self.assertTrue(self.product.start_receive(A))
        self.assertIsNot(self.product.streams[('receive', A)], stream)

    def test_replug_with_same_route_token_still_requires_explicit_resume(self):
        self.configure()
        self.product.start_receive(A)
        outputs = self.backend.outputs
        self.backend.outputs = ()
        self.configure()
        self.backend.outputs = outputs
        self.configure()
        self.assertFalse(self.product.start_receive(A))
        self.product.resume()
        self.assertTrue(self.product.start_receive(A))

    def test_native_permission_loss_does_not_restart_on_recovery(self):
        self.configure()
        self.product.start_send(A)
        self.backend.permission = 'denied'
        self.configure()
        self.backend.permission = 'ready'
        self.configure()
        self.assertFalse(self.product.start_send(A))
        self.product.resume()
        self.assertTrue(self.product.start_send(A))

    def test_snapshot_or_start_failure_is_visible_and_stops_streams(self):
        self.configure()
        self.backend.fail = True
        self.assertFalse(self.product.start_send(A))
        self.assertEqual(self.product.status, 'Audio stopped. Check your headphones and choose the output again.')
        self.assertEqual(self.product.streams, {})
        self.backend.snapshot = lambda: (_ for _ in ()).throw(OSError('route gone'))
        self.configure()
        self.assertEqual(self.product.status, 'Audio stopped. Check your headphones and choose the output again.')

    def test_no_permission_request_before_explicit_explained_consent(self):
        self.backend.permission = 'not_requested'
        self.configure()
        self.assertFalse(self.product.start_send(A))
        self.assertEqual(self.backend.calls, [])
        self.assertFalse(self.product.request_capture_permission(confirmed=False))
        self.assertEqual(self.backend.calls, [])
        self.assertFalse(self.product.request_capture_permission(confirmed=True))
        self.assertEqual(self.backend.calls, ['permission'])

    def test_default_backend_is_explicitly_unavailable_on_all_platforms(self):
        for platform in ('macos', 'windows', 'linux'):
            with self.subTest(platform=platform):
                product = audio.AudioProduct(platform=platform, feature_enabled=True)
                product.configure(self.settings, self.peers)
                self.assertFalse(product.start_send(A))
                self.assertFalse(product.start_receive(A))
                self.assertIn('unavailable', product.status.lower())

    def test_permission_denial_invalidates_a_previous_ready_snapshot(self):
        self.configure()
        self.backend.permission = 'denied'
        self.assertFalse(self.product.request_capture_permission(confirmed=True))
        self.assertFalse(self.product.start_send(A))

    def test_revocation_exception_does_not_strand_other_workers(self):
        self.peers.append(dict(id=B, connected=True, caps=['audio_follow_v1']))
        self.settings['sources'].append(B)
        self.configure()
        self.product.start_receive(A)
        self.product.start_receive(B)
        first = self.product.streams[('receive', A)]
        second = self.product.streams[('receive', B)]
        first.revoke = lambda: (_ for _ in ()).throw(ValueError('already revoked'))
        self.product.close()
        self.assertEqual(first.events, ['close'])
        self.assertEqual(second.events, ['revoke', 'close'])
        self.assertEqual(self.product.streams, {})

    def test_local_audio_consent_is_not_exported_through_settings_sync(self):
        from core import settings_sync
        exported = settings_sync.message_data(True, 1, values=dict(audio_follow=self.settings))
        self.assertNotIn('audio_follow', repr(exported))

    def test_shutdown_is_idempotent_even_when_worker_close_fails(self):
        self.configure()
        self.product.start_receive(A)
        stream = self.product.streams[('receive', A)]
        stream.close = lambda: (_ for _ in ()).throw(OSError('already stopped'))
        self.product.close()
        self.product.close()
        self.assertEqual(stream.events, ['revoke'])
        self.assertFalse(self.product.start_receive(A))

    def test_source_revocation_invalidates_real_session_media_handle(self):
        from core.tests.test_audio_security import pair
        source, destination = pair()
        source.bind_media_peer(b'a' * 16, b'b' * 16)
        destination.bind_media_peer(b'b' * 16, b'a' * 16)
        channel = destination.audio_channel(b's' * 16, sending=False,
                                            endpoint=('127.0.0.1', 24820))
        self.backend.start_receive = lambda peer, output: type(
            'NativeStream', (), {'channel': channel, 'close': lambda self: None})()
        self.configure()
        self.assertTrue(self.product.start_receive(A))
        self.product.configure(dict(self.settings, sources=[]), self.peers)
        with self.assertRaisesRegex(ValueError, 'revoked'):
            channel.open(b'invalid', ('127.0.0.1', 24820))


if __name__ == '__main__':
    unittest.main()
