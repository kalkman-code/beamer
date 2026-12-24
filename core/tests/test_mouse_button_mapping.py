"""Execute capture decisions without loading GUI or native capture libraries."""

import ast
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Optional, Tuple
import unittest

from core.tests.app_methods import load_methods

ROOT = Path(__file__).resolve().parents[2]


def capture_constants(path, namespace):
    tree = ast.parse((ROOT / path).read_text())
    names = {"BUTTON_MESSAGES", "X_BUTTONS", "_BUTTONS", "_WHEEL", "WHEEL_DELTA",
             "XI_POINTER_EMULATED", "EVDEV_BUTTONS", "WIRE_OTHER_BUTTONS"}
    nodes = [node for node in tree.body if isinstance(node, ast.Assign)
             and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
             and (node.targets[0].id in names or node.targets[0].id.startswith("WM_"))]
    nodes += [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "button_of"]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), namespace)


class ButtonMapping(unittest.TestCase):
    def setUp(self):
        self.ns = {"Optional": Optional, "Tuple": Tuple}
        capture_constants("win_app/capture_win.py", self.ns)
        capture_constants("win_app/capture_x11.py", self.ns)
        capture_constants("win_app/capture_portal.py", self.ns)

    def test_windows_side_buttons_are_back_and_forward_and_unknown_buttons_pass(self):
        button = self.ns["button_of"]
        for number, want in ((1, "back"), (2, "forward")):
            self.assertEqual(button(0x20B, number << 16), (want, True))
            self.assertEqual(button(0x20C, number << 16), (want, False))
        self.assertIsNone(button(0x20B, 3 << 16))

    def test_mac_numbering_maps_side_buttons_without_reassigning_middle(self):
        capture_constants("mac_app/bridge.py", self.ns)
        app = load_methods("mac_app/bridge.py", "QuartzEventTranslator", ("button_of",), self.ns)()
        app.quartz = NS(kCGEventLeftMouseDown=1, kCGEventLeftMouseUp=2,
                        kCGEventRightMouseDown=3, kCGEventRightMouseUp=4,
                        kCGEventOtherMouseDown=25, kCGEventOtherMouseUp=26,
                        kCGMouseEventButtonNumber=3, CGEventGetIntegerValueField=lambda event, _key: event)
        for number, name in ((2, "middle"), (3, "back"), (4, "forward"), (5, "6")):
            self.assertEqual(app.button_of(25, number), (name, True))
            self.assertEqual(app.button_of(26, number), (name, False))

    def test_x11_respects_pointer_remapping_and_replays_unconsumed_grabbed_buttons(self):
        app = load_methods("win_app/capture_x11.py", "Hooks", ("_button",), self.ns)()
        app._buttons = [9, 8]
        app._played_buttons = set()
        app._beam_controller = None
        captured, played = [], []
        app._on_mouse = lambda msg, _x, _y, data: captured.append(self.ns["button_of"](msg, data)) or False
        app._play_button = lambda logical, down: played.append((logical, down))
        for physical in (1, 2):
            app._button(physical, True, 0, True)
            app._button(physical, False, 0, True)
        self.assertEqual(captured, [("forward", True), ("forward", False), ("back", True), ("back", False)])
        self.assertEqual(played, [(9, True), (9, False), (8, True), (8, False)])

    def test_portal_side_and_extra_use_same_names_as_windows_and_mac(self):
        app = load_methods("win_app/capture_portal.py", "Hooks", ("_button",), self.ns)()
        app._buttons_down = {}
        captured = []
        app._on_mouse = lambda msg, _x, _y, data: captured.append(self.ns["button_of"](msg, data)) or True
        for code in (0x113, 0x114):
            app._button(code, True)
            app._button(code, False)
        self.assertEqual(captured, [("back", True), ("back", False), ("forward", True), ("forward", False)])


if __name__ == "__main__":
    unittest.main()
