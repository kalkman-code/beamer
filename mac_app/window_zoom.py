"""AppKit keeps system points; only the settings content's coordinate space is zoomed."""

import AppKit
import objc

from core import ui_zoom


class ZoomContentView(AppKit.NSView):
    """The window's content view. Auto Layout resolves anchors against a view's frame, not its
    scaled bounds, so everything lives in `canvas`, one plain child sized to the logical bounds."""

    @objc.python_method
    def canvas_view(self):
        canvas = getattr(self, "canvas", None)
        if canvas is None:
            canvas = self.canvas = AppKit.NSView.alloc().initWithFrame_(self.bounds())
            self.addSubview_(canvas)
        return canvas

    @objc.python_method
    def set_zoom(self, zoom):
        self.zoom = ui_zoom.normalise(zoom)
        self._fit_content()

    def setFrameSize_(self, size):
        objc.super(ZoomContentView, self).setFrameSize_(size)
        self._fit_content()

    @objc.python_method
    def _fit_content(self):
        size = self.frame().size
        self.setBoundsSize_(ui_zoom.content_size(
            size.width, size.height, getattr(self, "zoom", 1.0)))
        canvas = getattr(self, "canvas", None)
        if canvas is not None:
            canvas.setFrame_(((0, 0), self.bounds().size))
        self.setNeedsLayout_(True)
        self.setNeedsDisplay_(True)
