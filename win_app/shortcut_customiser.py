"""Native shortcut inventory; recording never sends input to another application."""

import math

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLineEdit, QMenu, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

import app_config
from platform_parts import capture as capture_win
import theme
import widgets
from core import feature_flags, peerlist, shortcut_customiser as shortcuts, ways
from core.i18n import N_, tr


# One shortcut is one line: its name, then its keys as a single chip that records when clicked.
ROW_HEIGHT = 40
CHIP_HEIGHT = 28


class Keycap(QWidget):
    def __init__(self, text, muted=False):
        super().__init__()
        self.muted = muted
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row = QHBoxLayout(self)
        row.setContentsMargins(5, 1, 5, 1)
        self.label = widgets.label(text, "small")
        if not muted:
            self.label.setFont(theme.mono_font(theme.TYPE["small"]))
        row.addWidget(self.label)

    @theme.qt_override
    def paintEvent(self, event):
        if self.muted:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour("well")))
        painter.drawRoundedRect(QRectF(self.rect()), 4, 4)


class IconButton(QPushButton):
    """A small borderless button that paints its own glyph: "reset" or "more"."""

    def __init__(self, glyph):
        super().__init__()
        self.glyph = glyph
        self.setProperty("vernier", "remove")
        self.setFixedSize(CHIP_HEIGHT, CHIP_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def set_name(self, name):
        if self.accessibleName() != name:
            self.setAccessibleName(name)
            self.setToolTip(name)

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor(theme.colour("ink" if self.underMouse() or self.isDown() else "ink_3"))
        centre = QPointF(self.width() / 2, self.height() / 2)
        if self.glyph == "more":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            for offset in (-5, 0, 5):
                painter.drawEllipse(centre + QPointF(offset, 0), 1.5, 1.5)
            return
        # Reset: an anticlockwise arrow round the centre, its head at the top.
        radius = 6.0
        pen = QPen(ink, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        start = 110
        painter.drawArc(QRectF(centre.x() - radius, centre.y() - radius, 2 * radius, 2 * radius),
                        (start - 290) * 16, 290 * 16)
        angle = math.radians(start)
        tip = centre + QPointF(radius * math.cos(angle), -radius * math.sin(angle))
        # The arc runs anticlockwise into the tip, so the head points along that tangent.
        along = QPointF(-math.sin(angle), -math.cos(angle))
        across = QPointF(along.y(), -along.x())
        head = QPainterPath(tip + along * 1.2)
        head.lineTo(tip - along * 2.6 + across * 2.8)
        head.moveTo(tip + along * 1.2)
        head.lineTo(tip - along * 2.6 - across * 2.8)
        painter.drawPath(head)

    @theme.qt_override
    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


class ShortcutRow(QFrame):
    """A shortcut's line in its group; rows after the first draw a hairline above themselves."""

    def __init__(self):
        super().__init__()
        self.setProperty("vernier", "plain")
        self.divided = False

    def set_divided(self, divided):
        if self.divided != divided:
            self.divided = divided
            self.update()

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.divided:
            painter = QPainter(self)
            painter.setPen(QPen(QColor(theme.colour("rule")), 1))
            painter.drawLine(0, 0, self.width(), 0)


class Recorder(widgets.JumpKeyRecorder):
    """The keys chip. Click, Enter or Space records in place; Esc or Tab cancels."""

    def __init__(self, editor, entry, on_record):
        self.editor = editor
        self.entry = entry
        self._pending_left_ctrl = False
        super().__init__(on_record, on_arm=lambda armed: editor.arming(self, armed))
        self._names = {"ctrl": "Ctrl", "cmd": "Win", "alt": "Alt", "shift": "Shift"}
        self.caps = QWidget()
        self.caps.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.cap_layout = QHBoxLayout(self.caps)
        self.cap_layout.setContentsMargins(0, 0, 0, 0)
        self.cap_layout.setSpacing(3)
        layout = self.layout()
        layout.setContentsMargins(4, 1, 4, 1)
        layout.setSpacing(0)
        layout.insertWidget(0, self.caps, 0, Qt.AlignmentFlag.AlignCenter)
        self.key.setWordWrap(False)
        # The hint keeps its words for the Editor and tests; the row shows Esc's cue beside the chip.
        self.hint.hide()
        self.setMinimumHeight(CHIP_HEIGHT)
        self.setMaximumHeight(CHIP_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda point: editor.show_menu(self.entry.key, self, point))
        self.set_value(entry.value)

    @theme.qt_override
    def heightForWidth(self, width):
        return CHIP_HEIGHT

    @theme.qt_override
    def hasHeightForWidth(self):
        return False

    @theme.qt_override
    def sizeHint(self):
        inner = self.key.sizeHint() if self.armed else self.caps.sizeHint()
        return QSize(max(56, inner.width() + 10), CHIP_HEIGHT)

    @theme.qt_override
    def minimumSizeHint(self):
        return self.sizeHint()

    def keys_text(self, value=None):
        return " + ".join(shortcuts.keycaps(self.value if value is None else value, "windows")) or tr("Off")

    def set_value(self, value):
        super().set_value(value)
        if not hasattr(self, "caps"):
            return
        names = tuple(shortcuts.keycaps(value, "windows"))
        if names != getattr(self, '_cap_texts', None):
            while self.cap_layout.count():
                widget = widgets.take_widget(self.cap_layout)
                if widget is not None:
                    # Hidden before deferred deletion, a retired cap cannot paint at its stale size.
                    widget.hide()
                    widget.deleteLater()
            for name in names or (tr("Off"),):
                self.cap_layout.addWidget(Keycap(name, muted=not names))
            self._cap_texts = names
            self.updateGeometry()
        self.caps.setVisible(not self.armed)
        self.key.setVisible(self.armed)
        self.hint.setText(self._hint())
        self.setAccessibleName(tr("Record {name}: {keys}").format(name=self.entry.title, keys=self.keys_text(value)))

    def _hint(self):
        if self.entry.kind == "trigger":
            style = self.editor.snapshot().get("trigger_style", "double_tap")
            return tr("Hold to switch") if style == "hold" else tr("Double-tap to switch")
        return tr("Click to record")

    def _toggle(self):
        super()._toggle()
        self.caps.setVisible(not self.armed)
        self.key.setVisible(self.armed)
        if self.armed:
            self.key.setText(tr("Press a modifier or function key…") if self.entry.kind == "trigger"
                             else tr("Press keys…"))
            self.hint.setText(tr("Esc cancels"))
        self.updateGeometry()

    def cancel(self):
        self._pending_left_ctrl = False
        was_armed = self.armed
        super().cancel()
        if hasattr(self, "caps"):
            self.hint.setText(self._hint())
            if was_armed:
                self.caps.setVisible(True)
                self.key.setVisible(False)
                self.updateGeometry()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if not self.armed:
            return False
        kind = event.type()
        if kind == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        if kind == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and not event.modifiers() & (
                    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
                self.cancel()
                return False
            if event.isAutoRepeat():
                return True
            if event.key() == Qt.Key.Key_Escape and not event.modifiers():
                self.cancel()
                return True
            if self.entry.kind == "trigger":
                vk = capture_win.hook_vk(event.nativeVirtualKey(), event.nativeScanCode())
                # Qt's synthetic events have no native key data; real events retain their side.
                if not vk:
                    fallback = {Qt.Key.Key_Control: app_config.TRIGGER_VKS["cmd"],
                                Qt.Key.Key_Alt: app_config.TRIGGER_VKS["alt"],
                                Qt.Key.Key_Shift: app_config.TRIGGER_VKS["shift"],
                                Qt.Key.Key_Meta: app_config.TRIGGER_VKS["ctrl"]}
                    vk = fallback.get(event.key(), event.key())
                if vk == app_config.TRIGGER_VKS["cmd"]:
                    # AltGr starts with a synthetic Left Ctrl; only its lone release confirms Ctrl.
                    self._pending_left_ctrl = True
                    return True
                value = next((name for name, code in app_config.TRIGGER_VKS.items() if code == vk), None)
                if value:
                    value = {"cmd": "ctrl", "cmd_r": "ctrl_r", "ctrl": "cmd", "ctrl_r": "cmd_r"}.get(value, value)
            else:
                modifiers = event.modifiers()
                held = [name for flag, name in ((Qt.KeyboardModifier.ControlModifier, "ctrl"),
                        (Qt.KeyboardModifier.AltModifier, "alt"), (Qt.KeyboardModifier.ShiftModifier, "shift"),
                        (Qt.KeyboardModifier.MetaModifier, "cmd")) if modifiers & flag]
                key = event.key()
                names = {Qt.Key.Key_Escape: "esc", Qt.Key.Key_Return: "enter", Qt.Key.Key_Enter: "enter",
                         Qt.Key.Key_Space: "space", Qt.Key.Key_Tab: "tab", Qt.Key.Key_Backspace: "backspace",
                         Qt.Key.Key_Delete: "delete", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
                         Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Home: "home",
                         Qt.Key.Key_End: "end", Qt.Key.Key_PageUp: "page_up", Qt.Key.Key_PageDown: "page_down",
                         Qt.Key.Key_Insert: "insert"}
                name = names.get(key) or next((f"f{i}" for i in range(1, 25)
                    if key == getattr(Qt.Key, f"Key_F{i}")), None)
                if name is None and 0x21 <= key <= 0x10FFFF and chr(key).isprintable():
                    name = chr(key).lower()
                value = ways.jump_chord(held, name)
            if value:
                self.cancel()
                self.on_record(value)
            return True
        if kind == QEvent.Type.KeyRelease:
            vk = capture_win.hook_vk(event.nativeVirtualKey(), event.nativeScanCode())
            if not vk and event.key() == Qt.Key.Key_Control:
                vk = app_config.TRIGGER_VKS["cmd"]
            if (self.entry.kind == "trigger" and self._pending_left_ctrl
                    and vk == app_config.TRIGGER_VKS["cmd"]):
                self.cancel()
                self.on_record("ctrl")
            return True
        if kind in (QEvent.Type.WindowDeactivate, QEvent.Type.ApplicationDeactivate):
            self.cancel()
            return False
        return super().eventFilter(watched, event)


class Editor(QWidget):
    def __init__(self, owner, *, include=None, navigation=False):
        super().__init__()
        self.owner = owner
        self.include = include
        self.navigation = navigation
        self.rows = {}
        self.groups = {}
        self._signature = None
        self.setProperty("vernier", "plain")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(16)
        self.intro = widgets.label('', 'note', wrap=True)
        self.body.addWidget(self.intro)
        # The page's own search finds every shortcut, so this filter is not shown; callers
        # still narrow the list through it.
        self.search = QLineEdit()
        self.search.setAccessibleName(tr("Find a shortcut"))
        self.search.textChanged.connect(self.filter)
        self.body.addWidget(self.search)
        self.search.hide()
        self.reset_all = widgets.ActionButton(tr("Reset all shortcuts"))
        self.reset_all.clicked.connect(lambda: self.edit(None, reset=True))
        self.body.addWidget(self.reset_all, 0, Qt.AlignmentFlag.AlignLeft)
        self.status = widgets.label("", "note", wrap=True)
        self.status.hide()
        self.body.addWidget(self.status)
        self.inventory = QWidget()
        self.inventory.setProperty("vernier", "plain")
        self.list = QVBoxLayout(self.inventory)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(16)
        self.body.addWidget(self.inventory)
        self.empty = widgets.label(tr("No shortcuts match. Try another name or clear the search."), "note", wrap=True)
        self.empty.hide()
        self.body.addWidget(self.empty)
        self.desktop_note = widgets.label(tr("Desktop system shortcuts are sent to the operating system. Recording them does not change system settings. Check desktop destinations in Desktop actions before enabling an action."), "note", wrap=True)
        self.body.addWidget(self.desktop_note)
        self.refresh()

    def snapshot(self):
        if self.owner._config is None:
            current = app_config.migrate(None)
        else:
            current = app_config.config_to_dict(self.owner._config)
            current["shortcut"] = "shortcut" in self.owner._config.crossing_methods
            current["peers"] = self.owner.book.peers()
        state = shortcuts.snapshot(current, "windows")
        state["desktop_platform"] = self.owner.local_actions_module.platform
        return state

    def arming(self, recorder, armed):
        if armed:
            self.cancel(except_recorder=recorder)
        row = self.rows.get(recorder.entry.key)
        if row is not None and row.get("recorder") is recorder:
            row["escape"].setVisible(armed)
            entry = row["entry"]
            row["reset"].setVisible(not armed and entry.value != entry.default)
        self.owner.sender.jump_recording = armed

    def cancel(self, except_recorder=None):
        for row in self.rows.values():
            if row["recorder"] is not None and row["recorder"] is not except_recorder:
                row["recorder"].cancel()

    def refresh(self):
        self.intro.setText(tr('Choose a shortcut to open its settings.') if self.navigation else
                           tr('Click the keys to record. Changes apply immediately. Esc cancels recording.'))
        state = self.snapshot()
        if getattr(self.owner, "_hide_addresses", lambda: False)():
            peers = state.get("peers", [])
            state["peers"] = [
                dict(peer, name=peerlist.label_for(peers, peer_id=peer.get("id"), hide=True))
                for peer in peers
            ]
        entries = shortcuts.entries(state, "windows")
        if self.include is not None:
            entries = [entry for entry in entries if self.include(entry.key)]
        if not feature_flags.BEAM_ENABLED:
            # The desktop system shortcuts belong to the desktop actions, which are off.
            entries = [entry for entry in entries if not entry.key.startswith(("desktop:", "numbered:", "action:"))]
        self.reset_all.setVisible(self.include is None and not self.navigation)
        self.desktop_note.setVisible(not self.navigation and any(
            entry.key.startswith(("desktop:", "numbered:", "action:")) for entry in entries))
        signature = tuple((entry.key, entry.title, entry.group) for entry in entries)
        if signature != self._signature:
            self.cancel()
            if 'style' in self.__dict__:
                del self.style
            while self.list.count():
                widget = widgets.take_widget(self.list)
                if widget is not None:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
            self.rows.clear()
            self.groups.clear()
            self._signature = signature
            titled = len({entry.group for entry in entries}) > 1
            for entry in entries:
                if entry.group not in self.groups:
                    group = QWidget()
                    group.setProperty("vernier", "plain")
                    layout = QVBoxLayout(group)
                    layout.setContentsMargins(0, 0, 0, 0)
                    layout.setSpacing(0)
                    if titled:
                        heading = widgets.label(entry.group, "key", wrap=True)
                        heading.setContentsMargins(0, 0, 0, 4)
                        layout.addWidget(heading)
                    self.list.addWidget(group)
                    self.groups[entry.group] = group
                self.groups[entry.group].layout().addWidget(self._row(entry))
        for entry in entries:
            row = self.rows[entry.key]
            row["entry"] = entry
            if row['recorder'] is None:
                continue
            row["recorder"].entry = entry
            if not row["recorder"].armed:
                row["recorder"].set_value(entry.value)
            changed = entry.value != entry.default
            row["reset"].setVisible(changed and not row["recorder"].armed)
            row["reset"].set_name(tr("Reset {name} to {keys}").format(
                name=entry.title, keys=row["recorder"].keys_text(entry.default)))
            row["more"].set_name(tr("Options for {name}").format(name=entry.title))
        if 'style' in self.__dict__:
            self.style.set_value(self.snapshot().get("trigger_style", "double_tap"))
        self.filter(self.search.text())

    def _row(self, entry):
        row = ShortcutRow()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        line = QHBoxLayout()
        line.setContentsMargins(0, 6, 0, 6)
        line.setSpacing(6)
        title = widgets.label(entry.title, "body", wrap=True)
        title.setMinimumHeight(CHIP_HEIGHT)
        title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        line.addWidget(title, 1)
        outer.addLayout(line)
        if self.navigation:
            from page_homes import link
            from settings_filter import SettingsFilter
            page, section = SettingsFilter.shortcut_home(entry.key)
            label = {
                'switch': N_('Change switching key'),
                'home': N_('Change emergency return shortcut'),
            }.get(entry.key, N_('Change in App') if page == 'app' else N_('Change in Crossing'))
            cue = link(self.owner, label,
                       page, section, shortcut=entry.key)
            line.addWidget(cue, 0, Qt.AlignmentFlag.AlignVCenter)
            self.rows[entry.key] = dict(view=row, recorder=None, disable=cue, note=self.status, entry=entry)
            return row
        recorder = Recorder(self, entry, lambda value, key=entry.key: self.edit(key, value))
        escape = widgets.label(tr("Esc cancels"), "small")
        escape.hide()
        reset = IconButton("reset")
        reset.clicked.connect(lambda _=False, key=entry.key: self.edit(key, reset=True))
        reset.hide()
        more = IconButton("more")
        more.clicked.connect(lambda _=False, key=entry.key, anchor=more: self.show_menu(key, anchor))
        for widget in (escape, reset, recorder, more):
            line.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        if entry.key == "switch":
            self.style = widgets.Choice((("double_tap", tr("Double-tap")), ("hold", tr("Hold"))),
                2, self.snapshot().get("trigger_style", "double_tap"),
                on_change=lambda value: self.edit("switch", style=value))
            self.style.set_names(tr("How you press the switching key"))
            outer.addWidget(self.style.view)
        note = widgets.label("", "note", wrap=True)
        note.hide()
        outer.addWidget(note)
        self.rows[entry.key] = dict(view=row, recorder=recorder, reset=reset, more=more, escape=escape,
                                    note=note, entry=entry)
        return row

    def menu_for(self, key):
        """The row's menu: record, reset to the default, or turn the shortcut off."""
        row = self.rows[key]
        entry = row["entry"]
        menu = QMenu(row["view"])
        record = menu.addAction(tr("Record new keys"))
        record.triggered.connect(lambda _=False: row["recorder"].click())
        reset = menu.addAction(tr("Reset"))
        reset.setEnabled(entry.value != entry.default)
        reset.triggered.connect(lambda _=False: self.edit(key, reset=True))
        disable = menu.addAction(tr("Disable"))
        disable.setEnabled(entry.enabled)
        disable.triggered.connect(lambda _=False: self.edit(key, ""))
        return menu

    def show_menu(self, key, anchor, point=None):
        if key not in self.rows or self.rows[key]["recorder"] is None:
            return
        self.cancel()
        with widgets.transient(self.menu_for(key)) as menu:
            menu.exec(anchor.mapToGlobal(point if point is not None else anchor.rect().bottomLeft()))

    def filter(self, value):
        query = value.casefold().strip()
        visible_groups = set()
        for row in self.rows.values():
            entry = row["entry"]
            visible = not query or query in (entry.title + " " + entry.group + " " + " ".join(
                shortcuts.keycaps(entry.value, "windows"))).casefold()
            row["view"].setVisible(visible)
            if not visible:
                if row["recorder"] is not None:
                    row["recorder"].cancel()
            else:
                visible_groups.add(entry.group)
        for name, group in self.groups.items():
            group.setVisible(name in visible_groups)
            first = True
            for row in self.rows.values():
                if row["entry"].group == name and not row["view"].isHidden():
                    row["view"].set_divided(not first)
                    first = False
        self.empty.setVisible(not visible_groups)

    def edit(self, key, value="", reset=False, style=None):
        self.cancel()
        state = self.snapshot()
        try:
            updated = dict(state, trigger_style=style) if style is not None else (
                shortcuts.reset(state, key, "windows") if reset else shortcuts.change(state, key, value, "windows"))
            candidate = next((row for row in shortcuts.entries(updated, "windows") if row.key == key), None)
            warning = shortcuts.conflict(updated, key, candidate.value, "windows") if candidate is not None else ""
            if warning:
                raise ValueError(warning)
            with app_config.SETTINGS_LOCK:
                current = app_config.load_settings(self.owner.config_path)
                document = shortcuts.apply_document(current, updated, "windows")
                shared = document.get("same_set_at", 0) > current.get("same_set_at", 0)
                config = app_config.config_from_dict(app_config._flat_from_settings(document))
                app_config.write_settings(self.owner.config_path, document)
            self.owner._config = config
            self.owner._same_seen = self.owner._same_fields()
            self.owner.sender.update_config(config)
            self.owner._configure_trigger(config)
            self.owner.local_actions.replace(config.virtual_desktops)
            self.owner.local_actions_module.load_external(config.virtual_desktops)
            for name, recorder in self.owner.local_actions_module.recorders.items():
                recorder.set_value(config.virtual_desktops["shortcuts"][name])
            self.owner.home_chord_recorder.set_value(config.home_chord)
            self.owner._read_crossing()
            self.owner._reflect_ways()
            self.owner._refresh_application_shortcuts()
            if shared:
                self.owner._send_same()
            self.refresh()
            self.message(key, tr("Saved. This shortcut is active now.") if value else tr("Saved."))
        except (ValueError, OSError, app_config.ConfigError) as exc:
            self.refresh()
            self.message(key, str(exc), error=True)

    def message(self, key, message, error=False):
        note = self.rows[key]["note"] if key in self.rows else self.status
        note.setText(message)
        note.setAccessibleName(message)
        if not error and note is not self.status:
            # A saved shortcut shows itself: the chip holds the new keys and Reset appears. Only a
            # refusal needs words under its row.
            note.hide()
            return
        widgets.set_role(note, "note-amber" if error else "note")
        note.setAccessibleName(message)
        note.show()

    @theme.qt_override
    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)

    @theme.qt_override
    def hideEvent(self, event):
        self.cancel()
        super().hideEvent(event)
