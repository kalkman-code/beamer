"""Run the app's actual hook decision with a real Trigger and LinkSender, without a window."""

import time
import unittest
import os
import sys
import threading
from typing import Optional
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import capture_win
import sender
from core.capture_types import DeadKey, TextInput
from core import protocol, receiver
from capture_win import Trigger
from links_rig import B, Rig, make_config
from core.tests.app_methods import load_methods

_method_namespace = {**globals(), "OWN_PLATFORM": "windows"}
Application = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_on_hook_key"], _method_namespace)


def dispatch(trigger, link_sender, name, down, vk=None, us=None):
    shell = SimpleNamespace(_trigger=trigger, sender=link_sender, _beam_capture=None,
                            _beam_physical=lambda *_args: None,
                            _beam_input_fenced=lambda: False,
                            server=SimpleNamespace(route_key=lambda *_args: None))
    return Application._on_hook_key(shell, name, down, vk, us)


class HeldTriggerRepeatTests(unittest.TestCase):
    def test_prior_selected_key_route_keeps_repeats_and_release_during_recording(self):
        for available in (True, False):
            for stop_recording in (False, True):
                with self.subTest(available=available, stop_recording=stop_recording):
                    routed = []
                    peer = protocol.id_text(B)
                    transport = SimpleNamespace(peer_id=peer, key_route_ready=lambda name: available,
                        key_route_send=lambda name, down: routed.append((name, down)) or True)
                    router = object.__new__(receiver.LinkResponder)
                    router._key_route_lock = threading.RLock()
                    router._key_route_presses = {}
                    router._key_route_settings = lambda: ({"left": peer}, {})
                    router._key_route_transports = lambda: [transport]
                    shell = SimpleNamespace(_trigger=self.trigger, sender=self.link_sender,
                                            _beam_capture=None, server=router,
                                            _beam_physical=lambda *_args: None, _beam_input_fenced=lambda: False)
                    self.link_sender.jump_recording = False
                    self.assertIs(Application._on_hook_key(shell, "left", True, 0x25), available)
                    self.link_sender.jump_recording = True
                    self.assertIs(Application._on_hook_key(shell, "left", True, 0x25), available)
                    self.link_sender.jump_recording = not stop_recording
                    self.assertIs(Application._on_hook_key(shell, "left", False, 0x25), available)
                    self.assertNotIn("left", router._key_route_presses)
                    self.assertNotIn(0x25, self.link_sender._recording_keys)
                    self.assertEqual(routed, [("left", True), ("left", True), ("left", False)] if available else [])

    def test_newly_recorded_selected_key_does_not_start_a_route(self):
        peer, routed = protocol.id_text(B), []
        transport = SimpleNamespace(peer_id=peer, key_route_ready=lambda name: True,
            key_route_send=lambda name, down: routed.append((name, down)) or True)
        router = object.__new__(receiver.LinkResponder)
        router._key_route_lock = threading.RLock()
        router._key_route_presses = {}
        router._key_route_settings = lambda: ({"left": peer}, {})
        router._key_route_transports = lambda: [transport]
        shell = SimpleNamespace(_trigger=self.trigger, sender=self.link_sender, _beam_capture=None, server=router,
                                _beam_physical=lambda *_args: None, _beam_input_fenced=lambda: False)
        self.link_sender.jump_recording = True
        self.assertFalse(Application._on_hook_key(shell, "left", True, 0x25))
        self.link_sender.jump_recording = False
        self.assertFalse(Application._on_hook_key(shell, "left", True, 0x25))
        self.assertFalse(Application._on_hook_key(shell, "left", False, 0x25))
        self.assertEqual(routed, [])
        self.assertEqual(router._key_route_presses, {})
        self.assertTrue(Application._on_hook_key(shell, "left", True, 0x25))
        self.assertTrue(Application._on_hook_key(shell, "left", False, 0x25))
        self.assertEqual(routed, [("left", True), ("left", False)])

    def test_recorded_keypad_release_stays_local_instead_of_entering_key_routes(self):
        route = Mock(return_value=None)
        shell = SimpleNamespace(_trigger=self.trigger, sender=self.link_sender, _beam_capture=None,
                                _beam_physical=lambda *_args: None, _beam_input_fenced=lambda: False,
                                server=SimpleNamespace(route_key=route))
        self.link_sender.jump_recording = True
        self.assertFalse(Application._on_hook_key(shell, "numpad_1", True, 0x61))
        self.link_sender.jump_recording = False
        self.assertFalse(Application._on_hook_key(shell, "numpad_1", False, 0x61))
        route.assert_not_called()

    def setUp(self):
        self.trigger = Trigger("alt_r", "hold", 300)
        self.rig = Rig()
        self.link_sender = self.rig.sender

    def keys(self, kind):
        return self.rig.sent(B, kind)

    def test_recording_keeps_the_trigger_local_even_while_away(self):
        for style in ("double_tap", "hold"):
            with self.subTest(style=style):
                trigger = Trigger("cmd_r", style, 300)
                self.link_sender.set_redirecting(True)
                self.link_sender.jump_recording = True
                self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True, 0xA3))
                self.link_sender.jump_recording = False
                self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True, 0xA3))
                self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", False, 0xA3))
                self.assertTrue(self.link_sender.redirecting)
                self.assertEqual(self.keys(protocol.MSG_KEYDOWN) + self.keys(protocol.MSG_KEYUP), [])

    def test_recording_keeps_typing_key_release_local_after_recorder_closes(self):
        self.link_sender.set_redirecting(True)
        self.link_sender.jump_recording = True
        self.assertFalse(dispatch(self.trigger, self.link_sender, "a", True, 0x41))
        self.link_sender.jump_recording = False
        self.assertFalse(dispatch(self.trigger, self.link_sender, "a", False, 0x41))
        self.assertEqual(self.keys(protocol.MSG_KEYDOWN) + self.keys(protocol.MSG_KEYUP), [])

    def test_cancelled_recording_discards_a_previous_half_double_tap(self):
        trigger = Trigger("cmd_r", "double_tap", 300)
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True, 0xA3))
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", False, 0xA3))
        self.link_sender.jump_recording = True
        self.link_sender.jump_recording = False
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True, 0xA3))
        self.assertFalse(self.link_sender.redirecting)

    def test_an_existing_remote_press_keeps_its_release_when_recording_starts(self):
        self.link_sender.set_redirecting(True)
        self.assertTrue(dispatch(self.trigger, self.link_sender, "a", True, 0x41))
        self.link_sender.jump_recording = True
        self.assertTrue(dispatch(self.trigger, self.link_sender, "a", False, 0x41))
        self.assertEqual(self.keys(protocol.MSG_KEYDOWN), [{"type": protocol.MSG_KEYDOWN, "data": {"key": "a"}}])
        self.assertEqual(self.keys(protocol.MSG_KEYUP), [{"type": protocol.MSG_KEYUP, "data": {"key": "a"}}])

    def test_recording_does_not_release_or_leak_a_trigger_already_claimed_by_hold(self):
        self.assertTrue(dispatch(self.trigger, self.link_sender, "alt_r", True, 0xA5))
        self.assertTrue(self.link_sender.redirecting)
        self.link_sender.jump_recording = True
        self.link_sender.jump_recording = False
        self.assertTrue(dispatch(self.trigger, self.link_sender, "alt_r", False, 0xA5))
        self.assertTrue(self.link_sender.redirecting)
        self.assertEqual(self.keys(protocol.MSG_KEYDOWN) + self.keys(protocol.MSG_KEYUP), [])

    def test_recorded_press_never_reaches_routes_but_an_earlier_routed_release_still_does(self):
        from unittest import mock
        route = mock.Mock(return_value=True)
        shell = SimpleNamespace(_trigger=self.trigger, sender=self.link_sender, _beam_capture=None,
                                _beam_physical=lambda *_args: None, _beam_input_fenced=lambda: False,
                                server=SimpleNamespace(route_key=route))
        self.link_sender.jump_recording = True
        self.assertFalse(Application._on_hook_key(shell, "a", True, 0x41))
        self.link_sender.jump_recording = False
        self.assertFalse(Application._on_hook_key(shell, "a", False, 0x41))
        route.assert_not_called()
        self.link_sender.jump_recording = True
        if sender.OWN_PLATFORM == "windows":
            self.assertTrue(Application._on_hook_key(shell, "f12", False, 0x7B))
            route.assert_called_once_with("f12", False, None)

    def test_held_trigger_key_repeat_is_not_forwarded_to_the_peer(self):
        # Physical press: the trigger claims it, redirecting turns on.
        self.assertTrue(dispatch(self.trigger, self.link_sender, "alt_r", True))
        self.assertTrue(self.link_sender.redirecting)

        # Windows autorepeats WM_KEYDOWN for as long as the key stays down.
        # The trigger's own comment says a repeat "never reaches an app";
        # it must not be forwarded to the peer as a live keystroke. Any key
        # at all is checked, not one name: the key table renames keys per peer.
        dispatch(self.trigger, self.link_sender, "alt_r", True)

        self.assertEqual(
            self.keys(protocol.MSG_KEYDOWN),
            [],
            "an autorepeat of the held trigger key was forwarded to the peer "
            "as MSG_KEYDOWN",
        )

    def test_a_lone_tap_at_home_under_double_tap_is_an_ordinary_key(self):
        trigger = Trigger("cmd_r", "double_tap", 300)
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True))
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", False))

    def test_the_trigger_is_swallowed_while_input_is_away_under_double_tap(self):
        trigger = Trigger("cmd_r", "double_tap", 300)
        self.link_sender.set_redirecting(True)
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", True))
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", False))
        self.assertEqual(self.keys(protocol.MSG_KEYDOWN) + self.keys(protocol.MSG_KEYUP), [])

    def test_the_second_taps_release_is_swallowed_after_coming_home(self):
        # Two taps while away toggle input home on the second down; that
        # tap's release must not reach Windows as a key-up with no key-down.
        trigger = Trigger("cmd_r", "double_tap", 300)
        self.link_sender.set_redirecting(True)
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", True))
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", False))
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", True))
        self.assertFalse(self.link_sender.redirecting)
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", False))
        # A later lone tap at home is an ordinary key again.
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True))
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", False))

    def test_holding_the_double_tap_trigger_at_home_never_sends_input_away(self):
        # Before 1.5.2 the second autorepeat inside the window was a double-tap, and every one
        # after flipped input again. At home the held key is an ordinary key, repeats included.
        trigger = Trigger("cmd_r", "double_tap", 300)
        for _ in range(20):
            self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", True))
            self.assertFalse(self.link_sender.redirecting)
        self.assertFalse(dispatch(trigger, self.link_sender, "cmd_r", False))
        self.assertEqual(self.rig.sent_home, [])

    def test_holding_the_double_tap_trigger_while_away_keeps_input_away(self):
        trigger = Trigger("cmd_r", "double_tap", 300)
        self.link_sender.set_redirecting(True)
        for _ in range(20):
            self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", True))
            self.assertTrue(self.link_sender.redirecting)
        self.assertTrue(dispatch(trigger, self.link_sender, "cmd_r", False))
        self.assertEqual(self.keys(protocol.MSG_KEYDOWN) + self.keys(protocol.MSG_KEYUP), [])

    def test_physical_release_never_reaches_on_key_so_no_keyup_is_sent(self):
        dispatch(self.trigger, self.link_sender, "alt_r", True)
        dispatch(self.trigger, self.link_sender, "alt_r", True)  # the repeat
        dispatch(self.trigger, self.link_sender, "alt_r", False)  # real release

        # The release is swallowed before sender.on_key ever sees it, so a
        # key-down that did leak (proven above) is never balanced by a
        # key-up -- the peer is left with a phantom held key.
        self.assertEqual(self.keys(protocol.MSG_KEYUP), [])

    def test_shortcut_off_passes_the_key_without_switching_in_each_input_state(self):
        for style in ("double_tap", "hold"):
            for state in ("local", "receiving", "redirected"):
                with self.subTest(style=style, state=state):
                    rig = Rig(crossing_methods=["edge"])
                    trigger = Trigger("alt_r", style, 300)
                    if state == "redirected":
                        rig.sender.set_redirecting(True)
                    rig.driven = state == "receiving"
                    rig.flush()
                    rig.links.sent.clear()
                    for down in (True, False) * 2:
                        self.assertEqual(dispatch(trigger, rig.sender, "alt_r", down), state == "redirected")
                    self.assertEqual(rig.sender.redirecting, state == "redirected")
                    self.assertEqual(rig.sent_home, [])
                    self.assertEqual(rig.sent(B, "focus"), [])
                    keys = [message for message in rig.sent(B) if message["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]
                    expected = [{"type": kind, "data": {"key": "alt_r"}}
                                for kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP) * 2]
                    self.assertEqual(keys, expected if state == "redirected" else [])


if __name__ == "__main__":
    unittest.main()
