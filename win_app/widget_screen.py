"""Resolve native screen association without tying shared screens to a widget."""

from PySide6.QtGui import QGuiApplication


def widget_screen(widget):
    window = widget.window()
    screen = window.screen()
    if screen is not None:
        # PySide's return-parent heuristic attaches this shared wrapper to the window.
        # Give parentless Qt screens the application's lifetime; retain an existing owner.
        screen.setParent(screen.parent() or QGuiApplication.instance())
        return screen
    return QGuiApplication.screenAt(window.geometry().center()) or QGuiApplication.primaryScreen()
