"""Pointer-overlay availability, dispatch and lifetime through inert native renderers."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect

import pointer_style_overlay as pointer


class PointerOverlayPolicyTests(unittest.TestCase):
    def test_unsupported_session_refuses_state_without_starting_native_renderer(self):
        clock = Mock()
        with patch.object(pointer, "supported", return_value=False), \
                patch.object(pointer, "frame_timer", return_value=clock):
            overlay = pointer.PointerStyleOverlay()
        self.assertFalse(overlay.update({"visibility": "always"}))
        self.assertTrue(overlay.update(None))
        clock.start.assert_not_called()

    def test_visible_state_is_copied_and_expiry_hides_the_same_renderer(self):
        clock, renderer = Mock(), Mock()
        with patch.object(pointer, "supported", return_value=True), \
                patch.object(pointer, "frame_timer", return_value=clock), \
                patch.object(pointer, "_QtX11PointerOverlay", return_value=renderer) as create, \
                patch.object(pointer, "start_paced") as pace:
            overlay = pointer.PointerStyleOverlay()
            overlay._win32 = None
            state = {"visibility": "always", "radius": 16}
            self.assertTrue(overlay.update(state))
            state["radius"] = 100
            self.assertEqual(overlay._state["radius"], 16)
            overlay._tick()
            create.assert_called_once()
            self.assertEqual(renderer.render_state.call_count, 2)
            pace.assert_called_once_with(clock)
            overlay._state = {"visibility": "fade", "on": False, "visible_until": 0}
            overlay._tick()
            clock.stop.assert_called_once()
            renderer.hide.assert_called_once()
            overlay.close()
            renderer.close.assert_called_once()
            self.assertIsNone(overlay._x11)

    def test_windows_native_handle_is_hidden_and_destroyed_once(self):
        api = Mock()
        overlay = pointer._Win32PointerOverlay()
        overlay._hwnd, overlay._visible = 123, True
        with patch.object(pointer, "user32", api, create=True), patch.object(pointer, "SW_HIDE", 0, create=True):
            overlay.hide()
            overlay.hide()
            overlay.close()
            overlay.close()
        api.ShowWindow.assert_called_once_with(123, 0)
        api.DestroyWindow.assert_called_once_with(123)
        self.assertEqual(overlay._hwnd, 0)

    def test_monitor_selection_converts_logical_geometry_to_physical_pixels(self):
        screen = NS(geometry=lambda: QRect(-1280, 100, 1280, 800), devicePixelRatio=lambda: 2)
        with patch.object(pointer.QGuiApplication, "screens", return_value=[screen]), \
                patch.object(pointer.QGuiApplication, "primaryScreen", return_value=screen):
            self.assertEqual(pointer._Win32PointerOverlay._monitor_for_point(-2000, 300), (-2560, 200, 2560, 1600))
            self.assertEqual(pointer._Win32PointerOverlay._monitor_for_point(9000, 9000), (-2560, 200, 2560, 1600))

    def test_wayland_never_loads_x11_overlay_libraries(self):
        with patch.object(pointer.sys, "platform", "linux"), patch.object(pointer.platform_parts, "WAYLAND", True), \
                patch.object(pointer.ctypes, "CDLL") as load:
            self.assertFalse(pointer.supported())
            load.assert_not_called()
        with patch.object(pointer.sys, "platform", "linux"), patch.object(pointer.platform_parts, "WAYLAND", False), \
                patch.object(pointer.ctypes, "CDLL", side_effect=OSError("library absent")):
            self.assertFalse(pointer.supported())
