"""Local enrolment and complete parent policy editing, shared by Windows and Linux."""

import json

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from core import node_mode, ways
from core.i18n import N_, tr
from core.node_editor_model import CHOICES, LABELS, EditorDraft, words
import theme


class NodeEditor(QDialog):
    def __init__(self, session, parent=None, *, parent_only=False):
        super().__init__(parent)
        self.draft = EditorDraft(session)
        self.setWindowTitle(tr('Node settings'))
        self.setMinimumSize(640, 560)
        self.resize(760, 720)
        self.controls = {}
        self._consent_identity = None
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(24, 24, 24, 24)
        self.body.setSpacing(12)
        self._label(N_('Node settings'), heading=True)
        self._label(N_('Manage a paired computer. Pairing alone never grants management.') if parent_only else
                    N_('Manage a paired computer, or accept its offer here. Pairing alone never grants management.'))
        self.peers = QComboBox()
        self.peers.setAccessibleName(tr('Computer for Node settings'))
        self.peers.addItem(tr('Choose a paired computer'), None)
        self.body.addWidget(self.peers)
        self.status = self._label('')
        self.form = QFormLayout()
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.body.addLayout(self.form)
        self._label(N_('Local permissions'), heading=True)
        self._label(N_('These are requirements. They cannot grant permission on the other computer.'))
        self.permissions = {}
        for permission in sorted(node_mode.PERMISSIONS):
            box = QCheckBox(tr(words(permission)))
            self.permissions[permission] = box
            self.body.addWidget(box)
        self._label(N_('Required displays'), heading=True)
        self.display_list = QListWidget()
        self.display_list.setAccessibleName(tr('Required displays'))
        self.display_list.setMaximumHeight(100)
        self.body.addWidget(self.display_list)
        self._label(N_('Outgoing routes'), heading=True)
        self.routes = QListWidget()
        self.routes.setAccessibleName(tr('Outgoing routes'))
        self.routes.setMaximumHeight(120)
        self.body.addWidget(self.routes)
        self.remove_route = QPushButton(tr(N_('Remove selected route')))
        self.remove_route.clicked.connect(self._remove_route)
        self.body.addWidget(self.remove_route)
        self.target_peer = QComboBox()
        self.target_peer.setAccessibleName(tr('Route destination'))
        self.target_display = QComboBox()
        self.target_display.setAccessibleName(tr('Route source display'))
        self.target_side = QComboBox()
        self.target_side.setAccessibleName(tr('Route side'))
        for side in ways.EDGES:
            self.target_side.addItem(tr(words(side)), side)
        route_form = QFormLayout()
        route_form.addRow(tr('Destination'), self.target_peer)
        route_form.addRow(tr('Source display'), self.target_display)
        route_form.addRow(tr('Side'), self.target_side)
        self.body.addLayout(route_form)
        self.methods = self._checks(('edge', 'part', 'corner', 'shortcut'), N_('Route ways'))
        self.parts = self._checks(ways.PARTS, N_('Edge parts'))
        self.corner = QComboBox()
        self.corner.setAccessibleName(tr('Route corner'))
        for corner in ways.CORNERS:
            self.corner.addItem(tr(words(corner)), corner)
        self.body.addWidget(self.corner)
        self.add_route = QPushButton(tr(N_('Add route')))
        self.add_route.clicked.connect(self._add_route)
        self.body.addWidget(self.add_route)
        if not parent_only:
            self._label(N_('Enrolment stops Full Beamer here. Node control becomes available at the next local start.'))
        self.consent = QCheckBox(tr(N_('I approve this computer, these settings and this local action')))
        self.consent.toggled.connect(self._consent_changed)
        self.body.addWidget(self.consent)
        self.actions = {}
        for key, title in (('manage', N_('Manage selected computer')), ('accept', N_('Accept parent offer locally')),
                           ('apply', N_('Send complete policy revision')), ('release', N_('Stop managing selected computer'))):
            if parent_only and key == 'accept':
                continue
            button = QPushButton(tr(title))
            button.setMinimumHeight(32)
            button.clicked.connect(lambda _=False, action=key: self._perform(action))
            self.actions[key] = button
            self.body.addWidget(button)
        self.feedback = self._label('')
        self.body.addStretch()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        close = QPushButton(tr('Close'))
        close.clicked.connect(self.close)
        outer.addWidget(close)
        self.peers.currentIndexChanged.connect(self._select)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.setInterval(1000)
        self.refresh()

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        self._sync_refresh_timer()

    @theme.qt_override
    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    @theme.qt_override
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_refresh_timer()

    def _sync_refresh_timer(self):
        if self.isVisible() and not self.isMinimized():
            self.refresh()
            self.timer.start()
        else:
            self.timer.stop()

    def _label(self, text, heading=False):
        label = QLabel(tr(text))
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if heading:
            font = label.font()
            font.setBold(True)
            font.setPointSizeF(font.pointSizeF() + 3)
            label.setFont(font)
        self.body.addWidget(label)
        return label

    def _checks(self, names, label):
        self._label(label)
        row = QHBoxLayout()
        boxes = {}
        for name in names:
            boxes[name] = QCheckBox(tr(words(name)))
            row.addWidget(boxes[name])
        self.body.addLayout(row)
        return boxes

    @staticmethod
    def _refresh_choices(menu, choices):
        if [(menu.itemData(index), menu.itemText(index)) for index in range(menu.count())] == choices:
            return
        selected = menu.currentData()
        with QSignalBlocker(menu):
            menu.clear()
            for identity, title in choices:
                menu.addItem(title, identity)
            menu.setCurrentIndex(max(0, menu.findData(selected)))

    def _select(self):
        self.consent.setChecked(False)
        peer = self.peers.currentData()
        if not peer:
            self.draft.peer_id = None
            self.refresh()
            return
        try:
            policy = self.draft.select(peer)
            while self.form.rowCount():
                self.form.removeRow(0)
            self.controls = {}
            for key, value in policy['values'].items():
                if isinstance(value, bool):
                    control = QCheckBox(tr('On'))
                    control.setChecked(value)
                elif key in CHOICES and value in CHOICES[key]:
                    control = QComboBox()
                    for choice in CHOICES[key]:
                        control.addItem(tr(words(choice)), choice)
                    control.setCurrentIndex(control.findData(value))
                elif type(value) in (int, float):
                    control = QSpinBox() if type(value) is int else QDoubleSpinBox()
                    control.setRange(0, 100000)
                    if isinstance(control, QDoubleSpinBox):
                        control.setDecimals(4)
                    control.setValue(value)
                else:
                    control = QLineEdit(json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, dict)
                                        else ', '.join(value) if isinstance(value, list) else str(value))
                control.setAccessibleName(tr(LABELS.get(key, words(key))))
                self.form.addRow(tr(LABELS.get(key, words(key))), control)
                self.controls[key] = control
            for name, box in self.permissions.items():
                box.setChecked(name in policy['permissions'])
            self._displays()
            self._routes()
            editable = self.draft.offer() is None
            for control in [*self.controls.values(), *self.permissions.values(), self.display_list,
                            self.target_peer, self.target_display, self.target_side, self.corner,
                            *self.methods.values(), *self.parts.values(), self.remove_route]:
                control.setEnabled(editable)
            self.add_route.setEnabled(editable and bool(self.target_display.count() and self.target_peer.count()))
            self.feedback.clear()
        except (ValueError, OSError) as exc:
            self.feedback.setText(str(exc))
        self.refresh()

    def _displays(self):
        self.display_list.clear()
        self.target_display.clear()
        displays = self.draft.displays()
        for identity, name in self.draft.required_displays():
            self.display_list.addItem(name)
            item = self.display_list.item(self.display_list.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, identity)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if identity in self.draft.policy['displays'] else Qt.CheckState.Unchecked)
        for identity, name in displays:
            self.target_display.addItem(name, identity)
        self._refresh_choices(self.target_peer, self.draft.target_peers())
        self.add_route.setEnabled(bool(displays and self.target_peer.count()))
        self.add_route.setToolTip('' if displays else tr('Reconnect the selected computer to report its physical displays.'))

    def _routes(self):
        titles = [title for _, title in self.draft.route_choices()]
        if titles == [self.routes.item(index).text() for index in range(self.routes.count())]:
            return
        selected = self.routes.currentRow()
        self.routes.clear()
        self.routes.addItems(titles)
        self.routes.setCurrentRow(selected if selected < len(titles) else -1)

    def _add_route(self):
        try:
            self.draft.add_target(self.target_peer.currentData(), self.target_display.currentData(),
                self.target_side.currentData(), [name for name, box in self.methods.items() if box.isChecked()],
                [name for name, box in self.parts.items() if box.isChecked()], self.corner.currentData())
            self.consent.setChecked(False)
            self._routes()
            self.feedback.clear()
        except ValueError as exc:
            self.feedback.setText(str(exc))

    def _remove_route(self):
        row = self.routes.currentRow()
        if row >= 0:
            self.draft.policy['targets'].pop(row)
            self.consent.setChecked(False)
            self._routes()

    def _consent_changed(self, checked):
        self._consent_identity = self.draft.selection_identity() if checked else None

    def _read_policy(self):
        for key, control in self.controls.items():
            if isinstance(control, QCheckBox):
                value = control.isChecked()
            elif isinstance(control, QComboBox):
                value = control.currentData()
            elif isinstance(control, (QSpinBox, QDoubleSpinBox)):
                value = control.value()
            else:
                value = control.text().strip()
                if isinstance(self.draft.policy['values'][key], list):
                    value = [part.strip() for part in value.split(',') if part.strip()]
                elif isinstance(self.draft.policy['values'][key], dict):
                    value = json.loads(value)
                    json.dumps(value, allow_nan=False)
            self.draft.set_value(key, value)
        self.draft.policy['permissions'] = [name for name, box in self.permissions.items() if box.isChecked()]
        self.draft.policy['displays'] = [self.display_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.display_list.count())
            if self.display_list.item(index).checkState() == Qt.CheckState.Checked]

    def _perform(self, action):
        try:
            if action in ('manage', 'apply'):
                self._read_policy()
            self.draft.perform(action, consent=self.consent.isChecked(), identity=self._consent_identity)
            self.consent.setChecked(False)
            self.feedback.setText(tr('Saved locally. The revision becomes active only after acknowledgement.'))
            self.refresh()
        except (ValueError, OSError) as exc:
            self.feedback.setText(str(exc))

    def refresh(self):
        try:
            self.draft.refresh()
            self._refresh_choices(self.peers, [(None, tr('Choose a paired computer')), *self.draft.peer_choices()])
            if self.draft.policy is not None:
                self._refresh_choices(self.target_peer, self.draft.target_peers())
                self._routes()
            self.status.setText(tr(self.draft.status()))
            child, offer, peer = self.draft.child(), self.draft.offer(), self.draft.peer()
            full = self.draft.view.get('role') == 'full'
            self.actions['manage'].setEnabled(bool(full and peer and not child and not offer and peer.get('online')))
            if 'accept' in self.actions:
                self.actions['accept'].setEnabled(bool(full and offer))
            self.actions['apply'].setEnabled(bool(child and child.get('status') == 'active'))
            self.actions['release'].setEnabled(bool(child))
        except (ValueError, OSError) as exc:
            self.feedback.setText(str(exc))
