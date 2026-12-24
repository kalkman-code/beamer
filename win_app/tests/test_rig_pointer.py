import ast
import ctypes
import re
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import capture_win
from input_injector import INJECTED_MARK

ROOT = Path(__file__).resolve().parents[2]
MARK = runpy.run_path(str(ROOT / "tools" / "rig_pointer_build.py"))["MARK"]


class HookPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MouseData(ctypes.Structure):
    _fields_ = [("pt", HookPoint), ("mouseData", ctypes.c_ulong), ("flags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class HookCase(unittest.TestCase):
    def send(self, extra, *, mark, message=capture_win.WM_MOUSEMOVE, taken=False, flags=capture_win.LLMHF_INJECTED):
        self.on_mouse = Mock(return_value=taken)
        self.on_own = Mock(return_value=False)
        self.on_seam = Mock(return_value=(99, 50))
        self.user32 = Mock()
        self.user32.CallNextHookEx.return_value = 77
        self.user32.SetCursorPos.return_value = 1
        hooks = capture_win.Hooks(Mock(), self.on_mouse, Mock(), on_seam=self.on_seam,
                                  on_own_motion=self.on_own)
        hooks.sync_pointer_position((95, 50))
        data = MouseData(HookPoint(105, 50), 0, flags, 0, extra)
        with patch.object(capture_win, "MSLLHOOKSTRUCT", MouseData, create=True), \
                patch.object(capture_win, "POINT", HookPoint, create=True), \
                patch.object(capture_win, "RIG_POINTER_MARK", mark, create=True), \
                patch.object(capture_win, "user32", self.user32):
            result = hooks._mouse_proc(capture_win.HC_ACTION, message, ctypes.byref(data))
        self.position = hooks.pointer_position()
        return result


class TestBuildTests(HookCase):
    def test_the_mark_is_private_and_fits_raw_input(self):
        self.assertNotEqual(MARK, INJECTED_MARK)
        self.assertTrue(0 < MARK < 2 ** 31)
        with patch.object(capture_win, "RIG_POINTER_MARK", MARK):
            self.assertEqual(capture_win.hand_motion(0, 7, -2, MARK), (7, -2))
            self.assertIsNone(capture_win.hand_motion(0, 7, -2, INJECTED_MARK))

    def test_a_marked_move_runs_the_landing_own_screen_and_seam_code(self):
        self.assertEqual(self.send(MARK, mark=MARK), 1)
        self.on_mouse.assert_called_once_with(capture_win.WM_MOUSEMOVE, 105, 50, 0)
        self.on_own.assert_called_once_with(10, 0, (95, 50))
        self.on_seam.assert_called_once()
        self.user32.SetCursorPos.assert_called_once_with(99, 50)
        self.assertEqual(self.position, (99, 50))

    def test_a_marked_move_is_swallowed_while_the_other_computer_has_the_pointer(self):
        self.assertEqual(self.send(MARK, mark=MARK, taken=True), 1)
        self.on_own.assert_not_called()

    def test_other_software_moves_are_still_ignored(self):
        for extra in (0, 123, INJECTED_MARK, MARK + 1):
            with self.subTest(extra=extra):
                self.assertEqual(self.send(extra, mark=MARK), 77)
                self.on_mouse.assert_not_called()
                self.on_seam.assert_not_called()
                self.assertEqual(self.position, (105, 50))


class PublicBuildTests(HookCase):
    def test_the_reserved_tag_stays_ignored_even_without_the_injected_flag(self):
        self.assertEqual(self.send(MARK, mark=None, flags=0), 77)
        self.on_mouse.assert_not_called()
        self.on_own.assert_not_called()
        self.on_seam.assert_not_called()
        self.assertEqual(self.position, (105, 50))
        self.assertEqual(self.send(0, mark=None, flags=0), 1)
        self.on_own.assert_called_once_with(10, 0, (95, 50))

    def test_the_marked_move_is_ignored(self):
        self.assertEqual(self.send(MARK, mark=capture_win.RIG_POINTER_MARK), 77)
        self.on_mouse.assert_not_called()
        self.on_own.assert_not_called()
        self.on_seam.assert_not_called()

    def test_an_absent_mark_never_matches_an_unmarked_move(self):
        self.assertEqual(self.send(0, mark=None), 77)
        self.on_mouse.assert_not_called()

    def test_the_committed_module_holds_one_literal_none_and_nothing_else(self):
        tree = ast.parse((ROOT / "win_app" / "rig_pointer.py").read_text(encoding="utf-8"))
        self.assertEqual([ast.unparse(node) for node in tree.body], ["MARK = None"])

    def test_nothing_else_in_the_app_can_set_or_reach_the_mark(self):
        named = {}
        for folder in ("win_app", "core", "mac_app"):
            for path in (ROOT / folder).glob("*.py"):
                if path.name == "rig_pointer.py":
                    continue
                lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
                         if re.search(r"rig_pointer|RIG_POINTER|BEAMER_RIG", line)]
                if lines:
                    named[f"{folder}/{path.name}"] = lines
        self.assertEqual(list(named), ["win_app/capture_win.py"])
        tree = ast.parse((ROOT / "win_app" / "capture_win.py").read_text(encoding="utf-8"))
        bindings = [ast.unparse(node) for node in ast.walk(tree)
                    if isinstance(node, (ast.Import, ast.ImportFrom)) and "rig_pointer" in ast.unparse(node)]
        self.assertEqual(bindings, ["from rig_pointer import MARK as RIG_POINTER_MARK"])
        stores = [node for node in ast.walk(tree)
                  if isinstance(node, ast.Name) and node.id == "RIG_POINTER_MARK"
                  and not isinstance(node.ctx, ast.Load)]
        self.assertEqual(stores, [])

    def test_tagged_raw_input_never_reaches_the_sender(self):
        class Header(ctypes.Structure):
            _fields_ = [("dwType", ctypes.c_uint)]

        class Motion(ctypes.Structure):
            _fields_ = [("usFlags", ctypes.c_ushort), ("lLastX", ctypes.c_int),
                        ("lLastY", ctypes.c_int), ("ulExtraInformation", ctypes.c_uint)]

        class Raw(ctypes.Structure):
            _fields_ = [("header", Header), ("mouse", Motion)]

        def read(tag, _command, data, _size, _header_size):
            data._obj.mouse = Motion(0, 7, -2, tag)
            return ctypes.sizeof(Raw)

        on_motion = Mock()
        hooks = capture_win.Hooks(Mock(), Mock(), on_motion)
        user32 = Mock()
        user32.GetRawInputData.side_effect = read
        with patch.object(capture_win, "RAWINPUT", Raw), patch.object(capture_win, "RAWINPUTHEADER", Header, create=True), \
                patch.object(capture_win, "user32", user32):
            for tag in (MARK, INJECTED_MARK):
                hooks._window_proc(0, capture_win.WM_INPUT, 0, tag)
            on_motion.assert_not_called()
            hooks._window_proc(0, capture_win.WM_INPUT, 0, 0)
            on_motion.assert_called_once_with(7, -2)


if __name__ == "__main__":
    unittest.main()
