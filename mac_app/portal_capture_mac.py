"""Physical-display ScreenCaptureKit portal snapshots, bounded and entirely in memory."""

import os
import threading

from core.portal_peek import Frame, MAX_BYTES
from core.portal_wire import frame_dimensions
from macos_compat import data_bytes, native_dictionary


def _valid_region(region):
    return (type(region) is tuple and len(region) == 4
            and all(type(value) is int for value in region)
            and 0 < region[2] <= 640 and 0 < region[3] <= 384)


class PortalCapture:
    def __init__(self, *, native=None):
        self._native = native
        self._enabled = False
        self._generation = 0

    def _adapter(self):
        if self._native is None:
            self._native = _ScreenCaptureKit()
            self._native.set_enabled(self._enabled)
        return self._native

    def set_enabled(self, enabled):
        self._enabled = enabled is True
        self._generation += 1
        update = getattr(self._native, "set_enabled", None)
        if update is not None:
            update(self._enabled)

    def request_permission(self):
        self.set_enabled(True)
        try:
            return self._adapter().request_permission() is True
        except Exception:
            return False

    def available(self):
        try:
            return self._enabled and self._adapter().available() is True
        except Exception:
            return False

    def safe(self):
        try:
            return self._enabled and self._adapter().safe() is True
        except Exception:
            return False

    def capture(self, region):
        if not _valid_region(region) or not self.available() or not self.safe():
            return None
        generation = self._generation
        try:
            frame = self._adapter().capture(region)
            if (generation == self._generation and self.available() and self.safe()
                    and isinstance(frame, Frame)
                    and frame_dimensions(frame.data, frame.codec) == (frame.width, frame.height)):
                return frame
        except Exception:
            pass
        return None

    def stop(self):
        self.set_enabled(False)
        if self._native is not None:
            self._native.stop()
            self._native = None


Capture = PortalCapture


def decode_frame(frame):
    if (not isinstance(frame, Frame) or type(frame.width) is not int or type(frame.height) is not int
            or frame_dimensions(frame.data, frame.codec) != (frame.width, frame.height)):
        return None
    try:
        return _decode_image(frame)
    except Exception:
        return None


def _decode_image(frame):
    import Foundation
    import Quartz
    data = Foundation.NSData.dataWithBytes_length_(frame.data, len(frame.data))
    options = native_dictionary({Quartz.kCGImageSourceShouldCache: False})
    source = Quartz.CGImageSourceCreateWithData(data, options)
    if source is None or Quartz.CGImageSourceGetCount(source) != 1:
        return None
    properties = Quartz.CGImageSourceCopyPropertiesAtIndex(source, 0, None)
    if properties is None or (properties.get(Quartz.kCGImagePropertyPixelWidth),
                              properties.get(Quartz.kCGImagePropertyPixelHeight)) != (frame.width, frame.height):
        return None
    return Quartz.CGImageSourceCreateImageAtIndex(source, 0, options)


class _ScreenCaptureKit:
    def __init__(self):
        import AppKit
        import Foundation
        import Quartz
        import ScreenCaptureKit
        self.q, self.sc, self.foundation = Quartz, ScreenCaptureKit, Foundation
        self._locked = self._sleeping = self._inactive = False
        self._recover_pending = set()
        self._cancel = threading.Event()
        self._observers = []
        distributed = Foundation.NSDistributedNotificationCenter.defaultCenter()
        workspace = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        for centre, name, event in (
                (distributed, "com.apple.screenIsLocked", "locked"),
                (distributed, "com.apple.screenIsUnlocked", "unlocked"),
                (workspace, AppKit.NSWorkspaceScreensDidSleepNotification, "sleep"),
                (workspace, AppKit.NSWorkspaceScreensDidWakeNotification, "wake"),
                (workspace, AppKit.NSWorkspaceSessionDidResignActiveNotification, "inactive"),
                (workspace, AppKit.NSWorkspaceSessionDidBecomeActiveNotification, "active")):
            token = centre.addObserverForName_object_queue_usingBlock_(
                name, None, None, lambda _note, event=event: self._session_event(event))
            self._observers.append((centre, token))

    def available(self):
        return bool(hasattr(self.sc, "SCScreenshotManager") and self.q.CGPreflightScreenCaptureAccess())

    def set_enabled(self, enabled):
        self._cancel.set()
        if enabled:
            self._cancel = threading.Event()

    def request_permission(self):
        return bool(self.q.CGRequestScreenCaptureAccess())

    def _session_current(self):
        current = self.q.CGSessionCopyCurrentDictionary()
        return bool(current is not None and hasattr(current, "get")
                    and bool(current.get(getattr(self.q, "kCGSessionOnConsoleKey", "kCGSSessionOnConsoleKey")))
                    and bool(current.get(getattr(self.q, "kCGSessionLoginDoneKey", "kCGSessionLoginDoneKey")))
                    and current.get(getattr(self.q, "kCGSessionUserIDKey", "kCGSSessionUserIDKey")) == os.getuid()
                    and not bool(current.get("CGSSessionScreenIsLocked", False)))

    def _session_event(self, event):
        flag = {"locked": "_locked", "unlocked": "_locked", "sleep": "_sleeping",
                "wake": "_sleeping", "inactive": "_inactive", "active": "_inactive"}.get(event)
        if flag is None:
            return
        if event in ("locked", "sleep", "inactive"):
            setattr(self, flag, True)
            self._recover_pending.discard(flag)
        else:
            if flag != "_locked":
                self._recover_pending.add(flag)
            try:
                if self._session_current():
                    setattr(self, flag, False)
                    for recovered in self._recover_pending:
                        setattr(self, recovered, False)
                    self._recover_pending.clear()
            except Exception:
                pass

    def safe(self):
        return bool(not self._locked and not self._sleeping and not self._inactive
                    and not self._cancel.is_set() and self._session_current())

    def stop(self):
        self._cancel.set()
        for centre, observer in self._observers:
            centre.removeObserver_(observer)
        self._observers = []
        self._locked = self._sleeping = self._inactive = True

    def capture(self, region):
        q, sc = self.q, self.sc
        arrived, cancelled, result = threading.Event(), threading.Event(), []
        active = self._cancel
        x, y, width, height = region
        def got_content(content, error):
            try:
                if (active.is_set() or cancelled.is_set() or error is not None or content is None
                        or not self.safe() or not self.available()):
                    arrived.set()
                    return
                matches = []
                for display in content.displays():
                    identifier = display.displayID()
                    # Owned virtual displays and sleeping/stale displays are never substitutes.
                    if (not q.CGDisplayIsActive(identifier) or not q.CGDisplayIsOnline(identifier)
                            or q.CGDisplayIsAsleep(identifier) or not q.CGDisplayVendorNumber(identifier)
                            or (q.CGDisplayVendorNumber(identifier) == 505
                                and q.CGDisplayModelNumber(identifier) == 0xB160)):
                        continue
                    bounds = q.CGDisplayBounds(identifier)
                    sx, sy, sw, sh = bounds.origin.x, bounds.origin.y, bounds.size.width, bounds.size.height
                    if sx <= x and sy <= y and x + width <= sx + sw and y + height <= sy + sh:
                        matches.append((display, sx, sy))
                if len(matches) != 1:
                    arrived.set()
                    return
                display, sx, sy = matches[0]
                content_filter = sc.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
                configuration = sc.SCStreamConfiguration.alloc().init()
                scale = min(160 / width, 96 / height, 1)
                configuration.setWidth_(max(1, int(width * scale)))
                configuration.setHeight_(max(1, int(height * scale)))
                configuration.setSourceRect_(((x - sx, y - sy), (width, height)))
                configuration.setShowsCursor_(False)
                def screenshot(image, error):
                    try:
                        if (not active.is_set() and not cancelled.is_set() and error is None
                                and image is not None and self.safe() and self.available()):
                            frame = self._encode(image)
                            if frame is not None:
                                result.append(frame)
                    except Exception:
                        pass
                    finally:
                        arrived.set()
                if not active.is_set() and not cancelled.is_set():
                    sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
                        content_filter, configuration, screenshot)
            except Exception:
                arrived.set()
        sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, got_content)
        if not arrived.wait(.45):
            cancelled.set()
        return result[0] if arrived.is_set() and result else None

    def _encode(self, image):
        q = self.q
        width, height = q.CGImageGetWidth(image), q.CGImageGetHeight(image)
        if not 0 < width <= 160 or not 0 < height <= 96:
            return None
        data = self.foundation.NSMutableData.data()
        destination = q.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
        if destination is None:
            return None
        q.CGImageDestinationAddImage(destination, image, native_dictionary({q.kCGImageDestinationLossyCompressionQuality: .55}))
        if not q.CGImageDestinationFinalize(destination):
            return None
        encoded = data_bytes(data)
        return Frame(encoded, width, height, "jpeg") if len(encoded) <= MAX_BYTES else None
