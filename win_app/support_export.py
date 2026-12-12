"""Explicit, local-only support export. Never opens or reads the desktop log."""

import copy
import json

from PySide6.QtCore import QIODevice, QSaveFile
from PySide6.QtWidgets import QCheckBox, QDialog, QFileDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout

import widgets
from core import alpha as core_alpha
from core.i18n import N_, tr


class SupportExportDialog(QDialog):
    def __init__(self, snapshot, parent=None):
        super().__init__(parent)
        self._snapshot = copy.deepcopy(snapshot)
        self.setWindowTitle(core_alpha.titled(tr("Save support report")))
        self.resize(560, 520)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(widgets.label(
            tr('Review this report before saving. It contains app and system versions. Optional diagnostics contain recent connection outcomes, without computer names, addresses, input or raw logs. Nothing is sent automatically.'), "note", wrap=True))
        producer = self._snapshot["producer"]
        layout.addWidget(widgets.label(
            tr("Beamer {version}; build {build}; {platform} {os_version}.").format(
                version=producer['app_version'] or tr("Unknown"),
                build=producer['app_build'] or tr("Unknown"),
                platform=producer['platform'], os_version=producer['os_version'] or tr("Unknown")), "note", wrap=True))
        self.include = QCheckBox(tr("Include diagnostics"))
        self.include.setChecked(False)
        layout.addWidget(self.include)
        self.summary = widgets.label("", "note", wrap=True)
        layout.addWidget(self.summary)
        self.show_json = QCheckBox(tr("Show full JSON"))
        layout.addWidget(self.show_json)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.preview.setAccessibleName(tr("Report contents"))
        self.preview.hide()
        self.show_json.toggled.connect(self.preview.setVisible)
        layout.addWidget(self.preview, 1)
        self.status = widgets.label(tr("Attach the saved JSON file to your feedback if you choose."), "note", wrap=True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.reject)
        row.addWidget(close)
        self.save_button = QPushButton(tr("Save JSON…"))
        self.save_button.setProperty("vernier", "primary")
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.save_button)
        layout.addLayout(row)
        self.include.toggled.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        payload = copy.deepcopy(self._snapshot)
        if not self.include.isChecked():
            payload.pop("diagnostics", None)
        events = payload.get("diagnostics", {}).get("events", ())
        self.summary.setText(tr("Connection events: {count}").format(count=len(events))
                             if self.include.isChecked() else tr("Diagnostics: not included"))
        self.preview.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        self.status.setText(tr("Attach the saved JSON file to your feedback if you choose."))

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("Save support report"), N_("Beamer-support.json"), tr("JSON files (*.json)"))
        if not path:
            return
        data = self.preview.toPlainText().encode("utf-8")
        output = QSaveFile(path)
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            self.status.setText(tr("Could not save the report. Choose another location and try again."))
            return
        if output.write(data) != len(data):
            output.cancelWriting()
            self.status.setText(tr("Could not save the report. Choose another location and try again."))
            return
        if not output.commit():
            self.status.setText(tr("Could not save the report. Choose another location and try again."))
            return
        self.status.setText(tr("Report saved. Nothing has been sent."))
