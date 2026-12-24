"""Monitor identity and pointer ownership against inert user32; never desktop input."""
import ctypes
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import desktop_win as desktop
from core.return_edge import Rect


class DesktopPolicyTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.enterContext(patch.object(desktop, "user32", self.api))
        self.enterContext(patch.object(desktop, "MONITORENUMPROC", side_effect=lambda callback: callback, create=True))
        self.enterContext(patch.object(desktop, "_pointer_hidden_for", set()))
        self.enterContext(patch.object(desktop, "_guard", [0]))
        self.enterContext(patch.object(desktop, "_exit_hook", [False]))
        self.enterContext(patch.object(ctypes, "set_last_error", create=True))
        self.enterContext(patch.object(ctypes, "get_last_error", return_value=5, create=True))
        self.enterContext(patch.object(ctypes, "WinError", side_effect=lambda code: OSError(code, "synthetic refusal"), create=True))

    def test_monitor_coordinates_preserve_negative_origins_and_protocol_indices(self):
        rectangles = [desktop.RECT(-1280, 100, 0, 1124), desktop.RECT(0, 0, 1920, 1080)]
        def enumerate_monitors(dc, clip, callback, data):
            for index, rect in enumerate(rectangles):
                callback(index + 1, None, ctypes.pointer(rect), 0)
            return 1
        self.api.EnumDisplayMonitors.side_effect = enumerate_monitors
        self.assertEqual(desktop.display_map(), {"0": Rect(-1280, 100, 1280, 1024), "1": Rect(0, 0, 1920, 1080)})
        self.api.EnumDisplayMonitors.side_effect = None
        self.api.EnumDisplayMonitors.return_value = 0
        with self.assertRaises(OSError):
            desktop.monitors()

    def test_duplicate_hardware_identities_are_excluded_instead_of_overwritten(self):
        def enumerate_monitors(dc, clip, callback, data):
            callback(1, None, None, 0)
            callback(2, None, None, 0)
            return 1
        def info(monitor, output):
            output._obj.szDevice = "DISPLAY" + str(monitor)
            output._obj.rcMonitor = desktop.RECT(0, 0, 1920, 1080)
            return 1
        def device(name, index, output, flags):
            output._obj.DeviceID = "same synthetic monitor"
            return 1
        self.api.EnumDisplayMonitors.side_effect = enumerate_monitors
        self.api.GetMonitorInfoW.side_effect = info
        self.api.EnumDisplayDevicesW.side_effect = device
        self.assertEqual(desktop.local_display_map(), {})
        self.api.EnumDisplayMonitors.side_effect = lambda dc, clip, callback, data: callback(1, None, None, 0)
        mapping = desktop.local_display_map()
        self.assertEqual(list(mapping.values()), [Rect(0, 0, 1920, 1080)])
        self.assertTrue(next(iter(mapping)).startswith("win:"))

    def test_the_active_monitor_names_a_screen_when_a_switched_off_one_is_listed_first(self):
        def info(monitor, output):
            output._obj.szDevice = "DISPLAY1"
            output._obj.rcMonitor = desktop.RECT(0, 0, 3840, 2160)
            return 1
        listed = []
        def device(name, index, output, flags):
            if index >= len(listed):
                return 0
            output._obj.DeviceID, output._obj.StateFlags = listed[index]
            return 1
        self.api.EnumDisplayMonitors.side_effect = lambda dc, clip, callback, data: callback(1, None, None, 0)
        self.api.GetMonitorInfoW.side_effect = info
        self.api.EnumDisplayDevicesW.side_effect = device
        listed[:] = [("television", 1)]
        television = next(iter(desktop.local_display_map()))
        listed[:] = [("ultrawide", 0), ("television", 1)]
        self.assertEqual(list(desktop.local_display_map()), [television])
        self.assertEqual(desktop.monitor_device("DISPLAY1").DeviceID, "television")

    def test_cursor_read_refusal_is_explicit_and_stale_placement_guard_never_moves(self):
        def position(output):
            output._obj.x, output._obj.y = -100, 20
            return 1
        self.api.GetCursorPos.side_effect = position
        self.assertEqual(desktop.cursor_position(), (-100, 20))
        self.api.GetCursorPos.side_effect = None
        self.api.GetCursorPos.return_value = 0
        with self.assertRaises(OSError):
            desktop.cursor_position()
        complete = Mock()
        desktop.set_cursor_position_with_callback(30, 40, complete, place_if_current=lambda callback: None)
        self.api.SetCursorPos.assert_not_called()
        complete.assert_not_called()
        desktop.set_cursor_position_with_callback(30, 40, complete)
        self.api.SetCursorPos.assert_called_once_with(30, 40)
        complete.assert_called_once()

    def test_pointer_is_restored_only_when_last_owner_releases(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(desktop, "_pointer_marker", return_value=str(Path(directory) / "pointer-hidden")), \
                patch.object(desktop, "capture_pointer", return_value=None), \
                patch.object(desktop, "_blank_cursors") as blank, \
                patch.object(desktop.threading, "Thread") as thread, \
                patch.object(desktop.atexit, "register") as register:
            desktop.hide_pointer("sender")
            desktop.hide_pointer("receiver")
            blank.assert_called_once()
            thread.assert_called_once()
            register.assert_called_once()
            desktop.show_pointer("sender")
            self.api.SystemParametersInfoW.assert_not_called()
            desktop.show_pointer("receiver")
            self.api.SystemParametersInfoW.assert_called_once()
            self.assertEqual(desktop._pointer_hidden_for, set())
            self.assertFalse((Path(directory) / "pointer-hidden").exists())
            desktop.show_pointer("receiver")
            self.api.SystemParametersInfoW.assert_called_once()

    def test_failed_restore_keeps_last_owner_and_recovery_marker(self):
        desktop._pointer_hidden_for.add("sender")
        self.api.SystemParametersInfoW.return_value = 0
        with patch.object(desktop, "_pointer_marker", return_value=None), self.assertRaises(OSError):
            desktop.show_pointer("sender")
        self.assertEqual(desktop._pointer_hidden_for, {"sender"})

    def test_existing_recovery_marker_restores_after_previous_process_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "pointer-hidden"
            marker.touch()
            with patch.object(desktop, "_pointer_marker", return_value=str(marker)):
                desktop.restore_pointer()
            self.api.SystemParametersInfoW.assert_called_once()
            self.assertFalse(marker.exists())

    def test_secure_desktop_probe_always_closes_handle_and_unknown_is_not_default(self):
        self.api.OpenInputDesktop.return_value = 100
        for name, expected in (("Default", True), ("Winlogon", False)):
            def read(handle, kind, text, size, needed):
                text.value = name
                return 1
            self.api.GetUserObjectInformationW.side_effect = read
            self.assertEqual(desktop._on_default_desktop(), expected)
        self.assertEqual(self.api.CloseDesktop.call_count, 2)
        self.api.OpenInputDesktop.return_value = None
        self.assertFalse(desktop._on_default_desktop())

    def test_guard_restores_on_desktop_loss_and_reblanks_on_return(self):
        desktop._pointer_hidden_for.add("sender")
        ticks = []
        def tick(delay):
            ticks.append(delay)
            if len(ticks) == 4:
                desktop._guard[0] += 1
        with patch.object(desktop.time, "sleep", side_effect=tick), \
                patch.object(desktop, "_on_default_desktop", side_effect=[True, False, True]), \
                patch.object(desktop, "_blank_cursors") as blank:
            desktop._guard_desktop(0)
        self.api.SystemParametersInfoW.assert_called_once()
        blank.assert_called_once()

    def test_viewer_must_fill_client_area_and_be_the_top_intersecting_window(self):
        def rectangle(handle, output):
            output._obj.left, output._obj.top = 0, 0
            output._obj.right, output._obj.bottom = 1920, 1080
            return 1
        def class_name(handle, output, size):
            output.value = "Viewer"
            return 6
        def pid(handle, output):
            output._obj.value = 42
            return 1
        self.api.IsWindowVisible.return_value = 1
        self.api.IsIconic.return_value = 0
        self.api.GetClassNameW.side_effect = class_name
        self.api.GetWindowRect.side_effect = rectangle
        self.api.GetClientRect.side_effect = rectangle
        self.api.ClientToScreen.return_value = 1
        self.api.GetWindowThreadProcessId.side_effect = pid
        self.api.EnumWindows.side_effect = lambda callback, data: callback(100, data)
        with patch.object(desktop, "_on_default_desktop", return_value=True), \
                patch.object(desktop, "display_map", return_value={"0": Rect(0, 0, 1920, 1080)}), \
                patch.object(desktop.ctypes, "WINFUNCTYPE", side_effect=lambda *args: lambda callback: callback, create=True):
            self.assertEqual(desktop.display_viewer("0"), (100, 42))
            self.api.GetClientRect.side_effect = lambda handle, output: 0
            self.assertIsNone(desktop.display_viewer("0"))
            self.assertIsNone(desktop.display_viewer("missing"))

    def test_click_through_preserves_existing_styles_and_removes_only_input_transparency(self):
        self.api.GetWindowLongPtrW.return_value = 0x100
        desktop.set_click_through(100, True)
        self.api.SetWindowLongPtrW.assert_called_once_with(100, desktop._GWL_EXSTYLE,
                                                         0x100 | desktop._WS_EX_TRANSPARENT | desktop._WS_EX_LAYERED)
        self.api.GetWindowLongPtrW.return_value = 0x100 | desktop._WS_EX_TRANSPARENT | desktop._WS_EX_LAYERED
        desktop.set_click_through(100, False)
        self.assertEqual(self.api.SetWindowLongPtrW.call_args.args[2], 0x100 | desktop._WS_EX_LAYERED)

    def test_cursor_scale_uses_display_dpi_and_missing_api_falls_back_to_one(self):
        shcore = Mock()
        def dpi(monitor, mode, x, y):
            x._obj.value = y._obj.value = 144
            return 0
        shcore.GetDpiForMonitor.side_effect = dpi
        with patch.object(ctypes, "WinDLL", return_value=shcore, create=True):
            self.assertEqual(desktop._cursor_scale(desktop.POINT(-100, 20)), 1.5)
        with patch.object(ctypes, "WinDLL", side_effect=OSError("API absent"), create=True):
            self.assertEqual(desktop._cursor_scale(desktop.POINT(-100, 20)), 1.0)
