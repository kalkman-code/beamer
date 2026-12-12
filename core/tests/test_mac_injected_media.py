"""Run the Mac event-tap media path without loading AppKit or Quartz."""

import ast
import logging
import queue
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from core import media_key_policy, owner, protocol
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mac_app"))
import media_keys


ROOT = Path(__file__).resolve().parents[2]


def tap_class():
    path = ROOT / "mac_app/bridge.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = {"_event_tap_input", "_handle_system_event", "_was_injected", "keyboard_redirecting"}
    methods = [node for cls in tree.body if isinstance(cls, ast.ClassDef)
               for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
    if {method.name for method in methods} != names:
        raise AssertionError("Mac event-tap methods changed")
    cls = ast.ClassDef(name="Tap", bases=[], keywords=[], body=methods, decorator_list=[])
    namespace = {"media_keys": media_keys, "media_key_policy": media_key_policy,
                 "protocol": protocol, "queue": queue, "INJECTED_MARK": 0xBEA3,
                 "_on_main_thread": lambda callback: callback(),
                 "ignored": SimpleNamespace(media=lambda name: name)}
    module = ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)
    return namespace["Tap"]


def tap():
    app = tap_class()()
    app.quartz = SimpleNamespace(
        kCGEventTapDisabledByTimeout=-2, kCGEventTapDisabledByUserInput=-1,
        kCGEventKeyDown=10, kCGEventKeyUp=11, kCGEventFlagsChanged=12,
        kCGEventMouseMoved=5, kCGEventLeftMouseDragged=6,
        kCGEventLeftMouseDown=1, kCGEventLeftMouseUp=2,
        kCGEventSourceUserData=42,
        CGEventGetIntegerValueField=lambda event, _field: event["mark"])
    app.clock = lambda: 10
    app._reset_local_screens = lambda: None
    app._route_key_event = lambda *_args: None
    app.beam_capture = SimpleNamespace(gate=SimpleNamespace(is_active=False))
    app.beam_endpoint = None
    app._handle_beam_input = lambda *_args, **_kwargs: None
    app._display_peer_visit = None
    app._shake_input_event = lambda *_args: None
    app.translator = SimpleNamespace(button_of=lambda *_args: None)
    app._handle_jump_key = lambda *_args: False
    app.receiving = False
    app.owner = owner.Owner("A", app.clock)
    app.owner.link_up("B", True)
    app.owner.set_input_mode("keyboard")
    app.owner.go("B")
    app.owner.accept("B", {"route": app.owner.route, "inputs": "keyboard"})
    app.redirecting = True
    app.gesture_translator = SimpleNamespace(wants=lambda _kind: False)
    app.system_event_converter = lambda event: (8, event["data1"])
    app.cfg = SimpleNamespace(crossing={"media_policy": "follow"})
    app.ignore_gate = SimpleNamespace(keeps=lambda *_args: False)
    app.outbound = queue.Queue()
    app._media_forwarded = set()
    app.logger = logging.getLogger(__name__)
    return app


class InjectedMedia(unittest.TestCase):
    def test_physical_media_key_still_routes_to_selected_destination(self):
        app = tap()
        event = {"mark": 0, "data1": 0xA00}
        self.assertIsNone(app._event_tap_input(None, 14, event, None))
        self.assertEqual(app.outbound.get_nowait(),
                         {"type": protocol.MSG_KEYDOWN, "data": {"key": "volume_up"}})

    def test_injected_media_press_and_release_stay_local(self):
        for data1 in (0xA00, 0xB00):
            with self.subTest(data1=data1):
                app = tap()
                event = {"mark": 0xBEA3, "data1": data1}
                self.assertIs(app._event_tap_input(None, 14, event, None), event)
                self.assertTrue(app.outbound.empty())


if __name__ == "__main__":
    unittest.main()
