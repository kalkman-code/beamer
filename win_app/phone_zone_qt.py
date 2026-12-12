"""Windows-only, local Qt destination for deliberate file drops to paired phones."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QListWidget,
                               QPushButton, QVBoxLayout, QWidget)

from core import alpha as core_alpha
from core import phone_zone
from core.file_transfer import is_link
from core.i18n import N_, tr
from core.popup import popup_height
import peers_view
import theme
import widgets
from widget_screen import widget_screen


def displays(session_ids=None, session_refs=None):
    return describe_displays(QApplication.screens(), QApplication.primaryScreen(), session_ids, session_refs)


def describe_displays(screens, primary, session_ids=None, session_refs=None):
    result = []
    rows = []
    for screen in screens:
        parts = [screen.manufacturer() or "", screen.model() or "", screen.serialNumber() or ""]
        serial = parts[2]
        ident = None
        if serial:
            key = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
            ident = "qt:" + hashlib.sha256(key.encode("utf-8")).hexdigest()
        rows.append((screen, ident))
    counts = {}
    for _screen, ident in rows:
        if ident:
            counts[ident] = counts.get(ident, 0) + 1
    session_ids = session_ids if session_ids is not None else {}
    session_refs = session_refs if session_refs is not None else {}
    active_session_keys = {id(screen) for screen, ident in rows
                           if not ident or counts.get(ident) != 1}
    for key in set(session_ids) - active_session_keys:
        session_ids.pop(key, None)
    for key in set(session_refs) - active_session_keys:
        session_refs.pop(key, None)
    for screen, ident in rows:
        if not ident or counts.get(ident) != 1:
            session_refs[id(screen)] = screen
            ident = session_ids.setdefault(id(screen), "session:" + uuid.uuid4().hex)
            name = tr(N_("This session {id}")).format(id=ident[-4:])
        else:
            name = screen.name() or screen.model() or tr('Screen')
        rect = screen.availableGeometry()
        result.append({"id": "primary" if screen is primary else ident, "hardware_id": ident,
                       "name": name if screen is not primary else N_('Primary screen'),
                       "rect": (rect.x(), rect.y(), rect.width(), rect.height()),
                       "primary": screen is primary})
    return result


def local_regular_paths(mime_data):
    urls = list(mime_data.urls())
    if not urls or any(not url.isLocalFile() for url in urls):
        return []
    paths = [os.path.normpath(url.toLocalFile()) for url in urls]
    if not paths or any(not _regular_file(path) for path in paths):
        return []
    return paths


def _regular_file(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not is_link(info)


class DropTarget(QWidget):
    def __init__(self, adapter):
        super().__init__(adapter.app, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.adapter = adapter
        self.setObjectName("phone_zone_drop_target")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowOpacity(0.01)
        self.setAcceptDrops(True)
        self.setProperty("vernier", "module")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        self.label = QLabel(core_alpha.titled(tr("Phone zone")), self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        self.label.setMinimumWidth(0)
        self.label.setMaximumWidth(420)
        layout.addWidget(self.label)

    @theme.qt_override
    def dragEnterEvent(self, event):
        paths = local_regular_paths(event.mimeData())
        if not paths or not event.possibleActions() & Qt.DropAction.CopyAction or not self.adapter.allowed():
            reason = self.adapter.allowed(explain=True) if paths else ""
            self.adapter.reject_drag(event, paths,
                                     (reason or tr(N_("Files cannot be sent while input is in use. Drop the files again.")))
                                     if paths and not self.adapter.allowed() else tr(N_("Send files, or zip folders first.")))
            return
        decision = self.adapter.controller.enter(paths)
        if decision.get("state") == "refused":
            self.adapter.reject_drag(event, paths, decision.get("text", ""))
            return
        self.adapter.owns_drag = True
        self.adapter.feedback = True
        self.adapter.paths = paths
        self.adapter.paint_decision(decision)
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    @theme.qt_override
    def dragMoveEvent(self, event):
        paths = local_regular_paths(event.mimeData())
        decision = self.adapter.controller.enter(paths) if paths and self.adapter.allowed() else {
            "state": "refused",
            "text": (self.adapter.allowed(explain=True)
                     or "Files cannot be sent while input is in use. Drop the files again."),
        }
        if (self.adapter.owns_drag and decision.get("state") == "candidate"
                and event.possibleActions() & Qt.DropAction.CopyAction):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            self.adapter.reject_drag(event, paths, decision.get("text", "Send files, or zip folders first."))
            event.ignore()

    @theme.qt_override
    def dragLeaveEvent(self, event):
        self.adapter.controller.leave()
        self.adapter.clear_drag()

    @theme.qt_override
    def dropEvent(self, event):
        paths = local_regular_paths(event.mimeData())
        if not self.adapter.owns_drag or not paths or not self.adapter.allowed() or not (
                event.possibleActions() & Qt.DropAction.CopyAction):
            event.ignore()
            self.adapter.controller.leave()
            self.adapter.clear_drag()
            return
        decision = self.adapter.controller.drop(paths)
        self.adapter.clear_drag(keep_decision=decision.get("state") in ("choose", "sent"))
        if decision.get("state") not in ("choose", "sent"):
            self.adapter.reject_drag(event, paths, decision.get("text", "Send files, or zip folders first."))
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.adapter.handle(decision)


class RecipientChooser(QDialog):
    def __init__(self, adapter, decision, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.adapter = adapter
        self.decision = decision
        self.setObjectName("phone_zone_recipient_chooser")
        self.setWindowTitle(core_alpha.titled(tr("Send to phone")))
        self.setMinimumWidth(260)
        self.setMaximumWidth(360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        title = widgets.label(tr("Send to phone"), "key")
        layout.addWidget(title)
        self.rows = QListWidget(self)
        self.rows.setObjectName("phone_zone_recipients")
        self.rows.setAccessibleName(tr("Paired phones"))
        self.rows.setWordWrap(True)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        peers = decision.get("peers", [])
        for peer in peers:
            status = tr(peer.get("state") or ("Connected" if peer.get("connected") else "Offline"))
            peer_id = peer.get("id", b"")
            label = tr("{name} · {platform} · {status}").format(
                name=peer.get("name") or tr("Phone"), platform=peers_view.platform_name(peer),
                status=status)
            # Qt-created items avoid Shiboken re-entering a Python item wrapper's destructor.
            self.rows.addItem(label)
            item = self.rows.item(self.rows.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, peer.get("id"))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled if not peer.get("eligible") else item.flags())
        self.rows.currentRowChanged.connect(self._selection_changed)
        layout.addWidget(self.rows)
        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel = QPushButton(tr("Cancel"), self)
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.send = QPushButton(tr("Send"), self)
        self.send.setProperty("vernier", "primary")
        self.send.setEnabled(False)
        self.send.clicked.connect(self._send)
        actions.addWidget(self.send)
        layout.addLayout(actions)
        self.rows.setFocus()

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        screen = widget_screen(self)
        available = screen.availableGeometry()
        self.rows.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.layout().activate()
        self.rows.doItemsLayout()
        heights = [self.rows.visualItemRect(self.rows.item(row)).height()
                   for row in range(self.rows.count())]
        # Hidden lists defer viewport resizing; measure after show, without a scrollbar narrowing rows that fit.
        chrome = self.height() - self.rows.viewport().height()
        self.setFixedHeight(popup_height(heights, available.height(), chrome))
        self.rows.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.layout().activate()
        self.move(min(max(self.x(), available.left()), available.right() - self.width() + 1),
                  min(max(self.y(), available.top()), available.bottom() - self.height() + 1))

    def refresh_peers(self, peers):
        selected = self.rows.currentItem().data(Qt.ItemDataRole.UserRole) if self.rows.currentItem() else None
        current = {peer.get("id"): peer for peer in peers}
        for index in range(self.rows.count()):
            item = self.rows.item(index)
            peer = current.get(item.data(Qt.ItemDataRole.UserRole))
            if peer is None:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                continue
            status = tr(peer.get("state") or ("Connected" if peer.get("connected") else "Offline"))
            item.setText(tr("{name} · {platform} · {status}").format(
                name=peer.get("name") or tr("Phone"), platform=peers_view.platform_name(peer),
                status=status))
            flags = item.flags()
            item.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if peer.get("eligible") else flags & ~Qt.ItemFlag.ItemIsEnabled)
        if selected is not None:
            for index in range(self.rows.count()):
                if self.rows.item(index).data(Qt.ItemDataRole.UserRole) == selected:
                    self.rows.setCurrentRow(index)
                    break
        self._selection_changed(self.rows.currentRow())

    def _selection_changed(self, row):
        item = self.rows.item(row) if row >= 0 else None
        self.send.setEnabled(item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled))

    def _send(self):
        item = self.rows.currentItem()
        if item is None:
            return
        self.adapter.handle(self.adapter.controller.choose(item.data(Qt.ItemDataRole.UserRole)))
        self.accept()


class PhoneZoneQt(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.paths = []
        self.owns_drag = False
        self.armed = False
        self.feedback = False
        self.target = DropTarget(self)
        self.chooser = None
        self.receipt_label = None
        self._session_ids = app._phone_zone_session_ids
        self._session_refs = app._phone_zone_session_screen_refs
        self.controller = phone_zone.Controller(
            app._phone_zone_offer, app._phone_zone_peers, allowed=self.allowed,
            capacity=app._phone_zone_capacity,
        )

    def allowed(self, *, explain=False):
        if not self.app._mobile_unlocked() or not self.app.phone_zone_config().get("enabled"):
            return tr(N_("Files cannot be sent while input is in use. Drop the files again.")) if explain else False
        return self.app._phone_zone_allowed(explain=explain)

    def _inside(self, x, y, rect):
        left, top, width, height = rect
        dx = max(left - x, 0, x - (left + width))
        dy = max(top - y, 0, y - (top + height))
        return dx <= 48 and dy <= 48

    def tick(self, button_down, pointer):
        config = self.app.phone_zone_config()
        if not config.get("enabled") or not self.allowed():
            self.controller.cancel_candidate()
            chooser, self.chooser = self.chooser, None
            if chooser is not None:
                chooser.close()
            self.paths = []
            self.disarm()
            return False
        decision = self.controller.tick()
        if self.chooser is not None and self.chooser.isVisible():
            if decision.get("state") != "choose":
                self.chooser.close()
                self.chooser = None
                self.paths = []
            else:
                self.chooser.refresh_peers(decision.get("peers", []))
        if self.chooser is not None and self.chooser.isVisible():
            self.armed = False
            return False
        if not button_down:
            if not button_down and self.feedback and not self.owns_drag:
                self.feedback = False
                self.target.hide()
            self.disarm()
            return False
        rows = displays(self._session_ids, self._session_refs)
        try:
            x, y, width, height = phone_zone.geometry(config, rows)
            x, y, width, height = (round(value) for value in (x, y, width, height))
        except (TypeError, ValueError, KeyError):
            self.disarm()
            return False
        if not self._inside(pointer.x(), pointer.y(), (x, y, width, height)):
            self.armed = False
            if not self.owns_drag:
                self.target.hide()
            return False
        self.armed = True
        self.target.setGeometry(x, y, width, height)
        self.target.label.setMaximumWidth(max(0, width - 24))
        if not self.feedback:
            self.target.setWindowOpacity(0.01)
        self.target.show()
        return True

    def reject_drag(self, event, paths, text=""):
        self.controller.leave()
        self.paths = []
        self.owns_drag = False
        self.feedback = True
        self.target.label.setText(core_alpha.titled(tr(text or "Send files, or zip folders first.")))
        self.target.label.setMaximumWidth(max(0, self.target.width() - 24))
        self.target.setStyleSheet(f"QWidget#phone_zone_drop_target {{ border: 2px solid {theme.colour('fault')}; background: {theme.colour('panel')}; }}")
        self.target.setWindowOpacity(1.0)
        self.target.show()
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.ignore()

    def paint_decision(self, decision):
        self.target.label.setText(core_alpha.titled(tr(decision.get("text") or "Phone zone")))
        self.target.label.setMaximumWidth(max(0, self.target.width() - 24))
        self.target.setStyleSheet(f"QWidget#phone_zone_drop_target {{ border: 2px solid {theme.colour('signal')}; background: {theme.colour('panel')}; }}")
        self.target.setWindowOpacity(1.0)

    def clear_drag(self, keep_decision=False):
        self.owns_drag = False
        self.armed = False
        self.feedback = False
        self.paths = []
        self.target.hide()
        if not keep_decision:
            self.controller.leave()

    def disarm(self):
        self.controller.leave()
        self.clear_drag()

    def handle(self, decision):
        state = decision.get("state")
        if state == "choose":
            self.chooser = RecipientChooser(self, decision, parent=self.app)
            chooser = self.chooser
            def finished(_result):
                if self.chooser is chooser:
                    self.chooser = None
                chooser.deleteLater()
            chooser.finished.connect(finished)
            self.chooser.rejected.connect(self._cancel_chooser)
            target = self.target.geometry()
            screen = QApplication.screenAt(target.center()) or QApplication.primaryScreen()
            self.chooser.setScreen(screen)
            self.chooser.adjustSize()
            available = screen.availableGeometry()
            x = min(max(target.center().x() - self.chooser.width() // 2, available.left()),
                    available.right() - self.chooser.width() + 1)
            y = target.bottom() + 8
            if y + self.chooser.height() > available.bottom() + 1:
                y = target.top() - self.chooser.height() - 8
            y = min(max(y, available.top()), available.bottom() - self.chooser.height() + 1)
            self.chooser.move(x, y)
            self.chooser.show()
        elif state in ("refused", "sent"):
            self.app._phone_zone_receipt(decision)
            self.show_receipt()

    def show_receipt(self):
        if not self.receipt_label:
            self.receipt_label = QLabel(core_alpha.titled(tr("Transfers shows transfer progress.")))
            self.receipt_label.setObjectName("phone_zone_receipt")
            self.receipt_label.setWordWrap(True)
            self.receipt_label.setMaximumWidth(360)
            self.receipt_label.setMinimumWidth(0)
            self.receipt_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.receipt_label.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.receipt_label.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                                              Qt.WindowType.WindowDoesNotAcceptFocus)
            self.receipt_label.setStyleSheet(f"QLabel {{ color: {theme.colour('ink')}; background: {theme.colour('panel')}; border: 1px solid {theme.colour('rule')}; padding: 6px 10px; }}")
        self.receipt_label.adjustSize()
        target = self.target.geometry()
        screen = QApplication.screenAt(target.center()) or QApplication.primaryScreen()
        available = screen.availableGeometry()
        x = min(max(target.x(), available.left()), available.right() - self.receipt_label.width() + 1)
        y = min(max(target.y(), available.top()), available.bottom() - self.receipt_label.height() + 1)
        self.receipt_label.move(x, y)
        self.receipt_label.show()
        QTimer.singleShot(2000, self.receipt_label.hide)

    def close(self):
        self.controller.cancel_candidate()
        if self.chooser is not None:
            self.chooser.close()
        self.target.close()
        if self.receipt_label:
            self.receipt_label.close()

    def _cancel_chooser(self):
        self.controller.cancel_candidate()
        self.chooser = None
