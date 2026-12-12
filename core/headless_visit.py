"""Visit fencing and input hand-off for a headless display overlay."""

import copy
import time


LOCAL = "LOCAL"
PREPARING = "PREPARING"
READY = "READY"
ENTERING = "ENTERING"
REMOTE = "REMOTE"
LEAVING = "LEAVING"

PREPARATION_SECONDS = 1.0
ENTERING_SECONDS = 1.0
LEAVING_SECONDS = 1.0
TEARDOWN_SECONDS = 1.0
INPUT_LIMIT = 256


class Visit:
    def __init__(self, *, clock=time.monotonic, preparation_seconds=PREPARATION_SECONDS,
                 input_limit=INPUT_LIMIT):
        self._clock = clock
        self._preparation_seconds = preparation_seconds
        self._input_limit = input_limit
        self.state = LOCAL
        self._binding = None
        self._lease = None
        self._deadline = None
        self._events = []
        self._serial = 0
        self._owner = None
        self._owner_peer = None
        self._owner_route_config = None
        self._owner_route = None
        self._pending_restore = None
        self._owner_actions = []
        self._teardown_pending = None

    @property
    def local_input_suppressed(self):
        return self.state in (ENTERING, REMOTE, LEAVING)

    @property
    def binding(self):
        return copy.deepcopy(self._binding)

    @property
    def media_binding(self):
        if self._binding is None:
            return None
        return {key: copy.deepcopy(self._binding[key])
                for key in ("visit_id", "output_id", "display_id", "mode", "generation")}

    @property
    def callback_token(self):
        return self._binding["serial"] if self._binding is not None else None

    def start_owner(self, owner, route, *, visit_id, output_id, mode, generation, lease, edge_offset):
        """Start the owner and visit for a native viewer adapter from one compiled route."""
        if not isinstance(route, dict) or not isinstance(route.get("zone"), dict):
            return []
        if getattr(owner, "on", None) is not None or getattr(owner, "_wait", None) is not None:
            return []
        zone, return_zone = route["zone"], route.get("return_zone")
        owner_peer = zone.get('peer')
        if isinstance(getattr(owner, 'own_id', None), bytes):
            from core.protocol import read_id
            owner_peer = read_id(owner_peer)
            if owner_peer is None:
                return []
        if not isinstance(return_zone, dict) or not self.begin(
                visit_id=visit_id, output_id=output_id, display_id=return_zone.get("display"),
                mode=mode, generation=generation, lease=lease):
            return []
        self._owner, self._owner_peer = owner, owner_peer
        self._owner_route_config = (zone["side"], edge_offset, zone["target_display"],
                                    zone["target_side"], copy.deepcopy(return_zone))
        return []

    def begin(self, *, visit_id, output_id, display_id, mode, generation, lease):
        if (self.state != LOCAL or self._teardown_pending is not None or not _token(visit_id)
                or not _token(output_id) or not _display_token(display_id)):
            return False
        if type(generation) is not int or generation < 1 or not isinstance(mode, dict) or not mode:
            return False
        self._serial += 1
        self._binding = {
            "visit_id": visit_id,
            "output_id": output_id,
            "display_id": display_id,
            "mode": copy.deepcopy(mode),
            "generation": generation,
            "serial": self._serial,
        }
        self._lease = copy.deepcopy(lease)
        self._events = []
        self._deadline = self._clock() + self._preparation_seconds
        self.state = PREPARING
        return True

    def media_ready(self, media_session, *, visit_id, output_id, display_id, mode, generation, callback_token,
                    decoded_idr, reciprocal_accepted):
        if (self.state != PREPARING or callback_token != self.callback_token
                or not self._same_binding(visit_id, output_id, display_id, mode, generation)):
            return False
        if self._clock() >= self._deadline:
            self._pending_restore = self._restore(cancel_owner=True)
            return False
        if decoded_idr is not True or reciprocal_accepted is not True:
            return False
        ready_for = getattr(media_session, "ready_for", None)
        if not callable(ready_for):
            return False
        if ready_for(visit_id, output_id, display_id, copy.deepcopy(mode), generation,
                     decoded_idr=True, reciprocal_accepted=True, direction="receive") is not True:
            return False
        self.state = READY
        self._deadline = None
        return True

    def enter(self):
        if self.state != READY:
            return False
        if self._owner is not None:
            edge, offset, display, side, return_zone = self._owner_route_config
            actions = self._owner.go(self._owner_peer, edge=edge, offset=offset, display=display, side=side,
                                     display_peer=return_zone, headless_binding=self.media_binding)
            self._owner_actions.extend(actions)
            if self._owner.on != self._owner_peer:
                self._pending_restore = self._restore()
                return False
            self._owner_route = self._owner.route
        self.state = ENTERING
        self._deadline = self._clock() + ENTERING_SECONDS
        return True

    def buffer_input(self, event):
        if self.state != ENTERING or not isinstance(event, dict):
            return False
        if len(self._events) >= self._input_limit:
            return self._restore(cancel_owner=True)
        self._events.append(copy.deepcopy(event))
        return True

    def entered(self):
        if self.state != ENTERING:
            return []
        if self._expire_entering():
            return []
        events, self._events = self._events, []
        self.state = REMOTE
        self._deadline = None
        return events

    def release_owner(self, media_session, *, decoded_idr, reciprocal_accepted):
        if self.state != ENTERING or self._owner is None:
            return []
        return self._owner.headless_ready(
            self._owner_peer, route=self._owner_route, visit=self, media_session=media_session,
            decoded_idr=decoded_idr, reciprocal_accepted=reciprocal_accepted,
        )

    def complete_enter(self):
        if self.state != ENTERING:
            return False
        if self._expire_entering():
            return False
        self._events.clear()
        self.state = REMOTE
        return True

    def _expire_entering(self):
        if self._deadline is None or self._clock() < self._deadline:
            return False
        self._pending_restore = self._restore(cancel_owner=True)
        return True

    def begin_leave(self):
        if self.state != REMOTE:
            return False
        self._events.clear()
        self._cancel_owner()
        self.state = LEAVING
        self._deadline = self._clock() + LEAVING_SECONDS
        return True

    def close_fence(self):
        if self.state != LEAVING:
            return None
        return self._restore()

    def tick(self):
        if self.state in (PREPARING, ENTERING, LEAVING) and self._deadline is not None \
                and self._clock() >= self._deadline:
            return self._restore(cancel_owner=True)
        if self.state == LOCAL and self._teardown_pending is not None:
            visit_id, deadline = self._teardown_pending
            if self._clock() >= deadline:
                self._teardown_pending = None
                return visit_id
        return None

    def teardown_ack(self, visit_id):
        if self._teardown_pending is None or self._teardown_pending[0] != visit_id:
            return False
        self._teardown_pending = None
        return True

    def take_restore(self):
        lease, self._pending_restore = self._pending_restore, None
        return lease

    def invalidate(self, reason):
        if self.state == LOCAL or not _display_token(reason):
            return None
        return self._restore(cancel_owner=True)

    def _same_binding(self, visit_id, output_id, display_id, mode, generation):
        binding = self._binding
        return (binding is not None and visit_id == binding["visit_id"]
                and output_id == binding["output_id"] and display_id == binding["display_id"]
                and type(generation) is int
                and generation == binding["generation"] and mode == binding["mode"])

    def observe_owner_actions(self):
        """Report a return so the viewer can close its native surface first."""
        return (self.state in (ENTERING, REMOTE) and self._owner is not None
                and self._owner.on != self._owner_peer)

    def take_owner_actions(self):
        actions, self._owner_actions = self._owner_actions, []
        return actions

    def _cancel_owner(self):
        if self._owner is None:
            return
        cancel = getattr(self._owner, "cancel_headless", None)
        if self._owner.on == self._owner_peer:
            self._owner._held.clear()
            self._owner_actions.extend(self._owner.go(None))
        elif callable(cancel) and self._binding is not None:
            self._owner_actions.extend(cancel(self.media_binding))

    def _restore(self, cancel_owner=False):
        if cancel_owner:
            self._cancel_owner()
        lease = copy.deepcopy(self._lease)
        if self._owner_route is not None and self._binding is not None:
            self._teardown_pending = (self._binding["visit_id"], self._clock() + TEARDOWN_SECONDS)
        self._binding = None
        self._lease = None
        self._deadline = None
        self._events.clear()
        self._owner = None
        self._owner_peer = None
        self._owner_route_config = None
        self._owner_route = None
        self.state = LOCAL
        return lease


def _token(value):
    return (isinstance(value, str) and len(value) == 32
            and all(char in "0123456789abcdef" for char in value) and value != "0" * 32)


def _display_token(value):
    return (isinstance(value, str) and value.isascii() and 1 <= len(value) <= 128
            and all(char.isalnum() or char in "._:-" for char in value))
