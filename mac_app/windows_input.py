"""The other direction: other machines' keyboards and pointers arriving on this Mac.

A listener on this Mac's port running core.receiver.LinkResponder, the responder the other
desktops run, with this Mac's own injector, clipboard and display geometry handed to it. Nothing
about the protocol or the crossing is duplicated here; this module is only the wiring that says
which platform's modules to use and what to do when input arrives.

The two directions never overlap. The responder's `owner_callback` tells the controller when a
machine has taken this Mac or let it go, which stops the controller's own tap from reading a
pointer another machine is moving as a push against this Mac's edge, and the controller's owner
tells the responder whether this Mac's own input is away, which it refuses a take for.
"""

import json
import logging
import threading

import clipboard_mac
import crossing
import desktop_mac
import hardware_mac
import input_injector_mac
import no_unlock
from core import protocol
from core import media_key_policy
from core import key_routes
from core import feature_flags
from core import peerlist
from core import receiver
from core.receive_awake import ReceiveAwake
from core import settings_sync
from core.receiver import LinkResponder, ServerState

LOGGER = logging.getLogger("Beamer")


class WindowsInput:
    """Owns the listener and keeps it in step with the settings. `sync` is called from the status
    tick, so a port, a pairing or a switch changed in the window takes effect without anyone
    restarting Beamer."""

    def __init__(self, controller, logger=None, arrangement_callback=None, pressure_callback=None, arrival_callback=None,
                 arrival_peer_callback=None, response_time_callback=None, accessibility_granted=None,
                 session_front=None):
        self._controller = controller
        self._receive_awake = ReceiveAwake()
        self._logger = logger or LOGGER
        # A peer can change the arrangement too, and it reaches this Mac over whichever of the two
        # links is up: this one, or the Mac's own, which bridge.py handles. Both end at the same
        # handler in the app, called with (peer, edge, set_at, by, way_back, way_back_by).
        self._arrangement_callback = arrangement_callback
        self._lock = threading.RLock()
        self._running_for = None
        self._session_away = False
        self._speeds = None
        self._armed_for = None
        self.state = ServerState.STOPPED
        self.detail = "Not listening"
        self.settings_callback = None
        self.speeds_callback = None
        self.phone_layout_callback = None
        self.pointer_style_callback = None
        self.paired_callback = None
        self.server = LinkResponder(
            controller.book,
            controller.identity,
            reverse_enabled=feature_flags.ANDROID_REVERSE_ENABLED,
            reverse_changed=controller.reverse_changed,
            reverse_message=controller.reverse_message,
            audio_service=getattr(controller, "audio_service", None),
            headless_service=getattr(controller, "headless_service", None),
            portal_peek_service=getattr(controller, 'portal_peek_service', None),
            screen_view_service=getattr(controller, 'screen_view_service', None),
            app_beam_service=getattr(controller, 'app_beam_service', None),
            shortcuts_provider=lambda: controller.file_settings().get('mobile_shortcuts'),
            video_service=getattr(controller, 'video_service', None),
            screen_stream_service=getattr(controller, 'screen_stream_service', None),
            status_callback=self._on_status,
            response_time_callback=response_time_callback,
            media_keys_allowed=lambda: media_key_policy.permits_receive(
                controller.cfg.crossing.get("media_policy", media_key_policy.DEFAULT)),
            media_setup=lambda: getattr(controller, "paired_setup", None),
            media_keys_send_allowed=lambda: media_key_policy.permits_send(
                controller.cfg.crossing.get("media_policy", media_key_policy.DEFAULT)),
            media_keys_follow_pointer=lambda: media_key_policy.follows_pointer(
                controller.cfg.crossing.get("media_policy"), getattr(controller.cfg, "media_route_mode", "")),
            media_grants_allowed=lambda: media_key_policy.grants_allowed(
                controller.cfg.crossing.get("media_policy"), getattr(controller.cfg, "media_route_mode", "")),
            injector=input_injector_mac,
            accessibility_granted=accessibility_granted,
            session_front=session_front,
            desktop=desktop_mac,
            cursor_concealment=lambda: getattr(controller.cfg, 'cursor_concealment', False),
            clipboard=clipboard_mac,
            clipboard_settings=controller.clipboard_settings,
            clipboard_progress=controller._clipboard_progress,
            clipboard_files=controller.clipboard_files,
            unlock=no_unlock,
            hardware=hardware_mac.hardware_address_towards,
            # The machine this Mac's input is on, as bytes, so a `busy` refusal can name it.
            away=lambda: controller.owner.on and (protocol.read_id(controller.owner.on) or True),
            zones=controller.book.zones,
            notch_span=lambda: controller.notch_range,
            owner_callback=self._on_owner,
            independent_sources=lambda: controller.cfg.independent_sources,
            input_sources=self._input_sources,
            key_routes=lambda: getattr(controller.cfg, "key_routes", {}),
            key_route_sources=lambda: getattr(controller.cfg, "key_route_sources", {}),
            key_route_links=controller._key_route_links,
            key_notice=lambda peer, key, reason: controller._alert(
                "Beamer", key_routes.refusal_text(key, reason, controller._name_of(peer))),
            # The crossing effects: the push home through a zone, and a peer's pointer landing
            # here. Both fire on a link's thread; the app marshals them.
            pressure_callback=pressure_callback,
            arrival_callback=arrival_callback,
            arrival_peer_callback=arrival_peer_callback,
            arrangement_callback=self._on_arrangement,
            settings_callback=self._on_settings,
            group_callback=lambda peer, message: getattr(controller.book, "group_runtime", None)
                and controller.book.group_runtime.handle(peer, message),
            desktop_action_callback=controller.receive_desktop_action,
            phone_layout_callback=self._on_phone_layout,
            pointer_style_callback=self._on_pointer_style,
            beam_endpoint=getattr(controller, 'beam_endpoint', None),
            paired_callback=self._on_paired,
            identify_callback=controller.receive_identify_screens,
            link_callback=self._on_link,
            file_callback=controller.file_transfers.receive,
            local_motion=controller.local_actions.motion,
            local_motion_enabled=lambda: controller.local_actions.enabled,
            announce=self._announce,
        )
        controller.responder = self.server
        controller.send_peer_home = self.server.send_home
        # Pause crossing and the full-screen hold are about this screen: a peer's pointer does not
        # go onward or home through a held edge either.
        self.server.edges_held = lambda: (
            controller.crossing_held or controller.drawing_hold or controller.full_screen_app is not None)
        self.server.local_motion_cancel = controller.local_actions.cancel
        self.server.local_crossing_paused = lambda: controller.crossing_paused

    @property
    def receiving(self) -> bool:
        return bool(self._controller.receiving)

    @property
    def listen_fault(self) -> str:
        if self.state is ServerState.ERROR and self.server.listening_port is None:
            return self.detail
        return ""

    def _input_sources(self):
        cfg = self._controller.cfg
        return {"keyboard": cfg.keyboard_source, "mouse": cfg.pointer_source}

    @property
    def peer_settings(self):
        """Whether a machine linked to this Mac keeps Same on all machines; None while none is, or
        none has told."""
        desktops = {protocol.read_id(peer.get("id")) for peer in peerlist.desktops(self._controller.book.peers())}
        known = [self.server.caps_of(peer) for peer in self.server.links() if peer in desktops]
        known = [caps for caps in known if caps is not None]
        return any("settings" in caps for caps in known) if known else None

    def session_changed(self, front, cfg) -> None:
        self._session_away = not front
        if front:
            self.sync(cfg)
            return
        self.server.session_left()
        self.stop()

    def sync(self, cfg) -> None:
        if self._session_away:
            return
        self._controller.crossing_displays_changed()
        self.server.input_sources_changed()
        speeds = (cfg.pointer_speed, cfg.scroll_speed, cfg.reverse_scroll)
        if self.server.input_scale is None or speeds != self._speeds:
            self._speeds = speeds
            self.server.input_scale = receiver.InputScale(*speeds)
            if self.speeds_callback is not None:
                # Telling followers is secondary; a send fault must not stop this listener's own restart.
                try:
                    self.speeds_callback()
                except Exception:
                    self._logger.exception("A speed change could not be shared with following Nodes")
        wanted = self._controller.own_port
        with self._lock:
            if wanted == self._running_for and self.server.listening:
                # Only when the peers or the zones changed: re-arming starts every push over, and
                # this runs on the status tick while another machine may be pushing through a zone.
                held = self._held()
                if held != self._armed_for:
                    self._armed_for = held
                    self.server.peers_changed()
                    self.server.rearm()
                return
            if not wanted:
                return
            if self._running_for is not None:
                self.server.stop()
            self._running_for = wanted
            self._armed_for = self._held()
        try:
            self._receive_awake.close()
            self._receive_awake = ReceiveAwake()
            self.server.start(wanted)
        except Exception:
            self._logger.exception("The listener for other machines' input could not start")

    def _held(self):
        """What the responder arms and answers from: the peers' ids, tokens, sides and switches, and the zones."""
        book = self._controller.book
        with book.lock:
            settings = book._load() or {}
            peers = tuple((p.get("id"), p.get("token"), p.get("side"), p.get("allow_drive"), p.get("in_use", True))
                          for p in settings.get("peers", ()))
            return peers, json.dumps(settings.get("zones", []), sort_keys=True)

    def stop(self) -> None:
        with self._lock:
            self._running_for = None
        try:
            self.server.stop()
        finally:
            self._receive_awake.close()
        self._controller.set_receiving(False)
        try:
            input_injector_mac.release_all()
        except Exception:
            self._logger.exception("Could not release the keys another machine was holding")

    def _outbound_up(self, peer_id: bytes) -> bool:
        link = self._controller._peers_up.get(protocol.id_text(peer_id))
        return link is not None and link.live()

    def send_arrangement(self, peer: str, mac_edge: str, set_at: int, by=None) -> bool:
        """Tell `peer` (a b64 id) which edge of this Mac faces it, as the controller's send_arrangement
        does, over the link it opened to this Mac, when this Mac has none open to it (WIRE.md section 3,
        "Which link"). False when it has no link here either, which is not a failure worth reporting."""
        ident = protocol.read_id(peer)
        if ident is None or self._outbound_up(ident):
            return False
        author = protocol.read_id(by) or bytes(self._controller.identity()["id"])
        return self.server.send(ident, protocol.arrangement_v6(mac_edge, int(set_at), author,
                                                               way_back=self._controller.way_back(peer),
                                                               way_back_by=protocol.read_id(self._controller.way_back_by(peer))))

    def send_settings(self, data, source=None) -> bool:
        """This Mac's settings state to every machine linked to it that keeps it and that this Mac
        has no link open to, `source` (a b64 id, the machine a newer state came from) excepted."""
        source = protocol.id_text(source) if isinstance(source, bytes) else source
        sent = False
        desktops = {protocol.read_id(peer.get("id")) for peer in peerlist.desktops(self._controller.book.peers())}
        for peer in self.server.links():
            if peer not in desktops:
                continue
            caps = self.server.caps_of(peer)
            if protocol.id_text(peer) == source or caps is None or "settings" not in caps or self._outbound_up(peer):
                continue
            sent = self.server.send(peer, protocol.settings_msg(settings_sync.for_capabilities(
                data, caps, own_id=protocol.id_text(self._controller.identity()["id"])))) or sent
        return sent

    def _announce(self, peer: bytes):
        """What this Mac tells a machine the moment it links in: where the two sit, its settings
        state, and who else this Mac has, unless this Mac has a link of its own open to it (that
        link carries them)."""
        if self._outbound_up(peer):
            if "profiles" in (self.server.caps_of(peer) or ()):
                self._controller.send_desk_to(protocol.id_text(peer))
            return []
        text = protocol.id_text(peer)
        entry = next((item for item in self._controller.book.peers() if item.get("id") == text), None)
        if entry is None:
            return []
        messages = []
        if entry.get("send") is True:
            ids = [protocol.read_id(ident) for ident in peerlist.paired_ids(
                self._controller.book.peers(), exclude=text)]
            messages.append(protocol.paired_msg(ids))
        for message in messages:
            self.server.send(peer, message)
        messages = []
        if entry.get("port") != 0:
            self._controller.crossing_link_up(text)
        caps = self.server.caps_of(peer) or frozenset()
        self._controller.profiles_capable()
        self._controller.reset_desk_peer(text)
        if entry.get("port") != 0 and "profiles" in caps:
            self._controller.send_desk_to(text)
        if entry.get("port") != 0 and "settings" in caps and "layout" not in caps:
            messages += [dict(m, data=settings_sync.for_capabilities(
                m.get("data", {}), caps, own_id=protocol.id_text(self._controller.identity()["id"])))
                         for m in self._controller.announce() if m.get("type") == protocol.MSG_SETTINGS]
        return messages

    def _on_link(self, peer, up):
        runtime = getattr(self._controller.book, "group_runtime", None)
        if runtime is not None:
            runtime.connection(peer, up, self.server.group_caps_of(peer), route="inbound")
        self._controller.file_link_changed(peer, up)
        if up:
            self._controller.profiles_capable()
        if up or not self._outbound_up(peer):
            self._controller.reset_desk_peer(protocol.id_text(peer))
        notify = getattr(self._controller, "on_inbound_link", None)
        if callable(notify):
            notify(peer, up)
        callback = getattr(self._controller, "on_status_change", None)
        if callback is not None:
            callback()

    def _on_arrangement(self, peer, read) -> None:
        if self._arrangement_callback is None:
            return
        args = (protocol.id_text(peer), read["edge"], read["set_at"], protocol.id_text(read["by"]),
                read.get("way_back"))
        if read.get("way_back_by"):
            args += (protocol.id_text(read["way_back_by"]),)
        self._arrangement_callback(*args)

    def _on_settings(self, peer, data) -> None:
        desktops = {protocol.read_id(entry.get("id")) for entry in peerlist.desktops(self._controller.book.peers())}
        if peer in desktops and self.settings_callback is not None:
            self.settings_callback(data, protocol.id_text(peer))

    def _on_phone_layout(self, peer, message) -> None:
        if self.phone_layout_callback is not None:
            self.phone_layout_callback(protocol.id_text(peer), message)

    def _on_pointer_style(self, state) -> bool:
        if self.pointer_style_callback is None:
            return False
        return self.pointer_style_callback(state) is not False

    def _on_paired(self, peer, ids) -> None:
        self._controller.book.store_paired(protocol.id_text(peer), [protocol.id_text(ident) for ident in ids])
        if self.paired_callback is not None:
            self.paired_callback(protocol.id_text(peer), [protocol.id_text(ident) for ident in ids])

    def _on_status(self, state, detail) -> None:
        self.state = state
        self.detail = detail
        callback = getattr(self._controller, "on_status_change", None)
        if callback is not None:
            callback()

    def _on_owner(self, peer) -> None:
        self._receive_awake.update(peer is not None)
        # The responder itself releases whatever the owner was holding before this fires.
        previous = self._controller.driver
        self._controller.driver = protocol.id_text(peer) if peer is not None else None
        self._controller.set_receiving(peer is not None)
        pending = getattr(self._controller, "_drag19_pending_owner_request", None)
        trace_owner_state = getattr(self._controller, "_drag19_trace_owner_state", None)
        if (pending is not None and previous == pending.get("owner_peer") and peer is None):
            if trace_owner_state is not None:
                trace_owner_state(
                    "owner_request_reply", caller="mac_app.windows_input.InputServer._on_owner",
                    request=pending.get("request"), reply="owner_transition_to_home",
                    trace_id=pending.get("trace_id"), owner_peer=previous,
                    peer=pending.get("peer"), edge=pending.get("edge"), event=pending.get("event", {}))
            self._controller._drag19_pending_owner_request = None
        elif trace_owner_state is not None:
            trace_owner_state("owner_state_changed", caller="mac_app.windows_input.InputServer._on_owner",
                              previous_owner=previous, new_owner=self._controller.driver)
        callback = getattr(self._controller, 'on_status_change', None)
        if previous != self._controller.driver and callback is not None:
            callback()
