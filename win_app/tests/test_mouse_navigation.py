"""Physical side buttons through the shared Windows/Linux sender; native session only."""

from dataclasses import replace
import unittest
from unittest.mock import patch

import capture_win
from core import protocol
from links_rig import B, C, Rig


class MouseShortcutTests(unittest.TestCase):
    def take(self, **choices):
        rig = Rig(**choices)
        self.assertTrue(rig.sender.set_redirecting(True))
        data = {"route": rig.sender._owner.route}
        mode = rig.sender._config.input_mode
        if mode != "both":
            data["inputs"] = mode
        rig.inbound(B, {"type": "accept", "data": data})
        return rig

    def test_capture_mapping_default_buttons_reach_remote_app(self):
        rig = self.take()
        for number, name in ((1, "back"), (2, "forward")):
            for kind, down in ((capture_win.WM_XBUTTONDOWN, True), (capture_win.WM_XBUTTONUP, False)):
                mapped = capture_win.button_of(kind, number << 16)
                self.assertEqual(mapped, (name, down))
                self.assertTrue(rig.sender.on_button(*mapped))
        self.assertEqual([m["data"]["button"] for m in rig.sent(B, "mousedown")], ["back", "forward"])
        self.assertTrue(rig.sender.redirecting)

    def test_back_returns_home_and_its_release_survives_settings_mode_and_link_changes(self):
        rig = self.take(mouse_back_home=True)
        self.assertTrue(rig.sender.on_button("back", True))
        self.assertFalse(rig.sender.redirecting)
        rig.sender.update_config(replace(rig.sender._config, mouse_back_home=False, input_mode="keyboard"))
        rig.drop(B)
        self.assertTrue(rig.sender.on_button("back", False))
        self.assertEqual(rig.sent(B, "mousedown"), [])
        self.assertEqual(rig.sent(B, "mouseup"), [])
        self.assertFalse(rig.sender.on_button("back", True))

    def test_keyboard_only_and_home_keep_enabled_buttons_local(self):
        rig = self.take(mouse_back_home=True, mouse_forward_cycle=True, input_mode="keyboard")
        for name in ("back", "forward"):
            self.assertFalse(rig.sender.on_button(name, True))
            self.assertFalse(rig.sender.on_button(name, False))
        self.assertTrue(rig.sender.redirecting)
        self.assertEqual(rig.sent(B, "mousedown"), [])
        rig.sender.set_redirecting(False)
        self.assertFalse(rig.sender.on_button("back", True))

    def test_forward_skips_unavailable_peer_then_returns_home_independently_of_keyboard_mode(self):
        rig = self.take(mouse_forward_cycle=True, shortcut_goes_to="last")
        with patch.object(rig.sender, "_cycle_order", return_value=[protocol.id_text(B), protocol.id_text(C), None]) as order:
            self.assertTrue(rig.sender.on_button("forward", True))
        order.assert_called_once_with("next")
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(rig.sender.on_button("forward", False))
        self.assertTrue(rig.alerts)

    def test_back_releases_remote_held_key_and_button_before_ending_focus(self):
        rig = self.take(mouse_back_home=True)
        self.assertTrue(rig.sender.on_key("a", True, 0x41))
        self.assertTrue(rig.sender.on_button("left", True))
        rig.flush()
        self.assertTrue(rig.sender.on_button("back", True))
        messages = rig.sent(B)
        end = max(i for i, message in enumerate(messages) if message["type"] == "focus")
        self.assertLess(next(i for i, m in enumerate(messages) if m["type"] == "keyup"), end)
        self.assertLess(next(i for i, m in enumerate(messages) if m["type"] == "mouseup" and m["data"]["button"] == "left"), end)
        self.assertFalse(any(m["type"] == "mousedown" and m["data"]["button"] == "back" for m in messages))


class MouseShortcutSettingTests(unittest.TestCase):
    def test_switches_save_independently_and_leave_keyboard_cycle_unchanged(self):
        import json
        from test_home_shortcut_setting import HomeShortcutSettingTests

        window = HomeShortcutSettingTests.window(self, wayland=False)
        keyboard_mode = window._config.shortcut_goes_to
        self.assertFalse(window.mouse_back_home_switch.isChecked())
        self.assertFalse(window.mouse_forward_cycle_switch.isChecked())
        window.mouse_back_home_switch.setChecked(True)
        settings = json.loads(self.config.read_text())
        self.assertTrue(settings["mouse_back_home"])
        self.assertFalse(settings["mouse_forward_cycle"])
        window.mouse_forward_cycle_switch.setChecked(True)
        window.mouse_back_home_switch.setChecked(False)
        settings = json.loads(self.config.read_text())
        self.assertFalse(settings["mouse_back_home"])
        self.assertTrue(settings["mouse_forward_cycle"])
        self.assertEqual(window._config.shortcut_goes_to, keyboard_mode)
