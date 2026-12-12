"""Collapsed secondary controls for the Features inspectors."""

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

import tokens

from core.i18n import tr
import theme


class _Details(QWidget):
    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.ChildAdded, QEvent.Type.ChildRemoved,
                            QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.ShowToParent,
                            QEvent.Type.HideToParent):
            if not self.pending:
                self.pending = True
                QTimer.singleShot(0, self.reconcile)
        return super().eventFilter(watched, event)

    def reconcile(self):
        from feature_ledger import row_controls
        from shiboken6 import isValid

        self.pending = False
        # A queued layout callback can outlive the native widgets during teardown.
        if not all(isValid(widget) for widget in (self, self.content, self.toggle)):
            return
        populated = any(child.isVisibleTo(self.content) for child in self.content.findChildren(QWidget))
        single = len(row_controls(self.content)) == 1
        inline = self.content.parentWidget() is self
        if single != inline:
            import widgets
            widgets.detach_widget(self.content)
            if single:
                self.content.setParent(self)
                self.layout().addWidget(self.content)
            else:
                self.content_home.addWidget(self.content)
                self.grouped_row.set_open(False)
        self.grouped_row.setVisible(populated and not single)
        self.toggle.setVisible(populated and not single)
        self.content.setVisible(populated and (single or self.toggle.isChecked()))
        for child in self.content.findChildren(QWidget):
            child.installEventFilter(self)


def details(title):
    """Accept display text already translated by the caller, including formatted titles."""
    from grouped_settings import DisclosureRow

    view = _Details()
    view.pending = False
    view.setProperty("ledger_control_group", True)
    view.setProperty("vernier", "plain")
    layout = QVBoxLayout(view)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    content = QWidget()
    content.setProperty("vernier", "plain")
    body = QVBoxLayout(content)
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(8)
    row = DisclosureRow(title, content)
    toggle = row.button
    layout.addWidget(row)
    content.hide()
    view.toggle = toggle
    view.content = content
    view.grouped_row = row
    view.content_home = content.parentWidget().layout()
    content.installEventFilter(view)
    def reveal(opened):
        content.setVisible(opened)
        if not opened:
            import widgets
            for recorder_type in (widgets.InputRecorder, widgets.JumpKeyRecorder):
                for recorder in content.findChildren(recorder_type):
                    recorder.cancel()
        parent = view.parentWidget()
        while parent is not None:
            if hasattr(parent, "schedule_fit"):
                getattr(parent, "shown_changed", parent.schedule_fit)()
                break
            parent = parent.parentWidget()
    toggle.toggled.connect(reveal)
    QTimer.singleShot(0, view.reconcile)
    return view, body


def fold_notes(module, protected=()):
    body = getattr(module, "body", None)
    if body is None:
        return
    notes = [body.itemAt(index).widget() for index in range(body.count())]
    protected = tuple(protected) + tuple(vars(module).values())
    notes = [note for note in notes if isinstance(note, QLabel)
             and note.wordWrap() and note.text()
             and note.fontMetrics().boundingRect(QRect(0, 0, int(tokens.READING_WIDTH), 10000),
                 Qt.TextFlag.TextWordWrap, note.text()).height() > 2 * note.fontMetrics().lineSpacing()
             and note.property("vernier") in ("note", "note-quiet")
             and not any(note is value for value in protected)]
    if not notes:
        return
    view, extra = details(tr("How it works"))
    for note in notes:
        body.removeWidget(note)
        extra.addWidget(note)
    body.addWidget(view)
