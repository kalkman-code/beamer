"""Selected keys need bilateral consent and ownership separate from focus."""

import functools
import ast
import socket
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import feature_flags, key_routes, peerlist, protocol, receiver
from core.link import OutboundLink
from core.tests import made_up_time
from core.tests.responder_harness import B, C, HERE, TOKENS, Initiator, Machine, entry, wait_for


def native_capabilities():
    path = Path(__file__).parents[2] / "mac_app" / "bridge.py"
    module = ast.parse(path.read_text())
    assignment = next(node for node in module.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "CAPABILITIES"
                              for target in node.targets))
    return feature_flags.headless_capabilities(ast.literal_eval(assignment.value))


@made_up_time.each_test
class KeyRoutes(unittest.TestCase):
    def setUp(self):
        self.assertTrue(callable(getattr(receiver.LinkResponder, "route_key", None)),
                        "the responder needs the selected-key routing API")
        self.routes = {}
        self.sources = {}
        self.outbound = {}
        constructor = functools.partial(receiver.LinkResponder,
            key_routes=lambda: self.routes, key_route_sources=lambda: self.sources,
            key_route_links=lambda: self.outbound)
        with mock.patch.object(receiver, "LinkResponder", constructor):
            self.machine = Machine([entry(B, "B"), entry(C, "C")],
                                   caps=["media_keys", protocol.MEDIA_SETUP_CAPABILITY]).start()
        self.addCleanup(self.machine.stop)
        self.r = self.machine.responder

    def link(self, peer=B, caps=("media_keys",), platform="macos"):
        link = Initiator(self.machine, peer)
        link.handshake(link.hello(caps=list(caps), platform=platform, port=0 if platform == "ios" else 24820))
        self.assertTrue(wait_for(lambda: peer in self.r.links()))
        self.addCleanup(link.close)
        outgoing = OutboundLink(TOKENS[peer], self.machine.book, lambda: {},
                                key_route_changed=self.r.key_route_link_changed)
        outgoing._live = True
        outgoing._caps = outgoing._own_caps = frozenset(caps)
        outgoing.peer_id = protocol.id_text(peer)
        self.outbound[peer] = link.outbound = outgoing
        self.addCleanup(outgoing._close)
        return link

    def grants(self, link, keys):
        link.outbound._deal(protocol.Message({"type": "key_route_grants", "data": {"keys": keys}}), 0)
        self.assertEqual(link.outbound.key_route_grants, frozenset(keys))

    def sent(self, link):
        return link.outbound._outbox.popleft()["data"] if link.outbound._outbox else None

    def routed(self, link, key, down, **fields):
        link.send({"type": "key_route", "data": {"key": key, "down": down, **fields}})

    def barrier(self, link):
        self.assertIsNotNone(link.acked(link.move(0, 0)))

    def test_disabled_and_unlinked_keys_stay_local(self):
        self.assertFalse(self.r.route_key("media_next", True))
        self.assertFalse(self.r.route_key("media_next", False))
        self.routes = {"media_next": protocol.id_text(B)}
        self.assertFalse(self.r.route_key("media_next", True))
        self.assertFalse(self.r.route_key("media_next", False))

    def test_denied_fixed_key_explains_the_actual_switch_once_and_stays_local(self):
        b = self.link()
        self.routes = {key: protocol.id_text(B) for key in ("volume_up", "volume_down", "f8")}
        notices = []
        self.r._key_notice = lambda peer, key, reason: notices.append(
            key_routes.refusal_text(key, reason, "PC" if peer == protocol.id_text(B) else "Other"))
        for key in ("volume_up", "volume_up", "volume_down", "f8"):
            for down in (True, True, False):
                self.assertIs(self.r.route_key(key, down), False)
        self.assertEqual(len(notices), 2)
        self.assertIn("On PC, turn on Let other computers send media keys here", notices[0])
        self.assertIn("F8", notices[1])
        self.assertIn("Allow this key", notices[1])
        self.assertIsNone(peerlist.notice_page(notices[0]))
        b.outbound._deal(protocol.Message({"type": key_routes.MEDIA_RECEIVE, "data": {"enabled": True}}), 0)
        self.assertFalse(self.r.route_key("volume_up", True))
        self.assertIn("More under Media keys", notices[-1])
        self.assertFalse(self.r.route_key("volume_up", False))
        b.outbound._deal(protocol.Message(protocol.accepts_msg(False)), 0)
        self.assertFalse(self.r.route_key("volume_up", True))
        self.assertIn("Input direction", notices[-1])
        self.assertIsNone(self.sent(b))

    def test_followed_media_refusal_returns_to_sender_only_for_a_recent_press(self):
        b = self.link()
        self.r._media_keys_allowed = lambda: False
        self.assertEqual(b.answer(b.take())[0], protocol.MSG_ACCEPT)
        for kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
            self.assertIsNotNone(b.acked(b.key(kind, "volume_up")))
        data = b.expect(key_routes.REFUSED)
        self.assertEqual(data, {"key": "volume_up", "reason": "not_allowed"})
        self.assertIsNone(b.expect(key_routes.REFUSED, timeout=.05))
        self.assertFalse(any(item[0] == "key" for item in self.machine.injected()))
        reply = protocol.Message({"type": key_routes.REFUSED, "data": data})
        link = b.outbound
        with mock.patch.object(link, "_call") as callback:
            link._deal(reply, 0)
            self.assertTrue(link.send_input(protocol.key_msg(protocol.MSG_KEYDOWN, "volume_up")))
            link._deal(protocol.Message({"type": key_routes.REFUSED, "data": dict(data, text="invalid")}), 0)
            callback.assert_not_called()
            link._deal(reply, 0)
            link._deal(reply, 0)
            callback.assert_called_once_with(2, reply)
            self.assertTrue(link.send_input(protocol.key_msg(protocol.MSG_KEYDOWN, "volume_up")))
            link._reset_link_state()
            link._deal(reply, 0)
            self.assertEqual(callback.call_count, 1)

    def test_unconfigured_key_does_not_query_outbound_links(self):
        with mock.patch.object(self.r, "_key_route_transports") as links:
            self.assertIsNone(self.r.route_key("space", True))
            self.assertIsNone(self.r.route_key("space", False))
        links.assert_not_called()

    def test_keyboard_media_refusal_is_per_peer_and_pinned_until_release(self):
        from core.tests.test_key_route_capture import RouteCapture

        b = self.link()
        self.link(C)
        tap = RouteCapture().mac(None)
        tap.responder = self.r
        b.outbound._deal(protocol.Message(type="key_route_grants", data={"keys": ["f5"]},
                                          keyboard_media=False), 0)
        self.assertTrue(b.outbound.key_route_ready("f5"))
        self.r._away = lambda: C
        self.assertIsNone(self.r.route_key("volume_up", True))
        self.assertIsNone(self.r.route_key("volume_up", False))
        self.r._away = lambda: B
        self.assertIs(tap._route_key_event(14, {"data1": 0xA00}), False)
        self.grants(b, [])  # Legacy peer with no keyboard_media field.
        self.assertIs(tap._route_key_event(14, {"data1": 0xA01}), False)
        self.assertIs(tap._route_key_event(14, {"data1": 0xB00}), False)
        self.assertIsNone(self.r.route_key("volume_up", True))
        self.assertIsNone(self.r.route_key("volume_up", False))

    def test_keyboard_media_support_is_checked_again_after_reconnect(self):
        link = self.link().outbound
        self.r._away = lambda: B
        for caps, expected in (((), False), (("media_keys",), None)):
            link._caps = frozenset(caps)
            link._reset_link_state()
            for down in (True, False):
                self.assertIs(self.r.route_key("media_play_pause", down), expected)

    def test_setup_link_waits_for_live_permission_and_preserves_full_advanced_grants(self):
        from core import key_routes
        outbound = self.link(caps=("media_keys", protocol.MEDIA_SETUP_CAPABILITY)).outbound
        outbound._reset_link_state()
        self.assertFalse(outbound.keyboard_media_allowed)
        advanced = sorted(key_routes.KEYS.difference(key_routes.MEDIA_KEYS))[:key_routes.MAX_KEYS]
        keys = advanced + list(key_routes.MEDIA_KEYS)
        message = key_routes.grants_message(keys, keyboard_media=True)
        self.assertIsNone(key_routes.read(message))
        self.assertIsNone(key_routes.read(key_routes.grants_message(keys[:-1], keyboard_media=True),
                                          paired_media=True))
        outbound._deal(protocol.Message(message), 0)
        self.assertEqual(outbound.key_route_grants, frozenset(keys))
        self.assertTrue(outbound.keyboard_media_allowed)
        outbound._reset_link_state()
        self.assertFalse(outbound.keyboard_media_allowed)
        self.assertEqual(outbound.key_route_grants, frozenset())

    def test_media_send_policy_blocks_selected_media_but_not_function_keys(self):
        b = self.link()
        self.routes = {"volume_up": protocol.id_text(B), "f5": protocol.id_text(B)}
        self.grants(b, ["volume_up", "f5"])
        self.r._media_keys_send_allowed = lambda: False
        self.assertFalse(self.r.route_key("volume_up", True))
        self.assertFalse(self.r.route_key("volume_up", False))
        self.assertIsNone(self.sent(b))
        self.assertTrue(self.r.route_key("f5", True))
        self.assertTrue(self.r.route_key("f5", False))
        self.assertEqual(self.sent(b), {"key": "f5", "down": True})
        self.assertEqual(self.sent(b), {"key": "f5", "down": False})

    def test_mac_media_destination_choice_unblocks_captured_press_without_bypassing_grants(self):
        from core import media_key_policy
        from core.tests.test_key_route_capture import RouteCapture
        from core.tests.test_key_route_settings import KeyRouteSettings

        b = self.link()
        fixture = KeyRouteSettings()
        fixture.setUp()
        editor = fixture.editor("mac")
        editor.route_media_target.value = protocol.id_text(B)
        self.r._key_routes = lambda: editor.controller.cfg.key_routes
        self.r._media_keys_send_allowed = lambda: media_key_policy.permits_send(
            editor.controller.cfg.crossing["media_policy"])
        tap = RouteCapture().mac(None)
        tap.responder = self.r
        down, up = {"data1": 0xA00}, {"data1": 0xB00}
        editor.controller.cfg.key_routes["volume_up"] = protocol.id_text(B)
        self.grants(b, ["volume_up"])
        self.assertFalse(tap._route_key_event(14, down))
        self.assertFalse(tap._route_key_event(14, up))
        self.assertIsNone(self.sent(b))

        editor._key_route_target_changed("media")
        self.assertTrue(tap._route_key_event(14, down))
        self.assertTrue(tap._route_key_event(14, up))
        self.assertEqual(self.sent(b), {"key": "volume_up", "down": True})
        self.assertEqual(self.sent(b), {"key": "volume_up", "down": False})
        self.grants(b, [])
        self.assertFalse(tap._route_key_event(14, down))
        self.assertFalse(tap._route_key_event(14, up))
        self.assertIsNone(self.sent(b))

    def test_readiness_tracks_local_media_send_policy_as_well_as_remote_grants(self):
        b = self.link()
        self.routes = {"volume_up": protocol.id_text(B), "f5": protocol.id_text(B)}
        self.grants(b, ["volume_up", "f5"])
        for allowed, expected in ((False, "send_disabled"), (True, "ready"),
                                  (False, "send_disabled")):
            with self.subTest(allowed=allowed):
                self.r._media_keys_send_allowed = lambda: allowed
                self.assertEqual(self.r.key_route_status(),
                                 {"volume_up": expected, "f5": "ready"})
                with self.assertLogs("core.receiver", "INFO") as captured:
                    self.assertIs(self.r.route_key("volume_up", True), allowed)
                self.assertIn("selected media route queued" if allowed else
                              "selected media route blocked by local send policy",
                              "\n".join(captured.output))
                self.assertIs(self.r.route_key("volume_up", False), allowed)
                if allowed:
                    self.assertEqual(self.sent(b), {"key": "volume_up", "down": True})
                    self.assertEqual(self.sent(b), {"key": "volume_up", "down": False})
                self.assertIsNone(self.sent(b))

    def test_selected_media_receive_marker_follows_injection_without_logging_advanced_keys(self):
        b = self.link()
        self.sources = {"volume_up": [protocol.id_text(B)], "f5": [protocol.id_text(B)]}
        with self.assertLogs("core.receiver", "INFO") as captured:
            self.routed(b, "volume_up", True)
            self.barrier(b)
        self.assertIn(("key", "volume_up", True), self.machine.injector.seen())
        self.assertIn("selected media route injected key=volume_up", "\n".join(captured.output))
        with self.assertNoLogs("core.receiver", "INFO"):
            self.routed(b, "f5", True)
            self.barrier(b)

    def test_revoking_media_send_policy_releases_held_key_and_consumes_physical_up(self):
        b = self.link()
        self.routes = {"volume_up": protocol.id_text(B)}
        self.grants(b, ["volume_up"])
        self.r._media_keys_send_allowed = lambda: True
        self.assertTrue(self.r.route_key("volume_up", True))
        self.assertEqual(self.sent(b), {"key": "volume_up", "down": True})
        self.r._media_keys_send_allowed = lambda: False
        self.r.key_routes_changed()
        self.assertEqual(self.sent(b), {"key": "volume_up", "down": False})
        self.assertTrue(self.r.route_key("volume_up", True))
        self.assertTrue(self.r.route_key("volume_up", False))
        self.assertIsNone(self.sent(b))

    def test_master_revokes_only_incoming_media_while_sending_both_ways(self):
        from core import key_routes, media_key_policy

        b = self.link()
        peer = protocol.id_text(B)
        self.routes = {"volume_down": peer}
        self.grants(b, ["volume_down"])
        policy, self.sources = key_routes.receive_settings("send", {"f5": [peer]}, [peer], True)
        mode = media_key_policy.changed_mode("send", "", "receive", True)
        self.r._media_keys_allowed = lambda: media_key_policy.permits_receive(policy)
        self.r._media_keys_send_allowed = lambda: media_key_policy.permits_send(policy)
        self.r._media_keys_follow_pointer = lambda: media_key_policy.follows_pointer(policy, mode)
        self.r._media_grants_allowed = lambda: media_key_policy.grants_allowed(policy, mode)
        self.r.key_routes_changed()
        self.assertTrue(self.r.route_key("volume_down", True))
        self.assertEqual(self.sent(b), {"key": "volume_down", "down": True})
        self.routed(b, "volume_up", True)
        self.routed(b, "f5", True)
        self.barrier(b)
        self.assertIn(("key", "volume_up", True), self.machine.injector.seen())
        self.assertIn(("key", "f5", True), self.machine.injector.seen())
        mode = media_key_policy.changed_mode(policy, mode, "receive", False)
        policy, self.sources = key_routes.receive_settings(policy, self.sources, [peer], False)
        self.r.key_routes_changed()
        self.assertIn(("key", "volume_up", False), self.machine.injector.seen())
        self.assertNotIn(("key", "f5", False), self.machine.injector.seen())
        self.assertEqual(self.r._key_route_allowed(self.r._links[B], self.sources), {"f5"})
        self.assertIsNone(self.sent(b))
        self.assertTrue(self.r.route_key("volume_down", False))
        self.assertEqual(self.sent(b), {"key": "volume_down", "down": False})

    def test_receive_policy_revokes_media_grant_and_held_key_without_revoking_f5(self):
        b = self.link()
        self.sources = {"volume_up": [protocol.id_text(B)], "f5": [protocol.id_text(B)]}
        self.r._media_keys_allowed = lambda: True
        self.r.key_routes_changed()
        self.routed(b, "volume_up", True)
        self.routed(b, "f5", True)
        self.barrier(b)
        self.assertIn(("key", "volume_up", True), self.machine.injector.seen())
        self.r._media_keys_allowed = lambda: False
        self.r.key_routes_changed()
        self.assertIn(("key", "volume_up", False), self.machine.injector.seen())
        self.assertNotIn(("key", "f5", False), self.machine.injector.seen())
        self.assertEqual(self.r._key_route_allowed(self.r._links[B], self.sources), {"f5"})
        before = self.machine.injector.seen()
        self.routed(b, "volume_up", True)
        self.barrier(b)
        self.assertEqual(self.machine.injector.seen(), before)

    def test_follow_pointer_withholds_selected_media_routes_and_grants_without_affecting_f5(self):
        b = self.link()
        self.routes = {"volume_up": protocol.id_text(B), "f5": protocol.id_text(B)}
        self.sources = {"volume_up": [protocol.id_text(B)], "f5": [protocol.id_text(B)]}
        self.grants(b, ["volume_up", "f5"])
        self.r._media_keys_allowed = lambda: True
        self.r._media_keys_send_allowed = lambda: True
        self.r._media_keys_follow_pointer = lambda: False
        self.r.key_routes_changed()
        self.assertEqual(self.r._key_route_allowed(self.r._links[B], self.sources), {"volume_up", "f5"})
        self.assertTrue(self.r.route_key("volume_up", True))
        self.assertEqual(self.sent(b), {"key": "volume_up", "down": True})
        self.routed(b, "volume_up", True)
        self.barrier(b)
        self.assertIn(("key", "volume_up", True), self.machine.injector.seen())

        self.r._media_keys_follow_pointer = lambda: True
        self.r.key_routes_changed()
        self.assertEqual(self.sent(b), {"key": "volume_up", "down": False})
        self.assertIn(("key", "volume_up", False), self.machine.injector.seen())
        self.assertEqual(self.r._key_route_allowed(self.r._links[B], self.sources), {"f5"})
        self.assertTrue(self.r.route_key("volume_up", False))
        self.assertIsNone(self.r.route_key("volume_up", True))
        self.assertIsNone(self.r.route_key("volume_up", False))
        self.assertIsNone(self.sent(b))
        before = list(self.machine.injector.seen())
        self.routed(b, "volume_up", True)
        self.barrier(b)
        self.assertEqual(self.machine.injector.seen(), before)
        self.assertTrue(self.r.route_key("f5", True))
        self.assertTrue(self.r.route_key("f5", False))
        self.assertEqual(self.sent(b), {"key": "f5", "down": True})
        self.assertEqual(self.sent(b), {"key": "f5", "down": False})

    def test_route_status_reports_disconnect_permission_and_readiness_without_sending(self):
        self.routes = {"volume_up": protocol.id_text(B), "f8": protocol.id_text(C)}
        self.assertEqual(self.r.key_route_status(), {"volume_up": "unlinked", "f8": "unlinked"})
        b = self.link()
        self.assertEqual(self.r.key_route_status(), {"volume_up": "not_allowed", "f8": "unlinked"})
        self.grants(b, ["volume_up"])
        self.assertEqual(self.r.key_route_status(), {"volume_up": "ready", "f8": "unlinked"})
        self.assertIsNone(self.sent(b))
        self.grants(b, [])
        self.assertEqual(self.r.key_route_status()["volume_up"], "not_allowed")
        self.grants(b, ["volume_up"])
        for attribute, blocked in (("via_tunnel", True), ("_secure_endpoint", True),
                                   ("_caps", frozenset()), ("_own_caps", frozenset())):
            with self.subTest(attribute=attribute):
                previous = getattr(b.outbound, attribute)
                setattr(b.outbound, attribute, blocked)
                self.assertEqual(self.r.key_route_status()["volume_up"], "unavailable")
                self.assertFalse(b.outbound.key_route_ready("volume_up"))
                setattr(b.outbound, attribute, previous)
        b.outbound._live = False
        self.assertEqual(self.r.key_route_status()["volume_up"], "unlinked")

    def test_physical_source_dispatch_does_not_wait_for_receiver_injection_lock(self):
        held, release, finished = threading.Event(), threading.Event(), threading.Event()
        results = []

        def injecting():
            with self.r._lock:
                held.set()
                release.wait(2)

        def physical_key():
            results.append(self.r.route_key("space", True))
            finished.set()

        receiver_thread = threading.Thread(target=injecting)
        source_thread = threading.Thread(target=physical_key)
        receiver_thread.start()
        self.assertTrue(held.wait(1))
        source_thread.start()
        try:
            self.assertTrue(finished.wait(0.25), "local physical dispatch waited for receiver injection")
            self.assertEqual(results, [None])
        finally:
            release.set()
            receiver_thread.join(1)
            source_thread.join(1)

    def test_configuration_and_grant_revocation_racing_press_keep_release_pairing(self):
        b = self.link()
        for kind in ("configuration", "grant"):
            with self.subTest(kind=kind):
                self.routes = {"f1": protocol.id_text(B)}
                self.grants(b, ["f1"])
                entered, send, revoking, finished = (threading.Event() for _ in range(4))
                results = []
                key_send = b.outbound.key_route_send

                def blocked_send(name, down):
                    if down:
                        entered.set()
                        send.wait(2)
                    return key_send(name, down)

                def physical_key():
                    results.append(self.r.route_key("f1", True))

                def revoke():
                    if kind == "configuration":
                        self.routes.clear()
                        revoking.set()
                        self.r.key_routes_changed()
                    else:
                        b.outbound.key_route_grants = frozenset()
                        revoking.set()
                        self.r.key_route_link_changed(b.outbound)
                    finished.set()

                with mock.patch.object(b.outbound, "key_route_send", blocked_send):
                    source_thread = threading.Thread(target=physical_key)
                    revoke_thread = threading.Thread(target=revoke)
                    source_thread.start()
                    self.assertTrue(entered.wait(1))
                    revoke_thread.start()
                    self.assertTrue(revoking.wait(1))
                    send.set()
                    source_thread.join(1)
                    revoke_thread.join(1)
                self.assertTrue(finished.is_set())
                self.assertEqual(results, [True])
                self.assertEqual(self.sent(b), {"key": "f1", "down": True})
                self.assertEqual(self.sent(b), {"key": "f1", "down": False})
                self.assertTrue(self.r.route_key("f1", False))
                self.assertIsNone(self.sent(b))
    def test_press_requires_remote_grant_and_negotiated_capability(self):
        self.routes = {"media_next": protocol.id_text(B)}
        b = self.link()
        self.assertFalse(self.r.route_key("media_next", True))
        self.grants(b, ["media_next"])
        self.assertFalse(self.r.route_key("media_next", False))
        self.assertTrue(self.r.route_key("media_next", True))
        self.assertEqual(self.sent(b), {"key": "media_next", "down": True})
        self.assertTrue(self.r.route_key("media_next", False))
        self.assertEqual(self.sent(b), {"key": "media_next", "down": False})

    def test_release_and_repeats_follow_press_when_route_changes(self):
        b, c = self.link(), self.link(C)
        self.grants(b, ["f1"])
        self.grants(c, ["f1"])
        self.routes = {"f1": protocol.id_text(B)}
        self.assertTrue(self.r.route_key("f1", True))
        self.assertIsNotNone(self.sent(b))
        self.routes["f1"] = protocol.id_text(C)
        self.assertTrue(self.r.route_key("f1", True))
        self.assertTrue(self.r.route_key("f1", False))
        self.assertEqual(self.sent(b)["down"], True)
        self.assertEqual(self.sent(b)["down"], False)
        self.assertIsNone(self.sent(c))

    def test_unconfigured_press_stays_on_normal_path_after_config_edit(self):
        b = self.link()
        self.grants(b, ["f1"])
        self.assertIsNone(self.r.route_key("f1", True))
        self.routes = {"f1": protocol.id_text(B)}
        self.assertIsNone(self.r.route_key("f1", True))
        self.assertIsNone(self.r.route_key("f1", False))
        self.assertIsNone(self.sent(b))

    def test_capture_stop_cancels_only_outgoing_route_until_physical_release(self):
        b = self.link()
        self.routes = {"f1": protocol.id_text(B)}
        self.grants(b, ["f1"])
        self.assertTrue(self.r.route_key("f1", True))
        self.r.cancel_key_routes()
        self.assertEqual(self.sent(b), {"key": "f1", "down": True})
        self.assertEqual(self.sent(b), {"key": "f1", "down": False})
        self.assertTrue(self.r.route_key("f1", True))
        self.assertTrue(self.r.route_key("f1", False))
        self.assertIsNone(self.sent(b))
        self.assertEqual(self.machine.injected(), [])

    def test_only_exact_keys_from_explicit_sources_are_injected_without_focus(self):
        self.sources = {"media_next": [protocol.id_text(B)]}
        b, c = self.link(), self.link(C)
        self.assertEqual(b.expect("key_route_grants"), {"keys": ["media_next"]})
        self.routed(c, "media_next", True)
        self.routed(b, "media_prev", True)
        self.routed(b, "media_next", True, us="a")
        self.routed(b, "media_next", True)
        self.routed(b, "media_next", False)
        self.barrier(b)
        self.barrier(c)
        self.assertEqual(self.machine.injected(), [("key", "media_next", True), ("key", "media_next", False)])
        self.assertIsNone(self.r.owner)

    def test_paired_media_consent_covers_only_that_pair_for_fixed_and_following_keys(self):
        from core import key_routes
        caps = ("media_keys", protocol.MEDIA_SETUP_CAPABILITY)
        self.r._media_keys_allowed = lambda: False
        allowed = {(protocol.id_text(B), protocol.key_id(TOKENS[B]))}
        setup = mock.Mock(media_allowed=lambda peer, key: (peer, key) in allowed)
        self.r._media_setup = lambda: setup
        b, c = self.link(B, caps), self.link(C, caps)
        self.assertEqual(b.expect("key_route_grants"), {"keys": sorted(key_routes.MEDIA_KEYS)})
        self.assertEqual(c.expect("key_route_grants"), {"keys": []})
        self.routed(c, "volume_up", True)
        self.barrier(c)
        self.routed(b, "f5", True)
        self.routed(b, "volume_up", True)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [("key", "volume_up", True)])
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.key("keydown", "media_next")))
        self.assertIn(("key", "media_next", True), self.machine.injected())
        allowed.clear()
        self.r.key_routes_changed()
        self.assertIn(("key", "volume_up", False), self.machine.injected())
        self.assertIsNotNone(b.acked(b.key("keyup", "media_next")))
        self.assertIn(("key", "media_next", False), self.machine.injected())
        before = self.machine.injected()
        self.routed(b, "volume_up", True)
        self.assertIsNotNone(b.acked(b.key("keydown", "media_next")))
        self.assertEqual(self.machine.injected(), before)

    def test_pending_injection_keeps_consent_and_recovers_without_republishing_grants(self):
        ready = False
        self.machine.injector.can_receive_input = lambda: ready
        self.sources = {"f1": [protocol.id_text(B)]}
        b = self.link()
        self.assertEqual(b.expect("key_route_grants"), {"keys": ["f1"]})
        self.routed(b, "f1", True)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [])
        ready = True
        self.routed(b, "f1", True)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [("key", "f1", True)])
        ready = False
        self.routed(b, "f1", False)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [("key", "f1", True), ("key", "f1", False)])

    def test_capability_and_allow_drive_cannot_be_bypassed_by_source_grants(self):
        self.sources = {"f1": [protocol.id_text(B), protocol.id_text(C)]}
        self.machine.settings.data["peers"][0]["allow_drive"] = False
        b, c = self.link(), self.link(C, caps=())
        self.routed(b, "f1", True)
        self.routed(c, "f1", True)
        self.barrier(b)
        self.barrier(c)
        self.assertEqual(self.machine.injected(), [])

    def test_revoking_grant_releases_and_suppresses_sender_until_physical_release(self):
        b = self.link()
        self.routes = {"f1": protocol.id_text(B)}
        self.grants(b, ["f1"])
        self.assertTrue(self.r.route_key("f1", True))
        self.assertIsNotNone(self.sent(b))
        self.grants(b, [])
        self.assertEqual(self.sent(b), {"key": "f1", "down": False})
        self.assertTrue(self.r.route_key("f1", True))
        self.assertTrue(self.r.route_key("f1", False))
        self.assertFalse(self.r.route_key("f1", True))

    def test_unlink_consumes_original_release_and_releases_receiver_press(self):
        self.sources = {"f1": [protocol.id_text(B)]}
        self.routes = {"f1": protocol.id_text(B)}
        b = self.link()
        self.grants(b, ["f1"])
        self.assertTrue(self.r.route_key("f1", True))
        self.routed(b, "f1", True)
        self.barrier(b)
        b.sock.shutdown(socket.SHUT_RDWR)
        b.close()
        b.outbound._close()
        self.assertTrue(wait_for(lambda: B not in self.r.links()))
        self.assertEqual(self.machine.injected(), [("key", "f1", True), ("key", "f1", False)])
        self.assertTrue(self.r.route_key("f1", False))
        self.assertFalse(self.r.route_key("f1", True))

    def test_config_and_permission_revocation_release_only_routed_presses(self):
        self.sources = {"f1": [protocol.id_text(B)]}
        b = self.link()
        self.routed(b, "f1", True)
        self.barrier(b)
        self.sources.clear()
        self.r.key_routes_changed()
        self.assertEqual(self.machine.injected(), [("key", "f1", True), ("key", "f1", False)])
        self.sources = {"f1": [protocol.id_text(B)]}
        self.r.key_routes_changed()
        self.routed(b, "f1", True)
        self.barrier(b)
        self.machine.settings.data["peers"][0]["allow_drive"] = False
        self.r.peers_changed()
        self.assertEqual(self.machine.injected()[-2:], [("key", "f1", True), ("key", "f1", False)])

    def test_two_routed_sources_cannot_release_each_others_key(self):
        self.sources = {"f1": [protocol.id_text(B), protocol.id_text(C)]}
        b, c = self.link(), self.link(C)
        self.routed(b, "f1", True)
        self.barrier(b)
        self.routed(c, "f1", False)
        self.routed(c, "f1", True)
        self.barrier(c)
        self.routed(b, "f1", False)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [("key", "f1", True)])
        self.routed(c, "f1", False)
        self.barrier(c)
        self.assertEqual(self.machine.injected()[-1], ("key", "f1", False))

    def test_normal_focus_release_cannot_release_routed_hold(self):
        self.sources = {"f1": [protocol.id_text(C)]}
        b, c = self.link(), self.link(C)
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.key("keydown", "f1")))
        self.routed(c, "f1", True)
        self.barrier(c)
        self.assertIsNotNone(b.acked(b.key("keyup", "f1")))
        self.assertEqual(self.machine.injected(), [("key", "f1", True)])
        b.let_go()
        self.barrier(b)
        self.assertNotIn(("release_all",), self.machine.injector.seen())
        self.routed(c, "f1", False)
        self.barrier(c)
        self.assertEqual(self.machine.injected()[-1], ("key", "f1", False))

    def test_routed_release_cannot_release_normal_focus_hold(self):
        self.sources = {"f1": [protocol.id_text(C)]}
        b, c = self.link(), self.link(C)
        self.routed(c, "f1", True)
        self.barrier(c)
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.key("keydown", "f1")))
        self.routed(c, "f1", False)
        self.barrier(c)
        self.assertEqual(self.machine.injected(), [("key", "f1", True)])
        self.assertIsNotNone(b.acked(b.key("keyup", "f1")))
        self.assertEqual(self.machine.injected()[-1], ("key", "f1", False))

    def test_failed_release_is_retained_for_targeted_retry(self):
        self.sources = {"f1": [protocol.id_text(B)]}
        b = self.link()
        self.routed(b, "f1", True)
        self.barrier(b)
        inject = self.machine.injector.inject_key
        failures = [2]

        def inject_key(name, down, us=None):
            if not down and failures[0]:
                failures[0] -= 1
                raise RuntimeError("synthetic injection failure")
            inject(name, down, us)

        self.sources.clear()
        with mock.patch.object(self.machine.injector, "inject_key", inject_key):
            with self.assertLogs("core.receiver", level="ERROR"):
                self.r.key_routes_changed()
            self.assertIn("f1", self.r._links[B].key_route_held)
            self.r.key_routes_changed()
        self.assertNotIn("f1", self.r._links[B].key_route_held)
        self.assertEqual(self.machine.injected(), [("key", "f1", True), ("key", "f1", False)])

    def test_unlocking_blocks_new_presses_but_allows_existing_release(self):
        self.sources = {"f1": [protocol.id_text(B)], "f2": [protocol.id_text(B)]}
        b = self.link()
        self.routed(b, "f1", True)
        self.barrier(b)
        self.r._unlocking.set()
        self.routed(b, "f2", True)
        self.routed(b, "f1", False)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [("key", "f1", True), ("key", "f1", False)])

    def test_unknown_authority_closes_and_releases_selected_keys(self):
        self.sources = {"f1": [protocol.id_text(B)]}
        b = self.link()
        self.routed(b, "f1", True)
        self.barrier(b)
        incoming = self.r._links[B]
        self.r._available = lambda: None
        # Exercise the same direct entry point as ordinary input, with no focus owner.
        self.r._on_key_route(incoming, {"type": "key_route", "data": {"key": "f1", "down": True}})
        self.assertEqual(self.machine.injected(), [("key", "f1", True), ("key", "f1", False)])
        self.assertTrue(incoming.closed.is_set())

    def test_failed_classic_release_is_retried_without_lifting_routed_hold(self):
        self.sources = {"f1": [protocol.id_text(C)]}
        b, c = self.link(), self.link(C)
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.key("keydown", "ctrl")))
        self.routed(c, "f1", True)
        self.barrier(c)
        inject = self.machine.injector.inject_key
        failures = [3]

        def inject_key(name, down, us=None):
            if name == "ctrl" and not down and failures[0]:
                failures[0] -= 1
                raise RuntimeError("synthetic ctrl release failure")
            inject(name, down, us)

        with mock.patch.object(self.machine.injector, "inject_key", inject_key):
            with self.assertLogs("core.receiver", level="ERROR"):
                b.let_go()
                self.barrier(b)
                self.assertNotIn(("release_all",), self.machine.injector.seen())
                self.routed(c, "f1", False)
                self.barrier(c)
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("key", "f1", True),
            ("key", "f1", False), ("key", "ctrl", False)])

    def test_pending_release_cannot_lift_a_new_focus_owners_modifier(self):
        self.sources = {"f1": [protocol.id_text(C)]}
        b, c = self.link(), self.link(C)
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.key("keydown", "ctrl")))
        self.routed(c, "f1", True)
        self.barrier(c)
        inject = self.machine.injector.inject_key

        def inject_key(name, down, us=None):
            if name == "ctrl" and not down:
                raise RuntimeError("synthetic ctrl release failure")
            inject(name, down, us)

        with mock.patch.object(self.machine.injector, "inject_key", inject_key):
            with self.assertLogs("core.receiver", level="ERROR"):
                b.let_go()
                self.barrier(b)
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.key("keydown", "ctrl")))
        self.routed(c, "f1", False)
        self.barrier(c)
        self.assertNotIn(("key", "ctrl", False), self.machine.injected())
        self.assertIsNotNone(b.acked(b.key("keyup", "ctrl")))
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))
        self.assertEqual(self.r._pending_releases, {})

    def test_classic_failed_mouseup_is_retained_until_focus_cleanup(self):
        self.sources = {"f1": [protocol.id_text(C)]}
        b, c = self.link(), self.link(C)
        self.assertEqual(b.answer(b.take())[0], "accept")
        self.assertIsNotNone(b.acked(b.input({"type": "mousedown", "data": {"button": "left"}})))
        self.routed(c, "f1", True)
        self.barrier(c)
        inject = self.machine.injector.inject_mouse_button
        failures = [1]

        def inject_button(name, down):
            if not down and failures[0]:
                failures[0] -= 1
                raise RuntimeError("synthetic mouseup failure")
            inject(name, down)

        with mock.patch.object(self.machine.injector, "inject_mouse_button", inject_button):
            with self.assertLogs("core.receiver", level="ERROR"):
                self.assertIsNotNone(b.acked(b.input({"type": "mouseup", "data": {"button": "left"}})))
            b.let_go()
            self.barrier(b)
        self.routed(c, "f1", False)
        self.barrier(c)
        self.assertEqual(self.machine.injected(), [
            ("button", "left", True), ("key", "f1", True),
            ("button", "left", False), ("key", "f1", False)])

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_phone_cannot_negotiate_desktop_selected_key_grants(self):
        self.sources = {"f1": [protocol.id_text(B)]}
        self.machine.settings.peer(protocol.id_text(B)).update(platform="ios", port=0)
        b = self.link(platform="ios")
        self.assertEqual(b.expect("key_route_grants"), {"keys": []})
        self.routed(b, "f1", True)
        self.barrier(b)
        self.assertEqual(self.machine.injected(), [])


@made_up_time.each_test
class OneWayKeyRoutes(unittest.TestCase):
    def test_outbound_only_link_receives_grants_and_routes_without_focus(self):
        from core.tests.test_link import Side
        sources = {"media_next": [protocol.id_text(B)]}
        caps = native_capabilities()
        constructor = functools.partial(receiver.LinkResponder, key_route_sources=lambda: sources)
        with mock.patch.object(receiver, "LinkResponder", constructor):
            target = Machine([entry(B, "Sender")], caps=caps).start()
        self.addCleanup(target.stop)
        side = Side(target)
        side.identity = lambda: {"id": B, "name": "Sender", "platform": "macos", "app": "1.6.0",
                                 "caps": caps, "port": 24820}
        outgoing = []
        router = receiver.LinkResponder(side.book, side.identity, status_callback=lambda *_: None,
            key_routes=lambda: {"media_next": protocol.id_text(HERE)}, key_route_links=lambda: outgoing)
        link = side.link(key_route_changed=router.key_route_link_changed)
        outgoing.append(link)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: "media_next" in link.key_route_grants))
        self.assertIn("media_keys", link.caps)
        self.assertNotIn("key_routes", link.caps)
        self.assertLessEqual(len(link.caps), protocol.MAX_EXTENDED_CAPS)
        self.assertEqual(router.links(), set())
        self.assertTrue(router.route_key("media_next", True))
        self.assertTrue(wait_for(lambda: target.injected() == [("key", "media_next", True)]))
        sources.clear()
        target.responder.key_routes_changed()
        self.assertTrue(wait_for(lambda: not link.key_route_grants))
        self.assertTrue(wait_for(lambda: target.injected()[-1] == ("key", "media_next", False)))
        self.assertTrue(router.route_key("media_next", False))
        self.assertIsNone(target.responder.owner)

    def test_full_native_capability_offer_keeps_routing_and_beam_within_legacy_budget(self):
        from core import beam_wire
        caps = native_capabilities()
        self.assertNotIn("key_routes", caps)
        for platform in ("macos", "windows", "linux", "ios", "android"):
            with self.subTest(platform=platform):
                selected = protocol.caps_for_peer(caps, platform)
                offered = beam_wire.capability_offer(selected, ["beam_v1"], platform, enabled=True)
                hello = protocol.hello_v6(bytes(range(16)), "Synthetic", platform, "1.6.0", offered, 24820)
                self.assertLessEqual(len(hello["data"]["caps"]), protocol.MAX_CAPS)
                self.assertEqual(protocol.read_hello(hello)["caps"], offered)
                self.assertIn("media_keys", offered)
                self.assertIn("beam_v1", offered)

    def test_persisted_media_target_binds_at_startup_and_reconnect_without_reselection(self):
        import tempfile
        from pathlib import Path
        from core import key_routes, media_key_policy, setup_once
        from core.tests.test_link import Side

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            caps = [*native_capabilities(), protocol.SETUP_ONCE_CAPABILITY, protocol.MEDIA_SETUP_CAPABILITY]
            sender_id = protocol.id_text(B)
            target_id = protocol.id_text(HERE)
            saved_routes = {name: target_id for name in key_routes.MEDIA_KEYS}

            # Target (Desk PC) has default local media policy and no legacy key_route_sources.
            target_holder = [None]
            constructor = functools.partial(
                receiver.LinkResponder,
                media_keys_allowed=lambda: False,
                media_grants_allowed=lambda: False,
                media_setup=lambda: target_holder[0],
            )
            with mock.patch.object(receiver, "LinkResponder", constructor):
                target = Machine([entry(B, "MacBook", platform="macos")], caps=caps).start()
            self.addCleanup(target.stop)

            def make_target_setup(journal_name):
                setup = setup_once.DesktopSetup(
                    setup_once.journal(root / journal_name),
                    target.book,
                    target_id,
                    lambda peer, cap=setup_once.CAPABILITY: (
                        protocol.read_id(peer) in target.responder.links(),
                        (lambda msg: target.responder.send(protocol.read_id(peer), msg))
                        if cap in target.responder.group_caps_of(protocol.read_id(peer)) else None,
                    ),
                    str,
                    lambda *_: True,
                    lambda *_: False,
                    lambda *_: False,
                    lambda: setup.refresh_access(lambda: None, lambda: None),
                    lambda: target.responder,
                )
                return setup

            target_holder[0] = make_target_setup("win11-settings.json")
            target.book.setup_once_received = lambda peer, key, msg: target_holder[0].receive(peer, key, msg)

            side = Side(target)
            side.identity = lambda: {"id": B, "name": "MacBook", "platform": "macos", "app": "1.6.4",
                                     "caps": caps, "port": 24820}

            # Step 1: User selects Desk PC while offline; choice and setup journal persist to disk.
            offline_setup = setup_once.DesktopSetup(
                setup_once.journal(root / "mac-settings.json"),
                side.book,
                sender_id,
                lambda _peer, _cap=setup_once.CAPABILITY: (False, None),
                str,
                lambda *_: True,
                lambda *_: False,
                lambda *_: False,
                lambda: None,
                lambda: None,
            )
            offline_setup.media_targets(
                key_routes.media_targets("send", "send", saved_routes, (target_id,)))
            del offline_setup

            # Step 2: Cold restart from disk; migrate() and poll() run BEFORE any link connects.
            outgoing = []
            router = receiver.LinkResponder(
                side.book,
                side.identity,
                status_callback=lambda *_: None,
                media_keys_send_allowed=lambda: media_key_policy.permits_send("send"),
                media_keys_follow_pointer=lambda: media_key_policy.follows_pointer("send", "send"),
                key_routes=lambda: saved_routes,
                key_route_links=lambda: outgoing,
            )

            def sender_route(peer, cap=setup_once.CAPABILITY):
                live = next((item for item in outgoing if item.peer_id == peer and item.live()), None)
                if setup_once.outgoing_link(live, cap):
                    return True, live.post
                return bool(live is not None), None

            restarted_setup = setup_once.DesktopSetup(
                setup_once.journal(root / "mac-settings.json"),
                side.book,
                sender_id,
                sender_route,
                str,
                lambda *_: True,
                lambda *_: False,
                lambda *_: False,
                lambda: restarted_setup.refresh_access(lambda: None, lambda: None),
                lambda: router,
            )
            side.book.setup_once_received = restarted_setup.receive
            restarted_setup.migrate(None, "send", "send", saved_routes)
            restarted_setup.poll()

            # Step 3: Outbound link starts after startup migrate; no UI reselection occurs.
            def on_grants(link_obj):
                router.key_route_link_changed(link_obj)
                if (link_obj.live() and link_obj.accepts_input and link_obj._paired_media_capable()
                        and not media_key_policy.MEDIA_KEYS.issubset(link_obj.key_route_grants)):
                    restarted_setup.ensure_media_grant(link_obj.peer_id)

            link = side.link(key_route_changed=on_grants)
            state_cb, _up_cb, msg_cb = link._callbacks
            link._callbacks = (
                state_cb,
                lambda _link_obj, fields: restarted_setup.peer_connected(fields["id"]),
                msg_cb,
            )
            outgoing.append(link)
            self.addCleanup(link.stop)
            link.start()

            expected = []
            for cycle in range(3):
                self.assertTrue(wait_for(lambda: link.key_route_ready("media_play_pause")))
                self.assertEqual(router.key_route_status()["media_play_pause"], "ready")
                self.assertTrue(router.route_key("media_play_pause", True))
                self.assertTrue(router.route_key("media_play_pause", False))
                expected.extend([("key", "media_play_pause", True), ("key", "media_play_pause", False)])
                self.assertTrue(wait_for(lambda: target.injected() == expected))
                if cycle == 0:
                    old_session = link._session
                    link.drop("Synthetic peer reconnect")
                    self.assertTrue(wait_for(lambda: link.live() and link._session is not old_session))
                elif cycle == 1:
                    # Simulate target restarting with a fresh setup journal while sender holds decision="allowed".
                    target_holder[0] = make_target_setup("win11-fresh-settings.json")
                    old_session = link._session
                    link.drop("Synthetic target restart")
                    self.assertTrue(wait_for(lambda: link.live() and link._session is not old_session))


@made_up_time.each_test
class KeyRouteValidation(unittest.TestCase):
    def module(self):
        from core import key_routes
        return key_routes

    def test_config_is_local_bounded_canonical_and_fails_closed(self):
        routes = self.module()
        peer = protocol.id_text(B)
        self.assertEqual(routes.validate_routes({"f1": peer}), {"f1": peer})
        self.assertEqual(routes.validate_sources({"f1": [peer]}), {"f1": [peer]})
        for bad in ({"ctrl": peer}, {"a": peer}, {"f1": peer + "="}, {"f1": "00" * 16},
                    {"f1": True}, [], {"f1": peer, "bad": peer}):
            with self.assertRaises(ValueError, msg=str(bad)):
                routes.validate_routes(bad)
        for bad in ({"f1": peer}, {"f1": [peer] * 33}, {"f1": [peer, "bad"]}, {"ctrl": [peer]}):
            with self.assertRaises(ValueError, msg=str(bad)):
                routes.validate_sources(bad)

    def test_wire_rejects_extra_fields_unbounded_grants_and_key_payloads(self):
        routes = self.module()
        self.assertEqual(routes.read({"type": "key_route", "data": {"key": "f1", "down": True}}),
                         ("key_route", {"key": "f1", "down": True}))
        for message in (
            {"type": "key_route", "data": {"key": "ctrl", "down": True}},
            {"type": "key_route", "data": {"key": "f1", "down": 1}},
            {"type": "key_route", "data": {"key": "f1", "down": True, "us": "a"}},
            {"type": "key_route_grants", "data": {"keys": ["f1"] * 33}},
            {"type": "key_route_grants", "data": {"keys": ["f1", "a"]}},
            {"type": "key_route_grants", "data": {"keys": []}, "keyboard_media": 1},
        ):
            self.assertIsNone(routes.read(message), message)
