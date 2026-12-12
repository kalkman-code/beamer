"""Windows/Linux headless-display viewer facade with native hardware decode."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from pathlib import Path
import sys

from core.headless_media import validate_mode

EDGES = frozenset(("left", "right", "top", "bottom"))
MAX_ACCESS_UNIT = 4 * 1024 * 1024


class NativeViewer:
    """ctypes boundary for the platform's D3D11 or VA-API/GL viewer library."""

    def __init__(self, library=None):
        self._dll_directory_handles = _prepare_gstreamer_runtime(
            Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)))
        self._lib = ctypes.CDLL(str(library or _library_path()))
        self._lib.BHVCreate.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32,
                                        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                        ctypes.c_char_p, ctypes.c_char_p]
        self._lib.BHVCreate.restype = ctypes.c_void_p
        self._lib.BHVPrepare.argtypes = [ctypes.c_void_p]
        self._lib.BHVPrepare.restype = ctypes.c_bool
        self._lib.BHVSubmit.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                        ctypes.c_bool, ctypes.c_uint64, ctypes.c_uint64]
        self._lib.BHVSubmit.restype = ctypes.c_uint32
        self._lib.BHVPoll.argtypes = [ctypes.c_void_p]
        self._lib.BHVPoll.restype = ctypes.c_uint32
        self._lib.BHVOpen.argtypes = [ctypes.c_void_p]
        self._lib.BHVOpen.restype = ctypes.c_bool
        self._lib.BHVClose.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        self._lib.BHVClose.restype = None
        self._lib.BHVTransitionComplete.argtypes = [ctypes.c_void_p]
        self._lib.BHVTransitionComplete.restype = ctypes.c_bool
        self._lib.BHVDestroy.argtypes = [ctypes.c_void_p]
        self._lib.BHVDestroy.restype = None
        self._handle = None
        self._next_serial = 0

    @property
    def transition_complete(self):
        return bool(self._handle and self._lib.BHVTransitionComplete(self._handle))

    def prepare(self, mode, output_id, departure_edge, output=None):
        self.close(True)
        if (not isinstance(output, dict) or not isinstance(output.get("native_name"), str)
                or not output["native_name"] or type(output.get("width")) is not int
                or type(output.get("height")) is not int or output.get("width") != mode["width"]
                or output.get("height") != mode["height"]):
            return False
        visible = mode["visible"]
        self._handle = self._lib.BHVCreate(
            output["native_name"].encode("utf-8"), mode["width"], mode["height"], mode["scale"],
            visible["x"], visible["y"], visible["width"], visible["height"],
            mode["cadence"], mode["codec"].encode("ascii"), departure_edge.encode("ascii"))
        if self._handle and self._lib.BHVPrepare(self._handle):
            return True
        self.close(True)
        return False

    def submit_access_unit(self, payload, keyframe, timestamp):
        if not self._handle:
            return {"decoded_idr": False, "gpu_complete": False}
        self._next_serial += 1
        buffer = ctypes.create_string_buffer(payload)
        flags = self._lib.BHVSubmit(self._handle, ctypes.cast(buffer, ctypes.c_void_p), len(payload),
                                    keyframe, int(timestamp), self._next_serial)
        return flags == 1

    def poll(self):
        return self._lib.BHVPoll(self._handle) if self._handle else 0

    def open(self):
        return bool(self._handle and self._lib.BHVOpen(self._handle))

    def close(self, immediate=False):
        if not self._handle:
            return
        self._lib.BHVClose(self._handle, immediate)
        if immediate:
            self.finish_close()

    def finish_close(self):
        if self._handle:
            handle, self._handle = self._handle, None
            self._lib.BHVDestroy(handle)


class HeadlessViewer:
    """A single remote surface. Input release precedes every native teardown."""

    def __init__(self, native=None, *, release_input):
        if not callable(release_input):
            raise TypeError("release_input must be callable")
        self._native = native if native is not None else NativeViewer()
        self._release_input = release_input
        self._prepared = False
        self._first_frame_ready = False
        self._opened = False
        self._closed = False
        self._closing = False
        self._released = False
        self._max_access_unit = MAX_ACCESS_UNIT
        self._binding_token = None
        self._last_timestamp = -1
        self._keyframe_submitted = False

    @property
    def first_frame_ready(self):
        poll = getattr(self._native, "poll", None)
        if self._prepared and callable(poll):
            try:
                flags = poll()
            except Exception:
                return False
            if isinstance(flags, int) and flags & 2 and flags & 4:
                self._first_frame_ready = True
        return self._first_frame_ready

    @property
    def transition_complete(self):
        if self._closed:
            return True
        try:
            complete = self._native.transition_complete is True
        except Exception:
            return False
        if complete and self._closing:
            finish = getattr(self._native, "finish_close", None)
            if callable(finish):
                finish()
            self._closed = True
            self._closing = False
            self._prepared = False
            self._opened = False
            self._first_frame_ready = False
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
            ready = prepare(exact, output_id, departure_edge, output=output)
        else:
            ready = prepare(exact, output_id, departure_edge)
        if ready is not True:
            cleanup = getattr(self._native, "close", None)
            if callable(cleanup):
                try:
                    cleanup(True)
                except Exception:
                    pass
            return False
        self._prepared = True
        self._closed = False
        self._closing = False
        self._released = False
        self._first_frame_ready = False
        self._opened = False
        self._last_timestamp = -1
        self._max_access_unit = min(MAX_ACCESS_UNIT, exact["max_access_unit"])
        self._binding_token = decoded_stream
        self._keyframe_submitted = False
        return True

    def submit_access_unit(self, payload, *, keyframe, timestamp, binding_token=None):
        if not self._prepared or self._closed:
            return False
        if (not isinstance(payload, (bytes, bytearray, memoryview)) or type(keyframe) is not bool
                or type(timestamp) is not int or timestamp < 0 or timestamp <= self._last_timestamp):
            return False
        if self._binding_token is not None and binding_token != self._binding_token:
            return False
        if not keyframe and not self._keyframe_submitted:
            return False
        try:
            size = payload.nbytes if isinstance(payload, memoryview) else len(payload)
            if not 0 < size <= self._max_access_unit:
                return False
            payload = bytes(payload)
            if not 0 < len(payload) <= self._max_access_unit:
                return False
        except (TypeError, ValueError):
            return False
        self._last_timestamp = timestamp
        try:
            result = self._native.submit_access_unit(payload, keyframe, timestamp)
        except Exception:
            self.emergency_release()
            return False
        if isinstance(result, dict):
            decoded_idr = result.get("decoded_idr") is True
            complete = result.get("gpu_complete") is True
        else:
            decoded_idr = False
            complete = result is True
        if isinstance(result, dict) and keyframe is True and decoded_idr and complete:
            self._first_frame_ready = True
        if keyframe is True and (result is True or isinstance(result, dict)):
            self._keyframe_submitted = True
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
        self._released = False
        return True

    def close(self, reason="closed"):
        del reason
        self._finish(immediate=False)

    def emergency_release(self):
        self._finish(immediate=True)

    def stop(self):
        self._finish(immediate=True)

    def _finish(self, *, immediate):
        if self._closed or not self._prepared:
            return
        if self._closing:
            if immediate:
                try:
                    self._native.close(True)
                finally:
                    self._closed = True
                    self._closing = False
                    self._prepared = False
                    self._opened = False
            return
        self._first_frame_ready = False
        try:
            if not self._released:
                self._release_input()
        finally:
            self._released = True
            self._native.close(immediate)
        if immediate:
            self._closed = True
            self._prepared = False
            self._opened = False
        else:
            self._closing = True

    def __del__(self):
        try:
            self.emergency_release()
        except Exception:
            pass


def _library_path():
    library_name = "headless-viewer.dll" if sys.platform == "win32" else "libheadless-viewer.so"
    resource_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    candidates = [resource_dir / library_name,
                  Path(__file__).resolve().parent / library_name]
    candidates.extend(Path(root) / library_name for root in sys.path if root)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = ctypes.util.find_library("headless-viewer")
    if found:
        return found
    raise OSError("Beamer's native headless viewer library is unavailable")


def _prepare_gstreamer_runtime(resource_dir):
    if sys.platform != "win32":
        return []
    runtime_bin = Path(resource_dir) / "gst-bin"
    plugins = Path(resource_dir) / "gst-plugins"
    scanner = runtime_bin / "gst-plugin-scanner.exe"
    if not runtime_bin.is_dir() or not plugins.is_dir() or not scanner.is_file():
        raise OSError("Beamer's bundled GStreamer runtime is unavailable")
    os.environ["GST_PLUGIN_PATH"] = str(plugins)
    os.environ["GST_PLUGIN_SCANNER"] = str(scanner)
    os.environ["GST_PLUGIN_SYSTEM_PATH"] = str(plugins)
    dll_search = [str(runtime_bin), str(plugins)]
    if os.environ.get("PATH"):
        dll_search.append(os.environ["PATH"])
    os.environ["PATH"] = os.pathsep.join(dll_search)
    return [os.add_dll_directory(str(path)) for path in (runtime_bin, plugins, Path(resource_dir))]
