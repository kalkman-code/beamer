"""Receiver-only Node settings and the paired parent's policy editor."""

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QDoubleSpinBox, QFormLayout,
    QLabel, QMenu, QMessageBox, QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget)

from core import display_identity, node_receiver_runtime as node_mode, peerlist, program_restart, protocol
from core.i18n import tr
import theme


def _confirm(parent, text):
    dialog = QMessageBox(QMessageBox.Icon.Question, tr('Node mode'), text,
                         QMessageBox.StandardButton.Cancel, parent)
    leave = dialog.addButton(tr('Leave Node mode and restart'), QMessageBox.ButtonRole.AcceptRole)
    dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
    dialog.exec()
    return dialog.clickedButton() is leave


class NodeWindow(QWidget):
    def __init__(self, runtime, *, restart, confirm=None):
        super().__init__()
        self.runtime, self.restart = runtime, restart
        self.confirm = confirm or (lambda text: _confirm(self, text))
        self.setWindowTitle(tr('Overview'))
        self.setMinimumWidth(420)
        self.resize(520, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        from widgets import Switch
        self.leave_button = Switch(tr('Node mode'))
        self.leave_button.setObjectName('overview-control-node')
        self.leave_button.clicked.connect(self.leave)
        layout.addWidget(self.leave_button)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        # The parent's values fill these once it shares them; until then they stay hidden, so the
        # local values never pass for the parent's.
        self.waiting = QLabel()
        self.waiting.setWordWrap(True)
        layout.addWidget(self.waiting)
        self.preferences = QWidget()
        form = QFormLayout(self.preferences)
        form.setContentsMargins(0, 0, 0, 0)
        values = node_mode.LOCAL_DEFAULTS
        self.pointer = self._speed(values['pointer_speed'])
        self.scroll = self._speed(values['scroll_speed'])
        self.reverse = QCheckBox(tr('Reverse scrolling'))
        form.addRow(tr('Pointer speed'), self.pointer)
        form.addRow(tr('Scroll speed'), self.scroll)
        form.addRow(self.reverse)
        layout.addWidget(self.preferences)
        self.pointer.valueChanged.connect(lambda value: runtime.set_local(pointer_speed=value))
        self.scroll.valueChanged.connect(lambda value: runtime.set_local(scroll_speed=value))
        self.reverse.toggled.connect(lambda value: runtime.set_local(reverse_scroll=value))
        for control in (self.pointer, self.scroll, self.reverse):
            control.setEnabled(False)
        self.pause_button = QPushButton()
        self.pause_button.clicked.connect(self.pause)
        layout.addWidget(self.pause_button)
        # Spare height goes below the rows, so they stay together at the top as in the AppKit shell.
        layout.addStretch(1)
        self.close_shortcut = QShortcut(QKeySequence.StandardKey.Close, self)
        self.close_shortcut.activated.connect(self.close)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self._follow_window_palette()
        self.refresh()

    def _follow_window_palette(self):
        # The shell draws with the system palette, but the Node switch paints its caption in the
        # theme's ink, so the theme must match the window or light ink lands on a light window.
        dark = self.palette().color(QPalette.ColorRole.Window).lightnessF() < 0.5
        if theme.set_dark(dark):
            self.leave_button.update()

    @theme.qt_override
    def changeEvent(self, event):
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange) \
                and hasattr(self, 'leave_button'):
            self._follow_window_palette()
        super().changeEvent(event)

    @staticmethod
    def _speed(value):
        control = QDoubleSpinBox()
        control.setRange(0.25, 4.0)
        control.setSingleStep(0.25)
        control.setValue(value)
        return control

    def refresh(self):
        self.runtime.refresh()
        state = self.runtime.state()
        if state['role'] != 'node':
            return
        paused = state['paused']
        hide = getattr(self.runtime, '_cached_settings', {}).get('hide_addresses', False)
        raw_name = self.runtime.parent_name()
        name, _ = display_identity.present(raw_name, '', hide=hide, neutral=tr('Approved parent'))
        following = tr('Settings follow {name}.').format(name=name)
        status = tr('Paused locally.') if paused else display_identity.redact(tr(self.runtime.detail), hide, (raw_name,))
        self.status.setText(f'{following} {status}'.strip())
        values = self.runtime.parent_values
        self.waiting.setText(tr('Waiting for {name}…').format(name=name))
        self.waiting.setHidden(values is not None)
        self.preferences.setHidden(values is None)
        if values is not None:
            # Showing the parent's values must not write them back as this computer's own.
            for control in (self.pointer, self.scroll, self.reverse):
                control.blockSignals(True)
            self.pointer.setValue(values['pointer_speed'])
            self.scroll.setValue(values['scroll_speed'])
            self.reverse.setChecked(values['reverse_scroll'])
            for control in (self.pointer, self.scroll, self.reverse):
                control.blockSignals(False)
        self.leave_button.setChecked(True)
        self.pause_button.setText(tr('Resume Node') if paused else tr('Pause Node'))

    def pause(self):
        self.runtime.pause(not self.runtime.state()['paused'])
        self.refresh()

    def leave(self):
        if self.confirm(tr('Stop parent control and restart Beamer in Full mode? Your settings and paired computers stay saved.')):
            self.runtime.leave()
            self.timer.stop()
            self.restart()
        else:
            self.leave_button.setChecked(True)


class ManagementWindow(QWidget):
    def __init__(self, path, peer, parent_state, *, send, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.path, self.peer, self.parent_state = path, protocol.peer_id_text(peer), parent_state
        self.send = send
        self.setMinimumWidth(420)
        self.resize(520, 340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.input_check = QCheckBox()
        self.clipboard_check = QCheckBox()
        self.input_check.toggled.connect(self._input_changed)
        layout.addWidget(self.input_check)
        layout.addWidget(self.clipboard_check)
        self.apply_button = QPushButton(tr('Apply parent policy'))
        self.apply_button.clicked.connect(self.apply)
        layout.addWidget(self.apply_button)
        self._shown_state = None
        self.refresh()

    def refresh(self):
        settings = node_mode._read(self.path)
        peers = settings.get('peers', ())
        if settings.get('hide_addresses'):
            self.name = peerlist.label_for(peers, peer_id=self.peer, hide=True) or tr('Computer')
        else:
            self.name = next((entry.get('name') for entry in peers if entry.get('id') == self.peer), '') or tr('Computer')
        self.setWindowTitle(tr('Beamer · Node mode · {name}').format(name=self.name))
        self.input_check.setText(tr('Allow this computer to control {name}').format(name=self.name))
        self.clipboard_check.setText(tr('Share this computer’s clipboard with {name} while controlling it').format(name=self.name))
        self.apply_button.setText(tr("Send permissions to {name}").format(name=self.name))
        state = self.parent_state.nodes.get(self.peer)
        enabled = state is not None and not state['paused']
        for control in (self.input_check, self.clipboard_check, self.apply_button):
            control.setEnabled(enabled)
        if state is None:
            self.status.setText(tr('To manage {name}, approve this computer as its parent there first.').format(name=self.name))
            return
        self.status.setText(tr('{name}: {status}, policy {revision}.').format(name=self.name,
            status=tr('paused locally') if state['paused'] else tr('last acknowledged'), revision=state['revision']))
        if state != self._shown_state:
            self.input_check.setChecked('input' in state['policy']['capabilities'])
            self.clipboard_check.setChecked('clipboard' in state['policy']['capabilities'])
            self._shown_state = state.copy()
        self.clipboard_check.setEnabled(enabled and self.input_check.isChecked())

    def _input_changed(self, checked):
        if not checked:
            self.clipboard_check.setChecked(False)
        self.clipboard_check.setEnabled(checked and self.apply_button.isEnabled())

    def apply(self):
        capabilities = [name for name, control in (('input', self.input_check), ('clipboard', self.clipboard_check))
                        if control.isChecked()]
        message = protocol.settings_msg(self.parent_state.policy(self.peer, capabilities))
        self.status.setText(tr('Waiting for Node acknowledgement.') if self.send(self.peer, message)
                            else tr('Node is offline. No policy was changed.'))


def run(path, *, app_version, restart, hidden=False, signal_factory=None):
    import node_parts
    from pathlib import Path
    import sys
    from core import process_priority
    process_priority.restore()
    app = QApplication.instance() or QApplication([])
    runtime = node_mode.NodeRuntime(path, platform='linux' if __import__('sys').platform.startswith('linux') else 'windows',
                                   app_version=app_version, parts=node_parts.load())
    window = NodeWindow(runtime, restart=restart)
    tray = QSystemTrayIcon(QIcon(str(Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / 'Beamer.ico')))
    menu = QMenu()
    menu.addAction(tr('Overview'), window.show)
    menu.addAction(tr('Quit Beamer'), app.quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: window.show() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    app.setQuitOnLastWindowClosed(not tray_available)
    if tray_available:
        tray.show()
    runtime.start()
    if not hidden or not tray_available:
        window.show()
    program = program_restart.RestartWhenFree(
        busy=lambda: runtime.server is not None and runtime.server.driven, restart=restart, later=QTimer.singleShot)

    def opened(*_):
        program.opened()
        window.show()

    listener = signal_factory(opened, app.quit) if signal_factory else None
    try:
        return app.exec()
    finally:
        if listener is not None:
            listener.close()
        window.timer.stop()
        tray.hide()
        runtime.stop()
