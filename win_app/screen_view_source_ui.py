"""Local consent prompts and the visible Stop control for the Windows sender."""

from __future__ import annotations

from dataclasses import dataclass, field
import sys
import threading

from PySide6.QtCore import QEvent, QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import theme
from core.i18n import tr
from win_app.setup_once_ui import time_dialog


_GUI_WAIT_SECONDS = 1.0


@dataclass(slots=True)
class _Prompt:
    token: int
    viewer_name: str
    profile: str
    display_id: str | None
    scope: str | None
    decision: object
    dialog: QDialog | None = None
    finished: bool = False
    cancelled: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(slots=True)
class _GuiCall:
    callback: object
    done: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    abandoned: bool = False
    result: object = None
    error: BaseException | None = None


class _ConsentDialog(QDialog):
    def __init__(self, owner, prompt: _Prompt):
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setProperty("beamer_theme_window", True)
        self._owner = owner
        self._prompt = prompt
        self._bound = False
        self._binding_started = False
        self._binding_attempts = 0
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(tr("Screen sharing request"))
        app = QApplication.instance()
        if app is not None and not app.windowIcon().isNull():
            self.setWindowIcon(app.windowIcon())
        self.setMinimumWidth(390)
        self.setMaximumWidth(480)
        self.setAccessibleName(tr("Screen sharing consent"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)

        heading = QLabel(tr("View your screen?"), self)
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setAccessibleName(tr("Screen sharing request"))
        heading.setProperty("vernier", "heading")
        theme.keep_text_style(heading, lambda: f"font-size: {theme.text_px(18)}px; font-weight: 650;")
        layout.addWidget(heading)

        if prompt.display_id is None:
            message = (
                tr("{viewer_name} wants to view your screen. Allow once opens the display "
                   "choice; sharing will not start until you confirm the display.")
                .format(viewer_name=prompt.viewer_name)
            )
            detail = (
                tr("Only visible content is shared. Beamer does not promise to detect or hide "
                   "password fields.")
            )
        else:
            display_name = _display_name(prompt.display_id)
            message = tr("Visible content on {display_name} will be shared with {viewer_name}.").format(
                display_name=tr(display_name), viewer_name=prompt.viewer_name
            )
            detail = (
                tr("Beamer does not promise to detect or hide password fields. Choose Not now "
                   "if you do not want to share this display.")
            )

        summary = QLabel(message, self)
        summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.setWordWrap(True)
        summary.setProperty("vernier", "note")
        layout.addWidget(summary)

        scope = QLabel(detail, self)
        scope.setTextFormat(Qt.TextFormat.PlainText)
        scope.setWordWrap(True)
        scope.setProperty("vernier", "note-quiet")
        layout.addWidget(scope)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.decline = QPushButton(tr("Not now"), self)
        self.decline.setAccessibleName(tr("Decline screen sharing"))
        self.decline.setMinimumSize(96, 36)
        self.decline.setDefault(True)
        self.decline.setAutoDefault(True)
        self.decline.clicked.connect(self.reject)
        actions.addWidget(self.decline)

        self.allow = QPushButton(tr("Allow once" if prompt.display_id is None else "Share this display once"), self)
        self.allow.setAccessibleName(tr("Allow screen sharing once"))
        self.allow.setMinimumSize(112, 36)
        self.allow.setAutoDefault(False)
        self.allow.setEnabled(False)
        self.allow.clicked.connect(self._accept_if_bound)
        actions.addWidget(self.allow)
        layout.addLayout(actions)
        self.decline.setFocus(Qt.FocusReason.OtherFocusReason)

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        if not self._binding_started:
            self._binding_started = True
            QTimer.singleShot(0, self._bind_visible_prompt)

    def _bind_visible_prompt(self):
        if self._prompt.finished or not self.isVisible():
            self._owner._finish_prompt(self._prompt, False)
            return
        window = self.windowHandle()
        if (window is None or not window.isExposed() or not self.allow.isVisible()):
            self._binding_attempts += 1
            if self._binding_attempts < 20:
                QTimer.singleShot(50, self._bind_visible_prompt)
            else:
                self._owner._finish_prompt(self._prompt, False)
                self.reject()
            return
        try:
            prompt_hwnd = int(self.winId())
            affirmative_hwnd = int(self.allow.winId())
            bind_prompt = getattr(self._prompt.decision, "bind_prompt", None)
            self._bound = (
                callable(bind_prompt)
                and prompt_hwnd > 0
                and affirmative_hwnd > 0
                and bind_prompt(prompt_hwnd, affirmative_hwnd) is True
            )
        except Exception:
            self._bound = False
        if self._bound:
            self.allow.setEnabled(True)
        else:
            self._owner._finish_prompt(self._prompt, False)
            self.reject()

    def _accept_if_bound(self):
        window = self.windowHandle()
        if (not self._bound or not self.allow.isEnabled() or not self.isVisible()
                or not self.isActiveWindow() or window is None or not window.isExposed()):
            self.reject()
            return
        self._owner._finish_prompt(self._prompt, True)
        self.accept()


class _StopIndicator(QWidget):
    def __init__(self, owner, viewer_name: str, on_stop):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self._owner = owner
        self._on_stop = on_stop
        self._state_lock = threading.Lock()
        self._programmatic_close = False
        self._stop_started = False
        self._closed = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(tr("Screen sharing"))
        self.setObjectName("screen_view_source_indicator")
        self.setProperty("beamer_theme_window", True)
        app = QApplication.instance()
        if app is not None and not app.windowIcon().isNull():
            self.setWindowIcon(app.windowIcon())
        self.setMinimumWidth(320)
        self.setAccessibleName(tr("Screen sharing indicator"))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 14, 12)
        layout.setSpacing(14)
        self.status = QLabel(tr("Screen shared with {viewer_name}").format(viewer_name=viewer_name), self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setProperty("vernier", "heading")
        self.status.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.status, 1)

        self.stop_button = QPushButton(tr("Stop sharing"), self)
        self.stop_button.setAccessibleName(tr("Stop screen sharing"))
        self.stop_button.setMinimumSize(112, 40)
        self.stop_button.clicked.connect(self._stop_clicked)
        layout.addWidget(self.stop_button)

        self.refresh_theme()
        self._reachability_timer = QTimer(self)
        self._reachability_timer.setInterval(250)
        self._reachability_timer.timeout.connect(self._check_reachability)
        app = QApplication.instance()
        if app is None:
            raise RuntimeError("Beamer's Qt application is unavailable")
        app.screenRemoved.connect(self._screen_removed)

    def refresh_theme(self):
        self.setStyleSheet(
            f"QWidget#screen_view_source_indicator {{ background: {theme.colour('panel')}; "
            f"border: 1px solid {theme.colour('rule')}; }}"
        )

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        self._place_on_primary_screen()
        self._reachability_timer.start()
        QTimer.singleShot(0, self._check_reachability)

    @theme.qt_override
    def hideEvent(self, event):
        super().hideEvent(event)
        if not self._is_programmatic_close():
            self._request_stop()

    @theme.qt_override
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if self.windowState() & Qt.WindowState.WindowMinimized:
                self._request_stop()
            else:
                QTimer.singleShot(0, self._check_reachability)

    @theme.qt_override
    def moveEvent(self, event):
        super().moveEvent(event)
        if self.isVisible():
            QTimer.singleShot(0, self._check_reachability)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.isVisible():
            QTimer.singleShot(0, self._check_reachability)

    @theme.qt_override
    def closeEvent(self, event):
        if not self._is_programmatic_close():
            self._request_stop()
        self._closed = True
        self._reachability_timer.stop()
        event.accept()
        super().closeEvent(event)

    def _place_on_primary_screen(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            self._request_stop()
            return
        area = screen.availableGeometry()
        self.adjustSize()
        self.move(area.right() - self.width() - 16, area.top() + 16)

    def _screen_removed(self, _screen):
        self._request_stop()

    def _check_reachability(self):
        if not self.is_visible():
            self._request_stop()

    def _stop_clicked(self):
        self._request_stop()
        self.close()

    def _request_stop(self):
        with self._state_lock:
            if self._stop_started or self._programmatic_close or self._closed:
                return
            self._stop_started = True
        try:
            self._on_stop()
        except Exception:
            pass

    def _is_programmatic_close(self):
        with self._state_lock:
            return self._programmatic_close

    def is_visible(self):
        """Return a fail-closed native visibility and reachability observation."""
        try:
            return self._owner._call_gui(self._is_visible_gui) is True
        except Exception:
            return False

    def _is_visible_gui(self):
        app = QApplication.instance()
        if (app is None or not self.isVisible()
                or self.windowState() & Qt.WindowState.WindowMinimized):
            return False
        frame = self.frameGeometry()
        if frame.isEmpty() or not any(screen.availableGeometry().contains(frame)
                                      for screen in app.screens()):
            return False
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            user32.IsWindow.argtypes = [wintypes.HWND]
            user32.IsWindow.restype = wintypes.BOOL
            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.IsWindowVisible.restype = wintypes.BOOL
            user32.IsIconic.argtypes = [wintypes.HWND]
            user32.IsIconic.restype = wintypes.BOOL
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
            hwnd = wintypes.HWND(int(self.winId()))
            if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
                return False
            if user32.IsIconic(hwnd):
                return False
            cloaked = wintypes.DWORD()
            result = dwmapi.DwmGetWindowAttribute(
                hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )
            if result != 0 or cloaked.value != 0:
                return False
            get_window_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
            get_window_long.restype = ctypes.c_ssize_t
            return bool(get_window_long(hwnd, -20) & 0x00000008)
        except Exception:
            return False

    def close(self):
        with self._state_lock:
            self._programmatic_close = True
        self._owner._close_indicator(self)


class _ConsentOwner(QObject):
    _show_prompt = Signal(object)
    _cancel_prompts = Signal(object)
    _gui_call = Signal(object)

    def __init__(self, app):
        super().__init__(app)
        self._app = app
        self._lock = threading.RLock()
        self._next_token = 0
        self._prompts: dict[int, _Prompt] = {}
        self._dialogs: dict[int, _ConsentDialog] = {}
        self._indicators: set[_StopIndicator] = set()
        self._show_prompt.connect(self._show_on_gui, Qt.ConnectionType.QueuedConnection)
        self._cancel_prompts.connect(self._cancel_on_gui, Qt.ConnectionType.QueuedConnection)
        self._gui_call.connect(self._run_gui_call, Qt.ConnectionType.QueuedConnection)
        app.aboutToQuit.connect(self.cancel_pending)

    def approval_ui(self, viewer_name, profile, display_id, scope, decision):
        if not isinstance(viewer_name, str) or not callable(decision):
            raise ValueError("invalid screen sharing consent request")
        if display_id is not None and not isinstance(display_id, str):
            raise ValueError("invalid display identity")
        if scope not in (None, "screen-visible-content"):
            raise ValueError("unsupported screen sharing scope")
        if QApplication.instance() is not self._app:
            raise RuntimeError("Beamer's Qt application is unavailable")
        with self._lock:
            self._next_token += 1
            prompt = _Prompt(self._next_token, viewer_name, profile, display_id, scope, decision)
            self._prompts[prompt.token] = prompt
        self._show_prompt.emit(prompt)

    def indicator_factory(self, viewer_name, on_stop):
        if not isinstance(viewer_name, str) or not callable(on_stop):
            raise ValueError("invalid screen sharing indicator")
        indicator = self._call_gui(lambda: self._create_indicator(viewer_name, on_stop))
        if indicator is None:
            raise RuntimeError("screen sharing indicator could not be shown")
        return indicator

    def cancel_pending(self):
        with self._lock:
            prompts = tuple(self._prompts.values())
            for prompt in prompts:
                prompt.cancelled = True
            self._prompts.clear()
        self._cancel_prompts.emit(prompts)

    @Slot(object)
    def _show_on_gui(self, prompt):
        with self._lock:
            if prompt.cancelled or self._prompts.get(prompt.token) is not prompt:
                return
        try:
            dialog = _ConsentDialog(self, prompt)
            prompt.dialog = dialog
            self._dialogs[prompt.token] = dialog
            dialog.finished.connect(
                lambda result, active=prompt: self._finish_prompt(
                    active, result == QDialog.DialogCode.Accepted
                )
            )
            dialog.destroyed.connect(
                lambda _object=None, active=prompt: self._dialog_destroyed(active)
            )
            time_dialog(dialog)
            dialog.show()
        except Exception:
            self._finish_prompt(prompt, False)

    @Slot(object)
    def _cancel_on_gui(self, prompts):
        for prompt in prompts:
            dialog = prompt.dialog
            if dialog is not None:
                dialog.reject()
            self._finish_prompt(prompt, False)

    def _finish_prompt(self, prompt: _Prompt, allowed: bool):
        with prompt.lock:
            if prompt.finished:
                return
            prompt.finished = True
        with self._lock:
            self._prompts.pop(prompt.token, None)
        try:
            prompt.decision(allowed is True)
        except Exception:
            pass

    def _dialog_destroyed(self, prompt: _Prompt):
        self._dialogs.pop(prompt.token, None)
        self._finish_prompt(prompt, False)

    def _create_indicator(self, viewer_name, on_stop):
        indicator = _StopIndicator(self, viewer_name, on_stop)
        self._indicators.add(indicator)
        indicator.destroyed.connect(lambda _object=None, active=indicator: self._indicators.discard(active))
        indicator.show()
        if not indicator.is_visible():
            indicator.close()
            raise RuntimeError("screen sharing indicator is not reachable")
        return indicator

    def _close_indicator(self, indicator):
        def close_on_gui():
            QWidget.close(indicator)

        if QThread.currentThread() == self._app.thread():
            close_on_gui()
        else:
            self._gui_call.emit(_GuiCall(close_on_gui))

    def _call_gui(self, callback):
        if QApplication.instance() is not self._app:
            raise RuntimeError("Beamer's Qt application is unavailable")
        if QThread.currentThread() == self._app.thread():
            return callback()
        call = _GuiCall(callback)
        self._gui_call.emit(call)
        if not call.done.wait(_GUI_WAIT_SECONDS):
            with call.lock:
                call.abandoned = True
                result = call.result
            if result is not None:
                close = getattr(result, "close", None)
                if callable(close):
                    self._gui_call.emit(_GuiCall(lambda: close()))
            raise TimeoutError("Qt did not create the screen sharing indicator in time")
        if call.error is not None:
            raise RuntimeError("screen sharing indicator could not be created") from call.error
        return call.result

    @Slot(object)
    def _run_gui_call(self, call: _GuiCall):
        with call.lock:
            if call.abandoned:
                call.done.set()
                return
        result = None
        try:
            result = call.callback()
        except BaseException as error:
            with call.lock:
                call.error = error
                abandoned = call.abandoned
                call.done.set()
            if abandoned and result is not None:
                close = getattr(result, "close", None)
                if callable(close):
                    close()
            return
        with call.lock:
            call.result = result
            abandoned = call.abandoned
            call.done.set()
        if abandoned and result is not None:
            close = getattr(result, "close", None)
            if callable(close):
                close()


def _display_name(display_id: str) -> str:
    name = display_id.split("|", 1)[0]
    if name.endswith("DISPLAY1"):
            return tr("Display 1")
    return tr("the selected display")


def create_consent_ui():
    """Create the retained UI owner on Beamer's existing Qt GUI thread."""
    app = QApplication.instance()
    if app is None:
        raise RuntimeError("create_consent_ui requires Beamer's existing Qt application")
    if QThread.currentThread() != app.thread():
        raise RuntimeError("create_consent_ui must run on Beamer's Qt GUI thread")
    return _ConsentOwner(app)
