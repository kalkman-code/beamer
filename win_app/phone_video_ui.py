"""Local screen selection and a persistent nonactivating sharing indicator."""

import threading
import uuid

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QVBoxLayout, QWidget

from core import phone_video_controls as controls
from core.i18n import tr
import widgets
import theme


class PhoneVideoPanel(widgets.Module):
    def __init__(self, model, parent=None):
        super().__init__(tr(controls.TITLE), parent, heading=True)
        self.model = model
        self.setObjectName('phone_video')
        self.phone, self.screen = QComboBox(), QComboBox()
        for label, combo in ((tr('Phone'), self.phone), (tr('Screen'), self.screen)):
            combo.setAccessibleName(label)
            combo.setMinimumWidth(0)
            self.body.addWidget(widgets.label(label, 'key'))
            self.body.addWidget(combo)
        self.status = widgets.label('', 'note', wrap=True)
        self.body.addWidget(self.status)
        self.start, self.stop = widgets.ActionButton(tr(controls.START)), widgets.ActionButton(tr(controls.STOP))
        self.start.clicked.connect(self._start)
        self.stop.clicked.connect(self._stop)
        actions = QHBoxLayout()
        actions.addWidget(self.start)
        actions.addWidget(self.stop)
        self.body.addLayout(actions)
        self.refresh()

    def _start(self):
        self.model.start(self.phone.currentData(), self.screen.currentData())
        self.refresh()

    def _stop(self):
        self.model.stop()
        self.refresh()

    def refresh(self):
        self.model.refresh()
        choices = self.model.choices()
        for combo, rows in zip((self.phone, self.screen), choices):
            selected = combo.currentData()
            current = [(combo.itemData(index), combo.itemText(index)) for index in range(combo.count())]
            if current != rows:
                combo.blockSignals(True)
                combo.clear()
                for value, label in rows:
                    combo.addItem(label, value)
                found = combo.findData(selected)
                combo.setCurrentIndex(found if found >= 0 else 0 if rows else -1)
                combo.blockSignals(False)
        snapshot = self.model.service.snapshot() if self.model.service is not None else {
            'peer': None, 'sharing': False}
        busy = snapshot['peer'] is not None
        request = snapshot.get('request')
        if request is not None:
            phone_keys = [key for key, _label in choices[0]]
            if request['peer'] in phone_keys:
                self.phone.setCurrentIndex(phone_keys.index(request['peer']))
        self.start.setText(tr(controls.ALLOW if request is not None else controls.START))
        self.stop.setText(tr(controls.DECLINE if request is not None else controls.STOP))
        self.status.setText(tr(self.model.status))
        self.start.setEnabled(not snapshot['sharing'] and (request is not None or not busy)
                              and self.phone.count() > 0 and self.screen.count() > 0)
        self.stop.setEnabled(busy or request is not None)
        self.phone.setEnabled(not busy and request is None)
        self.screen.setEnabled(not snapshot['sharing'])


class SharingIndicator(QWidget):
    def __init__(self, stop, parent=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self._stop_sharing = stop
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle(tr(controls.SHARING))
        self.setAccessibleName(tr(controls.SHARING))
        self.setProperty('vernier', 'module')
        layout = QHBoxLayout(self)
        layout.addWidget(widgets.label(tr(controls.SHARING), 'body', wrap=True))
        self.stop = widgets.ActionButton(tr(controls.STOP))
        self.stop.clicked.connect(stop)
        layout.addWidget(self.stop)
        self.setMinimumWidth(280)

    @theme.qt_override
    def closeEvent(self, event):
        self._stop_sharing()
        event.accept()

    @theme.qt_override
    def hideEvent(self, event):
        self._stop_sharing()
        super().hideEvent(event)


class _Dispatch(QObject):
    requested = Signal(bool, object, object)


class PhoneVideoFeature:
    def __init__(self, owner):
        from phone_video_source import PhoneVideoSource
        from pinned_portal_safety import SessionSafety
        from portal_capture_qt import desktop_safe
        import sys
        self.owner = owner
        self._screen_keys, self._rectangles = {}, {}
        self._inventory_lock = threading.Lock()
        self._generation, self._generation_lock = None, threading.Lock()
        self._windows = sys.platform == 'win32'
        self.safety = SessionSafety(check=desktop_safe)
        self.safety.start()
        self.dispatch = _Dispatch(owner)
        self.dispatch.requested.connect(self._indicate_on_ui, Qt.ConnectionType.QueuedConnection)
        self.indicator = SharingIndicator(self.stop, owner)
        try:
            source = PhoneVideoSource(safe=lambda: not owner._closing and self.safety.safe(),
                displays=None if self._windows else self._region, qualified=True)
        except (OSError, AttributeError):
            source = None
        self.model = controls.PhoneVideoControls(owner, source, indicator=self.indicate,
            peers=lambda: owner.book.peers(), displays=self.displays)
        self.view = PhoneVideoPanel(self.model, owner)
        if source is None:
            self.model.status = controls.UNAVAILABLE
        self.timer = QTimer(owner)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.view.refresh)
        self.timer.start()

    def _region(self, key):
        with self._inventory_lock:
            return self._rectangles.get(key)

    def displays(self):
        if self._windows:
            from phone_video_source import windows_display
            records = windows_display(None)
            return [(key, tr('Screen {number}').format(number=index+1)) for index, key in enumerate(records)]
        screens = QGuiApplication.screens()
        self._screen_keys = {screen: self._screen_keys.get(screen, uuid.uuid4().hex) for screen in screens}
        rectangles = {}
        result = []
        for index, screen in enumerate(screens):
            key = self._screen_keys[screen]
            geometry = screen.geometry()
            rectangles[key] = (geometry.x(), geometry.y(), geometry.width(), geometry.height())
            result.append((key, tr('Screen {number}').format(number=index+1)))
        with self._inventory_lock:
            self._rectangles = rectangles
        return result

    def indicate(self, active):
        finished, ticket = threading.Event(), object()
        with self._generation_lock:
            self._generation = ticket
        result = []
        if QThread.currentThread() == self.dispatch.thread():
            self._indicate_on_ui(active, (finished, result), ticket)
        else:
            self.dispatch.requested.emit(active, (finished, result), ticket)
        if active and (not finished.wait(.75) or result != [True]):
            raise RuntimeError('sharing indicator is not visible')

    def _indicate_on_ui(self, active, completion, ticket):
        finished, result = completion
        try:
            with self._generation_lock:
                if ticket is not self._generation:
                    return
            if active and self.model.service is not None and self.model.service.snapshot()['sharing']:
                self.indicator.adjustSize()
                self.indicator.show()
                result.append(self.indicator.isVisible())
            else:
                self.indicator.hide()
                result.append(not active)
        finally:
            finished.set()

    def stop(self):
        self.model.stop()

    def close(self):
        self.timer.stop()
        self.model.close()
        self.indicator.hide()
        self.safety.close()
