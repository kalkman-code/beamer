"""Shared HTTPS envelope and first-pairing persistence contract; no native imports."""

import base64
import copy
import json
from pathlib import Path
import traceback
import unittest
from unittest import mock

from core import crossing_state, design_presets, feature_flags, pairing, peerlist, profiles, protocol, settings_sync
from core.tests.test_pairing_v3 import Rig, other_code
from core.tests.test_pairing_service import Machine, PC_ID


VECTORS = json.loads(Path(__file__).with_name("pocket_pairing_vectors.json").read_text())


def phone():
    return pairing.peer_entry(bytes(range(1, 17)), "Synthetic phone", "ios", 0,
                              base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("="),
                              "192.0.2.10", 100)


class EnvelopeTests(unittest.TestCase):
    def test_shared_valid_vectors(self):
        for vector in VECTORS["valid"]:
            with self.subTest(vector=vector["id"]):
                self.assertEqual(pairing.read_qr(vector["text"]), dict(
                    host=vector["host"], port=vector["port"], code=vector["code"],
                    secret=bytes.fromhex(vector["secret_hex"])))

    def test_shared_rejected_vectors(self):
        for vector in VECTORS["invalid"]:
            with self.subTest(vector=vector["id"]):
                with self.assertRaises(pairing.PairingError) as caught:
                    pairing.read_qr(vector["text"])
                self.assertEqual(str(caught.exception), "bad_qr")

    def test_both_platform_codes_wrap_the_same_unchanged_offer(self):
        inner = VECTORS["valid"][0]["text"]
        for platform, vector in zip(("ios", "android"), VECTORS["valid"][1:]):
            self.assertEqual(pairing.pocket_qr_text(inner, platform), vector["text"])
        with self.assertRaises(pairing.PairingError):
            pairing.pocket_qr_text(inner, "other")

    def test_encoder_refuses_nested_or_invalid_offers(self):
        for text in (VECTORS["valid"][1]["text"], "invalid", None):
            with self.subTest(text=text):
                with self.assertRaises(pairing.PairingError):
                    pairing.pocket_qr_text(text, "ios")

    def test_both_codes_consume_the_same_host_session_and_retry_is_idempotent(self):
        rig = Rig()
        rig.begin()
        inner = pairing.qr_text("192.0.2.10", 24821, rig.code, rig.host.qr_secret)
        offers = [pairing.read_qr(pairing.pocket_qr_text(inner, p)) for p in ("ios", "android")]
        self.assertEqual(offers[0], offers[1])
        replay = rig.client(qr_secret=offers[1]["secret"]).start()
        client, start, answer, confirm, done, token = rig.exchange(rig.client(
            code=offers[0]["code"], qr_secret=offers[0]["secret"], platform="ios", port=0))
        self.assertTrue(done["ok"])
        self.assertFalse(rig.host.active)
        self.assertEqual(rig.host.handle(confirm, "192.0.2.5"), done)
        self.assertEqual(len(rig.host_book.stored), 1)
        self.assertFalse(rig.host.handle(replay, "192.0.2.11")["ok"])


class PocketServiceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True))
        gate = mock.patch.object(feature_flags, "PHONE_FEATURES", True)
        gate.start()
        self.addCleanup(gate.stop)

    def test_mobile_without_qr_cannot_export_a_live_offer(self):
        host = Machine(self, "Desktop", PC_ID, "windows")
        host.service.begin_pairing()
        with mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", False):
            self.assertEqual(host.service.pocket_qr_texts("127.0.0.1"), {})

    def test_one_sided_removal_never_silently_replaces_trust(self):
        for platform, forget_phone in (("ios", True), ("android", False)):
            with self.subTest(platform=platform):
                host = Machine(self, "Desktop", PC_ID, "windows")
                phone = Machine(self, "Phone", bytes(range(1, 17)), platform)
                phone.service.port_getter = lambda: 0

                def scan():
                    host.service.cancel_pairing()
                    host.service.begin_pairing()
                    phone.service.pair_by_qr(host.service.pocket_qr_texts("127.0.0.1")[platform])

                scan()
                old = host.book.entries[0]["token"]
                host.book.entries[0]["linked"] = True
                phone.book.entries[0]["linked"] = True
                removed, retained = (phone, host) if forget_phone else (host, phone)
                removed.book.entries.clear()
                with self.assertRaises(pairing.PairingError):
                    scan()
                self.assertFalse(removed.book.entries)
                self.assertTrue(retained.book.entries[0]["token"] == old)
                if forget_phone:
                    self.assertEqual(host.service.outcome, "known")
                retained.book.entries.clear()
                scan()
                self.assertTrue(host.book.entries[0]["token"] != old)
                self.assertTrue(host.book.entries[0]["token"] == phone.book.entries[0]["token"])

    def test_requester_save_failure_diagnostics_do_not_include_offer_or_token(self):
        host = Machine(self, "Synthetic desktop", PC_ID, "windows")
        requester = Machine(self, "Synthetic phone", bytes(range(1, 17)), "ios")
        host.service.begin_pairing()
        url = host.service.pocket_qr_texts("127.0.0.1")["ios"]
        private = []
        def fail(entry, replaced):
            private.append(entry["token"])
            raise OSError(url + " " + entry["token"])
        requester.service.store = fail
        with self.assertRaises(pairing.PairingError) as caught:
            requester.service.pair_by_qr(url)
        diagnostic = "".join(traceback.format_exception(caught.exception))
        self.assertNotIn(url, diagnostic)
        self.assertNotIn(private[0], diagnostic)

    def test_render_does_not_renew_offer_and_cancel_or_expiry_returns_signup_only(self):
        host = Machine(self, "Synthetic desktop", PC_ID, "windows")
        service = host.service
        self.assertEqual(service.pocket_qr_texts("127.0.0.1"), pairing.POCKET_URLS)
        code = service.begin_pairing()
        deadline = service.host.expires_at
        codes = service.pocket_qr_texts("127.0.0.1")
        self.assertEqual(codes, service.pocket_qr_texts("127.0.0.1"))
        self.assertEqual(service.host.expires_at, deadline)
        self.assertEqual({pairing.read_qr(value)["code"] for value in codes.values()}, {code})
        service.cancel_pairing()
        self.assertEqual(service.pocket_qr_texts("127.0.0.1"), pairing.POCKET_URLS)
        service.begin_pairing()
        service.host.clock = lambda: service.host.expires_at + 1
        self.assertEqual(service.pocket_qr_texts("127.0.0.1"), pairing.POCKET_URLS)

    def test_https_scan_uses_local_authenticated_tcp_and_persists_both_tokens(self):
        for platform in ("ios", "android"):
            with self.subTest(platform=platform):
                host = Machine(self, "Synthetic desktop", PC_ID, "windows")
                phone_service = Machine(self, "Synthetic phone", bytes(range(1, 17)), "ios")
                phone_service.service.port_getter = lambda: 0
                host.service.begin_pairing()
                url = host.service.pocket_qr_texts("127.0.0.1")[platform]
                with mock.patch.object(pairing.socket, "getaddrinfo", side_effect=AssertionError("URL lookup")):
                    parsed = pairing.read_qr(url)
                self.assertEqual(parsed["host"], "127.0.0.1")
                phone_service.service.pair_by_qr(url)
                self.assertEqual(len(host.book.entries), 1)
                self.assertEqual(len(phone_service.book.entries), 1)
                self.assertEqual(host.book.entries[0]["token"], phone_service.book.entries[0]["token"])
                self.assertEqual(host.book.entries[0]["port"], 0)
                self.assertEqual(host.service.pocket_qr_texts("127.0.0.1"), pairing.POCKET_URLS)


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        gate = mock.patch.object(feature_flags, "PHONE_FEATURES", True)
        gate.start()
        self.addCleanup(gate.stop)

    def test_fresh_and_desktop_only_are_false(self):
        for peers in ([], [dict(phone(), platform="windows", port=24820)]):
            settings = dict(peers=peers)
            peerlist.normalise_phones(settings)
            self.assertIs(settings.get("mobile_ever_paired"), False)

    def test_valid_saved_phone_backfills_even_when_offline_or_disabled(self):
        for platform in ("ios", "android"):
            settings = dict(peers=[dict(phone(), platform=platform, in_use=False, connected=False)])
            peerlist.normalise_phones(settings)
            self.assertIs(settings.get("mobile_ever_paired"), True)

    def test_malformed_peer_or_flag_does_not_grant_onboarding(self):
        bad_peers = [dict(phone(), token="invalid"), dict(phone(), id="invalid"),
                     dict(phone(), platform="linux"), dict(phone(), port=False),
                     dict(phone(), port=1), dict(phone(), from_1_4=True), dict(phone(), platform=[]),
                     dict(phone(), id=protocol.id_text(bytes(16)))]
        for entry in bad_peers:
            for flag in (False, 1, "true", None):
                settings = dict(peers=[entry], mobile_ever_paired=flag)
                peerlist.normalise_phones(settings)
                self.assertIs(settings.get("mobile_ever_paired"), False)

    def test_success_marks_flag_in_peer_transaction_and_last_unpair_locks_after_restart(self):
        settings = dict(peers=[], zones=[])
        peerlist.add_peer(settings, phone())
        self.assertIs(settings.get("mobile_ever_paired"), True)
        restarted = json.loads(json.dumps(settings))
        peerlist.normalise_phones(restarted)
        self.assertIs(restarted.get("mobile_ever_paired"), True)
        peerlist.remove_peer(settings, phone()["token"])
        self.assertIs(settings.get("mobile_ever_paired"), False)
        restarted = json.loads(json.dumps(settings))
        peerlist.normalise_phones(restarted)
        self.assertIs(restarted.get("mobile_ever_paired"), False)
        self.assertEqual(restarted["peers"], [])

    def test_sync_and_design_profile_import_cannot_export_or_grant_the_flag(self):
        local = dict(mobile_ever_paired=True)
        exported = settings_sync.message_data(True, 100, local)
        self.assertNotIn("mobile_ever_paired", json.dumps(exported))
        hostile = settings_sync.message_data(True, 100, {})
        hostile["crossing"]["mobile_ever_paired"] = True
        accepted = settings_sync.read(hostile, (), now=100)
        self.assertNotIn("mobile_ever_paired", json.dumps(accepted))
        preset = design_presets.from_settings(local, "Synthetic", palette=["#112233", "#445566"])
        self.assertNotIn("mobile_ever_paired", json.dumps(preset))
        for flag in (False, True):
            result, _ = design_presets.apply(preset, dict(mobile_ever_paired=flag))
            self.assertIs(result["mobile_ever_paired"], flag)
        hostile_preset = dict(preset, mobile_ever_paired=True)
        with self.assertRaises(ValueError):
            design_presets.apply(hostile_preset, dict(mobile_ever_paired=False))

    def test_save_exception_cannot_disclose_offer_or_token_in_log(self):
        rig = Rig()
        rig.begin()
        payload = pairing.qr_text("192.0.2.10", 24821, rig.code, rig.host.qr_secret)
        def fail(entry, replaced):
            raise OSError(payload + " " + entry["token"])
        rig.host.store = fail
        with self.assertLogs("Beamer", level="WARNING") as captured:
            with self.assertRaises(pairing.PairingError):
                rig.exchange(rig.client(platform="ios", port=0))
        self.assertNotIn(payload, " ".join(captured.output))
        self.assertNotIn("beamer://", " ".join(captured.output))

    def test_replayed_transcript_cannot_unlock_a_fresh_session(self):
        original = Rig()
        original.begin()
        _, start, _, confirm, _, _ = original.exchange(original.client(platform="ios", port=0))
        rig = Rig()
        settings = dict(peers=[], zones=[], mobile_ever_paired=False)
        rig.host.store = lambda entry, replaced: peerlist.add_peer(settings, entry, replaced)
        rig.begin()
        self.assertFalse(rig.host.handle(confirm, "192.0.2.10")["ok"])
        self.assertFalse(rig.host.handle(start, "192.0.2.10")["ok"])
        self.assertEqual(settings, dict(peers=[], zones=[], mobile_ever_paired=False))

    def test_expiry_during_confirmation_does_not_save_or_unlock(self):
        rig = Rig()
        settings = dict(peers=[], zones=[], mobile_ever_paired=False)
        rig.host.store = lambda entry, replaced: peerlist.add_peer(settings, entry, replaced)
        rig.begin()
        client = rig.client(platform="ios", port=0)
        confirm = client.accept(rig.host.handle(client.start(), "192.0.2.10"))
        rig.clock.advance(60)
        with self.assertRaises(pairing.PairingError):
            client.finish(rig.host.handle(confirm, "192.0.2.10"))
        self.assertEqual(settings, dict(peers=[], zones=[], mobile_ever_paired=False))

    def test_crossing_profile_switch_and_reload_preserve_only_local_history(self):
        from core.tests.test_profiles import raw
        for flag in (False, True):
            settings, _ = profiles.before_load(dict(raw(), mobile_ever_paired=flag), now=100)
            settings, _ = profiles.after_load(settings, platform="mac", now=100)
            previous = set(settings["crossing_desk"]["profiles"])
            saved = crossing_state.new_profile(settings, "Synthetic profile", platform="mac", now=101)["settings"]
            profile, = set(saved["crossing_desk"]["profiles"]) - previous
            saved = crossing_state.switch_profile(saved, profile, platform="mac", now=102)["settings"]
            self.assertEqual(saved["crossing_desk"]["active"]["value"], profile)
            saved, _ = profiles.before_load(json.loads(json.dumps(saved)), now=103)
            self.assertIs(saved.get("mobile_ever_paired"), flag)
            exported = profiles.desk_message(saved)
            self.assertNotIn("mobile_ever_paired", json.dumps(exported))

    def test_unsuccessful_exchange_never_reaches_settings_transaction(self):
        for failure in ("wrong-code", "expired", "cancelled", "save-failed"):
            with self.subTest(failure=failure):
                settings = dict(peers=[], zones=[], mobile_ever_paired=False)
                rig = Rig()
                def save(entry, replaced):
                    candidate = copy.deepcopy(settings)
                    peerlist.add_peer(candidate, entry, replaced)
                    if failure == "save-failed":
                        raise OSError("synthetic save failure")
                    settings.update(candidate)
                rig.host.store = save
                rig.begin()
                client = rig.client(platform="android", port=0,
                                    code=other_code(rig.code) if failure == "wrong-code" else rig.code)
                start = client.start()
                if failure == "expired":
                    rig.clock.advance(60)
                if failure == "cancelled":
                    rig.host.cancel()
                answer = rig.host.handle(start, "192.0.2.10")
                try:
                    confirm = client.accept(answer)
                    done = rig.host.handle(confirm, "192.0.2.10")
                    client.finish(done)
                except pairing.PairingError:
                    pass
                self.assertEqual(settings, dict(peers=[], zones=[], mobile_ever_paired=False))
                if failure == "wrong-code":
                    rig.clock.advance(60)
                self.assertFalse(rig.host.active)


if __name__ == "__main__":
    unittest.main()
