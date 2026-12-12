"""Local app lifecycle for portal peeks; native capture stays off until local opt-in."""
import threading
from PySide6.QtCore import QTimer, QPointF
from core.portal_runtime import PortalRuntime, crop_for_arrival, near_route, local_arrival_allowed
from core.i18n import tr
from core import protocol, feature_flags
from portal_capture_qt import PortalCapture
import platform_parts


class PortalFeature:
    def __init__(self, app):
        self.app = app
        self.capture = PortalCapture()
        self.monitors, self.display_map = (), {}
        self._signature = None
        self._arrival_context = None
        self._permission_epoch = 0
        self._permission_lock = threading.Lock()
        self.runtime = PortalRuntime(self.capture, self.resolve, self.allowed,
            capture_allowed=self.capture_allowed, route_allowed=self.route_allowed)
        self.timer = QTimer(app)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.tick)

    def allowed(self, peer):
        return any(entry.get('id') == peer and entry.get('in_use', True) is True
            and entry.get('platform') in ('macos', 'windows', 'linux') and entry.get('port', 0) > 0
            and (not entry.get('group_id') or entry.get('group_existing') is True)
            for entry in self.app.book.peers())

    def resolve(self, peer, arrival):
        if not self.capture_allowed(peer):
            return None
        if not self.route_allowed(peer, arrival):
            return None
        return crop_for_arrival(arrival, self.monitors, self.display_map)

    def route_allowed(self, peer, arrival):
        entry = next((e for e in self.app.book.peers() if e.get('id') == peer), {})
        return local_arrival_allowed(arrival, self.app._zones(), peer, entry.get('side'),
                                     self.monitors, self.display_map)

    def arrival_view(self, peer, edge, x, y, current=None):
        from core.portal_presentation import arrival_matches
        self._arrival_context = None
        peer = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        if not peer or edge is None or current is not None and not current() or not self._arrival_actor(peer):
            return None
        view = self.runtime.arrival_view(peer, matches=lambda arrival:
            arrival_matches(arrival, edge, (x, y), self.monitors, self.display_map))
        if view is not None:
            self._arrival_context = (peer, edge, x, y, current)
        return view

    def _arrival_actor(self, peer):
        app = self.app
        if app.sender.redirecting or app.sender.owner is not None:
            return False
        actor = app.server.owner if app.server.owner is not None else app.sender._last_on
        actor = protocol.id_text(actor) if isinstance(actor, bytes) else actor
        return actor == peer

    def clear_arrival(self):
        if self._arrival_context is not None:
            self.runtime.leave()
        self._arrival_context = None
        if self.app.effects is not None:
            self.app.effects.portal_arrival(None)

    def capture_allowed(self, peer):
        app = self.app
        sender = app.sender
        if (app._closing or sender.redirecting or sender.owner is not None or app.server.owner is not None
                or sender.crossing_paused or sender.edges_held or sender.full_screen_app):
            return False
        entry = next((entry for entry in app.book.peers() if entry.get('id') == peer), {})
        return self.allowed(peer) and entry.get('allow_drive') is True

    def change(self, enabled):
        if not feature_flags.LIVE_PORTALS_ENABLED:
            return
        self._permission_epoch += 1
        epoch = self._permission_epoch
        if self.app._config is None or self.app._closing:
            self.runtime.set_enabled(False)
            self.capture.set_enabled(False)
            self.timer.stop()
            return
        if not enabled:
            self.app._config.portal_peek_enabled = False
            self.app._persist()
            self.runtime.set_enabled(False)
            self.capture.set_enabled(False)
            self.tick()
            return
        self.app.portal_peek_settings.reflect(False, tr('Waiting for this computer’s screen-sharing permission…'))
        def request():
            # Serialise native grants: a cancelled picker must release its session before a
            # replacement request owns the capture backend.
            with self._permission_lock:
                if epoch != self._permission_epoch or self.app._closing or self.app._config is None:
                    return
                try:
                    approved = self.capture.request_permission()
                except Exception:
                    approved = False
                if epoch != self._permission_epoch or self.app._closing or self.app._config is None:
                    self.capture.set_enabled(False)
                    return
            self.app.bridge.headless_callback.emit(lambda: finish(approved))
        def finish(approved):
            if epoch != self._permission_epoch or self.app._closing:
                return
            if self.app._config is None:
                self.runtime.set_enabled(False)
                self.capture.set_enabled(False)
                self.timer.stop()
                return
            self.app._config.portal_peek_enabled = approved is True
            saved = self.app._persist()
            if not saved:
                self.app._config.portal_peek_enabled = False
            self.runtime.set_enabled(self.app._config.portal_peek_enabled)
            if not self.app._config.portal_peek_enabled:
                self.capture.set_enabled(False)
            self.app.portal_peek_settings.reflect(self.app._config.portal_peek_enabled,
                tr('Screen-sharing preferences could not be saved. Try again.') if not saved else
                '' if approved else tr('Screen sharing is unavailable. Portals keep their normal appearance.'))
            if self.app._config.portal_peek_enabled:
                for link in self.app.sender.links.key_route_links():
                    link.drop('Portal screen-sharing preference changed')
                with self.app.server._lock:
                    inbound = tuple(self.app.server._links.values())
                for link in inbound:
                    link.close()
            self.tick()
        threading.Thread(target=request, daemon=True, name='portal-permission').start()

    def tick(self):
        app, config = self.app, self.app._config
        if app._closing or config is None:
            return
        enabled = feature_flags.live_portals_enabled(config.portal_peek_enabled)
        if enabled:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()
        self.runtime.set_enabled(enabled)
        candidate = None
        if enabled:
            try:
                self.monitors = tuple(app.sender._cached_monitors())
                self.display_map = dict(app.sender._cached_display_map())
                signature = (tuple(self.monitors), tuple(sorted(self.display_map.items())),
                             config.glow_style, config.edge_glow, repr(app._zones()))
                if signature != self._signature:
                    self.runtime.leave(force=True)
                    self._signature = signature
                self.runtime.refresh()
                if (config.glow_style == 'two_portals' and config.edge_glow
                        and not app.sender.redirecting and app.sender.owner is None
                        and app.server.owner is None and not app.sender.crossing_paused
                        and not app.sender.edges_held and not app.sender.full_screen_app):
                    candidate = near_route(app.sender._models, self.monitors,
                        platform_parts.desktop.cursor_position(), self.display_map)
                    if candidate and not self.runtime.approach(candidate['peer'], candidate['arrival'], signature,
                                                               origin=candidate.get('origin')):
                        candidate = None
            except Exception:
                self.runtime.leave(force=True)
        if candidate is None and (self.runtime.approaching or app.server.owner is not None or self._arrival_context):
            self.runtime.leave(preserve_arrival=bool(app.server.owner is not None or self._arrival_context))
        view = self.runtime.frame_view if candidate else None
        frame = view[0] if view is not None else None
        overlay = app._effect_overlay() if frame is not None else app.effects
        if overlay is not None:
            from effect_overlay_x11 import EffectOverlayX11Proxy
            from effect_overlay import desktop_box, logical_point
            if isinstance(overlay, EffectOverlayX11Proxy):
                overlay.portal_peek(frame, candidate, desktop_box(), expires_at=view[1] if view else None)
            else:
                if candidate:
                    candidate = dict(candidate)
                    point = logical_point(*candidate['point'])
                    sx, sy, w, h = candidate['screen']
                    p0, p1 = logical_point(sx, sy), logical_point(sx+w-1, sy+h-1)
                    candidate.update(point=(point.x(), point.y()), screen=(p0.x(), p0.y(),
                        p1.x()-p0.x()+1, p1.y()-p0.y()+1))
                if view is not None:
                    overlay.portal_peek(frame, candidate, expires_at=view[1])
                else:
                    overlay.portal_peek(None, None)
            if self._arrival_context is not None:
                arrival = self.arrival_view(*self._arrival_context)
                overlay.portal_arrival(arrival)
                if arrival is None:
                    self._arrival_context = None

    def close(self):
        self._permission_epoch += 1
        self.timer.stop()
        self.runtime.close()
