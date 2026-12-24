"""Two paired computers that each name the other as destination and as a source.

Exercises a Mac and PC configuration in process with the real
LinkSession control messages and synthetic native audio:

- MacBook: destination = the PC, output = an available device, sources = [the PC].
- PC: destination = the MacBook, output = "" (never chosen), sources = [the MacBook].

In the failing case both offers were refused, and Resume repeated the refusals.
"""

import time
import unittest
from unittest import mock

from core import protocol
from core.tests import made_up_time
from core.tests.test_audio_security import pair, A, B
from core.tests.test_audio_service import Adapter, Player, SyntheticCodec, SyntheticMixer

from core.audio_service import Attachment, AudioService, OUTPUT_LISTENER_HOLD

MAC, RIG = protocol.id_text(A), protocol.id_text(B)
REFUSAL_PHRASES = {
    'routing_off': 'Sound is off on the destination computer',
    'source_denied': 'does not allow audio from this computer',
    'muted': 'muted on the destination computer',
    'paused': 'paused on the destination computer',
}


class GrantingAdapter(Adapter):
    def request_permission(self):
        return 'ready'


class TwoOutputs(GrantingAdapter):
    def snapshot(self):
        state = super().snapshot()
        state['outputs'] = state['outputs'] + [dict(id='phones2', name='Headphones 2', available=True)]
        return state

    def playback(self, output):
        player = Player()
        self.players.append(player)
        return player


@made_up_time.each_test
class MutualRouteTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic-test-codec'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def service(self, adapter=None):
        service = AudioService(adapter=adapter or GrantingAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        return service

    def pair(self, rig_output='', swap=False, rig_adapter=None, refusal=True):
        """The MacBook is ``mac`` (id A), the PC is ``rig`` (id B); both settings as observed.

        ``swap`` gives the MacBook the higher id, for rules that depend on id order."""
        mac, rig = self.service(), self.service(rig_adapter)
        a, b = pair()
        own, other = (B, A) if swap else (A, B)
        mac_id, rig_id = protocol.id_text(own), protocol.id_text(other)
        a.bind_media_peer(own, other)
        b.bind_media_peer(other, own)
        to_mac, to_rig = [], []
        caps = ['audio_follow_v1'] + (['audio_refusal_v1'] if refusal else [])
        mac.attach('link', a, rig_id, '127.0.0.1', caps, lambda m: to_rig.append(m) or True)
        rig.attach('link', b, mac_id, '127.0.0.1', caps, lambda m: to_mac.append(m) or True)
        mac.configure(dict(enabled=True, capture_consent=True, muted=False, output='phones',
                           destination=rig_id, sources=[rig_id]), [])
        rig.configure(dict(enabled=True, capture_consent=True, muted=False, output=rig_output,
                           destination=mac_id, sources=[mac_id]), [])

        def pump(seconds=.3, rig_first=True):
            # Delivers the encrypted control messages both ways until the link is quiet.
            quiet = time.monotonic() + seconds
            while time.monotonic() < quiet:
                deliveries = ((to_rig, rig, b, a), (to_mac, mac, a, b))
                for messages, receiver, receiving_session, sending_session in (
                        deliveries if rig_first else deliveries[::-1]):
                    while messages:
                        receiver.handle('link', receiving_session.open(sending_session.seal(messages.pop(0))[4:]))
                        quiet = time.monotonic() + seconds
                time.sleep(.002)
        return mac, rig, pump

    @staticmethod
    def allow_app(service):
        # The Audio page's "Allow app audio" action.
        service.select_sources(pids=(123,))
        return service.request_capture_permission(confirmed=True)

    def test_refused_offer_does_not_stop_the_sender_receiving_from_its_allowed_source(self):
        mac, rig, pump = self.pair()
        with self.assertLogs('core.audio_service', 'WARNING') as logs:
            self.assertTrue(self.allow_app(mac))     # 13:44:42 the MacBook offers to the PC
            pump()
            self.assertTrue(self.allow_app(rig))     # 13:45:15 the PC offers to the MacBook
            pump()
        text = '\n'.join(logs.output)
        self.assertIn('Audio offer refused by the paired computer', text)
        self.assertEqual(text.count('Audio receive request refused'), 1, text)
        self.assertIn(('receive', RIG), mac.product.streams, mac.snapshot())
        self.assertIn(('send', MAC), rig.product.streams, rig.snapshot())
        self.assertFalse(mac.snapshot()['paused'])
        self.assertFalse(rig.snapshot()['paused'])

    def test_resume_after_the_refusal_does_not_loop_into_more_refusals(self):
        mac, rig, pump = self.pair()
        self.allow_app(mac)
        pump()
        self.allow_app(rig)
        pump()
        for service in (mac, rig, mac, rig):  # 13:52 the Resume presses
            service.resume()
            pump()
        self.assertIn(('receive', RIG), mac.product.streams, mac.snapshot())
        self.assertIn(('send', MAC), rig.product.streams, rig.snapshot())

    def test_status_names_what_refused_and_the_action_on_both_computers(self):
        mac, rig, pump = self.pair()
        self.allow_app(mac)
        pump()
        refused = rig.snapshot()['status']
        self.assertIn('refused', refused)
        self.assertIn('Output device', refused)
        sender = mac.snapshot()
        self.assertIn('no output is selected', sender['status'])
        self.assertIn('Choose an output there', sender['status'])
        self.assertIn('Resume audio', sender['status'])
        self.assertTrue(sender['paused'], 'the sender offers Resume audio after a refusal')

    def test_saved_unavailable_output_and_no_selection_have_distinct_sender_reasons(self):
        for output, expected in (('', 'no output is selected'),
                                 ('missing-output', 'saved output is unavailable')):
            with self.subTest(output=output):
                adapter = TwoOutputs() if output else None
                mac, rig, pump = self.pair(rig_output=output, rig_adapter=adapter)
                if output:
                    rig.product._paused = True
                self.allow_app(mac)
                pump()
                self.assertIn(expected, mac.snapshot()['status'])
                if output:
                    self.assertIn('Choose an available output', rig.snapshot()['status'])
                else:
                    self.assertIn('no Output device is chosen', rig.snapshot()['status'])

    def test_legacy_peer_keeps_the_reasonless_stop_fallback(self):
        mac, rig, pump = self.pair(rig_output='missing-output',
                                   rig_adapter=TwoOutputs(), refusal=False)
        self.allow_app(mac)
        pump()
        status = mac.snapshot()['status']
        self.assertIn('did not accept audio', status)
        self.assertNotIn('saved output is unavailable', status)

    def test_receiving_off_source_denied_mute_pause_and_platform_refusals(self):
        cases = (
            ('routing_off', {'enabled': False}),
            ('source_denied', {'sources': []}),
            ('muted', {'playback_muted': True}),
            ('paused', {'paused': True}),
        )
        for expected, changes in cases:
            with self.subTest(reason=expected):
                mac, rig, pump = self.pair()
                if expected == 'paused':
                    rig.configure(dict(rig.raw, output='phones'), [])
                    rig.product._paused = True
                else:
                    rig.configure(dict(rig.raw, **changes), [])
                self.allow_app(mac)
                pump()
                self.assertIn(REFUSAL_PHRASES[expected], mac.snapshot()['status'])

        class NoPlayback(TwoOutputs):
            def snapshot(self):
                state = super().snapshot()
                state.update(playback_available=False, playback_permission='unavailable')
                return state

        mac, rig, pump = self.pair(rig_adapter=NoPlayback())
        self.allow_app(mac)
        pump()
        self.assertIn('cannot play audio on the destination computer', mac.snapshot()['status'])

        class NoPlaybackPermission(TwoOutputs):
            def snapshot(self):
                state = super().snapshot()
                state.update(playback_available=False, playback_permission='denied')
                return state

        mac, rig, pump = self.pair(rig_adapter=NoPlaybackPermission())
        self.allow_app(mac)
        pump()
        self.assertIn('cannot access audio playback', mac.snapshot()['status'])

    def test_capture_permission_does_not_mask_missing_playback_output(self):
        class CaptureDenied(TwoOutputs):
            def snapshot(self):
                state = super().snapshot()
                state['permission'] = 'denied'
                return state

        mac, rig, pump = self.pair(rig_output='missing-output', rig_adapter=CaptureDenied())
        self.allow_app(mac)
        pump()
        self.assertIn('saved output is unavailable', mac.snapshot()['status'])

    def test_native_playback_failure_sends_only_the_safe_device_code(self):
        class BrokenPlayback(TwoOutputs):
            def playback(self, output):
                raise RuntimeError('native device identifier secret')

        mac, rig, pump = self.pair(rig_output='phones', rig_adapter=BrokenPlayback())
        self.allow_app(mac)
        pump()
        deadline = time.monotonic() + 1
        while 'could not open its audio output' not in mac.snapshot()['status'] and time.monotonic() < deadline:
            pump()
        status = mac.snapshot()['status']
        self.assertIn('could not open its audio output', status)
        self.assertIn('select Resume audio here', status)
        self.assertIn('Resume audio there', status)
        self.assertTrue(rig.product._paused)
        self.assertNotIn('native device identifier secret', status)

    def test_unplugged_receiver_waits_for_the_original_sender_to_resume(self):
        adapter = TwoOutputs()
        mac, rig, pump = self.pair(rig_output='phones', rig_adapter=adapter)
        self.allow_app(mac)
        pump()
        self.assertIn(('receive', MAC), rig.product.streams)
        self.assertIn(('send', RIG), mac.product.streams)
        self.assertTrue(mac.attach('duplicate-link', mac.links['link'].session, RIG, '127.0.0.1',
                                   ('audio_follow_v1', 'audio_refusal_v1'), lambda _message: True))
        duplicate = Attachment(rig.links['link'].session, MAC, '127.0.0.1', lambda _message: True,
                               peer_caps=frozenset(('audio_follow_v1', 'audio_refusal_v1')))
        rig.links['duplicate-link'] = duplicate
        rig.selected = (456,)
        original_snapshot = adapter.snapshot

        def alternate_only():
            state = original_snapshot()
            state['outputs'] = [output for output in state['outputs'] if output['id'] == 'phones2']
            state['playback_available'] = True
            return state

        adapter.snapshot = alternate_only
        rig._refresh_snapshot(active=True)
        self.assertFalse(rig.product._paused)
        self.assertEqual(rig.links['link'].held, OUTPUT_LISTENER_HOLD)
        self.assertEqual(duplicate.held, OUTPUT_LISTENER_HOLD)
        self.assertTrue(rig.attach('late-link', rig.links['link'].session, MAC, '127.0.0.1',
                                   ('audio_follow_v1', 'audio_refusal_v1'), lambda _message: True))
        late = rig.links['late-link']
        self.assertEqual(late.held, OUTPUT_LISTENER_HOLD)
        self.assertNotIn(('send', RIG), rig.product.streams)
        pump()
        self.assertIn('saved output is unavailable', mac.snapshot()['status'])
        self.assertTrue(mac.links['duplicate-link'].held)
        mac._start()
        self.assertFalse(mac.links['duplicate-link'].pending)
        adapter.snapshot = original_snapshot
        rig.configure(dict(rig.raw, output='phones2'), [])
        rig._refresh_snapshot(active=True)
        restored = rig.snapshot(discover=False)
        self.assertFalse(restored['paused'])
        self.assertIn('sending computer', restored['status'])
        rig.configure(dict(rig.raw, playback_muted=True), [])
        muted = rig.snapshot(discover=False)['status']
        self.assertIn('muted', muted)
        self.assertNotIn('sending computer', muted)
        rig.configure(dict(rig.raw, playback_muted=False), [])
        rig.resume()
        rig._start()
        self.assertNotIn(('send', RIG), rig.product.streams)
        rig.configure(dict(rig.raw, sources=[]), [])
        self.assertEqual(rig.links['link'].held, '')
        self.assertEqual(duplicate.held, '')
        self.assertEqual(late.held, '')


    def test_choosing_the_output_then_resume_on_the_sender_starts_audio(self):
        mac, rig, pump = self.pair()
        self.allow_app(mac)
        pump()
        rig.configure(dict(rig.raw, output='phones'), [])
        pump()
        self.assertNotIn('refused', rig.snapshot()['status'])
        self.assertFalse(mac.product.streams)  # a refused sender waits for Resume, not a loop
        mac.resume()
        pump()
        self.assertIn(('send', RIG), mac.product.streams, mac.snapshot())
        self.assertIn(('receive', MAC), rig.product.streams, rig.snapshot())

    def test_a_refused_sender_does_not_offer_again_until_resume(self):
        mac, rig, pump = self.pair()
        sent = []
        post = mac.links['link'].post
        mac.links['link'].post = lambda m: sent.append(m['type']) or post(m)
        self.allow_app(mac)
        pump()
        time.sleep(1.2)
        pump()
        self.assertEqual(sent.count('audio_offer'), 1, sent)

    def test_crossing_offers_start_exactly_one_direction(self):
        mac, rig, pump = self.pair(rig_output='phones')
        # Both computers authorise an app before either offer is delivered.
        self.assertTrue(self.allow_app(mac))
        self.assertTrue(self.allow_app(rig))
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and not all(
                link.pending for service in (mac, rig) for link in service.links.values()):
            time.sleep(.005)
        pump()
        streams = set(mac.product.streams) | {(d, 'desk') for d, _peer in rig.product.streams}
        self.assertIn(streams, ({('receive', RIG), ('send', 'desk')}, {('send', RIG), ('receive', 'desk')}),
                      (mac.snapshot(), rig.snapshot()))
        self.assertFalse(mac.snapshot()['paused'])
        self.assertFalse(rig.snapshot()['paused'])

    def test_a_listener_selecting_its_source_as_destination_can_reverse_the_audio(self):
        mac, rig, pump = self.pair(rig_output='phones')
        self.allow_app(mac)
        pump()
        mac.configure(dict(mac.raw, destination=''), [])  # Destination computer = Off
        mac.resume()
        pump()
        self.allow_app(rig)
        pump()
        self.assertEqual(set(mac.product.streams), {('receive', RIG)})
        self.assertEqual(set(rig.product.streams), {('send', MAC)})

        mac.configure(dict(mac.raw, destination=RIG), [])  # Now send back to the source.
        pump()
        snapshot = mac.snapshot()
        self.assertNotIn('Resume audio on the sending computer', snapshot['status'])
        if ('send', RIG) not in mac.product.streams:
            self.assertTrue(snapshot['paused'], 'the Audio page must offer Resume here')
            mac.resume()
            pump()
        self.assertEqual(set(mac.product.streams), {('send', RIG)}, mac.snapshot())
        self.assertEqual(set(rig.product.streams), {('receive', MAC)}, rig.snapshot())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not rig.adapter.players[-1].frames:
            time.sleep(.02)
        self.assertTrue(rig.adapter.players[-1].frames, 'the reversed route plays audio')

    def test_crossing_offers_keep_the_only_direction_with_an_output_device(self):
        for rig_first in (True, False):
            with self.subTest(rig_first=rig_first):
                mac, rig, pump = self.pair()  # Higher-id rig can send but has no Output device.
                self.assertLess(A, B)
                self.assertTrue(self.allow_app(mac))
                self.assertTrue(self.allow_app(rig))
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline and not all(
                        link.pending for service in (mac, rig) for link in service.links.values()):
                    time.sleep(.005)
                self.assertTrue(mac.links['link'].pending)
                self.assertTrue(rig.links['link'].pending)
                pump(rig_first=rig_first)
                self.assertEqual(set(mac.product.streams), {('receive', RIG)}, mac.snapshot())
                self.assertEqual(set(rig.product.streams), {('send', MAC)}, rig.snapshot())
                self.assertFalse(mac.snapshot()['paused'])
                self.assertFalse(rig.snapshot()['paused'])
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and not mac.adapter.players[-1].frames:
                    time.sleep(.02)
                self.assertTrue(mac.adapter.players[-1].frames, 'the viable direction plays audio')

    def test_a_computer_set_up_both_ways_names_its_missing_output_while_it_waits(self):
        mac, rig, _pump = self.pair()
        self.assertTrue(self.allow_app(rig))  # its offer is not delivered yet
        self.assertIn('To receive audio here, choose an Output device', rig.snapshot()['status'])

    def test_both_computers_stopping_the_same_stream_settle_on_one_live_direction(self):
        # Both select Allow app audio while the PC sends: each stops the old stream and offers.
        mac, rig, pump = self.pair(rig_output='phones')
        self.allow_app(rig)
        pump()
        self.assertIn(('receive', RIG), mac.product.streams)
        self.allow_app(mac)
        self.allow_app(rig)
        time.sleep(.2)
        pump()
        time.sleep(1)
        pump()
        streams = {('mac',) + key[:1] for key in mac.product.streams} | {('desk',) + key[:1] for key in rig.product.streams}
        self.assertIn(streams, ({('mac', 'send'), ('desk', 'receive')}, {('mac', 'receive'), ('desk', 'send')}),
                      (mac.snapshot(), rig.snapshot()))
        receiver = mac if ('mac', 'receive') in streams else rig
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not receiver.adapter.players[-1].frames:
            time.sleep(.02)
        self.assertTrue(receiver.adapter.players[-1].frames, 'the live direction plays')

    def test_a_failed_live_send_does_not_stop_receiving_from_the_allowed_source(self):
        from core.tests.test_audio_service import Capture

        class Dying(Capture):
            def read_frame(self, timeout):
                if self.reads > 30:
                    raise TimeoutError('No native audio frame arrived')
                return super().read_frame(timeout)

        mac, rig, pump = self.pair(rig_output='phones')
        mac.adapter.capture = lambda sources: Dying()
        self.allow_app(mac)
        pump()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and mac.product.streams:
            time.sleep(.02)
        pump()
        self.assertFalse(mac.product.streams)
        self.assertFalse(mac.product._paused)
        self.assertTrue(mac.snapshot()['paused'], 'the failed send waits for Resume')
        self.allow_app(rig)
        pump()
        self.assertIn(('receive', RIG), mac.product.streams, mac.snapshot())

    def test_native_no_route_failure_names_the_connection_and_local_network_check(self):
        from core.tests.test_audio_service import Capture

        class Unreachable(Capture):
            def read_frame(self, timeout):
                raise OSError('Native audio sender failed: sendto: No route to host (errno 65)')

        mac, rig, pump = self.pair(rig_output='phones')
        mac.adapter.capture = lambda sources: Unreachable()
        self.allow_app(mac)
        pump()
        status = mac.snapshot()
        self.assertIn('cannot reach the other computer', status['status'])
        self.assertIn('Local Network', status['status'])
        self.assertNotIn('denied', status['status'])
        self.assertTrue(status['paused'])
        self.assertFalse(mac.product._paused)
        mac.adapter.capture = lambda sources: Capture()
        mac.resume()
        pump()
        self.assertIn(('send', RIG), mac.product.streams, mac.snapshot())
        self.assertNotIn('cannot reach', mac.snapshot()['status'])

    def test_a_sender_renewing_its_app_keeps_the_direction_in_either_id_order(self):
        for swap in (False, True):
            with self.subTest(swap=swap):
                mac, rig, pump = self.pair(rig_output='phones', swap=swap)
                self.allow_app(mac)
                pump()
                self.allow_app(rig)  # selecting Allow app audio asks to send from here
                pump()
                self.assertEqual({key[0] for key in rig.product.streams}, {'send'})
                self.assertEqual({key[0] for key in mac.product.streams}, {'receive'})
                self.assertTrue(self.allow_app(rig))  # the PC renews its app authorisation
                pump()
                self.assertEqual({key[0] for key in rig.product.streams}, {'send'}, rig.snapshot())
                self.assertEqual({key[0] for key in mac.product.streams}, {'receive'}, mac.snapshot())

    def test_a_stopped_senders_late_failure_does_not_end_the_stream_that_replaced_it(self):
        mac, rig, pump = self.pair(rig_output='phones')
        self.allow_app(mac)
        pump()
        live = mac.product.streams[('send', RIG)]
        mac._failure('link', RIG, object())  # the revoked channel of the stream it replaced
        time.sleep(.3)
        pump()
        self.assertIs(mac.product.streams.get(('send', RIG)), live)
        mac._failure('link', RIG, live.channel)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and mac.product.streams:
            time.sleep(.02)
        self.assertFalse(mac.product.streams, 'a failure of the installed sender still stops it')

    def test_a_held_sender_keeps_its_reason_and_waits_after_a_local_change(self):
        mac, rig, pump = self.pair()
        sent = []
        post = mac.links['link'].post
        mac.links['link'].post = lambda m: sent.append(m['type']) or post(m)
        self.allow_app(mac)
        pump()
        mac.configure(dict(mac.raw, playback_muted=True), [])
        mac.configure(dict(mac.raw, playback_muted=False), [])
        pump()
        time.sleep(1)
        pump()
        self.assertEqual(sent.count('audio_offer'), 1, sent)
        self.assertIn('no output is selected', mac.snapshot()['status'])
        self.assertTrue(mac.snapshot()['paused'])

    def test_a_receiver_unmuting_does_not_start_sending_in_its_sources_place(self):
        mac, rig, pump = self.pair(rig_output='phones')
        self.allow_app(rig)
        pump()
        self.allow_app(mac)  # the MacBook now sends; the PC listens
        pump()
        self.assertEqual({key[0] for key in mac.product.streams}, {'send'})
        rig.configure(dict(rig.raw, playback_muted=True), [])
        pump()
        rig.configure(dict(rig.raw, playback_muted=False), [])
        pump()
        time.sleep(.5)
        pump()
        self.assertFalse(rig.product.streams, 'the PC must not take the direction')
        self.assertIn('Resume audio on the sending computer', rig.snapshot()['status'])
        self.assertFalse(rig.snapshot()['paused'], 'no Resume here: it would send from the PC')
        mac.resume()  # the MacBook's Resume restarts what it sent
        pump()
        self.assertEqual({key[0] for key in mac.product.streams}, {'send'}, mac.snapshot())
        self.assertEqual({key[0] for key in rig.product.streams}, {'receive'}, rig.snapshot())

    def test_a_receiver_changing_its_route_waits_for_its_sources_resume(self):
        for change in (dict(output='phones2'), dict(sources=[])):
            with self.subTest(change=change):
                mac, rig, pump = self.pair(rig_output='phones', rig_adapter=TwoOutputs())
                self.allow_app(rig)
                pump()
                self.allow_app(mac)  # the MacBook sends; the PC listens
                pump()
                rig.configure(dict(rig.raw, **change), [])
                pump()
                self.assertFalse(rig.product.streams)
                self.assertFalse(rig.product._paused, 'a listener changing its route is not paused')
                if change.get('sources') == []:
                    self.assertNotIn('Resume audio on the sending computer', rig.snapshot()['status'],
                                     'the source is off here, so its Resume would be refused')
                    rig.configure(dict(rig.raw, sources=[MAC]), [])
                    pump()
                self.assertIn('Resume audio on the sending computer', rig.snapshot()['status'])
                mac.resume()
                pump()
                self.assertEqual({key[0] for key in mac.product.streams}, {'send'}, mac.snapshot())
                self.assertEqual({key[0] for key in rig.product.streams}, {'receive'}, rig.snapshot())

    def test_local_blockers_name_themselves_over_a_held_reason(self):
        mac, rig, pump = self.pair(rig_output='phones')
        self.allow_app(rig)
        pump()
        self.allow_app(mac)
        pump()
        rig.configure(dict(rig.raw, playback_muted=True), [])
        pump()
        self.assertIn('muted', rig.snapshot()['status'])
        self.assertNotIn('Receiving stopped', rig.snapshot()['status'])
        other, _rig2, pump2 = self.pair()  # a sender held after a refusal
        self.allow_app(other)
        pump2()
        other.configure(dict(other.raw, capture_consent=False), [])
        snapshot = other.snapshot()
        self.assertIn('choose where this computer’s sound plays', snapshot['status'])
        self.assertFalse(snapshot['paused'], 'Resume would not help')

    def test_a_muted_receiver_names_mute_as_the_reason(self):
        mac, rig, pump = self.pair(rig_output='phones')
        rig.configure(dict(rig.raw, playback_muted=True), [])
        self.allow_app(mac)
        pump()
        self.assertIn('muted here', rig.snapshot()['status'])
        self.assertIn('muted on the destination computer', mac.snapshot()['status'])


if __name__ == '__main__':
    unittest.main()
