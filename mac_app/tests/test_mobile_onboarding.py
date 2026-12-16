"""Phone pairing presentation follows real trust, expiry and privacy rules."""
import unittest
from unittest import mock

import mobile_onboarding as onboarding
from core import pairing, protocol


class PairingCardsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(onboarding.feature_flags, "PHONE_FEATURES", True))
        self.enterContext(mock.patch.object(onboarding.feature_flags, "PAIRING_QR_VISIBLE", True))
        self.cards = onboarding.PairingCards()
        self.service = mock.Mock(code="123456", seconds_left=31, outcome=None)
        self.service.pocket_qr_texts.return_value = dict(pairing.POCKET_URLS)

    def test_opening_twice_does_not_regenerate_the_live_pairing_code(self):
        self.cards.open(self.service)
        self.cards.open(self.service)
        self.service.begin_pairing.assert_called_once_with()
        self.assertTrue(self.cards.snapshot(self.service)["live"])

    def test_refresh_cancels_the_old_offer_before_creating_a_new_one(self):
        calls = mock.Mock()
        calls.attach_mock(self.service.cancel_pairing, "cancel")
        calls.attach_mock(self.service.begin_pairing, "begin")
        self.cards.open(self.service)
        self.cards.open(self.service, refresh=True)
        self.assertEqual(calls.mock_calls, [mock.call.begin(), mock.call.cancel(), mock.call.begin()])
        self.assertEqual(self.cards.status, "live")

    def test_disabled_feature_never_starts_pairing(self):
        with mock.patch.object(onboarding.feature_flags, "PHONE_FEATURES", False):
            self.cards.open(self.service)
        self.service.begin_pairing.assert_not_called()
        self.assertFalse(self.cards.opened)

    def test_missing_service_and_begin_failure_have_no_live_offer(self):
        self.cards.open(None)
        self.assertEqual(self.cards.snapshot(None)["status"], "unavailable")
        for error in (pairing.PairingError("unavailable"), OSError("socket unavailable")):
            with self.subTest(error=type(error).__name__):
                self.service.begin_pairing.side_effect = error
                self.cards.open(self.service, refresh=True)
                self.assertFalse(self.cards.live)
                self.assertEqual(self.cards.status, "unavailable")
        self.assertEqual(self.service.cancel_pairing.call_count, 2)

    def test_live_qr_and_manual_address_refer_to_the_same_offer(self):
        inner = pairing.qr_text("192.0.2.41", 24820, "123456", bytes(range(pairing.QR_SECRET_BYTES)))
        urls = {platform: pairing.pocket_qr_text(inner, platform) for platform in pairing.POCKET_URLS}
        self.service.pocket_qr_texts.return_value = urls
        self.cards.open(self.service)
        snapshot = self.cards.snapshot(self.service)
        self.assertEqual(snapshot["urls"], urls)
        self.assertEqual(snapshot["manual"], "192.0.2.41 · 24820 · 123456")
        self.assertEqual(snapshot["seconds"], 31)

    def test_address_privacy_uses_static_download_urls_and_never_queries_live_qr(self):
        self.cards.open(self.service)
        snapshot = self.cards.snapshot(self.service, hide_addresses=True)
        self.assertEqual(snapshot["urls"], pairing.POCKET_URLS)
        self.assertEqual(snapshot["manual"], "")
        self.service.pocket_qr_texts.assert_not_called()
        self.assertTrue(snapshot["live"])

    def test_without_a_lan_address_the_manual_code_remains_usable(self):
        self.cards.open(self.service)
        self.assertEqual(self.cards.snapshot(self.service)["manual"], "123456")

    def test_expiry_and_pairing_outcome_stop_advertising_the_offer(self):
        for code, seconds, outcome, expected in ((None, 20, "paired", "paired"),
                                                 ("123456", 0, None, "expired")):
            with self.subTest(expected=expected):
                self.service.code, self.service.seconds_left, self.service.outcome = code, seconds, outcome
                self.cards.open(self.service, refresh=True)
                snapshot = self.cards.snapshot(self.service)
                self.assertEqual(snapshot["status"], expected)
                self.assertEqual(snapshot["seconds"], 0)
                self.assertFalse(snapshot["live"])
                self.assertEqual(snapshot["urls"], pairing.POCKET_URLS)

    def test_bad_live_qr_cancels_the_offer_instead_of_showing_stale_details(self):
        self.service.pocket_qr_texts.side_effect = pairing.PairingError("invalid address")
        self.cards.open(self.service)
        snapshot = self.cards.snapshot(self.service)
        self.assertEqual(snapshot["status"], "unavailable")
        self.assertEqual(snapshot["manual"], "")
        self.assertFalse(snapshot["live"])
        self.service.cancel_pairing.assert_called_once_with()

    def test_cancelling_an_idle_card_does_not_cancel_a_different_pairing_offer(self):
        self.cards.cancel(self.service)
        self.service.cancel_pairing.assert_not_called()
        self.cards.open(self.service)
        self.cards.cancel(self.service)
        self.cards.cancel(self.service)
        self.service.cancel_pairing.assert_called_once_with()
        self.assertEqual(self.cards.snapshot(self.service)["status"], "cancelled")


class MobileAvailabilityTests(unittest.TestCase):
    def test_only_a_current_trusted_phone_unlocks_mobile_controls(self):
        phone = {"id": protocol.id_text(bytes(range(16))), "port": 0, "platform": "ios",
                 "token": protocol.id_text(bytes(range(32))), "in_use": True}
        settings = {"peers": [phone], "machine_id": protocol.id_text(bytes(range(16, 32)))}
        with mock.patch.object(onboarding.feature_flags, "PHONE_FEATURES", True):
            self.assertTrue(onboarding.unlocked(settings))
            self.assertFalse(onboarding.unlocked({**settings, "peers": [{**phone, "from_1_4": True}]}))
            self.assertFalse(onboarding.unlocked({**settings, "peers": []}))
            self.assertFalse(onboarding.unlocked({**settings, "peers": [{**phone, "port": 24820}]}))
        with mock.patch.object(onboarding.feature_flags, "PHONE_FEATURES", False):
            self.assertFalse(onboarding.unlocked(settings))

    def test_device_status_distinguishes_pairing_connectivity_support_and_loading(self):
        self.assertEqual(onboarding.device_status(None), "Pair a phone to use this")
        self.assertEqual(onboarding.device_status({"connected": False}), "Paired · offline")
        self.assertEqual(onboarding.device_status({"connected": True, "supported": False}),
                         "Update Pocket to edit layouts")
        ready = {"connected": True, "supported": True}
        self.assertEqual(onboarding.device_status(ready, loaded=False), "Connected · loading layouts")
        self.assertEqual(onboarding.device_status(ready), "Connected")
