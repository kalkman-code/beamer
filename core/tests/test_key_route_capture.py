"""Exercise native capture decisions without loading desktop frameworks."""

from types import SimpleNamespace
from typing import Optional
import logging
import threading
import unittest

from core import protocol, ways, owner
from core.tests.app_methods import load_methods
from core.tests.test_key_route_feasibility import definitions
from core.tests.test_kbsrc_mac_release_safety import controller, Q


def pause_state(app):
    state = owner.Owner("A", lambda: 1000)
    actions = []
    link = SimpleNamespace(caps={"crossing_hold_v1"}, _own_caps={"crossing_hold_v1"})
    app._lock = threading.RLock()
    app._owner = app.owner = state
    app._peers_up = {"B": link}
    app.links = SimpleNamespace(_link=lambda peer: link if peer == "B" else None)
    app._step = lambda call: actions.extend(call(state))
    app._queue = actions.extend
    app._report = lambda _actions: None
    app._arm_locked = lambda: None
    app.crossing = SimpleNamespace(reset=lambda: None)
    app.responder = app.crossing_hold_changed = None
    app.local_actions = SimpleNamespace(cancel=lambda: None, queue_hotkey=lambda _chord: False)
    type(app).crossing_paused = property(lambda _app: state.crossing_paused)
    return state, actions


class RouteCapture(unittest.TestCase):
    def test_windows_pause_chord_toggles_once_per_press_and_consumes_release(self):
        cls = load_methods("win_app/sender.py", "LinkSender", ["handle_jump_key", "toggle_pause"],
                           {"Optional": Optional, "ways": ways, "protocol": protocol})
        app = cls()
        app._config = SimpleNamespace(pause_chord="ctrl+alt+p")
        app._jump_modifiers, app._jump_pressed, app._jump_swallowed = set(), set(), set()
        app.jump_recording = app.crossing_paused = False
        app.driven = lambda: False
        app._entries, app.local_actions = [], None
        returned = []
        app.set_redirecting = returned.append
        pause_state(app)
        for key in ("ctrl", "alt"):
            self.assertFalse(app.handle_jump_key(key, True))
        self.assertTrue(app.handle_jump_key("p", True, 80))
        self.assertTrue(app.crossing_paused)
        self.assertTrue(app.handle_jump_key("p", True, 80))
        self.assertTrue(app.crossing_paused)
        self.assertTrue(app.handle_jump_key("p", False, 80))
        self.assertTrue(app.handle_jump_key("p", True, 80))
        self.assertFalse(app.crossing_paused)
        self.assertTrue(app.handle_jump_key("p", False, 80))
        self.assertEqual(returned, [])
        app._config.pause_chord = ""
        self.assertFalse(app.handle_jump_key("p", True, 80))
        self.assertFalse(app.handle_jump_key("p", False, 80))
        self.assertFalse(app.crossing_paused)
        app._config.pause_chord = "ctrl+alt+p"
        app._jump_modifiers.clear()
        self.assertFalse(app.handle_jump_key("p", True, 80))
        for key in ("ctrl", "alt"):
            app.handle_jump_key(key, True)
        self.assertFalse(app.handle_jump_key("p", True, 80))
        self.assertFalse(app.crossing_paused)
        self.assertFalse(app.handle_jump_key("p", False, 80))

    def test_mac_pause_chord_toggles_once_per_press_and_consumes_release(self):
        cls = load_methods("mac_app/bridge.py", "KVMController", ["_handle_jump_key", "toggle_pause"],
                           {"ways": ways, "protocol": protocol, "SPECIAL_KEY_NAMES": {}, "PRINTABLE_KEY_FALLBACKS": {35: "p"}})
        app = cls()
        app.quartz = Q
        app.cfg = SimpleNamespace(crossing={"pause_chord": "ctrl+alt+p"})
        app._jump_swallowed = set()
        app.jump_recording = app.crossing_paused = app.receiving = False
        app.book = SimpleNamespace(peers=lambda: [])
        app.local_actions = SimpleNamespace(queue_hotkey=lambda _chord: False)
        returned = []
        app.set_redirecting = returned.append
        pause_state(app)
        event = {Q.kCGKeyboardEventKeycode: 35,
                 "flags": Q.kCGEventFlagMaskControl | Q.kCGEventFlagMaskAlternate}
        self.assertTrue(app._handle_jump_key(Q.kCGEventKeyDown, event))
        self.assertTrue(app.crossing_paused)
        repeat = {**event, Q.kCGKeyboardEventAutorepeat: 1}
        self.assertTrue(app._handle_jump_key(Q.kCGEventKeyDown, repeat))
        self.assertTrue(app.crossing_paused)
        self.assertTrue(app._handle_jump_key(Q.kCGEventKeyUp, event))
        self.assertTrue(app._handle_jump_key(Q.kCGEventKeyDown, event))
        self.assertFalse(app.crossing_paused)
        self.assertTrue(app._handle_jump_key(Q.kCGEventKeyUp, event))
        self.assertEqual(returned, [])
        app.cfg.crossing["pause_chord"] = ""
        self.assertFalse(app._handle_jump_key(Q.kCGEventKeyDown, event))
        self.assertFalse(app._handle_jump_key(Q.kCGEventKeyUp, event))
        self.assertFalse(app.crossing_paused)
        app.cfg.crossing["pause_chord"] = "ctrl+alt+p"
        self.assertFalse(app._handle_jump_key(Q.kCGEventKeyDown, repeat))
        self.assertFalse(app.crossing_paused)

    def test_pause_on_both_capture_engines_keeps_remote_press_ownership(self):
        for path, name in (("mac_app/bridge.py", "KVMController"), ("win_app/sender.py", "LinkSender")):
            with self.subTest(path=path):
                cls = load_methods(path, name, ["toggle_pause"], {"protocol": protocol})
                app = cls()
                state, actions = pause_state(app)
                state.link_up("B", True)
                state.go("B")
                state.accept("B", {"route": state.route})
                for message in (protocol.key_msg("keydown", "ctrl"), protocol.key_msg("keydown", "a"),
                                {"type": "mousedown", "data": {"button": "left"}}):
                    state.input(message)
                held = dict(state._pressed["B"])
                self.assertFalse(app.toggle_pause())
                self.assertTrue(state.crossing_hold_pending)
                self.assertEqual(state.on, "B")
                request = actions[-1].message["data"]
                state.crossing_hold_result("B", dict(request, accepted=True, local_held=False))
                self.assertTrue(app.crossing_paused)
                self.assertEqual(state._pressed["B"], held)
                app.toggle_pause()
                request = actions[-1].message["data"]
                state.crossing_hold_result("B", dict(request, accepted=True, local_held=False))
                self.assertFalse(app.crossing_paused)
                self.assertEqual(state._pressed["B"], held)
                self.assertTrue(all(action.message["type"] == "crossing_hold" for action in actions))

    def test_windows_default_home_chord_returns_input_and_consumes_release(self):
        cls = load_methods("win_app/sender.py", "LinkSender", ["handle_jump_key"],
                           {"Optional": Optional, "ways": ways, "protocol": protocol})
        app = cls()
        app._config = SimpleNamespace()
        app._owner = SimpleNamespace(away=True)
        app._jump_modifiers, app._jump_pressed, app._jump_swallowed = set(), set(), set()
        app.jump_recording = False
        app.driven = lambda: False
        app._entries = []
        app.local_actions = None
        app.set_redirecting = lambda away: setattr(app._owner, "away", away)
        for key in ("ctrl", "alt", "shift"):
            self.assertFalse(app.handle_jump_key(key, True))
        self.assertTrue(app.handle_jump_key("h", True))
        self.assertFalse(app._owner.away)
        self.assertTrue(app.handle_jump_key("h", False))

    def mac(self, decision):
        media = definitions("mac_app/media_keys.py", {
            "NX_SUBTYPE_AUX_CONTROL_BUTTONS", "NX_KEY_NAMES", "_KEY_STATE_DOWN", "decode"})
        cls = load_methods("mac_app/bridge.py", "KVMController", ["_route_key_event"], {
            "media_keys": SimpleNamespace(NX_SYSDEFINED_EVENT_TYPE=14, decode=media["decode"]),
            "SPECIAL_KEY_NAMES": {122: "f1", 53: "esc"}, "_on_main_thread": lambda call: call()})
        app = cls()
        app.quartz = Q
        app.calls = []
        app.responder = SimpleNamespace(route_key=lambda *args, **kwargs:
                                        app.calls.append((args, kwargs)) or decision)
        app.system_event_converter = lambda event: (8, event["data1"])
        return app

    def test_mac_media_goes_to_router_while_input_is_home(self):
        app = self.mac(True)
        self.assertIs(app._route_key_event(14, {"data1": (16 << 16) | (0x0A << 8)}), True)
        self.assertEqual(app.calls, [(("media_play_pause", True), {})])

    def test_mac_function_key_release_and_local_fallback_remain_distinct(self):
        app = self.mac(False)
        self.assertIs(app._route_key_event(Q.kCGEventKeyUp, {Q.kCGKeyboardEventKeycode: 122}), False)
        self.assertEqual(app.calls, [(("f1", False), {})])
        self.assertIsNone(app._route_key_event(Q.kCGEventMouseMoved, {}))

    def test_mac_routes_before_receiving_guard_and_never_routes_injected_events(self):
        app = controller()
        app.receiving = True
        app._route_key_event = lambda *_args: True
        app._reset_local_screens = lambda: None
        event = {Q.kCGKeyboardEventKeycode: 122}
        self.assertIsNone(app._event_tap_callback(None, Q.kCGEventKeyDown, event, None))
        app._was_injected = lambda _event: True
        app._route_key_event = lambda *_args: self.fail("injected key must not be routed")
        self.assertIs(app._event_tap_callback(None, Q.kCGEventKeyDown, event, None), event)

    def windows(self, decision, linux=False):
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", [
            "_on_hook_key", "_beam_physical", "_beam_input_fenced"], {
            "Optional": Optional, "OWN_PLATFORM": "linux" if linux else "windows",
            "TextInput": type("TextInput", (), {}), "DeadKey": type("DeadKey", (), {})})
        app = cls()
        app.server = SimpleNamespace(route_key=lambda *_args, **_kwargs: decision)
        app._beam_capture = None
        app.beam_endpoint = None
        app.sender = SimpleNamespace(handle_jump_key=lambda *_args: False, shortcut_armed=False,
                                     on_key=lambda *_args: True, jump_recording=False)
        app._trigger = SimpleNamespace(disarmed=lambda *_args: None)
        return app

    def test_windows_local_fallback_bypasses_normal_keyboard_redirection(self):
        self.assertFalse(self.windows(False)._on_hook_key("f1", True))
        self.assertTrue(self.windows(True)._on_hook_key("f1", True))
        self.assertTrue(self.windows(None)._on_hook_key("f1", True))

    def test_linux_observation_cannot_suppress_or_route_local_key(self):
        app = self.windows(True, linux=True)
        app.server.route_key = lambda *_args: self.fail("raw observation must not route")
        self.assertTrue(app._on_hook_key("f1", True))

    def failed_hook(self, message_error=False):
        events = []
        def fail(*_args):
            raise RuntimeError("synthetic hook failure")
        namespace = dict(
            _LL_HOOK_PROC=lambda proc: proc, _WNDPROC=lambda proc: proc, _WINEVENTPROC=lambda proc: proc,
            kernel32=SimpleNamespace(GetModuleHandleW=lambda _: 1, GetCurrentThreadId=lambda: 1,
                GetCurrentThread=lambda: 1, SetThreadPriority=lambda *_: True),
            user32=SimpleNamespace(GetCursorPos=lambda _: False,
                SetWindowsHookExW=(lambda *_: 1) if message_error else fail,
                GetMessageW=lambda *_: -1, TranslateMessage=lambda *_: None,
                DispatchMessageW=lambda *_: None,
                UnhookWindowsHookEx=lambda _: None, DestroyWindow=lambda _: None,
                SetWinEventHook=lambda *_: 1, UnhookWinEvent=lambda _: None),
            POINT=lambda: None, MSG=lambda: None, read_caps_lock=lambda: False,
            ctypes=SimpleNamespace(byref=lambda value: value, get_last_error=lambda: 1,
                WinError=lambda _: RuntimeError("synthetic message-loop failure")),
            THREAD_PRIORITY_HIGHEST=2, WH_KEYBOARD_LL=13, WH_MOUSE_LL=14,
            EVENT_SYSTEM_DESKTOPSWITCH=0x20, WINEVENT_OUTOFCONTEXT=0,
            _create_message_window=lambda *_: 1, _register_raw_mouse=lambda _: None,
            _unregister_window_class=lambda _: events.append("cleanup"),
            LOGGER=logging.getLogger(__name__), receiver=SimpleNamespace(snapshot_only_thread=lambda: None))
        cls = load_methods("win_app/capture_win.py", "Hooks", ["_run"], namespace)
        hooks = cls()
        hooks._keyboard_proc = hooks._mouse_proc = hooks._window_proc = lambda *_: None
        hooks._desktop_proc = lambda *_: None
        hooks._desktop_hook = None
        hooks._touchpad = None
        hooks._key_names, hooks._dead_keys_swallowed, hooks._composed_local = {}, set(), set()
        hooks._handles, hooks._text_keyups_swallowed = [], set()
        hooks._ready = threading.Event()
        hooks._state = SimpleNamespace(caps_lock=False)
        hooks._failure = None
        hooks.on_failure = lambda error: events.append(str(error))
        with self.assertLogs(__name__, "ERROR"):
            hooks._run()
        return events

    def test_windows_hook_failure_notifies_owner_after_cleanup_to_release_routes(self):
        events = self.failed_hook()
        self.assertEqual(events, ["cleanup", "synthetic hook failure"])

    def test_windows_message_error_cancels_routes_instead_of_silently_exiting(self):
        events = self.failed_hook(message_error=True)
        self.assertEqual(events, ["cleanup", "synthetic message-loop failure"])


if __name__ == "__main__":
    unittest.main()
