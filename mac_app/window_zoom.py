"""AppKit keeps system points; only the settings content's coordinate space is zoomed."""

import AppKit
import objc

from core import ui_zoom


class _Lens(AppKit.NSView):
    """Scales what is inside it. Changing a view's bounds scale marks every view below it for a new
    constraint pass, hidden or not, so a lens holds only what has to follow that zoom."""

    def setFrameSize_(self, size):
        objc.super(_Lens, self).setFrameSize_(size)
        self.fit()

    @objc.python_method
    def set_zoom(self, zoom):
        self.zoom = ui_zoom.normalise(zoom)
        self.fit()

    @objc.python_method
    def fit(self):
        size = self.frame().size
        self.setBoundsSize_(ui_zoom.content_size(size.width, size.height, getattr(self, "zoom", 1.0)))
        canvas = getattr(self, "canvas", None)
        if canvas is not None:
            canvas.setFrame_(((0, 0), self.bounds().size))


class ZoomContentView(AppKit.NSView):
    """The window's content view, itself unscaled. Auto Layout resolves anchors against a view's
    frame, not its scaled bounds, so everything zoomed lives in `canvas`, one plain child of the lens
    sized to the logical bounds. Pages kept loaded but not shown are parked beside the lens, where a
    zoom step does not reach them."""

    @objc.python_method
    def _live_lens(self):
        lens = getattr(self, "lens", None)
        if lens is None:
            lens = self.lens = _Lens.alloc().initWithFrame_(self.bounds())
            self.addSubview_(lens)
        return lens

    @objc.python_method
    def canvas_view(self):
        lens = self._live_lens()
        if getattr(lens, "canvas", None) is None:
            lens.canvas = AppKit.NSView.alloc().initWithFrame_(lens.bounds())
            lens.addSubview_(lens.canvas)
        return lens.canvas

    @objc.python_method
    def parking_lens(self):
        """A hidden lens beside the live one, for one parked page."""
        garage = getattr(self, "garage", None)
        if garage is None:
            garage = self.garage = AppKit.NSView.alloc().initWithFrame_(((0, 0), (1, 1)))
            garage.setHidden_(True)
            self.addSubview_positioned_relativeTo_(garage, AppKit.NSWindowBelow, None)
        lens = _Lens.alloc().initWithFrame_(((0, 0), (100, 100)))
        lens.set_zoom(self.zoom_level())
        garage.addSubview_(lens)
        return lens

    @objc.python_method
    def zoom_level(self):
        return getattr(self, "zoom", 1.0)

    @objc.python_method
    def logical_size(self):
        """The room the interface is laid out in, in its own points."""
        return self._live_lens().bounds().size

    @objc.python_method
    def set_zoom(self, zoom):
        self.zoom = ui_zoom.normalise(zoom)
        self._live_lens().set_zoom(self.zoom)
        self.setNeedsLayout_(True)
        self.setNeedsDisplay_(True)

    def setFrameSize_(self, size):
        objc.super(ZoomContentView, self).setFrameSize_(size)
        self._live_lens().setFrameSize_(self.bounds().size)
        self.setNeedsLayout_(True)
        self.setNeedsDisplay_(True)
