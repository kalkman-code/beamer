"""AppKit composition of attended capture, authenticated links and floating views."""
from app_timer import AppTimer
from PyObjCTools import AppHelper
from core import display_identity, picture_in_picture as pip
from core.i18n import tr
from screen_view_capture import ScreenViewCapture
from screen_view_window import ScreenViewWindow


class _Capture(ScreenViewCapture):
    def request(self, name, callback, *, remembered=None, persist=False):
        generation = self._generation
        def request():
            if generation == self._generation:
                try:
                    super(_Capture, self).request(name, callback, remembered=remembered, persist=persist)
                except Exception:
                    pip.LOGGER.exception("Could not start screen viewing capture")
                    callback(None)
        AppHelper.callAfter(request)


    def request_for_pair(self, name, callback, remembered):
        self.request(name, callback, remembered=remembered, persist=True)


class ScreenViewFeature:
    def __init__(self, controller, settings_path=None):
        self.controller = controller
        self.windows = {}
        self._closed = False
        self.capture = _Capture(lambda name: display_identity.present(
            name, "", hide=getattr(controller.cfg, "hide_addresses", False), neutral=tr("Another computer"))[0])
        self.service = pip.Service(self.capture, self._state,
                                   approvals=pip.approval_store(settings_path) if settings_path else None)
        controller.screen_view_service = self.service
        controller.screen_view_feature = self
        for link in controller.links.values():
            link._screen_view_service = self.service
        self.timer = AppTimer(self._tick, .01)

    def _sync_timer(self):
        needed = not self._closed and self.service.needs_tick()
        if needed and not self.timer.is_alive():
            self.timer.start()
        elif not needed and self.timer.is_alive():
            self.timer.stop()

    def refresh_privacy(self):
        self.capture.refresh_privacy()

    def _tick(self, _timer):
        if self._closed:
            return
        for peer, (request, window) in self.windows.items():
            self.service.resize(peer, request, window.pixel_size())
        self.service.tick()
        self._sync_timer()

    def can_toggle(self, peer, *, peers=None):
        setup = getattr(self.controller, "paired_setup", None)
        return self.service.available(peer) or bool(setup and setup.can_set_up_screen(peer, peers=peers))

    def caption(self, peer, *, peers=None):
        setup = getattr(self.controller, "paired_setup", None)
        return setup.screen_caption(peer) if setup and setup.can_set_up_screen(peer, peers=peers) else tr("View screen")

    def toggle(self, peer):
        if self._closed:
            return
        retained = self.windows.get(peer)
        if self.service.viewing(peer):
            if retained is not None:
                retained[1].close()
            else:
                self.service.cancel(peer)
            return
        setup = getattr(self.controller, "paired_setup", None)
        if setup is not None and setup.setup_screen(peer):
            return
        window = retained[1] if retained is not None else ScreenViewWindow()
        self._request(peer, window)
        window.show()

    def _request(self, peer, window):
        request = self.service.request(peer, window.pixel_size())
        self.windows[peer] = (request, window)
        window.set_close_callback(lambda: self._dismiss(peer, window))
        self._sync_timer()
        if request is None:
            window.show_failure(tr("Could not connect to the other computer."),
                                lambda: self._request(peer, window))
        else:
            window.set_status(tr("Waiting for approval"))

    def _dismiss(self, peer, window):
        retained = self.windows.get(peer)
        if retained is not None and retained[1] is window:
            self.windows.pop(peer)
            if self.service.current(peer, retained[0]):
                self.service.cancel(peer)

    def _state(self, peer, status, frame, request):
        AppHelper.callAfter(self._apply, peer, status, frame, request)

    def _apply(self, peer, status, frame, request):
        self._sync_timer()
        if self._closed:
            return
        retained = self.windows.get(peer)
        if retained is None or retained[0] != request:
            return
        window = retained[1]
        if status in pip.TERMINAL:
            window.show_failure(pip.terminal_message(status), lambda: self._request(peer, window))
        elif self.service.current(peer, request):
            if frame is not None:
                window.set_frame(frame)
            else:
                window.set_status(tr("Waiting for the first frame") if status == 'live' else tr('Waiting for approval'))

    def close(self):
        self._closed = True
        self.timer.stop()
        self.service.close()
        for _, window in tuple(self.windows.values()):
            window.close()
        self.windows.clear()
