"""Native macOS click-through cursor overlay for phone pointer styles."""

from __future__ import annotations

import math

import AppKit
import Foundation
import objc

from core import pointer_style
from frame_clock import FrameClock


def _overlay_view_class():
    try:
        return objc.lookUpClass("_BeamerPointerStyleView")
    except objc.nosuchclass_error:
        pass

    class _BeamerPointerStyleView(AppKit.NSView):
        def initWithFrame_(self, frame):
            self = objc.super(_BeamerPointerStyleView, self).initWithFrame_(frame)
            if self is None:
                return None
            self._state = None
            self._cursor = (0.0, 0.0)
            return self

        def isFlipped(self):
            return False

        def drawRect_(self, _rect):
            state = self._state
            if not pointer_style.shown(state):
                return
            frame = self.bounds()
            width = float(frame.size.width)
            height = float(frame.size.height)
            cx = float(self._cursor[0])
            cy = float(self._cursor[1])
            r, g, b = state.get("rgb", (0.95, 0.25, 0.22))
            radius = float(state.get("radius", 16.0))
            style = state.get("style", "dot")

            if style == "spotlight":
                spot = float(state.get("spotlight_radius", 84.0))
                path = AppKit.NSBezierPath.bezierPathWithRect_(((0.0, 0.0), (width, height)))
                hole = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                    ((cx - spot, cy - spot), (spot * 2.0, spot * 2.0))
                )
                path.appendBezierPath_(hole)
                path.setWindingRule_(AppKit.NSEvenOddWindingRule)
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.03, 0.04, 0.06, 0.56).setFill()
                path.fill()
                ring = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                    ((cx - spot, cy - spot), (spot * 2.0, spot * 2.0))
                )
                ring.setLineWidth_(2.2)
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 0.92).setStroke()
                ring.stroke()
                return

            if style == "dot":
                glow_r = radius * 1.45
                glow = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                    ((cx - glow_r, cy - glow_r), (glow_r * 2.0, glow_r * 2.0))
                )
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 0.28).setFill()
                glow.fill()
                disc = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                    ((cx - radius, cy - radius), (radius * 2.0, radius * 2.0))
                )
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 0.92).setFill()
                disc.fill()
                return

            if style == "ring":
                outer = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                    ((cx - radius, cy - radius), (radius * 2.0, radius * 2.0))
                )
                outer.setLineWidth_(max(2.5, radius * 0.22))
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 0.94).setStroke()
                outer.stroke()
                return

            if style == "crosshair":
                arm = radius * 1.35
                gap = max(4.0, radius * 0.35)
                lines = AppKit.NSBezierPath.bezierPath()
                lines.setLineWidth_(2.2)
                lines.moveToPoint_((cx - arm, cy))
                lines.lineToPoint_((cx - gap, cy))
                lines.moveToPoint_((cx + gap, cy))
                lines.lineToPoint_((cx + arm, cy))
                lines.moveToPoint_((cx, cy - arm))
                lines.lineToPoint_((cx, cy - gap))
                lines.moveToPoint_((cx, cy + gap))
                lines.lineToPoint_((cx, cy + arm))
                AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 0.95).setStroke()
                lines.stroke()
                ring = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                    ((cx - radius * 0.65, cy - radius * 0.65), (radius * 1.3, radius * 1.3))
                )
                ring.setLineWidth_(1.6)
                ring.stroke()

    return _BeamerPointerStyleView


class PointerStyleOverlay:
    """Draws the phone pointer-style overlay across the active screen on macOS."""

    def __init__(self) -> None:
        self._state: dict[str, object] | None = None
        self._window = None
        self._view = None
        self._clock = FrameClock(None, self._tick)

    @staticmethod
    def supported() -> bool:
        return True

    def update(self, state: dict[str, object] | None) -> bool:
        self._state = dict(state) if isinstance(state, dict) else None
        if pointer_style.shown(self._state):
            self._ensure_window()
            self._sync_cursor()
            self._clock.start()
        else:
            self._clock.stop()
            self._hide_window()
        return True

    def close(self) -> None:
        self._clock.stop()
        self._state = None
        if self._window is not None:
            self._window.orderOut_(None)
            self._window.close()
            self._window = None
            self._view = None

    def _ensure_window(self) -> None:
        if self._window is not None:
            return
        screen = AppKit.NSScreen.mainScreen()
        screens = AppKit.NSScreen.screens() or ()
        if screen is None and screens:
            screen = screens[0]
        frame = screen.frame() if screen is not None else Foundation.NSMakeRect(0.0, 0.0, 1440.0, 900.0)
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame,
            AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        window.setReleasedWhenClosed_(False)
        window.setOpaque_(False)
        window.setBackgroundColor_(AppKit.NSColor.clearColor())
        window.setHasShadow_(False)
        window.setIgnoresMouseEvents_(True)
        window.setLevel_(AppKit.NSScreenSaverWindowLevel)
        window.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
        )
        view = _overlay_view_class().alloc().initWithFrame_(
            Foundation.NSMakeRect(0.0, 0.0, frame.size.width, frame.size.height)
        )
        window.setContentView_(view)
        self._window = window
        self._view = view

    def _hide_window(self) -> None:
        if self._window is not None:
            self._window.orderOut_(None)

    def _tick(self) -> None:
        if not pointer_style.shown(self._state):
            self._clock.stop()
            self._hide_window()
            return
        self._sync_cursor()

    def _sync_cursor(self) -> None:
        if self._window is None or self._view is None or self._state is None:
            return
        loc = AppKit.NSEvent.mouseLocation()
        x = float(loc.x)
        y = float(loc.y)
        if not (math.isfinite(x) and math.isfinite(y)):
            return
        target = None
        for screen in AppKit.NSScreen.screens() or ():
            frame = screen.frame()
            if (
                frame.origin.x <= x <= frame.origin.x + frame.size.width
                and frame.origin.y <= y <= frame.origin.y + frame.size.height
            ):
                target = frame
                break
        if target is None:
            screens = AppKit.NSScreen.screens() or ()
            if not screens:
                return
            target = screens[0].frame()
        self._window.setFrame_display_(target, False)
        self._view.setFrame_(Foundation.NSMakeRect(0.0, 0.0, target.size.width, target.size.height))
        self._view._state = self._state
        self._view._cursor = (x - float(target.origin.x), y - float(target.origin.y))
        self._view.setNeedsDisplay_(True)
        self._window.orderFrontRegardless()
