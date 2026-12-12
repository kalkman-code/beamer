"""Moves Windows drops in silence, exercised on any platform.

The peer's relative moves stopped landing while SetCursorPos still worked: the pointer
sat on the bottom row, every upward move vanished, and the first downward wiggle pushed back
through the way-back zone, so the Mac's input bounced home. Nothing was logged. The injector now
notices by effect and names what holds the foreground. user32 is faked, so this runs on the Mac.
"""

import os
import ctypes
import sys
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import input_injector

SCREEN = (0, 0, 3840, 2160)


class FakeUser32:
    def __init__(self, at):
        self.at = at
        self.moves_land = False

    def GetCursorPos(self, point):
        point._obj.x, point._obj.y = self.at
        return 1

    def MonitorFromPoint(self, point, flags):
        left, top, right, bottom = SCREEN
        return 1 if left <= point.x < right and top <= point.y < bottom else 0

    def SendInput(self, count, array, size):
        if self.moves_land:
            mi = array[0].union.mi
            self.at = (self.at[0] + mi.dx, self.at[1] + mi.dy)
        return count

    def GetForegroundWindow(self):
        return 0x1234

    def GetClassNameW(self, hwnd, buffer, size):
        buffer.value = "SomeThiefClass"
        return len(buffer.value)


class DroppedMovesTests(unittest.TestCase):
    def setUp(self):
        self.user32 = FakeUser32((405, 2159))
        for patch in (
            mock.patch.object(ctypes, "set_last_error", create=True),
            mock.patch.object(ctypes, "get_last_error", return_value=0, create=True),
            mock.patch.object(input_injector, "user32", self.user32),
            mock.patch.object(input_injector, "_moves", input_injector._fresh_moves()),
            mock.patch.object(input_injector, "_seen_foreground", [None]),
            mock.patch.object(input_injector, "release_gameinput_foreground", return_value=False),
            mock.patch.object(input_injector, "_foreground_process_name", return_value="thief.exe"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def move(self, dx, dy, times):
        for _ in range(times):
            input_injector.inject_mouse_move(dx, dy)

    def test_upward_moves_that_never_land_are_logged_once_with_the_foreground(self):
        with self.assertLogs(input_injector.LOGGER, "WARNING") as logs:
            self.move(0, -5, input_injector.DROPPED_MOVES + 20)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("SomeThiefClass", logs.output[0])
        self.assertIn("thief.exe", logs.output[0])
        input_injector.release_gameinput_foreground.assert_called_once_with()

    def test_moves_that_land_are_never_logged(self):
        self.user32.moves_land = True
        with self.assertNoLogs(input_injector.LOGGER, "WARNING"):
            self.move(0, -5, input_injector.DROPPED_MOVES + 20)

    def test_pushing_into_the_bottom_edge_is_not_a_dropped_move(self):
        with self.assertNoLogs(input_injector.LOGGER, "WARNING"):
            self.move(0, 5, input_injector.DROPPED_MOVES + 20)

    def test_a_pointer_that_moves_again_starts_a_fresh_count_and_may_log_again(self):
        with self.assertLogs(input_injector.LOGGER, "WARNING") as logs:
            # A move is judged by the next one's reading, so N dropped moves take N + 1 calls.
            self.move(0, -5, input_injector.DROPPED_MOVES + 1)
            self.user32.at = (300, 1000)
            self.move(0, -5, input_injector.DROPPED_MOVES)
            self.user32.at = (300, 900)
            self.move(0, -5, input_injector.DROPPED_MOVES + 1)
        self.assertEqual(len(logs.records), 2)


class Win32SignatureTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Win32 ctypes declarations are checked on Windows")
    def test_foreground_apis_use_pointer_safe_signatures(self):
        self.assertEqual(input_injector.user32.MonitorFromPoint.restype, input_injector.ctypes.c_void_p)
        self.assertEqual(input_injector.user32.MonitorFromPoint.argtypes,
                         [input_injector._POINT, input_injector.ctypes.c_uint])
        self.assertEqual(input_injector.kernel32.OpenProcess.restype, input_injector.ctypes.c_void_p)
        self.assertEqual(input_injector.kernel32.OpenProcess.argtypes,
                         [input_injector.ctypes.c_uint, input_injector.ctypes.c_int, input_injector.ctypes.c_uint])
        self.assertEqual(input_injector.kernel32.QueryFullProcessImageNameW.argtypes,
                         [input_injector.ctypes.c_void_p, input_injector.ctypes.c_uint,
                          input_injector.ctypes.c_wchar_p, input_injector.ctypes.POINTER(input_injector.ctypes.c_ulong)])
        self.assertEqual(input_injector.kernel32.CloseHandle.argtypes, [input_injector.ctypes.c_void_p])


if __name__ == "__main__":
    unittest.main()
