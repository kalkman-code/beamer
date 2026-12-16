"""Qt onboarding decisions exercised without loading Qt or real settings."""
import unittest
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import feature_flags, pairing, protocol
from core.tests.app_methods import load_methods


def mobile_settings(paired=False):
    peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "android", 0,
                              pairing._b64(bytes([2]) * 32), "", 1)
    return {"mobile_ever_paired": paired, "peers": [peer] if paired else [],
            "machine_id": protocol.id_text(bytes([1]) * 16)}


@patch.object(feature_flags, "PHONE_FEATURES", True)
class OnboardingDispatchTests(unittest.TestCase):
    def app(self, unlocked=False):
        config = SimpleNamespace(load_settings=lambda _path: mobile_settings(unlocked),
                                 SettingsFileError=ValueError)
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                           ["_mobile_unlocked", "set_phone_zone", "_phone_zone_offer"],
                           {"app_config": config})
        app = cls()
        app.config_path = "synthetic-only"
        app._window_settings = lambda: config.load_settings(app.config_path)
        app._config = SimpleNamespace(phone_zone={"enabled": False})
        app.files = SimpleNamespace(offer=Mock())
        app._pair_mobile = Mock()
        app._file_peer_caps = lambda: {b"phone": {"files_v1"}}
        app._phone_zone_peers = lambda: [{"id": b"phone", "platform": "ios", "port": 0,
                                         "connected": True, "caps": {"files_v1"}}]
        app._phone_zone_allowed = lambda: True
        return app

    def test_unlock_is_read_from_durable_settings_each_time(self):
        app = self.app()
        self.assertFalse(app._mobile_unlocked())
        app._mobile_unlocked.__func__.__globals__["app_config"].load_settings = lambda _: mobile_settings(True)
        self.assertTrue(app._mobile_unlocked())

    def test_unreadable_settings_do_not_grant_onboarding(self):
        app = self.app(True)
        def unavailable(_):
            raise OSError('synthetic read failure')
        app._mobile_unlocked.__func__.__globals__['app_config'].load_settings = unavailable
        self.assertFalse(app._mobile_unlocked())

    def test_watcher_snapshot_avoids_idle_reads_and_sees_durable_unlock(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2]) as directory:
            path = Path(directory) / 'settings.json'
            path.write_text('{}')
            config = SimpleNamespace(SETTINGS_LOCK=threading.RLock(), SettingsFileError=ValueError,
                                     legacy_config_path=lambda p: p.with_suffix('.ini'),
                                     load_settings=Mock(return_value=mobile_settings(False)))
            cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                               ['_mobile_unlocked', '_window_settings'],
                               {'app_config': config, 'ConfigError': ValueError})
            app = cls()
            app.config_path = path
            for _ in range(8):
                self.assertFalse(app._mobile_unlocked())
            config.load_settings.assert_called_once_with(path)
            path.write_text('{"mobile_ever_paired": true}')
            config.load_settings.return_value = mobile_settings(True)
            app._window_settings(force=True)
            self.assertTrue(app._mobile_unlocked())
            self.assertEqual(config.load_settings.call_count, 2)
            self.assertTrue(app._mobile_unlocked())
            self.assertEqual(config.load_settings.call_count, 2)

    def test_unreadable_replacement_does_not_use_a_previously_unlocked_snapshot(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2]) as directory:
            path = Path(directory) / 'settings.json'
            path.write_text('{}')
            config = SimpleNamespace(SETTINGS_LOCK=threading.RLock(), SettingsFileError=ValueError,
                                     legacy_config_path=lambda p: p.with_suffix('.ini'),
                                     load_settings=Mock(return_value=mobile_settings(True)))
            cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                               ['_mobile_unlocked', '_window_settings'],
                               {'app_config': config, 'ConfigError': ValueError})
            app = cls()
            app.config_path = path
            self.assertTrue(app._mobile_unlocked())
            path.write_text('unreadable replacement')
            config.load_settings.side_effect = OSError('synthetic read refusal')
            app._window_settings(force=True)
            self.assertFalse(app._mobile_unlocked())

    def test_unreadable_first_snapshot_keeps_mobile_locked_and_recovers_after_replacement(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2]) as directory:
            path = Path(directory) / 'settings.json'
            path.write_text('unreadable settings')
            config = SimpleNamespace(SETTINGS_LOCK=threading.RLock(), SettingsFileError=ValueError,
                                     legacy_config_path=lambda p: p.with_suffix('.ini'),
                                     load_settings=Mock(side_effect=OSError('synthetic read refusal')))
            cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                               ['_mobile_unlocked', '_window_settings'],
                               {'app_config': config, 'ConfigError': ValueError})
            app = cls()
            app.config_path = path
            self.assertEqual(app._window_settings(), {})
            self.assertTrue(app._window_settings_stale)
            self.assertFalse(app._mobile_unlocked())
            path.write_text('{"mobile_ever_paired": true}')
            config.load_settings.side_effect = None
            config.load_settings.return_value = mobile_settings(True)
            app._window_settings(force=True)
            self.assertFalse(app._window_settings_stale)
            self.assertTrue(app._mobile_unlocked())

    def test_disabled_phone_feature_cannot_unlock_or_start_pairing(self):
        app = self.app(True)
        pairing = PairingSessionTests().app()
        with patch.object(feature_flags, "PHONE_FEATURES", False):
            self.assertFalse(app._mobile_unlocked())
            pairing._pair_mobile()
        pairing.pairing.begin_pairing.assert_not_called()

    def test_trust_changes_show_phones_and_cancel_only_after_trust_is_lost(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           ['_refresh_mobile_connection_order'], {})
        app = cls()
        app.phone_machines = Mock()
        app.mobile_page = SimpleNamespace(pair_button=Mock())
        app.mobile_access_page = Mock()
        app.mobile_access_page._paired = False
        app._window_settings = Mock()
        app._close_phone_pairing = Mock()
        app._set_inspector_source = Mock()
        app._page = 'mobile'
        app._pairing_open = False
        app._pairing_owner = 'computer'
        app._mobile_unlocked = lambda: False
        app._refresh_mobile_connection_order()
        app.mobile_access_page.refresh.assert_called_once()
        app.phone_machines.setVisible.assert_called_with(False)
        app._close_phone_pairing.assert_not_called()
        app._mobile_unlocked = lambda: True
        app._refresh_mobile_connection_order()
        app.phone_machines.setVisible.assert_called_with(True)
        app.mobile_page.pair_button.setText.assert_called_with('Pair another phone')
        app.mobile_access_page._paired = True
        app._mobile_unlocked = lambda: False
        app._refresh_mobile_connection_order()
        app._close_phone_pairing.assert_called_once_with()

    def test_phone_zone_cannot_persist_or_send_before_pairing(self):
        app = self.app()
        self.assertFalse(app.set_phone_zone(enabled=True))
        self.assertEqual(app._config.phone_zone, {"enabled": False})
        with self.assertRaises(RuntimeError):
            app._phone_zone_offer(b"phone", ["synthetic.txt"])
        app.files.offer.assert_not_called()

    def test_flag_alone_cannot_send_to_offline_or_untrusted_destination(self):
        app = self.app(True)
        app._phone_zone_peers = lambda: []
        with self.assertRaises(RuntimeError):
            app._phone_zone_offer(b"phone", ["synthetic.txt"])
        app.files.offer.assert_not_called()

    def test_mobile_command_dispatch_blocks_all_mutations_but_pair(self):
        cls = load_methods("win_app/mobile_page.py", "MobilePage", ["_call"], {})
        page = cls()
        page._pair_callback = None
        page._has_paired = lambda: False
        page.controller = Mock()
        page.refresh = Mock()
        for name in ("apply", "undo", "cancel", "cancel_queued", "action", "edit", "select_device",
                     "select_screen", "select_profile", "set_preview"):
            with self.subTest(name=name):
                self.assertFalse(page._call(name))
                getattr(page.controller, name).assert_not_called()
        self.assertTrue(page._call("pair"))
        page.controller.pair.assert_called_once()

    def test_zone_adapter_rechecks_gate_for_drop_and_recipient_dispatch(self):
        cls = load_methods("win_app/phone_zone_qt.py", "PhoneZoneQt", ["allowed"], {})
        adapter = cls()
        adapter.app = SimpleNamespace(_mobile_unlocked=lambda: False,
                                      phone_zone_config=lambda: {"enabled": True},
                                      _phone_zone_allowed=lambda: True)
        self.assertFalse(adapter.allowed())

    def test_files_direct_offer_blocks_phone_but_keeps_desktop_send(self):
        cls = load_methods("win_app/files_view.py", "FilesPage", ["offer"], {})
        page = cls()
        page.peer = SimpleNamespace(currentData=lambda: '01')
        page.phone_allowed = lambda: False
        page._phone_target = lambda: True
        page.send_note = Mock()
        page.service = Mock()
        page.regular_files_only = lambda _: False
        page.offer(['synthetic.txt'])
        page.service.offer.assert_not_called()
        page._phone_target = lambda: False
        page.offer(['synthetic.txt'])
        page.service.offer.assert_called_once_with(b'\x01', ['synthetic.txt'], regular_files_only=False)

    def test_existing_transfer_cancellation_keeps_its_transport(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_send_file_to"], {})
        app = cls()
        app._mobile_file_allowed = lambda _: False
        app._file_peer_caps = lambda: {b'phone': {'files_v1'}}
        app.sender = SimpleNamespace(peers_up=lambda: [], links=None)
        app.server = SimpleNamespace(links=lambda: [b'phone'], caps_of=lambda _: {'files_v1'}, send=Mock(return_value=True))
        self.assertFalse(app._send_file_to(b'phone', {'data': {'kind': 'offer'}}))
        cancel = {'data': {'kind': 'cancel'}}
        self.assertTrue(app._send_file_to(b'phone', cancel))
        app.server.send.assert_called_once_with(b'phone', cancel)

    def test_status_distinguishes_offline_connected_and_removed(self):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_mobile_status"], {"N_": lambda s: s})
        app = cls()
        app._mobile_unlocked = lambda: True
        peers = [{'id': 'p', 'platform': 'ios', 'port': 0, 'connected': False}]
        app._mobile_peers = lambda: peers
        self.assertEqual(app._mobile_status(), 'Paired · offline')
        peers[0]['connected'] = True
        self.assertEqual(app._mobile_status(), 'Paired')
        peers[:] = []
        self.assertEqual(app._mobile_status(), 'Pair a phone to use this')
        app._mobile_unlocked = lambda: False
        self.assertEqual(app._mobile_status(), 'Not paired')


@patch.object(feature_flags, "PHONE_FEATURES", True)
@patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
class PairingSessionTests(unittest.TestCase):
    def test_qr_hold_is_independent_of_mobile(self):
        app = self.app()
        with patch.object(feature_flags, "PAIRING_QR_VISIBLE", False):
            app._pair_mobile()
            app._refresh_phone_codes()
        app.pairing.begin_pairing.assert_not_called()
        app.pairing.qr_text.assert_not_called()
        self.assertIsNone(app.pocket_pairing.set_offer.call_args.args[0])

    def test_one_sided_forget_explains_recovery(self):
        for outcome in ("known", "known_there"):
            app = self.app()
            app.pairing.code = None
            app.pairing.outcome = outcome
            app._refresh_phone_codes()
            self.assertIn("both devices", app.pocket_pairing.set_offer.call_args.args[-1])

    def app(self):
        error = type('PairingError', (Exception,), {})
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                           ['_pair_mobile', '_refresh_phone_offer', '_refresh_phone_codes', '_close_phone_pairing'],
                           {'pairing': SimpleNamespace(PairingError=error)})
        app = cls()
        app._pairing_open = False
        app._page = 'mobile'
        app._pairing_owner = 'computer'
        app.pairing = SimpleNamespace(error=None, code='123456', seconds_left=60, outcome=None,
                                      begin_pairing=Mock(), cancel_pairing=Mock(), cancel_nearby=Mock(),
                                      qr_text=Mock(return_value='synthetic offer'))
        app._select_page = Mock()
        app.mobile_page = Mock()
        app.pocket_pairing = Mock()
        app.sheet = Mock()
        app.machines = Mock()
        app._pairing_address = lambda: '192.0.2.1'
        app._hide_addresses = lambda: False
        app._mobile_unlocked = lambda: True
        app._refresh_pairing = app._refresh_phone_codes
        app._cancel_nearby = app.pairing.cancel_nearby
        app._cancel_code = app.pairing.cancel_pairing
        return app

    def test_entry_starts_one_session_shared_by_every_pair_route(self):
        app = self.app()
        app._pair_mobile()
        app._pair_mobile()
        for _ in range(3):
            app._refresh_phone_codes()
        app.pairing.begin_pairing.assert_called_once()
        app.pocket_pairing.set_offer.assert_called_with('synthetic offer', 60, '123456', '192.0.2.1', '')

    def test_expiry_failed_attempt_and_cancel_never_renew_on_render(self):
        for outcome in ('expired', 'failed', 'known', 'cancelled'):
            with self.subTest(outcome=outcome):
                app = self.app()
                app._pair_mobile()
                app.pairing.code = None
                app.pairing.outcome = outcome
                app._refresh_phone_codes()
                self.assertIsNone(app.pocket_pairing.set_offer.call_args.args[0])
                app.pairing.begin_pairing.assert_called_once()

    def test_explicit_refresh_replaces_offer_and_cancel_invalidates_it(self):
        app = self.app()
        app._pair_mobile()
        app._refresh_phone_offer()
        self.assertEqual(app.pairing.begin_pairing.call_count, 2)
        app._close_phone_pairing()
        self.assertFalse(app._pairing_open)
        app.pocket_pairing.set_offer.assert_called_with(None)

    def test_hide_addresses_never_passes_live_payload_or_address_to_cards(self):
        app = self.app()
        app._hide_addresses = lambda: True
        app._pair_mobile()
        app.pairing.qr_text.assert_not_called()
        self.assertIsNone(app.pocket_pairing.set_offer.call_args.args[0])
        self.assertEqual(app.pocket_pairing.set_offer.call_args.args[3], '')

    def test_unavailable_service_keeps_signup_and_does_not_start(self):
        app = self.app()
        app.pairing.error = 'synthetic failure'
        app._pair_mobile()
        app.pairing.begin_pairing.assert_not_called()
        self.assertIsNone(app.pocket_pairing.set_offer.call_args.args[0])
        app._refresh_phone_codes()
        self.assertIsNone(app.pocket_pairing.set_offer.call_args.args[0])
        call = app.pocket_pairing.set_offer.call_args
        self.assertIn('unavailable', call.kwargs.get('note', call.args[4] if len(call.args) > 4 else ''))


if __name__ == "__main__":
    unittest.main()
