"""Native sender capture decisions for split input."""

from dataclasses import replace
import unittest
from unittest import mock

from core import protocol
from links_rig import B, Rig


class SplitSenderTests(unittest.TestCase):
    def take(self, mode):
        rig = Rig(input_mode=mode)
        self.assertTrue(rig.sender.set_redirecting(True))
        focus = rig.sent(B, "focus")[-1]
        self.assertEqual(focus["data"]["inputs"], mode)
        rig.inbound(B, {"type": "accept", "data": {"route": rig.sender._owner.route, "inputs": mode}})
        return rig

    def test_keyboard_only_leaves_mouse_motion_buttons_and_scroll_local(self):
        rig = self.take("keyboard")
        self.assertTrue(rig.sender.on_key("a", True, 0x41))
        self.assertFalse(rig.sender.on_pointer_move())
        self.assertFalse(rig.sender.on_button("left", True))
        self.assertFalse(rig.sender.on_button("left", False))
        self.assertFalse(rig.sender.on_wheel(1, 0))
        rig.sender.on_motion(-500, 0)
        self.assertEqual(rig.desktop.placed, [])
        self.assertEqual(rig.sent(B, "mousemove"), [])
        self.assertEqual(len(rig.sent(B, "keydown")), 1)
        self.assertTrue(rig.sender.redirecting)

    def test_mouse_only_keeps_keys_dead_keys_text_and_repeats_local(self):
        rig = self.take("mouse")
        self.assertFalse(rig.sender.on_key("a", True, 0x41))
        self.assertFalse(rig.sender.on_key("a", True, 0x41))
        self.assertFalse(rig.sender.on_key("a", False, 0x41))
        self.assertFalse(rig.sender.on_dead_key(0xDD))
        self.assertFalse(rig.sender.on_text("é"))
        self.assertTrue(rig.sender.on_button("left", True))
        self.assertEqual(rig.sent(B, "keydown"), [])
        self.assertEqual(rig.sent(B, "text"), [])
        self.assertEqual(len(rig.sent(B, "mousedown")), 1)

    def test_local_pointer_does_not_end_received_split_session(self):
        rig = Rig()
        rig.driven = True
        rig.sender.receiving_split = lambda: True
        with mock.patch.object(rig.sender, "_go") as go:
            rig.push(times=20, dx=-100)
        go.assert_not_called()
        self.assertEqual(rig.sent_home, [])

    def test_live_mode_change_releases_remote_key_before_focus_let_go(self):
        rig = self.take("keyboard")
        rig.sender.on_key("a", True, 0x41)
        rig.sender.update_config(replace(rig.sender._config, input_mode="mouse"))
        self.assertFalse(rig.sender.redirecting)
        messages = rig.sent(B)
        release = next(i for i, message in enumerate(messages) if message["type"] == "keyup")
        end = max(i for i, message in enumerate(messages) if message["type"] == "focus")
        self.assertLess(release, end)

    def test_unavailable_split_capture_refuses_without_requesting_portal(self):
        rig = Rig(input_mode="keyboard")
        rig.sender.split_send_available = False
        rig.sender.input_held = lambda: False
        rig.sender.push_out = mock.Mock()
        self.assertFalse(rig.sender.set_redirecting(True))
        rig.sender.push_out.assert_not_called()
        self.assertEqual(rig.sent(B, "focus"), [])
        self.assertTrue(rig.alerts)

    def test_legacy_receiver_returns_split_input_home(self):
        rig = Rig(input_mode="keyboard")
        rig.sender.set_redirecting(True)
        rig.accept_take()
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(any("Update" in message for message in rig.alerts))
