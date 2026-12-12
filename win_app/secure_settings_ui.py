"""Windows-only secure input controls embedded in the existing Readiness page."""

import threading
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QPushButton, QMessageBox
from core import first_setup, peerlist, protocol
from core.i18n import tr
import secure_settings
from grouped_settings import OptionRow
import widgets
import tokens
import theme

# Confirmation kinds; Approve and Revoke are also the manager's action names.
APPROVE, OFFER = "Approve", "Offer"


class SecureInputSettings(QWidget):
    finished = Signal(str)

    def __init__(self, config_path, load_settings, parent=None, *, backend=secure_settings, confirm=None):
        super().__init__(parent)
        self.config_path = config_path
        self.load_settings = load_settings
        self.backend = backend
        self.confirm = confirm or self._confirm
        self.busy = False
        self.rows = {}
        self.setProperty("vernier", "plain")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        self.note = widgets.label(tr("Allow paired computers to control permission prompts and the lock screen. "
            "Windows asks for administrator permission for each change. Sign-in typing has not been verified in this version."),
            "note", wrap=True)
        self.body.addWidget(self.note)
        self.state = widgets.label("", "note", wrap=True)
        self.body.addWidget(self.state)
        self.result = widgets.label("", "note", wrap=True)
        self.body.addWidget(self.result)
        self.finished.connect(self._finished)
        self.refresh()

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        if self.busy:
            return
        status = self.backend.status()
        if status.error:
            self.state.setText(tr("Windows could not check secure input permissions."))
        elif not status.installed:
            self.state.setText(tr("Secure input is off. No computer is approved."))
        elif status.approved and not status.running:
            self.state.setText(tr("Secure input is stopped. Remove or approve a computer to update its permissions."))
        else:
            self.state.setText(tr("Secure input is running.") if status.running else tr("Secure input is off. No computer is approved."))
        hide = False
        try:
            settings = self.load_settings()
            hide = settings.get("hide_addresses", False)
            peers = {p["id"]: p for p in settings.get("peers", []) if isinstance(p, dict)
                     and protocol.read_id(p.get("id")) is not None and p.get("platform") in ("macos", "windows", "linux")}
        except Exception:
            peers = {}
        ids = list(peers) + [ident for ident in status.approved if ident not in peers]
        for ident in list(self.rows):
            if ident not in ids:
                row, _, _ = self.rows.pop(ident)
                self.body.removeWidget(row)
                row.hide()
                row.deleteLater()
        for ident in ids:
            peer = peers.get(ident, {})
            name = (peerlist.label_for(list(peers.values()), peer_id=ident, hide=True)
                    if hide else peer.get("name")) or tr("Previously approved computer")
            approved = ident in status.approved
            eligible = peer.get("allow_drive") is True and peer.get("in_use", True) is True and protocol.linkable(peer)
            if ident not in self.rows:
                button = QPushButton()
                button.clicked.connect(lambda _checked=False, ident=ident: self._change(ident))
                row = OptionRow(name, button)
                self.body.addWidget(row)
                self.rows[ident] = (row, button, peer)
            row, button, _ = self.rows[ident]
            self.rows[ident] = (row, button, peer)
            row.title.setText(name)
            button.setText(tr("Remove permission") if approved else tr("Approve secure input…"))
            button.setAccessibleName(tr("Remove secure input permission for {name}").format(name=name) if approved else
                                    tr("Approve secure input for {name}").format(name=name))
            button.setProperty("secure_action", "Revoke" if approved else "Approve")
            button.setEnabled(status.installed and not status.error and (approved or eligible))
            blocked = bool(peer) and not approved and not eligible
            reason = tr("To approve this computer, first allow it to control this PC.") if blocked else ""
            row.description.setText(reason)
            row.description.setVisible(blocked)
            row.setToolTip(reason)

    def offer(self, ident):
        """First pairing: ask once whether a newly paired computer may use the secure
        desktop. The same eligibility, confirmation and administrator path as Approve."""
        self.refresh()
        if self.busy or ident not in self.rows:
            return False
        row, button, _ = self.rows[ident]
        if not button.isEnabled() or button.property("secure_action") != APPROVE:
            return False
        if not self.confirm(row.title.text(), OFFER):
            return False
        self._start(ident, APPROVE)
        return True

    def _confirm(self, name, action):
        if action in (OFFER, APPROVE):
            title = tr("Let {name} control permission prompts and the lock screen?" if action == OFFER else
                       "Approve secure input for {name}?").format(name=name)
            message = tr("{name} can control permission prompts and the lock screen. Only approve computers you trust. "
                         "Windows will ask for administrator permission. Sign-in typing has not been verified in this version.")
        else:
            title = tr("Remove secure input permission for {name}?").format(name=name)
            message = tr("{name} will lose secure input permission. Other approved computers can still use it.")
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
        dialog = QMessageBox(QMessageBox.Icon.Question, title, message.format(name=name), buttons, self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(title)
        dialog.setInformativeText(message.format(name=name))
        if action == OFFER:
            dialog.button(QMessageBox.StandardButton.Yes).setText(tr("Allow…"))
            dialog.button(QMessageBox.StandardButton.Cancel).setText(tr("Not now"))
        else:
            dialog.button(QMessageBox.StandardButton.Yes).setText(
                tr("Approve secure input") if action == APPROVE else tr("Remove permission"))
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        inset = round(tokens.GROUPED["option_inset"])
        dialog.layout().setContentsMargins(inset, inset, inset, inset)
        try:
            return dialog.exec() == QMessageBox.StandardButton.Yes
        finally:
            dialog.deleteLater()

    def _change(self, ident):
        if self.busy or ident not in self.rows:
            return
        row, button, peer = self.rows[ident]
        if not button.isEnabled():
            return
        action = button.property("secure_action")
        if not self.confirm(row.title.text(), action):
            return
        self._start(ident, action)

    def _start(self, ident, action):
        self.busy = True
        self.result.setText(tr("Waiting for Windows administrator permission…"))
        for _, control, _ in self.rows.values():
            control.setEnabled(False)

        def run():
            try:
                self.backend.change(action, ident, self.config_path)
                message = tr("Secure input permission updated.")
            except Exception:
                message = tr("Secure input permission was not updated. The administrator request may have been cancelled. Check the status before trying again.")
            try:
                self.finished.emit(message)
            except RuntimeError:
                pass

        threading.Thread(target=run, name="secure-input-permission", daemon=True).start()

    def _finished(self, message):
        self.busy = False
        self.result.setText(message)
        self.refresh()
