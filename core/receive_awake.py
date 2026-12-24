"""Experimental local display-idle assertion scoped to receiving ownership.

Qt callers must update and close on the same thread (the GUI thread).
"""

import ctypes
import logging
import sys
import threading

from core import feature_flags
from core.i18n import tr

LOGGER = logging.getLogger("Beamer")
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
                self.address, _INHIBIT_METHOD, "ss", ("Beamer", tr("Receiving control"))), timeout=1.0)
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
            # The session service also drops inhibitors when their unique bus owner exits.
            connection.close()


class NativeAssertion:
    def __init__(self, platform=None):
        self.platform = platform or sys.platform
        self._token = None
        self._release = None
        self._thread = None

    def acquire(self):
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
            name = cf.CFStringCreateWithCString(None, b"Beamer receiving control", 0x08000100)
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
            self._thread = threading.get_ident()
            self._token, self._release = True, call
        elif self.platform.startswith("linux"):
            inhibitor = LinuxAssertion()
            inhibitor.acquire()
            self._thread = threading.get_ident()
            self._token, self._release = inhibitor, inhibitor.release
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
            except Exception:
                LOGGER.warning("Display inhibitor release failed; its bus connection was closed", exc_info=True)
            finally:
                self._token = None
        elif self._release(self._token) != 0:
            raise OSError("Could not release display idle assertion")
        self._token = None


class ReceiveAwake:
    def __init__(self, native=None):
        self.native = native or NativeAssertion()
        self.active = False
        self._lock = threading.RLock()
        self._closed = False

    def update(self, receiving):
        with self._lock:
            wanted = (not self._closed and getattr(feature_flags, "KEEP_AWAKE_ENABLED", False)
                      and bool(receiving))
            if wanted == self.active:
                return
            try:
                if wanted:
                    self.active = self.native.acquire() is True
                else:
                    self.native.release()
                    self.active = False
            except Exception:
                LOGGER.warning("Could not update receiving display assertion", exc_info=True)

    def close(self):
        with self._lock:
            self._closed = True
            self.update(False)
