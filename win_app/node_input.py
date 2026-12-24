"""Restricted Node receiver and sender for Windows, X11 and local Wayland grants."""

import logging
import sys
import time

import app_config
import platform_parts
from core.capture_types import DeadKey, TextInput
from sender import LinkSender

from core import node_mode, protocol, receiver
from core.secure_link import ServiceKeyLink
from core.node_input import GuardedDesktop, GuardedInjector, Runtime


class Backend:
    def __init__(self, runtime):
        self.runtime = runtime
        self.server = self.sender = self.hooks = self.parent_link = None
        self._capturing = False
        self._trigger = platform_parts.capture.Trigger()

    def identity(self):
        return self.runtime.identity('linux' if sys.platform.startswith('linux') else 'windows')

    def _config(self, settings):
        return app_config.config_from_dict(app_config._flat_from_settings(settings))

    def clipboard_settings(self):
        saved = self.runtime.settings()
        permitted = 'clipboard' in saved['node_mode']['policy']['permissions']
        return dict(send_enabled=permitted and saved.get('clipboard_send_enabled', True),
            receive_enabled=permitted and saved.get('clipboard_receive_enabled', True),
            excluded_apps=saved.get('clipboard_excluded_apps', []))

    def start(self, settings, ready):
        self.sender = LinkSender(self.runtime.book, self.identity, zones=self.runtime.book.zones,
            desktop=GuardedDesktop(self.runtime, platform_parts.desktop), clipboard=platform_parts.clipboard,
            clipboard_settings=self.clipboard_settings, mouse_only_supported=not platform_parts.WAYLAND)
        self.server = receiver.LinkResponder(self.runtime.transport_book, self.identity,
            status_callback=lambda state, detail: logging.getLogger('Beamer').info('Node receiver: %s', detail),
            injector=GuardedInjector(self.runtime, platform_parts.injector),
            desktop=GuardedDesktop(self.runtime, platform_parts.desktop),
            clipboard=platform_parts.clipboard, clipboard_settings=self.clipboard_settings,
            away=lambda: self.sender.owner, zones=self.runtime.book.zones)
        self.sender.driven = lambda: self.server.driven
        self.sender.send_peer_home = self.server.send_home
        self.hooks = platform_parts.capture.Hooks(self._key, self._mouse, self._motion)
        self.hooks.on_failure = lambda _error: self.release()
        if hasattr(self.hooks, 'grab_devices_while'):
            self.hooks.grab_devices_while(
                lambda: self.runtime.input_ready() and self.sender.keyboard_redirecting,
                lambda: self.runtime.input_ready() and self.sender.pointer_redirecting)
        elif hasattr(self.hooks, 'grab_while'):
            self.hooks.grab_while(lambda: self.runtime.input_ready() and self.sender.redirecting)
        if hasattr(self.hooks, 'hold_for_crossing'):
            self.sender.hold_input = self.hooks.hold_for_crossing
            self.hooks.on_hold_lost = self.sender.hold_lost
            self.hooks.on_desktop_lock = lambda: self.sender.set_redirecting(False)
        if hasattr(self.hooks, 'barriers_from'):
            self.hooks.barriers_from(self.sender.zone_models)
            self.hooks.on_home = self.release
            self.hooks.on_desktop_lock = lambda: self.sender.set_redirecting(False)
            self.sender.session_away = self.hooks.session_away
            if hasattr(self.hooks, 'notify_away'):
                self.sender.capture_away_notify = self.hooks.notify_away
            self.sender.input_held = lambda: self.hooks.holding
            self.sender.push_out = lambda peer, accepted, refused: self.hooks.push_through(
                self.sender.models_toward(peer), accepted, refused)
        record = node_mode.load_record(settings)
        parent = next(peer for peer in settings['peers'] if peer['id'] == record['parent_id'])
        self.parent_link = ServiceKeyLink(parent['token'], self.runtime.transport_book, self.identity)
        self.server.start(settings.get('port', protocol.DEFAULT_PORT))
        self.parent_link.start()
        self.sender.start(self._config(settings))
        self.update(settings, ready)

    def connected(self, parent):
        return self.runtime.session.link_ready(parent)

    def update(self, settings, ready):
        config = self._config(settings)
        self.sender.update_config(config)
        self._trigger.configure(config.trigger_key, config.trigger_style, config.double_tap_ms)
        wanted = ready and bool(settings['node_mode']['policy']['targets'])
        if wanted and not self._capturing:
            self.hooks.start()
            self._capturing = True
        elif not wanted and self._capturing:
            self.hooks.stop()
            self._capturing = False
        self.server.peers_changed()

    def _key(self, name, down, vk=None, us=None):
        if not self.runtime.input_ready():
            self.release()
            return False
        if isinstance(name, TextInput):
            return self.sender.on_text(name.text, vk, down)
        if isinstance(name, DeadKey):
            return self.sender.on_dead_key(vk, down)
        if not self.sender.shortcut_armed:
            self._trigger.disarmed(name, down)
            return self.sender.on_key(name, down, vk, us)
        action = self._trigger.feed(name, down, time.monotonic())
        if action is not None:
            if action == platform_parts.capture.TOGGLE:
                self.sender.toggle_shortcut()
            else:
                self.sender.hold_shortcut(action == platform_parts.capture.REDIRECT)
            return True
        if self._trigger.claims(name, down, self.sender.redirecting):
            return True
        return self.sender.on_key(name, down, vk, us)

    def _motion(self, dx, dy):
        if self.runtime.input_ready():
            self.sender.on_motion(dx, dy)
        else:
            self.release()

    def _mouse(self, message, x, y, mouse_data):
        if not self.runtime.input_ready():
            self.release()
            return False
        event = platform_parts.capture.mouse_event(message, mouse_data)
        if event is None:
            return False
        if event[0] == 'button':
            return self.sender.on_button(event[1], event[2])
        if event[0] == 'wheel':
            return self.sender.on_wheel(event[1], event[2])
        return self.sender.on_pointer_move()

    def release(self):
        if self.sender is not None:
            self.sender.set_redirecting(False)
        if self.server is not None:
            self.server.send_home()
        platform_parts.injector.release_all()

    def close(self):
        if self.hooks is not None and self._capturing:
            self.hooks.stop()
            self._capturing = False
        if self.parent_link is not None:
            self.parent_link.stop()
        if self.server is not None:
            self.server.stop()
        if self.sender is not None:
            self.sender.stop()


def configure(session):
    def permissions():
        if platform_parts.WAYLAND:
            remote = getattr(platform_parts.injector, '_remote', None)
            granted = remote is not None and remote._input_ready()
        elif sys.platform == 'win32':
            import secure_desktop_win
            granted = secure_desktop_win.normal_desktop_available()
        else:
            try:
                granted = bool(platform_parts.desktop.monitors())
            except (OSError, RuntimeError):
                granted = False
        return ('input', 'clipboard') if granted else ('clipboard',)

    session._permissions = permissions
    def displays():
        try:
            return tuple(platform_parts.desktop.display_map())
        except (OSError, RuntimeError, ValueError):
            return ()
    session._displays = displays
    runtime = Runtime(session, Backend)
    if platform_parts.WAYLAND:
        def request_input_permissions():
            platform_parts.injector.start()
            runtime.refresh()
        session.request_input_permissions = request_input_permissions
    return runtime
