import subprocess
import sys
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

import core
from core import audio_product, protocol
from core.audio_approval import _Record, ApprovalState, AudioApprovals
from core.audio_linux import PipeWireAdapter
from core.audio_macos import FRAME_BYTES, MacAudioAdapter, NativeAudioWorker
from core.audio_page_model import audio_page_model, audio_switch_model, set_hearing
from core.audio_mutes import SpeakerMutes, speaker_mute_store
from core.audio_product import desktop_preferences
from core.audio_service import AudioService
from core.audio_windows import WindowsAudioAdapter
from core.tests.test_audio_control_visits import A, B, AutomaticAdapter, ControlVisitFixture, pair
from core.tests.test_audio_mute_compat import frozen_module
from core.tests.test_audio_linux import node, physical_defaults
from core.tests.test_audio_service import Player
from core.tests.test_audio_switch_service import (
    PEER_A, PEER_B, _approve_pair, _link_services, _SwitchAdapter, _wait_until)

SHIPPED_CAPS = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
                protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY,
                protocol.AUDIO_PLAY_ON_CAPABILITY)
OLD_CAPS = SHIPPED_CAPS[:-1]
LEGACY_164 = '6257ac578b142e75558e4607aa8a546db567ed30'


class ShippedDefaultsTests(ControlVisitFixture):
    auto_approve = False

    def link(self, *, own_caps=SHIPPED_CAPS, peer_caps=SHIPPED_CAPS):
        self.a.detach('a')
        self.b.detach('b')
        self.sa, self.sb = pair()
        self.sa.bind_media_peer(A, B)
        self.sb.bind_media_peer(B, A)
        self.to_a, self.to_b = deque(), deque()
        self.assertTrue(self.a.attach('a', self.sa, self.b_id, '127.0.0.1', peer_caps,
                                      self._post(self.sa, self.to_b)))
        self.assertTrue(self.b.attach('b', self.sb, self.a_id, '127.0.0.1', own_caps,
                                      self._post(self.sb, self.to_a)))

    def connect(self, controlled=None, controller=None, **caps):
        self.link(**caps)
        self.a.configure(controller or desktop_preferences(None))
        self.b.configure(controlled or desktop_preferences(None))
        self.route = getattr(self, 'route', 0) + 1

    def cross(self, *, reverse=False):
        self.route += 2
        self.confirm(self.route, reverse=reverse)

    def yes(self):
        self.assertTrue(self.a.respond_to_hear_prompt(self.a.hear_prompt(), allow=True))
        self.finish_approval()

    def old_yes(self):
        self.assertTrue(self.a.approvals.request(self.b_id))
        self.finish_approval()
        self.assertFalse(self.b.approvals.sound_allowed(self.a_id))

    def heard(self):
        self.until(lambda: ('receive', self.b_id) in self.a.product.streams)

    def silent(self, service=None):
        deadline = time.monotonic() + .5
        self.until(lambda: time.monotonic() >= deadline)
        self.assertNotIn('send', {key[0] for key in (service or self.b).product.streams})
        self.assertFalse((service or self.b).adapter.captures or (service or self.b).adapter.sound_sources)

    def says(self, service, peer, name):
        settings = dict(audio_follow=service.raw, peers=[dict(id=peer, name=name, platform='windows')])
        return audio_page_model(settings, service)[2]

    def both_name_the_setting(self):
        self.until(lambda: self.a.automatic_status()['rows'].get('sound', {}).get('owner') == 'remote')
        there = self.says(self.a, self.b_id, 'Studio PC')
        self.assertEqual(there.message, 'Studio PC isn’t sending its sound. '
                                        'On Studio PC, set Play on to Follow keyboard and mouse.')
        self.assertEqual(there.label, 'Show fix on Studio PC')
        self.assertEqual(self.says(self.b, self.a_id, 'MacBook').message,
                         'This computer’s sound isn’t playing on MacBook. '
                         'Set Play on to Follow keyboard and mouse to send it.')

    def test_an_approved_visit_is_heard_with_both_computers_on_their_defaults(self):
        self.connect()
        self.cross()
        self.yes()
        self.heard()
        self.home()
        self.cross()
        self.heard()

    def test_an_approved_visit_is_heard_once_the_other_computer_follows_the_keyboard(self):
        self.connect(audio_product.set_local_route({}, audio_product.ROUTE_FOLLOW))
        self.old_yes()
        self.cross()
        self.heard()

    def test_a_new_install_follows_and_still_sends_nothing_before_allow(self):
        fresh = audio_product.new_install_preferences()
        self.assertEqual(fresh['local_route'], audio_product.ROUTE_FOLLOW)
        self.connect(fresh, fresh)
        self.cross()
        self.silent()
        self.yes()
        self.heard()

    def test_a_fresh_allow_shows_where_the_sound_goes_and_this_pc_then_stops_it(self):
        self.connect()
        self.cross()
        self.yes()
        self.heard()
        settings = dict(audio_follow=self.b.raw, peers=[dict(id=self.a_id, name='MacBook', platform='windows')])
        self.until(lambda: self.b.switch_status()['active_send_peers'])
        row = audio_switch_model(settings, self.b, 'windows').local_row
        self.assertEqual((row.play_on, row.status),
                         ('follow', 'Following keyboard and mouse · Playing on MacBook'))
        self.assertEqual(self.b.raw['local_route'], audio_product.ROUTE_LOCAL)
        self.b.configure(audio_product.set_local_route(self.b.raw, audio_product.ROUTE_LOCAL))
        self.until(lambda: not self.a.product.streams and not self.b.product.streams)
        self.both_name_the_setting()

    def test_this_pc_chosen_on_purpose_is_kept_after_allow_and_the_other_side_is_told(self):
        self.connect(audio_product.set_local_route({}, audio_product.ROUTE_LOCAL))
        self.cross()
        self.yes()
        self.silent()
        self.both_name_the_setting()

    def test_a_pair_that_said_yes_before_the_update_stays_silent_and_both_name_the_setting(self):
        self.connect()
        self.old_yes()
        self.cross()
        self.silent()
        self.both_name_the_setting()
        self.b.configure(audio_product.set_local_route(self.b.raw, audio_product.ROUTE_FOLLOW))
        self.heard()

    def test_a_yes_for_the_microphone_alone_never_starts_sound(self):
        mic = desktop_preferences(dict(hear_controlled=False, mic_enabled=True))
        for controlled in (desktop_preferences(None), audio_product.new_install_preferences()):
            for controller_caps in (SHIPPED_CAPS, OLD_CAPS):
                with self.subTest(route=controlled['local_route'], caps=len(controller_caps)):
                    self.connect(controlled, mic, own_caps=controller_caps)
                    self.b.approvals.revoke(self.a_id)
                    self.a.approvals.revoke(self.b_id)
                    self.cross()
                    self.assertTrue(self.a.ensure_hear_approval(self.b_id))
                    self.finish_approval()
                    self.until(lambda: ('mic_receive', self.a_id) in self.b.product.streams)
                    self.a.configure(dict(mic, hear_controlled=True))
                    self.silent()
                    self.home()

    def test_a_yes_in_one_direction_never_starts_the_other(self):
        fresh = audio_product.new_install_preferences()
        self.connect(fresh, fresh)
        self.cross()
        self.yes()
        self.heard()
        self.home()
        self.cross(reverse=True)
        self.silent(self.a)
        offer = self.says(self.a, self.b_id, 'Studio PC')
        self.assertEqual((offer.message, offer.action, offer.label),
                         ('Studio PC wants to hear this computer’s sound.', 'allow', 'Allow'))
        self.assertTrue(self.a.allow_visit_sound(self.b_id))
        self.until(lambda: ('receive', self.a_id) in self.b.product.streams)

    def test_an_answer_beamer_gives_by_itself_never_starts_sound(self):
        self.connect()
        self.cross()
        self.assertTrue(self.a.respond_to_hear_prompt(self.a.hear_prompt(), allow=True))
        self.until(lambda: self.b.approvals.snapshot(self.a_id).state == 'incoming')
        self.assertTrue(self.b.needs_sound_answer(self.a_id))
        state = self.b.approvals.snapshot(self.a_id)
        self.assertTrue(state.hear)
        self.assertTrue(self.b.respond_to_audio_approval(self.a_id, state.request, allow=True, automatic=True))
        self.until(lambda: self.a.approvals.active_grant('a') and self.b.approvals.active_grant('b'))
        self.silent()

    def test_mutes_and_app_rules_win_over_a_fresh_allow(self):
        self.connect(audio_product.set_local_mix({}, muted=True))
        self.cross()
        self.yes()
        self.silent()
        self.until(lambda: self.a.automatic_status()['rows']['sound']['owner'] == 'remote')
        self.assertEqual(self.says(self.a, self.b_id, 'Studio PC').message,
                         'Sound from Studio PC is muted on Studio PC.')
        self.assertEqual(self.says(self.b, self.a_id, 'MacBook').message, 'Muted')
        self.b.configure(audio_product.set_app_route({}, 'music', play_on=audio_product.ROUTE_LOCAL))
        prefs = self.b.product.visit_preferences(self.a_id, self.b.raw)
        self.assertEqual(audio_product.effective_app_route(prefs, 'music')['destination'], audio_product.ROUTE_LOCAL)
        self.assertEqual(audio_product.effective_other_apps_route(prefs)['destination'], audio_product.ROUTE_FOLLOW)

    def test_with_three_computers_a_fresh_yes_for_one_sends_nothing_to_the_other(self):
        self.connect()
        self.cross()
        self.yes()
        self.heard()
        self.home()
        self.until(lambda: not self.b.product.streams)
        opened = len(self.b.adapter.sound_sources)
        third = b'c' * 16
        third_id, grant = protocol.id_text(third), protocol.id_text(b'g' * 16)
        session, _ = pair()
        session.bind_media_peer(B, third)
        self.b.approvals._records[third_id] = _Record(
            self.b_id, protocol.id_text(session.key_id), grant, 'approved', 'automatic')
        self.assertTrue(self.b.attach('c', session, third_id, '127.0.0.1', SHIPPED_CAPS, lambda message: True))
        self.b.approvals._links['c'].remote_grant = grant
        self.assertTrue(self.b.confirm_control('c', session, 1, role='controlled'))
        self.assertEqual(self.b.product.automatic, (third_id, 'controlled'))
        self.assertEqual(self.b.product.automatic_blocker('send', third_id), 'play_on_here')
        deadline = time.monotonic() + .5
        self.until(lambda: time.monotonic() >= deadline)
        self.assertFalse(self.b.product.streams)
        self.assertEqual(len(self.b.adapter.sound_sources), opened)
        self.assertTrue(self.b.end_control('c', session))
        self.cross()
        self.heard()

    def test_a_yes_is_kept_after_a_restart_and_ends_when_it_is_withdrawn(self):
        self.connect()
        self.cross()
        store = self.b.approvals._store = mock.Mock()
        self.yes()
        self.heard()
        store.load.return_value = store.save.call_args.args[0]
        again = AudioApprovals(store)
        self.assertTrue(again.sound_allowed(self.a_id))
        again.revoke(self.a_id)
        self.assertFalse(again.sound_allowed(self.a_id))


class OlderBeamerTests(ShippedDefaultsTests):
    @classmethod
    def setUpClass(cls):
        names = {name: frozen_module(LEGACY_164, f'core/{name}.py', f'q13_peer164_{name}')
                 for name in ('protocol', 'audio_product')}
        with mock.patch.object(core, 'protocol', names['protocol']), mock.patch.dict(
                sys.modules, {'core.protocol': names['protocol'], 'core.audio_product': names['audio_product']}):
            approval = frozen_module(LEGACY_164, 'core/audio_approval.py', 'q13_peer164_approval')
            with mock.patch.dict(sys.modules, {'core.audio_approval': approval}):
                cls.service164 = frozen_module(LEGACY_164, 'core/audio_service.py', 'q13_peer164_service')
        cls.product164 = names['audio_product']

    def older(self, name):
        getattr(self, name).close()
        self.enterContext(mock.patch.object(self.service164, 'library_path', return_value='synthetic'))
        service = self.service164.AudioService(platform='windows', adapter=AutomaticAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        setattr(self, name, service)

    def test_an_older_controller_is_heard_after_a_fresh_allow_here(self):
        for controlled in (desktop_preferences(None), audio_product.new_install_preferences()):
            with self.subTest(route=controlled['local_route']):
                self.older('a')
                self.connect(controlled, self.product164.desktop_preferences(None), own_caps=OLD_CAPS)
                self.b.approvals.revoke(self.a_id)
                self.cross()
                self.assertTrue(self.a.respond_to_hear_prompt(self.a.hear_prompt(), allow=True))
                self.finish_approval()
                self.heard()
                self.until(lambda: self.b.approvals.sound_allowed(self.a_id))
                self.home()

    def test_an_older_controller_that_asked_for_the_microphone_gets_no_sound(self):
        self.older('a')
        mic = self.product164.desktop_preferences(dict(hear_controlled=False, mic_enabled=True))
        self.connect(controller=mic, own_caps=OLD_CAPS)
        self.cross()
        self.assertTrue(self.a.ensure_hear_approval(self.b_id))
        self.finish_approval()
        self.until(lambda: ('mic_receive', self.a_id) in self.b.product.streams)
        self.a.configure(dict(mic, hear_controlled=True))
        self.silent()
        self.assertFalse(self.b.approvals.sound_allowed(self.a_id))

    def test_an_older_controlled_computer_keeps_its_rule_and_the_page_names_it(self):
        self.older('b')
        self.connect(self.product164.desktop_preferences(None), peer_caps=OLD_CAPS)
        self.cross()
        self.yes()
        self.silent()
        self.until(lambda: self.a.automatic_status()['rows']['sound']['owner'] == 'remote')
        self.assertEqual(self.says(self.a, self.b_id, 'Studio PC').message,
                         'Studio PC is not sending sound. On Studio PC, '
                         'set Play on to Follow keyboard and mouse and unmute it.')
        self.b.configure(self.product164.set_local_route(self.b.raw, 'follow'))
        self.heard()


for name in tuple(vars(ShippedDefaultsTests)):
    if name.startswith('test_'):
        setattr(OlderBeamerTests, name, None)


class LatePermission(_SwitchAdapter):
    permission = 'denied'
    seen = 'ready'

    def snapshot(self):
        return dict(super().snapshot(), automatic_permission=self.seen)

    def system_audio_permission(self):
        return self.permission

    def capture_automatic(self, endpoint, **options):
        if self.permission != 'ready':
            raise PermissionError('System audio permission is not granted')
        return super().capture_automatic(endpoint, **options)

    def capture_program(self, _ids, **_options):
        return self.capture_automatic('')


class PermissionGrantedLaterTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        from core.tests.test_audio_control_visits import SyntheticCodec, SyntheticMixer
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def test_a_fixed_route_plays_after_recording_is_allowed_in_settings(self):
        capture = LatePermission()
        mac = AudioService(platform='macos', adapter=capture, feature_enabled=True)
        pc = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(mac.close)
        self.addCleanup(pc.close)
        _link_services(mac, pc, caps=SHIPPED_CAPS)
        _approve_pair(mac, pc, PEER_A, PEER_B)
        mac.configure(audio_product.set_local_route({}, PEER_B))
        pc.configure(audio_product.set_peer_route({}, PEER_A, play_on=audio_product.ROUTE_LOCAL))
        link = mac.links['pair']
        self.assertTrue(_wait_until(lambda: link.switch_holds.get('send') == 'sound_permission_denied'))
        capture.seen = 'denied'
        mac._outputs_changed()
        self.assertTrue(_wait_until(lambda: mac._state.get('automatic_permission') == 'denied'))
        capture.permission = capture.seen = 'ready'
        mac._outputs_changed()
        self.assertTrue(_wait_until(lambda: ('receive', PEER_A) in pc.product.streams))

    def test_a_controlled_view_between_the_two_checks_does_not_hide_the_grant(self):
        service = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(service.close)
        service._automatic_holds.update(send='sound_permission_denied', mic_send='mic_permission_denied',
                                        receive='playback_permission_denied')
        for state in (dict(automatic_permission='denied', mic_permission='denied'), {},
                      dict(automatic_permission='ready', mic_permission='ready')):
            service._permissions_seen(state)
        self.assertEqual(service._automatic_holds, {'receive': 'playback_permission_denied'})


class MacPermissionCheckTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.
        self.enterContext(mock.patch('core.audio_macos.time.monotonic', side_effect=lambda: self.now))
        self.run = self.enterContext(mock.patch('core.audio_macos.subprocess.run'))
        self.adapter = MacAudioAdapter('/synthetic/beamer-audio', supported=True, mac_version=(15, 0))
        self.adapter._worker = mock.Mock(return_value=mock.Mock(closed=False))

    def answers(self, *values):
        self.run.side_effect = [value if isinstance(value, Exception) else mock.Mock(stdout=value)
                                for value in values]

    def check(self, seconds=2.):
        self.now += seconds
        return self.adapter.system_audio_permission()

    def test_one_slow_check_does_not_withdraw_a_permission_that_was_there(self):
        slow = subprocess.TimeoutExpired('beamer-audio', 1)
        self.answers(b'ready\n', slow, b'ready\n', slow, slow, b'ready\n', b'denied\n')
        self.assertEqual([self.check() for _ in range(7)],
                         ['ready', 'ready', 'ready', 'ready', 'unavailable', 'ready', 'denied'])

    def test_only_a_refusal_is_reported_as_a_refusal(self):
        opens = (lambda: self.adapter.capture_automatic('speakers'),
                 lambda: self.adapter.capture_approved_app((101,), 'speakers'),
                 lambda: self.adapter.capture_program((101,)),
                 lambda: self.adapter.capture_other_apps())
        for start in opens:
            self.adapter.invalidate_permission_cache()
            self.answers(OSError('helper did not start'))
            with self.assertRaises(OSError) as failed:
                start()
            self.assertNotIsInstance(failed.exception, PermissionError)
            for refused in (b'denied\n', b'not_determined\n'):
                self.adapter.invalidate_permission_cache()
                self.answers(refused)
                with self.assertRaises(PermissionError):
                    start()


class AnnouncedSoundTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))

    def service(self, platform, adapter):
        service = AudioService(platform=platform, adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        return service

    def test_linux_offers_sound_when_it_connects_before_pipewire_has_an_output(self):
        for graph in (lambda: [], mock.Mock(side_effect=ValueError('PipeWire graph update is incomplete'))):
            service = self.service('linux', PipeWireAdapter(graph_provider=graph))
            self.assertFalse(service.available)
            self.assertTrue(service.offered)

    def test_windows_offers_sound_when_it_connects_while_its_only_output_is_away(self):
        with mock.patch.object(WindowsAudioAdapter, '_available', return_value=True), \
                mock.patch.object(WindowsAudioAdapter, 'enumerate_outputs', return_value=[]), \
                mock.patch('core.audio_windows.windows_build_number', return_value=19045):
            service = self.service('windows', WindowsAudioAdapter('windows_audio.exe'))
            self.assertFalse(service.available)
            self.assertTrue(service.offered)

    def test_a_computer_that_can_never_share_sound_does_not_offer_it(self):
        with mock.patch.object(PipeWireAdapter, 'request_permission', return_value='unavailable'):
            self.assertFalse(self.service('linux', PipeWireAdapter(graph_provider=lambda: [])).offered)
        self.assertFalse(self.service('windows', WindowsAudioAdapter('missing.exe')).offered)
        self.assertFalse(self.service('macos', MacAudioAdapter('missing', supported=False,
                                                               mac_version=(13, 6))).offered)
        service = self.service('windows', _SwitchAdapter())
        self.assertTrue(service.offered)
        service.close()
        self.assertFalse(service.offered)


class ConnectedWithoutSoundTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        self.service = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(self.service.close)
        self.session, _other = pair()
        self.session.bind_media_peer(A, B)

    def row(self, prefs):
        settings = dict(audio_follow=prefs, peers=[dict(id=PEER_B, name='Laptop')])
        self.service.configure(prefs)
        model = audio_switch_model(settings, self.service, 'windows')
        return model.local_row, model.peer_rows[0]

    def test_a_connected_older_computer_is_not_called_offline(self):
        prefs = audio_product.set_peer_route(audio_product.set_local_route({}, PEER_B), PEER_B,
                                             play_on=audio_product.ROUTE_LOCAL)
        self.assertFalse(self.service.attach('pair', self.session, PEER_B, '127.0.0.1', (), lambda _m: True))
        for row in self.row(prefs):
            self.assertEqual(row.status, 'Update Beamer on Laptop to route audio directly')
            self.assertEqual(row.action, 'update')
        self.service.detach('pair')
        for row in self.row(prefs):
            self.assertEqual(row.status, 'Laptop is offline. Open Beamer on Laptop.')


    def test_an_offline_computer_is_not_said_to_be_playing(self):
        row = self.row(audio_product.set_peer_route({}, PEER_B, play_on=audio_product.ROUTE_FOLLOW))[1]
        self.assertEqual((row.status, row.action), ('Laptop is offline. Open Beamer on Laptop.', 'computers'))

    def test_a_request_already_waiting_here_is_answered_not_asked_again(self):
        prefs = audio_product.set_peer_route(audio_product.set_local_route({}, PEER_B), PEER_B,
                                             play_on=audio_product.ROUTE_LOCAL)
        self.assertTrue(self.service.attach('pair', self.session, PEER_B, '127.0.0.1', SHIPPED_CAPS,
                                            lambda _m: True))
        self.assertEqual({row.action for row in self.row(prefs)}, {'ask'})
        for state in ('incoming', 'confirming'):
            with mock.patch.object(self.service.approvals, 'snapshot',
                                   return_value=ApprovalState(state, request='theirs')):
                self.assertEqual({row.action for row in self.row(prefs)}, {''}, state)


class HearingOffTests(ControlVisitFixture):
    def test_turning_hearing_off_stops_the_sound_after_its_volume_was_changed(self):
        self.a.configure(audio_product.set_peer_route({}, self.b_id, volume=60))
        self.b.configure(desktop_preferences(None))
        self.confirm(1)
        self.until(lambda: ('receive', self.b_id) in self.a.product.streams)
        settings = dict(audio_follow=self.a.raw)

        def save(raw):
            settings['audio_follow'] = raw
            self.a.configure(raw)

        set_hearing(settings, save, False)
        self.until(lambda: ('receive', self.b_id) not in self.a.product.streams)
        self.assertEqual(self.a.product.automatic_blocker('receive', self.b_id), 'muted')
        set_hearing(settings, save, True)
        self.until(lambda: ('receive', self.b_id) in self.a.product.streams)


class VolumeWhileHearingIsOffTests(unittest.TestCase):
    def test_turning_hearing_on_later_plays_a_computer_whose_volume_was_changed(self):
        prefs = audio_product.set_peer_route({'hear_controlled': False}, PEER_B, volume=40)
        prefs = audio_product.set_peer_route(prefs, PEER_B, muted=True)
        prefs = audio_product.set_peer_route(prefs, PEER_B, muted=False)
        self.assertEqual(audio_product.effective_peer_route(prefs, PEER_B),
                         dict(play_on=audio_product.ROUTE_PEER, volume=40, muted=False))
        self.assertEqual(audio_product.effective_peer_route(dict(prefs, hear_controlled=True), PEER_B),
                         dict(play_on=audio_product.ROUTE_FOLLOW, volume=40, muted=False))

    def test_a_chosen_place_to_play_is_kept(self):
        for place in (audio_product.ROUTE_PEER, audio_product.ROUTE_LOCAL):
            prefs = audio_product.set_peer_route({'hear_controlled': False}, PEER_B, play_on=place)
            prefs = audio_product.set_peer_route(prefs, PEER_B, volume=40)
            self.assertEqual(audio_product.effective_peer_route(dict(prefs, hear_controlled=True), PEER_B)['play_on'],
                             place)


class WindowsMicrophoneAllowedLaterTests(ControlVisitFixture):
    def test_the_microphone_starts_when_beamer_comes_to_the_front(self):
        allowed, tries = [], []
        capture = self.a.adapter.capture_mic

        def open_mic():
            tries.append(1)
            if not allowed:
                raise PermissionError('Microphone access is off')
            return capture()

        self.a.adapter.capture_mic = open_mic
        self.a.configure(desktop_preferences({'mic_enabled': True, 'hear_controlled': False}))
        self.confirm(1)
        self.until(lambda: self.a._automatic_holds.get('mic_send') == 'mic_permission_denied')
        self.a.recheck_permissions()
        self.until(lambda: len(tries) == 2 and self.a._automatic_holds.get('mic_send') == 'mic_permission_denied')
        allowed.append(1)
        self.a.recheck_permissions()
        self.until(lambda: ('mic_send', self.b_id) in self.a.product.streams)


class MacCaptureEndTests(unittest.TestCase):
    def ended(self, report):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker.closed, worker.capture_gated = False, False
        worker._pending = bytearray(FRAME_BYTES + 8)
        worker._last_stderr_error = None
        worker.process = mock.Mock()
        worker.process.poll.return_value = None
        late = time.monotonic() + .1

        def drain(**_options):
            if report and time.monotonic() >= late:
                worker._consume_stderr_line(report)
            elif not report:
                worker.process.poll.return_value = 0

        with mock.patch.object(worker, '_drain_stderr', side_effect=drain):
            with self.assertRaises((EOFError, OSError)) as raised:
                worker.read_frame(.1)
        return raised.exception

    def test_the_reason_a_mac_capture_ended_is_kept(self):
        self.assertEqual(str(self.ended(b'{"error": "Selected source process exited"}')),
                         'Selected source process exited')
        self.assertEqual(str(self.ended(b'')), 'Audio source disconnected')


class ControlSpeakerTests(ControlVisitFixture):
    def test_the_mute_moves_when_the_output_changes_during_a_visit(self):
        guards = []

        def mute():
            guards.append(mock.Mock(output=self.a.adapter.default_output))
            return guards[-1]

        self.a.adapter.control_speaker_mute = mute
        self.a.configure(desktop_preferences({'mute_local_speaker': True, 'hear_controlled': False}))
        self.confirm(1)
        self.until(lambda: guards)
        time.sleep(.3)
        self.assertEqual([guard.output for guard in guards], ['phones'])
        for output, expected in (('', ['phones']), ('phones', ['phones']), ('usb', ['phones', 'usb'])):
            self.a.adapter.default_output = output
            self.a._outputs_changed()
            time.sleep(.3)
            self.assertEqual([guard.output for guard in guards], expected)
        guards[0].restore.assert_called_once_with()
        self.home()
        self.until(lambda: guards[1].restore.called)
        self.assertEqual(len(guards), 2)


class DefaultSpeakers:
    def __init__(self, adapter):
        self.adapter = adapter
        self.muted = set()
        self.log = []

    def __call__(self):
        return SpeakerGuard(self)


class SpeakerGuard:
    def __init__(self, speakers):
        self.speakers = speakers
        self.device = ''

    def acquire(self):
        device = self.speakers.adapter.default_output
        if device not in self.speakers.muted:
            self.speakers.muted.add(device)
            self.speakers.log.append(('mute', device))
            self.device = device

    def restore(self):
        if self.device:
            self.speakers.muted.discard(self.device)
            self.speakers.log.append(('give back', self.device))
            self.device = ''


class HeardWhileMutedTests(ControlVisitFixture):
    MUTE = {'mute_local_speaker': True}

    def setUp(self):
        super().setUp()
        self.adapter = self.a.adapter
        rows = [dict(id='phones', name='Headphones', available=True), dict(id='desk', name='Desk', available=True)]
        plain = self.adapter.snapshot
        self.adapter.snapshot = lambda: dict(
            plain(), outputs=[dict(row, default=row['id'] == self.adapter.default_output) for row in rows])
        self.opened = []
        self.adapter.playback = self.playback
        self.speakers = self.adapter.control_speaker_mute = DefaultSpeakers(self.adapter)

    def playback(self, output):
        self.opened.append((output, set(self.speakers.muted)))
        return Player()

    def hearing(self):
        return ('receive', self.b_id) in self.a.product.streams

    def visit(self, prefs):
        self.a.configure(desktop_preferences(prefs))
        self.confirm(1)

    def test_sound_the_person_asked_to_hear_is_not_muted(self):
        self.visit(self.MUTE)
        self.until(self.hearing)
        time.sleep(.3)
        self.assertEqual(self.speakers.muted, set())
        self.assertEqual(self.opened, [('phones', set())])
        self.home()
        self.until(lambda: not self.hearing())
        time.sleep(.2)
        self.assertEqual(self.speakers.muted, set())

    def test_the_mute_is_taken_when_the_sound_ends_and_given_back_before_it_starts(self):
        self.visit(dict(self.MUTE, hear_controlled=False))
        self.until(lambda: self.speakers.muted == {'phones'})
        self.a.configure(desktop_preferences(self.MUTE))
        self.until(self.hearing)
        self.assertEqual(self.opened, [('phones', set())])
        time.sleep(.2)
        self.assertEqual(self.speakers.muted, set())
        self.a.configure(desktop_preferences(dict(self.MUTE, hear_controlled=False)))
        self.until(lambda: self.speakers.muted == {'phones'})
        self.home()
        self.until(lambda: not self.speakers.muted)

    def test_the_default_output_is_still_muted_while_the_sound_plays_on_another(self):
        self.visit(dict(self.MUTE, output='desk'))
        self.until(self.hearing)
        self.until(lambda: self.speakers.muted == {'phones'})
        self.adapter.default_output = 'desk'
        self.a._outputs_changed()
        self.until(lambda: not self.speakers.muted)
        self.assertTrue(self.hearing())

    def test_incoming_sound_turned_right_down_does_not_hold_off_the_mute(self):
        self.visit(self.MUTE)
        self.until(self.hearing)
        for prefs in (audio_product.set_output_mix(self.MUTE, muted=True),
                      audio_product.set_output_mix(self.MUTE, volume=0),
                      audio_product.set_peer_route(self.MUTE, self.b_id, volume=0)):
            self.a.configure(prefs)
            self.until(lambda: self.speakers.muted == {'phones'})
            self.assertTrue(self.hearing())
            self.a.configure(desktop_preferences(self.MUTE))
            self.until(lambda: not self.speakers.muted)

    def test_a_mute_the_person_made_is_never_touched(self):
        self.speakers.muted.add('phones')
        self.visit(self.MUTE)
        self.until(self.hearing)
        self.a.configure(desktop_preferences(dict(self.MUTE, hear_controlled=False)))
        self.until(lambda: not self.hearing())
        time.sleep(.2)
        self.home()
        time.sleep(.2)
        self.assertEqual((self.speakers.muted, self.speakers.log), ({'phones'}, []))


class MacSpeakers:
    def __init__(self):
        self.outputs = [dict(id='BuiltIn', name='MacBook Pro Speakers', available=True, default=True)]
        self.muted = set()
        self.slow = set()

    def __call__(self, command, **_options):
        kind, *rest = command[1:]
        printed = ''
        if kind == 'mute-built-in-speakers' and 'BuiltIn' not in self.muted:
            self.muted.add('BuiltIn')
            printed = 'BuiltIn'
        elif kind == 'restore-speaker-mute':
            self.muted.discard(rest[0])
        if kind in self.slow:
            raise subprocess.TimeoutExpired(command, 1)
        return mock.Mock(returncode=0, stdout=printed)


class MacSpeakerMuteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Path(folder.name) / 'settings.json'
        self.speakers = MacSpeakers()
        self.enterContext(mock.patch('core.audio_macos.subprocess.run', self.speakers))

    def launch(self):
        adapter = MacAudioAdapter('/synthetic/beamer-audio', supported=True, mac_version=(15, 0),
                                  mutes=SpeakerMutes(speaker_mute_store(self.settings)))
        adapter._output_monitor = mock.Mock(failed=False)
        adapter._output_monitor.snapshot.side_effect = lambda: [dict(row) for row in self.speakers.outputs]
        return adapter

    def opened(self):
        adapter = self.launch()
        adapter.enumerate_outputs()
        return _wait_until(lambda: not self.speakers.muted and not adapter._mutes._pending
                           and not adapter._mutes._undoing.locked(), 2)

    def test_speakers_muted_by_a_beamer_that_died_are_heard_after_it_opens_again(self):
        self.assertTrue(self.launch().control_speaker_mute().acquire())
        self.assertEqual(self.speakers.muted, {'BuiltIn'})
        self.assertTrue(self.opened())

    def test_a_mute_or_unmute_that_was_cut_short_is_undone(self):
        self.speakers.slow = {'mute-built-in-speakers'}
        self.assertFalse(self.launch().control_speaker_mute().acquire())
        self.assertEqual(self.speakers.muted, {'BuiltIn'})
        self.assertTrue(self.opened())
        self.speakers.slow = set()
        guard = self.launch().control_speaker_mute()
        self.assertTrue(guard.acquire())
        self.speakers.outputs = []
        guard.restore()
        self.assertEqual(self.speakers.muted, {'BuiltIn'})
        self.speakers.outputs = [dict(id='BuiltIn', name='MacBook Pro Speakers', available=True, default=True)]
        self.assertTrue(self.opened())

    def test_a_mute_that_could_not_be_undone_yet_is_not_forgotten(self):
        self.assertTrue(self.launch().control_speaker_mute().acquire())
        opened = self.launch()
        with mock.patch('core.audio_macos._MacSpeakerMute.undo', return_value=False):
            guard = opened.control_speaker_mute()
            self.assertFalse(guard.acquire())
            guard.restore()
        self.assertEqual(self.speakers.muted, {'BuiltIn'})
        self.assertTrue(self.opened())

    def test_speakers_the_person_muted_stay_muted(self):
        self.speakers.muted.add('BuiltIn')
        guard = self.launch().control_speaker_mute()
        self.assertFalse(guard.acquire())
        guard.restore()
        self.launch().enumerate_outputs()
        time.sleep(.2)
        self.assertEqual(self.speakers.muted, {'BuiltIn'})


class LinuxTwoWayTests(unittest.TestCase):
    def test_hearing_another_computer_does_not_block_sending_this_ones_apps(self):
        document = physical_defaults() + [
            node(5, 'beamer.audio.player', 105, 'Stream/Output/Audio'),
            {'type': 'PipeWire:Interface:Link', 'info': {
                'state': 'active', 'output-node-id': 5, 'input-node-id': 2}}]
        adapter = PipeWireAdapter(graph_provider=lambda: document)
        product = audio_product.AudioProduct(mock.Mock(), platform='linux', feature_enabled=True)
        product.settings = desktop_preferences(audio_product.set_local_route({}, PEER_B))
        product.peers = product.standalone_peers = product.standalone_send_peers = {PEER_B}
        with mock.patch.object(adapter, 'request_permission', return_value='ready'):
            product.snapshot = adapter.snapshot_automatic('controlled')
        self.assertEqual(product.snapshot['automatic_blockers'], {'send': 'unsafe_sound_capture'})
        self.assertNotIn('beamer.audio.player', {row['name'] for row in adapter.mixer_sources()})
        self.assertEqual(product.standalone_blocker('send', PEER_B), '')
        product.automatic = (PEER_B, 'controlled')
        product.settings['local_route'] = audio_product.ROUTE_FOLLOW
        self.assertEqual(product.automatic_blocker('send', PEER_B), 'unsafe_sound_capture')
        with mock.patch('core.feature_flags.AUDIO_MIXER_ENABLED', False):
            product.settings['local_route'] = PEER_B
            self.assertEqual(product.standalone_blocker('send', PEER_B), 'unsafe_sound_capture')


if __name__ == '__main__':
    unittest.main()
