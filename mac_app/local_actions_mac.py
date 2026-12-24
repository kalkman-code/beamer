"""Public Mac shortcuts and local pointer placement for the shared action runtime."""

import copy
import threading
import time

import Quartz
import macos_compat
import ApplicationServices
from PyObjCTools import AppHelper

import desktop_mac
import input_injector_mac
import crossing
import shell_windows_mac
from core import local_actions, log_repeat, protocol, return_edge


def motion_origin(previous, current, dx, dy, displays):
    """Quartz reports the clipped endpoint at exterior walls, and the moved point at seams."""
    x, y = current
    for rect in displays.values():
        if not (rect.x <= x <= rect.right and rect.y <= y <= rect.bottom):
            continue
        for edge, outward in (("left", -dx), ("right", dx), ("top", -dy), ("bottom", dy)):
            distance = {"left": x-rect.x, "right": rect.right-x,
                        "top": y-rect.y, "bottom": rect.bottom-y}[edge]
            sx, sy = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[edge]
            if outward > 0 and distance <= 1.5 and not any(
                    other.x <= x+sx <= other.right and other.y <= y+sy <= other.bottom
                    for other in displays.values()):
                return current
    return previous if previous is not None else (x-dx, y-dy)


class Backend:
    LOG_INTERVAL = 300.0

    def __init__(self, controller):
        self.controller = controller
        self.detector = None
        self.persist = None
        self.observation = {}
        self.observed_at = 0
        self.status = ""
        self.reserved_ways = []
        self.suspended = False
        self._logged_at = {}
        self._suppressed = {}
        self._log_lock = threading.RLock()
        log_repeat.register(self.flush_blocked)

    def _rate_limited_logger(self, reason):
        logger = getattr(self.controller, "logger", None)
        if logger is None:
            return None
        with self._log_lock:
            now = time.monotonic()
            last = self._logged_at.get(reason)
            if last is not None and now - last < self.LOG_INTERVAL:
                held = self._suppressed.setdefault(reason, dict(count=0, suspended=0, since=last))
                held["count"] += 1
                held["suspended"] += bool(self.suspended)
                return None
            self._logged_at[reason] = now
            return logger

    def _log_blocked(self, reason, message, *args):
        with self._log_lock:
            logger = self._rate_limited_logger(reason)
            if logger is None:
                return
            held = self._suppressed.pop(reason, None)
            if held is None:
                logger.info(message, *args)
            else:
                logger.info(message + " (repeated=%d in %.0fs, suspended_count=%d)", *args, held["count"],
                            time.monotonic() - held["since"], held["suspended"])

    def flush_blocked(self):
        logger = getattr(self.controller, "logger", None)
        if logger is None:
            return
        with self._log_lock:
            now = time.monotonic()
            for reason, held in self._suppressed.items():
                logger.info("local action blocked summary: reason=%s repeated=%d in %.0fs, suspended_count=%d",
                            reason, held["count"], now - held["since"], held["suspended"])
                self._logged_at[reason] = now
            self._suppressed.clear()

    def displays(self):
        """Stable display keys, plus the crossing map's display index for each of them.

        Actions drawn on the Crossing map carry the map's display index ("0"), while the pointer
        feed is keyed by display UUID. Without the index entries no map-drawn action matches any
        display and none of them ever fires. UUID keys come first so a lookup by pointer position
        keeps the stable key.
        """
        return local_actions.action_displays(desktop_mac.stable_display_map(), desktop_mac.display_map())

    def pointer(self):
        return desktop_mac.cursor_position()

    def place(self, position):
        desktop_mac.set_cursor_position(*position)
        self.controller._local_screens_pointer = position
        self.controller._local_action_pointer = position

    def physical_held(self):
        source = Quartz.kCGEventSourceStateCombinedSessionState
        flags = Quartz.CGEventSourceFlagsState(source)
        mask = (Quartz.kCGEventFlagMaskControl | Quartz.kCGEventFlagMaskAlternate |
                Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskShift)
        buttons = any(Quartz.CGEventSourceButtonState(source, index) for index in range(5))
        return buttons, bool(flags & mask)

    def hotkey_released(self, chord):
        source = Quartz.kCGEventSourceStateCombinedSessionState
        buttons, modifiers = self.physical_held()
        if buttons or modifiers:
            return False
        if any(Quartz.CGEventSourceKeyState(source, code) for code in range(128)):
            return False
        with input_injector_mac._state_lock:
            injected = bool(input_injector_mac._mods_down or input_injector_mac._held_codes
                            or input_injector_mac._buttons_down)
        return not injected

    def refresh(self):
        if self.detector is not None:
            self.observation = self.detector()
            self.observed_at = time.monotonic()

    def machine_zones(self, displays):
        controller = self.controller
        transient = desktop_mac.display_map()
        result = []
        for way in self.reserved_ways:
            keys = [key for key, rect in displays.items()
                    if way.display is None or rect == transient.get(str(way.display))]
            for key in keys:
                if "edge" in way.methods or "part" in way.methods:
                    spans = [way.contact_span or (0, 1)] if "edge" in way.methods else [
                        (index / 3, (index + 1) / 3) for index, part in enumerate(return_edge.PARTS)
                        if part in way.parts]
                    result.extend(dict(display=key, edge=way.edge, shape="edge", span=span, peer=way.peer)
                                  for span in spans)
                if "corner" in way.methods:
                    result.append(dict(display=key, edge=way.edge, shape="corner", corner=way.corner,
                                       peer=way.peer))
                if "notch" in way.methods and controller.notch_range is not None:
                    rect = displays[key]
                    left, right = controller.notch_range
                    if rect.x <= left < right <= rect.right:
                        result.append(dict(display=key, edge="top", shape="edge", peer=way.peer,
                                           span=[(left-rect.x)/rect.width, (right-rect.x)/rect.width]))
        return result

    def state(self, *, log_blocked=True):
        controller = self.controller
        displays = self.displays()
        buttons, modifiers = self.physical_held()
        pointer = self.pointer()
        key = next((key for key, rect in displays.items()
                    if rect.x <= pointer[0] <= rect.right and rect.y <= pointer[1] <= rect.bottom), None)
        observation = self.observation if time.monotonic() - self.observed_at < .25 else {}
        fullscreen = observation.get("fullscreen", "unknown")
        if observation.get("display") != key:
            fullscreen = "unknown"
        permitted = macos_compat.post_event_access(Quartz, ApplicationServices)
        locked = self.suspended or observation.get("locked", True)
        if log_blocked:
            if not permitted:
                self._log_blocked("permission", "local action blocked: post-event permission is not granted")
            if locked:
                self._log_blocked("locked", "local action blocked: session is locked or suspended (suspended=%s)",
                                  self.suspended)
            if not displays or key is None:
                self._log_blocked("topology", "local action blocked: pointer outside display topology")
        cfg = controller.cfg.crossing
        return dict(machine_zones=self.machine_zones(displays), fullscreen=fullscreen,
                    fullscreen_hold=bool((cfg.get("hold_full_screen") or cfg.get("own_screens_hold_full_screen"))
                                         and controller._full_screen_app),
                    app=observation.get("app", ""), window=observation.get("window"),
                    paused=controller.crossing_held or controller.redirecting,
                    remote_hotkey_allowed=(controller.redirecting and not controller.crossing_held
                                           and getattr(controller, "_display_peer_visit", None) is None),
                    locked=locked,
                    permission=permitted, buttons=buttons, modifiers=modifiers,
                    effects=cfg.get("glow", True), topology=tuple(sorted(displays.items())),
                    supported=("switch", "escape", "wrap", "shell", "ssh"), terminal=None,
                    resistance_px=cfg.get("resistance_px", 120))

    def switch(self, decision):
        topology = tuple(sorted(self.displays().items()))
        context = self.observation.get("window"), self.observation.get("app")
        AppHelper.callAfter(self._switch_main, decision, topology, context)
        return "queued"

    def remote_session(self, peer):
        link = self.controller._peers_up.get(peer)
        if link is not None and link.live() and protocol.DESKTOP_ACTION_CAPABILITY in link.caps:
            return link.desktop_action_session()
        responder = self.controller.responder
        return responder.desktop_action_session(protocol.read_id(peer)) if responder is not None else None

    def remote(self, decision):
        if not decision.peer or not self.controller.send_desktop_action(
                decision.peer, decision.action["action"], decision.action.get("desktop")):
            return "unsupported"
        return "accepted"

    def handoff(self, decision):
        row = decision.action
        controller = self.controller
        rect = self.displays().get(row["display"])
        point = self.pointer()
        if rect is None:
            self._log_blocked("topology", "local action handoff skipped: display missing from topology")
            return "unsupported"
        if (self.controller.receiving or not decision.peer
                or row.get("edge") not in return_edge.EDGES
                or not (rect.x <= point[0] <= rect.right and rect.y <= point[1] <= rect.bottom)):
            return "unsupported"
        bounds, displays = controller._current_desktop_bounds(), controller._current_displays()
        route = crossing.CrossingEngine(ways=controller.crossing.ways)
        selected = route._target(*point, bounds, controller.notch_range, displays=displays,
                                 ready=lambda peer: peer == decision.peer and controller._crossing_ready(peer))
        if selected is None or selected[0] != row["edge"]:
            return "unsupported"
        way = route._selected_way
        source_bounds = bounds
        if way is not None and way.display is not None and displays is not None:
            if not str(way.display).isdigit() or int(way.display) >= len(displays):
                return "unsupported"
            source_bounds = displays[int(way.display)]
        offset = route._landing_offset(route._offset(row["edge"], point, source_bounds), way)
        target_display = way.target_display if way is not None else None
        side = (way.target_side or return_edge.OPPOSITE[row["edge"]]) if target_display else None
        if not controller.set_redirecting(
                True, edge=return_edge.OPPOSITE[row["edge"]], offset=offset,
                peer=decision.peer, reason="desktop continuation",
                display=target_display, side=side):
            return "failed_unknown"
        return "accepted"

    def _switch_main(self, decision, topology, context):
        runtime = self.controller.local_actions
        if not runtime.request_active(decision.request_id):
            return
        self.refresh()
        state = self.state()
        blocked = (state["paused"] or state["locked"] or not state["permission"]
                   or state["buttons"] or state["modifiers"]
                   or state["topology"] != topology
                   or context != (self.observation.get("window"), self.observation.get("app")))
        row = decision.action
        rect = self.displays().get(row["display"])
        point = self.pointer()
        blocked = blocked or rect is None or not (
            rect.x <= point[0] <= rect.right and rect.y <= point[1] <= rect.bottom)
        if row["action"] == "escape":
            blocked = blocked or (self.observation.get("fullscreen") != "confirmed"
                                  or self.observation.get("display") != row["display"]
                                  or self.observation.get("app") in runtime.config["excluded_apps"]
                                  or not runtime.config["setup_checked"].get(row["target"]))
        if blocked:
            if not state["permission"]:
                self._log_blocked("permission", "local action blocked: post-event permission is not granted")
            if state["locked"]:
                self._log_blocked("locked", "local action blocked: session is locked or suspended")
            if (state["topology"] != topology or rect is None
                    or not (rect.x <= point[0] <= rect.right and rect.y <= point[1] <= rect.bottom)):
                self._log_blocked("topology", "local action blocked: display missing or topology changed")
            runtime.complete(decision.request_id, "failed_unknown")
            return
        try:
            # The injector owns this lock; a peer cannot add a held key between the check and post.
            with runtime._lock, input_injector_mac._state_lock:
                if not runtime.request_active(decision.request_id):
                    return
                if self.controller.crossing_held or self.controller.redirecting or any(self.physical_held()):
                    runtime.complete(decision.request_id, "failed_unknown")
                    return
                if (input_injector_mac._mods_down or input_injector_mac._held_codes
                        or input_injector_mac._buttons_down):
                    runtime.complete(decision.request_id, "failed_unknown")
                    return
                if row['action'] == 'shell':
                    status = shell_windows_mac.activate(row['shell'])
                else:
                    local_actions.inject_chord(input_injector_mac.inject_key, decision.chord)
                    status = 'accepted'
            if status == 'queued':
                AppHelper.callLater(.05, self._shell_completion, decision.request_id, row['shell'], time.monotonic() + 1.5)
            else:
                runtime.complete(decision.request_id, status)
        except Exception:
            self.controller.logger.exception("local Space shortcut failed")
            runtime.complete(decision.request_id, "failed_unknown")

    def _shell_completion(self, request_id, target, deadline):
        runtime = self.controller.local_actions
        if not runtime.request_active(request_id):
            return
        try:
            observed = shell_windows_mac.observed(target)
        except Exception:
            runtime.complete(request_id, 'failed_unknown')
            return
        if observed:
            runtime.complete(request_id, 'observed')
        elif time.monotonic() >= deadline:
            runtime.complete(request_id, 'failed_unknown')
        else:
            AppHelper.callLater(.05, self._shell_completion, request_id, target, deadline)

    def feedback(self, decision):
        self.status = decision.kind
        row = decision.action
        if row is None:
            return
        rect = self.displays().get(row["display"])
        if rect is None:
            self._log_blocked("topology", "local action feedback skipped: display missing from topology")
            return
        callback = self.controller.on_local_screens
        if callback is not None and row.get("edge"):
            position = decision.position or self.pointer()
            crossed = (decision.kind == "wrap" or
                       decision.kind in ("accepted", "observed") and decision.position is not None)
            callback(return_edge.CROSS if crossed else return_edge.HOLD,
                     return_edge.OPPOSITE[row["edge"]] if crossed else row["edge"],
                     decision.pressure, position, self.controller.cfg.crossing.get("resistance_px", 120),
                     (rect.x, rect.y, rect.right + 1, rect.bottom + 1))

    def save(self, config):
        AppHelper.callAfter(self._save_main, copy.deepcopy(config))

    def _save_main(self, config):
        if self.controller.local_actions.config != config:
            return
        self.controller.cfg.virtual_desktops = config
        if self.persist is not None:
            self.persist()
