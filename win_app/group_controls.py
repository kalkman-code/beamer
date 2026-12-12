"""Group enrolment controls for the existing Machines module."""

from PySide6.QtCore import QRect, QSize
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLayout, QLineEdit, QVBoxLayout, QWidget
from core import display_identity
from core.i18n import N_, tr
import widgets
import theme


class ActionBar(QLayout):
    """Wrap whole actions while keeping the final destructive action trailing."""

    def __init__(self, parent):
        super().__init__(parent)
        self.items = []
        widgets.dispose_layout_items_on_destroy(self, self.items)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(8)

    @theme.qt_override
    def addItem(self, item):
        self.items.append(item)

    @theme.qt_override
    def count(self):
        return len(self.items)

    @theme.qt_override
    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    @theme.qt_override
    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    @theme.qt_override
    def hasHeightForWidth(self):
        return True

    @theme.qt_override
    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    @theme.qt_override
    def minimumSize(self):
        return QSize(max((item.minimumSize().width() for item in self.items), default=0), 30)

    @theme.qt_override
    def sizeHint(self):
        return QSize(sum(item.sizeHint().width() for item in self.items) + self.spacing() * 3, 30)

    @theme.qt_override
    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        x, y, height = rect.x(), rect.y(), 0
        for index, item in enumerate(self.items):
            width = min(rect.width(), item.sizeHint().width())
            needed = item.widget().heightForWidth(width)
            if x > rect.x() and x + width > rect.right() + 1:
                x, y, height = rect.x(), y + height + self.spacing(), 0
            if index == len(self.items) - 1:
                x = rect.right() + 1 - width
            if apply:
                item.setGeometry(QRect(x, y, width, needed))
            x += width + self.spacing()
            height = max(height, needed)
        return y - rect.y() + height


class GroupControls(QWidget):
    def __init__(self, runtime, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self.hide_addresses = False
        self.shown = lambda text: text
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(widgets.with_alpha(widgets.label(tr("Groups"), "body"), "overview-groups"))
        self.note = widgets.label(tr("Pair once, then join the group. Each new pair needs approval on both devices. Clipboard and files stay off."), "note", wrap=True)
        layout.addWidget(self.note)
        self.form = QWidget()
        self.form.setProperty("vernier", "plain")
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        layout.addWidget(self.form)
        self.name = QLineEdit()
        self.name.setPlaceholderText(tr("Group name"))
        self.name.setAccessibleName(tr("New group name"))
        self.name.setMaxLength(48)
        new_group = QHBoxLayout()
        new_group.setSpacing(8)
        new_group.addWidget(self.name, 1)
        self.create = self._button(new_group, N_("Create group"), self._create)
        form.addLayout(new_group)
        self.group, self.member, self.target = QComboBox(), QComboBox(), QComboBox()
        for caption, choice, placeholder in ((N_("Group to manage"), self.group, tr("Choose a group")),
                                             (N_("Member computer"), self.member, tr('Choose a computer')),
                                             (N_('Introduce to'), self.target, tr('Choose a computer'))):
            choice.setMinimumWidth(196)
            # Room for the translated placeholder, never for the widest entry: group names run to
            # 48 characters and would push the selector past a narrow column; long entries elide.
            choice.setMinimumContentsLength(max(12, len(placeholder)))
            choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            choice.setAccessibleName(tr(caption))
            # Held at its 12-character size, a translated choice clipped even full screen
            # ("Membro novo ou existente"); it now grows to its longest item when the row has room,
            # up to the 320 px menu cap (widgets.CHOICE_CAP).
            widgets.cap_choice_to_contents(choice, 196)
            row = QHBoxLayout()
            row.setSpacing(12)
            row.addWidget(widgets.label(tr(caption), "note", wrap=True), 1)
            # The caption stops at the reading width; this takes the rest, so every choice keeps
            # the row's trailing edge on a wide card.
            row.addStretch(1)
            row.addWidget(choice, 100)
            form.addLayout(row)
        self.forward = widgets.Switch(tr('Let the member computer control the other computer'))
        self.reverse = widgets.Switch(tr('Let the other computer control the member computer'))
        self.forward.setChecked(True)
        form.addWidget(self.forward)
        form.addWidget(self.reverse)
        self.join_note = widgets.label(tr('These directions apply to all group computers when adding a member, or to the chosen computer when introducing one.'), "note", wrap=True)
        form.addWidget(self.join_note)
        footer = QWidget()
        footer.setProperty("vernier", "plain")
        self.action_bar = ActionBar(footer)
        self.actions = [self._button(self.action_bar, title, action) for title, action in (
            (N_("Add member to group"), self._offer), (N_('Introduce to one computer'), self._introduce),
            (N_("Restore group links"), self._restore), (N_("Remove member"), self._remove))]
        self.actions[0].setProperty("vernier", "live")
        self.actions[-1].setProperty("vernier", "destructive")
        self.restore = self.actions[2]
        self.restore_note = widgets.label(tr("Pair again with one trusted computer. Group links return with their previous input permissions. Missing permission records stay off. Clipboard, files and crossing positions are not restored."), "note", wrap=True)
        form.addWidget(self.restore_note)
        self.confirm = self._button(form, N_("Confirm removal from group"), self._confirm_remove)
        self.confirm.hide()
        self._removal = None
        self.summary = widgets.label("", "note", wrap=True)
        form.addWidget(self.summary)
        self.pending = QVBoxLayout()
        form.addLayout(self.pending)
        form.addWidget(footer)
        self.feedback = widgets.label("", "note", wrap=True)
        layout.addWidget(self.feedback)
        self.group.currentIndexChanged.connect(lambda _: self.refresh(force=True))
        self._key = None
        self.refresh()

    def _button(self, layout, title, callback):
        button = widgets.ActionButton(tr(title))
        button.setProperty("vernier", "small")
        button.clicked.connect(lambda _: callback())
        layout.addWidget(button)
        return button

    def _call(self, method, *arguments, **choices):
        try:
            self.runtime.call(method, *arguments, **choices)
            self.feedback.setText(tr('Request saved. Offline computers remain pending.'))
        except Exception:
            self.feedback.setText(tr('Request could not be completed. Check the selected computers and try again.'))
        self.refresh(force=True)

    def _create(self):
        if not self.name.text().strip():
            self.feedback.setText(tr("Enter a group name of 1 to 48 characters."))
            return
        self._call("create_group", self.name.text().strip())

    def _offer(self):
        if not self._available(self.member.currentData()):
            return
        self._call("join_group", self.group.currentData(), self.member.currentData(),
                   forward=self.forward.isChecked(), reverse=self.reverse.isChecked())

    def _available(self, peer):
        choices = self.runtime.view().get("peers", []) if self.runtime is not None else []
        if not any(item["id"] == peer and item.get("available") is True for item in choices):
            self.feedback.setText(tr('Group enrolment is unavailable on this connection. Connect the computer and update Beamer on both computers.'))
            return False
        return True

    def _introduce(self):
        self._call("introduce", self.group.currentData(), self.member.currentData(), self.target.currentData(),
                   forward=self.forward.isChecked(), reverse=self.reverse.isChecked())

    def _restore(self):
        if self._available(self.member.currentData()):
            self._call("restore_member", self.group.currentData(), self.member.currentData())

    def _remove(self):
        if not self.group.currentData() or not self.member.currentData():
            self.feedback.setText(tr("Choose a group and member first."))
            return
        self._removal = (self.group.currentData(), self.member.currentData())
        self.confirm.setText(tr("Confirm removal of {name} from {group}").format(
            name=self.member.currentText(), group=self.group.currentText()))
        self.confirm.show()
        self.feedback.setText(tr('Offline computers remain pending until they acknowledge the removal.'))

    def _confirm_remove(self):
        if self._removal is not None:
            self._call("remove", *self._removal)
        self._removal = None
        self.confirm.hide()

    @staticmethod
    def _choices(widget, choices):
        value = widget.currentData()
        widget.blockSignals(True)
        widget.clear()
        for key, text in choices:
            widget.addItem(text, key)
        widget.setCurrentIndex(max(0, widget.findData(value)))
        widget.blockSignals(False)

    def refresh(self, force=False):
        view = self.runtime.view() if self.runtime is not None else {"enabled": False, "reason": tr("Groups unavailable.")}
        key = (repr(view), self.hide_addresses)
        if self._key == key and not force:
            return
        self._key = key
        self.form.setVisible(view.get("enabled", False))
        if not view.get("enabled", False):
            self.note.setText(tr(view.get("reason") or N_("Groups unavailable.")))
            return
        self.note.setText(tr("Pair once, then join the group. Each new pair needs approval on both devices. Clipboard and files stay off."))
        groups = [dict(item, name=self.shown(item["name"])) for item in view.get("groups", [])]
        self._choices(self.group, [("", tr("Choose a group"))] + [(item["id"], item["name"]) for item in groups])
        group = next((item for item in groups if item["id"] == self.group.currentData()), {})
        members = [item for item in group.get("members", []) if item["id"] != view.get("self_id")]
        known = {item["id"]: item for item in members + view.get("peers", [])
                 if item["id"] != view.get("self_id")}
        labels = {ident: (tr("Computer {number}").format(number=index) if self.hide_addresses else item["name"])
                  for index, (ident, item) in enumerate(known.items(), 2)}
        self._choices(self.member, [("", tr('Choose a computer'))] + [(ident, labels[ident] +
            (tr(" — update or unavailable") if item.get("available") is False else "")) for ident, item in known.items()])
        self._choices(self.target, [("", tr('Choose a computer'))] + [(item["id"], labels[item["id"]]) for item in members
            if item.get("platform") not in ("ios", "android")])
        if self._removal is not None and (self._removal[0] != group.get("id") or self._removal[1] not in labels):
            self._removal = None
            self.confirm.hide()
        elif self._removal is not None:
            self.confirm.setText(tr("Confirm removal of {name} from {group}").format(
                name=labels.get(self._removal[1], tr("Another computer")), group=self.group.currentText()))
        self.summary.setText("\n".join(tr("{name}: {members} members; {pending} removals pending").format(
            name=item["name"], members=len(item.get("members", [])), pending=item.get("pending_removals", 0)) +
            (tr("; {count} group links need a paired route").format(count=item['pending_reconnections'])
             if item.get('pending_reconnections') else "") for item in groups))
        while self.pending.count():
            widget = widgets.take_widget(self.pending)
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        pending = view.get("pending", [])
        names = [item.get("name") for item in known.values()] + [item.get("name") for item in pending]
        for request in pending:
            name = tr("Another computer") if self.hide_addresses else request.get("name", "")
            detail = display_identity.redact(self.shown(request.get("detail", "")), self.hide_addresses, names)
            self.pending.addWidget(widgets.label(tr("{group} — {name}: {detail}").format(
                group=self.shown(request.get("group", "")), name=name, detail=detail), "note", wrap=True))
            actions = ((N_("Retry this request"), "retry"), (N_("Cancel pending request"), "reject")) if request.get("kind") == "progress" else (
                (N_("Approve this request"), "approve"), (N_("Refuse this request"), "reject"))
            for title, method in actions:
                self._button(self.pending, title, lambda method=method, ident=request["id"]: self._call(method, ident))
