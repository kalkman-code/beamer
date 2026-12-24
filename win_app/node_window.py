"""Local Node maintenance; constructing this window never starts input services."""

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from core import program_restart
from core.i18n import N_, tr
import theme


class NodeWindow(QMainWindow):
    def __init__(self, session, *, restart=None):
        super().__init__()
        self.session = session
        self.restart = restart
        self.window = self
        self._confirmation = None
        self.setWindowTitle(tr("Overview"))
        self.setStyleSheet(theme.stylesheet())
        self.setWindowIcon(QIcon(str(Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "Beamer.ico")))
        self.setMinimumSize(640, 560)
        self.resize(720, 660)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(28, 24, 28, 28)
        layout.setSpacing(12)
        self.title = self._label(tr("Overview"), heading=True)
        layout.addWidget(self.title)
        import widgets
        self.leave_button = widgets.Switch(tr("Node mode"))
        self.leave_button.setObjectName('overview-control-node')
        self.leave_button.clicked.connect(self._begin_leave)
        layout.addWidget(self.leave_button)
        self.recovery_button = self._button(tr("Review recovery options…"), self._begin_leave)
        layout.addWidget(self.recovery_button)
        self.following = self._label(tr("Settings follow the paired computer."))
        layout.addWidget(self.following)
        self.status = self._label("")
        layout.addWidget(self.status)
        self.permissions = self._section(layout, tr("Permissions"),
            tr("Permissions belong to this computer. A parent cannot grant or restore them."))
        self.permission_button = self._button(tr('Grant input permission…'), self._request_permissions)
        self.permission_button.setVisible(callable(getattr(session, 'request_input_permissions', None)))
        layout.addWidget(self.permission_button)
        self.displays = self._section(layout, tr("Displays"),
            tr("These displays are reported by this computer. Parent settings cannot replace physical display facts."))
        self.parent_link = self._section(layout, tr("Parent link"), "")
        actions = QHBoxLayout()
        self.pause_button = self._button(tr("Pause incoming control"), self._pause)
        self.release_button = self._button(tr("Release input now"), self._release)
        actions.addWidget(self.pause_button)
        actions.addWidget(self.release_button)
        layout.addLayout(actions)
        self.confirmation = QWidget()
        confirm_layout = QVBoxLayout(self.confirmation)
        confirm_layout.setContentsMargins(0, 4, 0, 4)
        confirm_layout.setSpacing(8)
        confirm_layout.addWidget(self._label(tr(
            "Leaving revokes this parent's management here, even offline. Choose the preferences to keep. "
            "Pairing permissions and physical displays are never restored from a preference snapshot.")))
        self.keep_button = self._button(tr("Leave and keep current settings"), lambda: self._confirm_leave("keep"))
        self.restore_button = self._button(tr("Leave and restore earlier settings"), lambda: self._confirm_leave("restore"))
        self.defaults_button = self._button(tr("Recover using safe defaults"), lambda: self._confirm_leave("defaults"))
        self.cancel_button = self._button(tr("Cancel"), self._cancel_leave)
        for button in (self.keep_button, self.restore_button, self.defaults_button, self.cancel_button):
            confirm_layout.addWidget(button)
        self.confirmation.hide()
        layout.addWidget(self.confirmation)
        self.feedback = self._label("")
        layout.addWidget(self.feedback)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        self.setCentralWidget(scroll)
        self._maintenance_menu()
        self.refresh()

    @staticmethod
    def _label(text, heading=False):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if heading:
            label.setFont(theme.font(theme.TYPE['section'], 600))
        return label

    def _section(self, layout, title, explanation):
        layout.addSpacing(12)
        layout.addWidget(self._label(title, heading=True))
        if explanation:
            layout.addWidget(self._label(explanation))
        label = self._label("")
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)
        return label

    @staticmethod
    def _button(text, callback):
        button = QPushButton(text)
        button.setMinimumHeight(32)
        button.clicked.connect(lambda _checked=False: callback())
        return button

    def _maintenance_menu(self):
        menu = self.menuBar().addMenu(tr("Beamer"))
        about = menu.addAction(tr("About Beamer"))
        about.triggered.connect(lambda: QMessageBox.about(self, tr("About Beamer"), tr("Beamer · Node mode")))
        close = menu.addAction(tr("Close window"))
        close.setShortcut(QKeySequence.StandardKey.Close)
        close.triggered.connect(self.close)
        quit_action = menu.addAction(tr("Quit Beamer"))
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self._quit)

    def _quit(self):
        close = getattr(self.session, "close", None)
        if close is not None:
            close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    @staticmethod
    def _identity(view):
        return view.get("role"), view.get("parent_id"), view.get("generation")

    def _call(self, method, *args, **kwargs):
        try:
            getattr(self.session, method)(*args, **kwargs)
        except Exception:
            self.feedback.setText(tr("The change could not be saved. Try again here."))
            self.refresh()
            return False
        self.feedback.setText("")
        self.refresh()
        return True

    def _pause(self):
        view = self.session.view()
        self._call("resume" if view.get("paused") else "pause")

    def _release(self):
        self._call("emergency_release")

    def _request_permissions(self):
        self._call('request_input_permissions')

    def _begin_leave(self):
        view = self.session.view()
        self._confirmation = self._identity(view)
        self.confirmation.show()
        self.refresh()

    def _cancel_leave(self):
        self._confirmation = None
        self.confirmation.hide()

    def _confirm_leave(self, choice):
        view = self.session.view()
        if self._confirmation is None or self._identity(view) != self._confirmation:
            self._cancel_leave()
            self.feedback.setText(tr("The membership changed. Review the current parent before leaving."))
            return
        if choice == "restore" and not view.get("restore_available"):
            return
        if choice == "defaults" and view.get("role") != "recovery":
            return
        if self._call("leave", choice=choice):
            self._cancel_leave()
            if self.restart is not None and self.session.view().get("role") == "full":
                self.restart()

    @theme.qt_override
    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)

    @theme.qt_override
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and not self.isMinimized():
            self.refresh()

    def refresh_tick(self):
        handle = self.windowHandle()
        if self.isVisible() and not self.isMinimized() and handle is not None and handle.isExposed():
            self.refresh()
        else:
            # Permission/display reconciliation protects live input even with Settings closed.
            self._refresh_input()

    def _refresh_input(self):
        runtime = getattr(self.session, 'input_runtime', None)
        if runtime is not None:
            try:
                runtime.refresh()
            except (OSError, ValueError, RuntimeError):
                runtime.release()
                self.feedback.setText(tr('Node input could not start. Remote control is stopped.'))

    def refresh(self):
        self._refresh_input()
        view = self.session.view()
        role = view.get("role", "recovery")
        recovery = role == "recovery"
        parent = view.get("parent_name") or view.get("parent_id")
        self.following.setVisible(role == "node")
        self.following.setText(tr('Settings follow {name}.').format(name=view['parent_name'])
                               if view.get('parent_name') else tr("Settings follow the paired computer."))
        self.status.setText(tr("Management was revoked locally. Full Beamer is available at the next start.") if role == "full" else str(view.get("status") or (
            tr("Node settings need local recovery. Remote control is stopped.") if recovery
            else tr("Paused locally") if view.get("paused") else tr("Parent offline · using the last acknowledged revision"))))
        self.permissions.setText("\n".join((tr(str(name)) for name in view.get("permissions") or (N_("No local permissions reported."),))))
        self.displays.setText("\n".join(map(str, view.get("displays") or (tr("No displays reported. Routes stay paused."),))))
        self.parent_link.setText(tr("Parent: {parent}\nMembership: {generation} · Revision: {revision}").format(
            parent=parent or tr("Unavailable"), generation=view.get("generation", "—"), revision=view.get("revision", "—")))
        self.pause_button.setText(tr("Resume locally") if view.get("paused") else tr("Pause incoming control"))
        self.pause_button.setEnabled(role == "node")
        self.release_button.setEnabled(role != "full")
        self.leave_button.setEnabled(role != "full")
        self.leave_button.setVisible(not recovery)
        self.recovery_button.setVisible(recovery)
        self.leave_button.setChecked(role == "node")
        self.keep_button.setEnabled(role == "node")
        self.restore_button.setEnabled(role == "node" and bool(view.get("restore_available")))
        self.defaults_button.setVisible(recovery)


def run(session, hidden=False, signal_factory=None):
    """Called only after role dispatch, never by offscreen acceptance tests."""
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Beamer")
    app.setQuitOnLastWindowClosed(False)
    from node_input import configure
    runtime = configure(session)
    def restart():
        from core.node_receiver_runtime import launch_again
        launch_again(session.path)
        window._quit()
    window = NodeWindow(session, restart=restart)
    tray = QSystemTrayIcon(window.windowIcon(), window)
    menu = QMenu()
    show = QAction(tr("Overview"), menu)
    show.triggered.connect(window.show)
    menu.addAction(show)
    release = menu.addAction(tr("Release input now"))
    release.triggered.connect(window._release)
    menu.addSeparator()
    menu.addAction(tr("Quit Beamer")).triggered.connect(window._quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: window.show() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
    tray.show()
    timer = QTimer(window)
    timer.timeout.connect(window.refresh_tick)
    timer.start(1000)
    if not hidden or not QSystemTrayIcon.isSystemTrayAvailable() or session.view().get("role") == "recovery":
        window.show()
    program = program_restart.RestartWhenFree(
        busy=lambda: runtime.backend is not None and bool(
            runtime.backend.server is not None and runtime.backend.server.driven
            or runtime.backend.sender is not None and runtime.backend.sender.redirecting),
        restart=restart, later=QTimer.singleShot)

    def opened(*_):
        program.opened()
        window.show()

    listener = signal_factory(opened, window._quit) if signal_factory else None
    try:
        return app.exec()
    finally:
        if listener is not None:
            listener.close()
        timer.stop()
        tray.hide()
        runtime.close()
