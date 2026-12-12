"""Explicit Flatpak startup consent, with no portal access while building the page."""

import threading
import logging

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QHBoxLayout

import autostart_flatpak
import widgets
from core.i18n import tr
import theme


class _Reply(QObject):
    completed = Signal(object, object, str)


class _Request(threading.Thread):
    def __init__(self, enabled, reply, connect):
        super().__init__(name="Beamer-startup-consent", daemon=True)
        self.enabled, self.reply, self.connect = enabled, reply, connect
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self._bus = None

    def _connect(self):
        if self.cancelled.is_set():
            raise OSError("Startup request cancelled")
        bus = self.connect()
        with self._lock:
            if self.cancelled.is_set():
                bus.close()
                raise OSError("Startup request cancelled")
            self._bus = bus
        return bus

    def cancel(self):
        with self._lock:
            self.cancelled.set()
            if self._bus is not None:
                self._bus.abort()

    def run(self):
        confirmed, error = None, ""
        try:
            confirmed = autostart_flatpak.request_enabled(self.enabled, connect=self._connect)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            with self._lock:
                self._bus = None
        try:
            self.reply.completed.emit(self, confirmed, error)
        except RuntimeError:
            pass  # The page can be destroyed while the bus connection is opening.


class FlatpakStartupModule(widgets.Module):
    def __init__(self, parent=None, *, connect=None):
        super().__init__(tr("At sign-in"), parent)
        self.confirmed = None
        self._connect = connect or autostart_flatpak.JeepneyBus
        self._worker = None
        self._closed = False
        self._reply = _Reply(self)
        self._reply.completed.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.status = widgets.label("", "body", wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.body.addWidget(self.status)
        self.hint = widgets.label(tr("Your desktop asks for permission when you change this setting. Beamer starts hidden at sign-in."), "note", wrap=True)
        self.body.addWidget(self.hint)
        actions = QHBoxLayout()
        self.enable = widgets.ActionButton(tr("Start Beamer at sign-in"))
        self.disable = widgets.ActionButton(tr("Stop starting Beamer at sign-in"))
        self.cancel = widgets.ActionButton(tr("Cancel"))
        self.enable.setAccessibleName(tr("Start Beamer at sign-in"))
        self.disable.setAccessibleName(tr("Stop starting Beamer at sign-in"))
        for button in (self.enable, self.disable, self.cancel):
            actions.addWidget(button)
        actions.addStretch()
        self.body.addLayout(actions)
        self.enable.clicked.connect(lambda: self.request(True))
        self.disable.clicked.connect(lambda: self.request(False))
        self.cancel.clicked.connect(self.cancel_request)
        self._reflect()

    def _reflect(self, message=""):
        self.status.setText(message or (tr("Start at sign-in: unknown. Choose an action to ask your desktop.")
                            if self.confirmed is None else tr("Start at sign-in is enabled.")
                            if self.confirmed else tr("Start at sign-in is disabled.")))
        pending = self._worker is not None
        self.enable.setEnabled(not pending and self.confirmed is not True)
        self.disable.setEnabled(not pending and self.confirmed is not False)
        self.cancel.setVisible(pending)
        self.cancel.setEnabled(pending)

    def request(self, enabled):
        if self._closed or self._worker is not None:
            return
        worker = _Request(enabled, self._reply, self._connect)
        self._worker = worker
        self.destroyed.connect(worker.cancel)
        self._reflect(tr("Waiting for your desktop's permission…"))
        worker.start()

    @Slot()
    def cancel_request(self):
        if self._worker is not None:
            self._worker.cancel()
            self.status.setText(tr("Cancelling the startup request…"))
            self.cancel.setEnabled(False)

    @Slot(object, object, str)
    def _finished(self, worker, confirmed, error):
        if self._closed or self._worker is not worker:
            return
        self.destroyed.disconnect(worker.cancel)
        self._worker = None
        if worker.cancelled.is_set():
            # Cancellation can race the desktop applying its answer.
            self.confirmed = None
            self._reflect(tr("Startup request cancelled. Start at sign-in is unknown."))
        elif error:
            logging.getLogger(__name__).warning("Could not change Flatpak startup: %s", error)
            state = tr("The last confirmed state is unchanged.") if self.confirmed is not None else tr("Start at sign-in is still unknown.")
            self._reflect(tr("The desktop could not change startup. {state} Try again or check your desktop's background permissions.").format(state=state))
        else:
            self.confirmed = confirmed
            self._reflect()

    def shutdown(self):
        self._closed = True
        if self._worker is not None:
            self._worker.cancel()

    @theme.qt_override
    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
