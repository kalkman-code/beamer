"""Automatic routes use real paired sessions and synthetic capture and playback."""

from collections import deque
import threading
import time
import unittest
from unittest import mock

from core import protocol
from core.audio_apps import ALL_APPS
from core.audio_macos import MacAudioAdapter
from core.audio_page_model import activate_audio_approval, audio_page_model
from core.audio_product import CAPABILITY, desktop_preferences
from core.audio_service import AudioService
from core.audio_windows import WindowsAudioAdapter
from core.audio_wire import STREAM_KIND_MIC, make_stream_id
from core.tests.test_audio_security import A, B, pair
from core.tests.test_audio_service import Adapter, Capture, Player, SyntheticCodec, SyntheticMixer


class AutomaticAdapter(Adapter):
    def __init__(self):
        super().__init__()
        self.sound_sources = []
        self.mics = []
        self.virtual_players = []
        self.default_mic = 'microphone'
        self.default_output = 'phones'
        self.virtual_mic_output = 'virtual'

    def snapshot(self):
        return dict(super().snapshot(), default_output=self.default_output, default_mic=self.default_mic,
                    virtual_mic_output=self.virtual_mic_output, sound_capture_endpoint='system-audio',
                    mic_capture_available=True, mic_playback_available=True, mic_permission='ready')

    def capture(self, sources):
        self.sound_sources.append(tuple(sources))
        return super().capture(sources)

    def capture_mic(self):
        worker = Capture()
        self.mics.append(worker)
        return worker

    def playback_mic(self, output):
        if output != 'virtual':
            raise ValueError('unknown virtual endpoint')
        player = Player()
        self.virtual_players.append(player)
        return player


class ControlVisitFixture(unittest.TestCase):
    auto_approve = True
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='test-codec'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))
        self.a = AudioService(platform='windows', adapter=AutomaticAdapter(), feature_enabled=True)
        self.b = AudioService(platform='windows', adapter=AutomaticAdapter(), feature_enabled=True)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.sa, self.sb = pair()
        self.sa.bind_media_peer(A, B)
        self.sb.bind_media_peer(B, A)
        self.to_a, self.to_b = deque(), deque()
        self.a_id, self.b_id = protocol.id_text(A), protocol.id_text(B)
        self.caps = (CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        self.assertTrue(self.a.attach('a', self.sa, self.b_id, '127.0.0.1', self.caps,
                                      self._post(self.sa, self.to_b)))
        self.assertTrue(self.b.attach('b', self.sb, self.a_id, '127.0.0.1', self.caps,
                                      self._post(self.sb, self.to_a)))
        if self.auto_approve:
            self.approve()

    def approve(self):
        self.assertTrue(self.a.approvals.request(self.b_id))
        self.finish_approval()

    def finish_approval(self):
        self.until(lambda: self.b.approvals.snapshot(self.a_id).state == 'incoming')
        request = self.b.approvals.snapshot(self.a_id).request
        self.assertTrue(self.b.respond_to_audio_approval(self.a_id, request, allow=True))
        self.until(lambda: self.a.approvals.active_grant('a') and self.b.approvals.active_grant('b'))

    @staticmethod
    def _post(session, box):
        def post(message):
            box.append(session.seal(message)[4:])
            return True
        return post

    def until(self, condition, *, skip=None):
        deadline = time.monotonic() + 3.
        while time.monotonic() < deadline:
            for key, service, session, box in (
                    ('a', self.a, self.sa, self.to_a), ('b', self.b, self.sb, self.to_b)):
                while box:
                    message = session.open(box.popleft())
                    if skip is None or not skip(key, message):
                        service.handle(key, message)
            if condition():
                return
            time.sleep(.01)
        self.fail('Audio service did not reach the expected state')

    def confirm(self, route, *, reverse=False):
        self.assertTrue(self.a.confirm_control('a', self.sa, route,
                                              role='controlled' if reverse else 'controller'))
        self.assertTrue(self.b.confirm_control('b', self.sb, route,
                                              role='controller' if reverse else 'controlled'))

    def home(self):
        self.assertTrue(self.a.end_control('a', self.sa))
        self.assertTrue(self.b.end_control('b', self.sb))


class FirstAudioVisitTests(ControlVisitFixture):
    auto_approve = False

    def test_first_controller_prompt_requires_one_explicit_request(self):
        self.a.configure(desktop_preferences(None))
        self.b.configure(desktop_preferences(None))
        notices = []
        self.a.approval_changed = notices.append

        self.assertIsNone(self.a.hear_prompt())
        self.confirm(1)
        offer = self.a.hear_prompt()
        self.assertEqual(offer[0], self.b_id)
        self.assertIsNone(self.b.hear_prompt())
        self.assertEqual(notices, [self.b_id])
        self.assertEqual(self.b.approvals.snapshot(self.a_id).state, 'off')
        self.home()
        self.confirm(3)
        self.assertEqual(self.a.hear_prompt(), offer)
        self.assertEqual(notices, [self.b_id])
        self.assertTrue(self.a.respond_to_hear_prompt(offer, allow=True))
        self.assertFalse(self.a.respond_to_hear_prompt(offer, allow=True))
        self.finish_approval()

        self.until(lambda: self.a.automatic_status()['rows']['sound']['state'] == 'live')
        sound = self.a.product.streams['receive', self.b_id]
        self.assertFalse(self.a.adapter.mics)
        self.assertEqual(self.a.automatic_status()['rows']['mic']['reason'], 'muted')
        self.a.configure(desktop_preferences({'mic_enabled': True}))
        self.until(lambda: self.a.automatic_status()['rows']['mic']['state'] == 'live')
        self.assertIs(self.a.product.streams['receive', self.b_id], sound)
        self.a.configure(desktop_preferences({'mic_enabled': False}))
        self.until(lambda: ('mic_send', self.b_id) not in self.a.product.streams
                   and self.a.adapter.mics[0].closed)
        self.home()
        self.confirm(5)
        self.assertIsNone(self.a.hear_prompt())
        self.until(lambda: self.a.automatic_status()['rows']['sound']['state'] == 'live')

    def test_legacy_mic_refusal_names_missing_source_before_missing_output(self):
        self.a.configure(desktop_preferences({'hear_controlled': True}))
        ident = make_stream_id(STREAM_KIND_MIC)
        with self.assertLogs('core.audio_service', 'WARNING') as log:
            message = self.sb.audio_offer(ident, 5000)
            self.a.handle('a', self.sa.open(self.sb.seal(message)[4:]))
            self.until(lambda: bool(self.a.automatic_status().get('legacy_refusal')))
        self.assertIn('source_denied', log.output[0])
        self.assertEqual(self.a.automatic_status()['legacy_refusal'], ('mic', 'source_denied', 'local'))
        _, peer, _, mic, _, _ = audio_page_model(
            {'peers': [{'id': self.b_id, 'name': 'Desk'}]}, self.a)
        self.assertEqual(peer, self.b_id)
        self.assertIn('has not allowed this audio source', mic.message)
        self.assertEqual(mic.label, 'Check for updates')

    def test_notification_opens_pending_request_and_one_approval_works_in_both_visits(self):
        self.a.configure(desktop_preferences({'mic_enabled': True}))
        self.b.configure(desktop_preferences({'mic_enabled': True}))
        self.confirm(1)
        self.assertTrue(self.a.respond_to_hear_prompt(self.a.hear_prompt(), allow=True))
        self.until(lambda: self.b.approvals.snapshot(self.a_id).state == 'incoming')
        request = self.b.approvals.snapshot(self.a_id).request
        open_audio = mock.Mock()
        self.assertFalse(activate_audio_approval(self.b, self.a_id, 'old-request', open_audio, allow=True))
        open_audio.assert_not_called()
        self.assertTrue(activate_audio_approval(self.b, self.a_id, request, open_audio))
        self.assertEqual(self.b.approvals.snapshot(self.a_id).state, 'incoming')
        self.assertTrue(activate_audio_approval(self.b, self.a_id, request, open_audio, allow=True))
        self.assertFalse(activate_audio_approval(self.b, self.a_id, request, open_audio, allow=True))
        self.assertEqual(open_audio.call_count, 2)
        self.until(lambda: all(row['state'] == 'live' for row in self.a.automatic_status()['rows'].values())
                   and len(self.a.automatic_status()['rows']) == 2)
        self.home()
        self.confirm(3, reverse=True)
        self.until(lambda: all(row['state'] == 'live' for row in self.b.automatic_status()['rows'].values())
                   and len(self.b.automatic_status()['rows']) == 2)
        self.assertEqual(self.a.approvals.snapshot(self.b_id).grant, request)
        self.assertEqual(self.b.approvals.snapshot(self.a_id).grant, request)

    def test_not_now_does_not_request_audio_or_repeat_on_another_crossing(self):
        self.a.configure(desktop_preferences(None))
        self.confirm(1)
        offer = self.a.hear_prompt()
        self.assertTrue(self.a.respond_to_hear_prompt(offer, allow=False))
        self.assertEqual(self.a.approvals.snapshot(self.b_id).state, 'dismissed')
        self.assertEqual(self.b.approvals.snapshot(self.a_id).state, 'off')
        self.home()
        self.confirm(3)
        self.assertIsNone(self.a.hear_prompt())
        self.assertTrue(self.a.ensure_hear_approval(self.b_id))
        self.finish_approval()

    def test_speaker_mute_is_scoped_to_the_controller_visit(self):
        guard = mock.Mock()
        self.a.adapter.control_speaker_mute = mock.Mock(return_value=guard)
        self.a.configure(desktop_preferences({'mute_local_speaker': True}))
        self.confirm(1)
        self.until(lambda: guard.acquire.call_count == 1)
        self.home()
        self.until(lambda: guard.restore.call_count == 1)
        self.confirm(3, reverse=True)
        self.assertEqual(guard.acquire.call_count, 1)

    def test_turning_sound_off_withdraws_first_crossing_offer(self):
        self.a.configure(desktop_preferences(None))
        self.confirm(1)
        offer = self.a.hear_prompt()
        self.a.configure(desktop_preferences({'hear_controlled': False}))
        self.assertIsNone(self.a.hear_prompt())
        self.assertFalse(self.a.respond_to_hear_prompt(offer, allow=True))
        self.a.configure(desktop_preferences({'hear_controlled': True}))
        self.assertIsNotNone(self.a.hear_prompt())
        self.assertFalse(self.a.respond_to_hear_prompt(offer, allow=True))


class AudioControlVisitTests(ControlVisitFixture):
    def test_windows_controls_mac_after_local_system_audio_setup(self):
        mac = MacAudioAdapter(helper='/synthetic/mac-audio', supported=True)
        speakers = dict(id='mac-speakers', name='Mac speakers', available=True, default=True, input_streams=0)
        mac.enumerate_outputs = mock.Mock(return_value=[speakers])
        mac.system_audio_permission = mock.Mock(return_value='not_determined')

        def native_mac(args, **_options):
            if args == ['system-audio-permission']:
                mac.system_audio_permission.return_value = 'ready'
                return mock.Mock()
            self.assertEqual(args[-2:], ['--capture-clock', 'mac-speakers'])
            self.assertEqual(args[0], 'tap-all-live')
            return Capture()

        mac._worker = mock.Mock(side_effect=native_mac)
        self.b.adapter.snapshot_automatic = mac.snapshot_automatic
        self.b.adapter.system_audio_permission = mac.system_audio_permission
        self.b.adapter.request_automatic_permission = mac.request_automatic_permission
        self.b.adapter.capture_automatic = mac.capture_automatic
        self.b.product.platform = 'macos'

        win = WindowsAudioAdapter(helper='/synthetic/windows-audio.exe')
        headphones = dict(id='win-headphones', name='Headphones', available=True, default=True)
        win._available = mock.Mock(return_value=True)
        win._output_monitor = mock.Mock(failed=False, **{'device_snapshot.return_value': ([headphones], [])})
        win.enumerate_outputs = mock.Mock(return_value=[headphones])
        win.snapshot = mock.Mock(return_value=dict(self.a.adapter.snapshot(), outputs=[headphones]))
        self.a.adapter.snapshot_automatic = win.snapshot_automatic
        self.a.adapter.playback = win.playback
        windows_player = self.enterContext(mock.patch('core.audio_windows.WindowsPlaybackWorker', side_effect=lambda *_: Player()))

        setup = self.b.sound_capture_setup
        self.until(lambda: (fix := setup()) and fix['label'] == 'Allow system audio')
        self.assertFalse(self.b.request_sound_capture_setup())
        mac._worker.assert_not_called()
        self.assertTrue(self.b.request_sound_capture_setup(confirmed=True))
        mac._worker.assert_called_once_with(['system-audio-permission'], startup_timeout=60.0)

        self.confirm(1)
        self.until(lambda: self.a.automatic_status()['rows'].get('sound', {}).get('state') == 'live')
        windows_player.assert_called_once_with('/synthetic/windows-audio.exe', 'win-headphones')
        self.assertIn(('send', self.a_id), self.b.product.streams)
        self.assertIn(('receive', self.b_id), self.a.product.streams)
        self.assertFalse(self.a.adapter.mics)
        self.assertFalse(self.b.adapter.virtual_players)

    def test_rows_report_local_and_remote_blocker_independently_of_live_sound(self):
        self.b.adapter.virtual_mic_output = ''
        self.confirm(1)
        self.until(lambda: self.a.automatic_status()['rows']['sound']['state'] == 'live'
                   and self.b.automatic_status()['rows']['sound']['state'] == 'live'
                   and self.a.automatic_status()['rows']['mic']['reason'] == 'virtual_mic_missing')
        expected = dict(state='blocked', reason='virtual_mic_missing')
        self.assertEqual(self.a.automatic_status()['rows']['mic'], dict(expected, owner='remote'))
        self.assertEqual(self.b.automatic_status()['rows']['mic'], dict(expected, owner='local'))
        self.assertIsNone(self.a.local_automatic_fix('mic'))
        self.assertIsNone(self.b.local_automatic_fix('sound'))
        fix = self.b.local_automatic_fix('mic')
        self.assertEqual((fix['action'], fix['url']), ('open_url', 'https://vb-audio.com/Cable/'))
        self.assertFalse(self.a.adapter.mics)
        self.assertTrue(self.a.show_remote_audio_fix('mic'))
        highlight = []
        self.until(lambda: (task := self.b.take_audio_fix_highlight()) and highlight.append(task) is None)
        self.assertEqual(highlight, [(self.a_id, 'mic', 'virtual_mic_missing')])
        self.assertIsNone(self.b.take_audio_fix_highlight())

        live_sound = self.a.product.streams['receive', self.b_id]
        self.b.adapter.virtual_mic_output = 'virtual'
        self.assertTrue(self.b.retry_automatic('mic'))
        self.until(lambda: self.a.automatic_status()['rows']['mic']['state'] == 'live'
                   and self.b.automatic_status()['rows']['mic']['state'] == 'live')
        self.assertIs(self.a.product.streams['receive', self.b_id], live_sound)
        self.assertFalse(self.a.show_remote_audio_fix('mic'))

    def test_mac_automatic_permission_requires_current_local_task_and_confirmation(self):
        self.a.product.platform = 'macos'
        snapshot = self.a.adapter.snapshot
        self.a.adapter.snapshot = lambda: dict(snapshot(), mic_permission='not_determined')
        self.a.adapter.request_automatic_permission = mock.Mock(return_value=True)
        self.b.adapter.request_automatic_permission = mock.Mock(return_value=True)
        self.confirm(1)
        reason = 'mic_permission_required'
        self.until(lambda: self.b.automatic_status()['rows']['mic']['reason'] == reason
                   and self.a.automatic_status()['rows']['sound']['state'] == 'live')
        sound = self.a.product.streams['receive', self.b_id]
        self.assertEqual(self.a.local_automatic_fix('mic')['action'], 'request_permission')
        self.assertFalse(self.b.request_automatic_permission('mic', self.a_id, reason, confirmed=True))
        self.assertFalse(self.a.request_automatic_permission('mic', self.a_id, reason, confirmed=True))
        self.assertFalse(self.a.request_automatic_permission('mic', self.b_id, reason))
        self.a.adapter.request_automatic_permission.assert_not_called()
        self.b.adapter.request_automatic_permission.assert_not_called()
        self.assertTrue(self.a.request_automatic_permission('mic', self.b_id, reason, confirmed=True))
        self.a.adapter.request_automatic_permission.assert_called_once_with('mic_send', 'microphone')
        self.assertIs(self.a.product.streams['receive', self.b_id], sound)
        self.home()
        self.assertFalse(self.a.request_automatic_permission('mic', self.b_id, reason, confirmed=True))

    def test_mic_stays_starting_until_virtual_endpoint_accepts_frames(self):
        class WaitingPlayer(Player):
            def __init__(self):
                super().__init__()
                self.accept = False

            def write_frame(self, pcm, deadline):
                if not self.accept:
                    return False
                return super().write_frame(pcm, deadline)

        player = WaitingPlayer()
        self.b.adapter.playback_mic = lambda output: player
        self.confirm(1)
        self.until(lambda: self.a.automatic_status()['rows']['sound']['state'] == 'live'
                   and ('mic_send', self.b_id) in self.a.product.streams
                   and ('mic_receive', self.a_id) in self.b.product.streams)
        for service in (self.a, self.b):
            self.assertEqual(service.automatic_status()['rows']['mic']['state'], 'starting')
        player.accept = True
        self.until(lambda: self.a.automatic_status()['rows']['mic']['state'] == 'live'
                   and self.b.automatic_status()['rows']['mic']['state'] == 'live')
        self.assertTrue(player.frames)

    def test_open_failure_reports_denial_and_retries_only_mic(self):
        capture = self.a.adapter.capture_mic
        self.a.adapter.capture_mic = mock.Mock(side_effect=PermissionError('native details stay here'))
        self.confirm(1)
        self.until(lambda: self.b.automatic_status()['rows']['mic']['reason'] == 'mic_permission_denied'
                   and self.a.automatic_status()['rows']['sound']['state'] == 'live')
        self.assertIsNone(self.b.local_automatic_fix('mic'))
        fix = self.a.local_automatic_fix('mic')
        self.assertEqual((fix['action'], fix['url']), ('open_url', 'ms-settings:privacy-microphone'))
        self.a.adapter.capture_mic = capture
        self.assertTrue(self.a.retry_automatic('mic'))
        self.until(lambda: self.b.automatic_status()['rows']['mic']['state'] == 'live')

    def test_readiness_and_highlight_reject_wrong_route_and_unrecognised_payloads(self):
        self.b.adapter.virtual_mic_output = ''
        self.confirm(1)
        self.until(lambda: self.a.automatic_status()['rows']['mic']['reason'] == 'virtual_mic_missing')
        highlight = dict(type='audio_follows_highlight', version=1, control_route=1,
                         sequence=100, row='mic', reason='virtual_mic_missing')
        self.assertFalse(self.b.handle('missing', highlight))
        self.assertFalse(self.b.handle('b', dict(highlight, reason='private-device-id')))
        self.assertFalse(self.b.handle('b', dict(highlight, payload='launch OS prompt')))
        self.assertFalse(self.b.handle('b', dict(highlight, control_route=2)))
        self.assertTrue(self.b.handle('b', highlight))
        self.assertFalse(self.b.handle('b', highlight))
        self.home()
        self.assertIsNone(self.b.take_audio_fix_highlight())
        self.confirm(3, reverse=True)
        self.assertFalse(self.b.handle('b', dict(highlight, sequence=101)))

    def test_role_reversal_retires_mic_media_and_uses_derived_endpoints(self):
        self.assertFalse(self.a.product.streams)
        self.assertFalse(self.b.product.streams)
        self.a.configure({'enabled': True, 'output': 'manual-output', 'mic_output': 'manual-mic'})
        self.confirm(1)
        self.until(lambda: self.b.adapter.virtual_players and self.b.adapter.virtual_players[0].frames
                   and self.a.adapter.players and self.a.adapter.players[0].frames)
        old_player = self.b.adapter.virtual_players[0]
        old_hub = self.b.backend.automatic_mic_hub
        old_mic = self.a.product.streams['mic_send', self.b_id].channel
        self.home()
        self.assertTrue(old_hub.stop.is_set())
        frames = len(old_player.frames)
        with self.assertRaises(ValueError):
            old_mic.live()
        self.confirm(3, reverse=True)
        self.until(lambda: self.a.adapter.virtual_players and self.a.adapter.virtual_players[0].frames
                   and self.b.adapter.players and self.b.adapter.players[0].frames and old_player.closed)
        self.assertFalse(old_hub.mixer.sources)
        self.assertEqual(len(old_player.frames), frames)
        self.assertEqual(self.a.adapter.sound_sources, [(ALL_APPS,)])
        self.assertEqual(self.b.adapter.sound_sources, [(ALL_APPS,)])
        self.assertEqual(self.a.raw['output'], 'manual-output')
        self.assertEqual(self.a.raw['mic_output'], 'manual-mic')

    def test_late_offer_ack_and_stop_do_not_affect_new_crossing(self):
        old = {}
        def intercept(key, message):
            if key == 'b' and message['type'] == 'audio_offer':
                old['offer'] = message
            if key == 'a' and message['type'] == 'audio_accept':
                old['ack'] = message
                return True
            return False

        self.confirm(1)
        self.until(lambda: 'ack' in old, skip=intercept)
        self.assertNotIn(('mic_send', self.b_id), self.a.product.streams)
        self.home()
        self.confirm(3)
        self.assertFalse(self.b.handle('b', old['offer']))
        self.assertFalse(self.a.handle('a', old['ack']))
        self.until(lambda: ('mic_send', self.b_id) in self.a.product.streams
                   and ('mic_receive', self.a_id) in self.b.product.streams)
        mic = self.a.product.streams['mic_send', self.b_id]
        self.assertFalse(self.a.end_control('a', self.sa, before=2))
        self.assertFalse(self.a.confirm_control('a', self.sa, 1, role='controller'))
        old_stop = dict(type='audio_stop', version=1, stream=old['offer']['stream'], sequence=8)
        self.assertTrue(self.a.handle('a', old_stop))
        self.until(lambda: self.a.events.empty())
        self.assertIs(self.a.product.streams['mic_send', self.b_id], mic)
        self.assertEqual(len(self.a.adapter.mics), 1)

    def test_default_mic_loss_and_replacement_leave_sound_live(self):
        self.a.configure({'mic_output': 'saved-manual-mic'})
        self.confirm(1)
        send_key = ('mic_send', self.b_id)
        sound_key = ('receive', self.b_id)
        self.until(lambda: send_key in self.a.product.streams and sound_key in self.a.product.streams)
        sound = self.a.product.streams[sound_key]
        old_mic = self.a.product.streams[send_key].channel
        self.a.adapter.default_mic = ''
        self.a._outputs_changed()
        self.until(lambda: send_key not in self.a.product.streams
                   and ('mic_receive', self.a_id) not in self.b.product.streams)
        with self.assertRaises(ValueError):
            old_mic.live()
        self.assertIs(self.a.product.streams[sound_key], sound)
        self.a.adapter.default_mic = 'replacement-microphone'
        self.a._outputs_changed()
        self.until(lambda: send_key in self.a.product.streams)
        self.assertIs(self.a.product.streams[sound_key], sound)
        self.assertIsNot(self.a.product.streams[send_key].channel, old_mic)
        self.assertEqual(self.a.raw['mic_output'], 'saved-manual-mic')

    def test_default_mic_changed_while_native_open_was_blocked(self):
        opening, release = threading.Event(), threading.Event()
        stale = Capture()
        endpoints = []

        def capture(endpoint):
            endpoints.append(endpoint)
            if endpoint == 'microphone':
                opening.set()
                release.wait(3)
                return stale
            return self.a.adapter.capture_mic()

        self.a.adapter.capture_automatic_mic = capture
        self.addCleanup(release.set)
        self.confirm(1)
        self.until(opening.is_set)
        self.a.adapter.default_mic = 'replacement-microphone'
        self.a._outputs_changed()
        release.set()
        self.until(lambda: stale.closed and ('mic_send', self.b_id) in self.a.product.streams)
        self.assertEqual(stale.reads, 0)
        self.assertEqual(endpoints, ['microphone', 'replacement-microphone'])

    def test_default_output_replacement_retires_playback_and_leaves_mic_live(self):
        opened = []

        def playback(endpoint):
            player = Player()
            opened.append((endpoint, player))
            return player

        self.a.adapter.playback = playback
        self.a.configure({'enabled': True, 'output': 'saved-manual-output'})
        self.confirm(1)
        mic_key = ('mic_send', self.b_id)
        self.until(lambda: opened and opened[0][1].frames and mic_key in self.a.product.streams)
        mic = self.a.product.streams[mic_key]
        old_sound = self.a.product.streams['receive', self.b_id].channel
        self.a.adapter.default_output = 'replacement-output'
        self.a._outputs_changed()
        self.until(lambda: len(opened) == 2 and opened[0][1].closed and opened[1][1].frames)
        self.assertEqual([endpoint for endpoint, _ in opened], ['phones', 'replacement-output'])
        self.assertIs(self.a.product.streams[mic_key], mic)
        self.assertEqual(self.a.raw['output'], 'saved-manual-output')
        with self.assertRaises(ValueError):
            old_sound.live()

    def test_disconnect_discards_a_native_open_that_completes_late(self):
        opening, release = threading.Event(), threading.Event()
        capture = Capture()

        def delayed_capture():
            opening.set()
            release.wait(3)
            return capture

        self.a.adapter.capture_mic = delayed_capture
        self.addCleanup(release.set)
        self.confirm(1)
        self.until(opening.is_set)
        self.a.detach('a')
        self.b.detach('b')
        replacement, _ = pair()
        replacement.bind_media_peer(A, B)
        self.assertTrue(self.a.attach('a', replacement, self.b_id, '127.0.0.1', self.caps,
                                      lambda _message: True))
        self.assertFalse(self.a.confirm_control('a', self.sa, 1, role='controller'))
        release.set()
        self.until(lambda: capture.closed)
        self.assertFalse(self.a.product.streams)
        self.assertFalse(self.b.product.streams)
        self.assertEqual(capture.reads, 0)

    def test_recrossing_discards_a_native_open_from_the_previous_visit(self):
        opening, release = threading.Event(), threading.Event()
        old_capture = Capture()
        next_capture = self.a.adapter.capture_mic

        def delayed_capture():
            self.a.adapter.capture_mic = next_capture
            opening.set()
            release.wait(3)
            return old_capture

        self.a.adapter.capture_mic = delayed_capture
        self.addCleanup(release.set)
        self.confirm(1)
        self.until(opening.is_set)
        self.home()
        self.confirm(3)
        release.set()
        self.until(lambda: old_capture.closed and ('mic_send', self.b_id) in self.a.product.streams)
        self.assertEqual(old_capture.reads, 0)
        self.assertEqual(len(self.a.adapter.mics), 1)

    def test_muting_the_controller_mic_leaves_the_sound_route_live(self):
        self.confirm(1)
        self.until(lambda: len(self.a.product.streams) == len(self.b.product.streams) == 2)
        sound = self.a.product.streams['receive', self.b_id]
        self.a.configure({'mic_muted': True})
        self.until(lambda: ('mic_receive', self.a_id) not in self.b.product.streams)
        self.assertNotIn(('mic_send', self.b_id), self.a.product.streams)
        self.assertIs(self.a.product.streams['receive', self.b_id], sound)
        self.a.configure({'mic_muted': False})
        self.until(lambda: len(self.a.product.streams) == len(self.b.product.streams) == 2)
        self.assertIs(self.a.product.streams['receive', self.b_id], sound)

    def test_agreement_loss_stops_both_routes_immediately(self):
        self.confirm(1)
        self.until(lambda: len(self.a.product.streams) == len(self.b.product.streams) == 2)
        self.assertTrue(self.a.set_approval_mode(self.b_id, 'manual'))
        self.assertFalse(self.a.product.streams)
        self.until(lambda: not self.b.product.streams)
        self.assertFalse(self.sa._automatic_audio_ids)
        self.assertFalse(self.sb._automatic_audio_ids)
        self.assertTrue(self.a.set_approval_mode(self.b_id, 'automatic'))
        self.until(lambda: self.a.approvals.active_grant('a') and self.b.approvals.active_grant('b'))
        self.assertIsNone(self.a._automatic)
        self.assertIsNone(self.b._automatic)
        self.confirm(3)
        self.until(lambda: len(self.a.product.streams) == len(self.b.product.streams) == 2)


class AutomaticAudioChannelTests(unittest.TestCase):
    def test_repeated_visits_reclaim_media_budget_but_cannot_reuse_old_key(self):
        a, b = pair()
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        for route in range(1, 13):
            with self.subTest(route=route):
                offer = a.audio_offer(make_stream_id(STREAM_KIND_MIC), 3000, control_route=route)
                channel, ack = b.accept_audio_offer(offer, peer_host='127.0.0.1', port=3001)
                with self.assertRaises(protocol.ProtocolError):
                    a.finish_audio_offer(offer, dict(ack, control_route=route + 1), peer_host='127.0.0.1')
                source = a.finish_audio_offer(offer, ack, peer_host='127.0.0.1')
                a.retire_automatic_audio(offer['stream'])
                b.retire_automatic_audio(offer['stream'])
                with self.assertRaises(ValueError):
                    source.live()
                with self.assertRaises(ValueError):
                    channel.live()
                with self.assertRaises(protocol.ProtocolError):
                    b.accept_audio_offer(offer, peer_host='127.0.0.1', port=3001)
        self.assertFalse(a._media_channels)
        self.assertFalse(b._media_channels)
