"""Local clipboard privacy and live transfer state for the Qt desktop shell."""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QLineEdit, QProgressBar, QVBoxLayout, QWidget

import widgets
from core.i18n import N_, tr
from app_config import ConfigError
from files_view import byte_count, plain_note


class ClipboardPrivacy(QWidget):
    def __init__(self, controller, current, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._prefs = None
        self._current = current
        self._exclusion_timer = QTimer(self)
        self._exclusion_timer.setSingleShot(True)
        self._exclusion_timer.setInterval(400)
        self._exclusion_timer.timeout.connect(self.save_exclusions)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        module = widgets.Module(tr("Clipboard"))
        layout.addWidget(module)
        self.send = widgets.Switch(tr("Send my clipboard"))
        self.receive = widgets.Switch(tr("Accept shared clipboard"))
        module.body.addWidget(self.send)
        module.body.addWidget(plain_note(tr("Take copied text and images with you when you cross.")))
        module.body.addWidget(self.receive)
        module.body.addWidget(plain_note(tr("Use text and images copied on the computer you crossed from.")))
        self.exclusions = QLineEdit()
        self.exclusions.setMinimumWidth(0)
        self.exclusions.setProperty("form_row_fill", True)
        self.exclusions.setAccessibleName(tr("Excluded clipboard apps"))
        self.exclusions_note = plain_note(tr("Separate app names with commas. Exclusions need an identifiable source app."))
        self.exclusions_row = widgets.FormRow(
            widgets.label(tr("Clipboard exclusions"), "key"), self.exclusions, notes=(self.exclusions_note,))
        self.details = QWidget()
        details = QVBoxLayout(self.details)
        details.setContentsMargins(0, 0, 0, 0)
        details.addWidget(self.exclusions_row)
        details.addWidget(plain_note(tr("Beamer also blocks recognised password managers and private clipboard content.")))
        module.body.addWidget(self.details)
        self.feedback = plain_note(tr(""), "note-fault")
        self.feedback.setVisible(False)
        module.body.addWidget(self.feedback)
        self.status = plain_note(tr("Clipboard ready"))
        self.status.setAccessibleName(tr("Clipboard status"))
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        module.body.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setMinimumWidth(0)
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName(tr("Clipboard transfer progress"))
        module.body.addWidget(self.progress)
        self.send.toggled.connect(lambda enabled: self.save(send_enabled=bool(enabled)))
        self.receive.toggled.connect(lambda enabled: self.save(receive_enabled=bool(enabled)))
        self.exclusions.textChanged.connect(self._queue_exclusions)
        self.refresh(current)

    def save(self, **changes):
        saved = False
        try:
            result = self.controller.set_clipboard_settings(**changes)
            if result is False:
                raise ValueError("The clipboard setting could not be saved. Try again.")
            if isinstance(result, dict):
                self._current.clipboard_send_enabled = result["send_enabled"]
                self._current.clipboard_receive_enabled = result["receive_enabled"]
                self._current.clipboard_excluded_apps = list(result["excluded_apps"])
            else:
                for name, value in changes.items():
                    setattr(self._current, "clipboard_" + name, value)
            self.feedback.setText("")
            self.feedback.setVisible(False)
            saved = True
        except (ConfigError, OSError, ValueError, RuntimeError) as exc:
            self.feedback.setText(tr(str(exc)))
            self.feedback.setVisible(True)
        self._prefs = None
        self.refresh()
        return saved

    def save_exclusions(self):
        self._exclusion_timer.stop()
        values = (value.strip() for value in self.exclusions.text().split(","))
        return self.save(excluded_apps=[value for value in values if value])

    def _update_exclusions_tip(self):
        apps = self.exclusions.text()
        self.exclusions.setToolTip(tr("Excluded clipboard apps: {apps}").format(apps=apps) if apps else "")

    def _queue_exclusions(self):
        self._update_exclusions_tip()
        self._exclusion_timer.start()

    def flush_exclusions(self):
        return not self._exclusion_timer.isActive() or self.save_exclusions()

    def reflect_profile(self, current):
        self._exclusion_timer.stop()
        self.refresh(current, replace_draft=True)

    def refresh(self, current=None, *, replace_draft=False):
        if current is not None:
            self._current = current
        prefs = (self._current.clipboard_send_enabled, self._current.clipboard_receive_enabled,
                 tuple(self._current.clipboard_excluded_apps))
        if replace_draft or prefs != self._prefs:
            self._prefs = prefs
            for switch, enabled in ((self.send, prefs[0]), (self.receive, prefs[1])):
                switch.blockSignals(True)
                switch.setChecked(enabled)
                switch.blockSignals(False)
            # A draft still waiting on its save timer is newer than the stored list.
            if replace_draft or (not self.exclusions.hasFocus() and not self._exclusion_timer.isActive()):
                blocked = self.exclusions.blockSignals(True)
                joined = ", ".join(prefs[2])
                self.exclusions.setText(joined)
                self._update_exclusions_tip()
                self.exclusions.setCursorPosition(0)
                self.exclusions.blockSignals(blocked)
        status = self.controller.clipboard_status()
        state = status.get("state", "idle")
        text = {"sending": N_("Sending clipboard"), "receiving": N_("Receiving clipboard"), "blocked": N_("Clipboard blocked"),
                "complete": N_("Clipboard sent") if status.get("direction") == "send" else N_("Clipboard received"),
                "error": N_("Clipboard could not be shared")}.get(state, N_("Clipboard ready"))
        if state == "idle" and not any(prefs[:2]):
            text = N_("Clipboard sharing is off")
        elif state == "idle" and not prefs[0]:
            text = N_("Clipboard ready · receiving only")
        elif state == "idle" and not prefs[1]:
            text = N_("Clipboard ready · sending only")
        text = tr(text)
        total, done = max(0, status.get("total", 0)), max(0, status.get("done", 0))
        busy = state in ("sending", "receiving")
        if busy and total:
            text += f" · {byte_count(min(done, total))} / {byte_count(total)}"
        detail = status.get("detail")
        if detail and not (self.feedback.text() and detail == 'Clipboard settings saved.'):
            text += " · " + tr(detail)
        self.status.setText(text)
        widgets.set_role(self.status, "note-fault" if state == "error" else "note-amber" if state == "blocked" else "note")
        self.progress.setVisible(busy)
        self.progress.setRange(0, 1000 if total or not busy else 0)
        self.progress.setValue(min(1000, int(done * 1000 / total)) if total else 0)
