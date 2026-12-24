"""Exercise native backend decisions with fake OS APIs to avoid launches, injection and UI."""

import ctypes
import os
import stat
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import beam_native_win as native
import input_injector as real_keys
import inject_x11 as real_x11
from core.beam_runner import RunAbort, StepFailure
from core.tests import waiting


class NativeBackendTests(unittest.TestCase):
    def backend(self, cls=native.WindowsBackend):
        parts = SimpleNamespace(WAYLAND=False, desktop=SimpleNamespace(), injector=SimpleNamespace())
        app = SimpleNamespace(beam_endpoint=SimpleNamespace(runtime=SimpleNamespace(hardware_held=lambda: set())))
        result = cls(app, parts, lambda _: None)
        result.platform = 'linux' if cls is native.X11Backend else 'windows'
        result.before_effect = lambda: None
        return result

    def test_windows_subscribe_cancels_a_hook_that_finishes_after_timeout(self):
        backend = self.backend()
        entered_hook = threading.Event(); finish_hook = threading.Event()
        entered_loop = threading.Event(); finish_loop = threading.Event(); unhooked = threading.Event()
        user = SimpleNamespace(
            PeekMessageW=lambda *_: 0,
            SetWinEventHook=lambda *_: (entered_hook.set(), finish_hook.wait(waiting.HANG_SECONDS), 42)[-1],
            UnhookWinEvent=lambda hook: (unhooked.set() or 1),
            PostThreadMessageW=lambda *_: 1,
            GetMessageW=lambda *_: (entered_loop.set(), finish_loop.wait(waiting.HANG_SECONDS), 0)[-1],
            TranslateMessage=lambda *_: 1,
            DispatchMessageW=lambda *_: 1,
        )
        kernel = SimpleNamespace(GetCurrentThreadId=lambda: 7)
        backend._native = lambda: (user, kernel, None)
        try:
            with patch.object(native.ctypes, 'WINFUNCTYPE', side_effect=lambda *args: lambda callback: callback,
                              create=True):
                self.assertIsNone(backend.subscribe(lambda: None))
            self.assertTrue(waiting.happened(entered_hook))
            finish_hook.set()
            self.assertTrue(waiting.happened(unhooked))
            self.assertFalse(entered_loop.is_set())
        finally:
            finish_hook.set(); finish_loop.set()
            if entered_loop.wait(.1): self.assertTrue(waiting.happened(unhooked))

    def test_windows_subscribe_unhooks_after_normal_unsubscribe(self):
        backend = self.backend()
        posted_quit = threading.Event(); unhooked = threading.Event()
        user = SimpleNamespace(
            PeekMessageW=lambda *_: 0,
            SetWinEventHook=lambda *_: 42,
            UnhookWinEvent=lambda hook: (unhooked.set() or 1),
            PostThreadMessageW=lambda *_: (posted_quit.set() or 1),
            GetMessageW=lambda *_: 0 if posted_quit.wait(waiting.HANG_SECONDS) else 1,
            TranslateMessage=lambda *_: 1,
            DispatchMessageW=lambda *_: 1,
        )
        kernel = SimpleNamespace(GetCurrentThreadId=lambda: 7)
        backend._native = lambda: (user, kernel, None)
        with patch.object(native.ctypes, 'WINFUNCTYPE', side_effect=lambda *args: lambda callback: callback,
                          create=True):
            stop = backend.subscribe(lambda: None)
        self.assertIsNotNone(stop)
        stop()
        self.assertTrue(posted_quit.is_set())
        self.assertTrue(waiting.happened(unhooked))

    def test_windows_character_state_uses_integer_vk_values(self):
        backend = self.backend()
        backend.parts.injector = SimpleNamespace(_state_lock=threading.RLock(), VK_MAP={'ctrl': 17}, _char_vk_down={'z': 90})
        backend.parts.desktop.user32 = SimpleNamespace(GetAsyncKeyState=lambda vk: 0x8000 if vk == 90 else 0)
        self.assertEqual(backend.physical_inputs(), {('key', 'z')})

    def test_windows_real_modifier_map_avoids_generic_alias_conflicts(self):
        backend = self.backend()
        backend.parts.injector = SimpleNamespace(_state_lock=threading.RLock(),
            VK_MAP=real_keys.VK_MAP, _char_vk_down={})
        for generic, side, name in ((0x10, 0xa0, 'shift'), (0x11, 0xa2, 'ctrl'),
                                    (0x12, 0xa4, 'alt'), (0x11, 0xa3, 'ctrl_r')):
            backend.parts.desktop.user32 = SimpleNamespace(
                GetAsyncKeyState=lambda vk, generic=generic, side=side: 0x8000 if vk in (generic, side) else 0)
            self.assertEqual(backend.physical_inputs(), {('key', name)})

    def test_x11_character_state_uses_keycode_shift_tuple(self):
        backend = self.backend(native.X11Backend)
        bits = bytearray(32); bits[52 // 8] = 1 << (52 % 8)
        conn = SimpleNamespace(display=SimpleNamespace(query_keymap=lambda: bits),
                               root=SimpleNamespace(query_pointer=lambda: SimpleNamespace(mask=0)))
        backend.parts.desktop = SimpleNamespace(_session=lambda: nullcontext(conn), _BUTTON_MASKS={})
        backend.parts.injector = SimpleNamespace(_lock=threading.RLock(), NAME_TO_CODE={}, KEYCODE_OFFSET=8,
                                                _state=SimpleNamespace(chars_down={'z': (52, None)}))
        self.assertEqual(backend.physical_inputs(), {('key', 'z')})

    def test_x11_support_probe_preserves_the_real_spare_mapping_operation(self):
        backend = self.backend(native.X11Backend)
        keymap = SimpleNamespace(min_keycode=8, max_keycode=10, keysym=lambda *args: 0,
                                 text=lambda _: '', empty=lambda _: True)
        layout = real_x11.Layout(keymap)
        backend.parts.injector = SimpleNamespace(Layout=real_x11.Layout, KeyState=real_x11.KeyState,
            plan_key=real_x11.plan_key, _current_layout=lambda _: layout,
            _talk=lambda callback: callback(SimpleNamespace(state=lambda: (0, 0))))
        self.assertTrue(backend.supports_key('\u2603'))
        actual = real_x11.plan_key('\u2603', True, None, real_x11.KeyState(), layout, 0, 0)
        self.assertTrue(any(step[0] == real_x11.MAP for step in actual), actual)

    def test_pointer_refusal_never_uses_service_restart_fallback(self):
        backend = self.backend()
        backend.parts.desktop.user32 = SimpleNamespace(SetCursorPos=lambda x, y: False)
        with self.assertRaises(StepFailure): backend.move(12, 20)

    def test_exact_native_launch_has_no_shell_or_app_arguments(self):
        backend = self.backend()
        with patch.object(backend, 'resolve_app', return_value='native-app'), \
             patch.object(native.subprocess, 'Popen') as launch:
            backend.open_app('native-app')
            self.assertEqual(launch.call_args.args, (['native-app'],))
            self.assertEqual(launch.call_args.kwargs, {'shell': False, 'close_fds': True})

    def test_elf_symlink_script_and_nonlocal_executable_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            program = root / 'editor'; program.write_bytes(b'\x7fELF' + b'\0' * 64); program.chmod(0o700)
            script = root / 'helper'; script.write_bytes(b'#!/bin/sh\n'); script.chmod(0o700)
            alias = root / 'alias'
            try: alias.symlink_to(program)
            except OSError: alias = script
            if os.name == 'nt':
                executable_info = SimpleNamespace(st_mode=stat.S_IFREG | stat.S_IXUSR)
                with patch.object(Path, 'stat', return_value=executable_info):
                    self.assertEqual(native.executable(str(program), lambda _: True, 'linux'),
                                     os.path.normcase(str(program)))
            else:
                self.assertEqual(native.executable(str(program), lambda _: True, 'linux'),
                                 os.path.normcase(str(program)))
            self.assertIsNone(native.executable(str(alias), lambda _: True, 'linux'))
            self.assertIsNone(native.executable(str(script), lambda _: True, 'linux'))
            self.assertIsNone(native.executable(str(program), lambda _: False, 'linux'))

    def test_x11_default_handler_template_never_runs_extra_arguments(self):
        backend = self.backend(native.X11Backend)
        gio, gobject = MagicMock(), MagicMock()
        gio.g_app_info_get_default_for_uri_scheme.return_value = 9
        gio.g_app_info_get_commandline.return_value = b'/usr/bin/editor --execute %u'
        with patch.object(native.ctypes, 'CDLL', side_effect=[gio, gobject]), \
             patch.object(native.subprocess, 'Popen') as launch:
            with self.assertRaises(RunAbort): backend.open_url('https://example.com/')
            launch.assert_not_called()

    def test_x11_native_relative_handler_resolves_to_exact_local_executable(self):
        backend = self.backend(native.X11Backend)
        gio, gobject = MagicMock(), MagicMock()
        gio.g_app_info_get_default_for_uri_scheme.return_value = 9
        gio.g_app_info_get_commandline.return_value = b'editor %u'
        with tempfile.TemporaryDirectory() as directory:
            editor = (Path(directory) / 'editor').resolve()
            editor.write_bytes(b'\x7fELF' + b'\0' * 64)
            with patch.object(native.ctypes, 'CDLL', side_effect=[gio, gobject]), \
                 patch('shutil.which', return_value=str(editor)), \
                 patch.object(backend, 'resolve_app', side_effect=lambda identity: identity), \
                 patch.object(backend, '_launch_object') as launch:
                backend.open_url('https://example.com/')
                self.assertEqual(launch.call_args.args, (str(editor), 'https://example.com/'))

    def test_windows_exact_foreground_path_and_elevation(self):
        from ctypes import wintypes as w
        backend = self.backend()
        user, kernel, advapi = MagicMock(), MagicMock(), MagicMock()
        user.GetForegroundWindow.return_value = 100
        def pid(window, output): output._obj.value = 7; return 1
        user.GetWindowThreadProcessId.side_effect = pid
        kernel.OpenProcess.return_value = 101
        def token(process, access, output): output._obj.value = 102; return 1
        advapi.OpenProcessToken.side_effect = token
        elevated = [False]
        def info(handle, kind, output, size, needed): output._obj.value = int(elevated[0]); return 1
        advapi.GetTokenInformation.side_effect = info
        def image(handle, flags, output, length): output.value = 'C:\\Apps\\Editor.exe'; return 1
        kernel.QueryFullProcessImageNameW.side_effect = image
        with patch.object(backend, '_native', return_value=(user, kernel, advapi)), \
             patch.object(backend, 'resolve_app', side_effect=lambda identity: identity):
            self.assertEqual(backend.frontmost(), 'C:\\Apps\\Editor.exe')
            elevated[0] = True
            self.assertIsNone(backend.frontmost())


if __name__ == '__main__': unittest.main()
