"""Selected-window identity and resource policy; every Win32 call is inert."""
import ctypes
import unittest
from unittest import mock

from PySide6.QtGui import QImage
import app_beam_capture as capture
import test_app_beam_capture as existing


class WindowCapturePolicyTests(unittest.TestCase):
    def setUp(self):
        self.user, self.kernel, self.gdi = mock.Mock(), mock.Mock(), mock.Mock()
        self.dll = self.enterContext(mock.patch.object(capture.ctypes, "WinDLL", return_value=self.gdi, create=True))
        self.selected = dict(window=23, pid=44, started="567", title="Editor")
        self.user.IsWindow.return_value = self.user.IsWindowVisible.return_value = True
        self.user.IsIconic.return_value = False
        self.user.GetDesktopWindow.return_value, self.user.GetShellWindow.return_value = 1, 2
        self.user.GetAncestor.return_value = 23

        def rectangle(_hwnd, rect):
            rect._obj.left = rect._obj.top = 0
            rect._obj.right, rect._obj.bottom = 3, 2
            return True

        def pid(_hwnd, value):
            value._obj.value = 44

        def started(_handle, created, _ended, _system, _client):
            created._obj.dwHighDateTime, created._obj.dwLowDateTime = 0, 567
            return True

        def title(_hwnd, value, _size):
            value.value = "Editor\nFile\x7f"

        self.user.GetWindowRect.side_effect = rectangle
        self.user.GetWindowThreadProcessId.side_effect = pid
        self.kernel.OpenProcess.return_value = 10
        self.kernel.GetProcessTimes.side_effect = started
        self.user.GetWindowTextW.side_effect = title

    def test_process_identity_and_sanitised_title_are_observed_without_leaking_a_handle(self):
        row = capture._windows_record(23, self.user, self.kernel)
        self.assertEqual(row, dict(self.selected, title="Editor File"))
        self.kernel.OpenProcess.assert_called_once_with(0x1000, False, 44)
        self.kernel.CloseHandle.assert_called_once_with(10)

    def test_invisible_minimised_and_child_windows_are_not_available_for_capture(self):
        for method, value in (("IsWindow", False), ("IsWindowVisible", False),
                              ("IsIconic", True), ("GetAncestor", 24)):
            with self.subTest(method=method):
                function = getattr(self.user, method)
                original = function.return_value
                function.return_value = value
                self.assertIsNone(capture._windows_record(23, self.user, self.kernel))
                function.return_value = original
        self.kernel.OpenProcess.assert_not_called()

    def test_unreadable_process_creation_time_closes_the_open_handle(self):
        self.kernel.GetProcessTimes.side_effect = None
        self.kernel.GetProcessTimes.return_value = False
        self.assertIsNone(capture._windows_record(23, self.user, self.kernel))
        self.kernel.CloseHandle.assert_called_once_with(10)

    def test_existing_selected_window_render_and_identity_recheck_run_through_inert_dlls(self):
        method = existing.AppBeamCaptureTests.test_windows_prints_only_selected_window_and_rechecks_identity
        getattr(method, "__wrapped__", method)(self)

    def test_changed_window_identity_is_refused_before_allocating_capture_resources(self):
        with mock.patch.object(capture, "_windows_record", return_value=dict(self.selected, pid=99)):
            self.assertIsNone(capture._windows_capture(self.selected, self.user, self.kernel))
        self.dll.assert_not_called()
        self.user.GetDC.assert_not_called()

    def test_failed_window_render_releases_every_owned_gdi_resource(self):
        pixels = ctypes.create_string_buffer(24)
        def bitmap(_dc, _info, _mode, address, _section, _offset):
            address._obj.value = ctypes.addressof(pixels)
            return 8
        self.user.GetDC.return_value = 4
        self.user.PrintWindow.return_value = False
        self.gdi.CreateCompatibleDC.return_value = 5
        self.gdi.CreateDIBSection.side_effect = bitmap
        self.gdi.SelectObject.return_value = 7
        with mock.patch.object(capture, "_windows_record", return_value=self.selected):
            self.assertIsNone(capture._windows_capture(self.selected, self.user, self.kernel))
        self.user.PrintWindow.assert_called_once_with(23, 5, 2)
        self.gdi.SelectObject.assert_any_call(5, 7)
        self.gdi.DeleteObject.assert_called_once_with(8)
        self.gdi.DeleteDC.assert_called_once_with(5)
        self.user.ReleaseDC.assert_called_once_with(23, 4)

    def test_session_revocation_discards_captured_pixels_before_encoding(self):
        image = QImage(3, 2, QImage.Format.Format_RGB32)
        image.fill(0xff112233)
        with mock.patch.object(capture.sys, "platform", "win32"), \
                mock.patch("portal_capture_qt.desktop_safe", side_effect=[True, False]), \
                mock.patch.object(capture, "_windows_api", return_value=(self.user, self.kernel)), \
                mock.patch.object(capture, "_windows_capture", return_value=image) as render, \
                mock.patch.object(capture, "_encode") as encode:
            self.assertIsNone(capture._native(dict(operation="capture", window=self.selected, quality="balanced")))
        render.assert_called_once_with(self.selected, self.user, self.kernel)
        encode.assert_not_called()
