import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from core import protocol, secure_desktop
from core.secure_grants import Grant, Pair, ServiceGrantPolicy, approve, revoke
from core.tests.responder_harness import (
    B, C, HERE, TOKENS, FakeDesktop, FakeInjector, Initiator, entry, silent_close, token, wait_for,
)
from core.tests.test_secure_desktop import payload, source


DRIVER = protocol.id_text(B)
OTHER = protocol.id_text(C)
PC = protocol.id_text(HERE)
PATH = Path.cwd() / "synthetic-settings.json"


class GrantTests(unittest.TestCase):
    def setUp(self):
        self.settings = source()
        self.settings["peers"].append(entry(C, "Other"))
        self.before = copy.deepcopy(self.settings)
        self.pair = Pair.at_pc(self.settings, DRIVER)
        self.first = Grant.issue(self.pair)
        self.second = Grant.issue(Pair.at_pc(self.settings, OTHER))
        self.snapshot = self.approve(None, self.first)

    def approve(self, previous, grant):
        return approve(previous, self.settings, PATH, "PC", grant)

    def policy(self, snapshot):
        return ServiceGrantPolicy(snapshot, lambda: self.settings, app_version="test")

    def test_target_and_driver_select_the_same_pair(self):
        for platform in ("macos", "windows", "linux"):
            with self.subTest(platform=platform):
                self.settings["peers"][0]["platform"] = platform
                driver = Pair.at_driver({"id": B, "platform": platform},
                                        entry(HERE, "PC", token=TOKENS[B], platform="windows"))
                self.assertEqual(driver, Pair.at_pc(self.settings, DRIVER))
                self.assertNotIn(TOKENS[B].encode(), driver.context())
                self.assertNotEqual(driver.context(), self.second.pair.context())

    def test_service_keys_do_not_enter_settings_or_copy_the_pairing(self):
        both = self.approve(self.snapshot, self.second)
        self.assertEqual(self.settings, self.before)
        self.assertNotEqual(self.first.token, self.second.token)
        self.assertNotIn(self.first.token, repr(self.first))
        self.assertNotIn(repr(self.first.key), repr(self.first))
        for grant in (self.first, self.second):
            self.assertNotIn(grant.token, json.dumps(self.settings))
        for key in TOKENS.values():
            self.assertNotIn(key, json.dumps(both))
        policy = self.policy(json.loads(json.dumps(both)))
        self.assertTrue(policy.permits(B, protocol.key_id(self.first.token), "macos"))
        self.assertFalse(policy.permits(C, protocol.key_id(self.first.token), "macos"))
        self.assertFalse(policy.permits(B, protocol.key_id(self.first.token), "windows"))
        self.assertFalse(policy.permits(B, protocol.key_id(TOKENS[B]), "macos"))

    def test_reapproval_replaces_only_one_key_and_revoke_needs_no_settings(self):
        both = self.approve(self.snapshot, self.second)
        original = copy.deepcopy(both)
        replacement = Grant.issue(self.pair)
        self.settings["peers"][1]["token"] = token(140)
        renewed = self.approve(both, replacement)
        self.assertEqual(original, both)
        self.assertIn(both["peers"][1], renewed["peers"])
        policy = self.policy(renewed)
        self.assertFalse(policy.permits(B, protocol.key_id(self.first.token), "macos"))
        self.assertTrue(policy.permits(B, protocol.key_id(replacement.token), "macos"))
        self.assertFalse(policy.permits(C, protocol.key_id(self.second.token), "macos"))
        self.settings = None
        remaining = revoke(renewed, DRIVER)
        self.assertEqual(remaining["peers"], [original["peers"][1]])
        self.assertIsNone(revoke(remaining, OTHER))
        with self.assertRaises(ValueError):
            revoke(remaining, DRIVER)

    def test_malformed_mixed_or_shared_keys_are_rejected(self):
        both = self.approve(self.snapshot, self.second)
        with self.assertRaises(ValueError):
            secure_desktop.GrantPolicy(both, source, app_version="old")
        with self.assertRaises(ValueError):
            self.policy(payload())
        with self.assertRaises(ValueError):
            self.approve(payload(), self.first)
        for mutate in (
            lambda s: s.update(version=2.0),
            lambda s: s.update(version=3),
            lambda s: s.update(peers=[]),
            lambda s: s["peers"][0].update(token=TOKENS[B]),
            lambda s: s["peers"][0].update(service_key=TOKENS[B]),
            lambda s: s["peers"][0].update(service_key=TOKENS[C]),
            lambda s: s["peers"][0].update(service_key=self.second.token),
            lambda s: s["peers"][0].update(service_key=protocol.id_text(bytes(32))),
            lambda s: s["peers"][0].update(service_key="bad"),
            lambda s: s["peers"][0].update(pairing_id=self.second.pair.pairing_id),
            lambda s: s["peers"][0].update(pairing_id="bad"),
            lambda s: s["peers"][0].update(id=PC),
            lambda s: s["peers"][0].update(id=OTHER),
            lambda s: s["peers"][0].update(platform="ios"),
            lambda s: s["peers"][0].update(allow_sign_in=True),
        ):
            broken = copy.deepcopy(both)
            mutate(broken)
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                self.policy(broken)

    def test_rejected_approval_cannot_move_or_reuse_a_grant(self):
        with self.assertRaises(ValueError):
            self.approve(self.snapshot, self.first)
        with self.assertRaises(ValueError):
            approve(self.snapshot, self.settings, PATH.with_name("another"), "PC", self.second)
        with self.assertRaises(ValueError):
            Grant(self.pair, bytes(range(1, 33)))
        with self.assertRaises(ValueError):
            self.approve(None, Grant(self.pair, bytes(range(2, 34))))
        for key in (b"", b"short", bytes(32), self.first.token):
            with self.assertRaises(ValueError):
                Grant(self.pair, key)

    def test_user_settings_cannot_add_renew_or_redirect_authority(self):
        policy = self.policy(self.snapshot)
        self.settings["peers"][0]["service_key"] = TOKENS[C]
        self.assertEqual([p["token"] for p in policy.peers()], [self.first.token])
        for mutate in (
            lambda s: s.update(machine_id=OTHER),
            lambda s: s["peers"].pop(0),
            lambda s: s["peers"].append(s["peers"][0].copy()),
            lambda s: s["peers"][0].update(allow_drive=False),
            lambda s: s["peers"][0].update(in_use=False),
            lambda s: s["peers"][0].update(platform="linux"),
            lambda s: s["peers"][0].update(from_1_4=True),
            lambda s: s["peers"][0].update(token=token(140)),
            lambda s: s["peers"][1].update(token=TOKENS[B]),
        ):
            self.settings = copy.deepcopy(self.before)
            mutate(self.settings)
            with self.subTest(mutation=mutate):
                self.assertEqual(policy.peers(), [])
                with self.assertRaises(ValueError):
                    self.approve(None, self.first)

    def test_only_the_new_key_reaches_input_and_forget_releases_a_held_key(self):
        self.enterContext(mock.patch.object(secure_desktop, "_remote_source", return_value=True))
        injector = FakeInjector()
        receiver = secure_desktop.create_receiver(
            self.policy(self.snapshot), injector=injector, desktop=FakeDesktop(),
            available=lambda: True, status_callback=lambda *_: None)
        receiver.start(0)
        self.addCleanup(receiver.stop)
        self.assertTrue(wait_for(lambda: receiver.listening_port is not None))
        machine = SimpleNamespace(port=receiver.listening_port)
        for key in (self.settings["peers"][0]["token"], self.second.token):
            denied = Initiator(machine, B, key=key)
            self.addCleanup(denied.close)
            self.assertTrue(silent_close(denied.sock))
        self.assertEqual(injector.seen(), [])
        link = Initiator(machine, B, key=self.first.token)
        self.addCleanup(link.close)
        self.assertTrue(link.handshake()["accepts"])
        route = link.take()
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        self.assertIsNotNone(link.acked(link.key("keydown", "shift")))
        self.assertIn(("key", "shift", True), injector.seen())
        self.settings["peers"].pop(0)
        receiver.peers_changed()
        self.assertTrue(link.closed.wait(2))
        self.assertTrue(wait_for(lambda: ("key", "shift", False) in injector.seen()))
        self.assertIsNone(receiver.owner)
