"""Mac headless-display viewer facade with fail-closed decode and input hand-off."""

import ctypes
import ctypes.util
import math
from pathlib import Path
import sys

from core.headless_media import validate_mode


EDGES = frozenset(("left", "right", "top", "bottom"))
MAX_ACCESS_UNIT = 4 * 1024 * 1024


class NativeViewer:
    """ctypes adapter for the bundled Objective-C++ Metal/VideoToolbox viewer."""

    def __init__(self, library=None):
        self._lib = ctypes.CDLL(str(library or _library_path()))
        self._lib.BHViewerCreate.argtypes = [
            ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_char_p, ctypes.c_char_p,
        ]
        self._lib.BHViewerCreate.restype = ctypes.c_void_p
        self._lib.BHViewerPrepare.argtypes = [ctypes.c_void_p]
        self._lib.BHViewerPrepare.restype = ctypes.c_bool
        self._lib.BHViewerSubmitAccessUnit.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_bool,
            ctypes.c_double,
        ]
        self._lib.BHViewerSubmitAccessUnit.restype = ctypes.c_bool
        self._lib.BHViewerOpen.argtypes = [ctypes.c_void_p]
        self._lib.BHViewerOpen.restype = ctypes.c_bool
        self._lib.BHViewerTransitionComplete.argtypes = [ctypes.c_void_p]
        self._lib.BHViewerTransitionComplete.restype = ctypes.c_bool
        self._lib.BHViewerClose.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        self._lib.BHViewerClose.restype = None
        self._lib.BHViewerDestroy.argtypes = [ctypes.c_void_p]
        self._lib.BHViewerDestroy.restype = None
        self._handle = None
        self._closing = False

    def prepare(self, mode, output_id, departure_edge, output=None):
        self.close(True)
        if (not isinstance(output, dict) or type(output.get("display_id")) is not int
                or output["display_id"] < 1 or type(output.get("width")) is not int
                or type(output.get("height")) is not int or type(output.get("generation")) is not int
                or output["width"] < 1 or output["height"] < 1 or output["generation"] < 1):
            return False
        rect = mode["visible"]
        self._handle = self._lib.BHViewerCreate(
            str(output["display_id"]).encode("ascii"), mode["width"], mode["height"], mode["scale"],
            output["width"], output["height"],
            rect["x"], rect["y"], rect["width"], rect["height"],
            mode["cadence"], mode["codec"].encode("ascii"), departure_edge.encode("ascii"),
        )
        if not self._handle:
            return False
        if self._lib.BHViewerPrepare(self._handle):
            return True
        self.close(True)
        return False

    def submit_access_unit(self, payload, keyframe, timestamp):
        if not self._handle:
            return False
        buffer = ctypes.create_string_buffer(payload)
        return bool(self._lib.BHViewerSubmitAccessUnit(
            self._handle, ctypes.cast(buffer, ctypes.c_void_p), len(payload), keyframe, timestamp))

    def open(self):
        return bool(self._handle and self._lib.BHViewerOpen(self._handle))

    def transition_complete(self):
        if not self._handle:
            return True
        complete = bool(self._lib.BHViewerTransitionComplete(self._handle))
        if complete and self._closing:
            handle = self._handle
            self._handle = None
            self._closing = False
            self._lib.BHViewerDestroy(handle)
        return complete

    def close(self, immediate=False):
        if self._handle:
            handle = self._handle
            self._lib.BHViewerClose(handle, immediate)
            if immediate:
                self._handle = None
                self._closing = False
                self._lib.BHViewerDestroy(handle)
            else:
                self._closing = True


class HeadlessViewer:
    """One-output overlay; local input is released before any closing animation."""

    def __init__(self, native=None, *, release_input):
        if not callable(release_input):
            raise TypeError("release_input must be callable")
        self._native = native if native is not None else NativeViewer()
        self._release_input = release_input
        self._prepared = False
        self._first_frame_ready = False
        self._opened = False
        self._closed = False
        self._native_finalised = False
        self._max_access_unit = MAX_ACCESS_UNIT
        self._binding_token = None

    @property
    def first_frame_ready(self):
        return self._first_frame_ready

    @property
    def transition_complete(self):
        state = getattr(self._native, "transition_complete", None)
        if callable(state):
            complete = state() is True
        else:
            complete = state is True or state is None
        if self._closed and complete:
            self._native_finalised = True
        return complete

    def prepare(self, mode, output_id, departure_edge, decoded_stream=None, *, output=None):
        if self._prepared and not self._closed:
            return False
        if departure_edge not in EDGES or not isinstance(output_id, (str, int)):
            return False
        try:
            exact = validate_mode(mode)
        except (TypeError, ValueError):
            return False
        if not output_id or len(str(output_id).encode("utf-8")) > 128:
            return False
        prepare = getattr(self._native, "prepare", None)
        if not callable(prepare):
            return False
        if isinstance(self._native, NativeViewer):
            if (not isinstance(output, dict) or type(output.get("display_id")) is not int
                    or type(output.get("width")) is not int or output.get("width", 0) < 1
                    or type(output.get("height")) is not int or output.get("height", 0) < 1
                    or type(output.get("generation")) is not int or output["generation"] < 1):
                return False
            ready = prepare(exact, output_id, departure_edge, output=output)
        else:
            ready = prepare(exact, output_id, departure_edge)
        if ready is not True:
            return False
        self._prepared = True
        self._closed = False
        self._native_finalised = False
        self._first_frame_ready = False
        self._opened = False
        self._max_access_unit = min(MAX_ACCESS_UNIT, exact["max_access_unit"])
        self._binding_token = decoded_stream
        return True

    def submit_access_unit(self, payload, *, keyframe, timestamp, binding_token=None):
        if not self._prepared or self._closed:
            return False
        if (not isinstance(payload, (bytes, bytearray, memoryview)) or type(keyframe) is not bool
                or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp)):
            return False
        if (self._binding_token is not None and binding_token != self._binding_token):
            return False
        try:
            size = payload.nbytes if isinstance(payload, memoryview) else len(payload)
            if not 0 < size <= self._max_access_unit:
                return False
            payload = bytes(payload)
            if not 0 < len(payload) <= self._max_access_unit:
                return False
            submitted = self._native.submit_access_unit(payload, keyframe, float(timestamp))
        except Exception:
            return False
        if isinstance(submitted, dict):
            complete = submitted.get("gpu_complete") is True
            decoded_idr = submitted.get("decoded_idr") is True
        else:
            complete = submitted is True
            decoded_idr = keyframe is True and complete
        if keyframe is True and complete and decoded_idr:
            self._first_frame_ready = True
        return complete

    def open(self):
        if not self._prepared or self._closed or not self._first_frame_ready or self._opened:
            return False
        try:
            opened = self._native.open()
        except Exception:
            return False
        if opened is not True:
            return False
        self._opened = True
        return True

    def close(self, reason="closed"):
        del reason
        self._finish(immediate=False)

    def emergency_release(self):
        self._finish(immediate=True)

    def _finish(self, *, immediate):
        if self._closed:
            if immediate and not self._native_finalised:
                self._native.close(True)
                self._native_finalised = True
            return
        if not self._prepared:
            return
        self._closed = True
        self._first_frame_ready = False
        self._opened = False
        self._prepared = False
        try:
            self._release_input()
        finally:
            self._native.close(immediate)
            self._native_finalised = immediate is True

    def __del__(self):
        try:
            self.emergency_release()
        except Exception:
            pass


def _library_path():
    executable_resources = Path(sys.executable).resolve().parent.parent / "Resources" / "headless-viewer.dylib"
    candidates = [executable_resources, Path(__file__).resolve().parent / "headless-viewer.dylib"]
    candidates.extend(Path(root) / "headless-viewer.dylib" for root in sys.path if root)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = ctypes.util.find_library("headless-viewer")
    if found:
        return found
    raise OSError("Beamer's native headless viewer library is unavailable")
