"""The privileged listener's authority boundary, with real v6 loopback frames."""

import copy
import errno
import os
import socket
import struct
import unittest
from types import SimpleNamespace
from unittest import mock

from core import protocol, receiver, return_edge, secure_desktop
from core.tests.responder_harness import (
    B, C, HERE, TOKENS, FakeDesktop, FakeInjector, Initiator, entry,
    silent_close, token, wait_for,
)
from core.tests import made_up_time, waiting


def grant(peer=B, platform="macos", side=None):
    data = {"id": protocol.id_text(peer), "token": TOKENS[peer], "platform": platform,
            "in_use": True, "allow_drive": True}
    if side is not None:
        data["side"] = side
    return data


def payload():
    return {"machine_id": protocol.id_text(HERE), "name": "Secure PC",
            "source_settings": os.path.abspath("synthetic-settings.json"), "peers": [grant()]}


def source():
    return {"machine_id": protocol.id_text(HERE), "peers": [entry(B, "Peer", in_use=True)]}


@made_up_time.each_test
class GrantPolicyTests(unittest.TestCase):
    def setUp(self):
        self.original = payload()
        self.current = source()

    def policy(self):
        return secure_desktop.GrantPolicy(self.original, lambda: self.current, app_version="1.6.0")

    def test_only_the_administrator_snapshot_can_add_a_grant(self):
        policy = self.policy()
        self.current["peers"].append(entry(C, "Unapproved", in_use=True))
        self.assertEqual([p["id"] for p in policy.peers()], [protocol.id_text(B)])
        self.original["peers"].append(grant(C))
        self.original["peers"][0]["token"] = TOKENS[C]
        self.assertEqual(policy.peers(), [grant()])
        result = policy.peers()
        result[0]["allow_drive"] = False
        self.assertEqual(policy.peers(), [grant()])

    def test_removal_rotation_disabling_or_identity_change_revoke(self):
        cases = [
            lambda s: s.update(peers=[]),
            lambda s: s["peers"][0].update(token=token(190)),
            lambda s: s["peers"][0].update(id=protocol.id_text(C)),
            lambda s: s["peers"][0].update(platform="android"),
            lambda s: s["peers"][0].update(in_use=False),
            lambda s: s["peers"][0].update(allow_drive=False),
            lambda s: s["peers"][0].update(in_use=1),
            lambda s: s["peers"][0].update(allow_drive="true"),
            lambda s: s["peers"][0].update(from_1_4=True),
            lambda s: s.update(machine_id=protocol.id_text(C)),
            lambda s: s.update(peers="not a list"),
            lambda s: s["peers"].append(copy.deepcopy(s["peers"][0])),
        ]
        policy = self.policy()
        for mutate in cases:
            with self.subTest(mutate=mutate):
                self.current = source()
                mutate(self.current)
                self.assertEqual(policy.peers(), [])

    def test_unreadable_or_missing_source_fails_closed(self):
        def unreadable():
            raise OSError("synthetic unavailable source")

        self.assertEqual(secure_desktop.GrantPolicy(payload(), unreadable, app_version="1.6.0").peers(), [])
        policy = self.policy()
        for current in (None, [], {}, {"machine_id": protocol.id_text(HERE)}):
            self.current = current
            self.assertEqual(policy.peers(), [])

    def test_old_settings_default_in_use_to_true_but_never_allow_drive(self):
        policy = self.policy()
        self.current["peers"][0].pop("in_use")
        self.assertEqual(policy.peers(), [grant()])
        self.current["peers"][0].pop("allow_drive")
        self.assertEqual(policy.peers(), [])

    def test_input_grants_cannot_acquire_sign_in_authority_fields(self):
        for field, value in (("allow_sign_in", True), ("account_sid", "S-1-5-21-123-1001")):
            for target in ("snapshot", "peer"):
                with self.subTest(field=field, target=target):
                    candidate = payload()
                    record = candidate if target == "snapshot" else candidate["peers"][0]
                    record[field] = value
                    with self.assertRaises(ValueError):
                        secure_desktop.GrantPolicy(candidate, source, app_version="1.6.0")

    def test_bad_snapshot_is_rejected_before_a_listener_can_start(self):
        mutations = [
            lambda p: p.update(machine_id="wrong"),
            lambda p: p.update(source_settings="relative.json"),
            lambda p: p.update(name=""),
            lambda p: p.update(peers=[]),
            lambda p: p["peers"][0].update(platform="ios"),
            lambda p: p["peers"][0].update(platform="android"),
            lambda p: p["peers"][0].update(platform=[]),
            lambda p: p["peers"][0].update(token="typed password"),
            lambda p: p["peers"][0].update(in_use=1),
            lambda p: p["peers"][0].update(allow_drive="true"),
            lambda p: p["peers"][0].update(id=protocol.id_text(HERE)),
            lambda p: p["peers"][0].update(host="peer-controlled"),
            lambda p: p["peers"].append(grant()),
            lambda p: p["peers"].append({**grant(C), "token": TOKENS[B]}),
        ]
        for mutate in mutations:
            broken = payload()
            mutate(broken)
            with self.subTest(snapshot=broken), self.assertRaises(ValueError):
                secure_desktop.GrantPolicy(broken, source, app_version="1.6.0")

    def test_grant_may_carry_optional_return_side_and_rejects_invalid_side(self):
        for side in return_edge.EDGES:
            with self.subTest(side=side):
                candidate = {**payload(), "peers": [grant(side=side)]}
                policy = secure_desktop.GrantPolicy(candidate, lambda: self.current, app_version="1.6.0")
                self.assertEqual(policy.peers(), [grant(side=side)])
        # Live source side overrides the pinned side when valid; empty falls back to the grant side.
        candidate = {**payload(), "peers": [grant(side="left")]}
        policy = secure_desktop.GrantPolicy(candidate, lambda: self.current, app_version="1.6.0")
        self.current["peers"][0]["side"] = "right"
        self.assertEqual(policy.peers()[0]["side"], "right")
        self.current["peers"][0]["side"] = ""
        self.assertEqual(policy.peers()[0]["side"], "left")
        for invalid in ("", "diagonal", 1, None, ["left"]):
            with self.subTest(invalid=invalid):
                broken = payload()
                broken["peers"][0]["side"] = invalid
                with self.assertRaises(ValueError):
                    secure_desktop.GrantPolicy(broken, source, app_version="1.6.0")

    def test_policy_zones_returns_only_validated_zones_for_approved_peers(self):
        b_id, c_id = protocol.id_text(B), protocol.id_text(C)
        self.current["peers"][0]["side"] = "left"
        self.current["peers"].append(entry(C, "Unapproved", in_use=True, side="right"))
        self.current["zones"] = [
            {
                "peer": b_id, "kind": "edge", "side": "left", "display": "0",
                "target_display": "1", "target_side": "right",
                "contact_span": [0.0, 1.0], "target_span": [0.2, 0.8],
                "untrusted": "drop me",
            },
            {"peer": b_id, "kind": "part", "side": "left", "parts": ["middle", "bogus"]},
            {"peer": b_id, "kind": "corner", "corner": "top_left", "edge": "left"},
            {"peer": b_id, "kind": "edge", "off": True},
            {"peer": c_id, "kind": "edge", "side": "right"},
            {"peer": b_id, "kind": "notch"},
            {"peer": b_id, "kind": "edge", "side": "diagonal"},
            {"peer": b_id, "kind": "edge", "contact_span": [0.9, 0.1]},
            {"peer": b_id, "kind": "corner", "corner": "top_left", "edge": "right"},
            "not a dict",
        ]
        policy = self.policy()
        zones = policy.zones()
        self.assertEqual(zones, [
            {
                "peer": b_id, "kind": "edge", "side": "left", "display": "0",
                "target_display": "1", "target_side": "right",
                "contact_span": [0.0, 1.0], "target_span": [0.2, 0.8],
            },
            {"peer": b_id, "kind": "part", "side": "left", "parts": ["middle"]},
            {"peer": b_id, "kind": "corner", "corner": "top_left", "edge": "left"},
            {"peer": b_id, "kind": "edge", "off": True},
        ])
        zones[0]["side"] = "right"
        self.assertEqual(policy.zones()[0]["side"], "left")
        # Malformed zones field falls back to [] without revoking grants.
        self.current["zones"] = "not a list"
        self.assertEqual(policy.zones(), [])
        self.assertEqual(len(policy.peers()), 1)
        # Revocation clears zones as well as peers.
        self.current["zones"] = [{"peer": b_id, "kind": "edge", "side": "left"}]
        self.current["peers"][0]["allow_drive"] = False
        self.assertEqual(policy.zones(), [])


class SecureSourceTests(unittest.TestCase):
    def test_local_peer_is_closed_before_the_handshake(self):
        policy = secure_desktop.GrantPolicy(payload(), source, app_version="1.6.5")
        injector = FakeInjector()
        responder = secure_desktop.create_receiver(
            policy, injector=injector, desktop=FakeDesktop(), available=lambda: True,
            status_callback=lambda *_: None)
        responder.start(0)
        self.addCleanup(responder.stop)
        self.assertTrue(wait_for(lambda: responder.listening_port is not None))
        link = Initiator(SimpleNamespace(port=responder.listening_port))
        self.addCleanup(link.close)
        self.assertTrue(silent_close(link.sock))
        self.assertEqual(responder.links(), set())
        self.assertEqual(injector.seen(), [])

    def test_only_an_unassigned_unicast_source_passes(self):
        with mock.patch.object(socket, "socket") as opened:
            for host in ("127.0.0.1", "127.33.44.55", "::1", "::ffff:127.0.0.1", "0.0.0.0",
                         "224.0.0.2", "255.255.255.255", "invalid", "", None, 1234):
                with self.subTest(host=host):
                    self.assertFalse(secure_desktop._remote_source(host))
            opened.assert_not_called()
            probe = opened.return_value.__enter__.return_value
            self.assertFalse(secure_desktop._remote_source("192.0.2.7"))
            probe.bind.assert_called_once_with(("192.0.2.7", 0))
            for code, expected in ((errno.EADDRNOTAVAIL, True), (10049, True),
                                   (errno.EACCES, False), (errno.EMFILE, False),
                                   (errno.EADDRINUSE, False)):
                with self.subTest(code=code):
                    probe.bind.side_effect = OSError(code, "synthetic")
                    self.assertIs(secure_desktop._remote_source("192.0.2.7"), expected)
            opened.side_effect = OSError(errno.EADDRNOTAVAIL, "synthetic")
            self.assertFalse(secure_desktop._remote_source("192.0.2.7"))


@made_up_time.each_test
class SecureReceiverTests(unittest.TestCase):
    def test_clipboard_back_accepts_the_base_receivers_arguments_and_sends_nothing(self):
        # The base receiver calls it with (link, visit, stamp, epoch) since 2c3830824; the old
        # three-argument override raised in the clipboard worker instead of quietly sending nothing.
        self.assertIsNone(secure_desktop._SecureReceiver._clipboard_back(None, object(), 1, object(), 2))
        self.assertIsNone(secure_desktop._SecureReceiver._clipboard_back(None, object(), 1, object()))

    def setUp(self):
        self.enterContext(mock.patch.object(secure_desktop, "_remote_source", return_value=True))
        self.current = source()
        self.policy = secure_desktop.GrantPolicy(payload(), lambda: self.current, app_version="1.6.0")
        self.injector = FakeInjector()
        self.desktop = FakeDesktop()
        self.is_secure = True
        self.responder = secure_desktop.create_receiver(
            self.policy, injector=self.injector, desktop=self.desktop,
            available=lambda: self.is_secure, status_callback=lambda state, detail: None,
        )
        self.responder.start(0)
        self.addCleanup(self.responder.stop)
        self.assertTrue(wait_for(lambda: self.responder.listening_port is not None))
        self.machine = SimpleNamespace(port=self.responder.listening_port)

    def link(self, peer=B, key=None, **hello):
        link = Initiator(self.machine, peer, key=key)
        self.addCleanup(link.close)
        welcome = link.handshake(link.hello(**hello))
        self.assertTrue(wait_for(lambda: peer in self.responder.links()))
        return link, welcome

    def own(self, link):
        route = link.take()
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        self.assertEqual(self.responder.owner, B)

    def held(self, link):
        self.own(link)
        self.assertIsNotNone(link.acked(link.key("keydown", "shift")))
        self.assertIn(("key", "shift", True), self.injector.seen())

    def assert_released(self, link):
        self.assertTrue(waiting.happened(link.closed))
        self.assertTrue(wait_for(lambda: self.responder.owner is None))
        self.assertTrue(wait_for(lambda: ("key", "shift", False) in self.injector.seen()))

    def test_secure_injection_forwards_the_captured_geometry(self):
        message = {"type": protocol.MSG_MOUSEMOVE, "data": {"dx": 2, "dy": 3}}
        for geometry in (None, mock.sentinel.geometry):
            with self.subTest(geometry=geometry), \
                    mock.patch.object(self.responder, "_check_link", return_value=True), \
                    mock.patch.object(receiver.LinkResponder, "_inject_locked", autospec=True) as inject:
                self.responder._inject_locked(mock.sentinel.link, message, pointer_gesture=True,
                                              scaled=True, geometry=geometry)
                inject.assert_called_once_with(self.responder, mock.sentinel.link, message,
                                              pointer_gesture=True, scaled=True, geometry=geometry)

    def test_pinned_peer_can_focus_and_send_only_keyboard_mouse_scroll(self):
        link, welcome = self.link()
        self.assertEqual(welcome["caps"], [])
        self.assertTrue(welcome["accepts"])
        self.own(link)
        link.key("keydown", "x")
        link.move(12, -4)
        link.input({"type": "mousedown", "data": {"button": "left"}})
        seq = link.input({"type": "scroll", "data": {"dy": 3, "dx": 0, "mode": "line"}})
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.injector.seen(), [
            ("key", "x", True), ("move", 12, -4), ("button", "left", True), ("scroll", 3, 0, "line"),
        ])

    def test_pinned_peer_versions_do_not_gate_pairing(self):
        for version in ("1.6.0", "1.6.2"):
            with self.subTest(version=version):
                link, welcome = self.link(app=version)
                self.assertTrue(welcome["accepts"])
                link.close()
                self.assertTrue(wait_for(lambda: B not in self.responder.links()))

    def test_pointer_and_scroll_follow_the_users_own_speeds(self):
        # GitHub #75: at UAC the pointer ran at 1.0 while the user had set a slower speed.
        self.current.update(pointer_speed=0.5, scroll_speed=2.0, reverse_scroll=True)
        link, _ = self.link()
        self.own(link)
        self.assertIsNotNone(link.acked(link.move(12, -4)))
        link.move(1, 1)
        link.move(1, 1)
        seq = link.input({"type": "scroll", "data": {"dy": 3, "dx": 0, "mode": "line"}})
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.injector.seen(), [
            ("move", 6, -2), ("move", 1, 1), ("scroll", -6.0, -0.0, "line"),
        ])

    def test_a_speed_changed_in_settings_applies_to_the_open_link(self):
        link, _ = self.link()
        self.own(link)
        self.assertIsNotNone(link.acked(link.move(10, 0)))
        self.current["pointer_speed"] = 2.0
        self.assertIsNotNone(link.acked(link.move(10, 0)))
        self.assertEqual(self.injector.seen(), [("move", 10, 0), ("move", 20, 0)])

    def test_unusable_speeds_fall_back_to_the_default(self):
        for value in (True, "0.5", None, float("nan"), float("inf"), [0.5], 10 ** 400):
            with self.subTest(value=value):
                self.current = source()
                self.current.update(pointer_speed=value, reverse_scroll="yes")
                self.assertEqual(len(self.policy.peers()), 1)
                self.assertEqual(self.policy.input_speeds(), (1.0, 1.0, False))

    def test_speeds_come_only_from_settings_that_name_this_machine(self):
        self.current.update(pointer_speed=0.5)
        self.assertEqual(self.policy.peers()[0]["id"], protocol.id_text(B))
        self.assertEqual(self.policy.input_speeds(), (0.5, 1.0, False))
        self.current = {**source(), "machine_id": protocol.id_text(C), "pointer_speed": 3.0}
        self.assertEqual(self.policy.peers(), [])
        self.assertEqual(self.policy.input_speeds(), (0.5, 1.0, False))

    def test_secure_input_focus_never_calls_the_external_unlock_helper(self):
        unlock = mock.Mock()
        unlock.is_locked.return_value = True
        self.responder._unlock = unlock
        link, _ = self.link()
        self.own(link)
        self.assertTrue(wait_for(lambda: self.responder._arriving_visit is None))
        self.assertIsNotNone(link.acked(link.move(1, 0)))
        unlock.is_locked.assert_not_called()
        unlock.ensure_unlocked.assert_not_called()

    def mouse_focus(self, link):
        link.route += 1
        message = protocol.focus_v6(link.route, HERE)
        message["data"]["inputs"] = "mouse"
        link.send(message)
        self.assertEqual(link.answer(link.route), ("accept", {"route": link.route, "inputs": "mouse"}))

    def test_complete_pointer_gestures_keep_the_secure_link_open(self):
        link, _ = self.link()
        self.mouse_focus(link)
        chords = [
            [protocol.key_msg("keydown", "ctrl"), protocol.scroll_msg(1),
             protocol.key_msg("keyup", "ctrl")],
            [protocol.key_msg("keydown", "alt"), protocol.key_msg("keydown", "left"),
             protocol.key_msg("keyup", "left"), protocol.key_msg("keyup", "alt")],
        ]
        expected = []
        for chord in chords:
            for index, message in enumerate(chord):
                if message["type"] != protocol.MSG_SCROLL:
                    message["data"]["pointer_gesture"] = True
                self.assertIsNotNone(link.acked(link.input(message)))
                if index < len(chord) - 1:
                    self.assertEqual(self.injector.seen(), expected)
            expected += ([("key", "ctrl", True), ("scroll", 1, 0, "line"), ("key", "ctrl", False)]
                         if chord[0]["data"]["key"] == "ctrl" else
                         [("key", "alt", True), ("key", "left", True),
                          ("key", "left", False), ("key", "alt", False)])
            self.assertEqual(self.injector.seen(), expected)
            self.assertFalse(link.closed.is_set())
            self.assertEqual(self.responder.owner, B)
        self.assertIsNotNone(link.acked(link.move(1, 0)))
        self.assertEqual(self.injector.seen(), expected + [("move", 1, 0)])

    def test_partial_pointer_gesture_is_cleared_before_the_next_secure_visit(self):
        link, _ = self.link()
        self.mouse_focus(link)
        prefix = protocol.key_msg("keydown", "alt")
        prefix["data"]["pointer_gesture"] = True
        self.assertIsNotNone(link.acked(link.input(prefix)))
        self.assertEqual(self.injector.seen(), [])
        server_link = self.responder._links[B]
        self.assertEqual(len(server_link.pointer_gesture), 1)
        link.let_go()
        self.assertTrue(wait_for(lambda: self.responder.owner is None))
        with self.responder._lock:
            self.assertIsNone(self.responder.owner)
            self.assertEqual(server_link.pointer_gesture, [])
        self.mouse_focus(link)
        before = self.injector.seen()
        for kind, key in (("keydown", "left"), ("keyup", "left"), ("keyup", "alt")):
            message = protocol.key_msg(kind, key)
            message["data"]["pointer_gesture"] = True
            self.assertIsNotNone(link.acked(link.input(message)))
        self.assertEqual(self.injector.seen(), before)
        self.assertFalse(link.closed.is_set())

    def test_revocation_during_pointer_gesture_replay_stops_remaining_parts(self):
        link, _ = self.link()
        self.mouse_focus(link)
        inject = self.injector.inject_key

        def revoke(key, down, us=None):
            inject(key, down, us)
            if key == "ctrl" and down:
                self.current["peers"][0]["allow_drive"] = False

        chord = [protocol.key_msg("keydown", "ctrl"), protocol.scroll_msg(1),
                 protocol.key_msg("keyup", "ctrl")]
        for message in (chord[0], chord[-1]):
            message["data"]["pointer_gesture"] = True
        with mock.patch.object(self.injector, "inject_key", side_effect=revoke):
            for message in chord[:-1]:
                self.assertIsNotNone(link.acked(link.input(message)))
            self.assertEqual(self.injector.seen(), [])
            link.input(chord[-1])
            self.assertTrue(waiting.happened(link.closed))
            self.assertTrue(wait_for(lambda: self.responder.owner is None))
        self.assertEqual(self.injector.seen(), [
            ("key", "ctrl", True), ("key", "ctrl", False), ("release_all",),
        ])

    def test_unapproved_or_wrong_key_receives_no_preamble(self):
        for key in (TOKENS[C], token(200)):
            link = Initiator(self.machine, key=key)
            self.addCleanup(link.close)
            self.assertTrue(silent_close(link.sock))
        self.assertEqual(self.responder.links(), set())
        self.assertEqual(self.injector.seen(), [])

    def test_a_pinned_token_cannot_claim_a_different_id_or_phone_platform(self):
        for fields in ({"id": C}, {"platform": "ios"}, {"platform": "android"}, {"platform": "linux"}):
            link = Initiator(self.machine)
            self.addCleanup(link.close)
            with self.assertRaises(protocol.ProtocolError):
                link.handshake(link.hello(**fields))
        self.assertEqual(self.injector.seen(), [])

    def test_remote_metadata_never_mutates_source_or_protected_grants(self):
        before = copy.deepcopy(self.current)
        link, _ = self.link(name="Remote rename", port=30000, hw="00:00:5e:00:53:01")
        link.send(protocol.ping_msg())
        self.assertEqual(self.current, before)
        self.assertEqual(self.policy.peers(), [grant()])

    def test_ciphertext_tamper_and_replay_end_ownership_and_release_keys(self):
        for tamper in (False, True):
            with self.subTest(tamper=tamper):
                link, _ = self.link()
                self.held(link)
                frame = link.session.seal(protocol.ping_msg())
                if tamper:
                    frame = frame[:-1] + bytes([frame[-1] ^ 1])
                else:
                    link.sock.sendall(frame)
                link.sock.sendall(frame)
                self.assert_released(link)

    def test_oversized_frame_header_closes_without_waiting_for_body(self):
        link, _ = self.link()
        self.held(link)
        link.sock.sendall(struct.pack(">I", 65536))
        self.assert_released(link)

    def test_each_noninput_message_closes_without_injecting_or_saving(self):
        messages = [
            {"type": "text", "data": {"text": "secret", "seq": 1}},
            {"type": "gesture", "data": {"name": "mission_control", "seq": 1}},
            {"type": "clipboard", "data": {"text": "secret"}},
            {"type": "file", "data": {}},
            {"type": "settings", "data": {"on": True}},
            {"type": "arrangement", "data": {}},
            {"type": "paired", "data": {"ids": [protocol.id_text(C)]}},
            {"type": "sign_in", "data": {"account_sid": "S-1-5-21-123-1001"}},
            {"type": "unlock", "data": {}},
            {"type": "sign_in_approval", "data": {"challenge": "synthetic-attempt"}},
            {"type": "hello", "data": {}},
            {"type": "unknown", "data": {}},
        ]
        before = copy.deepcopy(self.current)
        for message in messages:
            with self.subTest(kind=message["type"]):
                link, _ = self.link()
                self.own(link)
                link.send(message)
                self.assertTrue(waiting.happened(link.closed))
                self.assertTrue(wait_for(lambda: self.responder.owner is None))
        self.assertEqual(self.current, before)
        self.assertFalse(any(call[0] != "release_all" for call in self.injector.seen()))

    def test_revoked_peer_is_closed_without_needing_new_input(self):
        link, _ = self.link()
        self.held(link)
        self.current["peers"][0]["allow_drive"] = False
        self.assert_released(link)

    def test_revoking_one_peer_keeps_another_approved_peer_available(self):
        self.responder.stop()
        snapshot = payload()
        snapshot["peers"].append(grant(C))
        self.current["peers"].append(entry(C, "Other peer", in_use=True))
        self.policy = secure_desktop.GrantPolicy(snapshot, lambda: self.current, app_version="1.6.0")
        self.responder = secure_desktop.create_receiver(
            self.policy, injector=self.injector, desktop=self.desktop,
            available=lambda: self.is_secure, status_callback=lambda state, detail: None,
        )
        self.addCleanup(self.responder.stop)
        self.responder.start(0)
        self.assertTrue(wait_for(lambda: self.responder.listening_port is not None))
        self.machine.port = self.responder.listening_port
        b, _ = self.link()
        c, _ = self.link(C)
        self.held(b)
        self.current["peers"] = [self.current["peers"][1]]
        self.assert_released(b)
        self.assertFalse(c.closed.is_set())
        route = c.take()
        self.assertEqual(c.answer(route), ("accept", {"route": route}))
        self.assertEqual(self.responder.owner, C)
        self.assertIsNotNone(c.acked(c.key("keydown", "x")))
        self.assertIn(("key", "x", True), self.injector.seen())

    def test_rotation_before_input_discards_the_queued_key(self):
        link, _ = self.link()
        self.held(link)
        self.current["peers"][0]["token"] = token(191)
        try:
            link.key("keydown", "z")
        except OSError:
            pass
        self.assert_released(link)
        self.assertNotIn(("key", "z", True), self.injector.seen())

    def test_source_cannot_add_a_new_peer_while_listener_is_running(self):
        self.current["peers"].append(entry(C, "Unapproved", in_use=True))
        link = Initiator(self.machine, C)
        self.addCleanup(link.close)
        self.assertTrue(silent_close(link.sock))

    def test_desktop_unknown_false_or_non_boolean_closes_and_releases(self):
        for state in (False, None, 1, "Winlogon"):
            with self.subTest(state=state):
                self.is_secure = True
                link, _ = self.link()
                self.held(link)
                self.is_secure = state
                self.assert_released(link)
                self.assertNotIn(("key", "z", True), self.injector.seen())

    def test_desktop_transition_before_input_discards_the_queued_key(self):
        link, _ = self.link()
        self.held(link)
        self.is_secure = False
        try:
            link.key("keydown", "z")
        except OSError:
            pass
        self.assert_released(link)
        self.assertNotIn(("key", "z", True), self.injector.seen())

    def test_unreadable_desktop_does_not_accept_a_handshake(self):
        self.is_secure = None
        link = Initiator(self.machine)
        self.addCleanup(link.close)
        self.assertTrue(silent_close(link.sock))

    def test_disconnect_releases_keys_and_buttons(self):
        link, _ = self.link()
        self.held(link)
        seq = link.input({"type": "mousedown", "data": {"button": "left"}})
        self.assertIsNotNone(link.acked(seq))
        link.sock.shutdown(socket.SHUT_RDWR)
        self.assertTrue(wait_for(lambda: self.responder.owner is None))
        self.assertIn(("key", "shift", False), self.injector.seen())
        self.assertIn(("button", "left", False), self.injector.seen())

    def test_let_go_releases_every_secure_input_without_preserving_a_drag(self):
        link, _ = self.link()
        self.held(link)
        seq = link.input({"type": "mousedown", "data": {"button": "left"}})
        self.assertIsNotNone(link.acked(seq))
        with self.responder._lock:
            after = self.responder._end_locked(self.responder._links[B], let_go=True)
        self.responder._run(after)
        self.assertIsNone(self.responder.owner)
        self.assertIn(("key", "shift", False), self.injector.seen())
        self.assertIn(("button", "left", False), self.injector.seen())
        self.assertIn(("release_all",), self.injector.seen())

    def test_injection_failure_closes_and_releases_without_logging_input(self):
        link, _ = self.link()
        self.held(link)
        inject = self.injector.inject_key

        def failing(key, down, us=None):
            if down and key == "z":
                raise OSError("synthetic typed input must never enter logs")
            return inject(key, down, us)

        with mock.patch.object(self.injector, "inject_key", failing), self.assertNoLogs("core.receiver", level="WARNING"):
            link.key("keydown", "z")
            self.assert_released(link)

    def test_release_failure_still_uses_backstop_without_logging_key(self):
        link, _ = self.link()
        self.held(link)

        def failing(key, down, us=None):
            raise OSError("synthetic held key must never enter logs")

        with mock.patch.object(self.injector, "inject_key", failing), self.assertNoLogs("core.receiver", level="WARNING"):
            link.sock.shutdown(socket.SHUT_RDWR)
            self.assertTrue(wait_for(lambda: self.responder.owner is None))
            self.assertTrue(wait_for(lambda: ("release_all",) in self.injector.seen()))

    def test_return_edge_from_peer_side_crosses_home_while_uac_is_open(self):
        # GitHub #75 comments 2 & 6: pushing back across the screen border while a UAC prompt
        # is open must return control to the driver without needing a shortcut.
        self.current["peers"][0]["side"] = "left"
        link, _ = self.link()
        route = link.take(resistance_px=40)
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        self.assertEqual(len(self.responder._armed), 1)
        self.assertEqual(self.responder._armed[0][1].edge, "left")
        self.desktop.cursor = (10, 540)
        # Clear arrival grace with an inward move, then push into the left border.
        self.assertIsNotNone(link.acked(link.move(10, 0)))
        self.desktop.cursor = (0, 540)
        self.assertIsNotNone(link.acked(link.move(-20, 0)))
        self.assertIn((0, 540), self.desktop.placed)
        # Pressure decays while the ack round-trips, so the final push clears 40 px with room to spare.
        link.move(-60, 0)
        switched = link.expect(protocol.MSG_SWITCH)
        self.assertIsNotNone(switched)
        self.assertEqual(switched["route"], route)
        self.assertEqual(switched["next"], protocol.id_text(B))
        self.assertEqual(switched["edge"], "right")
        self.assertAlmostEqual(switched["offset"], 0.5, places=2)
        link.let_go()
        self.assertTrue(wait_for(lambda: self.responder.owner is None))

    def test_return_edge_from_source_zones_crosses_home_with_display_target(self):
        b_id, c_id = protocol.id_text(B), protocol.id_text(C)
        self.desktop._monitors = [
            return_edge.Rect(0, 0, 1920, 1080),
            return_edge.Rect(1920, 0, 1920, 1080),
        ]
        self.current["peers"][0]["side"] = "left"
        self.current["peers"].append(entry(C, "Unapproved", in_use=True, side="right"))
        self.current["zones"] = [
            {
                "peer": b_id, "kind": "edge", "side": "left", "display": "0",
                "target_display": "1", "target_side": "right",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
            {"peer": c_id, "kind": "edge", "side": "right", "display": "1"},
        ]
        link, _ = self.link()
        route = link.take(resistance_px=20, reach=[C])
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        # Unapproved peer C must never be armed even when the driver lists it in reach.
        self.assertEqual([peer for peer, _model in self.responder._armed], [B])
        self.desktop.cursor = (10, 270)
        self.assertIsNotNone(link.acked(link.move(10, 0)))
        self.desktop.cursor = (0, 270)
        link.move(-25, 0)
        switched = link.expect(protocol.MSG_SWITCH)
        self.assertIsNotNone(switched)
        self.assertEqual(switched["next"], b_id)
        self.assertEqual(switched["edge"], "right")
        self.assertEqual(switched["display"], "1")
        self.assertEqual(switched["side"], "right")
        self.assertAlmostEqual(switched["offset"], 0.25, places=2)

    def test_return_edge_from_grant_side_works_without_source_zones(self):
        self.responder.stop()
        snapshot = {**payload(), "peers": [grant(B, side="right")]}
        self.current = source()  # side="" and no zones
        self.policy = secure_desktop.GrantPolicy(snapshot, lambda: self.current, app_version="1.6.0")
        self.responder = secure_desktop.create_receiver(
            self.policy, injector=self.injector, desktop=self.desktop,
            available=lambda: self.is_secure, status_callback=lambda state, detail: None,
        )
        self.addCleanup(self.responder.stop)
        self.responder.start(0)
        self.assertTrue(wait_for(lambda: self.responder.listening_port is not None))
        self.machine.port = self.responder.listening_port
        link, _ = self.link()
        route = link.take(resistance_px=0)
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        self.desktop.cursor = (1900, 540)
        self.assertIsNotNone(link.acked(link.move(-10, 0)))
        self.desktop.cursor = (1919, 540)
        link.move(10, 0)
        switched = link.expect(protocol.MSG_SWITCH)
        self.assertIsNotNone(switched)
        self.assertEqual(switched["next"], protocol.id_text(B))
        self.assertEqual(switched["edge"], "left")

    def test_periodic_peers_changed_preserves_edge_push_pressure(self):
        self.enterContext(mock.patch.object(return_edge.ReturnEdge, "_decay", return_value=0.0))
        self.current["peers"][0]["side"] = "left"
        link, _ = self.link()
        route = link.take(resistance_px=100)
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        self.desktop.cursor = (20, 540)
        self.assertIsNotNone(link.acked(link.move(10, 0)))
        self.desktop.cursor = (0, 540)
        self.assertIsNotNone(link.acked(link.move(-60, 0)))
        # Simulate the worker's 200 ms grant-revocation poll while pushing the border.
        self.responder.peers_changed()
        link.move(-50, 0)
        switched = link.expect(protocol.MSG_SWITCH)
        self.assertIsNotNone(switched)
        self.assertEqual(switched["next"], protocol.id_text(B))
        self.assertEqual(switched["edge"], "right")

    def test_desktop_geometry_failure_during_edge_check_closes_and_releases_without_logging(self):
        self.current["peers"][0]["side"] = "left"
        link, _ = self.link()
        self.held(link)
        with mock.patch.object(
            self.desktop, "cursor_position",
            side_effect=PermissionError("Secure input desktop is unavailable"),
        ), self.assertNoLogs("core.receiver", level="WARNING"):
            link.move(-10, 0)
            self.assert_released(link)

    def test_peers_changed_closes_links_immediately_when_winlogon_leaves(self):
        link, _ = self.link()
        self.held(link)
        self.is_secure = False
        self.responder.peers_changed()
        self.assert_released(link)

    def test_windows_peer_grant_drives_uac_and_returns_across_edge(self):
        self.responder.stop()
        snapshot = {**payload(), "peers": [grant(B, platform="windows")]}
        self.current = {"machine_id": protocol.id_text(HERE),
                        "peers": [entry(B, "Windows Driver", platform="windows", in_use=True, side="left")],
                        "pointer_speed": 0.5}
        self.policy = secure_desktop.GrantPolicy(snapshot, lambda: self.current, app_version="1.6.4")
        self.responder = secure_desktop.create_receiver(
            self.policy, injector=self.injector, desktop=self.desktop,
            available=lambda: self.is_secure, status_callback=lambda state, detail: None,
        )
        self.addCleanup(self.responder.stop)
        self.responder.start(0)
        self.assertTrue(wait_for(lambda: self.responder.listening_port is not None))
        self.machine.port = self.responder.listening_port
        link, welcome = self.link(platform="windows")
        self.assertTrue(welcome["accepts"])
        route = link.take(resistance_px=20)
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        self.desktop.cursor = (20, 540)
        self.assertIsNotNone(link.acked(link.move(20, 0)))
        self.assertIn(("move", 10, 0), self.injector.seen())
        self.desktop.cursor = (0, 540)
        link.move(-60, 0)
        switched = link.expect(protocol.MSG_SWITCH)
        self.assertIsNotNone(switched)
        self.assertEqual(switched["next"], protocol.id_text(B))
        self.assertEqual(switched["edge"], "right")


if __name__ == "__main__":
    unittest.main()
