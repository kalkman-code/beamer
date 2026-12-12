"""Draw the crossing: a full-screen overlay on every display where a click picks a display's edge and a
second click ends the line that followed the pointer round it (core.drawn). All AppKit work stays on
the main thread."""

import math

import AppKit
import objc

import desktop_mac
import ledger
import theme
from core import alpha as core_alpha, drawn
from core.i18n import tr

# The line runs this far inside the display's edge, so it is never cut by it, and turns corners on
# this radius; the guide before the first click is the same path.
INSET = 8.0
RADIUS = 28.0
LINE_WIDTH = 6.0
KEY_ESCAPE = 53
DIM = 0.42
DIM_OTHER = 0.68


def window_frame(rect, primary_height):
    """The AppKit frame (origin bottom-left of the primary display) of a display's rect, which is
    top-left origin with y down, as Quartz gives it."""
    return (rect.x, primary_height - rect.y - rect.height), (rect.width, rect.height)


def global_point(frame_origin, local, primary_height):
    """A point local to a window (AppKit, y up) as one global top-left point."""
    return frame_origin[0] + local[0], primary_height - (frame_origin[1] + local[1])


def local_point(rect, x, y):
    return x - rect.x, y - rect.y


def display_at(displays, x, y):
    """The key of the display holding the global point, else the nearest one: the far edge of a
    display is a point just outside its rect."""
    best, best_gap = None, None
    for key, rect in displays.items():
        dx = max(rect.x - x, 0, x - (rect.x + rect.width))
        dy = max(rect.y - y, 0, y - (rect.y + rect.height))
        inside = rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height
        gap = -1.0 if inside else math.hypot(dx, dy)
        if best_gap is None or gap < best_gap:
            best, best_gap = key, gap
    return best


class DrawWindow(AppKit.NSWindow):
    def canBecomeKeyWindow(self):
        return True

    def canBecomeMainWindow(self):
        return True


class _Card(AppKit.NSView):
    """The hint and its Cancel, in the middle of a display so it never covers the edge being drawn."""

    def isFlipped(self):
        return True

    def mouseDown_(self, _event):
        pass

    def drawRect_(self, _rect):
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            self.bounds(), theme.RADIUS["keycap"] + 4, theme.RADIUS["keycap"] + 4)
        theme.colour("panel").setFill()
        path.fill()
        theme.colour("edge").setStroke()
        path.setLineWidth_(1)
        path.stroke()


class DrawView(AppKit.NSView):
    def isFlipped(self):
        return True

    def acceptsFirstResponder(self):
        return True

    def acceptsFirstMouse_(self, _event):
        return True

    @objc.python_method
    def setup(self, overlay, key, rect):
        self.overlay, self.key, self.rect = overlay, key, rect
        self.card = _Card.alloc().init()
        self.label = AppKit.NSTextField.labelWithString_("")
        self.label.setFont_(theme.font(theme.TYPE["body"]))
        self.label.setTextColor_(theme.colour("ink"))
        self.cancel = ledger.quiet_button(tr("Cancel"), overlay.cancel)
        self.card.addSubview_(self.label)
        self.card.addSubview_(self.cancel)
        self.addSubview_(self.card)
        area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), AppKit.NSTrackingMouseMoved | AppKit.NSTrackingActiveAlways
            | AppKit.NSTrackingInVisibleRect, self, None)
        self.addTrackingArea_(area)
        return self

    @objc.python_method
    def layout_card(self):
        overlay = self.overlay
        chosen = overlay.chosen
        self.card.setHidden_(chosen is not None and chosen != self.key)
        self.label.setStringValue_(overlay.hint_text())
        self.label.sizeToFit()
        self.cancel.sizeToFit()
        pad = 18.0
        text, button = self.label.frame().size, self.cancel.frame().size
        height = max(text.height, button.height) + 2 * 12
        width = min(pad + text.width + 14 + button.width + 10, max(1.0, self.rect.width - 40))
        self.card.setFrame_((((self.rect.width - width) / 2, (self.rect.height - height) / 2), (width, height)))
        self.label.setFrame_(((pad, (height - text.height) / 2), (max(1.0, width - pad - 14 - button.width - 10), text.height)))
        self.cancel.setFrame_(((width - button.width - 10, (height - button.height) / 2), (button.width, button.height)))
        self.card.setNeedsDisplay_(True)

    def setFrameSize_(self, size):
        objc.super(DrawView, self).setFrameSize_(size)
        if hasattr(self, "overlay"):
            self.layout_card()

    def resetCursorRects(self):
        self.addCursorRect_cursor_(self.bounds(), AppKit.NSCursor.crosshairCursor())

    def mouseDown_(self, event):
        self.take_keys()
        self.overlay.pointer_down(self.window(), event.locationInWindow())

    def mouseMoved_(self, event):
        self.take_keys()
        self.overlay.pointer_moved(self.window(), event.locationInWindow())

    def take_keys(self):
        """Escape goes to the display the pointer is on, whichever one the overlay opened on."""
        window = self.window()
        if window is not None and not window.isKeyWindow():
            window.makeKeyWindow()
            window.makeFirstResponder_(self)

    def mouseDragged_(self, event):
        self.overlay.pointer_moved(self.window(), event.locationInWindow())

    def keyDown_(self, event):
        if event.keyCode() == KEY_ESCAPE:
            self.overlay.cancel()

    def cancelOperation_(self, _sender):
        self.overlay.cancel()

    def drawRect_(self, _rect):
        overlay = self.overlay
        width, height = self.rect.width, self.rect.height
        chosen = overlay.chosen
        other = chosen is not None and chosen != self.key
        theme.colour("ground").colorWithAlphaComponent_(DIM_OTHER if other else DIM).setFill()
        AppKit.NSRectFill(self.bounds())
        if other:
            return
        if chosen is None:
            guide = self._path(drawn.line_points(width, height, 0.0, drawn.perimeter(width, height),
                                                 INSET, RADIUS, 6.0))
            theme.colour("ink_3").setStroke()
            guide.setLineWidth_(1.5)
            guide.setLineDash_count_phase_([5.0, 5.0], 2, 0)
            guide.stroke()
            where = overlay.local_pointer(self.key)
            if where is not None:
                self._dot(*drawn.rounded_point(width, height, drawn.project(width, height, *where), INSET, RADIUS))
            return
        stroke = overlay.strokes[chosen]
        points = drawn.line_points(width, height, stroke.start, stroke.travel, INSET, RADIUS, 3.0)
        line = self._path(points)
        theme.colour("signal").setStroke()
        line.setLineWidth_(LINE_WIDTH)
        line.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
        line.setLineJoinStyle_(AppKit.NSRoundLineJoinStyle)
        line.stroke()
        self._dot(*points[0])
        self._dot(*points[-1])

    @objc.python_method
    def _path(self, points):
        path = AppKit.NSBezierPath.bezierPath()
        path.moveToPoint_(points[0])
        for point in points[1:]:
            path.lineToPoint_(point)
        return path

    @objc.python_method
    def _dot(self, x, y):
        theme.colour("signal").setFill()
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(((x - 7, y - 7), (14, 14))).fill()


class DrawOverlay:
    def __init__(self, logger):
        self.logger = logger
        self.windows = {}
        self.displays = {}
        self.strokes = {}
        self.chosen = None
        self.pointer = None
        self.primary_height = 0.0
        self._on_done = None
        self._retired = []

    @property
    def active(self):
        return self._on_done is not None

    def show(self, name, on_done):
        """Put the overlay on every display. `on_done` is called once: with {"display", "path"} when
        a line is drawn, with None when it is cancelled, hidden or could not be shown."""
        self.hide()
        self._retired.clear()
        self._on_done = on_done
        self.name = name
        self.chosen = None
        try:
            self.displays = desktop_mac.display_map()
            self.primary_height = AppKit.NSScreen.screens()[0].frame().size.height
            self.strokes = {key: drawn.Stroke(rect.width, rect.height) for key, rect in self.displays.items()}
            mouse = AppKit.NSEvent.mouseLocation()
            self.pointer = (mouse.x, self.primary_height - mouse.y)
            AppKit.NSApp.activateIgnoringOtherApps_(True)
            under = display_at(self.displays, *self.pointer)
            for key, rect in self.displays.items():
                window = self._window(key, rect)
                self.windows[key] = window
                window.orderFrontRegardless()
            self.windows[under].makeKeyAndOrderFront_(None)
            self.windows[under].makeFirstResponder_(self.windows[under].contentView())
            self._redraw()
        except Exception:
            self.logger.exception("could not open the drawing overlay")
            self._finish(None)

    def hide(self):
        self._finish(None)

    def cancel(self):
        self._finish(None)

    def _window(self, key, rect):
        window = DrawWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            window_frame(rect, self.primary_height), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        window.setLevel_(AppKit.NSPopUpMenuWindowLevel)
        window.setOpaque_(False)
        window.setHasShadow_(False)
        window.setBackgroundColor_(AppKit.NSColor.clearColor())
        window.setHidesOnDeactivate_(False)
        window.setAcceptsMouseMovedEvents_(True)
        window.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
            | AppKit.NSWindowCollectionBehaviorStationary)
        view = DrawView.alloc().initWithFrame_(((0, 0), (rect.width, rect.height))).setup(self, key, rect)
        window.setContentView_(view)
        view.layout_card()
        return window

    def hint_text(self):
        if self.chosen is None:
            return core_alpha.titled(tr("Click the edge where the way to {name} starts · Esc cancels").format(name=self.name))
        return core_alpha.titled(tr("Follow the edge, round a corner if you like, and click to finish · Esc cancels"))

    def local_pointer(self, key):
        """The pointer in display `key`'s own coordinates, None while it is on another display."""
        if self.pointer is None or display_at(self.displays, *self.pointer) != key:
            return None
        return local_point(self.displays[key], *self.pointer)

    def _global(self, window, point):
        origin = window.frame().origin
        return global_point((origin.x, origin.y), (point.x, point.y), self.primary_height)

    def pointer_moved(self, window, point):
        if not self.active:
            return
        self.pointer = self._global(window, point)
        if self.chosen is not None:
            self.strokes[self.chosen].move(*local_point(self.displays[self.chosen], *self.pointer))
        self._redraw()

    def pointer_down(self, window, point):
        if not self.active:
            return
        self.pointer = self._global(window, point)
        if self.chosen is None:
            self.chosen = display_at(self.displays, *self.pointer)
            self.strokes[self.chosen].begin(*local_point(self.displays[self.chosen], *self.pointer))
            self._redraw()
            return
        path = self.strokes[self.chosen].finish(*local_point(self.displays[self.chosen], *self.pointer))
        if path is None:
            self._redraw()
            return
        self._finish({"display": self.chosen, "path": path})

    def _redraw(self):
        for window in self.windows.values():
            view = window.contentView()
            view.layout_card()
            view.setNeedsDisplay_(True)

    def _finish(self, result):
        on_done, self._on_done = self._on_done, None
        windows, self.windows = list(self.windows.values()), {}
        try:
            for window in windows:
                window.orderOut_(None)
                window.close()
        finally:
            # Kept until the next show: this can run inside one of the views' own event handlers.
            self._retired.extend(windows)
            if on_done is not None:
                try:
                    on_done(result)
                except Exception:
                    self.logger.exception("could not save the drawn crossing")
