"""Local platform adapter; no workspace identity or chord enters peer settings."""

import logging
import sys
import time
import shell_windows
from contextlib import nullcontext

from core import local_actions, protocol, return_edge, virtual_desktops

LOGGER = logging.getLogger(__name__)


class Backend:
    def __init__(self, app, parts):
        self.app = app
        self.parts = parts
        self.hold_position = None
        self.pending = None
        self.runtime = None
        self.lock_checked_at = float("-inf")
        self.lock_available = None

    def displays(self):
        reader = getattr(self.parts.desktop, "local_display_map", None)
        if not callable(reader) or self.parts.WAYLAND:
            return {}
        config = self.app._config
        tile = getattr(config, "layout", {}).get(getattr(config, "machine_id", ""), {})
        return local_actions.action_displays(reader(), self.parts.desktop.display_map(), tile)

    def pointer(self):
        return self.parts.desktop.cursor_position()

    def place(self, position):
        self.parts.desktop.set_cursor_position(*position)

    def machine_zones(self, displays):
        app = self.app
        peers = {entry.get("id"): entry for entry in app.sender._entries}
        indices = self.parts.desktop.display_map()
        rows = []
        for zone in app.sender._zone_list:
            if zone.get("kind") not in ("edge", "part", "corner"):
                continue
            if protocol.read_id(zone.get("peer")) is None:
                continue
            peer = peers.get(zone.get("peer"), {})
            if zone.get("off") or peer.get("in_use", True) is not True:
                continue
            edge = zone.get("side", peer.get("side"))
            if zone.get("kind") == "corner":
                edge = zone.get("edge")
            if edge not in return_edge.EDGES:
                continue
            keys = [key for key, rect in displays.items() if zone.get("display") is None or indices.get(zone["display"]) == rect]
            for key in keys:
                spans = [zone.get("contact_span", [0, 1])]
                if zone.get("kind") == "part":
                    low, high = zone.get("contact_span", [0, 1])
                    spans = [(max(low, index/3), min(high, (index+1)/3)) for index, part in enumerate(return_edge.PARTS)
                             if part in zone.get("parts", []) and max(low, index/3) < min(high, (index+1)/3)]
                for span in spans:
                    rows.append(dict(display=key, edge=edge, name=peer.get("name", ""), peer=zone.get("peer"), shape="corner" if zone.get("kind") == "corner" else "edge",
                                     corner=zone.get("corner"), span=span,
                                     contact_span=zone.get("contact_span"), target_span=zone.get("target_span"),
                                     target_display=zone.get("target_display"), target_side=zone.get("target_side")))
        return rows

    def state(self):
        app = self.app
        config = app._config
        displays = self.displays()
        reader = getattr(self.parts.desktop, "local_action_state", None)
        observed = reader() if callable(reader) else dict(fullscreen="unknown")
        supported = (() if self.parts.WAYLAND else
                     ("switch", "wrap", "escape", "remote", "hotkey", "numbered")
                     if sys.platform.startswith("linux") else
                     ("switch", "wrap", "escape", "remote", "hotkey"))
        if not self.parts.WAYLAND:
            supported += ('shell', 'ssh')
        pointer = self.pointer()
        trigger = next((rect for rect in displays.values() if rect.x <= pointer[0] <= rect.right
                        and rect.y <= pointer[1] <= rect.bottom), None)
        if observed.get("fullscreen") == "confirmed" and observed.get("fullscreen_rect") != trigger:
            observed["fullscreen"] = "unknown"
        if observed.get("escape_supported") is False:
            supported = tuple(kind for kind in supported if kind != "escape")
        available = getattr(app.server, "available", None)
        secure = getattr(app.server, "_available", None)
        if callable(secure):
            available = secure
        locked = observed.get("locked", False) or callable(available) and not available()
        return dict(fullscreen=observed.get("fullscreen", "unknown"), app=observed.get("app", ""),
                    window=observed.get("window"), fullscreen_hold=bool(config and
                        (config.hold_full_screen or config.own_screens_hold_full_screen) and app.sender._full_screen_app),
                    buttons=observed.get("buttons", False) or bool(app.sender._buttons_held),
                    modifiers=observed.get("modifiers", False) or bool(app.sender._keys_down),
                    paused=app.sender.crossing_held or app.sender.redirecting,
                    remote_hotkey_allowed=app.sender.redirecting and not app.sender.crossing_held,
                    locked=bool(locked),
                    permission=not self.parts.WAYLAND, effects=bool(config and config.edge_glow),
                    topology=tuple(sorted(displays.items())), machine_zones=self.machine_zones(displays),
                    resistance_px=config.crossing_resistance_px if config else 120, supported=supported)

    def switch(self, decision):
        injector = self.parts.injector
        lock = getattr(injector, "_state_lock", getattr(injector, "_lock", None))
        with lock if lock is not None else nullcontext():
            return self._switch_locked(decision)

    def _switch_locked(self, decision):
        row = decision.action
        if not self._input_ready():
            return "failed_unknown"
        if row['action'] == 'shell':
            status = shell_windows.activate(row['shell'], wayland=self.parts.WAYLAND)
            if status == 'queued':
                self.shell_pending = (decision.request_id, row['shell'], time.monotonic() + 1.5)
            return status
        state = self.state()
        if row["action"] == "escape" and state["fullscreen"] != "confirmed":
            return "failed_unknown"
        direction = (row.get("target", "normal") if row["action"] == "escape" else
                     row.get("desktop") if row["action"] == "desktop" else row["action"])
        switch = getattr(self.parts.desktop, "switch_workspace", None)
        if callable(switch) and (direction in ("next", "previous") or
                                 type(direction) is int and 1 <= direction <= 16 and not self.parts.WAYLAND):
            status, target = switch(direction, escape=row["action"] == "escape")
            if target is not None:
                self.pending = (decision.request_id, target)
                if status == "accepted" and row.get("shape") == "edge" and direction in ("next", "previous"):
                    return "queued"
            return status
        if row["action"] == "desktop":
            key = str(direction)
            config = self.runtime.config
            if not config["numbered_checked"].get(key):
                return "unsupported"
            chord = config["numbered_shortcuts"].get(key)
            if not chord:
                return "unsupported"
            local_actions.inject_chord(self.parts.injector.inject_key, chord)
            return "accepted"
        if row["action"] == "escape" and not self.runtime.config["setup_checked"].get(direction):
            return "unsupported"
        local_actions.inject_chord(self.parts.injector.inject_key, decision.chord)
        return "accepted"

    def remote_session(self, peer):
        ident = protocol.read_id(peer)
        link = self.app.sender.links._link(ident)
        if link is not None and link.live() and protocol.DESKTOP_ACTION_CAPABILITY in link.caps:
            return link.desktop_action_session()
        return self.app.server.desktop_action_session(ident)

    def remote(self, decision):
        if (self.parts.WAYLAND or not self._input_ready(
                allow_redirecting=decision.action.get("shape") == "hotkey")):
            return "failed_unknown"
        row = decision.action
        peer = decision.peer or row.get("peer")
        action = row.get("action")
        desktop = row.get("desktop") if action == "desktop" else None
        return "accepted" if peer and self.app.send_desktop_action(peer, action, desktop) else "failed_unknown"

    def hotkey_released(self, _chord):
        sender = self.app.sender
        return not sender._jump_pressed and not sender._jump_modifiers

    def handoff(self, decision):
        if self.parts.WAYLAND or self.app.sender.driven():
            return "unsupported"
        peer = protocol.read_id(decision.peer)
        if peer is None or not self._input_ready():
            return "failed_unknown"
        row = decision.action
        edge = row.get("edge")
        rect = self.displays().get(row.get("display"))
        if edge not in return_edge.EDGES or rect is None:
            return "unsupported"
        point = self.pointer()
        offset = return_edge.edge_offset(rect, edge, point)
        contact = None
        for zone in self.machine_zones({row["display"]: rect}):
            if (zone.get("peer") != decision.peer or zone.get("display") != row["display"]
                    or zone.get("edge") != edge or not virtual_desktops._overlap(row, zone, rect)):
                continue
            if zone["shape"] == "corner":
                left, top, right, bottom = virtual_desktops._footprint(zone, rect)
                along = point[1] if edge in ("left", "right") else point[0]
                if not ((top <= along <= bottom) if edge in ("left", "right") else (left <= along <= right)):
                    continue
            else:
                low, high = zone["span"]
                if not low <= offset <= high:
                    continue
            contact = zone
            break
        if contact is None:
            return "unsupported"
        if contact["shape"] == "corner":
            vertical, horizontal = contact["corner"].split("_")
            offset = (0.0 if vertical == "top" else 1.0) if edge in ("left", "right") else (0.0 if horizontal == "left" else 1.0)
        elif contact.get("contact_span") and contact.get("target_span"):
            low, high = contact["contact_span"]
            target_low, target_high = contact["target_span"]
            offset = target_low + max(0.0, min(1.0, (offset-low)/max(high-low, 1e-12))) * (target_high-target_low)
        arrival_edge = return_edge.OPPOSITE[edge]
        target_display = contact.get("target_display")
        target_side = contact.get("target_side") if target_display else None
        return ("accepted" if self.app.sender.go(peer, arrival_edge, offset,
                display=target_display, side=target_side) else "failed_unknown")

    def _input_ready(self, *, allow_redirecting=False):
        refresh_lock = getattr(self.parts.desktop, "refresh_lock_state", None)
        if callable(refresh_lock) and refresh_lock() is not False:
            return False
        injector = self.parts.injector
        injected = getattr(injector, "_state", None)
        if any(getattr(injector, name, ()) for name in ("_mods_down", "_named_down", "_char_vk_down", "_buttons_down")) or (
                injected is not None and any(getattr(injected, name, ()) for name in ("mods_down", "named_down", "chars_down"))):
            return False
        state = self.state()
        if (state["locked"] or state["paused"] and not (allow_redirecting and state["remote_hotkey_allowed"])
                or state["buttons"] or state["modifiers"] or not state["permission"]):
            return False
        return True

    def check_chord(self, chord):
        injector = self.parts.injector
        lock = getattr(injector, "_state_lock", getattr(injector, "_lock", None))
        with lock if lock is not None else nullcontext():
            if not self._input_ready():
                return "failed_unknown"
            local_actions.inject_chord(injector.inject_key, chord)
            return "accepted"

    def feedback(self, decision):
        self.hold_position = decision.position if decision.kind in ("hold", "cue") else None
        crossed = (decision.kind == "wrap" or
                   decision.kind in ("accepted", "observed") and decision.position is not None)
        row = decision.action
        if row is not None:
            edge = row.get("edge", "left")
            self.app.bridge.own_screens_pressure.emit(edge, decision.pressure, crossed,
                                                     row["display"], decision.position)

    def save(self, config):
        # Conflict latches are local intent; defer the disk write to the app's GUI thread.
        self.app.bridge.local_actions_changed.emit(config)

    def poll(self):
        pending = getattr(self, 'shell_pending', None)
        if pending is not None:
            request_id, target, deadline = pending
            if not self.runtime.request_active(request_id):
                self.shell_pending = None
            else:
                try:
                    observed = shell_windows.observed(target)
                except Exception:
                    observed = False
                if observed or time.monotonic() >= deadline:
                    self.shell_pending = None
                    self.runtime.complete(request_id, 'observed' if observed else 'failed_unknown')
        refresh_lock = getattr(self.parts.desktop, "refresh_lock_state", None)
        now = time.monotonic()
        if callable(refresh_lock) and now-self.lock_checked_at >= .5:
            self.lock_checked_at = now
            try:
                refresh_lock()
            except Exception:
                LOGGER.debug("Desktop lock state unavailable", exc_info=True)
            reader = getattr(self.parts.desktop, "local_lock_available", None)
            available = reader() if callable(reader) else False
            if available != self.lock_available:
                self.lock_available = available
                module = getattr(self.app, "local_actions_module", None)
                if module is not None:
                    module.reflect()
        if self.pending is None:
            return
        request_id, target = self.pending
        if not self.runtime.request_active(request_id):
            self.pending = None
        elif self.parts.desktop.workspace_observed(target):
            self.pending = None
            self.runtime.complete(request_id, "observed")
