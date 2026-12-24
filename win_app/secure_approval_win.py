import ctypes as c
from ctypes import wintypes as w
import threading
import time
import uuid

from core import secure_approval as approval, secure_approval_text as wording
from core.i18n import tr
from secure_desktop_win import a32, desktop_name, input_desktop_name, k32, signature, u32


g32 = c.WinDLL("gdi32", use_last_error=True)
LRESULT = c.c_ssize_t
WNDPROC = getattr(c, "WINFUNCTYPE", c.CFUNCTYPE)(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
DESKTOP_SDDL = "D:P(A;;GA;;;SY)(A;;GA;;;BA)"
_GENERIC_ALL = 0x10000000
_DESKTOP_SWITCH = 0x0100
_HARDWARE, _INJECTED = 1, 2
_MATCH, _CANCEL = 1001, 2
_WM_DESTROY, _WM_CLOSE, _WM_SETFONT, _WM_COMMAND, _WM_TIMER, _WM_CTLCOLORSTATIC = 0x2, 0x10, 0x30, 0x111, 0x113, 0x138
_WIDTH, _HEIGHT = 600, 330
END_SECONDS = 20.0
_CLASS, _FACE = "BeamerSecureApproval", "Segoe UI"


class SECURITY_ATTRIBUTES(c.Structure):
    _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", w.LPVOID), ("bInheritHandle", w.BOOL)]


class WNDCLASS(c.Structure):
    _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", c.c_int), ("cbWndExtra", c.c_int),
                ("hInstance", w.HANDLE), ("hIcon", w.HANDLE), ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE),
                ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR)]


class INPUT_MESSAGE_SOURCE(c.Structure):
    _fields_ = [("deviceType", c.c_int), ("originId", c.c_int)]


signature(a32, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
          w.LPCWSTR, w.DWORD, c.POINTER(w.LPVOID), w.LPVOID)
signature(k32, "LocalFree", w.HANDLE, w.HANDLE)
signature(k32, "GetModuleHandleW", w.HANDLE, w.LPCWSTR)
signature(u32, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, c.POINTER(SECURITY_ATTRIBUTES))
signature(u32, "SwitchDesktop", w.BOOL, w.HANDLE)
signature(u32, "RegisterClassW", w.ATOM, c.POINTER(WNDCLASS))
signature(u32, "UnregisterClassW", w.BOOL, w.LPCWSTR, w.HANDLE)
signature(u32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int,
          w.HWND, w.HANDLE, w.HANDLE, w.LPVOID)
signature(u32, "DefWindowProcW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
signature(u32, "DestroyWindow", w.BOOL, w.HWND)
signature(u32, "GetMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
signature(u32, "IsDialogMessageW", w.BOOL, w.HWND, c.POINTER(w.MSG))
signature(u32, "TranslateMessage", w.BOOL, c.POINTER(w.MSG))
signature(u32, "DispatchMessageW", LRESULT, c.POINTER(w.MSG))
signature(u32, "PostQuitMessage", None, c.c_int)
signature(u32, "SetTimer", c.c_size_t, w.HWND, c.c_size_t, w.UINT, w.LPVOID)
signature(u32, "SetWindowTextW", w.BOOL, w.HWND, w.LPCWSTR)
signature(u32, "SetWindowPos", w.BOOL, w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT)
signature(u32, "ShowWindow", w.BOOL, w.HWND, c.c_int)
signature(u32, "EnableWindow", w.BOOL, w.HWND, w.BOOL)
signature(u32, "SetForegroundWindow", w.BOOL, w.HWND)
signature(u32, "SetFocus", w.HWND, w.HWND)
signature(u32, "SendMessageW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
signature(u32, "LoadCursorW", w.HANDLE, w.HANDLE, w.LPVOID)
signature(u32, "GetSystemMetrics", c.c_int, c.c_int)
signature(u32, "GetCurrentInputMessageSource", w.BOOL, c.POINTER(INPUT_MESSAGE_SOURCE))
signature(u32, "GetDpiForSystem", w.UINT)
signature(u32, "SetProcessDpiAwarenessContext", w.BOOL, w.HANDLE)
signature(g32, "CreateFontW", w.HANDLE, *([c.c_int] * 5), *([w.DWORD] * 8), w.LPCWSTR)
signature(g32, "DeleteObject", w.BOOL, w.HANDLE)
signature(g32, "GetStockObject", w.HANDLE, c.c_int)


def _failed(what):
    return OSError(c.get_last_error() or 1, what)


def is_input(message):
    return 0x0100 <= message <= 0x0109 or 0x0201 <= message <= 0x020E or 0x0245 <= message <= 0x0257


def is_frame_click(message):
    return 0x00A1 <= message <= 0x00AD


def input_origin():
    source = INPUT_MESSAGE_SOURCE()
    return source.originId if u32.GetCurrentInputMessageSource(c.byref(source)) else 0


def allowed(message):
    if is_input(message):
        return from_hardware()
    return not is_frame_click(message) or input_origin() != _INJECTED


def from_hardware(origin=None):
    if origin is None:
        origin = input_origin()
    return origin == _HARDWARE


class Dialog:
    def __init__(self, side, name):
        self.side, self.name = side, name or tr("the other computer")
        self.shown = None
        self.ended_at = None
        self.by_hand = False
        self.window = self.match = None
        self.procedure = WNDPROC(self._message)
        self.fonts = []

    def press(self, control):
        if not self.by_hand:
            return
        if control == _CANCEL:
            self.cancel()
        elif control == _MATCH and self.shown is not None and self.shown.state == approval.COMPARE:
            self.side.approve(self.shown)
            self.refresh()

    def cancel(self):
        self.side.cancel()
        self.close()

    def handle(self, message, permitted):
        if not permitted:
            return False
        self.by_hand = is_input(message)
        return True

    def refresh(self):
        view = self.side.view()
        if view == self.shown:
            if self.ended_at is not None and time.monotonic() - self.ended_at >= END_SECONDS:
                self.close()
            return
        self.shown = view
        ended = view.state in (approval.DONE, approval.FAILED)
        self.ended_at = time.monotonic() if ended else None
        self.write(wording.on_pc(view, self.name), wording.digits(view), view.state == approval.COMPARE,
                   tr("Close") if ended else tr("Numbers differ") if view.state == approval.COMPARE else tr("Cancel"))

    def write(self, text, digits, comparing, leave):
        u32.SetWindowTextW(self.text, text)
        u32.SetWindowTextW(self.digits, digits)
        u32.EnableWindow(self.match, comparing)
        u32.ShowWindow(self.match, 5 if comparing else 0)
        u32.SetWindowTextW(self.leave, leave)
        u32.SetFocus(self.leave)

    def close(self):
        if self.window:
            window, self.window = self.window, None
            u32.DestroyWindow(window)

    def _message(self, window, message, wide, long):
        if message == _WM_COMMAND and wide >> 16 == 0:
            self.press(wide & 0xFFFF)
            return 0
        if message == _WM_CLOSE:
            self.cancel()
            return 0
        if message == _WM_CTLCOLORSTATIC:
            return g32.GetStockObject(0) or 0
        if message == _WM_DESTROY:
            u32.PostQuitMessage(0)
            return 0
        return u32.DefWindowProcW(window, message, wide, long)

    def build(self):
        scale = max(96, u32.GetDpiForSystem()) / 96

        def px(value):
            return round(value * scale)

        def font(size, weight):
            handle = g32.CreateFontW(-px(size), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, _FACE)
            self.fonts.append(handle)
            return handle

        instance = k32.GetModuleHandleW(None)
        kind = WNDCLASS(lpfnWndProc=self.procedure, hInstance=instance, lpszClassName=_CLASS,
                        hCursor=u32.LoadCursorW(None, 32512), hbrBackground=g32.GetStockObject(0))
        if not u32.RegisterClassW(c.byref(kind)):
            raise _failed("window class")
        width, height = px(_WIDTH), px(_HEIGHT)
        left = max(0, (u32.GetSystemMetrics(0) - width) // 2)
        top = max(0, (u32.GetSystemMetrics(1) - height) // 2)
        self.window = u32.CreateWindowExW(0x00010000, _CLASS, tr("Beamer"), 0x80C80000,
                                          left, top, width, height, None, None, instance, None)
        if not self.window:
            raise _failed("window")

        def child(kind, text, style, x, y, wide, high, control, face):
            handle = u32.CreateWindowExW(0, kind, text, 0x50000000 | style, px(x), px(y), px(wide), px(high),
                                         self.window, control, instance, None)
            if not handle:
                raise _failed("control")
            u32.SendMessageW(handle, _WM_SETFONT, face, 1)
            return handle

        body = font(15, 400)
        child("static", tr("Approve secure input for {name}?").format(name=self.name), 0x4080, 24, 18, 536, 28, None, font(20, 600))
        self.text = child("static", "", 0x80, 24, 56, 536, 84, None, body)
        self.digits = child("static", "", 0x81, 24, 146, 536, 56, None, font(42, 600))
        child("static", tr("Approve only if you started this yourself."), 0x80, 24, 210, 536, 22, None, body)
        self.match = child("button", tr("Numbers match"), 0x10000, 240, 244, 180, 34, _MATCH, body)
        self.leave = child("button", tr("Cancel"), 0x10001, 432, 244, 128, 34, _CANCEL, body)
        self.refresh()
        u32.SetTimer(self.window, 1, 100, None)
        u32.SetWindowPos(self.window, None, 0, 0, 0, 0, 0x0043)

    def loop(self, still_ours):
        message = w.MSG()
        while self.window and u32.GetMessageW(c.byref(message), None, 0, 0) > 0:
            if message.message == _WM_TIMER:
                if not still_ours():
                    self.cancel()
                    continue
                self.refresh()
                continue
            if not self.handle(message.message, allowed(message.message)):
                continue
            try:
                if self.window and not u32.IsDialogMessageW(self.window, c.byref(message)):
                    u32.TranslateMessage(c.byref(message))
                    u32.DispatchMessageW(c.byref(message))
            finally:
                self.by_hand = False

    def release(self):
        self.close()
        u32.UnregisterClassW(_CLASS, k32.GetModuleHandleW(None))
        for handle in self.fonts:
            g32.DeleteObject(handle)


def _own_desktop(name, sddl=DESKTOP_SDDL):
    descriptor = w.LPVOID()
    if not a32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(descriptor), None):
        raise _failed("desktop permissions")
    try:
        attributes = SECURITY_ATTRIBUTES(c.sizeof(SECURITY_ATTRIBUTES), descriptor, False)
        handle = u32.CreateDesktopW(name, None, None, 0, _GENERIC_ALL, c.byref(attributes))
        if not handle:
            raise _failed("desktop")
        return handle
    finally:
        k32.LocalFree(descriptor)


def _run(side, name):
    u32.SetProcessDpiAwarenessContext(-2)
    before = u32.OpenInputDesktop(0, False, _DESKTOP_SWITCH)
    if not before:
        raise _failed("current desktop")
    own = None
    try:
        own_name = "BeamerApproval-" + uuid.uuid4().hex
        own = _own_desktop(own_name)
        if not u32.SetThreadDesktop(own) or desktop_name(own) != own_name:
            raise _failed("approval desktop")
        dialog = Dialog(side, name)
        try:
            dialog.build()
            if not u32.SwitchDesktop(own):
                raise _failed("approval desktop")
            u32.SetForegroundWindow(dialog.window)
            u32.SetFocus(dialog.leave)
            dialog.loop(lambda: input_desktop_name() in (None, "Winlogon", own_name))
        finally:
            dialog.release()
    finally:
        u32.SwitchDesktop(before)
        u32.CloseDesktop(before)
        if own:
            u32.CloseDesktop(own)


def show(side, name):
    failure = []

    def run():
        try:
            _run(side, name)
        except BaseException as exc:
            failure.append(exc)
            side.cancel()

    thread = threading.Thread(target=run, name="Beamer-approval-window")
    thread.start()
    thread.join()
    if failure:
        raise failure[0]
