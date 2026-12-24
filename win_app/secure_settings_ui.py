"""Windows-only secure input controls embedded in the existing Readiness page."""

import logging
import threading
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QPushButton, QMessageBox
from core import first_setup, peerlist, protocol
from core.i18n import tr
from setup_once_ui import wait_for_decision
import secure_settings
from grouped_settings import OptionRow
import widgets
import tokens
import theme

LOGGER = logging.getLogger(__name__)
APPROVE = "Approve"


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
        self.renewals = {}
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
        hide = False
        try:
            settings = self.load_settings()
            hide = settings.get("hide_addresses", False)
            peers = {p["id"]: p for p in settings.get("peers", []) if isinstance(p, dict)
                     and protocol.read_id(p.get("id")) is not None and p.get("platform") in ("macos", "windows", "linux")}
        except Exception:
            peers = {}
        eligible_ids = {ident for ident, peer in peers.items() if peer.get("allow_drive") is True
                        and peer.get("in_use", True) is True and protocol.linkable(peer)}
        lapsed = {ident for ident in eligible_ids
                  if ident in status.approved and not secure_settings.still_approved(status, ident, peers[ident])}
        if status.error:
            self.state.setText(tr("Windows could not check secure input permissions."))
        elif not status.installed:
            self.state.setText(tr("Secure input is off. No computer is approved."))
        elif status.outdated:
            self.state.setText(tr(secure_settings.OUTDATED))
        elif status.reapprove and not status.approved:
            self.state.setText(tr("Secure input is off. Update both computers and approve again."))
        elif status.approved and (not status.running or lapsed.issuperset(status.approved)):
            self.state.setText(tr("Secure input is stopped. Remove or approve a computer to update its permissions."))
        else:
            self.state.setText(tr("Secure input is running.") if status.running else tr("Secure input is off. No computer is approved."))
        ids = list(peers) + [ident for ident in status.approved if ident not in peers]
        for ident in list(self.rows):
            if ident not in ids:
                row, _, _ = self.rows.pop(ident)
                self.renewals.pop(ident)
                self.body.removeWidget(row)
                row.hide()
                row.deleteLater()
        for ident in ids:
            peer = peers.get(ident, {})
            name = (peerlist.label_for(list(peers.values()), peer_id=ident, hide=True)
                    if hide else peer.get("name")) or tr("Previously approved computer")
            approved = ident in status.approved and ident not in lapsed
            eligible = ident in eligible_ids
            if ident not in self.rows:
                button = QPushButton()
                button.clicked.connect(lambda _checked=False, ident=ident: self._change(ident))
                renew = QPushButton(tr("Renew permission"))
                renew.setProperty("secure_action", APPROVE)
                renew.clicked.connect(lambda _checked=False, ident=ident: self._change(ident, renew=True))
                controls = QWidget()
                controls.setProperty("vernier", "plain")
                line = QHBoxLayout(controls)
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(8)
                line.addWidget(renew)
                line.addWidget(button)
                self.renewals[ident] = renew
                row = OptionRow(name, controls)
                self.body.addWidget(row)
                self.rows[ident] = (row, button, peer)
            row, button, _ = self.rows[ident]
            self.rows[ident] = (row, button, peer)
            row.title.setText(name)
            button.setText(tr("Remove permission") if approved else tr("Approve secure input…"))
            button.setAccessibleName(tr("Remove secure input permission for {name}").format(name=name) if approved else
                                    tr("Approve secure input for {name}").format(name=name))
            button.setProperty("secure_action", "Revoke" if approved else "Approve")
            button.setEnabled(status.installed and not status.error
                              and (approved or eligible and not status.outdated))
            renew = self.renewals[ident]
            renew.setAccessibleName(tr("{name}: {control}").format(name=name, control=tr("Renew permission")))
            renew.setVisible(approved and eligible and not status.outdated)
            renew.setEnabled(status.installed and not status.error)
            blocked = bool(peer) and not approved and not eligible
            reason = tr("To approve this computer, first allow it to control this PC.") if blocked else ""
            row.description.setText(reason)
            row.description.setVisible(blocked)
            row.setToolTip(reason)

    def _confirm(self, name, action):
        if action == APPROVE:
            title = tr("Approve secure input for {name}?").format(name=name)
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
        dialog.button(QMessageBox.StandardButton.Yes).setText(
            tr("Approve secure input") if action == APPROVE else tr("Remove permission"))
        dialog.button(QMessageBox.StandardButton.Cancel).setText(tr("Not now"))
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        inset = round(tokens.GROUPED["option_inset"])
        dialog.layout().setContentsMargins(inset, inset, inset, inset)
        try:
            return wait_for_decision(dialog) == QMessageBox.StandardButton.Yes
        finally:
            dialog.deleteLater()

    def _change(self, ident, *, renew=False):
        if self.busy or ident not in self.rows:
            return
        row, button, peer = self.rows[ident]
        button = self.renewals[ident] if renew else button
        if not button.isEnabled():
            return
        action = button.property("secure_action")
        if not self.confirm(row.title.text(), action):
            return
        self._start(ident, action)

    def _start(self, ident, action):
        self.busy = True
        self.result.setText(tr("Waiting for Windows administrator permission…"))
        for control in [control for _, control, _ in self.rows.values()] + list(self.renewals.values()):
            control.setEnabled(False)

        def run():
            try:
                self.backend.change(action, ident, self.config_path)
                message = tr("Secure input permission updated.")
            except Exception as exc:
                LOGGER.warning("Secure input %s failed: %s", action, exc)
                message = tr("Secure input permission was not updated. The administrator request may have been cancelled. Check the status before trying again.")
            try:
                self.finished.emit(message)
            except RuntimeError:
                pass

        threading.Thread(target=run, name="secure-input-permission", daemon=True).start()

    def _finished(self, message):
        self.busy = False
        try:
            import secure_desktop_win
            secure_desktop_win.reset_service_cache()
        except Exception:
            pass
        self.result.setText(message)
        self.refresh()
