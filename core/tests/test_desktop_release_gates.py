"""Exercise the shipped switches with saved preferences and an upgraded peer."""

from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from core import audio_linux, audio_macos, audio_product as audio, audio_windows, feature_flags
from core import picture_in_picture as pip, protocol, setup_once
from core.audio_runtime import SourceBusPump
from core.audio_service import Attachment, AudioService
from core.tests.test_audio_security import A, B, pair
from core.tests.test_audio_switch_model import _FakeBackend
from core.tests.test_audio_switch_service import _SwitchAdapter

PEER = protocol.id_text(B)


class DesktopReleaseTests(unittest.TestCase):
    def test_offers_keep_enabled_desktop_extensions_and_never_invite_hidden_features(self):
        follow_keep = [audio.CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY]
        switch_keep = follow_keep + [audio.SWITCH_CAPABILITY]
        setup_keep = follow_keep + [setup_once.CAPABILITY]
        keep = switch_keep + [setup_once.CAPABILITY]
        offered = list(keep)
        hidden = ['desktop_actions_v1', 'android_reverse_v1', 'phone_layout_v1']
        for overrides, expected in (
            ({}, keep),
            ({'AUDIO_SWITCH_ENABLED': False}, setup_keep),
            ({'PAIRED_SETUP_ENABLED': False}, switch_keep),
            ({'AUDIO_SWITCH_ENABLED': False, 'PAIRED_SETUP_ENABLED': False}, follow_keep),
        ):
            patcher = mock.patch.multiple(feature_flags, **overrides) if overrides else nullcontext()
            with self.subTest(overrides=overrides), patcher:
                self.assertEqual(feature_flags.headless_capabilities(offered + hidden), expected)
                for platform in ('macos', 'windows', 'linux'):
                    self.assertEqual(protocol.caps_for_peer(offered, platform, extended=True), expected)
                    for builder, reader, value in ((protocol.hello_v6, protocol.read_hello, 24820),
                                                   (protocol.welcome_v6, protocol.read_welcome, True)):
                        message = builder(A, 'Desk', platform, '1.6.2', offered, value)
                        self.assertEqual(reader(message)['caps'], expected)

    @mock.patch.object(feature_flags, 'PAIRED_SETUP_ENABLED', False)
    def test_no_paired_setup_messages_or_new_display_grants_even_with_explicit_capabilities(self):
        link = mock.Mock()
        self.assertFalse(setup_once.outgoing_link(link))
        link.live.assert_not_called()
        caps = [setup_once.CAPABILITY]
        book = mock.Mock()
        key = b'k' * 16
        for outgoing in (False, True):
            self.assertFalse(setup_once.transport_allowed(book, B, key, 'windows', caps, caps,
                                                         outgoing=outgoing))
        self.assertEqual(book.mock_calls, [])
        capture = mock.Mock()
        with TemporaryDirectory() as folder:
            store = pip.approval_store(Path(folder) / 'viewer')
            service = pip.Service(capture, approvals=store)
            try:
                self.assertFalse(service.setup_display(PEER, key))
                capture.main_display_binding.assert_not_called()
                self.assertTrue(service.setup_display(PEER, key, revoke=True))
            finally:
                service.close()

    @mock.patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=False, AUDIO_MIXER_ENABLED=False)
    def test_route_settings_survive_but_cannot_change_crossing_or_grant_capture(self):
        prefs = audio.set_local_route(audio.desktop_preferences(None), PEER)
        prefs = audio.set_local_mix(prefs, volume=20, muted=True)
        prefs = audio.set_peer_route(prefs, PEER, play_on=audio.ROUTE_LOCAL, volume=15)
        prefs = audio.set_app_route(prefs, 'macos:music', play_on=PEER)
        prefs['hear_controlled'] = False
        self.assertEqual(audio.desktop_preferences(prefs), prefs)
        self.assertFalse(audio.standalone_send_targets(dict(prefs, local_muted=False)))
        self.assertFalse(audio.standalone_receive_sources(prefs, [PEER]))
        product = audio.AudioProduct(_FakeBackend(duplex=True), platform='macos', feature_enabled=True)
        product.automatic = (PEER, 'controller')
        product.automatic_peers = product.standalone_peers = product.standalone_send_peers = {PEER}
        product.configure(prefs, [dict(id=PEER, connected=True, in_use=True, platform='windows',
                                       caps=[audio.CAPABILITY, audio.SWITCH_CAPABILITY])])
        self.assertTrue(audio.SWITCH_FIELDS.isdisjoint(product.settings))
        self.assertEqual(product.automatic_blocker('receive', PEER), 'muted')
        self.assertEqual(product.standalone_blocker('send', PEER), 'unsupported')
        adapter = _SwitchAdapter()
        with mock.patch('core.audio_service.library_path', return_value='/synthetic/libopus'):
            service = AudioService(platform='macos', adapter=adapter, feature_enabled=True)
            self.addCleanup(service.close)
            service.configure(prefs)
            self.assertTrue(audio.SWITCH_FIELDS.isdisjoint(service.raw))
            self.assertEqual(service.switch_status(), {})
            self.assertFalse(service.product.standalone_peers)
            self.assertEqual(adapter.capture_calls, [])
            self.assertEqual(prefs['local_route'], PEER)

    @mock.patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=False, AUDIO_MIXER_ENABLED=False)
    def test_no_switch_stream_even_with_a_capable_remote(self):
        sender, receiver = pair()
        sender.bind_media_peer(A, B)
        receiver.bind_media_peer(B, A)
        link = Attachment(sender, PEER, '127.0.0.1', mock.Mock(), peer_caps={audio.SWITCH_CAPABILITY})
        self.assertFalse(link.switch_capable)
        with self.assertRaises(protocol.ProtocolError):
            sender.audio_offer(b'a' * 16, 24820, switch_route=1)
        with self.assertRaises(ValueError):
            receiver.audio_channel(b'a' * 16, sending=False, endpoint=('127.0.0.1', 24820), switch_route=1)

    @mock.patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=False, AUDIO_MIXER_ENABLED=False)
    def test_no_adapter_access_or_mixer_thread_when_disabled(self):
        for adapter in (audio_macos.MacAudioAdapter, audio_windows.WindowsAudioAdapter,
                        audio_linux.PipeWireAdapter):
            # An uninitialised adapter fails if any native resources are touched.
            raw = object.__new__(adapter)
            with self.assertRaises(OSError):
                raw.capture_program([101])
            if hasattr(adapter, 'capture_other_apps'):
                with self.assertRaises(OSError):
                    raw.capture_other_apps()
        with self.assertRaises(OSError):
            object.__new__(audio_macos.MacAudioAdapter).capture_automatic('test', tap_only_clock=True)
        with mock.patch('core.audio_runtime.threading.Thread') as thread:
            with self.assertRaises(OSError):
                SourceBusPump()
            thread.assert_not_called()
