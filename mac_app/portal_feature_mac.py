"""AppKit lifecycle for a local, permission-gated view through Two portals."""
from app_timer import AppTimer
import Quartz
from core import protocol, return_edge, feature_flags
from core.portal_runtime import PortalRuntime, crop_for_arrival, local_arrival_allowed, near_route
from core.i18n import tr
from portal_capture_mac import PortalCapture


class PortalFeature:
    def __init__(self, tray):
        self.tray, self.controller = tray, tray.controller
        self.capture = PortalCapture()
        self.monitors, self.display_map = (), {}
        self._signature = None
        self._arrival_context = None
        self.runtime = PortalRuntime(self.capture, self.resolve, self.allowed,
            capture_allowed=self.capture_allowed, route_allowed=self.route_allowed)
        self.controller.portal_peek_service = self.runtime
        self.controller.portal_feature = self
        for link in getattr(self.controller, 'links', {}).values():
            link._portal_peek_service = self.runtime
        self.timer = AppTimer(self.tick, .1)
        self.runtime.set_enabled(feature_flags.live_portals_enabled(tray.settings_store.current().get('portal_peek_enabled')))
        if self.runtime.enabled:
            self.timer.start()

    def allowed(self, peer):
        return any(entry.get('id') == peer and entry.get('in_use', True) is True
            and entry.get('platform') in ('macos', 'windows', 'linux') and entry.get('port', 0) > 0
            and (not entry.get('group_id') or entry.get('group_existing') is True)
            for entry in self.controller.book.peers())

    def resolve(self, peer, arrival):
        if not self.capture_allowed(peer):
            return None
        if not self.route_allowed(peer, arrival):
            return None
        return crop_for_arrival(arrival, self.monitors, self.display_map)

    def route_allowed(self, peer, arrival):
        entry = next((e for e in self.controller.book.peers() if e.get('id') == peer), {})
        return local_arrival_allowed(arrival, self.controller.book.zones(), peer, entry.get('side'),
            self.monitors, self.display_map, self.controller.notch_range)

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
        controller = self.controller
        if controller.redirecting or controller.owner.away:
            return False
        actor = controller.driver if controller.receiving else controller._last_peer
        actor = protocol.id_text(actor) if isinstance(actor, bytes) else actor
        return actor == peer

    def clear_arrival(self):
        if self._arrival_context is not None:
            self.runtime.leave()
        self._arrival_context = None
        self.tray.effects_overlay.portal_arrival(None)

    def capture_allowed(self, peer):
        controller = self.controller
        full_screen = getattr(controller, 'full_screen_app', getattr(controller, '_full_screen_app', None))
        return bool(self.allowed(peer) and not getattr(self.tray, '_quitting', False)
            and not controller.redirecting and not controller.receiving
            and not controller.owner.away and not controller.home_hold.blocks(controller.clock())
            and not controller.crossing_paused and not full_screen
            and any(e.get('id') == peer and e.get('allow_drive') is True for e in controller.book.peers()))

    def change(self, enabled):
        if not feature_flags.LIVE_PORTALS_ENABLED:
            return
        window = self.tray.control_window
        approved = False
        if enabled:
            try:
                approved = self.capture.request_permission()
            except Exception:
                approved = False
        try:
            self.tray.settings_store.set_portal_peek(approved)
        except Exception:
            approved = False
        self.runtime.set_enabled(approved)
        if not approved:
            self.capture.set_enabled(False)
        window.portal_peek_switch.value = approved
        window.portal_peek_note.view.setStringValue_('' if approved or not enabled else
            tr('Screen sharing is unavailable. Portals keep their normal appearance.'))
        if approved:
            with self.controller._links_lock:
                links = tuple(self.controller.links.values())
            for link in links:
                link.drop('Portal screen-sharing preference changed')
            server = self.controller.responder
            if server is not None:
                with server._lock:
                    inbound = tuple(server._links.values())
                for link in inbound:
                    link.close()
        self.tick()

    def models(self):
        result = []
        for way in self.controller.crossing.ways:
            peer = way.peer
            if peer is None:
                link = self.controller._primary_link
                peer = link.peer_id if link is not None else None
            if not peer or not self.controller._crossing_ready(peer):
                continue
            options = dict(display=way.display, target_display=way.target_display,
                target_side=way.target_side, contact_span=way.contact_span, target_span=way.target_span)
            if 'corner' in way.methods:
                result.append((peer, return_edge.CornerPush(way.corner, way.edge, **options)))
            if 'edge' in way.methods:
                result.append((peer, return_edge.ReturnEdge(way.edge, **options)))
            elif 'part' in way.methods:
                result.append((peer, return_edge.PartEdge(way.edge, parts=way.parts, **options)))
            if 'notch' in way.methods and self.controller.notch_range:
                model = return_edge.SpanEdge('top', lambda: self.controller.notch_range)
                result.append((peer, model))
        return result

    def tick(self, _timer=None):
        controller = self.controller
        if getattr(self.tray, '_quitting', False):
            return
        enabled = feature_flags.live_portals_enabled(self.tray.settings_store.current().get('portal_peek_enabled'))
        if enabled:
            self.timer.start()
        else:
            self.timer.stop()
        self.runtime.set_enabled(enabled)
        candidate = None
        if enabled:
            try:
                frames = controller._current_displays() or ()
                self.monitors = tuple(return_edge.Rect(round(x), round(y), round(r-x), round(b-y))
                                      for x,y,r,b in frames)
                self.display_map = {str(i): rect for i,rect in enumerate(self.monitors)}
                feel = controller.cfg.crossing
                signature = (self.monitors, repr(controller.crossing.ways), feel.get('glow_style'), feel.get('glow'))
                if signature != self._signature:
                    self.runtime.leave(force=True)
                    self._signature = signature
                self.runtime.refresh()
                full_screen = getattr(controller, 'full_screen_app', getattr(controller, '_full_screen_app', None))
                if (feel.get('glow_style') == 'two_portals' and feel.get('glow')
                        and not controller.redirecting and not controller.receiving
                        and not controller.crossing_paused and not full_screen):
                    location = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
                    candidate = near_route(self.models(), self.monitors, (location.x, location.y), self.display_map)
                    if candidate and not self.runtime.approach(candidate['peer'], candidate['arrival'], signature,
                                                               origin=candidate.get('origin')):
                        candidate = None
            except Exception:
                self.runtime.leave(force=True)
        receiving = getattr(controller, 'receiving', False)
        if candidate is None and (self.runtime.approaching or receiving or self._arrival_context):
            self.runtime.leave(preserve_arrival=bool(receiving or self._arrival_context))
        view = self.runtime.frame_view if candidate else None
        if view is not None:
            self.tray.effects_overlay.portal_peek(view[0], candidate, expires_at=view[1])
        else:
            self.tray.effects_overlay.portal_peek(None, None)
        if self._arrival_context is not None:
            arrival = self.arrival_view(*self._arrival_context)
            self.tray.effects_overlay.portal_arrival(arrival)
            if arrival is None:
                self._arrival_context = None

    def close(self):
        self.timer.stop()
        self.runtime.close()
