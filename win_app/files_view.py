"""Deliberate file copying over the paired desktop links, on the Qt thread."""

from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QComboBox, QFileDialog, QHBoxLayout, QLineEdit, QMessageBox, QProgressBar,
    QSizePolicy, QSpinBox, QStyle, QStyleOptionFrame, QStylePainter, QVBoxLayout, QWidget,
)

import widgets
import tokens
from core import feature_flags
from core.file_transfer import (DEFAULT_CLIPBOARD_PASTE_MAX_MB, byte_count, clipboard_status_suffix, transfer_name,
                                receive_prompt_text, send_status_text)
from core.i18n import N_, tr
import theme


def make_receive_prompt(parent, peer, name, size):
    title, question = receive_prompt_text(peer, name, byte_count(size))
    prompt = QMessageBox(parent)
    prompt.setWindowTitle(tr("Beamer"))
    prompt.setTextFormat(Qt.TextFormat.PlainText)
    prompt.setText(title)
    prompt.setInformativeText(question)
    once = prompt.addButton(tr("Allow once"), QMessageBox.ButtonRole.AcceptRole)
    always = prompt.addButton(tr("Always allow"), QMessageBox.ButtonRole.AcceptRole)
    decline = prompt.addButton(tr("Decline"), QMessageBox.ButtonRole.RejectRole)
    prompt.setDefaultButton(decline)
    prompt.setEscapeButton(decline)
    return prompt, once, always


def local_clipboard_paths(clipboard):
    mime = clipboard.mimeData()
    if mime is None or not mime.hasUrls():
        return []
    return list(dict.fromkeys(url.toLocalFile() for url in mime.urls()
                              if url.isLocalFile() and url.toLocalFile()))


def copy_local_files(clipboard, paths):
    mime = QMimeData()
    urls = [QUrl.fromLocalFile(str(path)) for path in paths]
    mime.setUrls(urls)
    mime.setData("x-special/gnome-copied-files", ("copy\n" + "\n".join(url.toString() for url in urls)).encode("utf-8"))
    mime.setData("application/x-kde-cutselection", b"0")
    mime.setData('application/x-qt-windows-mime;value="Preferred DropEffect"', (1).to_bytes(4, "little"))
    clipboard.setMimeData(mime)


def plain_note(text="", role="note"):
    label = widgets.label(text, role, wrap=True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class _DestinationNote(QLineEdit):
    """Elide the idle path while keeping its exact text available for selection and copy."""
    def __init__(self):
        super().__init__()
        self.setProperty('vernier', 'path-note')
        self.setAccessibleName(tr('Receive files in'))
        self.setReadOnly(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMaximumWidth(tokens.READING_WIDTH)

    def setPlainText(self, text):
        text = str(text)
        if text != self.text():
            self.setText(text)
        self.setAccessibleDescription(text)

    def toPlainText(self):
        return self.text()

    def _text_rect(self, option):
        return self.style().subElementRect(QStyle.SubElement.SE_LineEditContents, option, self)

    def _elided_text(self, width):
        return self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, max(0, width))

    def displayed_text(self):
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        return self._elided_text(self._text_rect(option).width())

    @theme.qt_override
    def paintEvent(self, event):
        if self.hasFocus():
            super().paintEvent(event)
            return
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        painter.drawPrimitive(QStyle.PrimitiveElement.PE_PanelLineEdit, option)
        painter.setFont(self.font())
        painter.setPen(option.palette.color(QPalette.ColorRole.Text))
        alignment = QStyle.visualAlignment(self.layoutDirection(), self.alignment())
        text_rect = self._text_rect(option)
        painter.drawText(text_rect, alignment, self._elided_text(text_rect.width()))

    @theme.qt_override
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    @theme.qt_override
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()


class TransferRow(QWidget):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.item = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(6)
        self.name = plain_note()
        self.status = plain_note()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setAccessibleName(tr("File transfer progress"))
        layout.addWidget(self.name)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        self.copy_note = plain_note("")
        self.copy_note.hide()
        layout.addWidget(self.copy_note)
        actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.actions = actions
        actions.setContentsMargins(0, 0, 0, 0)
        self.accept = widgets.ActionButton(tr("Accept"))
        self.accept.setProperty("vernier", "primary")
        self.cancel = widgets.ActionButton(tr("Cancel"))
        self.resume = widgets.ActionButton(tr("Resume"))
        self.reveal = widgets.ActionButton(tr("Show in folder"))
        self.copy = widgets.ActionButton(tr("Copy files"))
        for button in (self.accept, self.cancel, self.resume, self.reveal, self.copy):
            button.setMinimumHeight(30)
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.accept.clicked.connect(lambda: self.service.accept(self.item["id"]))
        self.cancel.clicked.connect(self._cancel_or_decline)
        self.resume.clicked.connect(lambda: self.service.resume(self.item["id"]))
        self.reveal.clicked.connect(self.show_in_folder)
        self.copy.clicked.connect(self.copy_for_paste)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adapt_to_width(event.size().width())

    def adapt_to_width(self, width):
        self.actions.setDirection(QBoxLayout.Direction.TopToBottom if width < 600
                                  else QBoxLayout.Direction.LeftToRight)

    @theme.qt_override
    def sizeHint(self):
        size = super().sizeHint()
        # Ignored label widths give Qt a zero-width preferred size and an excessively tall wrapped hint.
        size.setWidth(max(1, self.width()))
        size.setHeight(self.heightForWidth(size.width()))
        return size

    def refresh(self, item):
        self.item = item
        incoming = item.get("direction") == "receive"
        state = item.get("state", "")
        waiting = incoming and state in ("offered", "awaiting_accept")
        ready = incoming and state == "offered" and not item.get("consent_required")
        total, done = item.get("total", 0), item.get("done", 0)
        name = transfer_name(item) or tr("Preparing files…")
        peer = item.get("peer_name") or tr('paired computer')
        self.name.setText(tr("{name}\nFrom {peer}").format(name=name, peer=peer) if incoming else tr("{name}\nTo {peer}").format(name=name, peer=peer))
        labels = {"preparing": N_("Preparing"), "offered": N_("Waiting for acceptance"), "awaiting_accept": N_("Waiting for acceptance"),
                  "transferring": N_("Copying"), "paused": N_("Transfer paused. Reconnect the computers, then choose Resume if needed."), "complete": N_("Complete"),
                  "rejected": N_("Declined"), "cancelled": N_("Cancelled"), "error": N_("Could not copy")}
        status = tr(labels.get(state, state.replace("_", " ").capitalize()))
        if incoming and state == "awaiting_accept":
            status = tr("Preparing offer")
        send_status = send_status_text(state, peer, item.get("error", "")) if not incoming else ""
        status = send_status or status
        detail = tr("{status} · {done} of {total}").format(status=status, done=byte_count(done), total=byte_count(total))
        if state == "transferring":
            detail += f" · {byte_count(item.get('speed', 0))}/s"
        detail += clipboard_status_suffix(item)
        if state == "error" and not send_status:
            detail += "\n" + tr("Check the connection and destination folder, then send the files again.")
        if item.get("error") and not send_status:
            detail += "\n" + tr(item["error"])
        self.status.setText(detail)
        widgets.set_role(self.status, "note-fault" if state == "error" else "note")
        busy = state in ("preparing", "transferring") and not total
        self.progress.setRange(0, 0 if busy else 1000)
        self.progress.setValue(1000 if state == "complete" else max(0, min(1000, int(done * 1000 / total))) if total else 0)
        self.progress.setAccessibleDescription(detail)
        self.progress.setVisible(state in ("preparing", "transferring", "paused", "complete"))
        self.accept.setVisible(ready)
        self.accept.setEnabled(ready)
        self.cancel.setVisible(state in ("preparing", "offered", "awaiting_accept", "transferring", "paused")
                               and not (waiting and item.get("consent_required")))
        self.cancel.setText(tr("Decline" if waiting else "Cancel"))
        self.resume.setVisible(state == "paused")
        received = incoming and state == "complete" and bool(item.get("path"))
        self.reveal.setVisible(received)
        self.copy.setVisible(received)

    def _cancel_or_decline(self):
        if self.item["direction"] == "receive" and self.item["state"] == "offered":
            self.service.respond_to_offer(self.item["id"], False)
        else:
            self.service.cancel(self.item["id"])

    def show_in_folder(self):
        path = Path(self.item["path"])
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent)))

    def copy_for_paste(self):
        paths = self.item.get("paths") or [self.item["path"]]
        local = [Path(path) for path in paths]
        if local and all(path.exists() for path in local):
            copy_local_files(QApplication.clipboard(), local)
            self.copy_note.setText(tr("Files copied. Paste them in your file manager."))
        else:
            self.copy_note.setText(tr("These files are no longer in the save folder."))
        self.copy_note.show()


class FilesPage(QWidget):
    def __init__(self, service, current, save, default_destination, sandboxed=False, parent=None,
                 regular_files_only=None, phone_allowed=None, open_mobile=None):
        super().__init__(parent)
        self.service = service
        self.save = save
        self.regular_files_only = regular_files_only or (lambda _peer: False)
        self.phone_allowed = phone_allowed or (lambda: True)
        self.sandboxed = sandboxed
        self.default_destination = "" if sandboxed else default_destination
        self.destination = current.files_destination or self.default_destination
        self._peer_options = None
        self._peer_labels = {}
        self._rows = {}
        self._receive_requested = current.files_receive
        self._receive_exceptions = bool(getattr(current, "files_receive_peers", ()))
        self._maximum_saved = current.files_max_mib
        self._clipboard_paste_requested = bool(getattr(current, "clipboard_file_paste", False))
        self._clipboard_paste_max_saved = int(
            getattr(current, "clipboard_file_paste_max_mb", DEFAULT_CLIPBOARD_PASTE_MAX_MB)
            or DEFAULT_CLIPBOARD_PASTE_MAX_MB
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        send = widgets.Module(tr("Send"))
        self.send_module = send
        self.mobile_note = widgets.label(tr("Pair a phone once to enable sending to Pocket. Open Mobile."), "note", wrap=True)
        self.mobile_link = widgets.ActionButton(tr("Open Mobile"))
        self.mobile_link.setAccessibleDescription(self.mobile_note.text())
        self.mobile_link.clicked.connect(lambda: (open_mobile or (lambda: None))())
        self.mobile_note.hide()
        self.mobile_link.hide()
        if feature_flags.PHONE_FEATURES:
            send.body.addWidget(self.mobile_note)
            send.body.addWidget(self.mobile_link)
        send.adapt_to_width = self._adapt_send_actions
        self.peer = QComboBox()
        self.peer.setObjectName("files_peer")
        self.peer.setMinimumWidth(0)
        self.peer.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.peer.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.peer.setMinimumContentsLength(12)
        self.peer.setAccessibleName(tr('Destination computer'))
        self.peer.setPlaceholderText(tr('Choose a paired computer'))
        theme.keep_width_floor(self.peer, lambda: widgets.combo_caption_width(
            self.peer, (self.peer.placeholderText(),)))
        send.body.addWidget(self.peer)
        buttons = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        buttons.setSpacing(8)
        self.send_actions = buttons
        self.send_files = widgets.ActionButton(tr("Send files…"))
        self.send_folder = widgets.ActionButton(tr("Send folder…"))
        self.peer.currentIndexChanged.connect(self._target_changed)
        self.paste = widgets.ActionButton(tr("Send copied files"))
        for button in (self.send_files, self.send_folder, self.paste):
            button.setMinimumHeight(30)
            buttons.addWidget(button)
        # Side by side the buttons stay together at the leading edge (unstretched, a wide card spread
        # them in uneven gaps); stacked they keep the full width their labels need.
        buttons.addStretch(1)
        send.body.addLayout(buttons)
        self.send_note = plain_note(tr('Connect a paired computer or phone with file transfer support to send.')
                                    if self.phone_allowed() else
                                    tr('Connect a paired computer with file transfer support to send.'))
        send.body.addWidget(plain_note(tr("To send copied files, copy them in your file manager first.")))
        send.body.addWidget(self.send_note)
        self.send_files.clicked.connect(self.choose_files)
        self.send_folder.clicked.connect(self.choose_folder)
        self.paste.clicked.connect(self.paste_files)
        QApplication.clipboard().dataChanged.connect(self.refresh_clipboard)
        layout.addWidget(send)

        receive = widgets.Module(tr('Receive on this computer'))
        self.receive_module = receive
        self.receive = widgets.Switch(tr("Allow incoming file offers"))
        self.receive.setChecked(current.files_receive and bool(self.destination))
        self.receive.toggled.connect(self.receive_changed)
        receive.body.addWidget(self.receive)
        receive.body.addWidget(plain_note(tr("Accept file drops automatically and ask before saving other offers.")))
        self.receive_details = QWidget()
        details = QVBoxLayout(self.receive_details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(10)
        receive.body.addWidget(self.receive_details)
        self.clear_receive_exceptions = widgets.ActionButton(tr("Clear always-allowed computers"))
        self.clear_receive_exceptions.clicked.connect(self._clear_receive_exceptions)
        details.addWidget(self.clear_receive_exceptions)
        self.maximum = QSpinBox()
        self.maximum.setRange(1, 65536)
        self.maximum.setSuffix(tr(" MB"))
        self.maximum.setValue(current.files_max_mib)
        self.maximum.setAccessibleName(tr("Maximum transfer size in MB"))
        self.maximum.setKeyboardTracking(False)
        self.maximum.valueChanged.connect(self.maximum_changed)
        details.addWidget(widgets.FormRow(widgets.label(tr("Incoming size limit"), "key"), self.maximum,
            notes=(plain_note(tr("Set a limit of 1–65,536 MB per transfer, including copied files.")),)))
        self.clipboard_paste = widgets.Switch(tr("Stage copied files for paste"))
        self.clipboard_paste.setChecked(self._clipboard_paste_requested and bool(self.destination))
        self.clipboard_paste.toggled.connect(self.clipboard_paste_changed)
        details.addWidget(self.clipboard_paste)
        details.addWidget(plain_note(
            tr("Download small copied files so you can paste them here.")
        ))
        self.clipboard_paste_max = QSpinBox()
        self.clipboard_paste_max.setRange(1, 65536)
        self.clipboard_paste_max.setSuffix(tr(" MB"))
        self.clipboard_paste_max.setValue(self._clipboard_paste_max_saved)
        self.clipboard_paste_max.setAccessibleName(tr("Staging size limit (MB)"))
        self.clipboard_paste_max.setKeyboardTracking(False)
        self.clipboard_paste_max.valueChanged.connect(self.clipboard_paste_max_changed)
        details.addWidget(widgets.FormRow(widgets.label(tr("Staging size limit (MB)"), "key"), self.clipboard_paste_max,
            notes=(plain_note(tr("With staging on, the lower of the two limits applies.")),)))
        self.destination_note = _DestinationNote()
        receive.body.addWidget(self.destination_note)
        self.choose_destination = widgets.ActionButton(tr("Choose save folder…"))
        self.choose_destination.setMinimumHeight(30)
        self.choose_destination.clicked.connect(self.choose_receive_folder)
        receive.body.addWidget(self.choose_destination)
        self.receive_feedback = plain_note("", "note-fault")
        self.receive_feedback.hide()
        receive.body.addWidget(self.receive_feedback)
        layout.addWidget(receive)

        self.transfers = widgets.Module(tr("Transfers"))
        self.empty = plain_note(tr("Your sent and received files appear here."))
        self.transfers.body.addWidget(self.empty)
        layout.insertWidget(0, self.transfers)
        self.refresh_destination()
        self._target_changed()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt_send_actions(event.size().width())

    def _adapt_send_actions(self, width):
        buttons = (self.send_files, self.send_folder, self.paste)
        margins = self.send_module.body.contentsMargins()
        required = (sum(button.sizeHint().width() for button in buttons)
                    + 2 * self.send_actions.spacing() + margins.left() + margins.right())
        self.send_actions.setDirection(QBoxLayout.Direction.TopToBottom if width < required
                                       else QBoxLayout.Direction.LeftToRight)

    def change_setting(self, key, value):
        if not self.save(key, value):
            self.receive_feedback.setText(tr("The setting could not be saved. Check Readiness and try again."))
            self.receive_feedback.show()
            return False
        self.receive_feedback.hide()
        return True

    def refresh_destination(self):
        self.destination_note.setPlainText(tr("Save received files to {folder}.").format(folder=self.destination)
            if self.destination else tr("Choose a folder before receiving files."))
        self.destination_note.setToolTip(self.destination_note.toPlainText())
        self.receive.setEnabled(bool(self.destination))
        self.receive.setToolTip("" if self.destination else tr("Choose a destination folder first."))
        self.receive.blockSignals(True)
        self.receive.setChecked(self._receive_requested and bool(self.destination))
        self.receive.blockSignals(False)
        self.clear_receive_exceptions.setVisible(self._receive_exceptions)
        self.clipboard_paste.setEnabled(bool(self.destination))
        self.clipboard_paste.setToolTip("" if self.destination else tr("Choose a destination folder first."))
        self.clipboard_paste.blockSignals(True)
        self.clipboard_paste.setChecked(self._clipboard_paste_requested and bool(self.destination))
        self.clipboard_paste.blockSignals(False)
        self.clipboard_paste_max.setEnabled(bool(self.destination) and self._clipboard_paste_requested)
        self.clipboard_paste_max.setToolTip(
            tr("Choose a destination folder first.") if not self.destination else
            "" if self._clipboard_paste_requested else tr("Turn on staging to change this limit."))

    def reflect_settings(self, config):
        self.destination = config.files_destination or self.default_destination
        self._receive_requested = config.files_receive
        self._receive_exceptions = bool(getattr(config, "files_receive_peers", ()))
        self._maximum_saved = config.files_max_mib
        self._clipboard_paste_requested = bool(getattr(config, "clipboard_file_paste", False))
        self._clipboard_paste_max_saved = int(
            getattr(config, "clipboard_file_paste_max_mb", DEFAULT_CLIPBOARD_PASTE_MAX_MB)
            or DEFAULT_CLIPBOARD_PASTE_MAX_MB
        )
        self.maximum.blockSignals(True)
        self.maximum.setValue(self._maximum_saved)
        self.maximum.blockSignals(False)
        self.clipboard_paste_max.blockSignals(True)
        self.clipboard_paste_max.setValue(self._clipboard_paste_max_saved)
        self.clipboard_paste_max.blockSignals(False)
        self.refresh_destination()

    def receive_changed(self, enabled):
        if self.change_setting("files_receive", bool(enabled)):
            self._receive_requested = bool(enabled)
            if not enabled:
                self._receive_exceptions = False
        self.refresh_destination()

    def _clear_receive_exceptions(self):
        if self.change_setting("files_receive_peers", []):
            self._receive_exceptions = False
            self.refresh_destination()

    def maximum_changed(self, value):
        if self.change_setting("files_max_mib", value):
            self._maximum_saved = value
        else:
            self.maximum.blockSignals(True)
            self.maximum.setValue(self._maximum_saved)
            self.maximum.blockSignals(False)

    def clipboard_paste_changed(self, enabled):
        if self.change_setting("clipboard_file_paste", bool(enabled)):
            self._clipboard_paste_requested = bool(enabled)
        self.refresh_destination()

    def clipboard_paste_max_changed(self, value):
        if self.change_setting("clipboard_file_paste_max_mb", value):
            self._clipboard_paste_max_saved = value
        else:
            self.clipboard_paste_max.blockSignals(True)
            self.clipboard_paste_max.setValue(self._clipboard_paste_max_saved)
            self.clipboard_paste_max.blockSignals(False)

    def _choose_paths(self, title, affirmative, mode, *, directory=""):
        dialog = QFileDialog(self, title, directory)
        dialog.setFileMode(mode)
        if mode == QFileDialog.FileMode.Directory:
            dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        dialog.setLabelText(QFileDialog.DialogLabel.Accept, affirmative)
        return dialog.selectedFiles() if dialog.exec() else []

    def choose_receive_folder(self):
        paths = self._choose_paths(tr("Choose where to save files"), tr("Choose folder"),
                                   QFileDialog.FileMode.Directory, directory=self.destination)
        if paths and self.change_setting("files_destination", paths[0]):
            self.destination = paths[0]
            self.refresh_destination()

    def choose_files(self):
        if self._phone_target() and not self.phone_allowed():
            self.mobile_link.setFocus()
            return
        title = tr("Send files to {computer}").format(computer=self.peer.currentText()) if self.peer.currentData() else tr("Send files")
        self.offer(self._choose_paths(title, tr("Send"), QFileDialog.FileMode.ExistingFiles))

    def choose_folder(self):
        if self._phone_target():
            return
        title = tr("Send folder to {computer}").format(computer=self.peer.currentText()) if self.peer.currentData() else tr("Send folder")
        self.offer(self._choose_paths(title, tr("Send folder"), QFileDialog.FileMode.Directory))

    def paste_files(self):
        self.offer(local_clipboard_paths(QApplication.clipboard()))

    def offer(self, paths):
        peer = self.peer.currentData()
        if not paths:
            return
        if not peer:
            self.send_note.setText(tr("Choose a connected computer before sending files."))
            return
        if self._phone_target() and not self.phone_allowed():
            self.send_note.setText(tr("Pair a phone once to enable this. Open Mobile."))
            return
        try:
            self.service.offer(bytes.fromhex(peer), paths,
                               regular_files_only=self.regular_files_only(peer))
        except (OSError, ValueError, RuntimeError) as exc:
            self.send_note.setText(tr("Could not send files. Check the connection and try again.") + "\n" + tr(str(exc)))
            widgets.set_role(self.send_note, "note-fault")

    def refresh_clipboard(self):
        self.paste.setEnabled(bool(self.peer.currentData()) and (not self._phone_target() or self.phone_allowed())
                              and bool(local_clipboard_paths(QApplication.clipboard())))

    def _target_changed(self):
        selected = bool(self.peer.currentData())
        can_send = selected and (not self._phone_target() or self.phone_allowed())
        self.send_files.setEnabled(can_send)
        widgets.set_role(self.send_files, "primary" if can_send else "")
        self.send_folder.setEnabled(selected and not self._phone_target())
        self.send_folder.setToolTip(tr("Send files, or zip folders first.") if self._phone_target() else "")
        self.refresh_clipboard()

    def refresh(self, peers, *, private_labels=None):
        self.mobile_note.hide()
        self.mobile_link.hide()
        options = tuple(peers)
        if private_labels is None:
            self._peer_labels.update(options)
        if options != self._peer_options:
            chosen = self.peer.currentData()
            self.peer.clear()
            for peer, label in options:
                self.peer.addItem(label, peer)
            index = self.peer.findData(chosen)
            # With a placeholder set, Qt leaves a filled menu unselected; keep choosing the first.
            self.peer.setCurrentIndex(index if index >= 0 else 0 if options else -1)
            self._peer_options = options
            widgets.set_role(self.send_note, "note")
            self.send_note.setText(tr("Files are copied over your encrypted paired connection.") if options else
                                   tr('Connect a paired computer or phone with file transfer support to send.')
                                   if self.phone_allowed() else
                                   tr('Connect a paired computer with file transfer support to send.'))
        if not options:
            self.send_note.setText(tr('Connect a paired computer or phone with file transfer support to send.')
                                   if self.phone_allowed() else
                                   tr('Connect a paired computer with file transfer support to send.'))
        enabled = bool(options)
        self.peer.setEnabled(enabled)
        self._target_changed()
        items = sorted(self.service.snapshot()[::-1], key=lambda item: (
            item.get("direction") == "receive" and item.get("state") in ("offered", "awaiting_accept")
        ), reverse=True)
        remembered = {peer for peer, _label in options} | {item.get("peer") for item in items}
        self._peer_labels = {peer: label for peer, label in self._peer_labels.items() if peer in remembered}
        labels = self._peer_labels if private_labels is None else private_labels
        self.empty.setVisible(not items)
        for index, item in enumerate(items):
            ident = item["id"]
            if ident not in self._rows:
                row = TransferRow(self.service)
                self._rows[ident] = row
            # The index is read first, as Qt's own implicit move would; detaching lets PySide drop
            # the row's old layout item instead of keeping a wrapper Qt deleted.
            self.transfers.body.insertWidget(self.transfers.body.indexOf(self.empty) + 1 + index,
                                             widgets.detach_widget(self._rows[ident]))
            self._rows[ident].refresh({**item, "peer_name": labels.get(item.get("peer"), tr('paired computer'))})
        current = {item["id"] for item in items}
        for ident in self._rows.keys() - current:
            row = widgets.detach_widget(self._rows.pop(ident))
            row.hide()
            row.deleteLater()

    def _phone_target(self):
        peer = self.peer.currentData()
        return bool(peer and self.regular_files_only(peer))
