"""Scale the settings content together, including custom-painted controls and hit targets."""

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QAccessible, QPainter, QTransform
from PySide6.QtWidgets import QAccessibleWidget, QFrame, QGraphicsProxyWidget, QGraphicsScene, QGraphicsView

from core import ui_zoom
import theme


class _AccessibleZoomView(QAccessibleWidget):
    @theme.qt_override
    def childCount(self):
        return 1

    @theme.qt_override
    def child(self, index):
        return QAccessible.queryAccessibleInterface(self.widget()._content) if index == 0 else None

    @theme.qt_override
    def indexOfChild(self, child):
        return 0 if child is not None and child.object() is self.widget()._content else -1


class _AccessibleZoomContent(QAccessibleWidget):
    @theme.qt_override
    def parent(self):
        return QAccessible.queryAccessibleInterface(self.widget()._accessible_zoom_view)


def _accessible_zoom(_class_name, widget):
    if isinstance(widget, ZoomView):
        widget._accessible_zoom = _AccessibleZoomView(widget, QAccessible.Role.Pane)
        return widget._accessible_zoom
    if getattr(widget, '_accessible_zoom_view', None) is not None:
        widget._accessible_zoom = _AccessibleZoomContent(widget, QAccessible.Role.Pane)
        return widget._accessible_zoom
    return None


_accessibility_installed = False


class ZoomView(QGraphicsView):
    contentResized = Signal(float)

    def __init__(self, content, parent=None):
        super().__init__(parent)
        self._content = content
        global _accessibility_installed
        if not _accessibility_installed:
            QAccessible.installFactory(_accessible_zoom)
            _accessibility_installed = True
        # Proxy embedding removes the QWidget parent; retain one logical accessibility route.
        content._accessible_zoom_view = self
        # Zoomed content is parentless inside the proxy, so the window's scoped stylesheet no
        # longer reaches it; the theme styles it like any other independent top-level.
        content.setProperty("beamer_theme_window", True)
        self.zoom = 1.0
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        scene = QGraphicsScene(self)
        self.setScene(scene)
        self.proxy = QGraphicsProxyWidget()
        scene.addItem(self.proxy)
        content.setParent(self.viewport())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        content.show()
        self._fit_content()

    def set_zoom(self, zoom):
        focused = self._content.focusWidget()
        if focused is not None and not focused.hasFocus():
            focused = None
        self.zoom = ui_zoom.normalise(zoom)
        # Proxy embedding changes QApplication.focusWidget() to the view, even at 1:1.
        if self.zoom == 1.0:
            if self.proxy.widget() is not None:
                self.proxy.setWidget(None)
                # Returning to viewport() restores inheritance of the main window's stylesheet;
                # drop _beamer_appearance before clearing the stylesheet, otherwise
                # AppearanceEventFilter catches StyleChange while still parentless and reapplies it.
                if hasattr(self._content, "_beamer_appearance"):
                    delattr(self._content, "_beamer_appearance")
                self._content.setProperty("beamer_appearance", None)
                if self._content.styleSheet():
                    self._content.setStyleSheet("")
                self._content.setParent(self.viewport())
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        else:
            if self.proxy.widget() is None:
                self._content.setParent(None)
                self.proxy.setWidget(self._content)
                # setWidget restores layout-derived minima, which prevent narrow reflow.
                self.proxy.setMinimumSize(0, 0)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._content.show()
        self.setTransform(QTransform.fromScale(self.zoom, self.zoom))
        self._fit_content()
        if focused is not None:
            focused.setFocus()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "proxy"):
            self._fit_content()

    def _fit_content(self):
        width, height = ui_zoom.content_size(
            self.viewport().width(), self.viewport().height(), self.zoom)
        if self.proxy.widget() is None:
            self._content.setGeometry(0, 0, round(width), round(height))
        else:
            self.proxy.setGeometry(QRectF(0, 0, width, height))
        self.setSceneRect(QRectF(0, 0, width, height))
        self.contentResized.emit(width)
