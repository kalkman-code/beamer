"""Node input uses the native capture engine without constructing the Full application."""

import logging

import ApplicationServices
import Quartz

import bridge
import config
import desktop_mac
import input_injector_mac
import macos_compat
from settings_store import raw_from_settings

from core import node_mode, protocol, receiver
from core.secure_link import ServiceKeyLink
from core.node_input import GuardedDesktop, GuardedInjector, Runtime


class _Controller(bridge.KVMController):
    def _event_tap_callback(self, proxy, event_type, event, refcon):
        if not self.node_runtime.input_ready():
            if self.redirecting:
                self.set_redirecting(False)
            return event
        return super()._event_tap_callback(proxy, event_type, event, refcon)


class Backend:
    def __init__(self, runtime):
        self.runtime = runtime
        self.controller = None
        self.server = None
        self.parent_link = None
        self._capture_started = False
        self._capture_enabled = False

    def identity(self):
        return self.runtime.identity('macos')

    @staticmethod
    def _config(settings):
        return config.parse_config(raw_from_settings(settings))

    def start(self, settings, ready):
        self.controller = _Controller(self._config(settings), book=self.runtime.book, identity=self.identity)
        self.controller.node_runtime = self.runtime
        self.server = receiver.LinkResponder(self.runtime.transport_book, self.identity,
            status_callback=lambda state, detail: logging.getLogger('Beamer').info('Node receiver: %s', detail),
            injector=GuardedInjector(self.runtime, input_injector_mac), desktop=GuardedDesktop(self.runtime, desktop_mac),
            clipboard=bridge.clipboard_mac, clipboard_settings=self.controller.clipboard_settings,
            away=lambda: self.controller.owner.away, zones=lambda: self.runtime.book.zones(),
            owner_callback=self._owner)
        self.controller.responder = self.server
        self.controller.send_peer_home = self.server.send_home
        record = node_mode.load_record(settings)
        parent = next(peer for peer in settings['peers'] if peer['id'] == record['parent_id'])
        self.parent_link = ServiceKeyLink(parent['token'], self.runtime.transport_book, self.identity)
        self.server.start(settings.get('port', protocol.DEFAULT_PORT))
        self.parent_link.start()
        self.controller.start()
        self.update(settings, ready)

    def _owner(self, peer):
        self.controller.receiving = peer is not None
        self.controller.driver = protocol.id_text(peer) if peer else None

    def connected(self, parent):
        return self.runtime.session.link_ready(parent)

    def update(self, settings, ready):
        self.controller.update_config(self._config(settings))
        capture = ready and bool(settings['node_mode']['policy']['targets'])
        thread = self.controller.capture_thread
        if capture and (thread is None or not thread.is_alive()):
            self.controller.start_input_capture()
            self._capture_started = True
        tap = self.controller.event_tap
        if tap is not None:
            Quartz.CGEventTapEnable(tap, capture)
        self._capture_enabled = capture
        self.server.peers_changed()

    def release(self):
        if self.controller is not None:
            self.controller.set_redirecting(False)
        if self.server is not None:
            self.server.send_home()
        input_injector_mac.release_all()

    def close(self):
        if self.parent_link is not None:
            self.parent_link.stop()
        if self.server is not None:
            self.server.stop()
        if self.controller is not None:
            self.controller.stop()


def configure(session):
    def permissions():
        access = ApplicationServices.AXIsProcessTrustedWithOptions(
            {ApplicationServices.kAXTrustedCheckOptionPrompt: False})
        return ('input', 'clipboard') if access and macos_compat.input_monitoring(Quartz) else ('clipboard',)

    session._permissions = permissions
    def displays():
        try:
            return tuple(desktop_mac.display_map())
        except (OSError, RuntimeError, ValueError):
            return ()
    session._displays = displays
    return Runtime(session, Backend)
