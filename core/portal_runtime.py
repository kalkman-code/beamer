"""Session-scoped portal peeks on the existing encrypted desktop links."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from core import portal_peek, protocol, return_edge


def crop_for_arrival(arrival, monitors, display_map):
    if not monitors or portal_peek._arrival(arrival) is None:
        return None
    if arrival['display'] is not None and arrival['display'] not in display_map:
        return None
    x, y = return_edge.arrival_position(monitors, **arrival, display_map=display_map)
    screen = next((r for r in monitors if r.x <= x <= r.right and r.y <= y <= r.bottom), None)
    if screen is None:
        return None
    w, h = min(640, screen.width), min(384, screen.height)
    return (round(max(screen.x, min(x-w/2, screen.right-w+1))),
            round(max(screen.y, min(y-h/2, screen.bottom-h+1))), w, h)


def local_arrival_allowed(arrival, zones, peer, side, monitors, display_map, notch_span=None):
    """A remote route descriptor is a claim, checked against this machine's own arrangement."""
    if portal_peek._arrival(arrival) is None or not monitors:
        return False
    configured = [z for z in zones if z.get('peer') == peer]
    if not configured:
        return side in return_edge.EDGES and arrival['edge'] == side and arrival['display'] is None
    routes = [z for z in configured if z.get('off') is not True and not return_edge.is_hold_zone(z)]
    for zone in routes:
        edge = zone.get('side', side)
        display = zone.get('display') or None
        if (edge != arrival['edge'] or display != arrival['display']
                or display is not None and arrival['side'] != edge):
            continue
        if display is not None and display not in display_map:
            continue
        span = return_edge.normalise_contact_span(zone.get('contact_span'))
        if 'contact_span' in zone and span is None:
            continue
        if span is not None and not span[0] <= arrival['offset'] <= span[1]:
            continue
        kind = zone.get('kind')
        if kind == 'edge':
            return True
        x, y = return_edge.arrival_position(monitors, **arrival, display_map=display_map)
        if kind == 'part' and return_edge.in_parts(return_edge.display_fraction(monitors, edge, (x,y)), zone.get('parts') or ()):
            return True
        if kind == 'notch' and edge == 'top' and notch_span and notch_span[0] <= x <= notch_span[1]:
            return True
        if kind == 'corner' and zone.get('corner') in return_edge.CORNERS:
            vertical, horizontal = zone['corner'].split('_')
            screen = display_map.get(display) if display else next((r for r in monitors
                if r.x <= x <= r.right and r.y <= y <= r.bottom), None)
            if screen is not None:
                cx = screen.x if horizontal == 'left' else screen.right
                cy = screen.y if vertical == 'top' else screen.bottom
                # arrival_position deliberately clears corner barriers by LANDING_CLEAR_PX.
                if max(abs(cx-x), abs(cy-y)) <= return_edge.LANDING_CLEAR_PX+1:
                    return True
    return False


def near_route(models, monitors, pointer, display_map, distance=24):
    """Sample existing crossing geometry without feeding or changing its pressure model."""
    if not monitors:
        return None
    x, y = pointer
    for peer, model in models:
        screen = display_map.get(model.display) if model.display is not None else next(
            (r for r in monitors if r.x <= x <= r.right and r.y <= y <= r.bottom), None)
        if screen is None:
            continue
        edge = model.edge
        px = screen.x if edge == 'left' else screen.right if edge == 'right' else x
        py = screen.y if edge == 'top' else screen.bottom if edge == 'bottom' else y
        if max(abs(x-px), abs(y-py)) > distance:
            continue
        if isinstance(model, return_edge.CornerPush):
            px = screen.x if model.horizontal == 'left' else screen.right
            py = screen.y if model.vertical == 'top' else screen.bottom
            if max(abs(x-px), abs(y-py)) > distance:
                continue
        point = (round(px), round(py))
        if not model._at_edge(monitors, point, display_map):
            continue
        offset = return_edge.edge_offset(display_map.get(model.display, return_edge.union(monitors)), edge, point)
        origin = dict(edge=edge, offset=offset, display=model.display or None,
                      side=edge if model.display else None)
        if model.contact_span is not None and model.target_span is not None:
            lo, hi = model.contact_span
            a, b = model.target_span
            offset = a + (b-a)*max(0, min(1, (offset-lo)/max(hi-lo, 1e-12)))
        arrival = dict(edge=return_edge.OPPOSITE[edge], offset=offset,
            display=model.target_display or None,
            side=(model.target_side or return_edge.OPPOSITE[edge]) if model.target_display else None)
        return dict(peer=peer, arrival=arrival, origin=origin, edge=edge, point=point,
                    screen=(screen.x, screen.y, screen.width, screen.height),
                    corner=getattr(model, 'corner', None))
    return None


class PortalRuntime:
    def __init__(self, capture, resolve, allowed, *, capture_allowed=lambda peer: True, route_allowed=None,
                 clock=time.monotonic, submit=None):
        self.capture, self.resolve, self.allowed = capture, resolve, allowed
        self.capture_allowed = capture_allowed
        self.route_allowed = route_allowed or (lambda peer, arrival: self.resolve(peer, arrival) is not None)
        self.clock = clock
        self._lock = threading.RLock()
        self._enabled = False
        self._access = False
        self._closed = False
        self._sessions = {}
        self._visit = None
        self._frame = None
        self._frame_until = 0
        self._arrival_view = None
        self._last_request = float('-inf')
        self._epoch = 0
        self._busy = False
        self._last_capture_scheduled = float('-inf')
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='portal-peek') if submit is None else None
        self._submit = submit or self._pool.submit

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def attach(self, key, session, peer_id, caps, post):
        from core.portal_wire import CAPABILITY
        with self._lock:
            if self._closed or CAPABILITY not in caps or not self.allowed(peer_id):
                return
            entry = dict(session=session, peer=peer_id, post=post, opted=False, outgoing={})
            def send(_peer, data, channel):
                # The lease model calls back under its lock. Do not invert that lock with
                # lifecycle refresh; the writer repeats the session/epoch/consent check.
                if self._sessions.get(key) is not entry or not self._ready(entry):
                    return False
                data = dict(data)
                kind = data.get('kind')
                is_frame = kind == 'frame'
                request_deadline = (entry[channel].request_deadline if not is_frame
                                    and channel in ('view', 'arrival') else None)
                if not is_frame and request_deadline is None:
                    return False
                if channel == 'arrival':
                    context = entry.get('reciprocal_context')
                    if context is None or self.clock() >= context['deadline']:
                        return False
                    data.update(kind='reciprocal_request', approach_token=context['token'],
                                approach_generation=context['generation'])
                elif channel == 'reciprocal_source':
                    data['kind'] = 'reciprocal_frame'
                elif channel == 'view' and kind == 'request':
                    origin = entry.get('approach_origin')
                    if origin is not None:
                        data['origin'] = dict(origin)
                    entry['approach'] = dict(token=data['token'], generation=data['generation'],
                        origin=origin, deadline=request_deadline)
                kind = data['kind']
                epoch = entry.get('capture_epoch') if is_frame else self._epoch
                deadline = (entry.get('capture_deadline', self.clock()) if is_frame
                            else request_deadline)
                if channel == 'arrival':
                    deadline = min(deadline, context['deadline'])
                if self.clock() >= deadline:
                    return False
                entry['outgoing'][kind] = (data.get('token'), data.get('generation'), epoch,
                    deadline, entry.get('capture_arrival'), entry.get('capture_region'),
                    entry.get('capture_reference'))
                if is_frame:
                    entry['pending_frame'] = data
                    return True
                return post(dict(type='portal_peek', data=data))
            entry['view'] = portal_peek.PortalPeek(lambda _region: None,
                lambda peer, data: send(peer, data, 'view'), lambda _arrival: None,
                                                   clock=self.clock)
            entry['source'] = portal_peek.PortalPeek(lambda region: self._capture(entry, region),
                lambda peer, data: send(peer, data, 'source'),
                lambda arrival: self.resolve(peer_id, arrival), clock=self.clock)
            entry['arrival'] = portal_peek.PortalPeek(lambda _region: None,
                lambda peer, data: send(peer, data, 'arrival'), lambda _arrival: None, clock=self.clock)
            entry['reciprocal_source'] = portal_peek.PortalPeek(lambda region: self._capture(entry, region),
                lambda peer, data: send(peer, data, 'reciprocal_source'),
                lambda arrival: self.resolve(peer_id, arrival), clock=self.clock)
            self._sessions[key] = entry
            self._configure(entry)
            if self._enabled:
                post(dict(type='portal_peek', data=dict(kind='state', enabled=True)))

    def _ready(self, entry):
        return self._enabled and self._access and entry['opted'] and self.allowed(entry['peer'])

    def _configure(self, entry):
        for model in self._models(entry):
            model.set_enabled(self._enabled)
            model.set_capture_access(permission=self._access, safe_desktop=self._access)
            model.set_peer(entry['peer'], authenticated=True, direct=self.allowed(entry['peer']),
                           capability=True, opted_in=entry['opted'])

    @staticmethod
    def _models(entry):
        return (entry[name] for name in ('view', 'source', 'arrival', 'reciprocal_source'))

    def _reciprocal_allowed(self, entry, reference):
        approach = entry.get('approach')
        return bool(reference and approach and approach['origin'] is not None
            and self.clock() < approach['deadline']
            and reference == (approach['token'], approach['generation'], approach['origin']))

    def detach(self, key):
        with self._lock:
            entry = self._sessions.pop(key, None)
            if entry is not None:
                for model in self._models(entry):
                    model.leave()
                entry['outgoing'].clear()
                if self._arrival_view and self._arrival_view[0] is entry:
                    self._arrival_view = None
                if self._visit and self._visit[0] == entry['peer']:
                    self.leave(force=True)

    def set_enabled(self, enabled):
        with self._lock:
            enabled = enabled is True and not self._closed
            if enabled == self._enabled:
                return
            self._enabled = enabled
            self.capture.set_enabled(enabled)
            self.leave(force=True)
            self.refresh()
            for entry in self._sessions.values():
                self._configure(entry)
                entry['post'](dict(type='portal_peek', data=dict(kind='state', enabled=enabled)))

    def refresh(self):
        with self._lock:
            try:
                access = self._enabled and self.capture.available() and self.capture.safe()
            except Exception:
                access = False
            if access != self._access:
                self._access = access
                self.leave(force=True)
            for entry in self._sessions.values():
                if not self.allowed(entry['peer']):
                    entry['outgoing'].clear()
                    for model in self._models(entry):
                        model.leave()
                    if self._arrival_view and self._arrival_view[0] is entry:
                        self._arrival_view = None
                    if self._visit and self._visit[0] == entry['peer']:
                        self.leave(force=True)
                self._configure(entry)

    def handle(self, key, message):
        # Transport validates real image headers. Keep this entry usable for synthetic models.
        data = message.get('data', {}) if isinstance(message, dict) else {}
        with self._lock:
            entry = self._sessions.get(key)
            if entry is None or not self.allowed(entry['peer']):
                return False
            if data.get('kind') == 'state':
                if set(data) != {'kind', 'enabled'} or type(data['enabled']) is not bool:
                    return False
                entry['opted'] = data['enabled']
                self._configure(entry)
                if not data['enabled']:
                    self.leave(force=True)
                return True
            if not self._ready(entry):
                return False
            if data.get('kind') == 'reciprocal_frame':
                context = entry.get('reciprocal_context')
                clean = dict(data, kind='frame')
                accepted = context is not None and entry['arrival'].receive(entry['peer'], clean)
                held = entry['outgoing'].get('reciprocal_request')
                view = entry['arrival'].frame_view
                if accepted and held is not None and view is not None:
                    self._arrival_view = (entry, view[0], min(held[3], view[1], context['deadline']), context['arrival'])
                return bool(accepted)
            if data.get('kind') == 'frame':
                accepted = entry['view'].receive(entry['peer'], data)
                if accepted and self._visit and self._visit[0] == entry['peer']:
                    view = entry['view'].frame_view
                    self._frame = view[0] if view is not None else None
                    held = entry['outgoing'].get('request')
                    self._frame_until = min(held[3], view[1]) if held is not None and view is not None else self.clock()
                return accepted
            kind = data.get('kind')
            if (kind not in ('request', 'reciprocal_request') or not portal_peek._identity(data)
                    or portal_peek._arrival(data.get('arrival')) is None
                    or self._busy or not self.capture_allowed(entry['peer'])
                    or self.clock() < self._last_capture_scheduled+portal_peek.FRAME_INTERVAL):
                return False
            reference = None
            if kind == 'reciprocal_request':
                reference = (data.get('approach_token'), data.get('approach_generation'), data['arrival'])
                if not self._reciprocal_allowed(entry, reference):
                    return False
            elif 'origin' in data and portal_peek._arrival(data['origin']) is None:
                return False
            generations = entry.setdefault('incoming_generations', {})
            if data['generation'] <= generations.get(kind, 0):
                return False
            if self.resolve(entry['peer'], data['arrival']) is None:
                return False
            generations[kind] = data['generation']
            self._busy = True
            self._last_capture_scheduled = self.clock()
            epoch = self._epoch
            deadline = self.clock()+portal_peek.LEASE_SECONDS
            if reference is not None:
                deadline = min(deadline, entry['approach']['deadline'])
            elif data.get('origin') is not None:
                entry['reciprocal_context'] = dict(token=data['token'], generation=data['generation'],
                    arrival=dict(data['arrival']), deadline=deadline)
                entry['arrival'].approach(entry['peer'], data['origin'])
            clean = {name: data[name] for name in ('token', 'generation', 'arrival')}
            clean['kind'] = 'request'
        def work():
            try:
                with self._lock:
                    if (self._sessions.get(key) is not entry or epoch != self._epoch
                            or not self._ready(entry) or self.clock() >= deadline
                            or reference is not None and not self._reciprocal_allowed(entry, reference)):
                        return
                    entry['capture_epoch'] = epoch
                    entry['capture_deadline'] = deadline
                    entry['capture_arrival'] = dict(data['arrival'])
                    entry['capture_region'] = self.resolve(entry['peer'], data['arrival'])
                    entry['capture_reference'] = reference
                model = entry['reciprocal_source'] if reference is not None else entry['source']
                model.receive(entry['peer'], clean)
                with self._lock:
                    pending = entry.pop('pending_frame', None)
                if pending is not None:
                    entry['post'](dict(type='portal_peek', data=pending))
            finally:
                with self._lock:
                    self._busy = False
        try:
            self._submit(work)
            return True
        except Exception:
            with self._lock:
                self._busy = False
            return False

    def _capture(self, entry, region):
        peer = entry['peer']
        reference = entry.get('capture_reference')
        if (not self._enabled or region != entry.get('capture_region')
                or not self.capture_allowed(peer) or not self.capture.available() or not self.capture.safe()
                or self.resolve(peer, entry.get('capture_arrival')) != region
                or reference is not None and not self._reciprocal_allowed(entry, reference)):
            return None
        frame = self.capture.capture(region)
        if (not self._enabled or not self.capture_allowed(peer) or not self.capture.available()
                or not self.capture.safe() or self.resolve(peer, entry.get('capture_arrival')) != region
                or reference is not None and not self._reciprocal_allowed(entry, reference)):
            return None
        return frame

    def approach(self, peer, arrival, route=None, *, origin=None):
        with self._lock:
            self.refresh()
            if portal_peek._arrival(arrival) is None or origin is not None and portal_peek._arrival(origin) is None:
                return False
            peer = protocol.id_text(peer) if isinstance(peer, bytes) else peer
            visit = (peer, tuple(sorted((key, value) for key, value in arrival.items() if key != 'offset')), route)
            if self._visit != visit:
                self.leave()
                self._visit = visit
            entry = next((e for e in self._sessions.values() if e['peer'] == peer and self._ready(e)), None)
            if entry is None:
                self.leave()
                return False
            if self.clock()-self._last_request < portal_peek.FRAME_INTERVAL:
                return True
            self._last_request = self.clock()
            entry['approach_origin'] = dict(origin) if origin is not None else None
            return entry['view'].approach(peer, arrival)

    @property
    def approaching(self):
        with self._lock:
            return self._visit is not None

    def leave(self, *, force=False, preserve_arrival=False):
        with self._lock:
            if (not force and self._visit is None and self._frame is None
                    and self._arrival_view is None
                    and not any(entry['outgoing'] for entry in self._sessions.values())):
                return
            if force or not preserve_arrival:
                self._arrival_view = None
            self._epoch += 1
            self._visit = self._frame = None
            self._frame_until = 0
            self._last_request = float('-inf')
            for entry in self._sessions.values():
                for model in self._models(entry):
                    model.leave()
                entry['outgoing'].clear()
                entry.pop('pending_frame', None)
                entry.pop('approach', None)
                entry.pop('reciprocal_context', None)

    @property
    def frame(self):
        view = self.frame_view
        return view[0] if view is not None else None

    @property
    def frame_view(self):
        with self._lock:
            if (self.clock() >= self._frame_until or not self._enabled or not self._access
                    or not self.capture.available() or not self.capture.safe()):
                self._frame = None
            return (self._frame, self._frame_until) if self._frame is not None else None

    def arrival_view(self, peer, *, matches=None):
        peer = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        with self._lock:
            view = self._arrival_view
            if view is None:
                return None
            entry, frame, deadline, arrival = view
            if entry['peer'] != peer:
                return None
            try:
                valid = (self.clock() < deadline and frame is not None
                    and any(current is entry for current in self._sessions.values())
                    and self._ready(entry) and self.capture.available() and self.capture.safe()
                    and self.route_allowed(peer, arrival))
            except Exception:
                valid = False
            if not valid:
                self._arrival_view = None
                return None
            if matches is not None:
                try:
                    if not matches(dict(arrival)):
                        return None
                except Exception:
                    return None
            return frame, deadline

    def arrival_frame(self, peer):
        view = self.arrival_view(peer)
        return view[0] if view is not None else None

    def may_send(self, key, message, session):
        with self._lock:
            entry = self._sessions.get(key)
            if entry is None or entry['session'] is not session or not self.allowed(entry['peer']):
                return False
            data = message.get('data', {})
            if data.get('kind') == 'state':
                return data.get('enabled') is self._enabled
            if (not self._ready(entry) or not self.capture.available() or not self.capture.safe()):
                return False
            held = entry['outgoing'].get(data.get('kind'))
            if data.get('kind') in ('frame', 'reciprocal_frame'):
                if (not held or not self.capture_allowed(entry['peer']) or held[5] is None
                        or self.resolve(entry['peer'], held[4]) != held[5]
                        or held[6] is not None and not self._reciprocal_allowed(entry, held[6])):
                    return False
            return bool(held and held[:3] == (data.get('token'), data.get('generation'), self._epoch)
                        and self.clock() < held[3])

    def close(self):
        with self._lock:
            self.set_enabled(False)
            self._closed = True
            self._sessions.clear()
            self.capture.stop()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
