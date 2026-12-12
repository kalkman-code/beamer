"""Native Windows/X11 Beam operations; no Qt dependency or shell execution."""

import ctypes
import os
import select
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path

from core.beam_native import safe_url, native_completion
from core.beam_runner import RunAbort, StepFailure
from core.beam_store import _check_bindings


def executable(identity, local_file, platform):
    try:
        path = Path(identity)
        resolved = path.resolve(strict=True)
        if not path.is_absolute() or os.path.normcase(str(path)) != os.path.normcase(str(resolved)):
            return None
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode) or not local_file(resolved):
            return None
        with resolved.open('rb') as source: magic = source.read(4)
        if platform == 'windows':
            if resolved.suffix.casefold() != '.exe' or not magic.startswith(b'MZ'):
                return None
        elif not magic.startswith(b'\x7fELF') or not info.st_mode & 0o111:
            return None
        _check_bindings({'app': {'kind': 'app', 'identity': str(resolved), 'label': resolved.stem}})
        return os.path.normcase(str(resolved))
    except (OSError, ValueError):
        return None


class Backend:
    def __init__(self, app, parts, beamer_action):
        self.app, self.parts, self.beamer_action = app, parts, beamer_action
        self.platform = 'linux' if sys.platform.startswith('linux') else 'windows'

    def displays(self):
        return {} if self.parts.WAYLAND else self.parts.desktop.local_display_map()

    def pointer(self): return self.parts.desktop.cursor_position()
    def resolve_app(self, identity): return executable(identity, self.local_file, self.platform)
    def inject_key(self, key, down): self.parts.injector.inject_key(key, down)
    def inject_text(self, text): self.parts.injector.inject_text(text)
    def inject_mouse_button(self, name, down): self.parts.injector.inject_mouse_button(name, down)
    def beamer(self, action):
        def submit(complete):
            def perform():
                try:
                    self.before_effect()
                    self.beamer_action(action)
                    complete(True)
                except Exception as error: complete(error)
            self.app.bridge.beam_call.emit(perform)
        native_completion(submit, self.cancel_event)

    def physically_held(self, kind, name):
        runtime = self.app.beam_endpoint.runtime
        return (kind, name) in runtime.hardware_held()

    def forget_owned(self, kind, name):
        keys = self.parts.injector
        lock = keys._state_lock if self.platform == 'windows' else keys._lock
        with lock:
            if kind == 'button': keys._buttons_down.discard(name)
            elif self.platform == 'windows':
                keys._mods_down.discard(name); keys._named_down.pop(name, None); keys._char_vk_down.pop(name, None)
            else:
                keys._state.mods_down.discard(name); keys._state.chars_down.pop(name, None)
                code = keys.NAME_TO_CODE.get(name)
                if code is not None: keys._state.named_down.discard(code + keys.KEYCODE_OFFSET)

    def injected_inputs(self):
        keys = self.parts.injector
        if self.platform == 'windows':
            with keys._state_lock:
                return ({('key', name) for name in keys._mods_down | set(keys._named_down) | set(keys._char_vk_down)}
                        | {('button', name) for name in keys._buttons_down})
        with keys._lock:
            return ({('key', name) for name in keys._state.mods_down | set(keys._state.chars_down)}
                    | {('key', next((name for name, code in keys.NAME_TO_CODE.items()
                                    if code + keys.KEYCODE_OFFSET == key), f'code_{key}'))
                       for key in keys._state.named_down}
                    | {('button', name) for name in keys._buttons_down})

    def open_app(self, identity):
        if self.resolve_app(identity) is None:
            raise RunAbort('unsupported_context')
        self.before_effect()
        try:
            # Exact reviewed executable, no arguments; CreateProcess fails rather than elevating.
            subprocess.Popen([identity], shell=False, close_fds=True)
        except OSError:
            raise StepFailure('Application launch refused') from None

    def _launch_object(self, identity, target):
        if self.resolve_app(identity) is None:
            raise RunAbort('unsupported_context')
        self.before_effect()
        try:
            subprocess.Popen([identity, str(target)], shell=False, close_fds=True)
        except OSError:
            raise StepFailure('Open request refused') from None

    def open_file(self, path): self._associated(str(path), path.suffix.casefold())
    def open_url(self, url): self._associated(safe_url(url), 'https')


class WindowsBackend(Backend):
    def coordinate_signature(self):
        from ctypes import wintypes as w
        user, _, _ = self._native()
        user.GetThreadDpiAwarenessContext.restype = w.HANDLE
        user.GetAwarenessFromDpiAwarenessContext.argtypes = [w.HANDLE]
        if user.GetAwarenessFromDpiAwarenessContext(user.GetThreadDpiAwarenessContext()) != 2:
            raise RunAbort('unsupported_context')
        user.MonitorFromPoint.argtypes = [w.POINT, w.DWORD]; user.MonitorFromPoint.restype = w.HANDLE
        shcore = ctypes.WinDLL('shcore', use_last_error=True)
        shcore.GetDpiForMonitor.argtypes = [w.HANDLE, ctypes.c_int, ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT)]
        result = {}
        for identity, rect in self.displays().items():
            monitor = user.MonitorFromPoint(w.POINT(round(rect.x + rect.width / 2), round(rect.y + rect.height / 2)), 0)
            x, y = w.UINT(), w.UINT()
            if not monitor or shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(x), ctypes.byref(y)) != 0 or not x.value or not y.value:
                raise RunAbort('unsupported_context')
            result[identity] = x.value, y.value
        return result

    def logical_point(self, identity, x, y):
        rect = self.displays().get(identity)
        dpi = self.coordinate_signature().get(identity)
        if rect is None or dpi is None or x < 0 or y < 0: return None
        return rect.x + x * dpi[0] / 96, rect.y + y * dpi[1] / 96

    def _native(self):
        from ctypes import wintypes as w
        user = ctypes.WinDLL('user32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]; kernel.OpenProcess.restype = w.HANDLE
        kernel.CloseHandle.argtypes = [w.HANDLE]
        kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        user.GetForegroundWindow.restype = w.HWND
        user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        advapi.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        advapi.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        return user, kernel, advapi

    def _foreground(self):
        from ctypes import wintypes as w
        user, kernel, advapi = self._native()
        window = user.GetForegroundWindow()
        pid = w.DWORD()
        if not window or not user.GetWindowThreadProcessId(window, ctypes.byref(pid)):
            return None
        process = kernel.OpenProcess(0x1000, False, pid.value)
        if not process: return None
        token = w.HANDLE()
        try:
            if not advapi.OpenProcessToken(process, 8, ctypes.byref(token)): return None
            elevated, needed = w.DWORD(), w.DWORD()
            if not advapi.GetTokenInformation(token, 20, ctypes.byref(elevated),
                                              ctypes.sizeof(elevated), ctypes.byref(needed)):
                return None
            if elevated.value: return None
            size = w.DWORD(32768); name = ctypes.create_unicode_buffer(size.value)
            if not kernel.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size)): return None
            if user.GetForegroundWindow() != window: return None
            return self.resolve_app(name.value)
        finally:
            if token: kernel.CloseHandle(token)
            kernel.CloseHandle(process)

    def frontmost(self): return self._foreground()

    def session_ready(self):
        import secure_desktop_win as secure
        try:
            if (secure.current_session() != secure.active_console_session()
                    or secure.input_desktop_name() != 'Default'):
                return False
            return True if self._foreground() is not None else None
        except (OSError, AttributeError): return None

    def local_file(self, path):
        from ctypes import wintypes as w
        root = Path(path).anchor
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetDriveTypeW.argtypes = [w.LPCWSTR]; kernel.GetDriveTypeW.restype = w.UINT
        return bool(root and kernel.GetDriveTypeW(root) in (2, 3))

    def physical_inputs(self):
        keys = self.parts.injector
        user = self.parts.desktop.user32
        with keys._state_lock:
            names = {vk: name for name, vk in keys.VK_MAP.items()}
            names.update({vk: name for name, vk in keys._char_vk_down.items()})
        held = set()
        buttons = {1: 'left', 2: 'right', 4: 'middle', 5: 'back', 6: 'forward'}
        pressed = {vk for vk in range(1, 256) if user.GetAsyncKeyState(vk) & 0x8000}
        aliases = {0x10: (0xa0, 0xa1), 0x11: (0xa2, 0xa3), 0x12: (0xa4, 0xa5)}
        names.update({0x10: 'shift', 0x11: 'ctrl', 0x12: 'alt'})
        for vk in range(1, 256):
            if vk in aliases and pressed.intersection(aliases[vk]): continue
            if vk in pressed:
                held.add(('button', buttons[vk]) if vk in buttons else ('key', names.get(vk, f'vk_{vk}')))
        return held

    def supports_key(self, key):
        keys = self.parts.injector
        return key in keys.VK_MAP or len(key) == 1 and keys._vk_key_scan(key) != -1

    def move(self, x, y):
        if not self.parts.desktop.user32.SetCursorPos(round(x), round(y)):
            raise StepFailure('Pointer placement refused')

    def _associated(self, target, association):
        from ctypes import wintypes as w
        shlwapi = ctypes.WinDLL('shlwapi', use_last_error=True)
        query = shlwapi.AssocQueryStringW
        query.argtypes = [w.DWORD, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        query.restype = ctypes.c_long
        length = w.DWORD(32768); command = ctypes.create_unicode_buffer(length.value)
        if query(0x1000 if association == 'https' else 0, 1, association, 'open', command, ctypes.byref(length)) != 0:
            raise RunAbort('unsupported_context')
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        shell.CommandLineToArgvW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        shell.CommandLineToArgvW.restype = ctypes.POINTER(w.LPWSTR)
        count = ctypes.c_int(); argv = shell.CommandLineToArgvW(command.value, ctypes.byref(count))
        if not argv: raise RunAbort('unsupported_context')
        try:
            parts = [argv[index] for index in range(count.value)]
        finally:
            kernel = ctypes.WinDLL('kernel32'); kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree(argv)
        # Do not evaluate command templates or allow registry-supplied arguments/scripts.
        if len(parts) != 2 or parts[1].casefold() not in ('%1', '%l', '%u'):
            raise RunAbort('unsupported_context')
        identity = self.resolve_app(parts[0])
        if identity is None: raise RunAbort('unsupported_context')
        self._launch_object(identity, target)

    def subscribe(self, changed):
        from ctypes import wintypes as w
        ready = threading.Event(); cancelled = threading.Event(); thread_id = []; handles = []
        user, kernel, _ = self._native()
        callback_type = ctypes.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG, w.DWORD, w.DWORD)
        callback = callback_type(lambda *_: changed())
        user.SetWinEventHook.argtypes = [w.DWORD, w.DWORD, w.HMODULE, callback_type, w.DWORD, w.DWORD, w.DWORD]
        user.SetWinEventHook.restype = w.HANDLE
        user.UnhookWinEvent.argtypes = [w.HANDLE]
        def listen():
            message = w.MSG()
            user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            thread_id.append(kernel.GetCurrentThreadId())
            hook = user.SetWinEventHook(3, 3, None, callback, 0, 0, 0)
            handles.append(hook); ready.set()
            if not hook: return
            if cancelled.is_set():
                user.UnhookWinEvent(hook)
                return
            try:
                while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                    user.TranslateMessage(ctypes.byref(message)); user.DispatchMessageW(ctypes.byref(message))
            finally: user.UnhookWinEvent(hook)
        worker = threading.Thread(target=listen, name='Beam-foreground', daemon=True); worker.start()
        if not ready.wait(.25):
            cancelled.set()
            # PeekMessageW above creates the thread queue before an early WM_QUIT can arrive.
            if thread_id: user.PostThreadMessageW(thread_id[0], 0x12, 0, 0)
            worker.join(.25)
            return None
        if not handles or not handles[0]: return None
        def stop():
            cancelled.set()
            user.PostThreadMessageW(thread_id[0], 0x12, 0, 0); worker.join(.25)
        return stop


class X11Backend(Backend):
    def session_ready(self):
        if self.parts.WAYLAND: return None
        desktop = self.parts.desktop
        observed = desktop.refresh_lock_state()
        return None if observed is None else not observed

    def frontmost(self):
        desktop = self.parts.desktop
        try:
            with desktop._session() as conn:
                active = desktop._property(conn, conn.root, '_NET_ACTIVE_WINDOW')
                if not active or not active[0]: return None
                window = conn.display.create_resource_object('window', active[0])
                pid = desktop._property(conn, window, '_NET_WM_PID')
                machine = window.get_wm_client_machine()
                if not pid or len(pid) != 1 or machine not in (socket.gethostname(), socket.getfqdn(), 'localhost'):
                    return None
                process = Path('/proc') / str(int(pid[0]))
                if process.stat().st_uid != os.getuid(): return None
                identity = str((process / 'exe').resolve(strict=True))
                if desktop._property(conn, conn.root, '_NET_ACTIVE_WINDOW')[0] != active[0]: return None
                return self.resolve_app(identity)
        except (OSError, ValueError, AttributeError, IndexError): return None

    def local_file(self, path):
        try:
            real = str(Path(path).resolve(strict=True)); matches = []
            with open('/proc/self/mountinfo', encoding='utf-8') as source:
                for row in source:
                    fields = row.split(); separator = fields.index('-')
                    mount = fields[4].replace('\\040', ' ').replace('\\134', '\\')
                    if real == mount or real.startswith(mount.rstrip('/') + '/'):
                        matches.append((len(mount), fields[separator + 1]))
            return bool(matches and max(matches)[1] in ('ext2', 'ext3', 'ext4', 'btrfs', 'xfs', 'tmpfs', 'overlay', 'zfs'))
        except (OSError, ValueError, IndexError): return False

    def physical_inputs(self):
        desktop, keys = self.parts.desktop, self.parts.injector
        with desktop._session() as conn:
            pressed = conn.display.query_keymap()
            mask = conn.root.query_pointer().mask
        names = {code + keys.KEYCODE_OFFSET: name for name, code in keys.NAME_TO_CODE.items()}
        with keys._lock:
            names.update({values[0]: name for name, values in keys._state.chars_down.items()})
        result = {('key', names.get(code, f'code_{code}')) for code in range(256)
                  if pressed[code // 8] & (1 << (code % 8))}
        result.update(('button', name) for name, flag in desktop._BUTTON_MASKS.items() if mask & flag)
        return result

    def supports_key(self, key):
        keys = self.parts.injector
        def probe(conn):
            current = keys._current_layout(conn)
            detached = keys.Layout(current.keymap)
            detached.mapped = dict(current.mapped)
            return bool(keys.plan_key(key, True, None, keys.KeyState(), detached, *conn.state()))
        return keys._talk(probe)

    def move(self, x, y): self.parts.injector.move_to(round(x), round(y))

    def _associated(self, target, association):
        # GIO resolves the local default. Its Exec text is never executed or expanded by Beamer.
        gio = ctypes.CDLL('libgio-2.0.so.0'); gobject = ctypes.CDLL('libgobject-2.0.so.0')
        gio.g_app_info_get_default_for_uri_scheme.argtypes = [ctypes.c_char_p]
        gio.g_app_info_get_default_for_uri_scheme.restype = ctypes.c_void_p
        gio.g_content_type_guess.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
        gio.g_content_type_guess.restype = ctypes.c_void_p
        gio.g_app_info_get_default_for_type.argtypes = [ctypes.c_char_p, ctypes.c_int]
        gio.g_app_info_get_default_for_type.restype = ctypes.c_void_p
        gio.g_app_info_get_commandline.argtypes = [ctypes.c_void_p]
        gio.g_app_info_get_commandline.restype = ctypes.c_char_p
        gobject.g_object_unref.argtypes = [ctypes.c_void_p]
        if association == 'https':
            application = gio.g_app_info_get_default_for_uri_scheme(b'https')
        else:
            content = gio.g_content_type_guess(os.fsencode(target), None, 0, None)
            if not content: raise RunAbort('unsupported_context')
            try: application = gio.g_app_info_get_default_for_type(ctypes.cast(content, ctypes.c_char_p), False)
            finally:
                glib = ctypes.CDLL('libglib-2.0.so.0'); glib.g_free.argtypes = [ctypes.c_void_p]; glib.g_free(content)
        if not application: raise RunAbort('unsupported_context')
        try:
            command = gio.g_app_info_get_commandline(application)
            parts = shlex.split(command.decode('utf-8')) if command else []
        finally: gobject.g_object_unref(application)
        if len(parts) != 2 or parts[1] not in ('%f', '%F', '%u', '%U'):
            raise RunAbort('unsupported_context')
        try:
            program = Path(parts[0])
            if not program.is_absolute():
                if program.name != parts[0]: raise RunAbort('unsupported_context')
                located = shutil.which(parts[0])
                if located is None: raise RunAbort('unsupported_context')
                program = Path(located)
            identity = self.resolve_app(str(program.resolve(strict=True)))
        except OSError:
            raise RunAbort('unsupported_context') from None
        if identity is None: raise RunAbort('unsupported_context')
        self._launch_object(identity, target if association == 'https' or parts[1] in ('%f', '%F')
                            else Path(target).as_uri())

    def subscribe(self, changed):
        if self.parts.WAYLAND: return None
        from Xlib import X, display
        connection = display.Display(); root = connection.screen().root
        root.change_attributes(event_mask=X.PropertyChangeMask); connection.flush()
        read_end, write_end = os.pipe()
        def listen():
            try:
                while True:
                    readable, _, _ = select.select([connection.fileno(), read_end], [], [])
                    if read_end in readable: return
                    while connection.pending_events():
                        connection.next_event(); changed()
            finally: connection.close(); os.close(read_end)
        worker = threading.Thread(target=listen, name='Beam-X11-focus', daemon=True); worker.start()
        def stop():
            os.write(write_end, b'x'); os.close(write_end); worker.join(.25)
        return stop


def create_backend(app, parts, beamer_action):
    cls = X11Backend if sys.platform.startswith('linux') else WindowsBackend
    return cls(app, parts, beamer_action)
