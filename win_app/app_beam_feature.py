"""Session-only App Beam lifecycle, created only by an explicitly enabled build."""

from concurrent.futures import ThreadPoolExecutor
import threading

from PySide6.QtCore import QObject, QTimer, Signal

from core import app_beam, feature_flags
from core.i18n import N_
from app_beam_capture import AppWindowCapture


def create_feature(controller, settings, *, safe, runtime=None, capture=None):
    if not feature_flags.APP_BEAM_ENABLED:
        return None
    return AppBeamFeature(controller, settings, safe=safe, runtime=runtime, capture=capture)


class AppBeamFeature(QObject):
    changed = Signal()

    def __init__(self, controller, settings, *, safe, runtime=None, capture=None):
        super().__init__()
        self.controller, self.settings = controller, settings
        self.capture = capture or AppWindowCapture()
        self._safe, self._runtime_getter = safe, runtime
        self._closed = False
        self._serial = None
        self._pending = None
        self._last_state = 'idle'
        self._listing = False
        self._windows = []
        self._lock = threading.Lock()
        self.status = self.capture.reason
        self.service = app_beam.Service(self.capture, allowed=self.allowed, safe=self.safe)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='AppBeam-windows')
        controller.app_beam_service = self.service
        controller.app_beam_feature = self
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    @property
    def windows(self):
        with self._lock:
            return list(self._windows)

    def allowed(self, peer):
        return any(entry.get('id') == peer and entry.get('platform') in app_beam.DESKTOPS
                   and entry.get('in_use', True) is True and entry.get('port', 0) > 0
                   and (not entry.get('group_id') or entry.get('group_existing') is True)
                   for entry in self.settings().get('peers', ()))

    def safe(self):
        try:
            return not self._closed and self._safe() is True
        except Exception:
            return False

    def _runtime(self):
        if self._runtime_getter is not None:
            return self._runtime_getter()
        return getattr(getattr(self.controller, 'beam_endpoint', None), 'runtime', None)

    def arm_approval(self):
        runtime = self._runtime()
        self._serial = runtime.physical_serial() if runtime is not None else None

    def local_action(self):
        runtime = self._runtime()
        return bool(runtime is not None and self._serial is not None and self.safe()
                    and runtime.local_approval(self._serial))

    def refresh_windows(self):
        if self._closed or self._listing:
            return
        if self.capture.requires_consent is True and not self.local_action():
            self.status = N_('Use this computer to choose an app window.')
            self.changed.emit()
            return
        if not self.capture.available():
            self.status = self.capture.reason
            self.changed.emit()
            return
        self._listing = True
        self.status = 'Looking for app windows…'
        self.changed.emit()
        selection = self.capture.prepare_selection() if self.capture.requires_consent is True else None
        self._pool.submit(self._list_windows, selection)

    def _list_windows(self, selection=None):
        try:
            windows = self.capture.windows(selection) if selection is not None else self.capture.windows()
            with self._lock:
                if not self._closed and (selection is None or not selection.is_set()):
                    self._windows = windows
                    self.status = (self.capture.reason if self.capture.requires_consent is True else
                                   'Choose an app window to share.' if windows else
                                   'No app windows available. Unlock this computer, then refresh.')
        except Exception:
            with self._lock:
                self._windows = []
                self.status = 'Window capture is unavailable. Refresh the app list to try again.'
        finally:
            self._listing = False
            if not self._closed:
                self.changed.emit()

    def start(self, key, window, label, quality):
        if not self.local_action():
            self.status = 'Use this computer to start App Beam.'
            return False
        if (window, label) not in self.windows:
            self.status = 'That window is unavailable. Refresh the app list.'
            return False
        result = self.service.offer(key, window, label, quality)
        self.status = ('Waiting for the other computer.' if result else
                       'The computer is unavailable. Reconnect, then try again.')
        return result

    def decide(self, approved):
        if approved and not self.local_action():
            self.status = 'Use this computer to allow App Beam.'
            return
        self.service.decide(approved)

    def stop(self):
        self.service.stop()
        if self.capture.requires_consent is True:
            with self._lock:
                self._windows = []
        self.status = 'App Beam stopped. Choose a window to share.'
        self.changed.emit()

    def tick(self):
        self.service.tick()
        snapshot = self.service.snapshot()
        if snapshot['state'] == 'idle' and self._last_state != 'idle':
            self.status = 'App Beam stopped. Start a new session to share again.'
            if self.capture.requires_consent is True:
                with self._lock:
                    self._windows = []
        self._last_state = snapshot['state']
        stream = snapshot['incoming']['stream'] if snapshot['incoming'] else None
        if stream != self._pending:
            self._pending = stream
            self.arm_approval()
        self.changed.emit()

    def page(self, parent=None):
        from app_beam_page import AppBeamPage
        return AppBeamPage(self.settings, self, parent)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        self.capture.close()
        self.service.close()
        self._pool.shutdown(wait=True, cancel_futures=True)
        self.changed.emit()
