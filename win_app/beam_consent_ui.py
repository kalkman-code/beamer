"""Async Qt receiver-local Beam approval with explicit physical input evidence."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from core.beam_consent import ReceiverConfirmation
from core.beam_review import review_report
from core.i18n import tr
from setup_once_ui import time_dialog


class Prompt:
    def __init__(self, app, parts):
        self.app = app
        self.parts = parts
        self.runtime = None
        self.dialog = None
        self.confirmation = ReceiverConfirmation(self.present, self.dismiss)

    def present(self, record, choose):
        self.app.bridge.beam_call.emit(lambda: self._present(record, choose))

    def _present(self, record, choose):
        serial = self.runtime.physical_serial()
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
        time_dialog(dialog, deadline=self.confirmation.deadline)
        dialog.show()

    def dismiss(self, closed):
        self.app.bridge.beam_call.emit(lambda: self._dismiss(closed))

    def _dismiss(self, closed):
        if self.dialog is not None:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        QTimer.singleShot(0, closed)
