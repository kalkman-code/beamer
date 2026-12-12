"""Native cleanup still runs after a preceding X11 operation fails."""
import sys
import atexit
import gc
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
import capture_x11
import inject_x11
import xkb_x11


class ResourceLifetimeTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("LINUXLEAK_ISOLATED") and os.environ.get("DISPLAY"),
                         "needs an isolated Linux X server")
    def test_native_reconnect_pressure_keeps_callbacks_and_descriptors_bounded(self):
        from Xlib import display
        anchor = display.Display()
        self.addCleanup(anchor.close)
        connection = inject_x11._Connection()
        connection.close()
        del connection
        gc.collect()
        before_callbacks = atexit._ncallbacks()
        before_fds = len(list(Path("/proc/self/fd").iterdir()))
        self.assertFalse(inject_x11._live_connections)
        for block in range(4):
            for _ in range(64):
                connection = inject_x11._Connection()
                try:
                    self.assertIn(connection, inject_x11._live_connections)
                finally:
                    connection.close()
                del connection
            gc.collect()
            callbacks = atexit._ncallbacks()
            descriptors = len(list(Path("/proc/self/fd").iterdir()))
            print(json.dumps({"native_reconnects": (block + 1) * 64,
                              "callback_slots": callbacks, "fd": descriptors}), flush=True)
            self.assertEqual(callbacks, before_callbacks)
            self.assertFalse(inject_x11._live_connections)
            self.assertEqual(descriptors, before_fds)

    def fake_injector_native(self):
        display, keymap = mock.Mock(), mock.Mock()
        self.enterContext(mock.patch.dict(sys.modules, {
            "Xlib": SimpleNamespace(X=mock.Mock(), display=SimpleNamespace(Display=mock.Mock(return_value=display))),
            "Xlib.ext": SimpleNamespace(xtest=mock.Mock()),
        }))
        self.enterContext(mock.patch.object(xkb_x11, "Keymap", return_value=keymap))
        self.enterContext(mock.patch.object(inject_x11._Connection, "_restore_left_over"))

    @unittest.skipUnless(hasattr(atexit, "_ncallbacks"), "needs CPython callback count")
    def test_reconnects_do_not_accumulate_exit_callback_slots(self):
        self.fake_injector_native()
        before = atexit._ncallbacks()
        live_before = set(getattr(inject_x11, "_live_connections", ()))
        for _ in range(1000):
            connection = inject_x11._Connection()
            connection.close()
        self.assertEqual(atexit._ncallbacks(), before)
        self.assertEqual(inject_x11._live_connections, live_before)

    def test_exit_restores_all_live_connections_even_when_one_restore_fails(self):
        self.fake_injector_native()
        first, second, closed = (inject_x11._Connection() for _ in range(3))
        for connection in (first, second, closed):
            self.addCleanup(connection.close)
            connection.restore_repeat = mock.Mock()
        closed.close()
        closed.restore_repeat.reset_mock()
        first.restore_repeat.side_effect = OSError("disconnected")
        try:
            inject_x11._restore_live_connections()
            first.restore_repeat.assert_called_once()
            second.restore_repeat.assert_called_once()
            closed.restore_repeat.assert_not_called()
        finally:
            first.restore_repeat.side_effect = None

    @unittest.skipUnless(importlib.util.find_spec("Xlib"), "needs Linux python-xlib")
    def test_injector_setup_failure_releases_constructed_keymap(self):
        display, keymap = mock.Mock(), mock.Mock()
        display.screen.side_effect = OSError("disconnected")
        with mock.patch("Xlib.display.Display", return_value=display), \
                mock.patch.object(xkb_x11, "Keymap", return_value=keymap):
            with self.assertRaises(OSError):
                inject_x11._Connection()
        keymap.close.assert_called_once()
        display.close.assert_called_once()

    @unittest.skipUnless(importlib.util.find_spec("Xlib"), "needs Linux python-xlib")
    def test_capture_setup_failure_releases_constructed_keymap(self):
        display, keymap = mock.Mock(), mock.Mock()
        display.screen.side_effect = OSError("disconnected")
        version = SimpleNamespace(major_version=2, minor_version=3)
        with mock.patch("Xlib.display.Display", return_value=display), \
                mock.patch("Xlib.ext.xinput.XIQueryVersion", return_value=version), \
                mock.patch.object(xkb_x11, "Keymap", return_value=keymap):
            with self.assertRaises(OSError):
                capture_x11._Connection()
        keymap.close.assert_called_once()
        display.close.assert_called_once()

    def test_failed_initial_keymap_read_releases_connection_and_context(self):
        xcb, xkb, x11 = mock.Mock(), mock.Mock(), mock.Mock()
        xcb.xcb_connect.return_value = 11
        xcb.xcb_connection_has_error.return_value = 0
        x11.xkb_x11_setup_xkb_extension.return_value = 1
        xkb.xkb_context_new.return_value = 22
        x11.xkb_x11_keymap_new_from_device.return_value = None
        with mock.patch.object(xkb_x11, "_load", return_value=(xcb, xkb, x11)):
            with self.assertRaisesRegex(RuntimeError, "Could not read"):
                xkb_x11.Keymap()
        xcb.xcb_disconnect.assert_called_once_with(11)
        xkb.xkb_context_unref.assert_called_once_with(22)

    def test_repeat_restore_failure_still_closes_keymap_and_display(self):
        connection = inject_x11._Connection.__new__(inject_x11._Connection)
        connection.display, connection.keymap = mock.Mock(), mock.Mock()
        connection.restore_repeat = mock.Mock(side_effect=OSError("disconnected"))
        with self.assertRaises(OSError):
            connection.close()
        connection.keymap.close.assert_called_once()
        connection.display.close.assert_called_once()

    def test_seam_close_failure_still_closes_keymap_and_display(self):
        connection = capture_x11._Connection.__new__(capture_x11._Connection)
        connection.display, connection.keymap = mock.Mock(), mock.Mock()
        connection._seam_controller = SimpleNamespace(close=mock.Mock(side_effect=OSError("disconnected")))
        with self.assertRaises(OSError):
            connection.close()
        connection.keymap.close.assert_called_once()
        connection.display.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
