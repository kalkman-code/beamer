"""Press-origin regressions exercised without native capture or UI imports."""

import logging
import threading
import unittest
from types import SimpleNamespace
from typing import Optional

from core import ignored, keytable, media_key_policy, owner, protocol, return_edge, special_keys
from core.tests.app_methods import load_methods


HERE, PEER = b"A" * 16, b"B" * 16


def sender(mode="both", platform="macos", source_platform="win32"):
    namespace = dict(Optional=Optional, owner_module=owner, ignored=ignored, protocol=protocol,
                     sys=SimpleNamespace(platform=source_platform), special_keys=special_keys,
                     keytable=keytable, return_edge=return_edge, LOGGER=logging.getLogger(__name__),
                     MEDIA_KEYS=media_key_policy.MEDIA_KEYS, media_key_policy=media_key_policy,
                     PHYSICAL={"cmd": "ctrl", "cmd_r": "ctrl_r", "ctrl": "cmd", "ctrl_r": "cmd_r"},
                     _at_edge=lambda _edge: "")
    cls = load_methods("win_app/sender.py", "LinkSender", (
        "on_key", "on_button", "_key_data", "_input", "_input_tap", "_moved", "_headless_input"), namespace)
    cls._key_data = staticmethod(cls._key_data)
    app = cls()
    app._owner = owner.Owner(HERE, lambda: 1000)
    app._owner.link_up(PEER, True)
    app._owner.set_input_mode(mode)
    app._owner.go(PEER)
    app._owner.accept(PEER, {"route": app._owner.route, **({"inputs": mode} if mode != "both" else {})})
    app._keys_down, app._buttons_held = {}, set()
    app._config = SimpleNamespace(media_policy=media_key_policy.DEFAULT)
    app._headless_runtime = None
    app._media_forwarded = set()
    app._intent_keys_up, app._intent_windows_up, app._input_method_tap_releases = set(), set(), set()
    app._pending_windows_key = None
    app._shake_detector = None
    app._lock = threading.RLock()
    app._ignore_gate = ignored.Gate()
    app._peers = {PEER: {"platform": platform}}
    app._live = lambda: True
    app._mouse_shortcut = lambda *_args: False
    app._send_pending_windows_key = lambda: None
    app._pin_point = None
    app._drag_spent_edge = False
    app._models = []
    app._desktop_module = lambda: SimpleNamespace(cursor_position=lambda: (0, 0))
    app._name = lambda _peer: "Synthetic peer"
    app._arm_locked = lambda: None
    app._report_redirecting = lambda _value: None
    app._report_arrival = lambda *_args, **_kwargs: None
    app.actions = []
    app._queue = app.actions.extend

    def report(actions):
        for action in actions:
            if isinstance(action, owner.Moved):
                app._moved(action)

    app._report = report
    return app


def take(app, mode):
    actions = app._owner.set_input_mode(mode)
    app._queue(actions)
    app._report(actions)
    actions = app._owner.go(PEER)
    app._queue(actions)
    app._report(actions)
    app._owner.accept(PEER, {"route": app._owner.route, **({"inputs": mode} if mode != "both" else {})})


def messages(app):
    sent = [(action.message["type"], action.message.get("data", {}).get("key"))
            for action in app.actions if isinstance(action, owner.Send)
            and action.message["type"] in ("keydown", "keyup")]
    app.actions.clear()
    return sent


class ReleaseSafety(unittest.TestCase):
    def test_local_ime_hold_cannot_repeat_into_a_new_remote_keyboard_owner(self):
        for source in ("win32", "linux"):
            for name, code in (("hangul", 0x15), ("hanja", 0x19), ("hangul", None)):
                with self.subTest(source=source, name=name, code=code):
                    app = sender("mouse", source_platform=source)
                    self.assertFalse(app.on_key(name, True, code))
                    take(app, "keyboard")
                    messages(app)
                    self.assertFalse(app.on_key(name, True, code))
                    self.assertFalse(app.on_key(name, False, code))
                    self.assertEqual(messages(app), [])
                    self.assertEqual(app._keys_down, {})
                    self.assertTrue(app.on_key(name, True, code))
                    self.assertTrue(app.on_key(name, False, code))
                    self.assertEqual(messages(app), [("keydown", name), ("keyup", name)])

    def test_remote_ime_hold_repeats_and_release_stay_consumed_after_mode_change(self):
        for source in ("win32", "linux"):
            for name, code in (("hangul", 0x15), ("hanja", 0x19), ("hangul", None)):
                with self.subTest(source=source, name=name, code=code):
                    app = sender("keyboard", source_platform=source)
                    self.assertTrue(app.on_key(name, True, code))
                    self.assertEqual(messages(app), [("keydown", name), ("keyup", name)])
                    self.assertTrue(app.on_key(name, True, code))
                    self.assertEqual(messages(app), [])
                    take(app, "mouse")
                    messages(app)
                    self.assertTrue(app.on_key(name, True, code))
                    self.assertTrue(app.on_key(name, False, code))
                    self.assertEqual(messages(app), [])
                    self.assertEqual(app._keys_down, {})
                    self.assertFalse(app.on_key(name, True, code))
                    self.assertFalse(app.on_key(name, False, code))

    def test_x11_local_ime_repeat_replay_keeps_the_original_press_local(self):
        app = sender("mouse", source_platform="linux")
        cls = load_methods("win_app/capture_x11.py", "Hooks", ("_key",),
                           dict(Optional=Optional, KEYCODE_OFFSET=8, VK_TO_NAME={122: "hangul"},
                                keytable=keytable))
        hook = cls()
        hook._names_down, hook._ime_repeat_handled = {}, {}
        hook._route_down, hook._route_codes = set(), set()
        hook._route_callback = None
        hook._played_keys = set()
        hook._beam_controller = None
        hook._on_key = app.on_key
        replayed = []
        hook._play_key = lambda key, down: replayed.append((key, down))
        hook._key(130, True, 0, 0, swallowed=True)
        take(app, "keyboard")
        messages(app)
        hook._key(130, True, 0, 0, swallowed=True, repeat=True)
        hook._key(130, False, 0, 0, swallowed=True)
        self.assertEqual(messages(app), [])
        self.assertEqual(replayed, [(130, True), (130, True), (130, False)])
        self.assertEqual(hook._ime_repeat_handled, {})
        self.assertEqual(hook._names_down, {})
        self.assertEqual(hook._route_down, set())

    def test_retained_release_cannot_leave_an_active_remote_press_held(self):
        app = sender("keyboard")
        app.on_key("a", True, 0x41)
        app._ignore_gate.reset()
        app._ignore_gate.configure(["key:65"])
        self.assertTrue(app.on_key("a", False, 0x41))
        self.assertEqual(messages(app), [("keydown", "a"), ("keyup", "a")])
        self.assertEqual(app._owner.pressed_keys, frozenset())

    def test_local_press_keeps_original_spelling_after_keyboard_becomes_remote(self):
        app = sender("mouse")
        self.assertFalse(app.on_key("A", True, 0x41, "a"))
        take(app, "keyboard")
        messages(app)
        self.assertFalse(app.on_key("a", False, 0x41, "a"))
        self.assertEqual(messages(app), [])
        self.assertEqual(app._keys_down, {})

    def test_remote_release_is_swallowed_after_mode_and_layout_change(self):
        app = sender("keyboard")
        self.assertTrue(app.on_key("A", True, 0x41, "a"))
        self.assertEqual(messages(app), [("keydown", "A")])
        take(app, "mouse")
        self.assertEqual(messages(app), [("keyup", "A")])
        self.assertTrue(app.on_key("a", False, 0x41, "a"))
        self.assertEqual(messages(app), [])
        self.assertEqual(app._keys_down, {})

    def test_ignored_release_drains_gate_after_mode_changes(self):
        app = sender("keyboard")
        app._ignore_gate.configure(["key:65"])
        self.assertFalse(app.on_key("a", True, 0x41))
        take(app, "mouse")
        app._ignore_gate.configure([])
        self.assertFalse(app.on_key("a", False, 0x41))
        take(app, "keyboard")
        messages(app)
        self.assertTrue(app.on_key("a", True, 0x41))
        self.assertTrue(app.on_key("a", False, 0x41))
        self.assertEqual(messages(app), [("keydown", "a"), ("keyup", "a")])

    def test_new_ignore_rule_after_remote_release_cannot_leak_physical_release_here(self):
        app = sender("keyboard")
        app.on_key("a", True, 0x41)
        take(app, "mouse")
        messages(app)
        app._ignore_gate.configure(["key:65"])
        self.assertTrue(app.on_key("a", False, 0x41))
        self.assertEqual(messages(app), [])

    def test_new_ignore_rule_after_local_press_does_not_poison_next_remote_press(self):
        app = sender("mouse")
        app.on_key("a", True, 0x41)
        take(app, "keyboard")
        app._ignore_gate.configure(["key:65"])
        self.assertFalse(app.on_key("a", False, 0x41))
        app._ignore_gate.configure([])
        messages(app)
        app.on_key("a", True, 0x41)
        app.on_key("a", False, 0x41)
        self.assertEqual(messages(app), [("keydown", "a"), ("keyup", "a")])

    def test_retained_mouse_release_drains_gate_after_pointer_becomes_local(self):
        app = sender("mouse")
        app._ignore_gate.configure(["button:left"])
        self.assertFalse(app.on_button("left", True))
        take(app, "keyboard")
        app._ignore_gate.configure([])
        self.assertFalse(app.on_button("left", False))
        take(app, "mouse")
        app.actions.clear()
        self.assertTrue(app.on_button("left", True))
        self.assertTrue(app.on_button("left", False))
        self.assertEqual([action.message["type"] for action in app.actions if isinstance(action, owner.Send)],
                         ["mousedown", "mouseup"])

    def test_new_ignore_rule_on_local_mouse_release_does_not_poison_next_remote_press(self):
        app = sender("keyboard")
        self.assertFalse(app.on_button("left", True))
        take(app, "mouse")
        app._ignore_gate.configure(["button:left"])
        self.assertFalse(app.on_button("left", False))
        app._ignore_gate.configure([])
        app.actions.clear()
        self.assertTrue(app.on_button("left", True))
        self.assertTrue(app.on_button("left", False))
        self.assertEqual([action.message["type"] for action in app.actions if isinstance(action, owner.Send)],
                         ["mousedown", "mouseup"])

    def test_retained_key_cannot_cancel_an_outgoing_file_drag(self):
        app = sender("keyboard")
        calls = []
        app.file_drag = SimpleNamespace(service=SimpleNamespace(source_input=calls.append))
        app._ignore_gate.configure(["key:27"])
        self.assertFalse(app.on_key("esc", True, 0x1b))
        self.assertFalse(app.on_key("esc", False, 0x1b))
        self.assertEqual(calls, [])

    def test_consumed_intent_releases_drain_after_keyboard_becomes_local(self):
        app = sender("keyboard")
        app.on_key("ctrl", True, 0x5b)
        app.on_key("s", True, 0x53)
        self.assertEqual(messages(app), [("keydown", "spotlight"), ("keyup", "spotlight")])
        take(app, "mouse")
        messages(app)
        self.assertTrue(app.on_key("s", False, 0x53))
        self.assertTrue(app.on_key("ctrl", False, 0x5b))
        self.assertEqual(app._intent_keys_up, set())
        self.assertEqual(app._intent_windows_up, set())

    def test_tapped_input_method_release_is_consumed_after_mode_changes(self):
        app = sender("keyboard", platform="linux")
        self.assertTrue(app.on_key("hangul", True, 0x15))
        messages(app)
        take(app, "mouse")
        messages(app)
        self.assertTrue(app.on_key("hangul", False, 0x15))
        self.assertEqual(app._input_method_tap_releases, set())
        self.assertEqual(messages(app), [])

    def test_buffered_windows_key_is_cancelled_on_ownership_change(self):
        app = sender("keyboard")
        app.on_key("ctrl", True, 0x5b)
        take(app, "mouse")
        self.assertIsNone(app._pending_windows_key)
        self.assertTrue(app.on_key("ctrl", False, 0x5b))
        take(app, "keyboard")
        messages(app)
        app.on_key("s", True, 0x53)
        app.on_key("s", False, 0x53)
        self.assertEqual(messages(app), [("keydown", "s"), ("keyup", "s")])

    def test_retained_windows_key_cannot_activate_remote_intent(self):
        app = sender("keyboard")
        app._ignore_gate.configure(["key:91"])
        self.assertFalse(app.on_key("ctrl", True, 0x5b))
        app._ignore_gate.configure([])
        app.on_key("s", True, 0x53)
        app.on_key("s", False, 0x53)
        self.assertFalse(app.on_key("ctrl", False, 0x5b))
        self.assertEqual(messages(app), [("keydown", "s"), ("keyup", "s")])

    def test_local_ctrl_cannot_cancel_remote_windows_shortcut(self):
        app = sender("mouse")
        self.assertFalse(app.on_key("cmd", True, 0xa2))
        take(app, "keyboard")
        messages(app)
        app.on_key("ctrl", True, 0x5b)
        app.on_key("s", True, 0x53)
        app.on_key("s", False, 0x53)
        app.on_key("ctrl", False, 0x5b)
        self.assertFalse(app.on_key("cmd", False, 0xa2))
        self.assertEqual(messages(app), [("keydown", "spotlight"), ("keyup", "spotlight")])

    def test_linux_windows_modifier_chords_preserve_both_modifiers(self):
        for modifier_first in (True, False):
            app = sender("keyboard", platform="linux")
            keys = [("alt", 0xa4), ("ctrl", 0x5b)]
            if not modifier_first:
                keys.reverse()
            for key, vk in keys:
                app.on_key(key, True, vk)
            app.on_key("s", True, 0x53)
            app.on_key("s", False, 0x53)
            for key, vk in reversed(keys):
                app.on_key(key, False, vk)
            sent = messages(app)
            self.assertIn(("keydown", "s"), sent)
            self.assertIn(("keyup", "s"), sent)
            self.assertFalse(any(key == "spotlight" for _, key in sent))


if __name__ == "__main__":
    unittest.main()
