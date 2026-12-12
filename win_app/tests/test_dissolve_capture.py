"""Native cursor copies without changing the desktop's cursor or input."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage
import desktop_win
import desktop_x11


class CursorCaptureTests(unittest.TestCase):
    def test_failed_x11_restore_retains_reason_until_native_success(self):
        root, display = Mock(), Mock()
        root.xfixes_show_cursor.side_effect = (RuntimeError("temporary XFixes failure"), None)
        session = Mock()
        session.__enter__ = Mock(return_value=SimpleNamespace(display=display, root=root))
        session.__exit__ = Mock(return_value=False)
        with patch.object(desktop_x11, "_session", return_value=session), \
             patch.object(desktop_x11, "_pointer_hidden_for", {"dissolve"}):
            with self.assertRaises(RuntimeError):
                desktop_x11.show_pointer("dissolve")
            self.assertEqual(desktop_x11._pointer_hidden_for, {"dissolve"})
            desktop_x11.show_pointer("dissolve")
            self.assertFalse(desktop_x11._pointer_hidden_for)
        display.flush.assert_called_once_with()

    def test_failed_windows_restore_retains_reason_until_native_success(self):
        api = Mock()
        api.SystemParametersInfoW.side_effect = (0, 1)
        with patch.object(desktop_win, "user32", api), \
             patch.object(desktop_win.ctypes, "get_last_error", return_value=5, create=True), \
             patch.object(desktop_win, "_pointer_hidden_for", {"dissolve"}), \
             patch.object(desktop_win, "_pointer_marker", return_value=None), \
             patch.object(desktop_win, "_guard", [0]):
            with self.assertRaises(OSError) as failure:
                desktop_win.show_pointer("dissolve")
            self.assertEqual(failure.exception.errno, 5)
            self.assertEqual(desktop_win._pointer_hidden_for, {"dissolve"})
            self.assertEqual(desktop_win._guard, [0])
            desktop_win.show_pointer("dissolve")
            self.assertFalse(desktop_win._pointer_hidden_for)
            self.assertEqual(desktop_win._guard, [1])

    @unittest.skipUnless(sys.platform == "win32", "Win32 ownership capture")
    def test_windows_caches_before_the_owner_blanks_the_pointer(self):
        events = []
        captured = object()
        def capture():
            events.append("capture")
            self.assertFalse(desktop_win._pointer_hidden_for)
            return captured
        with patch.object(desktop_win, "_pointer_hidden_for", set()), \
             patch.object(desktop_win, "_pointer_snapshot", None), \
             patch.object(desktop_win, "_pointer_marker", return_value=None), \
             patch.object(desktop_win, "_exit_hook", [True]), \
             patch.object(desktop_win, "_guard", [0]), \
             patch.object(desktop_win.threading, "Thread"), \
             patch.object(desktop_win, "_blank_cursors", side_effect=lambda: events.append("blank")):
            with patch.object(desktop_win, "capture_pointer", side_effect=capture):
                desktop_win.hide_pointer("driving")
            self.assertIs(desktop_win.capture_pointer(), captured)
            self.assertEqual(events, ["capture", "blank"])

    @unittest.skipUnless(sys.platform == "win32", "Win32 icon conversion")
    def test_windows_copies_current_handle_hotspot_and_colours_and_frees_owned_handles(self):
        import cursor_overlay
        image = QImage(2, 2, QImage.Format.Format_RGBA8888)
        image.fill(0)
        image.setPixelColor(1, 0, QColor("#123456"))
        api, gdi = Mock(), Mock()
        def current(pointer):
            pointer._obj.hCursor = 123
            pointer._obj.flags = 1
            return True
        def icon_info(handle, pointer):
            self.assertEqual(handle, 123)
            pointer._obj.xHotspot, pointer._obj.yHotspot = 1, 0
            pointer._obj.hbmMask, pointer._obj.hbmColor = 456, 789
            return True
        api.GetCursorInfo.side_effect = current
        api.GetIconInfo.side_effect = icon_info
        api.CreateIconIndirect.return_value = 987
        with patch.object(cursor_overlay, "user32", api), patch.object(cursor_overlay, "gdi32", gdi), \
             patch.object(QImage, "fromHICON", return_value=image), \
             patch.object(desktop_win, "_pointer_hidden_for", set()):
            snapshot = desktop_win.capture_pointer()
        self.assertEqual((snapshot.width, snapshot.height, snapshot.hotspot), (2, 2, (1, 0)))
        self.assertEqual(snapshot.rgba[4:8], bytes((0x12, 0x34, 0x56, 255)))
        api.DestroyIcon.assert_called_once_with(987)
        self.assertEqual(gdi.DeleteObject.call_count, 2)
        api.SetSystemCursor.assert_not_called()

    def test_x11_uses_current_xfixes_image_and_unpremultiplies_argb(self):
        display = Mock()
        display.xfixes_get_cursor_image.return_value = SimpleNamespace(
            x=1020, y=40, width=2, height=1, xhot=1, yhot=0, cursor_image=[0xff123456, 0x80402010])
        session = Mock()
        session.__enter__ = Mock(return_value=SimpleNamespace(display=display, root="root"))
        session.__exit__ = Mock(return_value=False)
        screen = Mock()
        screen.devicePixelRatio.return_value = 2.0
        with patch.object(desktop_x11, "_session", return_value=session), \
             patch.object(QGuiApplication, "instance", return_value=object()), \
             patch.object(QCursor, "pos", return_value=QPoint(510, 20)), \
             patch.object(QGuiApplication, "screenAt", return_value=screen) as screen_at:
            snapshot = desktop_x11.capture_pointer()
        screen_at.assert_called_once_with(QPoint(510, 20))
        self.assertEqual((snapshot.width, snapshot.height, snapshot.hotspot), (2, 1, (1, 0)))
        self.assertEqual(snapshot.scale, 2.0)
        self.assertEqual(snapshot.rgba[:4], bytes((0x12, 0x34, 0x56, 255)))
        self.assertEqual(snapshot.rgba[4:], bytes((128, 64, 32, 128)))
        display.xfixes_get_cursor_image.assert_called_once_with("root")

    def test_x11_rejects_empty_or_unbounded_native_reply(self):
        for width, height, pixels in ((0, 1, []), (1024, 1024, []), (2, 2, [0])):
            display = Mock()
            display.xfixes_get_cursor_image.return_value = SimpleNamespace(
                width=width, height=height, xhot=0, yhot=0, cursor_image=pixels)
            session = Mock()
            session.__enter__ = Mock(return_value=SimpleNamespace(display=display, root="root"))
            session.__exit__ = Mock(return_value=False)
            with patch.object(desktop_x11, "_session", return_value=session):
                self.assertIsNone(desktop_x11.capture_pointer())


if __name__ == "__main__":
    unittest.main()
