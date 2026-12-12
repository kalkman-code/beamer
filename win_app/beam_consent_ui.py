"""Async Qt receiver-local Beam approval with explicit physical input evidence."""

import sys
import ctypes

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from core.beam_consent import ReceiverConfirmation
from core.beam_review import review_report
from core.i18n import tr


class Prompt:
    def __init__(self, app, parts):
        self.app = app
        self.parts = parts
        self.runtime = None
        self.dialog = None
        self.previous = None
        self.confirmation = ReceiverConfirmation(self.present, self.dismiss)

    def present(self, record, choose):
        self.app.bridge.beam_call.emit(lambda: self._present(record, choose))

    def _present(self, record, choose):
        serial = self.runtime.physical_serial()
        if sys.platform == 'win32':
            user = ctypes.WinDLL('user32', use_last_error=True)
            user.GetForegroundWindow.restype = ctypes.c_void_p
            self.previous = user.GetForegroundWindow()
        elif not self.parts.WAYLAND:
            with self.parts.desktop._session() as conn:
                active = self.parts.desktop._property(conn, conn.root, '_NET_ACTIVE_WINDOW')
                self.previous = int(active[0]) if active else None
        dialog = QDialog(self.app)
        dialog.setWindowTitle(tr('Allow this Beam action on this computer?'))
        dialog.setAccessibleName(tr('Beam permission on this computer'))
        layout = QVBoxLayout(dialog)
        source = QLabel(tr("Request from {source}").format(source=record["source_id"]))
        question = QLabel(tr("Run “{action}” on this computer once? Review the exact steps and values below.").format(
            action=record["action"]["name"]))
        for label in (source, question):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addWidget(QLabel(tr("Full action details")))
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText(
            review_report(record['action'], record['bindings'],
                          content_hash=record['content_hash'], revision=record['revision']))
        details.setAccessibleName(tr('Full action, branches, exact values and bindings on this computer'))
        layout.addWidget(details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        approve = buttons.button(QDialogButtonBox.StandardButton.Ok)
        approve.setText(tr('Allow once'))
        approve.setAutoDefault(False)
        approve.setDefault(False)
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setDefault(True)
        cancel.setFocus()
        buttons.accepted.connect(lambda: choose(True) if self.runtime.local_approval(serial) else None)
        buttons.rejected.connect(lambda: choose(False))
        dialog.rejected.connect(lambda: choose(False))
        layout.addWidget(buttons)
        dialog.resize(640, 500)
        self.dialog = dialog
        dialog.open()

    def dismiss(self, closed):
        self.app.bridge.beam_call.emit(lambda: self._dismiss(closed))

    def _dismiss(self, closed):
        if self.dialog is not None:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        if self.previous is not None and sys.platform == 'win32':
            user = ctypes.WinDLL('user32', use_last_error=True)
            user.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user.SetForegroundWindow(self.previous)
        elif self.previous is not None and not self.parts.WAYLAND:
            from Xlib import X, protocol
            with self.parts.desktop._session() as conn:
                event = protocol.event.ClientMessage(window=self.previous,
                    client_type=conn.display.intern_atom('_NET_ACTIVE_WINDOW'), data=(32, [1, X.CurrentTime, 0, 0, 0]))
                conn.root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
                conn.display.flush()
        self.previous = None
        QTimer.singleShot(0, closed)
