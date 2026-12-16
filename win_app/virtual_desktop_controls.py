"""Native Crossing controls for local display actions, outside shared machine profiles."""

import uuid
import getpass
import sys
import time

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QLineEdit, QPushButton, QSpinBox, QWidget

from core import display_identity, peerlist, protocol, virtual_desktops, ways, shell_targets, server_ssh, local_actions
import shell_windows
from core.i18n import N_, tr
import widgets
import theme
from feature_details import details, fold_notes

EDGE_NAMES = {"left": N_("Left"), "right": N_("Right"), "top": N_("Top"), "bottom": N_("Bottom")}
ACTION_NAMES = {"next": N_("Next desktop"), "previous": N_("Previous desktop"),
                "desktop": N_("Go to desktop"),
                "wrap": N_("Wrap to opposite edge"), "escape": N_("Fullscreen escape"),
                "shell": N_("Shell window"), "ssh": N_("Open SSH terminal")}


class DisplayPreview(QWidget):
    def __init__(self):
        super().__init__()
        self.row = None
        self.setAccessibleName(tr('Selected screen edge and arrival at the opposite edge'))

    def refresh(self):
        shown = self.row is not None and self.row["shape"] != "hotkey"
        self.setMinimumHeight(125 if shown else 0)
        self.setVisible(shown)
        if shown:
            self.update()
        else:
            # A hidden preview is skipped by the layout and otherwise keeps
            # its previous bounds over the caption when the action changes.
            self.resize(0, 0)

    @theme.qt_override
    def paintEvent(self, event):
        row = self.row
        if row is None or row["shape"] == "hotkey":
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(20, 14, max(20, self.width()-40), self.height()-28)
        painter.setPen(QPen(QColor(theme.colour("edge")), 1))
        painter.drawRect(frame)
        painter.setPen(QPen(QColor(theme.colour("signal")), 4))
        if row["shape"] == "rectangle":
            x, y, width, height = row["rect"]
            painter.drawRect(QRectF(frame.x()+x*frame.width(), frame.y()+y*frame.height(),
                                    width*frame.width(), height*frame.height()))
            return
        low, high = row.get("span", [0, 1])
        edge = row["edge"]
        if row["shape"] == "corner":
            end = row["corner"].split("_")[0 if edge in ("left", "right") else 1]
            low, high = (0, .2) if end in ("top", "left") else (.8, 1)
        def segment(side):
            if side in ("left", "right"):
                x = frame.left() if side == "left" else frame.right()
                painter.drawLine(int(x), int(frame.top()+low*frame.height()), int(x), int(frame.top()+high*frame.height()))
            else:
                y = frame.top() if side == "top" else frame.bottom()
                painter.drawLine(int(frame.left()+low*frame.width()), int(y), int(frame.left()+high*frame.width()), int(y))
        segment(edge)
        if row["action"] == "wrap" or (row["shape"] == "edge" and
                row["action"] in ("next", "previous") and not row.get("peer")):
            painter.setPen(QPen(QColor(theme.colour("ink_2")), 4))
            segment({"left": "right", "right": "left", "top": "bottom", "bottom": "top"}[edge])


class LocalActionsModule(widgets.Module):
    def __init__(self, app, config):
        super().__init__(tr("Desktops and wrap-around"), alpha="crossing-local-actions")
        self.app = app
        self.platform = "linux" if sys.platform.startswith("linux") else "windows"
        self.config = virtual_desktops.normalise(config, platform=self.platform)
        self.selection = self.combo(N_("Desktop action assignment"), [("", N_("New assignment"))])
        self.display = self.combo(N_('Trigger screen'), [])
        self.action = self.combo(N_("Desktop action"), [("", N_("Nothing")), ("next", N_("Next desktop")),
                                                  ("previous", N_("Previous desktop")), ("wrap", N_("Wrap to opposite edge")),
                                                  ("desktop", N_("Go to desktop")), ("escape", N_("Fullscreen escape")),
                                                  ("ssh", N_("Open SSH terminal"))])
        self.ordinary_actions = [(self.action.itemData(index), self.action.itemText(index))
                                 for index in range(self.action.count())]
        # The target is the SSH action's main choice, so it sits with the action, not in Zone details.
        self.ssh_peer_row = self._add_combo_row(N_("SSH target"), [("", N_("Other…"))])
        self.ssh_peer = self.ssh_peer_row.control
        self.ssh_entry = QLineEdit()
        self.ssh_entry.setMinimumWidth(260)
        self.ssh_entry.setPlaceholderText(tr("Alias or user@host:port"))
        self.ssh_entry.setAccessibleName(tr("SSH alias or address"))
        self.ssh_entry_row = widgets.FormRow(widgets.label(tr("SSH address"), "key"), self.ssh_entry)
        self.body.addWidget(self.ssh_entry_row)
        self.ssh_user = QLineEdit(getpass.getuser())
        self.ssh_user.setMinimumWidth(260)
        self.ssh_user.setToolTip(tr("Enter the account name here when your SSH address does not include one."))
        self.ssh_user.setAccessibleName(tr("SSH user"))
        self.ssh_user_row = widgets.FormRow(widgets.label(tr("SSH user"), "key"), self.ssh_user)
        self.body.addWidget(self.ssh_user_row)
        self.ssh_status = widgets.label("", "note", wrap=True)
        self.body.addWidget(self.ssh_status)
        self.ssh_targets = {}
        self.enabled = widgets.Switch(tr("Enable this action"))
        self.body.addWidget(self.enabled)
        main_body = self.body
        zone, self.body = details(tr("Where or how this action starts"))
        main_body.addWidget(zone)
        self.desktop = self.number(N_("Desktop number"), 1, 16, 1)
        self.destination = self.combo(N_("Computer whose desktop changes"), [("", N_("This computer"))])
        self.edge = self.combo(N_("Side"), [("left", N_("Left")), ("right", N_("Right")), ("top", N_("Top")), ("bottom", N_("Bottom"))])
        self.start = self.number(N_("Start of edge (%)"), 0, 99, 0)
        self.end = self.number(N_("End of edge (%)"), 1, 100, 100)
        self.start.setToolTip(tr("Measure from the left on a horizontal edge or from the top on a vertical edge."))
        self.end.setToolTip(tr("Measure from the left or top. The end must come after the start."))
        self.continuation = self.combo(N_("After the verified last desktop"), [("", N_("Stay here"))])
        self.body.addWidget(widgets.label(tr('Push through an edge to switch desktop and continue from the opposite edge of the same screen. Crossing to another computer requires verified endpoint detection, which is not yet available here.'), "note", wrap=True))
        self.shape = self.combo(N_("Trigger zone"), [("edge", N_("Edge stretch")), ("corner", N_("Corner")),
                                                   ("rectangle", N_("Rectangle")), ("hotkey", N_("Shortcut"))])
        self.hotkey = widgets.JumpKeyRecorder(self.record_hotkey, on_arm=self.recording)
        self.body.addWidget(widgets.FormRow(widgets.label(tr("Trigger shortcut"), "key"), self.hotkey))
        self.corner = self.combo(N_("Corner"), [("top_left", N_("Top left")), ("top_right", N_("Top right")),
                                               ("bottom_left", N_("Bottom left")), ("bottom_right", N_("Bottom right"))])
        self.rect_fields = [self.number(label, low, high, value) for label, low, high, value in (
            (N_("Rectangle left (%)"), 0, 99, 0), (N_("Rectangle top (%)"), 0, 99, 0),
            (N_("Rectangle width (%)"), 1, 100, 10), (N_("Rectangle height (%)"), 1, 100, 10))]
        self.target = self.combo(N_("Desktop for fullscreen escape"), [("normal", N_("Configured normal desktop")), ("previous", N_("Previous desktop")), ("next", N_("Next desktop"))])
        self.checked_target = widgets.Switch(tr("I checked this escape target is a normal desktop"))
        self.checked_target.toggled.connect(self.check_target)
        self.body.addWidget(self.checked_target)
        self.excluded = QLineEdit(", ".join(self.config["excluded_apps"]))
        self.excluded.setAccessibleName(tr("Fullscreen escape excluded apps, separated by commas"))
        self.permissions_module = widgets.Module(tr("Desktop action permissions"))
        self.permissions_module.body.addWidget(widgets.FormRow(widgets.label(tr("Apps excluded from fullscreen escape"), "key"), self.excluded))
        save_excluded = widgets.ActionButton(tr("Save excluded apps"))
        save_excluded.clicked.connect(self.persist)
        self.permissions_module.body.addWidget(save_excluded)
        self.body.addWidget(widgets.label(tr("Escape changes desktop without toggling fullscreen. An exclusive game may minimise or change its presentation when focus leaves. Detection is limited; unknown fullscreen state never activates escape."), "note", wrap=True))
        self.body = main_body
        self.preview = widgets.label("", "note", wrap=True)
        self.drawing = DisplayPreview()
        self.body.addWidget(self.drawing)
        self.body.addWidget(self.preview)
        self.status = widgets.label("", "note", wrap=True)
        self.body.addWidget(self.status)
        self.apply = widgets.ActionButton(tr("Save desktop action assignment"))
        self.apply.clicked.connect(self.save_assignment)
        self.body.addWidget(self.apply)
        self.clear = widgets.ActionButton(tr("Remove this assignment"))
        self.clear.clicked.connect(self.clear_assignment)
        self.body.addWidget(self.clear)
        self.shortcuts_module = widgets.Module(tr("Set and check system desktop shortcuts"))
        self.body = self.shortcuts_module.body
        self.accept_remote = widgets.Switch(tr("Allow paired computers to switch this computer’s desktop"))
        self.accept_remote.setChecked(self.config["accept_remote"])
        self.accept_remote.toggled.connect(self.set_accept_remote)
        self.permissions_module.body.insertWidget(0, self.accept_remote)
        self.recorders = {}
        for direction, title in (("previous", N_("Previous")), ("next", N_("Next")), ("normal", N_("Normal"))):
            shortcut, shortcut_body = details(tr("{direction} desktop shortcut").format(direction=tr(title)))
            self.body.addWidget(shortcut)
            recorder = widgets.JumpKeyRecorder(lambda value, key=direction: self.record(key, value),
                                               on_arm=self.recording)
            recorder._names = {"ctrl": "Ctrl", "cmd": "Win", "alt": "Alt", "shift": "Shift"}
            recorder.set_value(self.config["shortcuts"][direction])
            recorder.setAccessibleName(tr("{direction} desktop shortcut").format(direction=tr(title)))
            self.recorders[direction] = recorder
            shortcut_body.addWidget(recorder)
            if direction == "normal":
                shortcut_body.addWidget(widgets.label(
                    tr("Record the system shortcut for a regular desktop used by fullscreen escape."), "note", wrap=True))
            check = widgets.ActionButton(tr("Test shortcut"))
            check.setAccessibleName(tr("Check {direction} shortcut").format(direction=tr(title).lower()))
            check.setToolTip(tr("Sends the recorded shortcut now and may switch your desktop."))
            check.clicked.connect(lambda _checked=False, key=direction: self.check_shortcut(key))
            check.setEnabled(not app.local_action_backend.parts.WAYLAND)
            shortcut_body.addWidget(check)
        self.reset = widgets.ActionButton(tr("Reset system desktop shortcuts"))
        self.reset.setAccessibleName(tr("Reset system desktop shortcuts"))
        self.reset.clicked.connect(self.reset_shortcuts)
        self.body.addWidget(self.reset)
        shortcuts_body = self.body
        numbered, self.body = details(tr("Numbered desktop shortcuts"))
        shortcuts_body.addWidget(numbered)
        self.numbered_slot = self.number(N_("Desktop number to configure"), 1, 16, 1)
        self.numbered_recorder = widgets.JumpKeyRecorder(self.record_numbered, on_arm=self.recording)
        self.numbered_recorder._names = {"ctrl": "Ctrl", "cmd": "Win", "alt": "Alt", "shift": "Shift"}
        self.body.addWidget(widgets.FormRow(widgets.label(tr("OS shortcut"), "key"), self.numbered_recorder))
        self.numbered_checked = widgets.Switch(tr("I checked this shortcut switches to the selected desktop"))
        self.numbered_checked.toggled.connect(self.set_numbered_checked)
        self.body.addWidget(self.numbered_checked)
        self.numbered_check_button = widgets.ActionButton("")
        self.numbered_check_button.setToolTip(tr("Sends the recorded shortcut now and may switch your desktop."))
        self.numbered_check_button.clicked.connect(self.check_numbered)
        self.body.addWidget(self.numbered_check_button)
        self.numbered_slot.valueChanged.connect(self.load_numbered)
        self.load_numbered()
        self.body = shortcuts_body
        setup = (N_("Create another workspace first. X11 uses the window manager's desktop state where available. Record your desktop's configured shortcuts.")
                 if self.platform == "linux" else N_("Create another desktop in Task View first. Keyboard tools, gaming modes and administrator windows can block shortcuts."))
        self.body.addWidget(widgets.label(tr(setup) + " " + tr('Check that the shortcut reaches the selected desktop. Other pointer-wrapping apps can interfere.'), "note", wrap=True))
        self.shortcuts_status = widgets.label("", "note", wrap=True)
        self.body.addWidget(self.shortcuts_status)
        self.body = main_body
        fold_notes(self.shortcuts_module)
        self.selection.currentIndexChanged.connect(self.load_assignment)
        for control in (self.action, self.edge, self.display, self.shape, self.corner, self.target,
                        self.destination, self.continuation, self.ssh_peer):
            control.currentIndexChanged.connect(self.reflect)
        self.ssh_entry.textChanged.connect(self.reflect)
        self.ssh_user.textChanged.connect(self.reflect)
        for control in (self.start, self.end, self.desktop, *self.rect_fields):
            control.valueChanged.connect(self.reflect)
        self.refresh_peers()
        self.refresh_displays()
        self.refresh_shell_choices()
        self.refresh_assignments()

    def refresh_shell_choices(self):
        self.shell_checked_at = time.monotonic()
        windows = shell_windows.windows(wayland=self.app.local_action_backend.parts.WAYLAND)
        selected = getattr(self, 'shell_targets', {}).get(self.action.currentData())
        held = [{'action': 'shell', 'shell': selected}] if selected else []
        self.shell_targets, rows = shell_targets.choices(windows, self.config['actions'] + held)
        self.available_shells = {key for key, _title, available in rows if available}
        wanted = self.action.currentData()
        self.action.blockSignals(True)
        self.action.clear()
        for value, label in self.ordinary_actions:
            self.action.addItem(label, value)
        for key, title, available in rows:
            self.action.addItem(tr('Shell window: {title}').format(title=title) +
                                ('' if available else tr(' — unavailable')), key)
        self.action.setCurrentIndex(max(0, self.action.findData(wanted)))
        self.action.blockSignals(False)

    def combo(self, title, choices):
        return self._add_combo_row(title, choices).control

    def _add_combo_row(self, title, choices):
        control = QComboBox()
        control.setMinimumWidth(0)
        control.setMinimumContentsLength(12)
        control.setMaximumWidth(320)
        control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for value, label in choices:
            control.addItem(tr(label), value)
        control.setAccessibleName(tr(title))
        row = widgets.FormRow(widgets.label(tr(title), "key"), control)
        self.body.addWidget(row)
        return row

    def number(self, title, low, high, value):
        control = QSpinBox()
        control.setRange(low, high)
        control.setValue(value)
        control.setAccessibleName(tr(title))
        self.body.addWidget(widgets.FormRow(widgets.label(tr(title), "key"), control))
        return control

    def refresh_displays(self):
        wanted = self.display.currentData()
        self.display.blockSignals(True)
        self.display.clear()
        try:
            displays = self.app.local_action_backend.displays()
        except Exception:
            displays = {}
        self.display_aliases = local_actions.display_aliases(displays)
        choices = ((key, rect) for key, rect in displays.items() if key not in self.display_aliases)
        for index, (key, rect) in enumerate(choices, 1):
            self.display.addItem(tr('Screen {number} · {width} × {height}').format(number=index, width=rect.width, height=rect.height), key)
        for key in dict.fromkeys(row["display"] for row in self.config["actions"]):
            if key not in displays:
                self.display.addItem(tr('Disconnected screen · {id}').format(id=key[-8:]), key)
        found = self.display.findData(self.display_aliases.get(wanted, wanted))
        if found >= 0:
            self.display.setCurrentIndex(found)
        self.display.blockSignals(False)
        self.reflect()

    def refresh_peers(self):
        if time.monotonic() - getattr(self, 'shell_checked_at', 0) > 1:
            self.refresh_shell_choices()
        wanted = self.destination.currentData()
        self.destination.blockSignals(True)
        self.destination.clear()
        self.destination.addItem(tr("This computer"), "")
        hide = getattr(self.app, "_hide_addresses", lambda: False)()
        entries = self.app.sender._entries
        self.ssh_entry.setEchoMode(QLineEdit.EchoMode.Password if hide else QLineEdit.EchoMode.Normal)
        for entry in entries:
            peer = entry.get("id")
            if protocol.read_id(peer) is not None and entry.get("in_use", True) is True and entry.get("port") != 0:
                name = (peerlist.label_for(entries, peer_id=peer, hide=True) if hide else entry.get("name"))
                self.destination.addItem(name or tr("an unknown computer"), peer)
        self.destination.setCurrentIndex(max(0, self.destination.findData(wanted)))
        self.destination.blockSignals(False)
        selected_ssh = self.ssh_peer.currentData()
        self.ssh_peer.blockSignals(True)
        self.ssh_peer.clear()
        self.ssh_peer.addItem(tr("Other…"), "")
        self.ssh_targets = {}
        for entry in entries:
            peer = entry.get("id")
            host = entry.get("host", "")
            if (protocol.read_id(peer) is not None and host and entry.get("in_use", True) is True
                    and entry.get("port", 0) != 0 and entry.get("platform") in ("macos", "windows", "linux")):
                name, address = display_identity.present(
                    entry.get("name") or tr("Computer"), host, hide=hide,
                    neutral=peerlist.label_for(entries, peer_id=peer, hide=True))
                self.ssh_peer.addItem(" · ".join(filter(None, (name, address))), peer)
                self.ssh_targets[peer] = {"host": host, "user": getpass.getuser(), "port": 22, "peer": peer}
        self.ssh_peer.setCurrentIndex(max(0, self.ssh_peer.findData(selected_ssh)))
        self.ssh_peer.blockSignals(False)

    def ssh_target(self):
        """The edited SSH target, or None; a paired peer's address with the typed user."""
        peer = self.ssh_peer.currentData()
        try:
            if peer:
                base = self.ssh_targets.get(peer)
                return server_ssh.normalise_target(dict(base, user=self.ssh_user.text().strip())) if base else None
            return server_ssh.parse_entry(self.ssh_entry.text(), self.ssh_user.text())
        except server_ssh.SSHError:
            return None

    def refresh_continuations(self):
        wanted = self.continuation.currentData()
        self.continuation.blockSignals(True)
        self.continuation.clear()
        self.continuation.addItem(tr("Stay here"), "")
        if (self.action.currentData() in ("next", "previous") and self.shape.currentData() == "edge"
                and not self.destination.currentData()
                and self.display.currentData()):
            displays = self.app.local_action_backend.displays()
            rect = displays.get(self.display.currentData())
            if rect is not None:
                candidate = dict(display=self.display.currentData(), shape="edge", edge=self.edge.currentData(),
                                 span=[self.start.value()/100, self.end.value()/100])
                for contact in self.app.local_action_backend.machine_zones(displays):
                    if (contact["display"] == candidate["display"] and contact.get("peer")
                            and virtual_desktops._overlap(candidate, contact, rect)):
                        name = getattr(self.app, "_shown", lambda text: text)(contact.get("name") or tr("paired computer"))
                        self.continuation.addItem(tr("Cross to {machine}").format(machine=name),
                                                  contact["peer"])
        self.continuation.setCurrentIndex(max(0, self.continuation.findData(wanted)))
        self.continuation.setEnabled(False)
        self.continuation.blockSignals(False)

    def navigation_state(self):
        choices = ('selection', 'display', 'action', 'shape', 'edge', 'corner', 'target', 'destination', 'ssh_peer', 'continuation')
        numbers = ('start', 'end', 'desktop', 'numbered_slot')
        return dict(choices={key: getattr(self, key).currentData() for key in choices},
                    numbers={key: getattr(self, key).value() for key in numbers},
                    rect=[field.value() for field in self.rect_fields],
                    enabled=self.enabled.isChecked(), checked=self.checked_target.isChecked(), hotkey=self.hotkey.value,
                    fields={key: getattr(self, key).text() for key in ('ssh_entry', 'ssh_user')})

    def restore_navigation_state(self, state):
        controls = [getattr(self, key) for key in (*state['choices'], *state['numbers'], *state['fields'])]
        controls += [*self.rect_fields, self.enabled, self.checked_target]
        blocked = [control.blockSignals(True) for control in controls]
        try:
            for key, value in state['choices'].items():
                control = getattr(self, key)
                control.setCurrentIndex(max(0, control.findData(value)))
            for key, value in state['numbers'].items():
                getattr(self, key).setValue(value)
            for field, value in zip(self.rect_fields, state['rect']):
                field.setValue(value)
            for key, value in state['fields'].items():
                getattr(self, key).setText(value)
            self.enabled.setChecked(state['enabled'])
            self.checked_target.setChecked(state['checked'])
            self.hotkey.set_value(state['hotkey'])
            self.refresh_continuations()
            self.continuation.setCurrentIndex(max(0, self.continuation.findData(state['choices']['continuation'])))
        finally:
            for control, previous in zip(controls, blocked):
                control.blockSignals(previous)
        self.load_numbered()
        self.reflect()

    def refresh_assignments(self, selected=""):
        self.selection.blockSignals(True)
        self.selection.clear()
        self.selection.addItem(tr("New assignment"), "")
        for row in self.config["actions"]:
            label = tr("{side} · {action}{state}").format(side=tr("Shortcut") if row["shape"] == "hotkey" else tr(EDGE_NAMES[row["edge"]]) if "edge" in row else tr("Rectangle"),
                action=tr(ACTION_NAMES[row["action"]]), state=tr(" · inactive conflict") if row.get("conflict") else "")
            self.selection.addItem(label, row["id"])
        self.selection.setCurrentIndex(max(0, self.selection.findData(selected)))
        self.selection.blockSignals(False)
        self.load_assignment()

    def load_assignment(self):
        row = next((row for row in self.config["actions"] if row["id"] == self.selection.currentData()), None)
        if row is not None:
            action = shell_targets.option(row['shell']) if row['action'] == 'shell' else row['action']
            display = self.display_aliases.get(row["display"], row["display"])
            for control, value in ((self.display, display), (self.action, action),
                                   (self.edge, row.get("edge", "left")), (self.shape, row["shape"]),
                                   (self.corner, row.get("corner", "top_left")), (self.target, row.get("target", "normal")),
                                   (self.destination, row.get("peer", ""))):
                control.setCurrentIndex(max(0, control.findData(value)))
            target = row.get("ssh", {})
            self.ssh_peer.setCurrentIndex(max(0, self.ssh_peer.findData(target.get("peer", ""))))
            self.ssh_user.setText(target.get("user", getpass.getuser()))
            self.ssh_entry.setText(target.get("alias", "") if "alias" in target else
                                   server_ssh.format_entry(target) if target else "")
            self.start.setValue(round(row.get("span", [0, 1])[0]*100))
            self.end.setValue(round(row.get("span", [0, 1])[1]*100))
            self.desktop.setValue(row.get("desktop", 1))
            self.hotkey.set_value(row.get("hotkey", ""))
            self.refresh_continuations()
            self.continuation.setCurrentIndex(max(0, self.continuation.findData(row.get("continuation", ""))))
            self.enabled.setChecked(row["enabled"])
            for control, value in zip(self.rect_fields, row.get("rect", [0, 0, .1, .1])):
                control.setValue(round(value*100))
        else:
            self.action.setCurrentIndex(0)
            self.enabled.setChecked(False)
            self.destination.setCurrentIndex(0)
            self.ssh_peer.setCurrentIndex(0)
            self.ssh_entry.clear()
            self.ssh_user.setText(getpass.getuser())
            self.hotkey.set_value("")
        self.reflect()

    def reflect(self):
        if not hasattr(self, "status"):
            return
        if self.action.currentData() in getattr(self, 'shell_targets', {}):
            self.destination.blockSignals(True)
            self.destination.setCurrentIndex(0)
            self.destination.blockSignals(False)
        escape = self.action.currentData() == "escape"
        unsupported = self.app.local_action_backend.parts.WAYLAND
        hotkey = self.shape.currentData() == "hotkey"
        self.shape.setEnabled(self.action.currentData() not in ("", "wrap") and not unsupported)
        self.corner.setEnabled(self.shape.currentData() == "corner" and not unsupported)
        for control in (self.target, self.checked_target, *self.rect_fields):
            control.setEnabled(escape and not hotkey and not unsupported)
        self.desktop.setEnabled(self.action.currentData() == "desktop" and not unsupported)
        self.destination.setEnabled(self.action.currentData() in ("next", "previous", "desktop") and not unsupported)
        ssh = self.action.currentData() == "ssh"
        rectangle_index = self.shape.findData("rectangle")
        if rectangle_index >= 0:
            self.shape.model().item(rectangle_index).setEnabled(not ssh)
            if ssh and self.shape.currentData() == "rectangle":
                self.shape.setCurrentIndex(max(0, self.shape.findData("edge")))
        self.ssh_peer_row.setVisible(ssh)
        self.ssh_entry_row.setVisible(ssh and not bool(self.ssh_peer.currentData()))
        # A paired peer supplies the address; "Other…" takes an alias or user@host:port instead.
        self.ssh_user_row.setVisible(ssh and bool(self.ssh_peer.currentData()))
        self.ssh_status.setVisible(ssh)
        for control in (self.ssh_peer, self.ssh_entry, self.ssh_user):
            control.setEnabled(ssh and not unsupported)
        if ssh:
            try:
                target = self.ssh_target()
                status = server_ssh.known_host(target) if target else "new"
                self.ssh_status.setText(tr("Known host") if status == "known" else
                                        tr("SSH alias: ssh resolves it from your SSH config") if status == "alias" else
                                        tr("First connection: ssh will ask you to check the host key"))
            except server_ssh.SSHError:
                self.ssh_status.setText("")
        self.hotkey.setEnabled(hotkey and not unsupported)
        for control in (self.edge, self.start, self.end):
            control.setEnabled(not hotkey and not unsupported)
        self.refresh_continuations()
        self.accept_remote.setEnabled(not unsupported)
        self.numbered_slot.setEnabled(not unsupported and self.platform == "windows")
        self.numbered_recorder.setEnabled(not unsupported and self.platform == "windows")
        self.numbered_checked.setEnabled(self._numbered_markable(self.numbered_recorder.value))
        self.numbered_check_button.setEnabled(not unsupported and self.platform == "windows")
        for recorder in self.recorders.values():
            recorder.setEnabled(not unsupported)
        self.reset.setEnabled(not unsupported)
        self.apply.setEnabled(not unsupported and bool(self.display.currentData()))
        self.enabled.setEnabled(not unsupported)
        self.preview.setText(tr('Returns at the opposite edge of this screen. Retreat before pushing into another action.')
                             if self.action.currentData() == "wrap" else
                             tr('Switch desktop, then continue from the opposite edge of this screen. Only a verified last desktop permits a computer crossing.')
                             if self.action.currentData() in ("next", "previous") and self.shape.currentData() == "edge" and not self.destination.currentData() else
                             tr("The shortcut sends a desktop request from this computer.") if hotkey else
                             tr("The selected edge stretch stays on this computer."))
        self.status.setText(tr('Not supported on Wayland: shortcut delivery, same-screen landing and fullscreen detection need compositor validation.') if unsupported else
                            tr('Limited detection. Settings apply only to this computer. Computer contacts keep their occupied stretches.'))
        if ssh:
            target = self.ssh_target()
            flatpak = False
            if self.platform == "linux":
                try:
                    import portal
                    flatpak = portal.sandboxed()
                except ImportError:
                    pass
            if target and local_actions.ssh_unavailable_reason(target, platform=self.platform,
                                                               flatpak=flatpak) == "no_terminal":
                self.status.setText(tr("No terminal is available to open this SSH target."))
        if self.action.currentData() in getattr(self, 'shell_targets', {}):
            self.preview.setText(tr('Focus this existing terminal window. No command runs. Select it again after restarting Beamer.'))
            self.status.setText(tr(shell_windows.WAYLAND_REASON) if unsupported else
                                tr('Available') if self.action.currentData() in self.available_shells else
                                tr('Terminal window unavailable; select its open window again.'))
        lock_reader = getattr(self.app.local_action_backend.parts.desktop, "local_lock_available", None)
        if callable(lock_reader) and not lock_reader():
            self.status.setText(tr("Needs lock-state access: the desktop's ScreenSaver service is unavailable. Local actions stay inactive until the desktop can confirm it is unlocked."))
        self.clear.setEnabled(bool(self.selection.currentData()) and not unsupported)
        self.checked_target.blockSignals(True)
        self.checked_target.setChecked(self.config["setup_checked"].get(self.target.currentData(), False))
        self.checked_target.blockSignals(False)
        self.drawing.row = dict(shape=self.shape.currentData() if escape or hotkey else "edge",
                                action=self.action.currentData(), edge=self.edge.currentData(),
                                span=[self.start.value()/100, self.end.value()/100], corner=self.corner.currentData(),
                                rect=[control.value()/100 for control in self.rect_fields]) if self.action.currentData() else None
        description = tr('Screen {display}, {side}, {start} to {end} percent, {action}').format(
            display=self.display.currentText(), side=self.edge.currentText(), start=self.start.value(), end=self.end.value(), action=self.action.currentText())
        self.drawing.setAccessibleDescription(description)
        self.drawing.refresh()

    def check_target(self, checked):
        self.config["setup_checked"][self.target.currentData()] = bool(checked)
        self.persist()

    def load_external(self, config):
        selected = self.selection.currentData()
        shown = ", ".join(self.config["excluded_apps"])
        self.config = virtual_desktops.normalise(config, platform=self.platform)
        # persist() rebuilds excluded_apps from this field, so a stale field would undo the new list.
        # Keep any edit the user has typed but not saved yet.
        if self.excluded.text() == shown:
            self.excluded.setText(", ".join(self.config["excluded_apps"]))
        self.refresh_shell_choices()
        self.accept_remote.blockSignals(True)
        self.accept_remote.setChecked(self.config["accept_remote"])
        self.accept_remote.blockSignals(False)
        self.refresh_displays()
        self.refresh_peers()
        self.load_numbered()
        self.refresh_assignments(selected)

    def persist(self):
        self.config["excluded_apps"] = [item.strip() for item in self.excluded.text().split(",") if item.strip()]
        self.config = virtual_desktops.normalise(self.config, platform=self.platform)
        self.app._save_local_actions(self.config)

    def save_assignment(self):
        ident = self.selection.currentData() or uuid.uuid4().hex
        action = self.action.currentData()
        rows = [row for row in self.config["actions"] if row["id"] != ident]
        if action:
            shape = "edge" if action == "wrap" else self.shape.currentData()
            row = dict(id=ident, display=self.display.currentData(), shape=shape, action=action,
                       edge=self.edge.currentData(), enabled=self.enabled.isChecked(),
                       span=[self.start.value()/100, self.end.value()/100])
            if action in getattr(self, 'shell_targets', {}):
                row.update(action='shell', shell=self.shell_targets[action])
            if action == "ssh":
                row["ssh"] = self.ssh_target()
                if row["ssh"] is None:
                    self.status.setText(tr("Enter a valid SSH alias or address."))
                    return
            if action == "desktop":
                row["desktop"] = self.desktop.value()
            if shape == "hotkey":
                row["hotkey"] = self.hotkey.value
            if shape == "corner":
                row["corner"] = self.corner.currentData()
            if self.destination.currentData() and action in ("next", "previous", "desktop"):
                row["peer"] = self.destination.currentData()
            if (action in ("next", "previous") and shape == "edge" and not self.destination.currentData()
                    and self.continuation.currentData()):
                row["continuation"] = self.continuation.currentData()
            if action == "escape":
                row.update(target=self.target.currentData(),
                           rect=[control.value()/100 for control in self.rect_fields])
            cleaned = virtual_desktops.normalise({"actions": [row]}, platform=self.platform)["actions"]
            if not cleaned:
                self.status.setText(tr('Choose a valid screen, shortcut and destination; check the range or rectangle if using a zone.'))
                return
            if action != "escape" and shape != "hotkey" and cleaned[0]["enabled"]:
                displays = self.app.local_action_backend.displays()
                rect = displays.get(cleaned[0]["display"])
                contacts = self.app.local_action_backend.machine_zones(displays)
                occupied = next((machine for machine in contacts if machine["display"] == cleaned[0]["display"]
                                 and rect is not None and virtual_desktops._overlap(cleaned[0], machine, rect)
                                 and not (shape == "edge" and action in ("next", "previous") and
                                          machine.get("peer") == cleaned[0].get("continuation"))), None)
                if occupied is not None:
                    self.status.setText(tr("This edge already leads to {machine}. Clear that route before assigning a local action.").format(
                        machine=getattr(self.app, "_shown", lambda text: text)(
                            occupied.get("name") or tr('another computer'))))
                    return
            rows.extend(cleaned)
        self.config["actions"] = rows
        self.persist()
        self.refresh_assignments(ident)

    def clear_assignment(self):
        self.config["actions"] = [row for row in self.config["actions"] if row["id"] != self.selection.currentData()]
        self.persist()
        self.refresh_assignments()

    def recording(self, armed):
        self.app.sender.jump_recording = armed

    def record(self, direction, value):
        # JumpKeyRecorder describes captured Windows modifiers; injection uses native names.
        value = self._canonical_recording(value)
        self.config["shortcuts"][direction] = value
        self.config["setup_checked"][direction] = False
        self.recorders[direction].set_value(value)
        self.persist()

    def _canonical_recording(self, value):
        keys = value.split("+")
        return ways.jump_chord([{"cmd": "ctrl", "ctrl": "cmd"}.get(key, key) for key in keys[:-1]], keys[-1]) or ""

    def record_hotkey(self, value):
        self.hotkey.set_value(value)

    def load_numbered(self, *_args):
        key = str(self.numbered_slot.value())
        self.numbered_check_button.setText(tr("Test shortcut for desktop {number}").format(number=key))
        chord = self.config["numbered_shortcuts"].get(key, "")
        self.numbered_recorder.set_value(chord)
        self.numbered_checked.blockSignals(True)
        self.numbered_checked.setChecked(self.config["numbered_checked"].get(key, False))
        self.numbered_checked.blockSignals(False)
        self.numbered_checked.setEnabled(self._numbered_markable(chord))

    def _numbered_markable(self, chord):
        """Only a recorded shortcut can be marked checked; the saved settings keep no tick without one."""
        return bool(chord) and self.numbered_recorder.isEnabled()

    def record_numbered(self, value):
        key = str(self.numbered_slot.value())
        self.config["numbered_shortcuts"][key] = self._canonical_recording(value)
        self.config["numbered_checked"][key] = False
        self.load_numbered()
        self.persist()

    def set_numbered_checked(self, checked):
        key = str(self.numbered_slot.value())
        self.config["numbered_checked"][key] = bool(checked and self.config["numbered_shortcuts"].get(key))
        self.persist()
        self.load_numbered()

    def set_accept_remote(self, checked):
        self.config["accept_remote"] = bool(checked)
        self.persist()

    def check_numbered(self):
        key = str(self.numbered_slot.value())
        chord = self.config["numbered_shortcuts"].get(key)
        try:
            status = self.app.local_action_backend.check_chord(chord)
            self.shortcuts_status.setText(tr("Shortcut sent. Confirm the selected desktop before marking it checked.") if status == "accepted"
                                else tr("Release held keys and buttons, then check the shortcut."))
        except Exception:
            self.shortcuts_status.setText(tr("The shortcut could not be sent. Check its system binding."))

    def reset_shortcuts(self):
        defaults = virtual_desktops.normalise(None, platform=self.platform)
        self.config["shortcuts"] = defaults["shortcuts"]
        self.config["setup_checked"] = defaults["setup_checked"]
        for key, recorder in self.recorders.items():
            recorder.set_value(self.config["shortcuts"][key])
        self.persist()

    def check_shortcut(self, direction):
        try:
            status = self.app.local_action_backend.check_chord(self.config["shortcuts"][direction])
            if status != "accepted":
                self.shortcuts_status.setText(tr("Release held keys and buttons, then check the shortcut."))
                return
            self.shortcuts_status.setText(tr("Shortcut sent. Arrival is unverified; check the destination before using fullscreen escape."))
        except Exception:
            self.shortcuts_status.setText(tr("The shortcut could not be sent. Check permissions and record its system binding."))
