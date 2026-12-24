"""Native bridge decisions over loopback; no real input hooks or user settings."""

import copy
import unittest
from types import SimpleNamespace

from bridge_fakes import FakeQuartz as Q
from core import media_key_policy, protocol
from core.tests.responder_harness import HERE
from two_machines import Duo, wait_for


class MediaHomeRoutingTests(unittest.TestCase):
    def pair(self, policy, *, supported=True):
        duo = Duo(crossing={"media_policy": policy})
        self.addCleanup(duo.close)
        responder = duo.pc_responder.responder
        identity = responder._identity

        def offer():
            current = identity()
            caps = [cap for cap in current["caps"] if cap != protocol.CROSSING_HOLD_CAPABILITY]
            if supported:
                caps = protocol.offer_capability(caps, protocol.CROSSING_HOLD_CAPABILITY)
            return dict(current, caps=caps)

        responder._identity = offer
        duo.listen().link_mac_to_pc()
        duo.mac.system_event_converter = lambda event: (8, event["data1"])
        self.assertTrue(duo.mac.set_redirecting(True))
        self.assertTrue(wait_for(lambda: duo.pc_responder.responder.owner == duo.mac_id))
        return duo

    def barrier(self, duo):
        self.assertTrue(wait_for(lambda: duo.mac.outbound.unfinished_tasks == 0))
        link = next(iter(duo.mac.links.values()))
        self.assertTrue(link.send_input(protocol.mousemove_msg(0, 0)))
        seq = link.last_sent_seq
        self.assertTrue(wait_for(lambda: link._last_ack_seq >= seq))

    @staticmethod
    def seen(duo):
        return [event for event in duo.pc_injector.seen()
                if event != ("move", 0, 0) and event[0] != "release_all"]

    def media(self, duo, down):
        event = {"data1": (16 << 16) | ((0x0A if down else 0x0B) << 8)}
        result = duo.mac._event_tap_callback(None, 14, event, None)
        return result is None

    def test_follow_pointer_ignores_fixed_media_destination_when_pointer_is_home(self):
        duo = Duo(crossing={"media_policy": "follow"})
        self.addCleanup(duo.close)
        raw = duo.store.current()
        raw["key_routes"] = {"media_play_pause": protocol.id_text(HERE)}
        raw["key_route_sources"] = {"media_play_pause": [protocol.id_text(HERE)]}
        duo.store.save_settings(raw)
        duo.mac.cfg.key_routes = raw["key_routes"]
        duo.mac.cfg.key_route_sources = raw["key_route_sources"]
        duo.listen().link_mac_to_pc().link_pc_to_mac()
        duo.mac.system_event_converter = lambda event: (8, event["data1"])
        sent = []
        target = SimpleNamespace(peer_id=raw["key_routes"]["media_play_pause"],
            key_route_ready=lambda name: True, live=lambda: False,
            key_route_send=lambda name, down: sent.append((name, down)) or True)
        duo.mac_responder._key_route_links = lambda: [target]
        for down in (True, False):
            self.assertFalse(self.media(duo, down))
        self.assertEqual(sent, [])
        self.assertTrue(duo.mac.set_redirecting(True))
        self.assertTrue(wait_for(lambda: duo.pc_responder.responder.owner == duo.mac_id))
        for down in (True, False):
            self.assertTrue(self.media(duo, down))
        self.barrier(duo)
        self.assertEqual(self.seen(duo), [("key", "media_play_pause", True), ("key", "media_play_pause", False)])
        self.assertEqual(sent, [])
        self.home(duo, "chord")
        duo.pc.send({"type": "key_route", "data": {"key": "media_play_pause", "down": True}})
        duo.pc.send({"type": "key_route", "data": {"key": "media_play_pause", "down": False}})
        duo.pc_drives()
        for down in (True, False):
            seq = duo.pc.key("keydown" if down else "keyup", "media_play_pause")
            self.assertIsNotNone(duo.pc.acked(seq))
        keys = [event for event in duo.mac_injector.seen() if event[0] == "key"]
        self.assertEqual(keys, [("key", "media_play_pause", True), ("key", "media_play_pause", False)])

    def hold(self, duo):
        peer, driver = duo.mac.owner.on, duo.mac.driver
        pressed = copy.deepcopy(duo.mac.owner._pressed)
        forwarded = set(duo.mac._media_forwarded)
        receiving = duo.mac.receiving
        local_owner = duo.mac_responder.owner
        remote = list(duo.pc_injector.seen())
        local = list(duo.mac_injector.seen())
        if not receiving:
            link = duo.mac._primary_link
            self.assertIn(protocol.CROSSING_HOLD_CAPABILITY, link.caps)
            self.assertIn(protocol.CROSSING_HOLD_CAPABILITY, link._own_caps)
        duo.mac.toggle_pause()
        self.assertTrue(wait_for(lambda: duo.mac.crossing_paused))
        self.assertFalse(duo.mac.owner.crossing_hold_pending)
        self.assertEqual(duo.mac.owner.on, peer)
        self.assertEqual(duo.mac.driver, driver)
        self.assertEqual(duo.mac.receiving, receiving)
        self.assertEqual(duo.mac_responder.owner, local_owner)
        self.assertEqual(duo.mac.redirecting, not receiving)
        self.assertEqual(duo.mac.owner._pressed, pressed)
        self.assertEqual(duo.mac._media_forwarded, forwarded)
        self.assertEqual(duo.pc_injector.seen(), remote)
        self.assertEqual(duo.mac_injector.seen(), local)

    def press_home(self, duo):
        event = {Q.kCGKeyboardEventKeycode: 0x04, "unicode": "h",
                 "flags": Q.kCGEventFlagMaskControl | Q.kCGEventFlagMaskAlternate
                 | Q.kCGEventFlagMaskShift}
        self.assertIsNone(duo.mac._event_tap_callback(None, Q.kCGEventKeyDown, event, None))
        self.assertIsNone(duo.mac._event_tap_callback(None, Q.kCGEventKeyUp, event, None))

    def home(self, duo, action):
        if action == "pause":
            self.hold(duo)
            self.assertTrue(duo.mac.crossing_held)
            self.assertTrue(duo.mac.redirecting)
            self.assertIsNotNone(duo.mac.owner.on)
            return
        if action == "held_then_chord":
            self.hold(duo)
        self.press_home(duo)
        self.assertFalse(duo.mac.redirecting)
        self.assertFalse(duo.mac.keyboard_redirecting)
        self.assertFalse(duo.mac.pointer_redirecting)
        self.assertIsNone(duo.mac.owner.on)
        self.assertTrue(wait_for(lambda: duo.pc_responder.responder.owner is None))

    def test_media_has_one_destination_while_paused_and_the_return_chord_restores_all_input(self):
        for policy in media_key_policy.POLICIES:
            for action in ("pause", "held_then_chord", "chord"):
                with self.subTest(policy=policy, action=action):
                    duo = self.pair(policy)
                    remote = media_key_policy.permits_send(policy)
                    for down in (True, False):
                        self.assertEqual(self.media(duo, down), remote)
                    self.barrier(duo)
                    expected = [("key", "media_play_pause", down) for down in (True, False)] if remote else []
                    self.assertEqual(self.seen(duo), expected)
                    self.home(duo, action)
                    if action == "pause":
                        for down in (True, False):
                            self.assertEqual(self.media(duo, down), remote)
                        self.assertTrue(duo.mac.redirecting)
                        duo.close()
                        continue
                    before = self.seen(duo)
                    for down in (True, False):
                        self.assertFalse(self.media(duo, down))
                        key = {Q.kCGKeyboardEventKeycode: 0, "unicode": "a"}
                        kind = Q.kCGEventKeyDown if down else Q.kCGEventKeyUp
                        self.assertIs(duo.mac._event_tap_callback(None, kind, key, None), key)
                        button = {}
                        kind = Q.kCGEventLeftMouseDown if down else Q.kCGEventLeftMouseUp
                        self.assertIs(duo.mac._event_tap_callback(None, kind, button, None), button)
                    self.barrier(duo)
                    self.assertEqual(self.seen(duo), before)
                    duo.close()

    def test_pause_preserves_a_held_media_key_until_explicit_home(self):
        duo = self.pair("follow")
        self.assertTrue(self.media(duo, True))
        self.assertTrue(wait_for(lambda: ("key", "media_play_pause", True) in duo.pc_injector.seen()))
        self.home(duo, "pause")
        self.assertNotIn(("key", "media_play_pause", False), duo.pc_injector.seen())
        self.home(duo, "chord")
        self.assertTrue(wait_for(lambda: ("key", "media_play_pause", False) in duo.pc_injector.seen()))
        self.media(duo, False)
        self.assertFalse(self.media(duo, True))
        self.assertFalse(self.media(duo, False))
        duo.close()

    def test_return_chord_releases_media_held_on_the_peer(self):
        for action in ("held_then_chord", "chord"):
            with self.subTest(action=action):
                duo = self.pair("follow")
                self.assertTrue(self.media(duo, True))
                self.assertTrue(wait_for(lambda: ("key", "media_play_pause", True) in duo.pc_injector.seen()))
                self.home(duo, action)
                self.assertTrue(wait_for(lambda: ("key", "media_play_pause", False) in duo.pc_injector.seen()))
                self.media(duo, False)
                self.assertFalse(self.media(duo, True))
                self.assertFalse(self.media(duo, False))
                duo.close()

    def test_receiving_policy_keeps_the_driver_while_paused_and_the_return_chord_releases_it(self):
        for policy in media_key_policy.POLICIES:
            for action in ("pause", "held_then_chord", "chord"):
                with self.subTest(policy=policy, action=action):
                    duo = Duo(crossing={"media_policy": policy})
                    self.addCleanup(duo.close)
                    duo.listen().link_pc_to_mac()
                    duo.pc_drives()
                    for down in (True, False):
                        seq = duo.pc.key("keydown" if down else "keyup", "media_play_pause")
                        self.assertIsNotNone(duo.pc.acked(seq))
                    keys = [event for event in duo.mac_injector.seen() if event[0] == "key"]
                    expected = [("key", "media_play_pause", down) for down in (True, False)]
                    self.assertEqual(keys, expected if media_key_policy.permits_receive(policy) else [])
                    if action in ("pause", "held_then_chord"):
                        self.hold(duo)
                    if action != "pause":
                        self.press_home(duo)
                    switch = duo.pc_switch(timeout=1.0 if action == "pause" else 2.0)
                    if action == "pause":
                        self.assertIsNone(switch)
                        self.assertTrue(duo.mac.receiving)
                    else:
                        self.assertIsNotNone(switch)
                        self.assertEqual(switch["next"], protocol.id_text(duo.pc.peer))
                    duo.pc.let_go()
                    self.assertTrue(wait_for(lambda: not duo.mac.receiving))
                    self.assertIsNone(duo.mac_responder.owner)
                    duo.close()

    def test_unsupported_hold_keeps_media_and_ownership_until_the_home_command(self):
        duo = self.pair("follow", supported=False)
        self.assertNotIn(protocol.CROSSING_HOLD_CAPABILITY, duo.mac._primary_link.caps)
        self.assertTrue(self.media(duo, True))
        self.barrier(duo)
        peer = duo.mac.owner.on
        pressed = copy.deepcopy(duo.mac.owner._pressed)
        forwarded = set(duo.mac._media_forwarded)
        self.assertFalse(duo.mac.toggle_pause())
        self.assertFalse(duo.mac.crossing_paused)
        self.assertFalse(duo.mac.owner.crossing_hold_pending)
        self.assertEqual(duo.mac.owner.on, peer)
        self.assertTrue(duo.mac.redirecting)
        self.assertEqual(duo.mac.owner._pressed, pressed)
        self.assertEqual(duo.mac._media_forwarded, forwarded)
        self.assertEqual(self.seen(duo), [("key", "media_play_pause", True)])
        self.home(duo, "chord")
        self.assertTrue(wait_for(lambda: ("key", "media_play_pause", False) in duo.pc_injector.seen()))
