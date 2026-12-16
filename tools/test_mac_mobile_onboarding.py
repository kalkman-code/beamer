"""Mac onboarding decisions without loading a GUI framework or native test module."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import pairing, peerlist, phone_layout, protocol, feature_flags
from core.tests.app_methods import load_methods
from mac_app.mobile_onboarding import PairingCards, unlocked, device_status


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        for flag in ("PHONE_FEATURES", "PAIRING_QR_VISIBLE"):
            enabled = patch.object(feature_flags, flag, True)
            enabled.start()
            self.addCleanup(enabled.stop)

    def service(self):
        inner = pairing.qr_text('192.0.2.1', 9876, '123456', b'x' * 16)
        service = SimpleNamespace(begin_pairing=Mock(), cancel_pairing=Mock(), code='123456',
                                  seconds_left=60, outcome=None, qr_text=Mock(return_value=inner),
                                  tcp_error=None)
        service.pocket_qr_texts = lambda: pairing.PairingService.pocket_qr_texts(service)
        return service

    def test_only_current_phone_trust_unlocks(self):
        for raw in ({}, {'mobile_ever_paired': 1}, {'mobile_ever_paired': 'true'},
                    {'peers': [{'platform': 'ios', 'port': 0}]}):
            self.assertFalse(unlocked(raw))
        self.assertFalse(unlocked({'mobile_ever_paired': True, 'peers': []}))
        phone = pairing.peer_entry(bytes([2]) * 16, 'Synthetic phone', 'ios', 0,
                                   pairing._b64(bytes([3]) * 32), '', 100)
        self.assertTrue(unlocked({'peers': [phone]}))
        self.assertFalse(unlocked({'peers': [{**phone, 'token': 'invalid'}]}))

    def test_two_platforms_share_one_offer_and_render_does_not_renew(self):
        service = self.service()
        cards = PairingCards()
        cards.open(service)
        for _ in range(3):
            state = cards.snapshot(service)
            self.assertEqual(pairing.read_qr(state['urls']['ios']), pairing.read_qr(state['urls']['android']))
            self.assertEqual(state['seconds'], 60)
            cards.open(service)
        service.begin_pairing.assert_called_once_with()

    def test_expiry_failure_cancel_success_and_reopen(self):
        for outcome in ('expired', 'refused', 'paired', None):
            with self.subTest(outcome=outcome):
                service = self.service()
                cards = PairingCards()
                cards.open(service)
                service.code, service.outcome = None, outcome
                service.qr_text.return_value = None
                state = cards.snapshot(service)
                self.assertEqual(state['urls'], pairing.POCKET_URLS)
                self.assertFalse(state['live'])
                cards.snapshot(service)
                service.begin_pairing.assert_called_once_with()
        service = self.service()
        cards = PairingCards()
        cards.open(service)
        cards.cancel(service)
        self.assertEqual(cards.snapshot(service)['urls'], pairing.POCKET_URLS)
        service.cancel_pairing.assert_called_once_with()
        cards.open(service, refresh=True)
        self.assertEqual(service.begin_pairing.call_count, 2)

    def test_hiding_addresses_never_encodes_or_displays_offer(self):
        service = self.service()
        cards = PairingCards()
        cards.open(service)
        state = cards.snapshot(service, hide_addresses=True)
        self.assertEqual(state['urls'], pairing.POCKET_URLS)
        self.assertEqual(state['manual'], '')
        service.qr_text.assert_not_called()

    def test_explicit_refresh_cancels_old_offer_before_starting_new_one(self):
        service = self.service()
        order = Mock()
        order.attach_mock(service.begin_pairing, 'begin')
        order.attach_mock(service.cancel_pairing, 'cancel')
        cards = PairingCards()
        cards.open(service)
        cards.open(service, refresh=True)
        self.assertEqual([call[0] for call in order.mock_calls], ['begin', 'cancel', 'begin'])

    def test_failed_start_cancels_any_partial_challenge_and_retains_signup_codes(self):
        service = self.service()
        service.begin_pairing.side_effect = pairing.PairingError('synthetic')
        cards = PairingCards()
        cards.open(service)
        state = cards.snapshot(service)
        self.assertEqual(state['status'], 'unavailable')
        self.assertEqual(state['urls'], pairing.POCKET_URLS)
        self.assertEqual(state['manual'], '')
        service.cancel_pairing.assert_called_once_with()

    def test_unavailable_service_is_actionable_without_automatic_retry(self):
        cards = PairingCards()
        cards.open(None)
        self.assertEqual(cards.snapshot(None)['status'], 'unavailable')
        service = self.service()
        cards.open(service)
        service.begin_pairing.assert_not_called()
        cards.open(service, refresh=True)
        service.begin_pairing.assert_called_once_with()

    def test_offline_loading_and_old_phone_are_distinct(self):
        self.assertEqual(device_status({'connected': False, 'supported': False}), 'Paired · offline')
        self.assertEqual(device_status({'connected': True, 'supported': False}), 'Update Pocket to edit layouts')
        self.assertEqual(device_status({'connected': True, 'supported': True}, loaded=False), 'Connected · loading layouts')
        self.assertEqual(device_status(None), 'Pair a phone to use this')


class DispatchTests(unittest.TestCase):
    def page(self, paired=False):
        cls = load_methods('mac_app/mobile_page.py', 'MobilePage',
                           ['run', '_save_phone_zone', 'handle_legacy_message'],
                           {'phone_layout': phone_layout})
        page = cls()
        page.mobile_unlocked = paired
        page.open_pairing = Mock()
        page.app = SimpleNamespace(settings_store=Mock())
        return page

    def test_phone_zone_save_is_noop_before_pairing_and_pair_command_opens_pairing(self):
        page = self.page()
        page._save_phone_zone(enabled=True)
        page.app.settings_store.set_phone_zone.assert_not_called()
        page.run('pair')
        page.open_pairing.assert_called_once_with()

    def test_legacy_layout_messages_are_handled_without_error(self):
        page = self.page(paired=True)
        self.assertIsNone(page.handle_legacy_message(b'x' * 16, {'type': 'phone_layout_state', 'revision': 1}))
        self.assertIsNone(page.handle_legacy_message(b'x' * 16, {'type': 'phone_layout_ack', 'revision': 1}))

    def test_phone_zone_and_direct_offer_cannot_bypass_gate(self):
        cls = load_methods('mac_app/phone_zone_mac.py', 'PhoneZoneTarget', ['allowed', '_offer'],
                           {'mobile_onboarding': SimpleNamespace(unlocked=unlocked)})
        zone = cls()
        zone.settings_store = SimpleNamespace(current=lambda: {'mobile_ever_paired': False})
        self.assertFalse(zone.allowed())
        with self.assertRaisesRegex(ValueError, 'Pair a phone once'):
            zone._offer(b'x' * 16, ['synthetic.txt'])

    def test_file_gate_is_phone_specific_and_preserves_desktop_transfers(self):
        cls = load_methods('mac_app/kvm_bridge_app.py', 'ControlWindow', ['_offer_file_paths'], {
            'mobile_onboarding': SimpleNamespace(unlocked=unlocked), 'protocol': protocol, 'peerlist': peerlist})
        window = cls()
        ident = b'x' * 16
        raw = dict(mobile_ever_paired=False, peers=[dict(id=protocol.id_text(ident), platform='ios', port=0)])
        window.settings_store = SimpleNamespace(current=lambda: raw)
        window._pair_mobile = Mock()
        window.controller = SimpleNamespace(file_peers=lambda: [(ident, 'Synthetic')], file_transfers=Mock())
        window.files_feedback = Mock()
        with self.assertRaisesRegex(ValueError, 'Pair a phone once'):
            window._offer_file_paths(['synthetic.txt'], ident)
        window._pair_mobile.assert_called_once_with()
        window.controller.file_transfers.offer.assert_not_called()
        raw['peers'][0].update(platform='windows', port=9876)
        window._offer_file_paths(['synthetic.txt'], ident)
        window.controller.file_transfers.offer.assert_called_once_with(ident, ['synthetic.txt'])

    def test_page_leave_capability_leave_and_window_close_cancel_phone_session(self):
        cls = load_methods('mac_app/kvm_bridge_app.py', 'ControlWindow', ['_deactivate_capability'], {})
        window = cls()
        window.pages = {'mobile': object()}
        window.mobile_workbench = Mock()
        window._deactivate_capability('mobile', 'phone-connection')
        window.mobile_workbench.cancel_pairing_codes.assert_called_once_with()
        cls = load_methods('mac_app/mobile_page.py', 'MobilePage', ['deactivate'], {})
        page = cls()
        page.pairing = Mock()
        page.pairing_service = Mock()
        page._retained = {}
        page._refresh_pairing_cards = Mock()
        page.deactivate()
        page.pairing.cancel.assert_called_once_with(page.pairing_service)
        self.assertFalse(page.pairing.opened)

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_inactive_saved_phone_remains_selectable_without_sending(self):
        cls = load_methods('mac_app/kvm_bridge_app.py', 'ControlWindow', ['_mobile_peers'], {'protocol': protocol, 'peerlist': peerlist})
        window = cls()
        ident = b'x' * 16
        peer = dict(id=protocol.id_text(ident), platform='ios', port=0, in_use=False)
        window.settings_store = SimpleNamespace(current=lambda: {'peers': [peer]})
        server = SimpleNamespace(links=lambda: {ident}, caps_of=lambda _peer: ['phone_layout_v1'])
        window.windows_input = SimpleNamespace(server=server)
        self.assertEqual(window._mobile_peers(), [dict(peer, connected=False, caps=[])])


if __name__ == '__main__':
    unittest.main()
