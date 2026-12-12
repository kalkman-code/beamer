"""Boot and caption contracts against inert OS seams, without launching an application."""
import ctypes
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import portable_entry
import titlebar


class PortableBoundaryTests(unittest.TestCase):
    def test_missing_marker_shows_local_error_and_never_imports_application(self):
        user32 = SimpleNamespace(MessageBoxW=Mock())
        with patch.object(portable_entry.portable_runtime, "initialise", side_effect=OSError("marker absent")), \
                patch.object(ctypes, "windll", SimpleNamespace(user32=user32), create=True), \
                patch.object(portable_entry.runpy, "run_module") as run:
            self.assertEqual(portable_entry.main(), 1)
        run.assert_not_called()
        self.assertIn("marker", user32.MessageBoxW.call_args.args[1])

    def test_application_exit_always_releases_portable_runtime(self):
        for failure in (None, RuntimeError("application failed")):
            with self.subTest(failure=failure), \
                    patch.object(portable_entry.portable_runtime, "initialise") as initialise, \
                    patch.object(portable_entry.portable_runtime, "close") as close, \
                    patch.object(portable_entry.runpy, "run_module", side_effect=failure) as run:
                if failure:
                    with self.assertRaises(RuntimeError):
                        portable_entry.main()
                else:
                    self.assertEqual(portable_entry.main(), 0)
                initialise.assert_called_once_with(require_marker=True)
                run.assert_called_once_with("kvm_bridge_win", run_name="__main__")
                close.assert_called_once()


class CaptionBoundaryTests(unittest.TestCase):
    def test_caption_uses_palette_in_windows_byte_order_and_legacy_dark_fallback(self):
        observed = []
        def apply(hwnd, attribute, value, size):
            observed.append((hwnd, attribute, value._obj.value))
            return 1 if attribute == 20 else 0
        dwm = SimpleNamespace(DwmSetWindowAttribute=apply)
        with patch.object(titlebar.sys, "platform", "win32"), \
                patch.object(ctypes, "windll", SimpleNamespace(dwmapi=dwm), create=True):
            titlebar.apply_caption(123, {"ground": "#123456", "ink_2": "#789ABC", "rule": "#DEF012"}, dark=False)
        self.assertEqual(observed, [(123, 20, 0), (123, 19, 0), (123, 35, 0x563412),
                                    (123, 36, 0xBC9A78), (123, 34, 0x12F0DE)])

    def test_unavailable_caption_api_never_prevents_window_start(self):
        with patch.object(titlebar.sys, "platform", "win32"), \
                patch.object(ctypes, "windll", SimpleNamespace(), create=True):
            titlebar.apply_caption(123, {})
        with patch.object(titlebar.sys, "platform", "linux"), \
                patch.object(ctypes, "windll", Mock(), create=True) as windll:
            titlebar.apply_caption(123, {})
            windll.dwmapi.DwmSetWindowAttribute.assert_not_called()
