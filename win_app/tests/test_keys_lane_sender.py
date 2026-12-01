"""The keys lane on the sender (this patch): with `share_keyboard` naming a peer, this PC's
keyboard writes on it while its own pointer is home, and falls back home the moment this PC
drives a peer or is driven by one."""

import os
import sys
import unittest

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import protocol
from core.tests import responder_harness as harness
from links_rig import B, Rig

LANE_CAPS = frozenset({"clipboard", "media_keys", "text", "keys_lane"})


def keys_config(peer=B, pin=False):
    return dict(share_keyboard=protocol.id_text(peer), share_keyboard_pin=bool(pin))


def sent_keys(rig, peer=B):
    return [message for target, message in rig.links.sent
            if target == peer and message["type"] == protocol.MSG_KEYS]


def rig_links_sent(rig, peer=B):
    return [(target, message) for target, message in rig.links.sent if target == peer]


def input_kinds(rig, peer=B):
    return [message for target, message in rig.links.sent
            if target == peer and message["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]


class Lane(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(up=(), entries=[harness.entry(B, "PC", platform="windows")], **keys_config())
        self.rig.links.caps_of = {B: LANE_CAPS}
        self.rig.bring_up(B)
        self.rig.flush()

    def lane_peer(self):
        return self.rig.sender._keys_peer

    def test_the_lane_switches_on_when_the_link_is_up(self):
        self.assertEqual(self.lane_peer(), B)
        self.assertEqual(sent_keys(self.rig), [protocol.keys_msg(True)])

    def test_keys_go_to_the_peer_and_not_here(self):
        self.assertTrue(self.rig.sender.on_key("a", True, vk=0x41))
        self.rig.flush()
        self.assertEqual([m["type"] for m in input_kinds(self.rig)], [protocol.MSG_KEYDOWN])
        self.assertTrue(self.rig.sender.on_key("a", False, vk=0x41))
        self.rig.flush()
        self.assertEqual([m["type"] for m in input_kinds(self.rig)],
                         [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP])

    def test_being_driven_turns_the_lane_off_and_back_on(self):
        self.rig.sender.on_key("a", True, vk=0x41)
        self.rig.flush()
        self.rig.driven = True
        self.rig.sender.tick()
        self.rig.flush()
        self.assertIsNone(self.lane_peer())
        self.assertEqual(sent_keys(self.rig)[-1], protocol.keys_msg(False))
        releases = [m for m in input_kinds(self.rig) if m["type"] == protocol.MSG_KEYUP]
        self.assertEqual(len(releases), 1)
        self.assertFalse(self.rig.sender.on_key("b", True, vk=0x42))
        self.rig.driven = False
        self.rig.sender.tick()
        self.rig.flush()
        self.assertEqual(self.lane_peer(), B)
        self.assertEqual(sent_keys(self.rig)[-1], protocol.keys_msg(True))

    def test_driving_a_peer_turns_the_lane_off(self):
        self.rig.sender.go(B)
        self.rig.flush()
        self.rig.sender.tick()
        self.rig.flush()
        self.assertIsNone(self.lane_peer())
        self.assertEqual(sent_keys(self.rig)[-1], protocol.keys_msg(False))

    def test_a_peer_without_the_capability_turns_the_lane_off(self):
        self.rig.links.caps_of = {B: frozenset({"clipboard"})}
        self.rig.sender.tick()
        self.rig.flush()
        self.assertIsNone(self.lane_peer())
        self.assertEqual(sent_keys(self.rig)[-1], protocol.keys_msg(False))

    def test_no_setting_no_lane(self):
        rig = Rig(up=(B,), entries=[harness.entry(B, "PC", platform="windows")])
        rig.links.caps_of = {B: LANE_CAPS}
        rig.sender.tick()
        rig.flush()
        self.assertIsNone(rig.sender._keys_peer)
        self.assertEqual(sent_keys(rig), [])

    def test_the_clipboard_goes_with_the_keyboard(self):
        clipboards = [message for target, message in rig_links_sent(self.rig)
                      if message["type"] == protocol.MSG_CLIPBOARD]
        self.assertTrue(clipboards, "no clipboard was sent when the lane turned on")
        self.assertEqual(clipboards[0]["data"]["text"], "here")

    def test_pinned_keeps_the_lane_on_while_driven(self):
        from links_rig import make_config
        self.rig.sender.update_config(make_config(share_keyboard=protocol.id_text(B), share_keyboard_pin=True))
        self.rig.sender.tick()
        self.rig.flush()
        self.rig.driven = True
        self.rig.sender.tick()
        self.rig.flush()
        self.assertEqual(self.lane_peer(), B)
        self.rig.driven = False
        self.rig.sender.tick()
        self.rig.flush()
        self.assertEqual(self.lane_peer(), B)

    def test_unpinned_turns_off_while_driven(self):
        self.rig.driven = True
        self.rig.sender.tick()
        self.rig.flush()
        self.assertIsNone(self.lane_peer())

    def test_the_lane_off_leaves_typing_here(self):
        self.rig.drop(B)
        self.rig.sender.tick()
        self.rig.flush()
        self.assertFalse(self.rig.sender.on_key("a", True, vk=0x41))


if __name__ == "__main__":
    unittest.main()
