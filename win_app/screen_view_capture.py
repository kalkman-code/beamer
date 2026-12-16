"""Local consent and a visible Stop control for bounded desktop snapshots."""
import os
import threading

from PySide6.QtCore import QBuffer, QIODevice, QThread, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QLabel, QPushButton, QVBoxLayout

from core import picture_in_picture as pip
from core.i18n import tr
from setup_once_ui import wait_for_decision
from core.portal_peek import Frame
from portal_capture_qt import _Invoker, desktop_safe
from portal_physical import physical_displays


class ScreenViewCapture:
    def __init__(self, parent=None):
        self._parent = parent
        self._approved = False
        self._display = None
        self._binding = None
        self._generation = 0
        self._indicator = None
        self._consent_dialog = None
        self._indicator_name = ""
        self._invoker = _Invoker()
        self._wayland = None
        if os.environ.get('XDG_SESSION_TYPE') == 'wayland' or os.environ.get('WAYLAND_DISPLAY'):
            from screen_view_wayland import ScreenPortalCapture
            self._wayland = ScreenPortalCapture(safety=self._session_safe)

    def available(self):
        return (QGuiApplication.instance() is not None
                and (self._wayland is None or self._wayland.available()))

    def _session_safe(self):
        return desktop_safe()

    def safe(self):
        return self._approved and self._display is not None and self._session_safe()

    def _display_name(self, name):
        return tr("another computer") if getattr(self._parent, "_hide_addresses", lambda: False)() else name

    def refresh_privacy(self):
        if self._indicator is not None:
            self._indicator.setWindowTitle(tr('Sharing screen with {computer}').format(
                computer=self._display_name(self._indicator_name)))

    def _identity(self, screen):
        rect, ratio = screen.geometry(), screen.devicePixelRatio() or 1
        geometry = (rect.x(), rect.y(), round(rect.width() * ratio), round(rect.height() * ratio))
        matches = [identity for name, identity, box in physical_displays()
                   if name == screen.name() and box == geometry]
        return matches[0] if len(matches) == 1 else None

    def _choose_display(self, name, *, remembered=None, persist=False):
        name = self._display_name(name)
        choices = [(screen, self._identity(screen)) for screen in QGuiApplication.screens()]
        matches = [(screen, identity) for screen, identity in choices if identity and identity == remembered]
        if len(matches) == 1:
            return (*matches[0], False)
        screens = [(screen, identity) for screen, identity in choices if identity]
        if not screens:
            return None
        dialog = QDialog(self._parent)
        dialog.setWindowTitle(tr('Share a screen with {computer}?').format(computer=name))
        layout = QVBoxLayout(dialog)
        label = QLabel(tr('Everything visible on the selected screen is shared until you press Stop.'))
        label.setWordWrap(True)
        layout.addWidget(label)
        chooser = QComboBox()
        chooser.setAccessibleName(tr('Screen to share'))
        for index, (screen, _) in enumerate(screens):
            chooser.addItem(tr('Screen {number}: {name}').format(number=index + 1, name=screen.name()))
        layout.addWidget(chooser)
        always = QCheckBox(tr("Always allow {computer}").format(computer=name), dialog)
        if persist:
            layout.addWidget(always)
        else:
            always.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Share screen'))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        try:
            self._consent_dialog = dialog
            if wait_for_decision(dialog) == QDialog.DialogCode.Accepted:
                return (*screens[chooser.currentIndex()], always.isChecked())
            return None
        finally:
            if self._consent_dialog is dialog:
                self._consent_dialog = None
            dialog.deleteLater()

    def main_display_binding(self):
        if self._wayland is not None:
            return "wayland-portal"
        display = QGuiApplication.primaryScreen()
        return self._identity(display) if display is not None else None

    def request(self, name, callback, *, remembered=None, persist=False):
        self.stop()
        generation = self._generation
        if self._wayland is not None:
            if not self.available() or not self._session_safe():
                callback(None)
                return
            consent = True if remembered == "wayland-portal" else self._approve_wayland(name, persist=persist)
            if not consent:
                callback(False)
                return
            if generation != self._generation or not self._session_safe():
                callback(False)
                return
            selection = self._wayland.prepare_selection()
            self._show_indicator(name)
            def choose():
                try:
                    rows = self._wayland.screens(selection)
                except Exception:
                    rows = []
                def finished():
                    if generation != self._generation:
                        callback(False)
                        return
                    if not rows or not self._session_safe():
                        self.stop()
                        callback(False)
                        return
                    self._display, self._approved = rows[0][0], True
                    if consent == "always":
                        callback(True, "wayland-portal")
                    else:
                        callback(True)
                self._invoker.invoke.emit(finished)
            threading.Thread(target=choose, name='Beamer-screen-chooser', daemon=True).start()
            return
        if not self.available() or not self._session_safe():
            callback(None)
            return
        selection = self._choose_display(name, remembered=remembered, persist=persist)
        if selection is None:
            callback(False)
            return
        display, binding, save = selection
        if (generation != self._generation or not self._session_safe()
                or display not in QGuiApplication.screens() or self._identity(display) != binding):
            callback(None)
            return
        self._display, self._binding, self._approved = display, binding, True
        self._show_indicator(name)
        if save:
            callback(True, binding)
        else:
            callback(True)

    def _approve_wayland(self, name, *, persist=False):
        name = self._display_name(name)
        dialog = QDialog(self._parent)
        dialog.setWindowTitle(tr('Share a screen with {computer}?').format(computer=name))
        layout = QVBoxLayout(dialog)
        label = QLabel(tr('Everything visible on the selected screen is shared until you press Stop.'))
        label.setWordWrap(True)
        layout.addWidget(label)
        always = QCheckBox(tr("Always allow {computer}").format(computer=name), dialog)
        if persist:
            layout.addWidget(always)
        else:
            always.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Share screen'))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        try:
            self._consent_dialog = dialog
            if wait_for_decision(dialog) != QDialog.DialogCode.Accepted:
                return False
            return "always" if always.isChecked() else True
        finally:
            if self._consent_dialog is dialog:
                self._consent_dialog = None
            dialog.deleteLater()

    def _show_indicator(self, name):
        panel = QDialog(self._parent)
        panel.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        layout = QVBoxLayout(panel)
        button = QPushButton(tr('Stop sharing'))
        button.clicked.connect(self.stop)
        layout.addWidget(button)
        panel.rejected.connect(self.stop)
        self._indicator = panel
        self._indicator_name = name
        self.refresh_privacy()
        panel.show()

    def _grab_display(self):
        screen = self._display
        if screen not in QGuiApplication.screens() or self._identity(screen) != self._binding:
            return None
        image = screen.grabWindow(0).toImage()
        if screen not in QGuiApplication.screens() or self._identity(screen) != self._binding:
            return None
        return image

    def capture(self, viewport=(), quality=60):
        if not self.safe():
            return None
        generation = self._generation
        if self._wayland is not None:
            frame = (self._wayland.capture(self._display, viewport, quality) if viewport
                     else self._wayland.capture(self._display))
            return frame if generation == self._generation and self.safe() else None
        completed, cancelled, result = threading.Event(), threading.Event(), []
        def grab():
            try:
                if cancelled.is_set() or generation != self._generation or not self.safe():
                    return
                image = self._grab_display()
                if image is None or image.isNull() or not self.safe() or generation != self._generation:
                    return
                if not cancelled.is_set():
                    result.append(image)
            finally:
                completed.set()
        if QThread.currentThread() == self._invoker.thread():
            grab()
        else:
            self._invoker.invoke.emit(grab)
            if not completed.wait(.8):
                cancelled.set()
        if not result or generation != self._generation or not self.safe():
            return None
        frame = encode_screen_image(result[0], viewport, quality)
        return frame if generation == self._generation and self.safe() else None

    def stop(self):
        self._generation += 1
        dialog = self._consent_dialog
        if dialog is not None:
            def dismiss():
                if self._consent_dialog is dialog:
                    dialog.reject()
            self._invoker.invoke.emit(dismiss)
        self._approved, self._display, self._binding = False, None, None
        if self._wayland is not None:
            self._wayland.stop()
        panel, self._indicator = self._indicator, None
        self._indicator_name = ""
        if panel is not None:
            def dismiss():
                from shiboken6 import isValid
                if isValid(panel):
                    panel.hide()
                    panel.deleteLater()
            self._invoker.invoke.emit(dismiss)


def encode_screen_image(image, viewport=(), quality=60):
    bounds = viewport or ((960, 540) if image.width() >= image.height() else (540, 960))
    width, height = pip.fit_size(image.width(), image.height(), bounds)
    if (width, height) != (image.width(), image.height()):
        image = image.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    limit = pip.byte_limit(width, height) if viewport else pip.MAX_BYTES
    for setting in pip.jpeg_qualities(quality, sharp=bool(viewport)):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if image.save(buffer, 'JPEG', setting) and buffer.size() <= limit:
            return Frame(bytes(buffer.data()), width, height, 'jpeg')
    return None
