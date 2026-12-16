"""Authenticated screen-view requests and bounded video-v1 desktop playout."""

from dataclasses import dataclass, field
import inspect
import logging
import select
import socket
import threading
import time
import uuid

from core import screen_view_contract as contract
from core import screen_ink
from core import video_contract
from core.audio_wire import endpoint
from core.video_congestion import VideoBudget, VideoSender
from core.video_playout import VideoReceiver

LOGGER = logging.getLogger(__name__)


def request_message(request_id, profile):
    return contract.validate(dict(type="screen_view_request", version=1,
                                  request=request_id, profile=profile))


def result_message(request_id, status, reason):
    return contract.validate(dict(type="screen_view_result", version=1,
                                  request=request_id, status=status, reason=reason))


def cancel_message(request_id):
    return contract.validate(dict(type="screen_view_cancel", version=1, request=request_id))


def _request_id():
    value = uuid.uuid4().hex
    while value == "0" * 32:
        value = uuid.uuid4().hex
    return value


@dataclass
class _Peer:
    ident: bytes
    local_id: bytes
    session: object
    video: object
    host: str
    name: str
    post: object
    caps: frozenset
    request: str = ""
    request_profile: str = ""
    request_direction: str = ""
    source_display: str = ""
    request_deadline: float = 0.0
    request_pending: bool = False
    media_pending: bool = False
    media_deadline: float = 0.0
    pending_result_seen: bool = False
    terminal: str = ""
    media_socket: object = None
    channel: object = None
    sender: object = None
    receiver: object = None
    decoder: object = None
    decoder_lock: object = field(default_factory=threading.Lock)
    decoder_offer: object = None
    frame_number: int = 0
    state_serial: int = 0
    generation: int = 0
    last_prompt: float = -float("inf")
    last_state: str = "unavailable"
    last_reason: str = "not-ready"
    latest_frame: tuple = None
    decode_tickets: set = field(default_factory=set)
    renew_at: float = 0.0
    safety_state_at: float = -float("inf")
    safety_observed_at: float = -float("inf")
    heartbeat_observed_at: float = -float("inf")
    offer_sent: bool = False
    video_owned: bool = False
    outbound: list = field(default_factory=list)
    available: object = None
    last_ink_at: float = -float("inf")


class ScreenViewService:
    """Per-application controller; callers attach only links admitted by PeerBook."""

    def __init__(self, *, source=None, decoder=None, on_state=None,
                 clock=time.monotonic, socket_factory=socket.socket,
                 start_worker=True):
        self.source = source
        self.decoder = decoder
        self.on_state = on_state
        self._ink_callback = None
        self.consent_pending = threading.Event()
        self._consent_callback = None
        self.clock = clock
        self.socket_factory = socket_factory
        self.lock = threading.RLock()
        self.budget = VideoBudget()
        self.peers = {}
        self._source_peer = None
        self._source_request = ""
        self._source_generation = 0
        self._last_source_peer = None
        self._last_source_prompt = -float("inf")
        self._prompt_times = {}
        self._callback_lock = threading.Lock()
        self._callback_owner = None
        self._source_events = {}
        self._unsafe_source_owner = None
        self._source_needs_idr = True
        self._decoder_cleanup = []
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker = None
        if start_worker:
            self._worker = threading.Thread(target=self._run, name="screen-view", daemon=True)
            self._worker.start()

    def can_view(self):
        return callable(self.decoder)

    def can_source(self):
        available = getattr(self.source, "available", None)
        observe_safety = getattr(self.source, "observe_safety", None)
        try:
            return callable(available) and available() is True and callable(observe_safety)
        except Exception:
            return False

    def set_consent_callback(self, callback):
        self._consent_callback = callback if callable(callback) else None

    def set_ink_callback(self, callback):
        self._ink_callback = callback if callable(callback) else None

    def capabilities(self, base=()):
        pair = (video_contract.CAPABILITY, contract.CAPABILITY)
        caps = [cap for cap in dict.fromkeys(base)
                if cap not in pair and cap != screen_ink.CAPABILITY]
        if self.can_view() or self.can_source():
            caps.extend(pair)
        if self.can_source():
            caps.append(screen_ink.CAPABILITY)
        return caps

    def attach(self, peer, session, peer_host, local_caps, peer_caps, post, *,
               name="Paired computer", available=lambda: True):
        if (not isinstance(peer, bytes) or len(peer) != 16 or peer == bytes(16)
                or not callable(post) or not isinstance(name, str)):
            return False
        bound = getattr(session, "_media_peer", None)
        if (bound is None or bound[1] != peer or getattr(session, "_media_revoked", True)
                or not contract.negotiated(tuple(local_caps), tuple(peer_caps))):
            return False
        try:
            video = session.video_session(local_caps, peer_caps, clock=self.clock)
            endpoint((peer_host, 1))
        except (ValueError, AttributeError):
            return False
        ident = peer.hex()
        with self.lock:
            if self._stop.is_set() or ident in self.peers:
                return False
            item = _Peer(peer, bound[0], session, video, peer_host, name, post,
                         frozenset(local_caps) & frozenset(peer_caps), available=available)
            item.post = lambda message: self._post(item, post, message)
            self.peers[ident] = item
        return True

    def owns(self, peer, *, session=None):
        with self.lock:
            item = self.peers.get(self._peer_key(peer))
            return bool(item is not None and (session is None or item.session is session)
                        and not getattr(item.session, "_media_revoked", True)
                        and (item.request or item.video_owned))

    def busy(self):
        return self._source_peer is not None or any(item.request for item in tuple(self.peers.values()))

    def may_send(self, peer, message, *, session=None):
        if not isinstance(message, dict):
            return False
        with self.lock:
            item = self.peers.get(self._peer_key(peer))
            if (item is None or session is not None and item.session is not session
                    or getattr(item.session, "_media_revoked", True)):
                return False
            if (message.get("type") in ("video_offer", "video_accept", "video_feedback")
                    or message.get("type") == "video_state" and message.get("safe") is True):
                if self._unsafe_source_owner == (self._peer_key(peer), item.request, self._source_generation):
                    return False
            return any(generation == item.generation and issued == message
                       for generation, issued in item.outbound)

    def _post(self, item, post, message):
        clean = (contract.validate(message) if message.get("type") in contract.TYPES
                 else video_contract.validate(message))
        with self.lock:
            if (self.peers.get(item.ident.hex()) is not item
                    or getattr(item.session, "_media_revoked", True)):
                return False
            item.outbound.append((item.generation, clean))
            del item.outbound[:-16]
        return bool(post(clean))

    @staticmethod
    def _available(item):
        try:
            return item.available() is True
        except Exception:
            return False

    def detach(self, peer, reason="link-lost", *, session=None):
        ident = self._peer_key(peer)
        with self.lock:
            item = self.peers.get(ident)
            if item is None or session is not None and item.session is not session:
                return False
            del self.peers[ident]
            item.generation += 1
            request_id = item.request or item.terminal
            self._clear_media(item, reason)
            if self._source_peer == ident:
                self._stop_source(reason, notify=False)
            item.last_state, item.last_reason = "stopped", reason
        self._report(ident, "stopped", reason, request=request_id, generation=item.generation)
        return True

    def request(self, peer, profile="expanded"):
        ident = self._peer_key(peer)
        if profile not in contract.PROFILES:
            raise ValueError("invalid screen-view profile")
        with self.lock:
            item = self.peers.get(ident)
            active_views = sum(
                1 for peer_item in self.peers.values()
                if peer_item.request_direction == "viewer" and peer_item.request
            )
            if (item is None or not self.can_view()
                    or video_contract.CAPABILITY not in item.caps
                    or contract.CAPABILITY not in item.caps
                    or item.request or item.request_pending or item.media_pending
                    or item.channel is not None or self._source_peer is not None
                    or not self._available(item)
                    or active_views >= 3):
                self._set_state(ident, "unavailable", "viewer-unavailable")
                return None
            request_id = _request_id()
            message = request_message(request_id, profile)
            item.generation += 1
            if not item.post(message):
                self._set_state(ident, "unavailable", "link-unavailable")
                return None
            item.request = request_id
            item.request_profile = profile
            item.request_deadline = self.clock() + contract.REQUEST_TIMEOUT_SECONDS
            item.request_pending = True
            item.pending_result_seen = False
            item.terminal = ""
            item.request_direction = "viewer"
            self._set_state(ident, "waiting", "approval-required")
        self._report(ident, "waiting", "approval-required")
        return request_id

    def cancel(self, peer, reason="viewer-stop", *, request_id=None):
        ident = self._peer_key(peer)
        notify = None
        with self.lock:
            item = self.peers.get(ident)
            if item is None or request_id is not None and item.request != request_id:
                return False
            request_id = item.request
            if not request_id:
                return False
            if item.request_direction == "source" and self._source_peer == ident:
                self._stop_source(reason, notify=True)
                return True
            if item.request_direction != "viewer":
                return False
            item.generation += 1
            item.request_pending = False
            item.terminal = request_id
            item.request = ""
            item.request_direction = ""
            self._clear_media(item, reason)
            self._set_state(ident, "stopped", reason)
            notify = item.post
        try:
            notify(cancel_message(request_id))
        except Exception:
            pass
        self._report(ident, "stopped", reason)
        return True

    def handle(self, peer, message, *, session=None):
        ident = self._peer_key(peer)
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == screen_ink.MESSAGE:
            clean = screen_ink.read(message)
            if clean is None:
                return False
            with self.lock:
                item = self.peers.get(ident)
                callback = self._ink_callback
                if (item is None or session is not None and item.session is not session
                        or getattr(item.session, "_media_revoked", True)
                        or screen_ink.CAPABILITY not in item.caps
                        or self._source_peer != ident
                        or self._source_request != clean["request"]
                        # Only once the phone's viewer accepted the stream: a request still
                        # waiting for approval on this desktop has seen nothing to draw on.
                        or item.request_direction != "source" or item.request != clean["request"]
                        or item.request_pending or item.media_pending or item.channel is None
                        or not callable(callback)):
                    return False
                now = self.clock()
                if now - item.last_ink_at < 2.0:
                    return False
                item.last_ink_at = now
                drawing = dict(peer=item.name, display=item.source_display,
                               width=clean["width"], height=clean["height"],
                               strokes=clean["strokes"])
            try:
                callback(drawing)
            except Exception:
                with self.lock:
                    if self.peers.get(ident) is item and item.last_ink_at == now:
                        item.last_ink_at = -float("inf")
                LOGGER.exception("Pocket drawing callback failed")
                return False
            return True
        if kind == "screen_view_request":
            with self.lock:
                item = self.peers.get(ident)
                if (item is None or session is not None and item.session is not session
                        or item.session._media_revoked):
                    return False
                try:
                    message = contract.validate(message)
                except (TypeError, ValueError):
                    return False
                accepted, approval = self._incoming_request(ident, item, message)
            if approval is not None:
                callback = self._consent_callback
                if callback is not None:
                    try:
                        callback(True)
                    except Exception:
                        self._declined(approval[0], approval[1], approval[2], "unavailable")
                        return accepted
                self._start_source_approval(*approval)
            return accepted
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or session is not None and item.session is not session
                    or item.session._media_revoked):
                return False
            if kind in contract.TYPES:
                try:
                    message = contract.validate(message)
                except (TypeError, ValueError):
                    return False
                if kind == "screen_view_result":
                    return self._incoming_result(ident, item, message)
                return self._incoming_cancel(ident, item, message)
            if kind == "video_offer":
                return self._incoming_offer(ident, item, message)
            if kind == "video_accept":
                return self._incoming_accept(ident, item, message)
            if kind == "video_state":
                return self._incoming_state(ident, item, message)
            if kind == "video_feedback":
                return self._incoming_feedback(ident, item, message)
        return False

    def result(self, peer, message):
        """Apply one validated source result to this peer's outstanding request."""
        ident = self._peer_key(peer)
        try:
            message = contract.validate(message)
        except (TypeError, ValueError):
            return False
        if message["type"] != "screen_view_result":
            return False
        with self.lock:
            item = self.peers.get(ident)
            return item is not None and self._incoming_result(ident, item, message)

    def is_current(self, peer, request_id, generation):
        ident = self._peer_key(peer)
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or item.request != request_id or item.generation != generation
                    or item.channel is None or item.receiver is None
                    or getattr(item.session, "_media_revoked", True)):
                return False
            try:
                return item.channel.check_live() is not False
            except (AttributeError, ValueError):
                return False

    def is_current_state(self, peer, request_id, generation):
        ident = self._peer_key(peer)
        with self.lock:
            item = self.peers.get(ident)
            return (item is not None and item.generation == generation
                    and (item.request == request_id
                         or not item.request and item.terminal == request_id))

    def is_request_current(self, peer, request_id):
        ident = self._peer_key(peer)
        with self.lock:
            item = self.peers.get(ident)
            return (item is not None and item.request == request_id
                    and item.request_direction == "viewer")

    def _incoming_request(self, ident, item, message):
        request_id = message["request"]
        if request_id == item.terminal or request_id == item.request:
            return False, None
        now = self.clock()
        self._prompt_times = {peer: when for peer, when in self._prompt_times.items()
                              if now - when < contract.SOURCE_PROMPT_INTERVAL_SECONDS}
        if (self._source_peer is not None or item.request or item.request_pending or item.channel is not None
                or not self._available(item)
                or any(peer.request_direction == "viewer" and peer.request
                       for peer in self.peers.values())
                or ident in self._prompt_times
                or now - item.last_prompt < contract.SOURCE_PROMPT_INTERVAL_SECONDS):
            item.terminal = request_id
            return self._send_result(item, request_id, "busy", "source-busy"), None
        if not self.can_source():
            item.terminal = request_id
            return self._send_result(item, request_id, "unavailable", "source-unavailable"), None
        self._source_peer = ident
        self._source_request = request_id
        self._source_generation += 1
        generation = self._source_generation
        item.last_prompt = self._last_source_prompt = now
        self._last_source_peer = ident
        self._prompt_times[ident] = now
        item.request = request_id
        item.request_direction = "source"
        item.request_profile = message["profile"]
        item.request_deadline = now + contract.REQUEST_TIMEOUT_SECONDS
        item.request_pending = True
        item.pending_result_seen = True
        item.generation += 1
        if not self._send_result(item, request_id, "pending", "approval-required"):
            self._source_peer = None
            self._source_request = ""
            item.request = ""
            item.request_direction = ""
            item.request_pending = False
            item.terminal = request_id
            return False, None
        self.consent_pending.set()
        self._set_state(ident, "waiting", "approval-required")
        return True, (ident, request_id, generation, item.name, message["profile"])

    def _start_source_approval(self, ident, request_id, generation, name, profile):
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or self._source_peer != ident or self._source_request != request_id
                    or generation != self._source_generation or not item.request_pending
                    or item.request != request_id or self.clock() >= item.request_deadline):
                return
            try:
                self.source.request_approval(
                    name, profile,
                    lambda approval: self._approved(ident, request_id, generation, approval),
                    lambda reason="declined": self._declined(ident, request_id, generation, reason),
                )
            except Exception:
                self._declined(ident, request_id, generation, "unavailable")

    def _approved(self, ident, request_id, generation, approval):
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or self._source_peer != ident or self._source_request != request_id
                    or generation != self._source_generation or not item.request_pending
                    or item.request != request_id or self.clock() >= item.request_deadline):
                return
            if not self.consent_pending.is_set():
                self._declined(ident, request_id, generation, "declined")
                return
            self.consent_pending.clear()
            try:
                sock = self._udp_socket()
                item.media_socket = sock
                item.frame_number = 0
                item.state_serial = 0
                item.safety_state_at = -float("inf")
                item.safety_observed_at = -float("inf")
                item.offer_sent = False
                item.latest_frame = None
                profile = approval.profile
                if profile != item.request_profile:
                    raise ValueError("approved profile changed")
                item.source_display = str(approval.display_id)
                source_start = self.source.start
                with self._callback_lock:
                    self._callback_owner = (ident, request_id, generation)
                    self._unsafe_source_owner = None
                    self._source_needs_idr = True
                    self._source_events.clear()
                source_options = {}
                try:
                    if "on_safe" in inspect.signature(source_start).parameters:
                        source_options["on_safe"] = lambda captured_ns: self._source_event(
                            "safe", ident, request_id, generation, captured_ns)
                except (TypeError, ValueError):
                    pass
                source_start(
                    approval,
                    lambda payload, keyframe, captured_ns: self._source_event(
                        "frame", ident, request_id, generation, payload, keyframe, captured_ns),
                    lambda reason: self._source_event(
                        "unsafe", ident, request_id, generation, reason),
                    **source_options,
                )
                if self._source_peer != ident or generation != self._source_generation:
                    return
                item.request_pending = False
                item.request_deadline = 0.0
                item.media_pending = True
                item.media_deadline = self.clock() + contract.REQUEST_TIMEOUT_SECONDS
                item.renew_at = 0.0
                self._set_state(ident, "preparing", "waiting-for-safe-frame")
                if item.latest_frame is not None:
                    self._offer_source_frame(ident, item, request_id, generation, item.latest_frame)
            except Exception:
                self._stop_source("source-start-failed", notify=True)
                self._set_state(ident, "unavailable", "source-start-failed")
        self._report(ident, "preparing", "media-negotiation")

    def _declined(self, ident, request_id, generation, reason):
        reason = self._reason(reason)
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or self._source_peer != ident or self._source_request != request_id
                    or generation != self._source_generation or not item.request_pending):
                return
            self._source_peer = None
            self._source_request = ""
            self.consent_pending.clear()
            item.request_pending = False
            item.terminal = request_id
            status = "declined" if reason == "declined" else "unavailable"
            self._send_result(item, request_id, status, reason)
            self.source.stop(reason)
            item.request = ""
            item.request_direction = ""
            self._set_state(ident, status, reason)
        self._report(ident, status, reason)

    def _incoming_result(self, ident, item, message):
        if item.request_direction != "viewer" or message["request"] != item.request:
            return False
        if message["status"] == "pending":
            if not item.request_pending or item.pending_result_seen:
                return False
            item.pending_result_seen = True
            self._set_state(ident, "waiting", message["reason"])
            return True
        if not item.request_pending and item.channel is None:
            return False
        if item.terminal == message["request"]:
            return False
        item.request_pending = False
        item.terminal = message["request"]
        item.request = ""
        item.request_direction = ""
        if message["status"] in ("declined", "unavailable", "busy", "stopped"):
            self._clear_media(item, message["reason"])
        self._set_state(ident, message["status"], message["reason"])
        self._report(ident, message["status"], message["reason"])
        return True

    def _incoming_cancel(self, ident, item, message):
        request_id = message["request"]
        if (item.request_direction == "source" and self._source_peer == ident
                and self._source_request == request_id):
            self._stop_source("viewer-cancel", notify=True)
            item.terminal = request_id
            item.request = ""
            item.request_pending = False
            item.request_direction = ""
            return True
        return request_id == item.terminal

    def _incoming_offer(self, ident, item, message):
        try:
            offer = video_contract.validate(message)
        except (TypeError, ValueError):
            return False
        renewal = (item.channel is not None and offer.get("grant") == item.channel.binding["grant"]
                   and item.request and not item.request_pending)
        if not (item.request_direction == "viewer" and
                ((item.request_pending and item.pending_result_seen and item.request) or renewal)):
            return False
        if not self.can_view():
            self.cancel(ident, "viewer-unavailable")
            return False
        try:
            sock = item.media_socket or self._udp_socket()
            item.media_socket = sock
            item.video_owned = True
            channel, accepted = item.video.accept(offer, peer_host=item.host,
                                                   port=sock.getsockname()[1])
            item.channel, item.receiver = channel, None
            item.generation += 1
            item.decode_tickets.clear()
            self._close_decoder(item)
            item.decoder_offer = (channel, accepted, offer["profile"], item.generation)
            item.request_pending = False
            item.media_pending = True
            item.media_deadline = self.clock() + 1.0
            self._set_state(ident, "preparing", "media-negotiation")
        except Exception:
            if item.request:
                self.cancel(ident, "offer-rejected")
            self._set_state(ident, "unavailable", "offer-rejected")
            return False
        self._report(ident, "preparing", "media-negotiation")
        return True

    def _incoming_accept(self, ident, item, message):
        if (item.request_direction != "source" or self._source_peer != ident
                or not item.request or not item.offer_sent
                or not (item.request_pending or item.media_pending)):
            return False
        try:
            accepted = video_contract.validate(message)
            channel = item.video.finish(accepted, peer_host=item.host)
            with self._callback_lock:
                if self._unsafe_source_owner == (ident, item.request, self._source_generation):
                    channel.revoke()
                    raise ValueError("source revoked during acceptance")
                item.channel = channel
            item.safety_state_at = -float("inf")
            item.heartbeat_observed_at = -float("inf")
            item.channel, item.sender = channel, None
            item.renew_at = self.clock() + 50.0
            item.request_pending = False
            item.request_deadline = 0.0
            item.media_pending = False
            item.media_deadline = 0.0
            self.source.request_keyframe()
            self._set_state(ident, "preparing", "safety-pending")
        except Exception:
            self._stop_source("acceptance-failed", notify=True)
            return False
        return True

    def _incoming_state(self, ident, item, message):
        if item.request_direction != "viewer" or item.channel is None or item.decoder is None:
            return False
        try:
            state = video_contract.validate(message)
            binding = item.channel.binding
            if (state["source"] != binding["source"] or state["destination"] != binding["destination"]
                    or state["stream"] != binding["stream"] or state["grant"] != binding["grant"]
                    or state["epoch"] != binding["epoch"] or state["source"] != ident
                    or state["destination"] != item.local_id.hex()):
                return False
            item.channel.observe(state)
        except (TypeError, ValueError):
            return False
        if state["state"] != "live":
            item.terminal = item.request
            item.request = ""
            item.request_direction = ""
            item.request_pending = False
            self._clear_media(item, state["reason"])
            self._set_state(ident, "stopped", state["reason"])
            self._report(ident, "stopped", state["reason"])
            return True
        if item.receiver is None:
            try:
                item.receiver = VideoReceiver(item.channel, self.budget, clock=self.clock)
            except (ValueError, RuntimeError):
                self.cancel(ident, "receiver-unavailable")
                return False
            item.media_pending = False
            item.media_deadline = 0.0
        return True

    def _incoming_feedback(self, ident, item, message):
        if item.sender is None:
            return False
        try:
            feedback = video_contract.validate(message)
            binding = item.channel.binding
            if (feedback["source"] != binding["source"]
                    or feedback["destination"] != binding["destination"]
                    or feedback["stream"] != binding["stream"]
                    or feedback["grant"] != binding["grant"]
                    or feedback["epoch"] != binding["epoch"]
                    or feedback["source"] != item.local_id.hex()
                    or feedback["destination"] != ident):
                return False
            item.sender.feedback(feedback)
        except (TypeError, ValueError):
            return False
        return True

    def _source_event(self, kind, ident, request_id, generation, *args):
        owner = (ident, request_id, generation)
        if kind == "frame":
            payload, keyframe, captured_ns = args
            if (not isinstance(payload, (bytes, bytearray, memoryview))
                    or not 0 < len(payload) <= 256 * 1024
                    or type(keyframe) is not bool or type(captured_ns) is not int
                    or captured_ns <= 0):
                kind, args = "unsafe", ("invalid-source-frame",)
            else:
                args = (bytes(payload), keyframe, captured_ns)
        with self._callback_lock:
            if self._callback_owner != owner:
                return
            if kind == "frame":
                pending = self._source_events.get("frame")
                if args[1]:
                    self._source_needs_idr = False
                elif self._source_needs_idr or pending is not None:
                    self._source_needs_idr = True
                    self._source_events["frame-loss"] = (owner, (), self.clock())
                    if pending is not None and not pending[1][1]:
                        self._source_events.pop("frame", None)
                    return
            self._source_events[kind] = (owner, args, self.clock())
            if kind == "unsafe":
                self._unsafe_source_owner = owner
                item = self.peers.get(ident)
                if item is not None and item.channel is not None:
                    item.channel.revoke()

    def _drain_source_events(self):
        with self._callback_lock:
            events, self._source_events = self._source_events, {}
        for kind in ("unsafe", "safe", "frame-loss", "frame"):
            if kind not in events:
                continue
            owner, args, observed_at = events[kind]
            if kind == "unsafe":
                self._source_unsafe(*owner, *args)
                return
            if kind == "safe":
                self._source_safe(*owner, *args, observed_at=observed_at)
            elif kind == "frame-loss":
                with self.lock:
                    item = self.peers.get(owner[0])
                    if (item is not None and self._source_peer == owner[0]
                            and self._source_request == owner[1]
                            and self._source_generation == owner[2]):
                        self._request_source_keyframe(owner[0], item, owner[1], item.generation)
            else:
                self._source_frame(*owner, *args, observed_at=observed_at)

    def _source_frame(self, ident, request_id, generation, payload, keyframe, captured_ns,
                      *, observed_at=None):
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or self._source_peer != ident or self._source_request != request_id
                    or generation != self._source_generation or not item.request):
                return
            item.frame_number += 1
            frame = (item.frame_number, captured_ns, bytes(payload), keyframe)
            item.safety_observed_at = self.clock() if observed_at is None else observed_at
            if item.sender is None:
                item.latest_frame = frame
                if item.media_pending and not item.offer_sent:
                    self._offer_source_frame(ident, item, request_id, generation, frame)
                return
            try:
                self._queue_source_frame(item, frame)
            except Exception:
                self._stop_source("media-send-failed", notify=True)

    def _source_safe(self, ident, request_id, generation, captured_ns, *, observed_at=None):
        if type(captured_ns) is not int or captured_ns <= 0:
            return
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or self._source_peer != ident or self._source_request != request_id
                    or generation != self._source_generation or not item.request):
                return
            item.safety_observed_at = self.clock() if observed_at is None else observed_at

    def _offer_source_frame(self, ident, item, request_id, generation, frame):
        if (self._source_peer != ident or self._source_request != request_id
                or generation != self._source_generation or item.offer_sent
                or self._unsafe_source_owner == (ident, request_id, generation)
                or self.clock() - item.safety_observed_at > 0.25):
            return False
        try:
            item.video_owned = True
            offer = item.video.offer(item.source_display, item.request_profile,
                                     item.media_socket.getsockname()[1], approved=True, safe=True)
            if not item.post(offer):
                raise OSError("video offer could not be sent")
            item.offer_sent = True
            item.latest_frame = frame
            item.renew_at = self.clock() + 50.0
            self._set_state(ident, "preparing", "media-negotiation")
            return True
        except Exception:
            self._stop_source("offer-failed", notify=True)
            return False

    def _queue_source_frame(self, item, frame):
        if item.sender is None:
            return
        if self.clock() - item.safety_state_at >= 0.25:
            item.latest_frame = frame
            return
        number, captured_ns, payload, keyframe = frame
        item.sender.queue(number, captured_ns, payload, keyframe=keyframe)

    def _observe_source_safety(self):
        observer = getattr(self.source, "observe_safety", None)
        try:
            return callable(observer) and observer() is True
        except Exception:
            return False

    def _source_snapshot_is_current(self, ident, item, request_id, generation,
                                    source_generation, channel, sender):
        return (self.peers.get(ident) is item and item.request == request_id
                and item.generation == generation and item.channel is channel
                and item.sender is sender and self._source_peer == ident
                and self._source_request == request_id
                and self._source_generation == source_generation
                and item.request_direction == "source")

    def _publish_due_safety_states(self):
        now = self.clock()
        with self.lock:
            pending = []
            for ident, item in self.peers.items():
                if (item.request and item.request_direction == "source"
                        and item.channel is not None
                        and self._source_peer == ident
                        and now - item.safety_state_at >= 0.25):
                    pending.append((ident, item, item.request, item.generation,
                                    self._source_generation, item.channel, item.sender))
        for ident, item, request_id, generation, source_generation, channel, sender in pending:
            safe = self._observe_source_safety()
            with self.lock:
                if not self._source_snapshot_is_current(
                        ident, item, request_id, generation, source_generation, channel, sender):
                    continue
                if self._unsafe_source_owner == (ident, request_id, source_generation):
                    continue
                if not safe:
                    self._stop_source("safety-state-failed", notify=True)
                    continue
                observed_at = self.clock()
                if observed_at - item.safety_state_at < 0.25:
                    continue
                binding = channel.binding
                item.state_serial += 1
                state = video_contract.validate(dict(
                    type="video_state", version=1, stream=binding["stream"],
                    source=binding["source"], destination=binding["destination"],
                    grant=binding["grant"], epoch=binding["epoch"], serial=item.state_serial,
                    state="live", safe=True, reason="live"))
                try:
                    channel.observe(state)
                    if sender is None:
                        sender = VideoSender(channel, self.budget, clock=self.clock)
                        item.sender = sender
                    if not item.post(state):
                        raise OSError("video safety heartbeat could not be sent")
                except Exception:
                    self._stop_source("safety-state-failed", notify=True)
                    continue
                item.safety_observed_at = observed_at
                item.safety_state_at = observed_at
                item.heartbeat_observed_at = observed_at
                self._set_state(ident, "live", "live")
                if item.latest_frame is not None:
                    try:
                        self._queue_source_frame(item, item.latest_frame)
                        item.latest_frame = None
                    except Exception:
                        self._stop_source("media-send-failed", notify=True)

    def _step_source_sender(self, ident, item, sock, sender, request_id, generation):
        if not sender.pending_bytes:
            return False
        with self.lock:
            if (self.peers.get(ident) is not item or item.request != request_id
                    or item.generation != generation or item.sender is not sender
                    or item.channel is None or self._source_peer != ident
                    or self._source_request != request_id
                    or item.request_direction != "source"):
                return False
            channel = item.channel
            source_generation = self._source_generation
        safe = self._observe_source_safety()
        with self.lock:
            if not self._source_snapshot_is_current(
                    ident, item, request_id, generation, source_generation, channel, sender):
                return False
            if self._unsafe_source_owner == (ident, request_id, source_generation):
                return False
            if not safe:
                self._stop_source("safety-observation-failed", notify=True)
                return False
        return sender.step(sock)

    def _source_unsafe(self, ident, request_id, generation, reason):
        with self.lock:
            if self._source_peer != ident or self._source_request != request_id or generation != self._source_generation:
                return
            self._stop_source(self._reason(reason), notify=True)

    def _stop_source(self, reason, *, notify):
        ident = self._source_peer
        if not ident:
            return
        item = self.peers.get(ident)
        request_id = self._source_request
        self._source_generation += 1
        self.consent_pending.clear()
        self._source_peer = None
        self._source_request = ""
        with self._callback_lock:
            self._callback_owner = None
            self._source_events.clear()
        if item is not None:
            binding = item.channel.binding if notify and item.channel is not None else None
            item.terminal = request_id or item.terminal
            item.request = ""
            item.request_direction = ""
            item.request_pending = False
            item.media_pending = False
            item.media_deadline = 0.0
            item.offer_sent = False
            self._clear_media(item, reason)
        try:
            self.source.stop(reason)
        except Exception:
            pass
        if item is not None:
            if binding is not None:
                item.state_serial += 1
                stopped = dict(type="video_state", version=1, stream=binding["stream"],
                               source=binding["source"], destination=binding["destination"],
                               grant=binding["grant"], epoch=binding["epoch"],
                               serial=item.state_serial, state="stopped", safe=False,
                               reason=self._reason(reason))
                try:
                    item.post(video_contract.validate(stopped))
                except Exception:
                    pass
            if request_id:
                try:
                    item.post(result_message(request_id, "stopped", self._reason(reason)))
                except Exception:
                    pass
            item.last_state, item.last_reason = "stopped", self._reason(reason)
            self._report(ident, "stopped", self._reason(reason),
                         request=request_id, generation=item.generation)

    def _send_result(self, item, request_id, status, reason):
        try:
            return bool(item.post(result_message(request_id, status, self._reason(reason))))
        except Exception:
            return False

    def _udp_socket(self):
        sock = self.socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("0.0.0.0", 0))
            sock.setblocking(False)
            return sock
        except Exception:
            sock.close()
            raise

    def _clear_media(self, item, reason):
        owned = item.video_owned or item.channel is not None
        item.generation += 1
        item.media_pending = False
        item.media_deadline = 0.0
        item.offer_sent = False
        item.safety_observed_at = -float("inf")
        item.latest_frame = None
        item.decode_tickets.clear()
        item.decoder_offer = None
        if item.channel is not None:
            item.channel.revoke()
        self._close_decoder(item)
        item.channel = item.sender = item.receiver = None
        if item.media_socket is not None:
            try:
                item.media_socket.close()
            except OSError:
                pass
            item.media_socket = None
        if owned:
            item.video.stop()
            item.video_owned = False

    def _close_decoder(self, item):
        decoder, item.decoder = item.decoder, None
        if decoder is not None:
            self._decoder_cleanup.append((decoder, item.decoder_lock))
            self._wake.set()

    def _drain_decoder_cleanup(self):
        with self.lock:
            pending, self._decoder_cleanup = self._decoder_cleanup, []
        for decoder, decoder_lock in pending:
            try:
                with decoder_lock:
                    decoder.close()
            except Exception:
                pass

    def _prepare_decoders(self):
        self._drain_decoder_cleanup()
        with self.lock:
            pending = [(ident, item, item.decoder_offer) for ident, item in self.peers.items()
                       if item.decoder_offer is not None]
            for _ident, item, _offer in pending:
                item.decoder_offer = None
        for ident, item, (channel, accepted, profile, generation) in pending:
            decoder = None
            try:
                decoder = self.decoder(profile)
                if (not callable(getattr(decoder, "decode", None))
                        or not callable(getattr(decoder, "close", None))):
                    raise ValueError("independent decoder context unavailable")
                with self.lock:
                    if (self.peers.get(ident) is not item or item.channel is not channel
                            or item.generation != generation or not item.request):
                        continue
                    item.decoder, decoder = decoder, None
                    if not item.post(accepted):
                        raise OSError("video acceptance could not be sent")
            except Exception:
                self._runtime_failure(ident, item, item.request, generation, "decoder-unavailable")
            finally:
                if decoder is not None:
                    try:
                        decoder.close()
                    except Exception:
                        pass

    def tick(self):
        self._prepare_decoders()
        self._drain_source_events()
        self._publish_due_safety_states()
        now = self.clock()
        with self.lock:
            for ident, item in tuple(self.peers.items()):
                if (item.request_pending and self._source_peer == ident
                        and not self.consent_pending.is_set()):
                    self._declined(ident, item.request, self._source_generation, "declined")
                elif item.request_pending and now >= item.request_deadline:
                    if self._source_peer == ident:
                        self._stop_source("request-timeout", notify=True)
                    else:
                        self.cancel(ident, "request-timeout")
                if item.media_pending and item.media_deadline and now >= item.media_deadline:
                    if self._source_peer == ident:
                        self._stop_source("media-timeout", notify=True)
                    else:
                        self.cancel(ident, "media-timeout")
                if item.media_pending and item.channel is not None and item.receiver is None:
                    try:
                        item.channel.check_pending()
                    except (AttributeError, ValueError):
                        if self._source_peer == ident:
                            self._stop_source("safety-timeout", notify=True)
                        else:
                            self.cancel(ident, "safety-timeout")
                        continue
                if item.receiver is not None:
                    item.receiver.tick()
                    if item.receiver._closed:
                        item.request_pending = False
                        item.terminal = item.request
                        item.request = ""
                        item.request_direction = ""
                        self._clear_media(item, "safety-timeout")
                        self._set_state(ident, "stopped", "safety-timeout")
        self._drain_decoder_cleanup()

    def _run(self):
        while not self._stop.is_set():
            with self.lock:
                self._wake.clear()
                sending = any(item.sender is not None for item in self.peers.values())
                active = self._source_peer is not None or any(
                    item.request or item.request_pending or item.media_pending
                    or item.sender is not None or item.receiver is not None
                    or item.decoder_offer is not None for item in self.peers.values())
                # Requests publish their wake under this lock. A negotiated link alone has
                # no media deadline, so it must not keep the 50 ms media clock running.
                timeout = 0 if self._decoder_cleanup else .001 if sending else .05 if active else None
            if self._stop.is_set():
                return
            self._wake.wait(timeout)
            if self._stop.is_set():
                return
            self.tick()
            with self.lock:
                active = [(ident, item, item.media_socket, item.sender, item.receiver,
                           item.request, item.generation, self._source_peer == ident)
                          for ident, item in self.peers.items() if item.media_socket is not None]
            sockets = [sock for _ident, _item, sock, _sender, receiver, *_ in active
                       if receiver is not None]
            try:
                readable, _, _ = select.select(sockets, (), (), 0) if sockets else ([], [], [])
            except (OSError, ValueError):
                readable = []
            for ident, item, sock, sender, receiver, request_id, generation, is_source in active:
                if receiver is not None and sock in readable:
                    self._read_packets(ident, item, sock, receiver, request_id, generation)
                if sender is not None:
                    try:
                        sender.tick()
                        for _ in range(12):
                            if not self._step_source_sender(
                                    ident, item, sock, sender, request_id, generation):
                                break
                        if sender._closed:
                            self._runtime_failure(ident, item, request_id, generation,
                                                 "media-safety-expired")
                            continue
                        if sender.keyframe_due():
                            self._request_source_keyframe(ident, item, request_id, generation)
                    except (OSError, ValueError, RuntimeError):
                        self._runtime_failure(ident, item, request_id, generation, "media-send-failed")
                        continue
                if receiver is not None:
                    try:
                        feedback = receiver.feedback()
                    except (ValueError, RuntimeError):
                        self._runtime_failure(ident, item, request_id, generation, "media-expired")
                        continue
                    if feedback is not None:
                        try:
                            item.post(feedback)
                        except Exception:
                            pass
                with self.lock:
                    if (self.peers.get(ident) is not item or item.request != request_id
                            or item.generation != generation):
                        continue
                    if (is_source and item.sender is not None and item.renew_at
                            and self.clock() >= item.renew_at):
                        try:
                            if self._unsafe_source_owner == (ident, request_id, self._source_generation):
                                raise ValueError("source revoked before renewal")
                            offer = item.video.renew(sock.getsockname()[1])
                            item.channel = item.sender = None
                            item.latest_frame = None
                            item.media_pending = True
                            item.media_deadline = self.clock() + contract.REQUEST_TIMEOUT_SECONDS
                            item.generation += 1
                            if not item.post(offer):
                                raise OSError("video renewal could not be sent")
                            item.renew_at = 0.0
                            self._set_state(ident, "preparing", "media-renewal")
                        except Exception:
                            self._stop_source("renewal-failed", notify=True)

    def _runtime_failure(self, ident, item, request_id, generation, reason):
        with self.lock:
            if (self.peers.get(ident) is not item or item.request != request_id
                    or item.generation != generation):
                return
            if self._source_peer == ident and item.request_direction == "source":
                self._stop_source(reason, notify=True)
            else:
                self.cancel(ident, reason)

    def _request_source_keyframe(self, ident, item, request_id, generation):
        request_keyframe = getattr(self.source, "request_keyframe", None)
        try:
            requested = callable(request_keyframe) and request_keyframe() is True
        except Exception:
            requested = False
        if not requested:
            self._runtime_failure(ident, item, request_id, generation, "keyframe-unavailable")
            return False
        return True

    def _read_packets(self, ident, item, sock, receiver, request_id, generation):
        for _ in range(64):
            try:
                packet, address = sock.recvfrom(1201)
            except BlockingIOError:
                break
            except OSError:
                self._runtime_failure(ident, item, request_id, generation, "media-unavailable")
                return
            try:
                receiver.open(packet, address)
                ticket = receiver.begin_decode()
            except (ValueError, RuntimeError):
                continue
            if ticket is None:
                continue
            with self.lock:
                if (self.peers.get(ident) is not item or item.receiver is not receiver
                        or item.request != request_id or item.generation != generation):
                    return
                item.decode_tickets.add(ticket)
                decoder = item.decoder
            try:
                with item.decoder_lock:
                    with self.lock:
                        if (item.decoder is not decoder or item.generation != generation
                                or self.peers.get(ident) is not item or item.receiver is not receiver):
                            return
                    decoder.decode(ticket.frame.payload, ticket.frame.keyframe,
                           lambda image, success=True, current_ticket=ticket: self._decoded(
                               ident, request_id, generation, current_ticket, image, success))
            except Exception:
                self._decoded(ident, request_id, generation, ticket, None, False)

    def _decoded(self, ident, request_id, generation, ticket, image, success):
        with self.lock:
            item = self.peers.get(ident)
            if (item is None or item.request != request_id or item.generation != generation
                    or item.receiver is None or ticket not in item.decode_tickets):
                return
            item.decode_tickets.discard(ticket)
            if not item.receiver.finish_decode(ticket, success=success):
                return
            if image is None:
                return
        self._report(ident, "live", "live", image=image, request=request_id, generation=generation)

    def _set_state(self, ident, status, reason):
        item = self.peers.get(ident)
        if item is not None:
            item.last_state, item.last_reason = status, reason
        self._report(ident, status, reason)

    def _report(self, ident, status, reason, **extra):
        self._wake.set()
        if "request" not in extra or "generation" not in extra:
            with self.lock:
                item = self.peers.get(ident)
                if item is not None:
                    extra.setdefault("request", item.request or item.terminal)
                    extra.setdefault("generation", item.generation)
        if self.on_state is None:
            return
        try:
            self.on_state(ident, status, reason, **extra)
        except Exception:
            pass

    @staticmethod
    def _reason(value):
        if not isinstance(value, str):
            return "source-unavailable"
        value = "".join(c for c in value.lower().replace("_", "-") if "a" <= c <= "z" or c == "-")
        return value[:64] or "source-unavailable"

    @staticmethod
    def _peer_key(peer):
        if isinstance(peer, bytes) and len(peer) == 16:
            return peer.hex()
        if isinstance(peer, str) and len(peer) == 32:
            return peer.lower()
        raise ValueError("invalid screen-view peer id")

    def close(self):
        self._stop.set()
        self._wake.set()
        with self.lock:
            for ident, item in tuple(self.peers.items()):
                self.detach(ident, "service-closed")
            if self._source_peer:
                self._stop_source("service-closed", notify=False)
        if self._worker is not None and self._worker is not threading.current_thread():
            self._worker.join(timeout=1.0)
        self._drain_decoder_cleanup()
