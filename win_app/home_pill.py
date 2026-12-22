"""Optional receiver-side Home control; no keyboard focus or persistent window by default."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

import theme
import widgets
from core.i18n import tr

WIDTH, HEIGHT, MARGIN = 220, 40, 24


def label(enabled, driver):
    return tr("Home — {name}").format(name=driver) if enabled and driver else None


def support_reason(backend=None):
    backend = (backend or QApplication.platformName()).lower()
    if backend in ("windows", "xcb") or backend.startswith("wayland"):
        return ""
    return tr("The Home control is unavailable on this window system.")


def placement_hint(backend=None):
    backend = (backend or QApplication.platformName()).lower()
    return (tr('Your desktop controls the Home window position. Use its window menu to keep it above other apps.')
            if backend.startswith('wayland') else '')


class HomePill(widgets.ElidingButton):
    def __init__(self, send_home):
        super().__init__()
        self._wayland = QApplication.platformName().lower().startswith('wayland')
        flags = Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
        # GNOME has no layer-shell. A decorated xdg_toplevel gives the compositor its normal
        # move/stack controls instead of pretending client coordinates or topmost are supported.
        if not self._wayland:
            flags |= Qt.WindowType.FramelessWindowHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setProperty("beamer_theme_window", True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(theme.font(theme.TYPE["body"], 600))
        self.refresh_fonts()
        self._send_home = send_home
        self._active = False
        self._closed = False
        self.clicked.connect(self._go_home)

    def refresh_fonts(self):
        # theme font hook: the pill is a fixed size, drawn around one line of Standard text.
        self.setFixedSize(theme.widen_with_text(WIDTH), theme.grow_with_text(HEIGHT))

    def _go_home(self):
        if self._active and not self._closed:
            self._send_home()

    def sync(self, enabled, driver, screen=None):
        text = label(enabled, driver)
        self._active = bool(text and not self._closed and not support_reason())
        if not self._active:
            self.hide()
            return
        screen = screen or QApplication.primaryScreen()
        if screen is None:
            self._active = False
            self.hide()
            return
        self.setText(text.replace("&", "&&"))
        self.setWindowTitle(text)
        self.setAccessibleName(text)
        self.setToolTip(placement_hint() or text)
        if not self._wayland:
            area = screen.availableGeometry()
            self.move(area.left() + (area.width() - self.width()) // 2,
                      max(area.top(), area.bottom() - self.height() - MARGIN + 1))
        self.show()

    def refresh_theme(self):
        if not self._active or self._closed:
            return
        self.setStyleSheet(
            f"QPushButton {{ background: {theme.colour('panel')}; color: {theme.colour('ink')}; "
            f"border: 1px solid {theme.colour('edge')}; border-radius: 20px; padding: 0 12px; }}"
            f"QPushButton:hover {{ background: {theme.colour('well')}; }}")

    def shutdown(self):
        self._closed = True
        self._active = False
        self.hide()
