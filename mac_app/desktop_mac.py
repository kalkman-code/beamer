"""Quartz pointer and display geometry, the Mac twin of win_app/desktop_win.py.

`receiver.py` is handed this module and calls the same three functions on
either machine. Coordinates are Quartz global points -- top-left origin, the
space CGDisplayBounds, CGEventGetLocation and CGWarpMouseCursorPosition all
share -- so values from one feed the others unconverted, exactly as the
Win32 twin's do.

Quartz is imported at module level and guarded the same way clipboard_mac
guards AppKit, so this module stays importable, and its behaviour fakeable,
on a machine without it.
"""

import ctypes
import functools
import logging
import threading
import time
import uuid
from typing import List, Tuple

from core.return_edge import Rect

try:
    import Quartz
except ImportError:  # pragma: no cover - exercised only off macOS
    Quartz = None

MAX_DISPLAYS = 16
_display_watch = None
_pointer_hiders = {}
_pointer_hide_lock = threading.Lock()


class _DisplayWatch:
    """Cache only while Quartz guarantees an invalidation on display reconfiguration."""

    def __init__(self, quartz, changed):
        self.quartz = quartz
        self.changed = changed
        self.lock = threading.RLock()
        self.ids = self.rectangles = None
        self.active = False
        self.callback = self._changed
        error = quartz.CGDisplayRegisterReconfigurationCallback(self.callback, None)
        if error:
            raise RuntimeError(f"display callback registration failed: {error}")
        self.active = True

    def invalidate(self):
        with self.lock:
            self.ids = self.rectangles = None

    def _changed(self, _display, flags, _context):
        if not self.active or flags & self.quartz.kCGDisplayBeginConfigurationFlag:
            return
        try:
            self.invalidate()
            self.changed()
        except Exception:
            # Exceptions must never escape a Core Graphics callback.
            logging.getLogger(__name__).exception("display change notification failed")

    def display_ids(self):
        with self.lock:
            if self.ids is None:
                self.ids = tuple(_read_display_ids(self.quartz))
            return list(self.ids)

    def monitors(self):
        with self.lock:
            if self.rectangles is None:
                rectangles = []
                for display in self.display_ids():
                    bounds = self.quartz.CGDisplayBounds(display)
                    rectangles.append(Rect(round(bounds.origin.x), round(bounds.origin.y),
                                           round(bounds.size.width), round(bounds.size.height)))
                self.rectangles = tuple(rectangles)
            return list(self.rectangles)

    def stop(self):
        if self.active:
            self.active = False
            self.quartz.CGDisplayRemoveReconfigurationCallback(self.callback, None)
            self.invalidate()


def watch_displays(changed):
    global _display_watch
    if _display_watch is not None:
        _display_watch.stop()
    _display_watch = _DisplayWatch(_require(), changed)
    return _display_watch


def _require():
    if Quartz is None:
        raise RuntimeError("Quartz display geometry is only available on macOS")
    return Quartz


def display_ids(quartz=None) -> list:
    quartz = quartz or _require()
    watch = _display_watch
    if watch is not None and watch.active and watch.quartz is quartz:
        return watch.display_ids()
    return _read_display_ids(quartz)


def display_index_for_id(raw_display_id, quartz=None):
    """Resolve a native CGDisplayID only against the current active enumeration."""
    if (type(raw_display_id) is not str or not 1 <= len(raw_display_id) <= 10
            or not raw_display_id.isascii()
            or not raw_display_id.isdigit() or str(int(raw_display_id)) != raw_display_id):
        return None
    quartz = quartz or _require()
    try:
        display_id = int(raw_display_id)
        if not quartz.CGDisplayIsActive(display_id):
            return None
        index = display_ids(quartz).index(display_id)
    except (AttributeError, RuntimeError, ValueError, TypeError):
        return None
    return str(index)


def _read_display_ids(quartz) -> list:
    """The displays that make up the desktop: the active list, unless it is empty. It is empty
    while the displays sleep, and a sleeping display is still where it was, so the online list
    stands in -- with the Mac's display asleep, the PC's pointer arriving and this Mac's own push
    both failed on the empty list, and each turned its crossing off."""
    error, ids, count = quartz.CGGetActiveDisplayList(MAX_DISPLAYS, None, None)
    if error == 0 and count:
        return list(ids)[:count]
    error, ids, count = quartz.CGGetOnlineDisplayList(MAX_DISPLAYS, None, None)
    if error != 0 or not count:
        raise RuntimeError(f"no display to measure: CGGetOnlineDisplayList returned {error}")
    return list(ids)[:count]


def monitors() -> List[Rect]:
    quartz = _require()
    watch = _display_watch
    if watch is not None and watch.active and watch.quartz is quartz:
        return watch.monitors()
    found: List[Rect] = []
    for display_id in display_ids(quartz):
        bounds = quartz.CGDisplayBounds(display_id)
        found.append(
            Rect(
                int(round(bounds.origin.x)),
                int(round(bounds.origin.y)),
                int(round(bounds.size.width)),
                int(round(bounds.size.height)),
            )
        )
    return found


@functools.lru_cache(maxsize=1)
def _secure_input_reader():
    reader = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon").IsSecureEventInputEnabled
    reader.argtypes = []
    reader.restype = ctypes.c_bool
    return reader


def secure_input_enabled() -> bool:
    try:
        return bool(_secure_input_reader()())
    except (AttributeError, OSError):
        return False


def _session(quartz) -> dict:
    try:
        return quartz.CGSessionCopyCurrentDictionary() or {}
    except Exception:
        return {}


def secure_input_app(quartz):
    pid = _session(quartz).get("kCGSSessionSecureInputPID")
    if not pid:
        return None
    try:
        import AppKit
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        return str(app.localizedName() or "") or None if app is not None else None
    except Exception:
        return None


def session_away(quartz) -> bool:
    session = _session(quartz)
    return bool(session.get("CGSSessionScreenIsLocked", False)
                or not session.get("kCGSSessionOnConsoleKey", True))


def display_map() -> dict:
    return {str(index): rect for index, rect in enumerate(monitors())}


def measured_display_map() -> dict:
    from core.physical_displays import measured_map

    quartz = _require()
    displays = display_ids(quartz)
    rectangles, sizes, pixels, stable_ids = {}, {}, {}, {}
    for index, display in enumerate(displays):
        key = str(index)
        bounds = quartz.CGDisplayBounds(display)
        rectangles[key] = Rect(round(bounds.origin.x), round(bounds.origin.y),
                               round(bounds.size.width), round(bounds.size.height))
        try:
            sid = stable_display_key(display)
            if sid:
                stable_ids[key] = "mac:" + sid
        except (AttributeError, OSError, TypeError, ValueError):
            pass
        try:
            mode = quartz.CGDisplayCopyDisplayMode(display)
            if mode is not None:
                width = quartz.CGDisplayModeGetPixelWidth(mode)
                height = quartz.CGDisplayModeGetPixelHeight(mode)
                if (bounds.size.width > bounds.size.height) != (width > height):
                    width, height = height, width
                pixels[key] = (width, height)
        except (AttributeError, TypeError, ValueError):
            pass
        try:
            size = quartz.CGDisplayScreenSize(display)
            width, height = size.width, size.height
            if round(quartz.CGDisplayRotation(display)) % 180:
                width, height = height, width
            sizes[key] = (width, height)
        except (AttributeError, TypeError, ValueError):
            continue
    return measured_map(rectangles, sizes, pixels, stable_ids)


def stable_display_map() -> dict:
    """Local action identity is a display UUID, never the protocol's enumeration index.

    Mirrored outputs share one logical target. A missing UUID leaves that display unavailable
    rather than binding a saved action to another monitor after a reconnect.
    """
    quartz = _require()
    found, rectangles = {}, set()
    for display_id in display_ids(quartz):
        bounds = quartz.CGDisplayBounds(display_id)
        rect = Rect(round(bounds.origin.x), round(bounds.origin.y),
                    round(bounds.size.width), round(bounds.size.height))
        if rect in rectangles:
            continue
        key = stable_display_key(display_id)
        if key is None:
            continue
        found[key] = rect
        rectangles.add(rect)
    return found


class _UUIDBytes(ctypes.Structure):
    _fields_ = [(f"byte{index}", ctypes.c_uint8) for index in range(16)]


@functools.lru_cache(maxsize=1)
def _display_uuid_functions():
    # ColorSyncDevice.h owns this public symbol; it is not part of the Quartz PyObjC package.
    coloursync = ctypes.CDLL("/System/Library/Frameworks/ColorSync.framework/ColorSync")
    foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    create = coloursync.CGDisplayCreateUUIDFromDisplayID
    create.argtypes, create.restype = [ctypes.c_uint32], ctypes.c_void_p
    read = foundation.CFUUIDGetUUIDBytes
    read.argtypes, read.restype = [ctypes.c_void_p], _UUIDBytes
    release = foundation.CFRelease
    release.argtypes, release.restype = [ctypes.c_void_p], None
    return create, read, release


def stable_display_key(display_id):
    quartz = _require()
    mirror = quartz.CGDisplayMirrorsDisplay(display_id)
    create, read, release = _display_uuid_functions()
    identity = create(mirror or display_id)
    if not identity:
        return None
    try:
        return str(uuid.UUID(bytes=bytes(read(identity))))
    finally:
        release(identity)


# A posted pointer event lands asynchronously: read straight after CGEventPost, the window
# server still reports the old point, and the move appears within about 4 ms.
# Until it lands, the posted point is the true answer, or the next move or click
# starts from the stale point (one move lost) and a warp is overwritten when the move lands.
PENDING_SECONDS = 0.1
_pending = None  # (points the server may still report, posted point, deadline)


def _server_cursor() -> Tuple[int, int]:
    quartz = _require()
    location = quartz.CGEventGetLocation(quartz.CGEventCreate(None))
    return int(round(location.x)), int(round(location.y))


def note_posted(point) -> None:
    """input_injector_mac posted a pointer event to `point`; answer it until the server shows it."""
    global _pending
    now = time.monotonic()
    pending = _pending
    stale = set(pending[0]) | {pending[1]} if pending is not None and now < pending[2] else set()
    stale.add(_server_cursor())
    point = tuple(point)
    stale.discard(point)
    _pending = (frozenset(stale), point, now + PENDING_SECONDS) if stale else None


def _posted_ahead(actual):
    global _pending
    pending = _pending
    if pending is not None:
        stale, point, deadline = pending
        if actual in stale and time.monotonic() < deadline:
            return point
        # Landed, overtaken by this Mac's own pointer, or never applied.
        _pending = None
    return None


def cursor_position() -> Tuple[int, int]:
    actual = _server_cursor()
    return _posted_ahead(actual) or actual


def set_cursor_position(x: int, y: int) -> None:
    if _posted_ahead(_server_cursor()) is not None:
        # A warp now would be undone when the pending move lands; post behind it instead.
        import input_injector_mac
        input_injector_mac.place_pointer(int(x), int(y))
        return
    quartz = _require()
    status = quartz.CGWarpMouseCursorPosition(quartz.CGPointMake(float(x), float(y)))
    if status:
        raise RuntimeError(f"CGWarpMouseCursorPosition failed with error {status}")
    # A warp normally suppresses hardware mouse input for a quarter of a
    # second so the pointer does not fight the warp. Beamer warps on every
    # held move at the return edge, so leaving that in place would make the
    # Mac's own trackpad feel dead while the PC is driving it.
    quartz.CGAssociateMouseAndMouseCursorPosition(True)


def capture_pointer():
    """Read the system cursor, including another application's shape and its Retina scale."""
    import AppKit
    from core.cursor_dissolve import Snapshot

    quartz = _require()
    cursor = AppKit.NSCursor.currentSystemCursor()
    if cursor is None:
        return None
    image = cursor.image()
    native = image.CGImageForProposedRect_context_hints_(None, None, None)
    native = native[0] if isinstance(native, tuple) else native
    if native is None:
        return None
    width, height = quartz.CGImageGetWidth(native), quartz.CGImageGetHeight(native)
    if not 0 < width <= 1024 or not 0 < height <= 1024 or image.size().width <= 0:
        return None
    rgba = bytearray(width * height * 4)
    space = quartz.CGColorSpaceCreateWithName(quartz.kCGColorSpaceSRGB)
    context = quartz.CGBitmapContextCreate(rgba, width, height, 8, width * 4, space,
                                         quartz.kCGImageAlphaPremultipliedLast | quartz.kCGBitmapByteOrder32Big)
    if context is None:
        return None
    quartz.CGContextDrawImage(context, ((0, 0), (width, height)), native)
    for offset in range(0, len(rgba), 4):
        alpha = rgba[offset + 3]
        if 0 < alpha < 255:
            for channel in range(3):
                rgba[offset + channel] = min(255, (rgba[offset + channel] * 255 + alpha // 2) // alpha)
    scale = width / image.size().width
    hotspot = cursor.hotSpot()
    return Snapshot(width, height, bytes(rgba), (hotspot.x * scale, hotspot.y * scale), scale)


def hide_pointer(reason):
    """A separate counted hide leaves redirect and idle-pointer ownership untouched."""
    from pointer_hide import PointerHider

    with _pointer_hide_lock:
        hider = _pointer_hiders.get(reason)
        if hider is None:
            hider = _pointer_hiders[reason] = PointerHider(_require())
        if not hider.hide():
            raise RuntimeError("the system refused the animation's cursor hide")


def show_pointer(reason):
    # Core Graphics can release the counted hide on the watchdog thread, even if AppKit is stuck.
    with _pointer_hide_lock:
        hider = _pointer_hiders.get(reason)
        if hider is not None and not hider.show():
            raise RuntimeError("the system refused to restore the animation's cursor")
