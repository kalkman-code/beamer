"""Opt-in native H.264 capture: WGC/MF on Windows and ScreenCast/VA on Wayland.

Only compressed access units cross ctypes. No JPEG, DXGI or software fallback
is selected when the explicit backend or negotiated H.264 subset is unavailable.
"""

import ctypes as c
import hashlib
import os
from pathlib import Path
import sys
import threading

from core.video_contract import PROFILES
from core.video_wire import MAX_FRAME


def windows_display(display):
    import desktop_win as desktop
    matches = []

    def collect(monitor, _dc, _rect, _data):
        info, device = desktop.MONITORINFOEX(), desktop.DISPLAY_DEVICE()
        info.cbSize, device.cb = c.sizeof(info), c.sizeof(device)
        if (desktop.user32.GetMonitorInfoW(monitor, c.byref(info))
                and desktop.user32.EnumDisplayDevicesW(info.szDevice, 0, c.byref(device), 1)
                and device.DeviceID):
            key = 'win:' + hashlib.sha256(device.DeviceID.encode('utf-8')).hexdigest()
            if display is None or key == display:
                rect = info.rcMonitor
                matches.append((key, (int(monitor), rect.right-rect.left, rect.bottom-rect.top)))
        return 1

    desktop.user32.EnumDisplayMonitors(None, None, desktop.MONITORENUMPROC(collect), 0)
    if display is None:
        return dict((key, value) for key, value in matches if sum(other == key for other, _ in matches) == 1)
    return matches[0][1] if len(matches) == 1 else None


def envelope(width, height, profile):
    maximum_width, maximum_height, fps, bitrate = PROFILES[profile]
    if width < height:
        maximum_width, maximum_height = maximum_height, maximum_width
    scale = min(1., maximum_width/width, maximum_height/height)
    return int(width*scale) & ~1, int(height*scale) & ~1, fps, bitrate


def pipeline_for(source, width, height, profile, *, windows):
    width, height, fps, bitrate = envelope(width, height, profile)
    if width < 64 or height < 64:
        raise ValueError('capture envelope is too small')
    encoder = (f'mfh264enc bitrate={bitrate//1000} bframes=0 cabac=false low-latency=true gop-size={fps}'
               if windows else f'vah264enc bitrate={bitrate//1000} b-frames=0 cabac=false dct8x8=false key-int-max={fps}')
    description = (f'{source} ! queue max-size-buffers=1 max-size-bytes=0 max-size-time=0 leaky=downstream '
        '! videoconvert ! videoscale ! videorate '
        f'! video/x-raw,format=NV12,width={width},height={height},framerate={fps}/1,colorimetry=bt709 '
        f'! {encoder} ! h264parse config-interval=-1 '
        '! video/x-h264,stream-format=byte-stream,alignment=au,profile=constrained-baseline,level=(string)4 '
        '! appsink name=phone_video max-buffers=1 drop=true sync=false')
    return description, width, height


class _NoTokens:
    def read(self):
        return ''

    def write(self, _value):
        pass


class PhoneVideoSource:
    def __init__(self, *, safe, displays=None, qualified=False, library=None,
                 windows=None, portal=None):
        self._qualified, self._safe = qualified is True, safe
        self._windows = sys.platform == 'win32' if windows is None else windows
        self._displays = displays or (windows_display if self._windows else lambda _key: None)
        self._library = library
        self._portal = portal
        self._handle = self._selected = self._callback = None
        self._stop, self._thread, self._fd = threading.Event(), None, None
        self._failed = False
        if self._qualified and library is None:
            from headless_viewer import _prepare_gstreamer_runtime
            self._dll_directories = _prepare_gstreamer_runtime(
                Path(getattr(sys, '_MEIPASS', Path(__file__).parent)))
            name = 'phone-video-gst.dll' if self._windows else 'phone-video-gst.so'
            self._library = c.CDLL(str(Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / name))
        if self._library is not None:
            self._bind()

    def _bind(self):
        lib = self._library
        lib.BVEncodedAvailable.argtypes, lib.BVEncodedAvailable.restype = [c.c_int], c.c_int
        self._factories_ready = lib.BVEncodedAvailable(int(self._windows)) == 1
        lib.BVEncodedPrepare.argtypes = [c.c_char_p, c.c_uint32, c.c_uint32]
        lib.BVEncodedPrepare.restype = c.c_void_p
        lib.BVEncodedStart.argtypes, lib.BVEncodedStart.restype = [c.c_void_p], c.c_int
        lib.BVEncodedPoll.argtypes = [c.c_void_p, c.POINTER(c.POINTER(c.c_uint8)), c.POINTER(c.c_size_t),
                                      c.POINTER(c.c_uint64), c.POINTER(c.c_int)]
        lib.BVEncodedPoll.restype = c.c_int
        lib.BVEncodedStop.argtypes, lib.BVEncodedStop.restype = [c.c_void_p], None

    def available(self):
        try:
            return bool(self._qualified and self._library is not None and not self._failed
                and self._factories_ready
                and self._safe() is True
                and (self._selected is None or self._displays(self._selected[0]) == self._selected[1])
                and (self._windows or self._handle is None or self._portal.available()))
        except Exception:
            return False

    @property
    def supported(self):
        return bool(self._qualified and self._library is not None and self._factories_ready)

    def prepare(self, display, profile):
        self.stop()
        self._failed = False
        if not self.available() or type(display) is not str or profile not in PROFILES:
            return False
        selected = self._displays(display)
        if not isinstance(selected, tuple) or len(selected) != (3 if self._windows else 4):
            return False
        width, height = selected[-2:]
        if (any(type(value) is not int for value in selected)
                or not 0 < width <= 16384 or not 0 < height <= 16384):
            return False
        if self._windows and not 0 < selected[0] < 2**64:
            return False
        self._selected = (display, selected)
        if self._windows:
            native = selected[0]
            source = f'd3d11screencapturesrc capture-api=wgc monitor-handle={native} show-cursor=false show-border=true'
        else:
            from portal_screencast import ScreenCastCapture, matching_stream
            if self._portal is None:
                self._portal = ScreenCastCapture(tokens=_NoTokens(), consumer=object(), safety=self._safe)
            # A dedicated, nonpersistent ScreenCast chooser is invoked only after
            # the service has consumed local physical approval.
            if not self._portal.request_permission():
                return False
            # Wayland supplies an opaque local output identity through the owner;
            # the portal grant still has to contain exactly that selected region.
            region = selected
            if (not isinstance(region, tuple) or len(region) != 4
                    or region[2:] != (width, height)):
                self.stop()
                return False
            stream = matching_stream(self._portal._streams, region)
            if (stream is None or tuple(stream[1].get('position', ())) != region[:2]
                    or tuple(stream[1].get('size', ())) != region[2:]):
                self.stop()
                return False
            self._fd = os.dup(self._portal._fd)
            node, properties = stream
            source = f'pipewiresrc fd={self._fd} path={node} do-timestamp=true'
            serial = properties.get('pipewire-serial')
            if type(serial) is int and 0 < serial < 2**64:
                source += f' target-object="{serial}"'
        try:
            description, width, height = pipeline_for(source, width, height, profile, windows=self._windows)
            self._handle = self._library.BVEncodedPrepare(description.encode('ascii'), width, height)
            if not self._handle:
                self.stop()
                return False
            self._stop = threading.Event()
            return self.available()
        except Exception:
            self.stop()
            return False

    def start(self, callback):
        if not self._handle or not self.available() or self._library.BVEncodedStart(self._handle) != 1:
            raise RuntimeError('native video capture did not start')
        self._callback = callback
        self._thread = threading.Thread(target=self._poll, name='Beamer-phone-video', daemon=True)
        self._thread.start()

    def _poll(self):
        while not self._stop.is_set():
            if not self.available():
                self._failed = True
                return
            pointer, count, captured, keyframe = c.POINTER(c.c_uint8)(), c.c_size_t(), c.c_uint64(), c.c_int()
            result = self._library.BVEncodedPoll(self._handle, c.byref(pointer), c.byref(count),
                                                c.byref(captured), c.byref(keyframe))
            if result < 0:
                self._failed = True
                return
            if result == 1:
                if (not pointer or not 0 < count.value <= MAX_FRAME or keyframe.value not in (0, 1)):
                    self._failed = True
                    return
                if not self._stop.is_set() and self.available():
                    self._callback(c.string_at(pointer, count.value), captured.value, bool(keyframe.value))

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        handle, self._handle = self._handle, None
        if handle:
            self._library.BVEncodedStop(handle)
        if self._portal is not None:
            self._portal.stop()
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        self._selected = self._callback = None
