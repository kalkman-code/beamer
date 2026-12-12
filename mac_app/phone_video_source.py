"""Opt-in physical ScreenCaptureKit/VideoToolbox source, without virtual displays."""

import ctypes as c
from pathlib import Path
import sys
import threading

from core.video_contract import PROFILES
from core.video_wire import MAX_FRAME


class PhoneVideoSource:
    def __init__(self, *, library=None, qualified=False):
        self._qualified = qualified is True
        self._library = library
        self._handle = None
        self._callback = None
        self._lock = threading.RLock()
        if self._qualified and self._library is None:
            resources = Path(sys.executable).resolve().parent.parent / 'Resources'
            candidates = (resources / 'phone-video-source.dylib', Path(__file__).parent / 'phone-video-source.dylib')
            library = next((path for path in candidates if path.is_file()), candidates[0])
            self._library = c.CDLL(str(library))
        if self._library is not None:
            self._bind()

    def _bind(self):
        lib = self._library
        self._frame_type = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(c.c_uint8),
                                      c.c_size_t, c.c_uint64, c.c_int)
        lib.BVPhysicalAvailable.argtypes, lib.BVPhysicalAvailable.restype = [], c.c_int
        lib.BVPhysicalSafe.argtypes, lib.BVPhysicalSafe.restype = [c.c_void_p], c.c_int
        lib.BVPhysicalPrepare.argtypes = [c.c_char_p, c.c_uint32, c.c_uint32, c.c_uint32, c.c_uint32]
        lib.BVPhysicalPrepare.restype = c.c_void_p
        lib.BVPhysicalStart.argtypes = [c.c_void_p, self._frame_type, c.c_void_p]
        lib.BVPhysicalStart.restype = c.c_int
        lib.BVPhysicalStop.argtypes, lib.BVPhysicalStop.restype = [c.c_void_p], None

    def available(self):
        with self._lock:
            if not self._qualified or self._library is None:
                return False
            return bool(self._library.BVPhysicalSafe(self._handle) if self._handle
                        else self._library.BVPhysicalAvailable())

    @property
    def supported(self):
        return self._qualified and self._library is not None

    def prepare(self, display, profile):
        self.stop()
        if (not self.available() or type(display) is not str or not 1 <= len(display) <= 128
                or profile not in PROFILES):
            return False
        width, height, fps, bitrate = PROFILES[profile]
        self._handle = self._library.BVPhysicalPrepare(display.encode('utf-8'), width, height, fps, bitrate)
        return self._handle is not None and bool(self._handle)

    def start(self, callback):
        if not self._handle or not self.available():
            raise RuntimeError('physical capture is unavailable')
        handle = self._handle

        def frame(_context, pointer, count, captured_ns, keyframe):
            if (self._handle == handle and pointer and 0 < count <= MAX_FRAME
                    and keyframe in (0, 1) and self.available()):
                callback(c.string_at(pointer, count), captured_ns, bool(keyframe))

        self._callback = self._frame_type(frame)
        if self._library.BVPhysicalStart(handle, self._callback, None) != 1:
            raise RuntimeError('physical capture did not start')

    def stop(self):
        with self._lock:
            handle, self._handle = self._handle, None
        if handle:
            self._library.BVPhysicalStop(handle)
        self._callback = None
