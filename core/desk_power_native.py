"""Lazy desktop power adapters. No call here requests a permission prompt.

Mac locking uses the app's supplied trusted, tagged Control+Command+Q injector. There is no
current supported lock CLI in macOS; display sleep does not guarantee that the session locks.
The power assertion bindings follow the IOPMLib SDK.
"""

import ctypes
import subprocess
import sys
import threading

_INHIBIT_METHOD = "Inhibit"
_UNINHIBIT_METHOD = "UnInhibit"


class LinuxAssertion:
    def __init__(self):
        self.connection = None
        self.cookie = None

    def acquire(self):
        from jeepney import DBusAddress, new_method_call
        from jeepney.low_level import MessageType, HeaderFields
        from jeepney.io.blocking import open_dbus_connection
        self.address = DBusAddress("/org/freedesktop/ScreenSaver", bus_name="org.freedesktop.ScreenSaver",
                                   interface="org.freedesktop.ScreenSaver")
        self._message = new_method_call
        self._reply_type = MessageType.method_return
        connection = open_dbus_connection(bus="SESSION")
        try:
            reply = connection.send_and_get_reply(new_method_call(
                self.address, _INHIBIT_METHOD, "ss", ("Beamer", "Keeping reference screens awake")), timeout=1.0)
            if (reply.header.message_type != self._reply_type
                    or reply.header.fields.get(HeaderFields.signature) != "u" or len(reply.body) != 1
                    or type(reply.body[0]) is not int or not 0 <= reply.body[0] <= 0xffffffff):
                raise OSError("Invalid display inhibitor reply")
            self.connection, self.cookie = connection, reply.body[0]
            return True
        except Exception:
            connection.close()
            raise

    def release(self):
        if self.connection is None:
            return
        connection, self.connection = self.connection, None
        cookie, self.cookie = self.cookie, None
        try:
            reply = connection.send_and_get_reply(self._message(
                self.address, _UNINHIBIT_METHOD, "u", (cookie,)), timeout=1.0)
            if reply.header.message_type != self._reply_type or reply.body:
                raise OSError("Could not release display inhibitor")
        finally:
            connection.close()


class NativeAssertion:
    def __init__(self, platform=None):
        self.platform = platform or sys.platform
        self._token = None
        self._release = None
        self._thread = None

    def acquire(self):
        if self._token is not None:
            return True
        if self.platform == "darwin":
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
            cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
            cf.CFStringCreateWithCString.restype = ctypes.c_void_p
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            io.IOPMAssertionCreateWithName.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                     ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            io.IOPMAssertionCreateWithName.restype = ctypes.c_int32
            io.IOPMAssertionRelease.argtypes = [ctypes.c_uint32]
            io.IOPMAssertionRelease.restype = ctypes.c_int32
            kind = cf.CFStringCreateWithCString(None, b"PreventUserIdleDisplaySleep", 0x08000100)
            name = cf.CFStringCreateWithCString(None, b"Beamer reference screen lease", 0x08000100)
            try:
                if not kind or not name:
                    raise OSError("Could not create display assertion strings")
                token = ctypes.c_uint32()
                if io.IOPMAssertionCreateWithName(kind, 255, name, ctypes.byref(token)) != 0:
                    raise OSError("Could not create display assertion")
                self._token, self._release = token.value, io.IOPMAssertionRelease
            finally:
                if kind:
                    cf.CFRelease(kind)
                if name:
                    cf.CFRelease(name)
        elif self.platform == "win32":
            call = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
            call.argtypes = [ctypes.c_uint32]
            call.restype = ctypes.c_uint32
            if not call(0x80000003):
                raise OSError("Could not prevent display idle sleep")
            self._token, self._release = True, call
            self._thread = threading.get_ident()
        elif self.platform.startswith("linux"):
            inhibitor = LinuxAssertion()
            inhibitor.acquire()
            self._token, self._release = inhibitor, inhibitor.release
            self._thread = threading.get_ident()
        else:
            return False
        return True

    def release(self):
        if self._token is None:
            return
        if self.platform == "win32" or self.platform.startswith("linux"):
            if self._thread != threading.get_ident():
                raise RuntimeError("Display assertion must close on its owning thread")
        if self.platform == "win32":
            if not self._release(0x80000000):
                raise OSError("Could not release display idle assertion")
        elif self.platform.startswith("linux"):
            try:
                self._release()
            finally:
                # Closing the private bus connection removes its inhibitor even on a bad reply.
                self._token = None
        elif self._release(self._token) != 0:
            raise OSError("Could not release display idle assertion")
        self._token = None


class NativePower:
    def __init__(self, *, platform=None, lock_callback=None, assertion=None, runner=subprocess.run):
        self.platform = platform or sys.platform
        self._lock_callback = lock_callback
        self._assertion = assertion if assertion is not None else NativeAssertion(self.platform)
        self._runner = runner
        self._active = False

    def lock(self):
        if self._lock_callback is not None:
            return self._lock_callback() is True
        if self.platform == "win32":
            call = ctypes.WinDLL("user32", use_last_error=True).LockWorkStation
            call.argtypes = []
            call.restype = ctypes.c_int
            return bool(call())
        if self.platform.startswith("linux"):
            result = self._runner(["/usr/bin/loginctl", "lock-session"], check=False, timeout=2.0,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
            return result.returncode == 0
        return False

    def awake(self, wanted):
        wanted = wanted is True
        if wanted == self._active:
            return True
        if wanted:
            self._active = self._assertion.acquire() is True
            return self._active
        self._assertion.release()
        self._active = False
        return True
