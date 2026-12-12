"""Non-activating Pocket ink overlay for one Mac display."""

import time

import AppKit
import objc
from PyObjCTools import AppHelper
import Quartz

from core.screen_ink import SCALE, stroke_width

DURATION = 8.0
FADE_SECONDS = 0.5
HALO_POINTS = 1.5
HALO_ALPHA = 0.45


def screen_for_display(display, screens=None):
    screens = list(AppKit.NSScreen.screens() if screens is None else screens)
    try:
        target = int(display)
    except (TypeError, ValueError):
        target = None
    if target is not None:
        screen = next((screen for screen in screens
                       if int(screen.deviceDescription().get("NSScreenNumber", -1)) == target), None)
        if screen is not None:
            return screen
    if not screens:
        return None
    main = AppKit.NSScreen.mainScreen()
    return main if main in screens else screens[0]


def pixel_size(screen):
    display = int(screen.deviceDescription()["NSScreenNumber"])
    return int(Quartz.CGDisplayPixelsWide(display)), int(Quartz.CGDisplayPixelsHigh(display))


def _system_reduce_motion():
    try:
        return bool(AppKit.NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
    except Exception:
        return False


class BeamerScreenInkPanel(AppKit.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class BeamerScreenInkView(AppKit.NSView):
    def isFlipped(self):
        return True

    @objc.python_method
    def configure(self, strokes, native_size):
        self.strokes = strokes
        self.native_size = native_size
        return self

    def drawRect_(self, _dirty):
        width, height = self.bounds().size.width, self.bounds().size.height
        native_width, native_height = self.native_size
        point_scale = min(width / native_width, height / native_height)
        line = stroke_width(native_width, native_height) * point_scale
        ink = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 214 / 255, 10 / 255, 1.0)
        # Yellow alone vanishes on a white page; a soft dark edge keeps it legible on any desktop.
        halo = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.0, 0.0, 0.0, HALO_ALPHA)
        for colour, width_extra in ((halo, HALO_POINTS * 2), (ink, 0.0)):
            colour.setStroke()
            colour.setFill()
            pen = line + width_extra
            for stroke in self.strokes:
                points = tuple((x * width / SCALE, y * height / SCALE) for x, y in stroke)
                if len(points) == 1:
                    x, y = points[0]
                    AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                        ((x - pen / 2, y - pen / 2), (pen, pen))).fill()
                    continue
                path = AppKit.NSBezierPath.bezierPath()
                path.moveToPoint_(points[0])
                for point in points[1:]:
                    path.lineToPoint_(point)
                path.setLineWidth_(pen)
                path.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
                path.setLineJoinStyle_(AppKit.NSRoundLineJoinStyle)
                path.stroke()


class ScreenInkOverlay:
    def __init__(self, *, schedule=None, clock=time.monotonic, present=None, reduce_motion=None):
        self.panel = None
        self._schedule = schedule or AppHelper.callLater
        self._clock = clock
        self._present = present or (lambda panel: panel.orderFrontRegardless())
        self._reduce_motion = reduce_motion or _system_reduce_motion
        self._started = 0.0
        self._generation = 0

    def show(self, drawing):
        self.hide()
        screen = screen_for_display(drawing["display"])
        if screen is None:
            return False
        rect = screen.frame()
        native_size = pixel_size(screen)
        style = (AppKit.NSWindowStyleMaskBorderless
                 | AppKit.NSWindowStyleMaskNonactivatingPanel)
        panel = BeamerScreenInkPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style, AppKit.NSBackingStoreBuffered, False)
        panel.setReleasedWhenClosed_(False)
        panel.setLevel_(AppKit.NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setHasShadow_(False)
        panel.setIgnoresMouseEvents_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                     | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                                     | AppKit.NSWindowCollectionBehaviorIgnoresCycle)
        panel.setContentView_(BeamerScreenInkView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, rect.size.width,
                                                                                rect.size.height))
                              .configure(drawing["strokes"], native_size))
        self.panel = panel
        self._generation += 1
        generation = self._generation
        self._started = self._clock()
        self._still = self._reduce_motion()
        self._present(panel)
        self._schedule(FADE_SECONDS / 12, lambda: self._tick(generation))
        return True

    def _tick(self, generation):
        panel = self.panel
        # A replaced overlay's chain ends here rather than driving the new panel.
        if panel is None or generation != self._generation:
            return
        elapsed = self._clock() - self._started
        if elapsed >= DURATION:
            self.hide()
            return
        # Reduce Motion: the ink stays solid and goes at the end, with no fade.
        if not self._still:
            panel.setAlphaValue_(max(0.0, min(1.0, (DURATION - elapsed) / FADE_SECONDS)))
        self._schedule(FADE_SECONDS / 12, lambda: self._tick(generation))

    def hide(self):
        panel, self.panel = self.panel, None
        if panel is not None:
            panel.orderOut_(None)
            panel.close()
