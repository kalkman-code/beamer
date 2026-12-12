"""Existing terminal-window targets on Windows and X11; Wayland has no foreign-window adapter."""

import ctypes
import ntpath
from pathlib import Path
import secrets
import sys

from core import shell_targets
from core.i18n import N_

WINDOWS_TERMINALS = frozenset(('windowsterminal.exe', 'conhost.exe', 'openconsole.exe', 'powershell.exe', 'pwsh.exe',
                              'cmd.exe', 'wezterm-gui.exe', 'alacritty.exe', 'mintty.exe'))
X11_TERMINALS = frozenset(('kitty', 'alacritty', 'konsole', 'gnome-terminal', 'gnome-terminal-server',
                          'org.gnome.terminal', 'org.gnome.console', 'tilix', 'xfce4-terminal',
                          'xterm', 'uxterm', 'wezterm', 'org.wezfurlong.wezterm', 'ghostty'))
WAYLAND_REASON = N_('Wayland cannot select and activate another app’s terminal window through Beamer’s current protocols.')
_LIFETIME_PROPERTY = 'BeamerShellTarget_' + shell_targets.SESSION


def _win_api():
    from ctypes import wintypes as w
    user = ctypes.WinDLL('user32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    user.GetForegroundWindow.restype = w.HWND
    user.IsWindowVisible.argtypes = [w.HWND]
    user.IsIconic.argtypes = [w.HWND]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.SetForegroundWindow.argtypes = [w.HWND]
    user.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
    user.GetPropW.argtypes = [w.HWND, w.LPCWSTR]
    user.GetPropW.restype = w.HANDLE
    user.SetPropW.argtypes = [w.HWND, w.LPCWSTR, w.HANDLE]
    user.SetPropW.restype = w.BOOL
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [w.HANDLE]
    return user, kernel


def _win_lifetime(hwnd, user):
    # The window owns this integer property; destroying it invalidates a reused HWND.
    try:
        nonce = user.GetPropW(hwnd, _LIFETIME_PROPERTY)
        if not nonce:
            nonce = secrets.randbits(ctypes.sizeof(ctypes.c_void_p) * 8 - 1) or 1
            if not user.SetPropW(hwnd, _LIFETIME_PROPERTY, nonce):
                return None
            if user.GetPropW(hwnd, _LIFETIME_PROPERTY) != nonce:
                return None
        return format(int(nonce), 'x')
    except (OSError, TypeError, ValueError):
        return None


def _x11_lifetime(conn, window):
    # X properties die with the window, unlike a process start time or the numeric XID.
    try:
        atom = conn.display.intern_atom(_LIFETIME_PROPERTY)
        string = conn.display.intern_atom('STRING')
        prop = window.get_full_property(atom, 0)
        if prop is None:
            nonce = secrets.token_hex(16).encode('ascii')
            window.change_property(atom, string, 8, nonce)
            conn.display.sync()
            prop = window.get_full_property(atom, 0)
            if prop is None or bytes(prop.value) != nonce:
                return None
        if prop.format != 8 or prop.property_type != string:
            return None
        nonce = bytes(prop.value).decode('ascii')
        return nonce if len(nonce) == 32 and all(char in '0123456789abcdef' for char in nonce) else None
    except Exception:
        return None


def _win_record(hwnd, user, kernel):
    from ctypes import wintypes as w
    if not user.IsWindowVisible(hwnd):
        return None
    pid = w.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = kernel.OpenProcess(0x1000, False, pid.value)
    if not process:
        return None
    try:
        image, length = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
        if not kernel.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(length)):
            return None
        app = image.value
        if ntpath.basename(app).lower() not in WINDOWS_TERMINALS:
            return None
        created, ended, system, client = (w.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(process, ctypes.byref(created), ctypes.byref(ended),
                                      ctypes.byref(system), ctypes.byref(client)):
            return None
        title = ctypes.create_unicode_buffer(513)
        user.GetWindowTextW(hwnd, title, len(title))
        lifetime = _win_lifetime(hwnd, user)
        if lifetime is None:
            return None
        return dict(platform='windows', app=app, pid=pid.value,
                    started=str((created.dwHighDateTime << 32) | created.dwLowDateTime),
                    window=f'{int(hwnd)}:{lifetime}', session=shell_targets.SESSION,
                    title=''.join(char if ord(char) >= 32 else ' ' for char in title.value) or ntpath.basename(app))
    finally:
        kernel.CloseHandle(process)


def _windows():
    from ctypes import wintypes as w
    user, kernel = _win_api()
    result = []
    callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def inspect(hwnd, _):
        record = _win_record(hwnd, user, kernel)
        if record is not None:
            result.append(record)
        return True
    user.EnumWindows.argtypes = [callback_type, w.LPARAM]
    user.EnumWindows(callback_type(inspect), 0)
    return result


def _x11_record(conn, xid):
    import desktop_x11
    window = conn.display.create_resource_object('window', xid)
    classes = window.get_wm_class() or ()
    if not any(value.lower() in X11_TERMINALS for value in classes):
        return None
    pid = desktop_x11._property(conn, window, '_NET_WM_PID')
    if not pid or int(pid[0]) <= 0:
        return None
    pid = int(pid[0])
    # A PID can be reused; Linux's start ticks bind the selection to this process lifetime.
    stat = Path('/proc', str(pid), 'stat').read_text()
    started = stat.rsplit(')', 1)[1].split()[19]
    title = str(window.get_wm_name() or classes[-1])[:512]
    lifetime = _x11_lifetime(conn, window)
    if lifetime is None:
        return None
    return dict(platform='x11', app=classes[-1], pid=pid, started=started, window=f'{int(xid)}:{lifetime}',
                session=shell_targets.SESSION,
                title=''.join(char if ord(char) >= 32 else ' ' for char in title))


def windows(*, wayland=False):
    if wayland:
        return []
    try:
        if sys.platform == 'win32':
            return _windows()
        if not sys.platform.startswith('linux'):
            return []
        import desktop_x11
        with desktop_x11._session() as conn:
            result = []
            for xid in desktop_x11._property(conn, conn.root, '_NET_CLIENT_LIST') or ():
                try:
                    row = _x11_record(conn, xid)
                    if row is not None:
                        result.append(row)
                except Exception:
                    continue
            return result
    except Exception:
        return []


def observed(target):
    if target['session'] != shell_targets.SESSION:
        return False
    if target['platform'] == 'windows' and sys.platform == 'win32':
        user, kernel = _win_api()
        hwnd = user.GetForegroundWindow()
        current = _win_record(hwnd, user, kernel) if hwnd else None
        return current is not None and shell_targets.matches(target, current)
    if target['platform'] == 'x11' and sys.platform.startswith('linux'):
        import desktop_x11
        with desktop_x11._session() as conn:
            active = desktop_x11._property(conn, conn.root, '_NET_ACTIVE_WINDOW')
            current = _x11_record(conn, active[0]) if active and active[0] else None
            return current is not None and shell_targets.matches(target, current)
    return False


def _request(target):
    if target['platform'] == 'windows' and sys.platform == 'win32':
        user, kernel = _win_api()
        hwnd = int(target['window'].split(':', 1)[0])
        current = _win_record(hwnd, user, kernel)
        if current is None or not shell_targets.matches(target, current):
            return False
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 9)
        return bool(user.SetForegroundWindow(hwnd))
    if target['platform'] == 'x11' and sys.platform.startswith('linux'):
        import desktop_x11
        from Xlib import X, protocol
        with desktop_x11._session() as conn:
            xid = int(target['window'].split(':', 1)[0])
            current = _x11_record(conn, xid)
            if current is None or not shell_targets.matches(target, current):
                return False
            atom = conn.display.intern_atom('_NET_ACTIVE_WINDOW')
            if atom not in (desktop_x11._property(conn, conn.root, '_NET_SUPPORTED') or ()):
                return False
            event = protocol.event.ClientMessage(window=xid, client_type=atom,
                                                  data=(32, [1, X.CurrentTime, 0, 0, 0]))
            conn.root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            conn.display.flush()
            return True
    return False


def activate(target, *, wayland=False):
    if wayland:
        return 'unsupported'
    return shell_targets.activate(target, windows(), _request, observed)
