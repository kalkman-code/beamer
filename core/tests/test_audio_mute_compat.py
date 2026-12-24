"""Scripted authenticated peers from pinned 1.5.20, 1.6.0 and 1.6.1 source; synthetic audio only."""

from collections import deque
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

import core
from core import audio_product, protocol
from core.audio_engine import pcm_level
from core.audio_service import AudioService
from core.tests import made_up_time, test_audio_control_visits as visits, test_audio_switch_service as switch
from core.tests.test_audio_security import A, B, TOKEN
from core.tests.test_audio_service import Adapter, SyntheticCodec, SyntheticMixer


LEGACY_15 = 'd1f0276cdf6e7e08980ba6969bb49dcffb61b60d'
LEGACY_16 = '85a3268e214a3ac043c804a5da9824b4b366950a'
LEGACY_161 = 'a9127b8971ee2d0a6f4f87290705d5eb05f7d70a'


def frozen_module(sha, path, name):
    repo = os.environ.get('Q13_REPO', str(Path(__file__).resolve().parents[2]))
    source = subprocess.check_output(['git', '-C', repo, 'show', sha + ':' + path])
    module = types.ModuleType(name)
    module.__file__ = sha + ':' + path
    sys.modules[name] = module
    exec(compile(source, module.__file__, 'exec'), module.__dict__)
    made_up_time.also.add(module)
    return module


@made_up_time.each_test
class AudioMuteCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.protocol15 = frozen_module(LEGACY_15, 'core/protocol.py', 'q13_peer15_protocol')
        cls.protocol16 = frozen_module(LEGACY_16, 'core/protocol.py', 'q13_peer16_protocol')
        product16 = frozen_module(LEGACY_16, 'core/audio_product.py', 'q13_peer16_product')
        with mock.patch.object(core, 'protocol', cls.protocol16), mock.patch.dict(
                sys.modules, {'core.audio_product': product16}):
            cls.service16 = frozen_module(LEGACY_16, 'core/audio_service.py', 'q13_peer16_service')
        print('Pinned peers: 1.5.20=' + LEGACY_15 + '; 1.6.0=' + LEGACY_16)

    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        self.enterContext(mock.patch.object(self.service16, 'library_path', return_value='synthetic'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    @staticmethod
    def sessions(legacy_protocol, current_initiates=True):
        initiator = protocol if current_initiates else legacy_protocol
        responder = legacy_protocol if current_initiates else protocol
        a = initiator.LinkSession(TOKEN, protocol.ROLE_INITIATOR)
        b = responder.LinkSession(TOKEN, protocol.ROLE_RESPONDER)
        b.accept_preamble(a.preamble())
        a.accept_preamble(b.preamble())
        b.open(a.seal({'type': 'hello'})[4:])
        a.open(b.seal({'type': 'welcome'})[4:])
        return (a, b) if current_initiates else (b, a)

    def test_15_peers_keep_both_control_directions_and_never_get_an_audio_offer(self):
        for initiates in (True, False):
            with self.subTest(current_initiates=initiates):
                current, legacy = self.sessions(self.protocol15, initiates)
                service = AudioService(adapter=Adapter(), feature_enabled=True)
                self.addCleanup(service.close)
                posted = []
                # 1.5.20 has no audio_follow_v1 capability or audio service.
                self.assertFalse(hasattr(legacy, 'audio_offer'))
                self.assertFalse(service.attach('old', current, protocol.id_text(B),
                                                '127.0.0.1', [], posted.append))
                for send_muted, playback_muted in ((False, True), (True, False), (True, True), (False, False)):
                    service.configure(dict(enabled=True, capture_consent=True,
                                           destination=protocol.id_text(B), output='phones',
                                           send_muted=send_muted, playback_muted=playback_muted))
                    service.select_sources(pids=(123,))
                    self.assertEqual(legacy.open(current.seal(protocol.ping_msg())[4:])['type'], 'ping')
                    self.assertEqual(current.open(legacy.seal(self.protocol15.ping_msg())[4:])['type'], 'ping')
                self.assertEqual(posted, [])
                self.assertFalse(service.adapter.captures)

    def exercise_16(self, current_sends):
        current = AudioService(adapter=Adapter(), feature_enabled=True)
        legacy = self.service16.AudioService(adapter=Adapter(), feature_enabled=True)
        self.addCleanup(current.close)
        self.addCleanup(legacy.close)
        a, b = self.sessions(self.protocol16, current_sends)
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        to_current, to_legacy = [], []
        current.attach('peer', a, protocol.id_text(B), '127.0.0.1', ['audio_follow_v1'],
                       lambda message: to_legacy.append(message) or True)
        legacy.attach('peer', b, protocol.id_text(A), '127.0.0.1', ['audio_follow_v1'],
                      lambda message: to_current.append(message) or True)
        sender, receiver = (current, legacy) if current_sends else (legacy, current)
        sender_id, receiver_id = (A, B) if current_sends else (B, A)
        receiver.configure(dict(enabled=True, output='phones', sources=[protocol.id_text(sender_id)]))
        sender.select_sources(pids=(123,))
        sender.configure(dict(enabled=True, capture_consent=True, destination=protocol.id_text(receiver_id)))
        wire = []

        def pump(seconds=.15):
            quiet = time.monotonic() + seconds
            while time.monotonic() < quiet:
                for messages, service, receiving, sending in (
                        (to_current, current, a, b), (to_legacy, legacy, b, a)):
                    while messages:
                        message = messages.pop(0)
                        wire.append(dict(message))
                        self.assertTrue(service.handle('peer', receiving.open(sending.seal(message)[4:])))
                        quiet = time.monotonic() + seconds
                time.sleep(.002)

        def await_frames(previous=0):
            deadline = time.monotonic() + 3
            while len(receiver.adapter.players[0].frames) <= previous and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertGreater(len(receiver.adapter.players[0].frames), previous)

        pump()
        self.assertTrue(sender.product.streams)
        self.assertTrue(receiver.product.streams)
        await_frames()
        original_legacy = dict(legacy.raw)
        worker = next(iter(current.product.streams.values()))
        unaffected = 'playback_muted' if current_sends else 'send_muted'
        affected = 'send_muted' if current_sends else 'playback_muted'
        current.configure(dict(current.raw, **{unaffected: True}))
        pump()
        self.assertIs(next(iter(current.product.streams.values())), worker)
        before = len(receiver.adapter.players[0].frames)
        await_frames(before)
        current.configure(dict(current.raw, **{affected: True}))
        self.assertIsNone(worker.channel._key)
        pump()
        self.assertFalse(sender.product.streams)
        self.assertFalse(receiver.product.streams)
        self.assertEqual(legacy.raw, original_legacy)
        stops = [message for message in wire if message['type'] == 'audio_mute']
        self.assertTrue(stops)
        self.assertTrue(all(set(message) == {'type', 'version', 'stream', 'sequence'} for message in stops))
        current.configure(dict(current.raw, **{affected: False}))
        sender.resume()
        pump()
        self.assertTrue(sender.product.streams)
        self.assertTrue(receiver.product.streams)

    def test_current_sends_to_16_without_changing_the_wire(self):
        self.exercise_16(current_sends=True)

    def test_16_sends_to_current_without_changing_the_wire(self):
        self.exercise_16(current_sends=False)


@made_up_time.each_test
class FollowMuteCompatibilityTests(visits.ControlVisitFixture):
    """A released 1.6.1 peer supports Follow and does not advertise Audio switch."""

    @classmethod
    def setUpClass(cls):
        with ExitStack() as scope:
            for name in ('feature_flags', 'protocol', 'audio_approval', 'audio_runtime', 'audio_product',
                         'audio_service'):
                legacy = frozen_module(LEGACY_161, f'core/{name}.py', f'peer161_{name}')
                scope.enter_context(mock.patch.dict(sys.modules, {'core.' + name: legacy}))
                scope.enter_context(mock.patch.object(core, name, legacy))
                setattr(cls, 'legacy_' + name, legacy)

    def setUp(self):
        self.assertFalse(self.legacy_feature_flags.AUDIO_SWITCH_ENABLED)
        for service in (core.audio_service, self.legacy_audio_service):
            self.enterContext(mock.patch.object(service, 'library_path', return_value='synthetic'))
        for runtime in (core.audio_runtime, self.legacy_audio_runtime):
            self.enterContext(mock.patch.multiple(runtime, Opus=switch._EchoCodec, AudioMixer=switch._EchoMixer))
        self.a = AudioService(platform='windows', adapter=switch._SharedApps())
        self.b = self.legacy_audio_service.AudioService(platform='macos', adapter=switch._SwitchAdapter())
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.messages = []

    def connect(self, *, current_sends):
        self.sa, self.sb = AudioMuteCompatibilityTests.sessions(self.legacy_protocol, current_sends)
        self.sa.bind_media_peer(A, B)
        self.sb.bind_media_peer(B, A)
        self.to_a, self.to_b = deque(), deque()
        self.a_id, self.b_id = protocol.id_text(A), protocol.id_text(B)
        caps = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)
        self.assertTrue(self.a.attach('a', self.sa, self.b_id, '127.0.0.1', caps, self._post(self.sa, self.to_b)))
        self.assertTrue(self.b.attach('b', self.sb, self.a_id, '127.0.0.1', caps, self._post(self.sb, self.to_a)))
        self.approve()
        self.a.configure(audio_product.set_local_route({}, 'follow'))
        self.b.configure(self.legacy_audio_product.desktop_preferences(None))
        self.confirm(1, reverse=current_sends)

    def _post(self, session, box):
        enqueue = super()._post(session, box)

        def send(message):
            self.messages.append((message['type'], set(message)))
            return enqueue(message)

        return send

    def assert_follow_only(self):
        self.assertIn('audio_accept', [kind for kind, _ in self.messages])
        for kind, keys in self.messages:
            self.assertNotIn(kind, protocol.AUDIO_SWITCH_TYPES)
            self.assertTrue(keys.isdisjoint({'volume', 'limit', 'listen_only', 'incoming_muted', 'mute_shared_here'}))

    @staticmethod
    def audible(receiver, *, after=None):
        players = receiver.adapter.players
        return (players and players[-1] is not after and players[-1].frames
                and pcm_level(players[-1].frames[-1][0]) > .01)

    def test_161_keeps_hearing_the_pc_during_local_mute_and_resumes_after_send_mute(self):
        self.connect(current_sends=True)
        self.until(lambda: self.audible(self.b))
        original = self.b.adapter.players[-1]
        self.a.configure(audio_product.set_local_mix(self.a.raw, mute_shared_here=True, volume=60))
        self.until(lambda: self.a.adapter.monitors() == {101: True, 202: True}
                   and self.audible(self.b, after=original))
        player = self.b.adapter.players[-1]
        self.a.configure(audio_product.set_local_mix(self.a.raw, muted=True))
        self.until(lambda: not self.a.product.streams and not self.b.product.streams)
        self.a.configure(audio_product.set_local_mix(self.a.raw, muted=False))
        self.until(lambda: self.audible(self.b, after=player))
        self.assertEqual(self.a.raw['local_volume'], 60)
        self.assert_follow_only()

    def test_current_mutes_and_restores_incoming_sound_from_161(self):
        self.connect(current_sends=False)
        self.until(lambda: self.audible(self.a))
        player = self.a.adapter.players[-1]
        self.a.configure(audio_product.set_output_mix(self.a.raw, volume=48, limit=61, muted=True))
        before = len(player.frames)
        self.until(lambda: len(player.frames) > before + 8 and not any(player.frames[-1][0]))
        self.a.configure(audio_product.set_output_mix(self.a.raw, muted=False))
        self.until(lambda: self.audible(self.a))
        self.assertIs(self.a.adapter.players[-1], player)
        self.a.configure(audio_product.set_peer_route(self.a.raw, self.b_id, muted=True))
        self.until(lambda: not self.a.product.streams and not self.b.product.streams)
        self.a.configure(audio_product.set_peer_route(self.a.raw, self.b_id, muted=False))
        self.until(lambda: self.audible(self.a, after=player))
        self.assert_follow_only()
