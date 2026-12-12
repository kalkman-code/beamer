"""Exercise mouse navigation with synthetic side-button events."""

from dataclasses import replace
import unittest
from unittest.mock import patch

from core import protocol
from bridge_fakes import FakeClock, FakeQuartz, make_config, PAIRED_TOKEN
from fake_link import bring_up
from test_bridge import make_controller, drain


class MouseShortcutTests(unittest.TestCase):
    def controller(self, **choices):
        FakeQuartz.reset_cursor_spies()
        cfg = replace(make_config(PAIRED_TOKEN), **choices)
        controller = make_controller(FakeClock(), cfg, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        link = bring_up(controller)
        self.assertTrue(controller.set_redirecting(True))
        data = {"route": controller.owner.route}
        if cfg.input_mode != "both":
            data["inputs"] = cfg.input_mode
        controller._link_message(link, {"type": "accept", "data": data})
        drain(controller)
        return controller

    def button(self, controller, number, down):
        event = {FakeQuartz.kCGMouseEventButtonNumber: number}
        kind = FakeQuartz.kCGEventOtherMouseDown if down else FakeQuartz.kCGEventOtherMouseUp
        return event, controller._event_tap_callback(None, kind, event, None)

    def test_default_side_buttons_are_forwarded_with_portable_names(self):
        c = self.controller()
        for number, name in ((3, "back"), (4, "forward")):
            self.assertIsNone(self.button(c, number, True)[1])
            self.assertIsNone(self.button(c, number, False)[1])
            messages = drain(c)
            self.assertEqual([(m["type"], m["data"]["button"]) for m in messages],
                             [("mousedown", name), ("mouseup", name)])
        self.assertTrue(c.redirecting)

    def test_back_returns_home_and_consumes_release_after_settings_and_mode_change(self):
        c = self.controller(mouse_back_home=True)
        self.assertIsNone(self.button(c, 3, True)[1])
        self.assertFalse(c.redirecting)
        c.apply_settings(replace(c.cfg, mouse_back_home=False, input_mode="keyboard"))
        drain(c)
        self.assertIsNone(self.button(c, 3, False)[1])
        self.assertEqual(drain(c), [])
        event, result = self.button(c, 3, True)
        self.assertIs(result, event)

    def test_enabled_buttons_remain_local_at_home_and_in_keyboard_only_mode(self):
        c = self.controller(mouse_back_home=True, mouse_forward_cycle=True, input_mode="keyboard")
        for number in (3, 4):
            for down in (True, False):
                event, result = self.button(c, number, down)
                self.assertIs(result, event)
        self.assertTrue(c.redirecting)
        self.assertEqual(drain(c), [])
        c.set_redirecting(False)
        for number in (3, 4):
            event, result = self.button(c, number, True)
            self.assertIs(result, event)

    def test_forward_uses_next_order_independently_of_keyboard_choice_and_includes_home(self):
        c = self.controller(mouse_forward_cycle=True)
        current = c.owner.on
        missing = protocol.id_text(bytes([77]) * 16)
        c.cfg.crossing["shortcut_goes_to"] = "last"
        with patch.object(c, "_shortcut_cycle", return_value=[current, missing, None]) as order:
            self.assertIsNone(self.button(c, 4, True)[1])
        order.assert_called_once_with("next")
        self.assertFalse(c.redirecting)
        self.assertIsNone(self.button(c, 4, False)[1])

    def test_injected_back_cannot_return_physical_input_home(self):
        c = self.controller(mouse_back_home=True)
        with patch.object(c, "_was_injected", return_value=True):
            event, result = self.button(c, 3, True)
        self.assertIs(result, event)
        self.assertTrue(c.redirecting)

    def test_consumed_release_stays_consumed_after_disconnect_cleanup(self):
        c = self.controller(mouse_forward_cycle=True)
        with patch.object(c, "_cycle_target", return_value=c.owner.on):
            self.assertIsNone(self.button(c, 4, True)[1])
        c._return_local()
        c.apply_settings(replace(c.cfg, mouse_forward_cycle=False))
        drain(c)
        self.assertIsNone(self.button(c, 4, False)[1])
        self.assertEqual(drain(c), [])


class MouseShortcutSettingTests(unittest.TestCase):
    def test_load_reflects_independent_local_choices(self):
        from mac_app.tests.design_offscreen import offscreen_control_window, kvm_bridge_app

        kvm_bridge_app.theme.init_fonts()
        control = offscreen_control_window(cleanup=self.addCleanup)
        raw = kvm_bridge_app.config_to_raw(control.controller.cfg)
        keyboard_mode = raw["crossing"]["shortcut_goes_to"]
        control._load({**raw, "mouse_back_home": True, "mouse_forward_cycle": False})
        self.assertTrue(control.mouse_back_home_switch.value)
        self.assertFalse(control.mouse_forward_cycle_switch.value)
        control._load({**raw, "mouse_back_home": False, "mouse_forward_cycle": True})
        self.assertFalse(control.mouse_back_home_switch.value)
        self.assertTrue(control.mouse_forward_cycle_switch.value)
        self.assertEqual(control.controller.cfg.crossing["shortcut_goes_to"], keyboard_mode)
