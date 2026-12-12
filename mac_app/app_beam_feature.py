"""Mac App Beam lifecycle; constructed only in explicitly enabled builds."""
from concurrent.futures import ThreadPoolExecutor

import Quartz
from app_timer import AppTimer

from core import app_beam, peerlist
from app_beam_capture import AppWindowCapture


class AppBeamFeature:
    def __init__(self, controller, settings):
        self.controller, self.settings = controller, settings
        self.capture = AppWindowCapture()
        self.service = app_beam.Service(self.capture, allowed=self.allowed, safe=self.safe)
        controller.app_beam_service = self.service
        controller.app_beam_feature = self
        self.windows = []
        self.status = 'Choose an app window to share.'
        self._serial = None
        self._pending = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='AppBeam-apps')
        self._listing = False
        self._closed = False
        self._last_state = 'idle'
        self.timer = AppTimer(self.tick, .2)
        self.timer.start()

    def allowed(self, peer):
        return any(entry.get('id') == peer and entry.get('platform') in app_beam.DESKTOPS
                   and entry.get('in_use', True) is True and entry.get('port', 0) > 0
                   and (not entry.get('group_id') or entry.get('group_existing') is True)
                   for entry in self.settings().get('peers', ()))

    def safe(self):
        controller = self.controller
        try:
            current = Quartz.CGSessionCopyCurrentDictionary()
            return bool(not self._closed and current and current.get(getattr(Quartz, 'kCGSessionOnConsoleKey', 'kCGSSessionOnConsoleKey'))
                        and current.get(getattr(Quartz, 'kCGSessionLoginDoneKey', 'kCGSessionLoginDoneKey'))
                        and not current.get('CGSSessionScreenIsLocked', False)
                        and not controller.receiving and not controller.redirecting
                        and not controller.owner.away and not controller.stop_event.is_set()
                        and self.capture._adapter().safe())
        except Exception:
            return False

    def _runtime(self):
        return getattr(getattr(self.controller, 'beam_endpoint', None), 'runtime', None)

    def arm_approval(self):
        runtime = self._runtime()
        self._serial = runtime.physical_serial() if runtime is not None else None

    def local_action(self):
        runtime = self._runtime()
        return bool(runtime is not None and self._serial is not None and self.safe()
                    and runtime.local_approval(self._serial))

    def refresh_windows(self, *, permission=False):
        if self._listing or self._closed:
            return
        if permission and not self.local_action():
            self.status = 'Use this Mac to allow screen capture.'
            return
        self._listing = True
        self.status = 'Looking for app windows…'
        self._pool.submit(self._list_windows, permission)

    def _list_windows(self, permission):
        try:
            if permission:
                self.capture.request_permission()
            self.windows = self.capture.windows()
            self.status = ('Choose an app window to share.' if self.windows else
                           'No windows available. Allow screen capture, then refresh.')
        except Exception:
            self.windows = []
            self.status = 'Screen capture is unavailable. Check macOS permissions.'
        finally:
            self._listing = False

    def start(self, key, window, label, quality):
        if not self.local_action():
            self.status = 'Use this Mac to start App Beam.'
            return False
        if (window, label) not in self.windows:
            self.status = 'That window is unavailable. Refresh the app list.'
            return False
        result = self.service.offer(key, window, label, quality)
        self.status = 'Waiting for the other computer.' if result else 'The computer is unavailable. Reconnect, then try again.'
        return result

    def decide(self, approved):
        if approved and not self.local_action():
            self.status = 'Use this Mac to allow App Beam.'
            return
        self.service.decide(approved)

    def tick(self, _timer=None):
        self.service.tick()
        snapshot = self.service.snapshot()
        if snapshot['state'] == 'idle' and self._last_state != 'idle':
            self.status = 'App Beam stopped. Start a new session to share again.'
        self._last_state = snapshot['state']
        incoming = snapshot['incoming']
        stream = incoming['stream'] if incoming else None
        if stream != self._pending:
            self._pending = stream
            self.arm_approval()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        self.service.close()
        self._pool.shutdown(wait=True, cancel_futures=True)
        self.capture.close()
