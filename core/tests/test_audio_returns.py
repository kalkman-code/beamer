
import gc
import time
import unittest
import weakref
from unittest import mock

from core import audio_devices, audio_product, protocol
from core.audio_page_model import audio_switch_model, chooser_items
from core.audio_product import desktop_preferences
from core.audio_runtime import PlaybackHub
from core.audio_service import AudioService, LISTENER_HOLD
from core.tests import made_up_time
from core.tests.test_audio_control_visits import ControlVisitFixture
from core.tests.test_audio_service import Player, SyntheticCodec, SyntheticMixer
from core.tests.test_audio_switch_service import (PEER_A, PEER_B, _approve_pair, _link_services, _SwitchAdapter,
                                                  _wait_until)

CAPS = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
        protocol.AUDIO_SWITCH_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)


class FaultyPlayer(Player):
    def __init__(self, output, error=None):
        super().__init__()
        self.output_id = output
        self.error = error

    def write_frame(self, pcm, deadline):
        if self.error is not None:
            raise type(self.error)(*self.error.args)
        super().write_frame(pcm, deadline)


class FaultyOutputs(_SwitchAdapter):
    def __init__(self):
        super().__init__()
        self.faults = 0
        self.gone = False
        self.broken = False

    def snapshot(self):
        if self.broken:
            raise OSError('device list is busy')
        state = super().snapshot()
        if self.gone:
            state.update(outputs=(), capture_available=False, automatic_capture_available=False,
                         playback_available=False, permission='unavailable', default_output='')
        else:
            state['default_output'] = self.outputs[0]['id']
        return state

    def playback(self, output):
        if self.gone or output not in {row['id'] for row in self.outputs}:
            raise ValueError('unknown output')
        error = OSError('device lost') if self.faults else None
        self.faults = max(0, self.faults - 1)
        player = FaultyPlayer(output, error)
        self.players.append(player)
        return player


@made_up_time.each_test
class SwitchFixture(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def play(self, platform='linux', outputs=None, output='', live=True):
        self.speaker = FaultyOutputs()
        if outputs:
            self.speaker.outputs = outputs
        self.sender = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        self.listener = AudioService(platform=platform, adapter=self.speaker, feature_enabled=True)
        self.addCleanup(self.sender.close)
        self.addCleanup(self.listener.close)
        _link_services(self.sender, self.listener, caps=CAPS)
        _approve_pair(self.sender, self.listener, PEER_A, PEER_B)
        self.sender.configure(audio_product.set_local_route({}, PEER_B), [dict(id=PEER_B, name='Laptop')])
        self.prefs = audio_product.set_peer_route(dict(output=output), PEER_A, play_on=audio_product.ROUTE_LOCAL)
        self.listener.configure(self.prefs, [dict(id=PEER_A, name='Mac')])
        if live:
            self.assertTrue(_wait_until(self.heard), 'sound did not start')

    def heard(self):
        return bool(self.speaker.players and self.speaker.players[-1].frames
                    and not self.speaker.players[-1].closed)

    def returned(self, players, timeout=6):
        return _wait_until(lambda: len(self.speaker.players) > players and self.heard(), timeout)


class FixedRouteTests(SwitchFixture):
    def test_sound_returns_on_the_same_output_after_the_player_fails(self):
        for platform in ('linux', 'macos', 'windows'):
            with self.subTest(platform=platform):
                self.play(platform)
                self.speaker.players[-1].error = OSError('device lost')
                self.assertTrue(self.returned(1), self.listener.switch_status()['peer_links'])
                self.assertEqual({player.output_id for player in self.speaker.players}, {'headphones'})
                self.assertFalse(self.listener.product._paused)

    def test_sound_returns_after_several_failed_starts(self):
        self.play()
        self.speaker.faults = 2
        self.speaker.players[-1].error = OSError('device lost')
        self.assertTrue(self.returned(3, 10))
        self.assertEqual(len(self.speaker.players), 4)

    def test_a_senders_own_stall_does_not_silence_the_listener(self):
        self.play()
        self.sender.adapter.captures[-1].closed.set()
        self.assertTrue(_wait_until(lambda: len(self.sender.adapter.captures) > 1, 5))
        self.assertTrue(self.returned(1))

    def test_a_sender_that_gave_up_is_asked_again(self):
        self.play()
        with mock.patch.object(self.sender, '_recover_faults', create=True), \
                mock.patch('core.audio_service.OFFER_SECONDS', .5):
            self.sender.adapter.captures[-1].closed.set()
            self.assertTrue(_wait_until(lambda: self.sender.links['pair'].switch_holds.get('send')))
            self.assertTrue(self.returned(1))

    def test_turning_sound_off_wins_over_a_waiting_retry(self):
        self.play()
        self.speaker.players[-1].error = OSError('device lost')
        self.assertTrue(_wait_until(lambda: self.listener.links['pair'].switch_holds))
        self.listener.configure(audio_product.set_peer_route(self.prefs, PEER_A, muted=True),
                                [dict(id=PEER_A, name='Mac')])
        time.sleep(1.5)
        self.assertEqual(len(self.speaker.players), 1)

    def test_the_other_computer_turning_sound_off_wins_over_a_waiting_retry(self):
        self.play()
        self.speaker.players[-1].error = OSError('device lost')
        self.assertTrue(_wait_until(lambda: self.listener.links['pair'].switch_holds))
        self.sender.configure(audio_product.set_local_route({}, audio_product.ROUTE_LOCAL),
                              [dict(id=PEER_B, name='Laptop')])
        time.sleep(1.5)
        self.assertEqual(len(self.speaker.players), 1)

    def test_sound_returns_after_pipewire_restarts_with_new_numbers(self):
        def rows(serial):
            return [dict(id=f'pipewire:{serial + number}:{name}', name=name, available=True, virtual=False)
                    for number, name in enumerate(('speakers', 'headset'))]
        self.play(outputs=rows(40), output='pipewire:41:headset')
        self.assertEqual(self.speaker.players[-1].output_id, 'pipewire:41:headset')
        self.speaker.gone = True
        self.speaker.players[-1].error = RuntimeError('The selected PipeWire audio route was lost')
        self.assertTrue(_wait_until(lambda: not self.listener.product.streams))
        time.sleep(1)
        self.speaker.outputs = rows(70)
        self.speaker.gone = False
        self.assertTrue(self.returned(1, 10), self.listener.switch_status()['local_receive_blocker'])
        self.assertEqual(self.speaker.players[-1].output_id, 'pipewire:71:headset')
        self.assertFalse(self.listener.product._paused)

    def test_a_missing_saved_output_never_moves_sound_to_another_device_on_linux(self):
        rows = [dict(id='pipewire:40:speakers', name='speakers', available=True, virtual=False),
                dict(id='pipewire:41:headset', name='headset', available=True, virtual=False)]
        self.play(outputs=rows, output='pipewire:41:headset')
        self.speaker.outputs = rows[:1]
        self.speaker.players[-1].error = RuntimeError('The selected PipeWire audio route was lost')
        self.assertTrue(_wait_until(lambda: self.listener.switch_status()['local_receive_blocker'] == 'output_missing'))
        time.sleep(1.5)
        self.assertEqual({player.output_id for player in self.speaker.players}, {'pipewire:41:headset'})
        self.speaker.outputs = [rows[0], dict(rows[1], id='pipewire:58:headset')]
        self.assertTrue(_wait_until(lambda: self.speaker.players[-1].output_id == 'pipewire:58:headset'
                                    and self.heard(), 8))

    def test_one_failed_device_list_does_not_pause_sound_for_good(self):
        self.play()
        self.speaker.broken = True
        self.assertTrue(_wait_until(lambda: self.listener.product._paused))
        self.speaker.broken = False
        self.assertTrue(_wait_until(lambda: not self.listener.product._paused and self.heard(), 8))

    def test_a_failed_control_pass_does_not_pause_sound_for_good(self):
        self.play()
        original, failed = self.listener._drain_retired, []

        def once():
            if not failed:
                failed.append(True)
                raise RuntimeError('synthetic control loop error')
            return original()

        with mock.patch.object(self.listener, '_drain_retired', side_effect=once):
            self.assertTrue(_wait_until(lambda: self.listener.product._paused))
            self.assertTrue(_wait_until(lambda: not self.listener.product._paused and self.heard(), 8))

    def test_a_full_control_queue_does_not_pause_sound_for_good(self):
        self.play()
        with self.listener.lock:
            while self.listener._enqueue(('tick',)):
                pass
            self.assertTrue(self.listener.product._paused)
        self.assertTrue(_wait_until(lambda: not self.listener.product._paused and self.heard(), 8))


class WaitingTests(SwitchFixture):
    def stopped(self):
        self.play(live=False)
        service = self.listener
        service.stop.set()
        service.thread.join(3)
        service.stop.clear()
        service.product.streams.clear()
        service._recoveries.clear()
        return service, service.links['pair']

    def test_each_wait_is_longer_and_the_page_says_so_when_it_does_not_return(self):
        service, link = self.stopped()
        settings = dict(audio_follow=self.prefs, peers=[dict(id=PEER_A, name='Mac')])
        now, tries, words = 1000., [], []
        link.switch_holds['receive'] = 'worker_failed'
        while now < 1130:
            service._recover_faults(now)
            words.append(audio_switch_model(settings, service, 'linux').peer_rows[0].status)
            if 'receive' not in link.switch_holds:
                tries.append(now - 1000)
                words.append(audio_switch_model(settings, service, 'linux').peer_rows[0].status)
                link.switch_holds['receive'] = 'worker_failed'
            now += .25
        gaps = [round(after - before) for before, after in zip([0] + tries, tries)]
        self.assertEqual(tries[0], .5)
        self.assertEqual(gaps[1:], sorted(gaps[1:]))
        self.assertLessEqual(max(gaps), 31)
        self.assertLessEqual(len(tries), 10)
        broken = 'Sound stopped because the audio connection was interrupted. Select Try again.'
        self.assertNotEqual(words[0], broken)
        self.assertEqual(set(words[-60:]), {broken})

    def test_settled_sound_starts_the_waits_afresh(self):
        service, link = self.stopped()
        for now in (1000., 1000.5):
            link.switch_holds['receive'] = 'worker_failed'
            service._recover_faults(now)
        self.assertNotIn('receive', link.switch_holds)
        service.product.streams['receive', PEER_A] = mock.Mock()
        service._recover_faults(1001.)
        self.assertTrue(service._recoveries)
        service._recover_faults(1012.)
        self.assertFalse(service._recoveries)

    def test_only_faults_end_a_pause(self):
        service, _link = self.stopped()
        for reason in ('route_changed', 'permission_lost', 'permission_denied'):
            for order in ((reason,), ('device_lost', reason), (reason, 'device_lost')):
                with self.subTest(order=order):
                    service.resume()
                    for item in order:
                        service._pause(item)
                    for now in range(0, 120):
                        service._recover_faults(1000. + now)
                    self.assertTrue(service.product._paused)
        service.resume()
        service._pause('device_lost')
        service._recover_faults(2000.)
        service._recover_faults(2000.5)
        self.assertFalse(service.product._paused)

    def recovered(self, service):
        service._recover_faults(1000.)
        service._recover_faults(1000.5)
        self.assertFalse(service.product._paused)

    def test_a_computer_that_stopped_listening_is_not_sent_sound_again_after_an_unrelated_fault(self):
        service, link = self.stopped()
        for reason in ('snapshot_invalid', 'device_lost', 'control_event_failed'):
            with self.subTest(reason=reason):
                service.resume()
                service._hold_peer(PEER_A, LISTENER_HOLD)
                service._pause(reason)
                self.recovered(service)
                self.assertEqual((link.held, service._error), (LISTENER_HOLD, LISTENER_HOLD))

    def test_a_fault_that_stops_everything_still_leaves_an_earlier_hold(self):
        service, link = self.stopped()
        service.resume()
        service._hold_peer(PEER_A, LISTENER_HOLD)
        service._stream_failed(None, None, None)
        self.recovered(service)
        self.assertTrue(link.held)

    def test_a_hold_made_by_the_fault_itself_ends_with_it(self):
        service, link = self.stopped()
        service.resume()
        service._stream_failed(None, None, None)
        self.assertTrue(link.held)
        self.recovered(service)
        self.assertEqual((link.held, service._error), ('', ''))
        service._hold_or_pause(link, 'receive', 'ended', pause_reason='renewal_failed')
        service._recoveries.clear()
        self.recovered(service)
        self.assertEqual((link.held, service._error), ('', ''))

    def test_refused_permission_is_never_tried_again_by_itself(self):
        service, link = self.stopped()
        link.switch_holds['receive'] = 'playback_permission_denied'
        for now in range(0, 120):
            service._recover_faults(1000. + now)
        self.assertEqual(link.switch_holds, {'receive': 'playback_permission_denied'})

    def test_lost_access_waits_for_access(self):
        service, _link = self.stopped()
        service._pause('capture_unavailable')
        service._state = dict(service._state, permission='unavailable')
        for now in range(0, 60):
            service._recover_faults(1000. + now)
        self.assertTrue(service.product._paused)
        service._state = dict(service._state, permission='ready')
        service._recover_faults(1061.)
        self.assertFalse(service.product._paused)


class FollowTests(ControlVisitFixture):
    def test_sound_that_follows_returns_after_the_player_fails(self):
        opened = []

        def playback(output):
            opened.append(FaultyPlayer(output))
            return opened[-1]

        self.a.adapter.playback = playback
        notices = []
        self.a.notice = notices.append
        peers = [dict(id=self.b_id, name='Desk', platform='windows')]
        self.a.configure(desktop_preferences(None), peers)
        self.b.configure(desktop_preferences(None))
        self.confirm(1)
        self.until(lambda: self.a.automatic_status()['rows']['sound']['state'] == 'live' and opened[-1].frames)
        opened[-1].error = OSError('device lost')
        self.until(lambda: len(opened) == 2 and opened[-1].frames
                   and self.a.automatic_status()['rows']['sound']['state'] == 'live')
        self.assertEqual({player.output_id for player in opened}, {opened[0].output_id})
        self.assertEqual(notices, [])
        self.home()
        self.until(lambda: opened[-1].closed)
        time.sleep(.8)
        self.assertEqual(len(opened), 2)


@made_up_time.each_test
class LoopTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def test_silence_from_the_sender_is_reported_once_a_second_not_every_tick(self):
        channel = mock.Mock(epoch=1)
        channel.receive.side_effect = BlockingIOError
        failures, ticks, now = [], [0], [100.]
        hub = PlaybackHub(mock.Mock(spec=['write_frame', 'close']), failures.append, start=False)
        self.addCleanup(hub.close)

        def wait(_seconds):
            now[0] += .002
            ticks[0] += 1
            return ticks[0] > 1500

        with mock.patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                mock.patch('core.audio_runtime.sys.platform', 'linux'), \
                mock.patch('core.audio_runtime.WindowsAudioTask'), \
                mock.patch.object(hub.stop, 'wait', side_effect=wait), \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            hub.add('peer', channel, mock.Mock()).startup_deadline = 100.
            hub._run()
        self.assertEqual(failures, ['peer'] * 3)


class MemoryTests(SwitchFixture):
    def test_each_finished_sound_session_leaves_memory_at_once(self):
        self.play()
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        hubs, senders = [], []
        for number in range(3):
            hubs.append(weakref.ref(self.listener.backend.switch_hub))
            senders.append(weakref.ref(self.sender.product.streams['send', PEER_B].worker))
            self.speaker.players[-1].error = OSError('device lost')
            self.assertTrue(self.returned(number + 1, 10))
        self.assertTrue(_wait_until(lambda: not any(ref() for ref in hubs + senders), 3),
                        [ref() for ref in hubs + senders])

    def test_a_failed_sender_leaves_memory_at_once(self):
        self.play()
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        sender = weakref.ref(self.sender.product.streams['send', PEER_B].worker)
        self.sender.adapter.captures[-1].closed.set()
        self.assertTrue(_wait_until(lambda: sender() is None, 5))

    def test_a_session_that_never_started_leaves_memory_at_once(self):
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        hub = PlaybackHub(Player(), lambda _peer: None, start=False)
        hub.close()
        finished = weakref.ref(hub)
        del hub
        self.assertIsNone(finished())


@made_up_time.each_test
class SavedOutputTests(unittest.TestCase):
    def test_a_saved_output_is_found_by_name_only_when_one_device_matches(self):
        def row(ident, **changes):
            return dict(dict(id=ident, name='x', available=True), **changes)
        saved = 'pipewire:41:alsa_output.usb'
        self.assertEqual(audio_devices.current_device(saved, [row(saved), row('pipewire:90:alsa_output.usb')]), saved)
        self.assertEqual(audio_devices.current_device(saved, [row('pipewire:41:other'), row('pipewire:90:alsa_output.usb')]),
                         'pipewire:90:alsa_output.usb')
        self.assertEqual(audio_devices.current_device(saved, [row('pipewire:41:other')]), '')
        self.assertEqual(audio_devices.current_device(saved, [row('pipewire:90:alsa_output.usb', available=False)]), '')
        self.assertEqual(audio_devices.current_device(saved, [row('pipewire:90:alsa_output.usb'),
                                                row('pipewire:91:alsa_output.usb')]), '')
        self.assertEqual(audio_devices.current_device('usb', [row('usb2')]), '')
        self.assertEqual(audio_devices.current_device('', [row('usb')]), '')
        self.assertEqual(audio_devices.current_device(saved, None), '')

    def test_the_page_keeps_showing_the_saved_output_after_a_restart(self):
        raw = desktop_preferences(dict(output='pipewire:41:headset'))
        state = dict(outputs=[dict(id='pipewire:71:headset', name='Headset', available=True)])
        self.assertEqual(chooser_items(state, raw, 'linux')['output'][1:], [('pipewire:41:headset', 'Headset')])


class RefusedCapture(_SwitchAdapter):
    refused = 0

    def capture(self, _pids):
        self.refused += 1
        raise PermissionError('recording refused')

    def capture_automatic(self, endpoint, **_kwargs):
        return self.capture(endpoint)


class DeadPlayers(FaultyOutputs):
    def playback(self, output):
        player = FaultyPlayer(output, OSError('device lost'))
        self.players.append(player)
        return player


class RefusedSenderTests(SwitchFixture):
    def test_a_sender_refused_permission_is_not_asked_again_and_again(self):
        self.enterContext(mock.patch('core.audio_service.OFFER_SECONDS', .5))
        self.speaker = FaultyOutputs()
        capture = RefusedCapture()
        sender = AudioService(platform='macos', adapter=capture, feature_enabled=True)
        listener = AudioService(platform='linux', adapter=self.speaker, feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        _link_services(sender, listener, caps=CAPS)
        _approve_pair(sender, listener, PEER_A, PEER_B)
        sender.configure(audio_product.set_local_route({}, PEER_B), [dict(id=PEER_B, name='Laptop')])
        listener.configure(audio_product.set_peer_route(dict(output=''), PEER_A, play_on=audio_product.ROUTE_LOCAL),
                           [dict(id=PEER_A, name='Mac')])
        self.assertTrue(_wait_until(lambda: capture.refused))
        time.sleep(5)
        self.assertEqual(capture.refused, 1)
        sender.resume()
        self.assertTrue(_wait_until(lambda: capture.refused == 2))


    def test_asking_again_works_once_a_refused_sender_has_played(self):
        self.play()
        link = self.listener.links['pair']
        link.sender_refused = True
        self.assertTrue(_wait_until(lambda: not link.sender_refused))

    def test_a_refused_player_there_does_not_stop_this_computer_asking_for_sound(self):
        self.play()
        link = self.sender.links['pair']
        ident = next(iter(link.streams))
        self.sender._control('pair', dict(type='audio_device_change', stream=ident, sequence=99,
                                          reason='permission_denied'))
        self.assertFalse(link.sender_refused)


class RenumberedOutputTests(unittest.TestCase):
    def test_a_volume_limit_follows_a_device_that_comes_back_with_a_new_number(self):
        prefs = audio_product.desktop_preferences(dict(
            output='', output_levels={'pipewire:41:headset': dict(volume=20, limit=30)}))
        for endpoint in ('pipewire:41:headset', 'pipewire:71:headset'):
            self.assertEqual(audio_product.output_mix(prefs, endpoint=endpoint).limit, 30, endpoint)
        self.assertEqual(audio_product.output_mix(prefs, endpoint='pipewire:71:speakers').limit, 100)


class BothWaysTests(SwitchFixture):
    def test_two_failing_outputs_still_wait_longer_each_time(self):
        adapters = DeadPlayers(), DeadPlayers()
        first = AudioService(platform='linux', adapter=adapters[0], feature_enabled=True)
        second = AudioService(platform='linux', adapter=adapters[1], feature_enabled=True)
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        _link_services(first, second, caps=CAPS)
        _approve_pair(first, second, PEER_A, PEER_B)
        for service, other in ((first, PEER_B), (second, PEER_A)):
            prefs = audio_product.set_local_route(dict(output=''), other)
            prefs = audio_product.set_peer_route(prefs, other, play_on=audio_product.ROUTE_LOCAL)
            service.configure(prefs, [dict(id=other, name='Other')])
        self.assertTrue(_wait_until(lambda: all(adapter.players for adapter in adapters)),
                        [len(adapter.players) for adapter in adapters])
        time.sleep(12)
        self.assertLessEqual(max(len(adapter.players) for adapter in adapters), 8,
                             [len(adapter.players) for adapter in adapters])


if __name__ == '__main__':
    unittest.main()
