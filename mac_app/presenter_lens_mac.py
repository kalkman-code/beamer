"""Click-through local magnifier using nonprompting ScreenCaptureKit snapshots."""

import os
import threading

import AppKit
import Foundation
import Quartz
import objc
from PyObjCTools import AppHelper

from core.presenter_lens import Lens
from frame_clock import FrameClock
from portal_capture_mac import PortalCapture, _ScreenCaptureKit, decode_frame


class _LensCapture(_ScreenCaptureKit):
    def capture(self, region):
        arrived, cancelled, result = threading.Event(), threading.Event(), []
        active = self._cancel
        x, y, width, height = region
        q, sc = self.q, self.sc
        def got_content(content, error):
            try:
                if (active.is_set() or cancelled.is_set() or error is not None or content is None
                        or not self.safe() or not self.available()):
                    arrived.set()
                    return
                excluded = [app for app in content.applications() if app.processID() == os.getpid()]
                if len(excluded) > 1:
                    arrived.set()
                    return
                excluded_windows = ([window for window in content.windows()
                                     if window.owningApplication() is not None
                                     and window.owningApplication().processID() == os.getpid()]
                                    if not excluded else [])
                matches = []
                for display in content.displays():
                    identifier = display.displayID()
                    if (not q.CGDisplayIsActive(identifier) or not q.CGDisplayIsOnline(identifier)
                            or q.CGDisplayIsAsleep(identifier) or not q.CGDisplayVendorNumber(identifier)
                            or (q.CGDisplayVendorNumber(identifier) == 505
                                and q.CGDisplayModelNumber(identifier) == 0xB160)):
                        continue
                    bounds = q.CGDisplayBounds(identifier)
                    sx, sy = bounds.origin.x, bounds.origin.y
                    if (sx <= x and sy <= y and x + width <= sx + bounds.size.width
                            and y + height <= sy + bounds.size.height):
                        matches.append((display, sx, sy))
                if len(matches) != 1:
                    arrived.set()
                    return
                display, sx, sy = matches[0]
                # Exclude our process even when a fast cursor move crosses the old lens position.
                if excluded:
                    content_filter = sc.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
                        display, excluded, [])
                else:
                    # A menu-bar app with no visible windows may be absent from applications().
                    content_filter = sc.SCContentFilter.alloc().initWithDisplay_excludingWindows_(
                        display, excluded_windows)
                config = sc.SCStreamConfiguration.alloc().init()
                scale = min(160 / width, 96 / height, 1)
                config.setWidth_(max(1, round(width * scale)))
                config.setHeight_(max(1, round(height * scale)))
                config.setSourceRect_(((x - sx, y - sy), (width, height)))
                config.setShowsCursor_(False)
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
                        content_filter, config, screenshot)
            except Exception:
                arrived.set()
        sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, got_content)
        if not arrived.wait(.45):
            cancelled.set()
        return result[0] if arrived.is_set() and result else None


def _view_class():
    try:
        return objc.lookUpClass('_BeamerPresenterLensView')
    except objc.nosuchclass_error:
        pass
    class _BeamerPresenterLensView(AppKit.NSView):
        def drawRect_(self, _rect):
            image = getattr(self, '_image', None)
            if image is None:
                return
            bounds = self.bounds()
            AppKit.NSGraphicsContext.saveGraphicsState()
            circle = AppKit.NSBezierPath.bezierPathWithOvalInRect_(bounds)
            circle.addClip()
            image.drawInRect_fromRect_operation_fraction_(bounds, ((0, 0), (0, 0)),
                AppKit.NSCompositingOperationSourceOver, 1)
            AppKit.NSGraphicsContext.restoreGraphicsState()
            circle.setLineWidth_(5)
            AppKit.NSColor.blackColor().setStroke()
            circle.stroke()
            circle.setLineWidth_(2)
            AppKit.NSColor.whiteColor().setStroke()
            circle.stroke()
    return _BeamerPresenterLensView


class _Overlay:
    def __init__(self):
        self.window = self.view = None

    def locate(self):
        location = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        screens = []
        for screen in AppKit.NSScreen.screens() or ():
            number = screen.deviceDescription().get('NSScreenNumber')
            if number is not None:
                rect = Quartz.CGDisplayBounds(int(number))
                screens.append((rect.origin.x, rect.origin.y, rect.size.width, rect.size.height))
        return (location.x, location.y), screens

    def prepare(self, _plan):
        return True

    def present(self, frame, plan):
        image = decode_frame(frame)
        if image is None:
            return False
        x, y, width, height = plan.lens
        main_height = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size.height
        rect = ((x, main_height - y - height), (width, height))
        if self.window is None:
            self.window = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                rect, AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
                AppKit.NSBackingStoreBuffered, False)
            self.window.setReleasedWhenClosed_(False)
            self.window.setOpaque_(False)
            self.window.setBackgroundColor_(AppKit.NSColor.clearColor())
            self.window.setHasShadow_(False)
            self.window.setIgnoresMouseEvents_(True)
            self.window.setHidesOnDeactivate_(False)
            self.window.setLevel_(AppKit.NSScreenSaverWindowLevel)
            self.window.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                | AppKit.NSWindowCollectionBehaviorIgnoresCycle)
            self.view = _view_class().alloc().initWithFrame_(((0, 0), (width, height)))
            self.window.setContentView_(self.view)
        self.window.setFrame_display_(rect, False)
        self.view.setFrame_(((0, 0), (width, height)))
        self.view._image = AppKit.NSImage.alloc().initWithCGImage_size_(image, (frame.width, frame.height))
        self.view.setNeedsDisplay_(True)
        self.window.orderFrontRegardless()
        return True

    def hide(self):
        if self.window is not None:
            self.view._image = None
            self.window.orderOut_(None)

    def close(self):
        self.hide()
        if self.window is not None:
            self.window.close()
            self.window = self.view = None


class PresenterLens:
    def __init__(self):
        self._lens = Lens(lambda: PortalCapture(native=_LensCapture()), _Overlay(), AppHelper.callAfter)
        self._clock = FrameClock(None, self.tick, max_rate=8)

    @property
    def active(self): return self._lens.active

    @property
    def status(self): return self._lens.status

    def set_enabled(self, enabled, *, zoom=2.0, radius=96):
        accepted = self._lens.set_enabled(enabled, zoom=zoom, radius=radius)
        if self.active:
            self._clock.start()
        else:
            self._clock.stop()
        return accepted

    def tick(self):
        self._lens.tick()
        if not self.active:
            self._clock.stop()

    def close(self):
        self._clock.stop()
        self._lens.close()
