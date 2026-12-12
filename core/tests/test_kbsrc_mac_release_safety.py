"""Run the native tap's decisions through selected AST nodes, with no GUI imports."""

import logging
import queue
import unittest
from types import SimpleNamespace

from core import ignored, owner, protocol
from core.tests.app_methods import load_methods
from core.tests.test_mobile_pairing_config import MAC_CONFIG, selected_nodes


Q = selected_nodes("mac_app/tests/bridge_fakes.py", ("FakeQuartz",), {})["FakeQuartz"]


def controller(mode="keyboard"):
    cls = load_methods("mac_app/bridge.py", "KVMController", (
        "_event_tap_callback", "_event_tap_callback_inner", "_event_tap_input", "_recording_key_event",
        "_drag19_trace_gate",
        "_remember_press", "_captured_press", "_after_home_presses", "_enqueue_control", "_process_outbound"),
        dict(protocol=protocol, ignored=ignored, queue=queue, owner_module=owner,
             media_keys=SimpleNamespace(NX_SYSDEFINED_EVENT_TYPE=-1),
             INPUT_METHOD_KEY_CODES=frozenset((0x66, 0x68)), CAPS_LOCK_KEY_CODE=0x39))
    cls.keyboard_redirecting = property(lambda self: self.redirecting and self.owner.sends("keyboard"))
    cls.pointer_redirecting = property(lambda self: self.redirecting and self.owner.sends("mouse"))
    app = cls()
    app.quartz, app.clock, app.logger = Q, lambda: 1000, logging.getLogger(__name__)
    app.owner = owner.Owner("A", app.clock)
    app.owner.link_up("B", True)
    app.owner.set_input_mode(mode)
    app.owner.go("B")
    app.owner.accept("B", {"route": app.owner.route, "inputs": mode})
    app.redirecting, app.receiving = True, False
    app._display_peer_visit = None
    app._headless_runtime = None
    app._drag19_trace_until = 0.0
    app._home_releases, app._carried_releases = set(), set()
    app.cfg = MAC_CONFIG["Config"](host="192.0.2.10", port=protocol.DEFAULT_PORT,
                                   auth_token="synthetic-token", input_mode=mode,
                                   crossing={"methods": []})
    app.beam_capture = SimpleNamespace(gate=SimpleNamespace(is_active=False))
    app.beam_endpoint = None
    app._was_injected = lambda _event: False
    app._handle_beam_input = lambda *_args, **_kwargs: None
    app._link_of = lambda _peer: None
    app._shake_input_event = lambda *_args: None
    app._shake_motion = lambda *_args: False
    app._mouse_shortcut = app._handle_jump_key = lambda *_args: False
    app.gesture_translator = SimpleNamespace(wants=lambda _kind: False)
    app.ignore_gate = ignored.Gate(app.cfg.ignored_inputs,
                                   mouse_only=app.cfg.mouse_only or app.cfg.input_mode == "mouse")
    app._home_presses = set()
    app._captured_presses, app._local_presses = {}, {}
    app.outbound = queue.Queue()
    app.errors, app.actions = [], []
    app._return_local = lambda: app.errors.append("tap failed")
    app._repair_redirecting_disagreement = lambda: app.errors.append("owner mismatch")
    def connection_failed(reason):
        app.errors.append(reason)
        app.actions.extend(app.owner.go(None))
        app.redirecting = False
        app.ignore_gate.reset()

    app._connection_failed = connection_failed
    app._handle_local_mouse = lambda _kind, event: event
    app._step = lambda call: app.actions.extend(call(app.owner))
    app.trigger_code = 61
    app._jump_swallowed = set()
    app._recording_keys = set()
    app._recording_claimed_keys = set()
    app._trigger_press_claimed = False
    app.jump_recording = False
    held = {}

    def key_result(kind, event, trigger_code, key_map, compose=True):
        down, code = kind == Q.kCGEventKeyDown, event[Q.kCGKeyboardEventKeycode]
        if down:
            name = held.setdefault(code, event.get("unicode", "a"))
        else:
            name = held.pop(code, event.get("unicode", "a"))
        return SimpleNamespace(is_trigger=False, is_down=down,
                               is_repeat=bool(event.get(Q.kCGKeyboardEventAutorepeat)),
                               messages=[protocol.key_msg("keydown" if down else "keyup", name)])

    def button(kind, _event):
        return ("left", kind == Q.kCGEventLeftMouseDown) if kind in (
            Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp) else None

    app.translator = SimpleNamespace(key_result=key_result, button_of=button, reset_spelling=held.clear,
        movement_event_types=set(),
        mouse_messages=lambda kind, event, **_kwargs: [{"type": "mousedown" if button(kind, event)[1]
            else "mouseup", "data": {"button": "left"}}])
    return app


def tap_key(app, down, text="a", repeat=False):
    event = {Q.kCGKeyboardEventKeycode: 0, "unicode": text, Q.kCGKeyboardEventAutorepeat: int(repeat)}
    kind = Q.kCGEventKeyDown if down else Q.kCGEventKeyUp
    return event, app._event_tap_callback(None, kind, event, None)


def flush(app):
    while not app.outbound.empty():
        app._process_outbound(app.outbound.get_nowait())


def mode(app, value):
    app.actions.extend(app.owner.set_input_mode(value))
    app.cfg.input_mode = value
    app.ignore_gate.configure(app.ignore_gate.entries,
                              mouse_only=app.cfg.mouse_only or value == "mouse")
    app.ignore_gate.reset()
    app.owner.go("B")
    app.owner.accept("B", {"route": app.owner.route, "inputs": value})
    app.translator.reset_spelling()


class MacReleaseSafety(unittest.TestCase):
    def test_ignored_local_key_and_button_keep_route_through_a_full_mode_cycle(self):
        app = controller()
        app.ignore_gate.configure(["key:0"])
        event, result = tap_key(app, True, "A")
        self.assertIs(result, event)
        mode(app, "mouse")
        mode(app, "keyboard")
        app.ignore_gate.configure([])
        event, result = tap_key(app, False, "a")
        self.assertIs(result, event)
        self.assertTrue(app.outbound.empty())
        self.assertIsNone(tap_key(app, True)[1])
        self.assertIsNone(tap_key(app, False)[1])
        app = controller("mouse")
        app.ignore_gate.configure(["button:left"])
        event = {}
        self.assertIs(app._event_tap_callback(None, Q.kCGEventLeftMouseDown, event, None), event)
        mode(app, "keyboard")
        mode(app, "mouse")
        app.ignore_gate.configure([])
        self.assertIs(app._event_tap_callback(None, Q.kCGEventLeftMouseUp, event, None), event)
        self.assertTrue(app.outbound.empty())
        self.assertEqual(app.errors, [])

    def test_captured_key_and_button_overflow_uses_the_fail_home_path(self):
        for pointer in (False, True):
            with self.subTest(pointer=pointer):
                app = controller("mouse" if pointer else "keyboard")
                if pointer:
                    app._event_tap_callback(None, Q.kCGEventLeftMouseDown, {}, None)
                else:
                    tap_key(app, True)
                flush(app)
                app.outbound = queue.Queue(maxsize=1)
                app.outbound.put_nowait({"type": "mousemove", "data": {"dx": 1, "dy": 0}})
                if pointer:
                    result = app._event_tap_callback(None, Q.kCGEventLeftMouseUp, {}, None)
                else:
                    result = tap_key(app, False)[1]
                self.assertIsNone(result)
                self.assertFalse(app.redirecting)
                self.assertIsNone(app.owner.on)
                self.assertEqual(app.errors, ["outbound event queue filled"])

    def test_remote_release_remains_consumed_after_mode_ignore_and_layout_change(self):
        app = controller()
        self.assertIsNone(tap_key(app, True, "A")[1])
        flush(app)
        mode(app, "mouse")
        app.ignore_gate.configure(["key:0"])
        self.assertIsNone(tap_key(app, False, "a")[1])
        flush(app)
        self.assertNotIn(("key", "A"), app.owner._swallow)
        self.assertEqual(app.errors, [])

    def test_local_repeat_and_release_stay_local_after_mode_change(self):
        app = controller("mouse")
        event, result = tap_key(app, True, "A")
        self.assertIs(result, event)
        mode(app, "keyboard")
        event, result = tap_key(app, True, "a", repeat=True)
        self.assertIs(result, event)
        event, result = tap_key(app, False, "a")
        self.assertIs(result, event)
        self.assertTrue(app.outbound.empty())
        self.assertEqual(app.errors, [])

    def test_ignored_key_release_clears_local_gate_during_mouse_only_mode(self):
        app = controller()
        app.ignore_gate.configure(["key:0"])
        event, result = tap_key(app, True)
        self.assertIs(result, event)
        mode(app, "mouse")
        app.ignore_gate.configure([])
        event, result = tap_key(app, False)
        self.assertIs(result, event)
        mode(app, "keyboard")
        self.assertIsNone(tap_key(app, True)[1])
        self.assertEqual(app.errors, [])

    def test_retained_release_is_queued_after_pending_press_and_marker_is_stripped(self):
        app = controller()
        tap_key(app, True)
        app.ignore_gate.reset()
        app.ignore_gate.configure(["key:0"])
        self.assertIsNone(tap_key(app, False)[1])
        pending = list(app.outbound.queue)
        self.assertEqual([message["type"] for message in pending], ["keydown", "keyup"])
        self.assertTrue(pending[1].get("_retained"))
        flush(app)
        self.assertEqual(app.owner.pressed_keys, frozenset())
        self.assertTrue(all("_retained" not in action.message for action in app.actions
                            if isinstance(action, owner.Send)))
        self.assertEqual(app.errors, [])

    def test_remote_button_release_remains_consumed_after_pointer_becomes_local(self):
        app = controller("mouse")
        self.assertIsNone(app._event_tap_callback(None, Q.kCGEventLeftMouseDown, {}, None))
        flush(app)
        mode(app, "keyboard")
        app.ignore_gate.configure(["button:left"])
        self.assertIsNone(app._event_tap_callback(None, Q.kCGEventLeftMouseUp, {}, None))
        flush(app)
        self.assertNotIn(("button", "left"), app.owner._swallow)
        self.assertEqual(app.errors, [])


if __name__ == "__main__":
    unittest.main()
