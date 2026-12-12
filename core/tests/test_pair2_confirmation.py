"""Verify short authentication string confirmation with synthetic peers and keys."""

import json
from pathlib import Path
import unittest

from core import pairing
from core.easy_pair import EasyPairWindow
from .test_easy_pair import deterministic, exchange
from .test_easy_pair_service import choose, note, pump, service


class IndependentVectorTests(unittest.TestCase):
    def test_node_reference_matches_both_roles_including_rejected_sample(self):
        fixtures = json.loads(Path(__file__).with_name("easy_pair_vectors.json").read_text(encoding="utf-8"))
        for fixture in fixtures["fixtures"]:
            with self.subTest(fixture=fixture["input"]["name"]):
                inputs, expected = fixture["input"], fixture["expected"]
                windows = []
                for role in ("alice", "bob"):
                    own = inputs[role]
                    values = iter(bytes.fromhex(value) for value in (
                        own["window"], inputs["scalars"][role], own["nonce"]))
                    window = EasyPairWindow(own["name"], bytes.fromhex(own["id"]), own["platform"],
                                            own["port"], clock=lambda: 100, entropy=lambda size: next(values))
                    windows.append(window)
                a, b = windows
                a.select(b.offer("192.0.2.2", 9002))
                b.select(a.offer("192.0.2.1", 9001))
                for role, window in zip(("alice", "bob"), windows):
                    self.assertEqual(window.reveal, expected[role]["reveal"])
                    self.assertEqual(window.messages()[0]["commit"], expected[role]["commitment"])
                    self.assertIsNone(window.sas)
                exchange(a, b)
                for role, window in zip(("alice", "bob"), windows):
                    self.assertEqual(window.sas, expected["sas"])
                    self.assertEqual(window.token, expected["token"])
                    self.assertEqual(window._digest.hex(), expected["transcript_digest"])
                    proof = next(msg for msg in window.messages() if msg["type"] == "easy_proof")
                    self.assertEqual(proof["tag"], expected[role]["proof"])
                    self.assertFalse(window.ready)
                    window.approve(expected["sas"], window.attempt)
                    approval = next(msg for msg in window.messages() if msg["type"] == "easy_approve")
                    self.assertEqual(approval["tag"], expected[role]["approval"])
                self.assertFalse(a.ready or b.ready)
                exchange(a, b)
                self.assertTrue(a.ready and b.ready)


class ConfirmationBoundaryTests(unittest.TestCase):
    def pair(self, a, b):
        a.begin_nearby()
        b.begin_nearby()
        note(a, b, ("192.0.2.2", 9002))
        note(b, a, ("192.0.2.1", 9001))
        choose(a, b)
        pump(a, b)

    def test_discovery_and_unsolicited_sas_do_not_start_pairing(self):
        a, entries, notified = service("Mac", b"a")
        b, _, _ = service("PC", b"b")
        b.begin_nearby()
        note(a, b, ("192.0.2.2", 9002))
        a._receive_nearby({"type": "easy_commit", "from": b._nearby.window,
                           "to": "0" * 32, "commit": pairing._b64(bytes(64))}, ("192.0.2.2", 9002))
        a._tick_nearby(None)
        self.assertEqual(a.nearby_status["state"], "inactive")
        self.assertEqual(entries, [])
        self.assertEqual(notified, [])
        self.assertNotIn("nearby", pairing.decode(a._beacon()))

    def test_capability_stripping_requires_explicit_code_action(self):
        a, entries, _ = service("Mac", b"a")
        b, _, _ = service("PC", b"b")
        self.addCleanup(a.stop)
        a.begin_nearby()
        b.begin_nearby()
        beacon = pairing.decode(b._beacon())
        beacon["pair_modes"] = ["cpace_v3"]
        a._note_beacon(beacon, ("192.0.2.2", 9002))
        a._tick_nearby(None)
        self.assertEqual(a.nearby_status["state"], "searching")
        self.assertEqual(a.nearby_status["peers"], [])
        self.assertIsNone(a.code)
        self.assertEqual(entries, [])
        a.begin_pairing()
        self.assertEqual(len(a.code), 6)
        self.assertEqual(a.nearby_status["state"], "inactive")
        self.assertNotIn("nearby", pairing.decode(a._beacon()))

    def test_split_mitm_remote_approval_cannot_store_without_human_match(self):
        a, ae, an = service("Mac", b"a")
        b, be, bn = service("PC", b"b")
        fake_b, _, _ = service("PC", b"b")
        fake_a, _, _ = service("Mac", b"a")
        # Fixed entropy makes the mismatch deterministic rather than a probabilistic test.
        for instance, label in ((a, b"a"), (b, b"b"), (fake_a, b"fake-a"), (fake_b, b"fake-b")):
            instance._nearby = EasyPairWindow(instance.name, instance.identity, instance.platform, 24800,
                                              entropy=deterministic(label))
        for left, right in ((a, fake_b), (fake_a, b)):
            note(left, right, ("192.0.2.2", 9002))
            note(right, left, ("192.0.2.1", 9001))
            choose(left, right)
            pump(left, right)
        sa, sb = a.nearby_status, b.nearby_status
        self.assertEqual(sa["state"], "confirm")
        self.assertEqual(sb["state"], "confirm")
        self.assertNotEqual(sa["sas"], sb["sas"])
        for attacker in (fake_a, fake_b):
            status = attacker.nearby_status
            attacker.confirm_nearby(status["sas"], status["attempt"])
        pump(a, fake_b)
        pump(fake_a, b)
        self.assertEqual((ae, be, an, bn), ([], [], [], []))
        # Comparing the intended screens causes cancellation, even with valid attacker approvals.
        a.cancel_nearby()
        b.cancel_nearby()
        pump(a, fake_b)
        pump(fake_a, b)
        self.assertEqual((ae, be, an, bn), ([], [], [], []))
        self.assertIsNone(a._nearby.token)
        self.assertIsNone(b._nearby.token)

    def test_mismatch_consumes_attempt_and_remote_restart_does_not_retry(self):
        a, entries, notified = service("Mac", b"a")
        b, _, _ = service("PC", b"b")
        self.pair(a, b)
        status = a.nearby_status
        old_window = a._nearby.window
        wrong = "0000000" if status["sas"] != "0000000" else "9999999"
        with self.assertRaises(pairing.PairingError):
            a.confirm_nearby(wrong, status["attempt"])
        b.begin_nearby()
        note(a, b, ("192.0.2.2", 9002))
        pump(a, b)
        self.assertEqual(a._nearby.window, old_window)
        self.assertEqual(a.nearby_status["state"], "refused")
        self.assertEqual(entries, [])
        self.assertEqual(notified, [])
        self.assertIsNone(a._nearby.token)
        self.assertEqual(a._nearby.messages(), [])

    def test_expired_local_approval_cannot_be_completed_by_delayed_peer(self):
        clock = [100.0]
        a, entries, notified = service("Mac", b"a", lambda: clock[0])
        b, _, _ = service("PC", b"b", lambda: clock[0])
        self.pair(a, b)
        for instance in (a, b):
            status = instance.nearby_status
            instance.confirm_nearby(status["sas"], status["attempt"])
        delayed = next(msg for msg in b._nearby.messages() if msg["type"] == "easy_approve")
        clock[0] = 160.0
        a._receive_nearby(delayed, ("192.0.2.2", 9002))
        self.assertEqual(a.nearby_status["state"], "expired")
        self.assertEqual((entries, notified), ([], []))
        self.assertIsNone(a._nearby.token)

    def test_same_core_exchange_supports_each_desktop_platform_pair(self):
        for left, right in (("macos", "windows"), ("macos", "linux"), ("windows", "linux")):
            with self.subTest(left=left, right=right):
                a = EasyPairWindow("Left", b"a" * 16, left, 24800)
                b = EasyPairWindow("Right", b"b" * 16, right, 24801)
                a.select(b.offer("192.0.2.2", 9002))
                b.select(a.offer("192.0.2.1", 9001))
                exchange(a, b)
                a.approve(a.sas, a.attempt)
                b.approve(b.sas, b.attempt)
                exchange(a, b)
                self.assertTrue(a.ready and b.ready)
                self.assertEqual(a.token, b.token)
