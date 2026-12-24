"""The initiator's side of the link: WIRE.md sections 2, 3 and 9 from the machine that opens it.

One OutboundLink per peer entry with `send` on. It dials the entry's `host` and `port`, runs the
initiator's half of the handshake (section 2), keeps the link alive (a `ping` after a second of
silence, the link ended after two without a byte), numbers the input it is given, measures the
round trip from each `ack` and reconnects every couple of seconds while it is down. Nothing in it
knows which platform it runs on, and it decides nothing about routing: the owner (core/owner.py)
says what to send, the app hands it here, and every inbound message other than `ack` goes back to
the app through `message`.

Callbacks, each on the link's own thread, never with a lock of the link's held:
`state(link, up, text)` for every change of how the link is doing, `text` being the sentence to
show; `up(link, fields)` once the handshake is done and before anything else is sent, `fields`
being the `welcome` as protocol.read_welcome gives it (`id` as 16 bytes); `message(link, message)`."""

import collections
import json
import errno
import logging
import math
import socket
import threading
from . import clipboard as clipboard_sync
import time
import uuid

from core import idle_quiet
from core import link_trace
from core import peerlist
from core import feature_flags
from core import protocol
from core import key_routes
from core import phone_layout
from core import beam_wire
from core import portal_wire, setup_once
from core import picture_in_picture as pip
from core import screen_ink
from core.beam_link import BeamClient
from core import desktop_context_wire
from core import disk_usage
from core import updates
from core import wifi_pauses
from core import desktop_shortcuts_wire
from core import receiver
from core.i18n import tr
from core.response_time import ResponseTime
from core.link_timing import LinkTiming

LOGGER = logging.getLogger("Beamer")

CONNECT_SECONDS = 1.0
SECURE_DESKTOP_PORT = 24822
HANDSHAKE_SECONDS = 5.0
RECONNECT_SECONDS = 2.0
STOPPED_BACKOFF_BASE_SECONDS = 1.0
STOPPED_BACKOFF_MAX_SECONDS = 30.0
FORGOTTEN_AFTER_SECONDS = 60.0
FORGOTTEN_RETRY_SECONDS = 30.0
PING_SECONDS = 1.0
SILENCE_SECONDS = 2.0
READ_SECONDS = 0.1
WRITER_WAIT_SECONDS = 1.0
QUEUE_LIMIT = 2048
QUEUE_BYTES = 32 * 1024 * 1024
STALL_SECONDS = 2.0
SENT_RECORD_LIMIT = 20000
ACK_STALL_SECONDS = 1.5
INPUT_WINDOW = 32
JOIN_ANY_AFTER = 4
MOVE_LATE_SECONDS = 0.040
MOVE_SPACING_SECONDS = 0.033
MOVE_SPACING_STEP = 0.9
LATE_WINDOW = 2
LATE_HOLD_SECONDS = 0.100
SPACED_WINDOW = 8
SLOW_LINK_SECONDS = 0.200
SLOW_LINK_FOR_SECONDS = 30.0
MOVE_SPACING_FLOOR = 0.004
MOVES_JOINED_SINCE = (1, 6, 5)
MEDIA_KEYS = frozenset({"volume_mute", "volume_down", "volume_up", "media_next", "media_prev", "media_stop", "media_play_pause"})
WINDOW_SECONDS = 30.0
LOG_SECONDS = 60.0
FOLLOW_AFTER_SECONDS = 10.0
FOLLOW_EVERY_SECONDS = 30.0
ENDPOINT_CACHE_SECONDS = 15 * 60.0
ENDPOINT_CACHE_LIMIT = 4
SEND_CHUNK = 65536
_CAP_FOR = {protocol.MSG_GESTURE: "gestures", protocol.MSG_TEXT: "text", protocol.MSG_SETTINGS: "settings",
            protocol.MSG_IDENTIFY_SCREENS: "identify_screens"}
_AUDIO_TYPES = protocol.AUDIO_MESSAGE_TYPES
_HEADLESS_TYPES = frozenset({'headless_offer', 'headless_accept', 'headless_state', 'headless_feedback'})
_VIDEO_TYPES = frozenset({'video_offer', 'video_accept', 'video_state', 'video_feedback'})
_SCREEN_STREAM_TYPES = frozenset({'screen_view_request', 'screen_view_result', 'screen_view_cancel', 'screen_ink'})
_SERVER_ACTION_TYPES = frozenset({
    'server_menu_get', 'server_history_get', 'server_action_prepare', 'server_action_run',
    'server_action_cancel', 'server_menu', 'server_history', 'server_action_challenge',
    'server_action_result',
})


class LinkEnded(Exception):
    """The link is over; `text` is the sentence to show."""

    outranks_ordinary = False

    def __init__(self, text, kind="failed", stop_dialling=False):
        super().__init__(text)
        self.text = text
        self.kind = kind
        self.stop_dialling = stop_dialling


def retry_backoff_seconds(attempt, *, base=STOPPED_BACKOFF_BASE_SECONDS, maximum=STOPPED_BACKOFF_MAX_SECONDS):
    """Exponential backoff delay for retrying a stopped link, capped at `maximum`."""
    step = max(0, int(attempt))
    floor = max(0.05, float(base))
    ceiling = max(floor, float(maximum))
    return min(ceiling, floor * (2 ** min(step, 16)))


REPORT_KINDS = frozenset({
    "connected", "removed", "off", "unreachable", "refused", "timeout", "stopped", "stalled",
    "closed", "forgotten", "older", "newer", "not_beamer", "different", "unauthenticated",
    "wrong_id", "unreadable", "blocked", "failed",
})


def connection_ended(exc, name):
    """Name the peer and give the sender a recovery step."""
    codes = {getattr(exc, "errno", None), getattr(exc, "winerror", None)} - {None}
    if codes & {51, 64, 65, 10051, 10064, 10065, errno.EHOSTUNREACH, errno.ENETUNREACH}:
        return LinkEnded(tr("{name} is unreachable from this computer. Check that both can communicate on the local network.").format(name=name), "unreachable")
    if codes & {61, 10061, errno.ECONNREFUSED}:
        return LinkEnded(tr("{name} is reachable but refused the connection. Check that Beamer is open there.").format(name=name), "refused")
    if isinstance(exc, (socket.timeout, TimeoutError)) or bool(codes & {60, 10060, errno.ETIMEDOUT}):
        return LinkEnded(tr("{name} did not answer in time. Check its network connection.").format(name=name), "timeout")
    return LinkEnded(tr("Could not connect to {name}. Check its address in Computers.").format(name=name), "failed")


class OutboundLink:
    uses_secure_service = False

    def __init__(
        self,
        token,
        book,
        identity,
        *,
        state=None,
        up=None,
        message=None,
        socket_factory=socket.create_connection,
        tunnel=None,
        clock=time.monotonic,
        reconnect_seconds=RECONNECT_SECONDS,
        hardware=None,
        large=None,
        audio_service=None,
        headless_service=None,
        beam_endpoint=None,
        key_route_changed=None,
        portal_peek_service=None,
        app_beam_service=None,
        screen_view_service=None,
        video_service=None,
        screen_stream_service=None,
        wifi_check=None,
    ):
        self.token = token
        self.key_id = protocol.key_id(token) if protocol.is_paired_token(token) else None
        self._book = book
        self._identity = identity
        self.beam_endpoint = beam_endpoint
        self.beam_client = None
        self._beam_sets = set()
        # `hardware(host)`: this machine's address on the interface that reaches `host`, asked for each
        # link's own host so every peer is sent the address its wake-on-LAN must go to.
        self._hardware = hardware
        # `large(link, began)`: whether a frame too large for any message but a clipboard, which began
        # arriving at `began`, may be read: only the clipboard of a let-go (owner.expects_clipboard).
        # Any other such frame is opened, so its counter is spent, and dropped without being parsed.
        self._large = large
        # `wifi_check(local)`: whether this machine's address `local`, the link socket's own end, is
        # on Wi-Fi while AWDL is active (the Mac only). Without it the link never watches for Wi-Fi
        # pauses. The socket's address needs no route lookup or name resolution on the reader thread.
        self._wifi_check = wifi_check
        self._wifi_watch = wifi_pauses.Watch() if wifi_check is not None else None
        self._wifi_window_at = 0.0
        self._wifi_local = ""
        self._audio_service = audio_service
        self._key_route_changed = key_route_changed
        self.key_route_grants = frozenset()
        self.keyboard_media_allowed = True
        self.accepts_input = True
        self.media_receive_enabled = False
        self._key_sent_at = {}

        self._headless_service = headless_service
        self._portal_peek_service = portal_peek_service
        self._app_beam_service = app_beam_service
        self._screen_view_service = screen_view_service
        self._video_service = video_service
        self._screen_stream_service = screen_stream_service
        self._portal_key = None
        self._callbacks = (state, up, message)
        self._muted = False
        self._factory = socket_factory
        self._tunnel = tunnel
        self._clock = clock
        self._reconnect = reconnect_seconds
        self._stop = threading.Event()
        self._thread = None
        self._restart_requested = False
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stall = threading.Event()
        self._live = False
        self._sock = None
        self._pending = None
        self._session = None
        self._outbox = collections.deque()
        self._queued_at = {}
        self._timing = LinkTiming("outbound")
        self._bulk_outbox = collections.deque()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self.last_sent_seq = 0
        self._written_seq = 0
        self._sent_at = collections.deque()
        self._move_spacing = 0.0
        self._move_sent_at = 0.0
        self._few_unanswered_since = -math.inf
        self._link_slow_until = -math.inf
        self._peer_joins_moves = False
        self._ack_pause_since = None
        self._ack_stall_credit = {}
        self._last_logged_sent_seq = 0
        self._samples = collections.deque()
        self._period = []
        self._last_ack_seq = -1
        self.last_ack_at = None
        self._last_ack_progress_at = None
        self._last_rx = 0.0
        self._last_tx = 0.0
        self._logged_at = 0.0
        self._quiet = idle_quiet.Quiet(False)
        self._caps = frozenset()
        self._own_caps = frozenset()
        self.peer_id = ""
        self.peer_platform = ""
        self.peer_name = ""
        self.via_tunnel = False
        self._secure_endpoint = False
        self._queued_bytes = 0
        self._ping_queued = False
        self._writing = False
        self._locked = False
        self._last_progress = 0.0
        self.down_since = clock()
        self._blocked_for = None
        self._try_host = None
        self._try_port = None
        self._followed_at = None
        self._followed_to = None
        self._heard = ()
        self._recognised = False
        self._answered = False
        self._endpoint_identity = None
        self._endpoints = collections.OrderedDict()
        self._response_time = ResponseTime(clock=clock)
        self._peer_response_time = ResponseTime(clock=clock)
        self._disk_usage = disk_usage.PeerUsage(clock=clock)
        self._disk_usage_enabled = False
        self._next_disk_usage_ping = 0.0
        self._response_time_enabled = False
        self._next_response_probe = 0.0
        self._checked_at = 0.0
        self.status = ""
        # What the last report was, for the app to word in its own way: "connected", "removed",
        # "off", "unreachable", "refused", "timeout", "stopped", "closed", "forgotten", "older", "newer",
        # "not_beamer", "different", "unauthenticated", "wrong_id", "unreadable", "failed".
        self.kind = "failed"
        self.dialled = None
        self._drop_reason = None
        self._fast_reconnect_until = 0.0
        self._fast_reconnect_interval = 0.25

    # Lifetime

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def caps(self):
        return self._caps

    @property
    def disk_usage(self):
        return self._disk_usage.snapshot() if self.live() else None

    def _paired_media_capable(self):
        return protocol.MEDIA_SETUP_CAPABILITY in self._caps and protocol.MEDIA_SETUP_CAPABILITY in self._own_caps

    def key_route_ready(self, name):
        return self.key_route_status(name) == "ready"

    def key_route_status(self, name):
        if not self._live:
            return "unlinked"
        if (self._secure_endpoint or self.via_tunnel
                or key_routes.CAPABILITY not in self._caps or key_routes.CAPABILITY not in self._own_caps):
            return "unavailable"
        return "ready" if name in self.key_route_grants else "not_allowed"

    def key_route_send(self, name, down):
        # A grant can be revoked while a press is held; its release must still leave.
        return self.post(key_routes.key_message(name, down))

    def _key_routes_changed(self):
        if self._key_route_changed is not None:
            try:
                self._key_route_changed(self)
            except Exception:
                LOGGER.exception("Could not refresh selected key routes")

    def start(self):
        old = self._thread
        if old is not None and old.is_alive() and self._stop.is_set() and old is not threading.current_thread():
            old.join(timeout=2.0)
        thread = None
        with self._lock:
            if self.running:
                if self._stop.is_set():
                    self._stop.clear()
                    self._muted = False
                    self._restart_requested = True
                    if self.kind == "off":
                        self.status = tr("Waiting to connect")
                self._blocked_for = None
                self._wake.set()
                return
            self._stop.clear()
            self._muted = False
            self._restart_requested = False
            self._blocked_for = None
            if self.kind == "off":
                self.status = tr("Waiting to connect")
            thread = threading.Thread(target=self._run, name="Beamer-link", daemon=True)
            self._thread = thread
        thread.start()

    def stop(self, wait=True):
        """End the link for good. By default this returns once its thread has, so nothing is
        reported afterwards; a caller that must not wait (a window removing machines, with the
        thread possibly in a 3 second connect) passes `wait=False`: the socket is closed, the
        thread ends on its own, and from this call on nothing it does is reported."""
        self._muted = not wait
        self._stop.set()
        self._wake.set()
        with self._lock:
            self._restart_requested = False
            self._endpoints.clear()
            self._endpoint_identity = None
            self._fast_reconnect_until = 0.0
        self._close()
        thread = self._thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def drop(self, reason):
        """End the link now, saying why; the link then reconnects as it would after any loss."""
        self._drop_reason = reason
        self._close()

    def flush(self, timeout=0.5):
        """Wait, for at most `timeout`, until what is queued has been written: a machine that is
        stopping gives the let-go `focus` it just posted time to leave."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._cond:
                if not self._live or (not self._outbox and not self._bulk_outbox and not self._writing):
                    return
            time.sleep(0.01)

    def refresh(self):
        """The entry changed: a link that stopped dialling after `wrong_id` may try again."""
        self._blocked_for = None
        self._wake.set()

    def redial_now(self, *, duration=0.0, interval=0.25):
        """Wake the reconnect loop immediately, optionally keeping a faster redial cadence for
        `duration` seconds during a bounded resume grace hold (GitHub #74)."""
        self._blocked_for = None
        if duration and duration > 0:
            until = self._clock() + min(float(duration), 30.0)
            cadence = max(0.05, min(float(interval), self._reconnect))
            with self._lock:
                self._fast_reconnect_until = max(self._fast_reconnect_until, until)
                self._fast_reconnect_interval = cadence
        self._wake.set()

    def live(self):
        return self._live

    def desktop_action_session(self):
        """A shortcut may wait for key release, but never across a lock or reconnect."""
        if (not self._live or self._secure_endpoint or self.peer_locked
                or protocol.DESKTOP_ACTION_CAPABILITY not in self._caps
                or protocol.DESKTOP_ACTION_CAPABILITY not in self._own_caps):
            return None
        return self._desktop_action_session

    def pending(self):
        """Input queued to be written plus input written and not yet acknowledged: how far behind
        the peer this link is."""
        with self._lock:
            return len(self._outbox) + len(self._sent_at)

    # Reading the entry

    def entry(self):
        for peer in self._book.read():
            if peer.get("token") == self.token:
                return peer
        return None

    @staticmethod
    def _target(entry):
        """Where to dial the entry, or None when it is not dialled: send off, no address, or not
        made by pairing (a typed token, or any token migrated from 1.4.x)."""
        host, port = entry.get("host"), entry.get("port")
        if (not protocol.linkable(entry) or entry.get("in_use", True) is not True
                or (entry.get("send") is not True and not entry.get("group_id"))
                or not host or isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535):
            return None
        return host, port

    def _name(self, entry):
        """What this link's sentences call the machine: its label, so two of one name are told apart."""
        entry = entry or {}
        try:
            shown = peerlist.label_for(self._book.read(), token=entry.get("token"),
                                       peer_id=entry.get("id"), host=entry.get("host"))
        except Exception:
            shown = ""
        return shown or entry.get("host") or tr("The other computer")

    # The thread

    def _run(self):
        closed_since = None
        try:
            while not self._stop.is_set():
                try:
                    entry = self.entry()
                except Exception:
                    # A settings file that cannot be read this once (a lock, a half-written save) is
                    # not a removed pairing; the thread must outlive it or the peer is never dialled again.
                    LOGGER.exception("Could not read the settings for a link; trying again")
                    self._wake.wait(self._reconnect)
                    self._wake.clear()
                    continue
                if entry is None:
                    self._report(False, tr("This pairing was removed"), "removed")
                    return
                target = self._target(entry)
                shape = (entry.get("host"), entry.get("port"), entry.get("id"))
                if self._blocked_for is not None and self._blocked_for != shape:
                    self._blocked_for = None
                with self._lock:
                    tried, self._try_host = self._try_host, None
                    tried_port, self._try_port = self._try_port, None
                if entry.get("host_pinned") is not False:
                    tried = None
                    tried_port = None
                if self._blocked_for is not None:
                    self._wake.wait(0.25)
                    self._wake.clear()
                    continue
                if target is None:
                    # A beacon's address is tried only for an entry that could be dialled at all.
                    self._wake.wait(0.25)
                    self._wake.clear()
                    continue
                port = tried_port if tried is not None and tried_port is not None else target[1]
                host = tried or target[0]
                wait = self._reconnect
                try:
                    self._connect_endpoints(entry, host, port, direct=tried is not None)
                    closed_since = None
                except LinkEnded as ended:
                    # A try at a beacon's address that fails shows nothing: a forged beacon must
                    # not be able to put a message in front of the user, or block the real address.
                    if tried is None and not self._stop.is_set():
                        # Closed unanswered, and only that, for a minute by a machine this one has linked
                        # with: it no longer has this pairing (WIRE.md section 2, initiator step 3). A
                        # peer that is busy or still waking answers something else, or answers, within
                        # that time. Said once, and dialled slowly, rather than every two seconds for
                        # ever.
                        now = self._clock()
                        if ended.kind == "closed" and entry.get("linked") and not self._recognised:
                            if closed_since is None:
                                closed_since = now
                        else:
                            closed_since = None
                        if (closed_since is not None and now - closed_since >= FORGOTTEN_AFTER_SECONDS
                                and self._another_computer_at(entry)):
                            self._report(False, tr("A different Beamer answered for {name}. Check its address in Computers.").format(name=self._name(entry)), "different")
                            wait = max(wait, FORGOTTEN_RETRY_SECONDS)
                        elif closed_since is not None and now - closed_since >= FORGOTTEN_AFTER_SECONDS:
                            name = self._name(entry)
                            try:
                                self._book.mark_dormant(self.token, "forgotten")
                            except Exception:
                                LOGGER.exception("Could not save the dormant state for %s", name)
                            if self.kind != "forgotten":
                                LOGGER.info("%s has closed every handshake for %d seconds; it no longer has this pairing",
                                            name, FORGOTTEN_AFTER_SECONDS)
                            self._report(False, tr("{name} no longer has this pairing. Choose Pair again in Computers.").format(name=name), "forgotten")
                            wait = max(wait, FORGOTTEN_RETRY_SECONDS)
                        else:
                            self._report(False, ended.text, ended.kind)
                        if ended.stop_dialling:
                            if ended.kind == "wrong_id":
                                try:
                                    self._book.mark_dormant(self.token, "wrong_id")
                                except Exception:
                                    LOGGER.exception("Could not save the dormant state for %s", self._name(entry))
                            self._blocked_for = shape
                except Exception:
                    closed_since = None
                    LOGGER.exception("the link to %s failed", self._name(entry))
                    if tried is None and not self._stop.is_set():
                        self._report(False, tr("Could not connect to {name}. Check its address in Computers.").format(name=self._name(entry)), "failed")
                if self._stop.is_set():
                    break
                with self._lock:
                    fast_until = self._fast_reconnect_until
                    fast_interval = self._fast_reconnect_interval
                if (self._blocked_for is None and self._clock() < fast_until
                        and (closed_since is None or self._clock() - closed_since < FORGOTTEN_AFTER_SECONDS)):
                    wait = min(wait, fast_interval)
                self._wake.wait(wait)
                self._wake.clear()
        finally:
            self._live = False
            restart = None
            with self._lock:
                self._endpoints.clear()
                self._endpoint_identity = None
                if self._thread is threading.current_thread():
                    if self._restart_requested and not self._stop.is_set():
                        self._restart_requested = False
                        self._muted = False
                        restart = threading.Thread(target=self._run, name="Beamer-link", daemon=True)
                        self._thread = restart
                    else:
                        self._thread = None
            if restart is not None:
                restart.start()

    def _report(self, up, text, kind=None):
        self.status = text
        if kind is not None:
            self.kind = kind
        session = getattr(self._book, 'node_session', None)
        if not up and session is not None and self.peer_id:
            session.disconnected(self.peer_id, route=self)
        state = self._callbacks[0]
        if state is not None and not self._muted:
            try:
                state(self, up, text)
            except Exception:
                LOGGER.exception("state callback failed")

    def _call(self, index, *args):
        session = getattr(self._book, 'node_session', None)
        if index == 1 and session is not None:
            session.connected(self.peer_id, self._caps.intersection(self._own_caps), self.post, route=self)
        callback = self._callbacks[index]
        if callback is None or self._muted:
            return
        try:
            callback(self, *args)
        except Exception:
            LOGGER.exception("link callback failed")

    # The handshake (WIRE.md section 2, the initiator)

    def _connect_endpoints(self, entry, host, port, direct):
        if not getattr(feature_flags, "MULTI_INTERFACE_FAILOVER_ENABLED", False):
            with self._lock:
                self._endpoints.clear()
                self._endpoint_identity = None
            return self._connect_primary(entry, host, port, direct)
        self._cached_endpoints(self.entry())
        ended = None
        try:
            self._connect_primary(entry, host, port, direct)
            kind = self.kind
        except LinkEnded as exc:
            ended, kind = exc, exc.kind
        if not direct and not self._stop.is_set() and kind in {
                "refused", "unreachable", "timeout", "closed", "stopped", "stalled"}:
            original = (entry.get("token"), entry.get("id"))
            for endpoint in self._cached_endpoints(self.entry()):
                if endpoint == (host, port):
                    continue
                current = self.entry()
                if (current is None or (current.get("token"), current.get("id")) != original
                        or self._target(current) != (host, port)
                        or endpoint not in self._cached_endpoints(current)):
                    break
                try:
                    # An alternate is an ordinary authenticated endpoint, never authority to
                    # move the Windows secure service or use the primary address's tunnel.
                    self._connect(current, *endpoint, direct=True)
                    return
                except LinkEnded as alternate:
                    if alternate.kind not in {"refused", "unreachable", "timeout", "closed", "stopped"}:
                        with self._lock:
                            self._endpoints.pop(endpoint, None)
                    if self._stop.is_set():
                        break
        if ended is not None:
            raise ended

    def _cached_endpoints(self, entry):
        identity = ((self.token, entry.get("id")) if entry is not None
                    and entry.get("token") == self.token and protocol.read_id(entry.get("id")) is not None
                    else None)
        enabled = (getattr(feature_flags, "MULTI_INTERFACE_FAILOVER_ENABLED", False)
                   and identity is not None and entry.get("host_pinned") is False
                   and self._target(entry) is not None and not self._stop.is_set())
        now = self._clock()
        with self._lock:
            if not enabled or identity != self._endpoint_identity:
                self._endpoints.clear()
                self._endpoint_identity = identity if enabled else None
            for endpoint, at in tuple(self._endpoints.items()):
                if not 0 <= now - at < ENDPOINT_CACHE_SECONDS:
                    del self._endpoints[endpoint]
            return tuple(reversed(self._endpoints)) if enabled else ()

    def _remember_endpoint(self, entry, host, port):
        if not getattr(feature_flags, "MULTI_INTERFACE_FAILOVER_ENABLED", False):
            return
        current = self.entry()
        self._cached_endpoints(current)
        if (self._secure_endpoint or self.via_tunnel or current is None
                or (current.get("token"), current.get("id")) != (entry.get("token"), entry.get("id"))
                or not isinstance(host, str) or not host or type(port) is not int or not 1 <= port <= 65535):
            return
        with self._lock:
            if self._endpoint_identity != (self.token, entry.get("id")) or self._stop.is_set():
                return
            endpoint = host, port
            self._endpoints.pop(endpoint, None)
            self._endpoints[endpoint] = self._clock()
            while len(self._endpoints) > ENDPOINT_CACHE_LIMIT:
                self._endpoints.popitem(last=False)

    def _connect_primary(self, entry, host, port, direct):
        ended = None
        try:
            self._connect(entry, host, port, direct)
            kind = self.kind
        except LinkEnded as exc:
            ended, kind = exc, exc.kind
        if direct or self._stop.is_set() or kind not in {"refused", "unreachable", "timeout", "closed", "stopped"}:
            if ended is not None:
                raise ended
            return
        # A beacon cannot move the secure endpoint. It uses only the saved address of a
        # paired Windows desktop, and every new attempt starts with that desktop's normal port.
        current = self.entry()
        eligible = (self.uses_secure_service and port != SECURE_DESKTOP_PORT
                    and current is not None and self._target(current) == (host, port)
                    and current.get("platform") == "windows"
                    and protocol.read_id(current.get("id")) is not None)
        if not eligible:
            if ended is not None:
                raise ended
            return
        try:
            self._connect(current, host, SECURE_DESKTOP_PORT, direct=False, secure=True)
        except LinkEnded as secure_ended:
            if ended is not None and not secure_ended.outranks_ordinary and secure_ended.kind in {"refused", "unreachable", "timeout", "closed", "stopped"}:
                raise ended
            raise

    def _connect(self, entry, host, port, direct, *, secure=False):
        name = self._name(entry)
        sock = None
        self.via_tunnel = False
        self._recognised = self._recognised and secure
        self._secure_endpoint = secure
        self._pairing_kept = False
        self._dialled_to, self._dialled_port = host, port
        try:
            try:
                sock = self._factory((host, port), timeout=CONNECT_SECONDS)
            except OSError as exc:
                if (exc.errno != errno.EHOSTUNREACH or self._tunnel is None or direct
                        or secure):
                    raise connection_ended(exc, name) from None
                try:
                    sock = self._tunnel()
                except OSError as tunnel_exc:
                    raise LinkEnded(tr("macOS 27 blocked direct LAN access. Open /Applications/Beamer Tunnel.command."), "blocked") from tunnel_exc
                self.via_tunnel = True
            self.status = tr("Connecting to {host}:{port}").format(host=host, port=port)
            with self._lock:
                self._pending = sock
            if self._stop.is_set():
                raise LinkEnded(tr("This link was stopped"), "off")
            deadline = time.monotonic() + HANDSHAKE_SECONDS
            fields = self._handshake(_Interruptible(sock, self._stop), entry, host, deadline, direct, port)
            if self._stop.is_set():
                raise LinkEnded(tr("This link was stopped"), "off")
        except LinkEnded:
            self._forget_pending(sock)
            raise
        except (socket.timeout, TimeoutError):
            self._forget_pending(sock)
            if self._answered:
                link_trace.dump_peer(entry.get("id"), "link_lost")
                raise LinkEnded(tr("{name} stopped responding").format(name=name), "stopped") from None
            raise LinkEnded(tr("{name} did not answer as Beamer. Check that Beamer is open and up to date there.").format(name=name), "not_beamer") from None
        except (protocol.ConnectionClosed, ConnectionError):
            self._forget_pending(sock)
            raise LinkEnded(self._closed_text(entry), "closed") from None
        except OSError as exc:
            self._forget_pending(sock)
            raise connection_ended(exc, name) from None
        except protocol.AuthenticationError:
            self._forget_pending(sock)
            raise LinkEnded(tr("Beamer could not verify {name}. Check the pairing in Computers.").format(name=name), "unauthenticated") from None
        except protocol.ProtocolError:
            self._forget_pending(sock)
            raise LinkEnded(tr("{name} sent an unreadable reply. Update Beamer on both computers.").format(name=name), "failed") from None
        self._answered = True
        sock.settimeout(READ_SECONDS)
        with self._lock:
            self._pending = None
        self._serve(sock, fields)

    def _hardware_towards(self, host, identity):
        """The `hw` for the hello to `host`. The hook is optional and never fatal: a hook that raises
        sends none, because the field is optional on the wire and the link matters more."""
        if self._hardware is None:
            return identity.get("hw")
        try:
            return self._hardware(host) or None
        except Exception:
            LOGGER.exception("Could not read this machine's hardware address towards %s", host)
            return None

    def _forget_pending(self, sock):
        with self._lock:
            if self._pending is sock:
                self._pending = None
        _close_socket(sock)

    def _closed_text(self, entry):
        name = self._name(entry)
        if not entry.get("linked"):
            return tr("Update Beamer on {name}. If it is up to date, pair the two computers again.").format(name=name)
        if self._pairing_kept and entry.get("platform") == "windows":
            return peerlist.refusal_text("desktop_switch", name, None)
        return tr("{name} closed the connection and may have removed this computer. Check Computers there.").format(name=name)

    def _handshake(self, sock, entry, host, deadline, direct, port=None):
        from . import app_beam
        name = self._name(entry)
        identity = self._identity()
        identity = dict(identity, caps=protocol.caps_for_peer(identity["caps"], entry.get("platform"), extended=True))
        identity = dict(identity, caps=beam_wire.capability_offer(
            identity['caps'], None, entry.get('platform') if protocol.linkable(entry) else None,
            enabled=self.beam_endpoint is not None and not self._secure_endpoint,
            flows=self.beam_endpoint is not None and self.beam_endpoint.runtime is not None))
        identity = dict(identity, caps=portal_wire.capability_offer(
            identity['caps'], None, entry.get('platform'),
            enabled=self._portal_peek_service is not None
                and getattr(self._portal_peek_service, 'enabled', True) is True
                and not self.via_tunnel and not self._secure_endpoint))
        identity = dict(identity, caps=app_beam.capabilities(identity['caps'], entry.get('platform'),
            enabled=self._app_beam_service is not None and self._app_beam_service.enabled
            and not self.via_tunnel and not self._secure_endpoint))
        if self._screen_view_service is not None and entry.get('platform') in portal_wire.DESKTOPS:
            identity = dict(identity, caps=pip.offer_capabilities(identity['caps']))
        self._own_caps = frozenset(identity["caps"])
        own_id = bytes(identity["id"])
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for opt in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            try:
                if sock.getsockopt(socket.SOL_SOCKET, opt) < 524288:
                    sock.setsockopt(socket.SOL_SOCKET, opt, 524288)
            except (AttributeError, OSError):
                pass
        session = protocol.LinkSession(self.token, protocol.ROLE_INITIATOR)
        sock.sendall(session.preamble())
        try:
            # No separate deadline for the preamble: the handshake's five seconds cover it all.
            preamble = protocol.recv_link_preamble(sock, deadline)
        except protocol.VersionMismatch as exc:
            if exc.peer_version is None:
                raise LinkEnded(tr("{name} did not answer as Beamer. Check its address in Computers.").format(name=name), "not_beamer") from None
            if exc.peer_version < protocol.LINK_VERSION:
                raise LinkEnded(tr("Update Beamer on {name}: it is older than this one").format(name=name), "older") from None
            raise LinkEnded(tr("{name} runs a newer Beamer: update Beamer on this computer").format(name=name), "newer") from None
        try:
            session.accept_preamble(preamble)
            self._recognised = True
        except protocol.PreambleRefused:
            raise LinkEnded(tr("A different Beamer answered for {name}. Check its address in Computers.").format(name=name), "different") from None
        self._pairing_kept = True
        hello = protocol.hello_v6(
            own_id, identity["name"], identity["platform"], identity["app"], identity["caps"], int(identity.get("port") or 0), self._hardware_towards(host, identity), ping_rtt=True,
            disk_usage_v1=identity["platform"] in disk_usage.DESKTOPS and not self._secure_endpoint,
            idle_quiet_v1=idle_quiet.supported(identity["platform"]) and not self._secure_endpoint)
        sock.settimeout(max(0.001, deadline - time.monotonic()))
        protocol.send_msg(sock, session, hello)
        try:
            welcome = protocol.read_welcome(protocol.recv_first_msg(sock, session, deadline))
        except protocol.HelloRefused as refused:
            if refused.error == protocol.ERROR_WRONG_ID:
                raise LinkEnded(tr("{name} has this pairing under another computer. Choose Pair again in Computers.").format(name=name), "wrong_id", stop_dialling=True) from None
            if entry.get("linked"):
                self._pairing_kept = False
                raise LinkEnded(self._closed_text(entry), "closed") from None
            raise LinkEnded(tr("{name} could not read the connection request. Update Beamer on both computers.").format(name=name), "unreadable") from None
        except (protocol.InvalidWelcome, protocol.NotAnObject):
            raise LinkEnded(tr("A different Beamer answered for {name}. Check its address in Computers.").format(name=name), "different") from None
        changes = {"name": welcome["name"], "platform": welcome["platform"]}
        if welcome["hw"] is not None:
            changes["hw"] = welcome["hw"]
        if direct:
            changes["host"] = host
            changes["port"] = port if port is not None else entry.get("port")
        try:
            outcome, _ = self._book.admit(self.key_id, own_id, welcome["id"], changes)
        except Exception:
            LOGGER.exception("Could not save what the link to %s taught", name)
            raise LinkEnded(tr("Could not save what {name} told this computer").format(name=name), "failed") from None
        if outcome == receiver.GONE:
            raise LinkEnded(tr("This pairing was removed"), "removed")
        if outcome == receiver.WRONG_ID:
            raise LinkEnded(tr("A different Beamer answered for {name}. Check its address in Computers.").format(name=name), "different")
        sock.settimeout(READ_SECONDS)
        session.bind_media_peer(own_id, welcome["id"])
        if outcome == receiver.ADMITTED:
            self._remember_endpoint(entry, host, port if port is not None else entry.get("port"))
        welcome["own_caps"] = protocol.caps_seen_by_peer(identity["caps"], welcome)
        self._own_caps = frozenset(welcome["own_caps"])
        welcome["session"] = session
        return welcome

    # A live link

    def _serve(self, sock, fields):
        session = fields.pop("session")
        own_caps = fields.pop("own_caps", ())
        entry = self.entry() or {}
        now = self._clock()
        timing = LinkTiming("outbound")
        with self._lock:
            self._sock, self._session = sock, session
            self._caps = frozenset(fields["caps"])
            self._response_time_enabled = (fields.get("ping_rtt", False)
                                           or "ping_rtt" in self._caps and "ping_rtt" in own_caps)
            self._next_response_probe = now + PING_SECONDS
            self._response_time.reset()
            self._peer_response_time.reset()
            self.peer_id = protocol.id_text(fields["id"])
            self.beam_client = BeamClient(self.peer_id,
                capability=beam_wire.negotiated_capability(own_caps, self._caps))
            self._beam_sets.clear()
            self.peer_platform = fields["platform"]
            self._disk_usage_enabled = (fields.get("disk_usage_v1") is True
                                        and self.peer_platform in disk_usage.DESKTOPS
                                        and not self._secure_endpoint)
            self._next_disk_usage_ping = now + disk_usage.INTERVAL
            # The welcome carries the field only when the hello did and both ends are desktops.
            self._quiet = idle_quiet.Quiet(fields.get(idle_quiet.FIELD) is True
                                           and idle_quiet.supported(self.peer_platform)
                                           and not self._secure_endpoint, now)
            self.peer_name = fields["name"]
            self._peer_joins_moves = (updates.parse_version(fields.get("app")) or (0,)) >= MOVES_JOINED_SINCE
            self.accepts_input = fields["accepts"]
            self._reset_link_state()
            self._last_rx = self._last_tx = self._last_progress = self._logged_at = now
            self._wifi_window_at = now
            self._wifi_local = protocol.local_socket_address(sock) if self._wifi_watch is not None else ""
            self.dialled = (self._dialled_to, self._dialled_port)
            self._timing = timing
            self._fast_reconnect_until = 0.0
            self._live = True
        if self.beam_endpoint is not None:
            self.beam_endpoint.watch(self._beam_changed)
        name = self._name(entry)
        # A reconnect gets a fresh clock exchange and frame-counter namespace.
        timing.connected(sock, self.peer_id, session)
        writer = threading.Thread(target=self._write, args=(sock, session, timing), name="Beamer-link-writer", daemon=True)
        writer.start()
        if self._screen_allowed():
            self._screen_view_service.attach(session, self.peer_id, pip.paired_name(self.entry(), self.peer_id),
                self._caps.intersection(self._own_caps),
                lambda value, current=session: current is self._session and self.post(value),
                pairing=self.key_id)
        if self._app_beam_allowed():
            self._app_beam_service.attach(session, self.peer_id, self._caps.intersection(self._own_caps),
                lambda value, current=session: current is self._session and self.post(value))
        if self._portal_allowed():
            self._portal_key = session
            try:
                self._portal_peek_service.attach(session, session, self.peer_id,
                    self._caps.intersection(self._own_caps),
                    lambda message, key=session: self._portal_post(key, message))
            except Exception:
                self._portal_key = None
                self._portal_peek_service.detach(session)
                LOGGER.warning('Could not attach portal peek to authenticated link')
        self._refresh_beam_menu()
        if self._audio_service is not None and not self.via_tunnel and not self._secure_endpoint:
            try:
                self._audio_service.attach(self, session, self.peer_id, sock.getpeername()[0],
                                           self._caps.intersection(self._own_caps),
                                           lambda message, current=session: current is self._session and self.post(message),
                                           local_host=protocol.local_socket_address(sock))
            except (AttributeError, OSError, ValueError):
                LOGGER.exception("Could not attach audio to the authenticated link")
        message = (tr("Connected to {name} via the secure macOS 27 fallback").format(name=name) if self.via_tunnel
                   else tr("Connected to {name}").format(name=name))
        self._report(True, message, "connected")
        self._call(1, fields)
        if self._headless_service is not None and self._headless_allowed():
            try:
                self._headless_service.attach(self, session, self.peer_id, sock.getpeername()[0],
                                              self._caps, self.post)
            except (AttributeError, OSError, ValueError):
                LOGGER.exception('Could not attach headless media to authenticated link')
        if self._video_allowed():
            try:
                self._video_service.attach(self, session, self.peer_id, sock.getpeername()[0],
                    self._caps.intersection(self._own_caps), self.post, allowed=self._video_allowed)
            except (AttributeError, OSError, ValueError):
                LOGGER.exception('Could not attach video to authenticated link')
        if self._screen_stream_allowed():
            self._screen_stream_service.attach(protocol.read_id(self.peer_id), session,
                sock.getpeername()[0], tuple(self._own_caps), tuple(self._caps),
                lambda value, current=session: current is self._session and self.post(value),
                name=name, available=lambda: self._screen_stream_allowed()
                    and (self._video_service is None or not self._video_service.busy()))
        reason, kind = tr("{name} closed the connection. Check that Beamer is open there.").format(name=name), "closed"
        try:
            self._read(sock, session, name, timing)
        except LinkEnded as ended:
            reason, kind = ended.text, ended.kind
        except (protocol.ConnectionClosed, ConnectionError):
            pass
        except protocol.AuthenticationError:
            reason, kind = tr("Beamer could not verify {name}. Check the pairing in Computers.").format(name=name), "unauthenticated"
        except (OSError, protocol.ProtocolError):
            reason, kind = tr("The link to {name} failed. Check its network connection.").format(name=name), "failed"
        finally:
            local_drop = self._drop_reason is not None
            if local_drop:
                reason, kind, self._drop_reason = self._drop_reason, "failed", None
            elif self._stop.is_set():
                reason, kind = tr("This link was stopped"), "off"
            self._close()
            self._end_wifi_watch()
            writer.join(timeout=1.0)
            timing.flush(force=True, ping_ms=self.response_time_ms,
                         peer_ping_ms=self.peer_response_time_ms)
            timing.trace.close()
            self.down_since = self._clock()
            self._followed_at = None
            self._report(False, reason, kind)
            # Idle failures have no owner action to dump evidence. Local stop/reconfiguration
            # is intentional; release input before recording any unexpected transport loss.
            if not self._stop.is_set() and not local_drop and kind in ("stopped", "stalled", "closed", "failed"):
                link_trace.dump_peer(self.peer_id, "link_lost")

    def _reset_link_state(self):
        self.key_route_grants = frozenset()
        # A setup-capable receiver advertises its actual per-pair grant on every connection.
        self.keyboard_media_allowed = key_routes.CAPABILITY in self._caps and not self._paired_media_capable()
        self.media_receive_enabled = False
        self._key_sent_at.clear()
        self._outbox.clear()
        self._queued_at.clear()
        self._bulk_outbox.clear()
        self._queued_bytes = 0
        self._ping_queued = False
        self._writing = False
        self._seq = self.last_sent_seq = self._written_seq = 0
        self._sent_at.clear()
        self._move_spacing = self._move_sent_at = 0.0
        self._few_unanswered_since = self._link_slow_until = -math.inf
        self._ack_pause_since = None
        self._ack_stall_credit.clear()
        self._last_logged_sent_seq = 0
        self._samples.clear()
        self._period = []
        self._last_ack_seq = -1
        self.last_ack_at = None
        self._last_ack_progress_at = None
        self._desktop_action_session = object()
        self._locked = False
        self._drop_reason = None
        self._response_time.reset()
        self._peer_response_time.reset()
        self._disk_usage.update(None)

    def _close(self, only=None):
        with self._cond:
            if only is not None and self._sock is not only:
                return
            sock, self._sock = self._sock, None
            app_beam_key = self._session
            if self._session is not None:
                self._session.revoke_media()
            pending = self._pending if only is None else None
            self._live = False
            portal_key, self._portal_key = self._portal_key, None
            self.key_route_grants = frozenset()
            self.media_receive_enabled = False
            self._key_sent_at.clear()
            if self.beam_client is not None:
                self.beam_client.invalidate()
            self._cond.notify_all()
        if self.beam_endpoint is not None:
            self.beam_endpoint.unwatch(self._beam_changed)
        _close_socket(sock)
        _close_socket(pending)
        if self._app_beam_service is not None and app_beam_key is not None:
            self._app_beam_service.detach(app_beam_key)
        if self._portal_peek_service is not None and portal_key is not None:
            self._portal_peek_service.detach(portal_key)
        if self._screen_view_service is not None and app_beam_key is not None:
            self._screen_view_service.detach(app_beam_key)
        if self._audio_service is not None:
            self._audio_service.detach(self)
        self._key_routes_changed()

        if self._headless_service is not None:
            self._headless_service.detach(self)
        if self._video_service is not None:
            self._video_service.detach(self)
        if self._screen_stream_service is not None and app_beam_key is not None:
            self._screen_stream_service.detach(protocol.read_id(self.peer_id), session=app_beam_key)

    def _read(self, sock, session, name, timing=None):
        timing = timing or self._timing
        buffer = bytearray()
        began = None
        wait = applied = READ_SECONDS  # the handshake left the socket at READ_SECONDS
        while not self._stop.is_set() and self._sock is sock:
            try:
                if wait != applied:
                    sock.settimeout(wait)
                    applied = wait
                chunk = timing.trace.recv(sock, 65536)
            except socket.timeout:
                chunk = None
            now = self._clock()
            if chunk is not None:
                if not chunk:
                    raise protocol.ConnectionClosed("closed")
                if not buffer:
                    began = now
                buffer.extend(chunk)
                self._last_rx = now
                if len(buffer) >= protocol.HEADER_SIZE:
                    length = int.from_bytes(buffer[:protocol.HEADER_SIZE], "big")
                    if length - 20 > protocol.SMALL_MESSAGE_BYTES:
                        self._begin_ack_pause(began or now)
            elif now > self._quiet.silence_deadline(self._last_rx, SILENCE_SECONDS,
                                                    idle_quiet.QUIET_INITIATOR_SILENCE_SECONDS):
                timing.trace.event("silence_deadline", began=int(self._last_rx * 1e9))
                raise LinkEnded(tr("{name} stopped responding").format(name=name), "stopped")
            while len(buffer) >= protocol.HEADER_SIZE:
                length = int.from_bytes(buffer[:protocol.HEADER_SIZE], "big")
                if length < protocol.MIN_FRAME_BYTES or length > protocol.MAX_FRAME_BYTES:
                    raise protocol.ProtocolError(f"invalid message length: {length}")
                if len(buffer) < protocol.HEADER_SIZE + length:
                    break
                if now - began > protocol.FRAME_COMPLETE_SECONDS:
                    timing.trace.event("frame_deadline", began=int(began * 1e9))
                    raise LinkEnded(tr("{name} took too long to send one message").format(name=name), "stopped")
                body = bytes(buffer[protocol.HEADER_SIZE:protocol.HEADER_SIZE + length])
                del buffer[:protocol.HEADER_SIZE + length]
                dispatch_at = time.monotonic()
                timing.trace.event("frame", counter=int.from_bytes(body[:4], "big"), size=len(body))
                plain = session.open_raw(body)
                try:
                    if beam_wire.oversized_namespace(plain):
                        continue
                    large_ok = len(plain) <= protocol.SMALL_MESSAGE_BYTES or self._large_due(began or now)
                    screen_frame = (len(plain) <= pip.wire_limit(self._own_caps, self._caps)
                                    and b'"screen_stills"' in plain[:64] and self._screen_allowed())
                    large_ok = large_ok or screen_frame
                    ink_frame = (len(plain) <= screen_ink.MAX_MESSAGE_BYTES
                                 and getattr(self, 'peer_platform', '') in ('ios', 'android')
                                 and b'"screen_ink"' in plain[:64]
                                 and 'screen-ink-v1' in self._caps and 'screen-ink-v1' in self._own_caps
                                 and self._screen_stream_allowed())
                    large_ok = large_ok or ink_frame
                    if not large_ok and not self._file_v2_frame_allowed(plain):
                        LOGGER.warning("Dropped a %d byte message from %s that no clipboard was due for", len(plain), name)
                    else:
                        parsed = protocol.parse_message(plain)
                        timing.trace.received(parsed, counter=int.from_bytes(body[:4], "big"))
                        if (parsed.get("type") == screen_ink.MESSAGE
                                and len(plain) > screen_ink.MAX_MESSAGE_BYTES):
                            LOGGER.info("Dropped an oversized screen-ink message from %s", name)
                            continue
                        if not large_ok and parsed.get("type") != protocol.MSG_FILE:
                            LOGGER.warning("Dropped a %d byte message from %s that no clipboard was due for", len(plain), name)
                        else:
                            timing.trace.event("dispatch_begin", parsed,
                                               counter=int.from_bytes(body[:4], "big"))
                            self._deal(parsed, began or now)
                            timing.trace.event("dispatch_done", parsed,
                                               counter=int.from_bytes(body[:4], "big"))
                finally:
                    timing.add("read_dispatch", time.monotonic() - dispatch_at)
                    if length - 20 > protocol.SMALL_MESSAGE_BYTES:
                        self._end_ack_pause(self._clock())
                began = now if buffer else None
                if len(buffer) >= protocol.HEADER_SIZE:
                    next_length = int.from_bytes(buffer[:protocol.HEADER_SIZE], "big")
                    if next_length - 20 > protocol.SMALL_MESSAGE_BYTES:
                        self._begin_ack_pause(began or now)
            if buffer and now - began > protocol.FRAME_COMPLETE_SECONDS:
                timing.trace.event("frame_deadline", began=int(began * 1e9))
                raise LinkEnded(tr("{name} took too long to send one message").format(name=name), "stopped")
            ticked = self._clock()
            self._tick(ticked)
            timing.flush(ping_ms=self.response_time_ms,
                         peer_ping_ms=self.peer_response_time_ms)
            wait = self._read_wait(ticked, bool(buffer))

    def _file_v2_frame_allowed(self, plain):
        return (
            len(plain) <= protocol.FILE_V2_FRAME_BYTES
            and protocol.FILE_CAPABILITY in self._caps
            and protocol.FILE_CAPABILITY in self._own_caps
            and protocol.FILE_V2_CAPABILITY in self._caps
            and protocol.FILE_V2_CAPABILITY in self._own_caps
            and b'"file"' in plain[:64]
        )

    def _file_frame_budget(self):
        if protocol.FILE_V2_CAPABILITY in self._caps and protocol.FILE_V2_CAPABILITY in self._own_caps:
            return protocol.FILE_V2_FRAME_BYTES
        return protocol.FILE_FRAME_BYTES

    def _large_due(self, began):
        if self._large is None:
            return True
        try:
            return bool(self._large(self, began))
        except Exception:
            LOGGER.exception("Could not tell whether a large message was due")
            return False

    def _begin_ack_pause(self, began):
        with self._lock:
            if self._ack_pause_since is None:
                self._ack_pause_since = began

    def _end_ack_pause(self, ended):
        with self._lock:
            began, self._ack_pause_since = self._ack_pause_since, None
            if began is not None:
                for seq, sent in self._sent_at:
                    self._ack_stall_credit[seq] = self._ack_stall_credit.get(seq, 0.0) + max(
                        0.0, ended - max(began, sent)
                    )

    def _deal(self, message, began):
        if message.get('type') in _SCREEN_STREAM_TYPES | _VIDEO_TYPES:
            from core.screen_view_contract import from_wire
            try:
                message = from_wire(message, wrapped=getattr(self, 'peer_platform', '') in ('ios', 'android'))
            except (TypeError, ValueError):
                return
        if idle_quiet.real(message):
            self._real_message(began)
        if not self._book.group_payload_allowed(self.peer_id, message):
            return
        kind = message.get("type")
        if isinstance(kind, str) and kind.startswith('server_'):
            if (kind not in _SERVER_ACTION_TYPES or 'server_v2' not in self._caps
                    or 'server_v2' not in self._own_caps):
                return
        if kind == 'desk_power':
            from core.desk_power import transport_allowed
            if not transport_allowed(self._own_caps, self._caps, message, secure=self._secure_endpoint):
                return
        if kind == pip.MESSAGE:
            if self._screen_allowed():
                self._screen_view_service.handle(self._session, message)
            return
        if kind == 'app_beam':
            if self._app_beam_allowed():
                self._app_beam_service.handle(self._session, message)
        if kind == 'node_mode':
            session = getattr(self._book, 'node_session', None)
            if session is not None and not self._secure_endpoint and not self.via_tunnel:
                try:
                    reply = session.receive(self.peer_id, message, own_caps=self._own_caps, peer_caps=self._caps)
                    if reply is not None:
                        self.post(reply)
                except (ValueError, OSError, TypeError):
                    LOGGER.info('Node message rejected')
            return
        if kind == setup_once.MESSAGE:
            callback = getattr(self._book, "setup_once_received", None)
            if callback is not None and setup_once.read(message) is not None and self._setup_allowed(capability=setup_once.capability(message)):
                callback(self.peer_id, self.key_id, message)
            return
        if kind == portal_wire.MESSAGE:
            clean = portal_wire.read(message)
            if clean is not None and self._portal_allowed() and self._portal_key is self._session:
                self._portal_peek_service.handle(self._portal_key, clean)
            return
        if isinstance(kind, str) and kind.startswith("group_"):
            from core.group_pairing import CAPABILITY, TYPES
            if (kind not in TYPES or self._secure_endpoint
                    or CAPABILITY not in self._caps or CAPABILITY not in self._own_caps):
                return
        if kind in (key_routes.REFUSED, key_routes.MEDIA_RECEIVE):
            data = message.get("data")
            if (not self._live or self._secure_endpoint or self.via_tunnel or not isinstance(data, dict)
                    or key_routes.CAPABILITY not in self._caps or key_routes.CAPABILITY not in self._own_caps):
                return
            if kind == key_routes.MEDIA_RECEIVE:
                if set(data) == {"enabled"} and type(data["enabled"]) is bool:
                    self.media_receive_enabled = data["enabled"]
                return
            key = data.get("key")
            if (set(data) != {"key", "reason"} or not isinstance(key, str)
                    or data["reason"] not in key_routes.REFUSALS
                    or self._clock() - self._key_sent_at.pop(key, float("-inf")) > 5):
                return
        if message.get("type") in (key_routes.MESSAGE, key_routes.GRANTS):
            if (self._secure_endpoint or self.via_tunnel
                    or key_routes.CAPABILITY not in self._caps or key_routes.CAPABILITY not in self._own_caps):
                return
            parsed = key_routes.read(message, paired_media=self._paired_media_capable())
            if parsed is not None and parsed[0] == key_routes.GRANTS:
                self.key_route_grants = frozenset(parsed[1]["keys"])
                self.keyboard_media_allowed = message.get("keyboard_media", True)
                self._key_routes_changed()
            return

        if message.get('type') in _SCREEN_STREAM_TYPES:
            if self._screen_stream_allowed():
                self._screen_stream_service.handle(protocol.read_id(self.peer_id), message, session=self._session)
            return
        if message.get('type') in _VIDEO_TYPES:
            stream = getattr(self, '_screen_stream_service', None)
            if (self._screen_stream_allowed() and stream.owns(protocol.read_id(self.peer_id), session=self._session)):
                stream.handle(protocol.read_id(self.peer_id), message, session=self._session)
                return
            if self._video_allowed():
                from core.video_contract import validate
                try:
                    clean = validate(message)
                except (TypeError, ValueError):
                    return
                self._video_service.handle(self, clean)
            return
        if message.get('type') in _HEADLESS_TYPES:
            if self._headless_service is not None and self._headless_allowed():
                from core.headless_media import validate
                try:
                    clean = validate(message)
                except (TypeError, ValueError):
                    return
                self._headless_service.handle(self, clean)
            return
        if message.get("type") in _AUDIO_TYPES:
            if self._audio_service is not None and not self.via_tunnel and not self._secure_endpoint:
                self._audio_service.handle(self, message)
            return
        kind = message.get('type')
        if isinstance(kind, str) and kind.startswith('beam_'):
            if not self._beam_allowed():
                return
            owner = (self.beam_endpoint.owner_id if kind in beam_wire.REQUEST_TYPES
                     else self.peer_id)
            clean = beam_wire.read(message, owner_id=owner)
            if clean is None:
                return
            if kind in beam_wire.REQUEST_TYPES:
                reply = self.beam_endpoint.receive(self.peer_id, clean,
                    capability=beam_wire.negotiated_capability(self._own_caps, self._caps))
                if reply is not None:
                    self.post(reply)
                    if reply['type'] == 'beam_menu':
                        self._beam_sets.add(reply['data']['set_id'])
                if kind in ('beam_put', 'beam_delete'):
                    self.beam_endpoint.changed()
                return
            clean = self.beam_client.receive(clean)
            if clean is None:
                return
            if kind == 'beam_changed' or (kind == 'beam_invoke_result' and clean['data']['status'] != 'success'):
                self._refresh_beam_menu()
            message = protocol.Message(clean)
        if kind == protocol.MSG_ACCEPTS:
            change = protocol.read_accepts(message)
            if change is not None:
                self.accepts_input = change["accepts"]
            if self.beam_client is not None:
                self.beam_client.invalidate()
                self._refresh_beam_menu()
        if message.get("type") == protocol.MSG_DESKTOP_ACTION:
            if (protocol.DESKTOP_ACTION_CAPABILITY not in self._caps
                    or protocol.DESKTOP_ACTION_CAPABILITY not in self._own_caps
                    or protocol.read_desktop_action(message) is None):
                return
        if message.get("type") == protocol.MSG_SHARED_FOCUS:
            if (self._secure_endpoint
                    or protocol.SHARED_POINTER_CAPABILITY not in self._caps
                    or protocol.SHARED_POINTER_CAPABILITY not in self._own_caps
                    or protocol.read_shared_focus(message) is None):
                return
        if message.get("type") == clipboard_sync.MESSAGE:
            if (clipboard_sync.CAPABILITY not in self._caps
                    or clipboard_sync.CAPABILITY not in self._own_caps
                    or not clipboard_sync.valid_message(message)):
                return
        if message.get("type") == protocol.MSG_FILE:
            if (protocol.FILE_CAPABILITY not in self._caps
                    or protocol.FILE_CAPABILITY not in self._own_caps
                    or protocol.read_file(message, self._file_frame_budget()) is None):
                return
        if message.get("type") == protocol.MSG_FILE_DRAG:
            required = protocol.FILE_DRAG_REQUIRED
            if (any(cap not in self._caps or cap not in self._own_caps for cap in required)
                    or protocol.read_file_drag(message) is None):
                return
        if message.get("type") == protocol.MSG_ACK:
            self._ack(protocol.read_ack(message))
            return
        if message.get("type") == protocol.MSG_PING:
            self._handle_ping(message)
        message.began_at = began
        self._call(2, message)

    def _handle_ping(self, message):
        read = protocol.read_ping(message)
        if read is None:
            return
        if self._disk_usage_enabled and "disk_usage" in read:
            self._disk_usage.update(read["disk_usage"], age_ms=read.get('disk_usage_age_ms'))
        if not self._response_time_enabled:
            return
        if "rtt_ms" in read:
            self._peer_response_time.report(read["rtt_ms"])
        if "echo" in read:
            self._response_time.echoed(read["echo"])
        if "probe" in read:
            self._enqueue(protocol.ping_msg(echo=read["probe"], rtt_ms=self.response_time_ms), seq=False)

    def _tick(self, now):
        with self._lock:
            oldest = self._sent_at[0] if self._sent_at else None
            last_acked = self._last_ack_seq
            pending = len(self._sent_at)
            ack_paused = self._ack_pause_since is not None
            oldest_age = now - oldest[1] - self._ack_stall_credit.get(oldest[0], 0.0) if oldest else 0.0
            if self._last_ack_progress_at is not None:
                oldest_age = min(oldest_age, now - self._last_ack_progress_at)
        if oldest is not None and not ack_paused and oldest_age > ACK_STALL_SECONDS:
            self._timing.trace.event("ack_deadline", protocol.ack_v6(oldest[0], 0),
                                     began=int((now - oldest_age) * 1e9))
            LOGGER.warning(
                "%s stopped acknowledging input: oldest seq %d, last acked seq %d, %d unacknowledged",
                self.peer_name, oldest[0], last_acked, pending,
            )
            raise LinkEnded(tr("{name} stopped acknowledging input").format(name=self.peer_name), "stalled")
        if self._writing and now - self._last_progress > STALL_SECONDS:
            self._timing.trace.event("write_deadline", began=int(self._last_progress * 1e9))
            raise LinkEnded(tr("{name} stopped accepting data").format(name=self._name(self.entry())), "stopped")
        if now - self._checked_at >= 1.0:
            self._checked_at = now
            entry = self.entry()
            if entry is None:
                raise LinkEnded(tr("This pairing was removed"), "removed")
            if entry.get("send") is not True and not entry.get("group_id"):
                raise LinkEnded(tr("Sending to this computer was switched off"), "off")
        ping_every = self._quiet.interval(now, PING_SECONDS, idle_quiet.QUIET_PING_SECONDS)
        if self._response_time_enabled:
            if now >= self._next_response_probe:
                self._next_response_probe = now + ping_every
                self._tick_response_ping()
        elif (now - self._last_tx >= ping_every
              or self._disk_usage_enabled and now >= self._next_disk_usage_ping):
            self._next_disk_usage_ping = now + disk_usage.INTERVAL
            self._tick_ping()
        if now - self._logged_at >= LOG_SECONDS:
            self._logged_at = now
            self._log_round_trips()
        if self._wifi_watch is not None and now - self._wifi_window_at >= wifi_pauses.WINDOW_SECONDS:
            self._judge_wifi_window(now)

    @property
    def wifi_pauses(self):
        """Whether this link's input shows Wi-Fi pauses (AWDL) now."""
        return self._wifi_watch is not None and self._wifi_watch.active and self._live

    def _judge_wifi_window(self, now):
        """No deadline of its own: it rides `_tick`, which a link carrying input wakes often."""
        start, self._wifi_window_at = self._wifi_window_at, now
        with self._lock:
            window = [sample for at, sample in self._samples if at > start]
        watch = self._wifi_watch
        try:
            change = watch.window(now, window, lambda: self._wifi_check(self._wifi_local))
        except Exception:
            LOGGER.exception("Could not judge Wi-Fi pauses towards %s", self.peer_name)
            return
        count, median, p95, share = watch.last
        if change == "started":
            LOGGER.info(
                "Wi-Fi pauses towards %s started: %d of the last %d windows had a low median and a tail of long round trips; "
                "this window %d samples, median %.1f ms, 95th percentile %.1f ms, %.0f%% at %d ms or more (Wi-Fi route, awdl0 active)",
                self.peer_name, watch.hits, watch.judged, count, median * 1000, p95 * 1000,
                share * 100, wifi_pauses.TAIL_FROM * 1000)
        elif change == "cleared":
            self._log_wifi_cleared(watch)

    def _log_wifi_cleared(self, watch):
        count, median, p95, share = watch.last
        LOGGER.info(
            "Wi-Fi pauses towards %s cleared: %s; last window %d samples, median %.1f ms, 95th percentile %.1f ms, %.0f%% at %d ms or more",
            self.peer_name, watch.reason, count, median * 1000, p95 * 1000, share * 100,
            wifi_pauses.TAIL_FROM * 1000)

    def _end_wifi_watch(self):
        watch = self._wifi_watch
        if watch is not None and watch.active:
            watch.reason = wifi_pauses.CLOSED
            self._log_wifi_cleared(watch)
        if watch is not None:
            watch.reset()

    def _log_round_trips(self):
        """Section 9's line for the minute just past: what was measured, and nothing when no input
        was on this link."""
        with self._lock:
            period, self._period = self._period, []
            sent_seq = self._written_seq
            sent_count = max(0, sent_seq - self._last_logged_sent_seq)
            self._last_logged_sent_seq = sent_seq
            pending = len(self._sent_at)
            oldest = self._sent_at[0] if self._sent_at else None
            last_acked = self._last_ack_seq
        if not period and not sent_count:
            return
        if not period:
            LOGGER.info(
                "round trip to %s: sent %d, acknowledged 0, oldest unacknowledged seq %d for %.1f s (%d pending, last acked seq %d)",
                self.peer_name, sent_count, oldest[0] if oldest else sent_seq,
                max(0.0, self._clock() - oldest[1]) if oldest else 0.0, pending, last_acked,
            )
            return
        ordered = sorted(sample for sample, _held in period)
        count = len(ordered)
        LOGGER.info(
            "round trip to %s: %d samples, median %.1f ms, 95th percentile %.1f ms, largest %.1f ms, mean held_us %.0f (input ACK, outbound connection)",
            self.peer_name, count, ordered[count // 2] * 1000, ordered[math.ceil(count * 0.95) - 1] * 1000,
            ordered[-1] * 1000, sum(held for _sample, held in period) / count)

    def _real_message(self, now):
        """Anything but liveness, either way: a quiet link is back at the full rate."""
        self._quiet.touch(now)
        self._next_response_probe = min(self._next_response_probe, now + PING_SECONDS)

    def _read_wait(self, now, buffered):
        """How long the reader may block before `_tick` has something to do. While input is
        unacknowledged, a write is in progress, a frame is part read or a large one holds the
        ack watchdog, it keeps READ_SECONDS. Otherwise it sleeps to the next ping, probe, silence
        or check deadline, at most a second: input sent meanwhile is then still checked against
        ACK_STALL_SECONDS on time, because its first check comes within a second of it."""
        with self._lock:
            busy = bool(self._sent_at) or self._ack_pause_since is not None
        if busy or buffered or self._writing:
            return READ_SECONDS
        ping_every = self._quiet.interval(now, PING_SECONDS, idle_quiet.QUIET_PING_SECONDS)
        due = [self._checked_at + 1.0, self._logged_at + LOG_SECONDS,
               self._quiet.silence_deadline(self._last_rx, SILENCE_SECONDS,
                                            idle_quiet.QUIET_INITIATOR_SILENCE_SECONDS)]
        if self._response_time_enabled:
            due.append(self._next_response_probe)
        else:
            due.append(self._last_tx + ping_every)
            if self._disk_usage_enabled:
                due.append(self._next_disk_usage_ping)
        return min(1.0, max(0.001, min(due) - now + 0.002))

    def _tick_ping(self):
        with self._cond:
            if self._ping_queued:
                return
            self._ping_queued = True
        if not self._enqueue(protocol.ping_msg(rtt_ms=self.response_time_ms if self._response_time_enabled else None), seq=False):
            self._ping_queued = False

    def _tick_response_ping(self):
        with self._cond:
            if self._ping_queued:
                return
            self._ping_queued = True
        probe = self._response_time.new_probe()
        if probe is None or not self._enqueue(protocol.ping_msg(
                probe=probe, rtt_ms=self.response_time_ms), seq=False):
            self._ping_queued = False

    @property
    def response_time_ms(self):
        if not self._live or not self._response_time_enabled:
            return None
        return self._response_time.response_time_ms

    @property
    def peer_response_time_ms(self):
        if not self._live or not self._response_time_enabled:
            return None
        return self._peer_response_time.response_time_ms

    @property
    def response_jitter_ms(self):
        if not self._live or not self._response_time_enabled:
            return None
        return self._response_time.jitter_ms

    # Sending

    def confirm_audio_control(self, route):
        service = getattr(self, '_audio_service', None)
        confirm = getattr(service, 'confirm_control', None)
        if confirm is None or confirm(self, self._session, route, role='controller'):
            return
        report = getattr(service, 'report_audio_problem', None)
        if report is None or not self.live():
            return
        if self.via_tunnel or self._secure_endpoint:
            report(self.peer_id, 'indirect' if self.via_tunnel else 'secure')
        elif 'audio_follow_v1' not in self._own_caps:
            report(self.peer_id, 'missing')
        elif 'audio_follow_v1' not in self._caps:
            report(self.peer_id, 'unsupported')

    def end_audio_control_for_focus(self, message):
        service = getattr(self, '_audio_service', None)
        end = getattr(service, 'end_control', None)
        if end is None:
            return
        peer = protocol.read_id(self.peer_id)
        data = message.get('data') or {}
        target = data.get('target')
        if isinstance(target, bytes) and len(target) == protocol.MACHINE_ID_SIZE:
            message = dict(message, data=dict(data, target=protocol.id_text(target)))
        focus = protocol.read_focus(message, peer) if peer is not None else None
        if focus is not None and not focus['malformed'] and not focus['here']:
            end(self, self._session, before=focus['route'])

    def post(self, message):
        """A message that carries no `seq`. False when the link is down, the queue is full, or the
        peer cannot take it; a clipboard keeps only the parts its capabilities cover."""
        if not self._live:
            return False
        kind = message.get("type")
        if isinstance(kind, str) and kind.startswith('server_'):
            if (kind not in _SERVER_ACTION_TYPES or 'server_v2' not in self._caps
                    or 'server_v2' not in self._own_caps):
                return False
            return self._enqueue(message, seq=False)
        if kind == 'desk_power':
            from core.desk_power import transport_allowed
            if not transport_allowed(self._own_caps, self._caps, message, secure=self._secure_endpoint):
                return False
        if kind == pip.MESSAGE:
            return (self._screen_allowed()
                    and self._screen_view_service.may_send(self._session, message)
                    and self._enqueue(message, seq=False))
        if kind == 'app_beam':
            return (self._app_beam_allowed() and self._app_beam_service.may_send(self._session, message)
                    and self._enqueue(message, seq=False))
        if kind == protocol.MSG_IDENTIFY_SCREENS and "identify_screens" not in self._caps:
            return True
        if not self._book.group_payload_allowed(self.peer_id, message, outgoing=True):
            return False
        if kind == 'node_mode':
            from .node_runtime import CAPABILITY
            if (self._secure_endpoint or self.via_tunnel or CAPABILITY not in self._caps
                    or CAPABILITY not in self._own_caps or getattr(self._book, 'node_session', None) is None):
                return False
            return self._enqueue(message, seq=False)
        if kind == setup_once.MESSAGE:
            return (setup_once.read(message) is not None and self._setup_allowed(outgoing=True, capability=setup_once.capability(message))
                    and self._enqueue(message, seq=False))
        if kind == portal_wire.MESSAGE:
            message = portal_wire.read(message)
            if message is None or not self._portal_may_send(message, self._session):
                return False
            return self._enqueue(message, seq=False)
        if (kind == protocol.MSG_FOCUS and not self._group_input_allowed()
                and not self._book.release_payload_allowed(self.peer_id, message, outgoing=True)):
            return False
        if isinstance(kind, str) and kind.startswith("group_"):
            from core.group_pairing import CAPABILITY, TYPES
            if (kind not in TYPES or self._secure_endpoint
                    or CAPABILITY not in self._caps or CAPABILITY not in self._own_caps):
                return False
        if kind in (key_routes.MESSAGE, key_routes.GRANTS):
            parsed = key_routes.read(message)
            if (parsed is None or kind != key_routes.MESSAGE or self._secure_endpoint or self.via_tunnel
                    or key_routes.CAPABILITY not in self._caps or key_routes.CAPABILITY not in self._own_caps):
                return False
            return self._enqueue(message, seq=False)

        if kind in _VIDEO_TYPES:
            if not self._video_may_send(message, self._session):
                return False
            from core.video_contract import validate
            try:
                message = validate(message)
            except (TypeError, ValueError):
                return False
        if kind in _SCREEN_STREAM_TYPES and not self._screen_stream_may_send(message, self._session):
            return False
        if kind in _HEADLESS_TYPES:
            if not self._headless_allowed():
                return False
            from core.headless_media import validate
            try:
                message = validate(message)
            except (TypeError, ValueError):
                return False
        if isinstance(kind, str) and kind.startswith('beam_'):
            if not self._beam_allowed():
                return False
            owner = self.beam_endpoint.owner_id if kind in beam_wire.RESPONSE_TYPES else self.peer_id
            message = beam_wire.read(message, owner_id=owner)
            if message is None:
                return False
            if kind in beam_wire.REQUEST_TYPES:
                message = self.beam_client.prepare(message)
                if message is None:
                    return False
        if kind == desktop_context_wire.MESSAGE:
            return False
        if kind == desktop_shortcuts_wire.MESSAGE:
            return False
        if kind == protocol.MSG_DESKTOP_ACTION:
            if (self._secure_endpoint or getattr(self, "_locked", False)
                    or protocol.DESKTOP_ACTION_CAPABILITY not in self._caps
                    or protocol.DESKTOP_ACTION_CAPABILITY not in self._own_caps
                    or protocol.read_desktop_action(message) is None):
                return False
        if kind == protocol.MSG_SHARED_FOCUS:
            if (self._secure_endpoint
                    or protocol.SHARED_POINTER_CAPABILITY not in self._caps
                    or protocol.SHARED_POINTER_CAPABILITY not in self._own_caps
                    or protocol.read_shared_focus(message) is None):
                return False
        if self._secure_endpoint and kind not in {protocol.MSG_FOCUS, protocol.MSG_PING}:
            return True
        if kind == protocol.MSG_FOCUS and 'headless_binding' in (message.get('data') or {}):
            required = ('headless_display_v1', 'display_peer_v1', 'displays')
            if (self._secure_endpoint or any(cap not in self._caps or cap not in self._own_caps
                                             for cap in required)):
                return False
            target = protocol.read_id(self.peer_id)
            focus = protocol.read_focus(message, target) if target is not None else None
            if (focus is None or focus['malformed'] or 'headless_binding' not in focus
                    or 'display_peer' not in focus):
                return False
        if kind == protocol.MSG_FOCUS and 'display_peer' in (message.get('data') or {}):
            required = ('displays', protocol.DISPLAY_PEER_CAPABILITY)
            if self._secure_endpoint or any(cap not in self._caps or cap not in self._own_caps for cap in required):
                return False
            target = protocol.read_id(self.peer_id)
            if target is None:
                return False
            focus = protocol.read_focus(message, target)
            if focus is None or focus['malformed'] or 'display_peer' not in focus:
                return False
        if kind == protocol.MSG_FOCUS and ("physical_display_v1" not in self._caps
                                          or "physical_display_v1" not in self._own_caps):
            message = {"type": kind, "data": dict(message.get("data") or {})}
            message["data"].pop("source_display", None)
        if kind == protocol.MSG_FOCUS and (self._secure_endpoint
                                          or protocol.SHARED_POINTER_CAPABILITY not in self._caps
                                          or protocol.SHARED_POINTER_CAPABILITY not in self._own_caps):
            data = dict(message.get("data") or {})
            if "shared_pointer" in data or "origin" in data:
                data.pop("shared_pointer", None)
                data.pop("origin", None)
                message = {"type": kind, "data": data}
        if kind == protocol.MSG_FOCUS and (self._secure_endpoint
                                          or protocol.INPUT_LANGUAGE_CAPABILITY not in self._caps
                                          or protocol.INPUT_LANGUAGE_CAPABILITY not in self._own_caps):
            data = dict(message.get("data") or {})
            if "input_language" in data:
                data.pop("input_language", None)
                message = {"type": kind, "data": data}
        if kind == protocol.MSG_FOCUS:
            self.end_audio_control_for_focus(message)
        if kind in (protocol.MSG_FOCUS, protocol.MSG_SWITCH) and "displays" not in self._caps:
            data = dict(message.get("data") or {})
            data.pop("display", None)
            data.pop("side", None)
            message = {"type": kind, "data": data}
        if kind == clipboard_sync.MESSAGE:
            if (clipboard_sync.CAPABILITY not in self._caps
                    or clipboard_sync.CAPABILITY not in self._own_caps
                    or not clipboard_sync.valid_message(message)):
                return False
        if kind == protocol.MSG_FILE:
            if (protocol.FILE_CAPABILITY not in self._caps
                    or protocol.FILE_CAPABILITY not in self._own_caps
                    or protocol.read_file(message, self._file_frame_budget()) is None):
                return False
        if kind == protocol.MSG_FILE_DRAG:
            required = protocol.FILE_DRAG_REQUIRED
            if (any(cap not in self._caps or cap not in self._own_caps for cap in required)
                    or protocol.read_file_drag(message) is None):
                return False
        if kind == protocol.MSG_CLIPBOARD:
            data = dict(message.get("data") or {})
            if "clipboard" not in self._caps:
                data.pop("text", None)
            if "clipboard_image" not in self._caps:
                data.pop("image", None)
                data.pop("image_format", None)
            if not data.get("text") and "image" not in data:
                return True
            message = {"type": kind, "data": data}
        elif kind in phone_layout.LEGACY_WIRE_TYPES:
            # Desktop connections are responders for this extension; never relay a layout.
            return False
        elif _CAP_FOR.get(kind) is not None and _CAP_FOR[kind] not in self._caps:
            return True
        return self._enqueue(message, seq=False)

    def _setup_allowed(self, *, outgoing=False, capability=setup_once.CAPABILITY):
        return (self._live and self._session is not None and not self._secure_endpoint
                and not self.via_tunnel and setup_once.transport_allowed(
                    self._book, self.peer_id, self.key_id, self.peer_platform,
                    self._own_caps, self._caps, outgoing=outgoing, capability=capability))

    def _video_allowed(self):
        entry = self.entry()
        return bool(self._video_service is not None and self._live
            and not self.via_tunnel and not self._secure_endpoint
            and 'video-v1' in self._caps and 'video-v1' in self._own_caps
            and entry is not None and entry.get('in_use', True) is True and entry.get('id') == self.peer_id
            and self._book.group_payload_allowed(self.peer_id, {'type': 'video_offer'}))

    def _video_may_send(self, message, session):
        if self._screen_stream_may_send(message, session):
            return True
        if not self._video_allowed() or session is not self._session:
            return False
        try:
            return self._video_service.may_send(self, message) is True
        except Exception:
            return False

    def _screen_stream_allowed(self):
        entry = self.entry()
        return bool(getattr(self, '_screen_stream_service', None) is not None and self._live
            and not self.via_tunnel and not self._secure_endpoint
            and all(cap in self._caps and cap in self._own_caps for cap in ('video-v1', 'screen-view-v1'))
            and entry is not None and entry.get('in_use', True) is True and entry.get('id') == self.peer_id
            and self._book.group_payload_allowed(self.peer_id, {'type': 'video_offer'}))

    def _screen_stream_may_send(self, message, session):
        if not self._screen_stream_allowed() or session is not self._session:
            return False
        return self._screen_stream_service.may_send(protocol.read_id(self.peer_id), message, session=session)

    def _headless_allowed(self):
        required = ('headless_display_v1', 'display_peer_v1', 'displays')
        return (self._live and not self.via_tunnel and not self._secure_endpoint
                and all(cap in self._caps and cap in self._own_caps for cap in required))

    def _app_beam_allowed(self):
        from . import app_beam
        entry = self.entry()
        return bool(self._app_beam_service is not None and self._app_beam_service.enabled and self._live
                    and not self.via_tunnel and not self._secure_endpoint
                    and self.peer_platform in app_beam.DESKTOPS
                    and app_beam.CAPABILITY in self._caps and app_beam.CAPABILITY in self._own_caps
                    and entry and entry.get('in_use', True) is True and entry.get('id') == self.peer_id
                    and type(entry.get('port')) is int and entry['port'] > 0
                    and self._book.group_payload_allowed(self.peer_id, {'type': app_beam.MESSAGE}))

    def _screen_allowed(self):
        entry = self.entry()
        return bool(self._screen_view_service is not None and self._live
            and not self.via_tunnel and not self._secure_endpoint
            and self.peer_platform in portal_wire.DESKTOPS
            and pip.CAPABILITY in self._caps and pip.CAPABILITY in self._own_caps
            and isinstance(entry, dict) and entry.get('in_use', True) is True
            and entry.get('id') == self.peer_id
            and type(entry.get('port')) is int and entry['port'] > 0
            and self._book.group_payload_allowed(self.peer_id, {'type': pip.MESSAGE}))

    def _portal_allowed(self):
        entry = self.entry()
        return bool(self._portal_peek_service is not None and self._live
            and not self.via_tunnel and not self._secure_endpoint
            and self.peer_platform in portal_wire.DESKTOPS
            and portal_wire.CAPABILITY in self._caps and portal_wire.CAPABILITY in self._own_caps
            and isinstance(entry, dict) and entry.get('in_use', True) is True
            and entry.get('id') == self.peer_id
            and type(entry.get('port')) is int and entry['port'] > 0
            and self._book.group_payload_allowed(self.peer_id, {'type': portal_wire.MESSAGE}))

    def _portal_post(self, key, message):
        return key is self._session and key is self._portal_key and self.post(message)

    def _portal_may_send(self, message, session):
        if not self._portal_allowed() or session is not self._session or self._portal_key is not session:
            return False
        try:
            return self._portal_peek_service.may_send(session, message, session) is True
        except Exception:
            return False

    def _beam_allowed(self):
        entry = self.entry()
        return bool(self._live and not self._secure_endpoint and self.beam_endpoint is not None
                    and beam_wire.negotiated_capability(self._own_caps, self._caps)
                    and entry is not None and entry.get('in_use', True) is True
                    and entry.get('id') == self.peer_id)

    def _refresh_beam_menu(self):
        if self._beam_allowed():
            self.post(beam_wire.message('beam_menu_get', dict(owner_id=self.peer_id,
                request_id=str(uuid.uuid4()), set_id=None)))

    def _beam_changed(self):
        sets = set(self._beam_sets)
        default = self.beam_endpoint.store.menu_snapshot(self.peer_id)
        if default is not None:
            sets.add(default['set_id'])
        for set_id in sets:
            self.post(beam_wire.message('beam_changed', dict(owner_id=self.beam_endpoint.owner_id,
                set_id=set_id, collection_revision=self.beam_endpoint.store.collection_revision)))

    def send_input(self, message):
        """An input message: given the link's next `seq` and its send time recorded. False when the
        link is down or its queue is full, which the caller treats as the link having failed."""
        kind = message.get("type")
        if kind not in protocol.INPUT_TYPES or not self._live or not self._group_input_allowed():
            return False
        if self._secure_endpoint and kind in {protocol.MSG_TEXT, protocol.MSG_GESTURE, protocol.MSG_INPUT_LANGUAGE}:
            return True
        if kind == protocol.MSG_INPUT_LANGUAGE and (
                protocol.INPUT_LANGUAGE_CAPABILITY not in self._caps
                or protocol.INPUT_LANGUAGE_CAPABILITY not in self._own_caps):
            return True
        if kind in _CAP_FOR and _CAP_FOR[kind] not in self._caps:
            return True
        if kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP) and (message.get("data") or {}).get("key") in MEDIA_KEYS and "media_keys" not in self._caps:
            return True
        if "origin" in (message.get("data") or {}) and (
                self._secure_endpoint
                or protocol.SHARED_POINTER_CAPABILITY not in self._caps
                or protocol.SHARED_POINTER_CAPABILITY not in self._own_caps):
            data = dict(message["data"])
            data.pop("origin", None)
            message = {"type": kind, "data": data}
        if "input_language" in (message.get("data") or {}) and (
                self._secure_endpoint
                or protocol.INPUT_LANGUAGE_CAPABILITY not in self._caps
                or protocol.INPUT_LANGUAGE_CAPABILITY not in self._own_caps):
            data = dict(message["data"])
            data.pop("input_language", None)
            message = {"type": kind, "data": data}
        return self._enqueue(message, seq=True)

    def _group_input_allowed(self):
        entry = self.entry()
        return (self._book.group_input_allowed(self.peer_id)
                and (not entry.get("group_id") or entry.get("send") is True)) if entry else False

    def _enqueue(self, message, seq):
        screen_frame = message.get('type') == pip.MESSAGE and message.get('action') == 'frame'
        portal_frame = (message.get('type') == portal_wire.MESSAGE
                        and message.get('data', {}).get('kind') in ('frame', 'reciprocal_frame'))
        bulk = not seq and (message.get("type") == protocol.MSG_FILE or portal_frame or screen_frame)
        with self._cond:
            if not self._live:
                return False
            if screen_frame:
                for queued in tuple(self._bulk_outbox):
                    if queued.get('type') == pip.MESSAGE and queued.get('action') == 'frame':
                        self._bulk_outbox.remove(queued)
                        self._queued_bytes = max(0, self._queued_bytes - _weight(queued))
            if portal_frame:
                for queued in tuple(self._bulk_outbox):
                    if (queued.get('type') == portal_wire.MESSAGE
                            and queued.get('data', {}).get('kind') == message['data']['kind']):
                        self._bulk_outbox.remove(queued)
                        self._queued_bytes = max(0, self._queued_bytes - _weight(queued))
            if seq:
                data = dict(message.get("data") or {})
                data["seq"] = self._seq + 1
                message = {"type": message["type"], "data": data}
            merged = None
            if seq and self._outbox:
                merged = protocol.coalesce_mousemove(self._outbox[-1], message, preserve_path="motion_path" in self._caps)
                if merged is None and ("motion_path" not in self._caps
                                       and len(self._sent_at) + len(self._outbox) >= JOIN_ANY_AFTER):
                    merged = protocol.coalesce_mousemove(self._outbox[-1], message)
                    if merged is not None:
                        del merged["data"]["samples"]
                if merged is None:
                    merged = protocol.coalesce_scroll(self._outbox[-1], message)
            previous_size = _weight(self._outbox[-1]) if merged is not None else 0
            added_size = _weight(merged) - previous_size if merged is not None else _weight(message)
            total_queued = len(self._outbox) + len(self._bulk_outbox)
            if ((merged is None and total_queued >= QUEUE_LIMIT)
                    or self._queued_bytes + added_size > QUEUE_BYTES):
                return False
            self._queued_bytes += added_size
            if message.get("type") == key_routes.MESSAGE and message["data"]["down"]:
                self._key_sent_at[message["data"]["key"]] = self._clock()
            elif message.get("type") == protocol.MSG_KEYDOWN and message["data"].get("key") in MEDIA_KEYS:
                self._key_sent_at[message["data"]["key"]] = self._clock()
            if seq:
                self._seq += 1
                self.last_sent_seq = self._seq
                self._queued_at[self._seq] = time.monotonic()
            if bulk:
                self._bulk_outbox.append(message)
            elif merged is not None:
                old_seq = self._outbox[-1]["data"]["seq"]
                self._queued_at[self._seq] = self._queued_at.pop(old_seq)
                self._outbox[-1] = merged
            else:
                self._outbox.append(message)
            self._timing.trace.event("enqueue", message)
            self._cond.notify()
            return True

    def discard_clipboard(self):
        """Drop outgoing clipboard frames that the writer has yet to take from the queue,
        preserving input, control, and file-transfer frames."""
        with self._cond:
            dropped = 0
            kept = collections.deque()
            for message in self._outbox:
                if _is_outgoing_clipboard_frame(message):
                    dropped += _weight(message)
                else:
                    kept.append(message)
            if len(kept) != len(self._outbox):
                self._queued_bytes = max(0, self._queued_bytes - dropped)
                self._outbox = kept
                self._cond.notify_all()

    def _input_ready(self):
        """The head of the outbox may go: input waits while INPUT_WINDOW frames are unacknowledged."""
        return self._window_open() and self._motion_wait() is None

    def _window_open(self):
        return bool(self._outbox) and not (
            len(self._sent_at) >= INPUT_WINDOW and self._outbox[0].get("type") in protocol.INPUT_TYPES)

    def _late_after(self):
        return min(sample for _at, sample in self._samples) + MOVE_LATE_SECONDS if self._samples else math.inf

    def _late(self, seconds):
        return seconds > MOVE_LATE_SECONDS and seconds > self._late_after()

    def _motion_wait(self):
        if len(self._outbox) != 1 or self._outbox[0].get("type") != protocol.MSG_MOUSEMOVE or not self._sent_at:
            return None
        now = self._clock()
        if self._move_spacing < MOVE_SPACING_SECONDS and self._late(now - self._sent_at[0][1]):
            self._move_spacing = MOVE_SPACING_SECONDS
        spacing = self._move_spacing
        if self._peer_joins_moves or now < self._link_slow_until:
            if len(self._sent_at) < SPACED_WINDOW:
                return None
        elif spacing == MOVE_SPACING_SECONDS and len(self._sent_at) >= LATE_WINDOW:
            spacing = LATE_HOLD_SECONDS
        wait = self._move_sent_at + spacing - now
        return wait if wait > 0 else None

    def _take_input_locked(self):
        message = self._outbox.popleft()
        self._queued_bytes = max(0, self._queued_bytes - _weight(message))
        if len(self._sent_at) >= LATE_WINDOW:
            self._few_unanswered_since = math.inf
        if message.get("type") == protocol.MSG_MOUSEMOVE:
            self._move_sent_at = self._clock()
            data = message["data"]
            if self._move_spacing and not self._peer_joins_moves and len(data.get("samples", ())) > 1:
                message = dict(message, data=dict(data, samples=[[data["dx"], data["dy"]]]))
        return message

    def _writable(self):
        return self._input_ready() or bool(self._bulk_outbox)

    def _write(self, sock, session, timing=None):
        timing = timing or self._timing
        try:
            while True:
                with self._cond:
                    while self._stall.is_set() or not self._writable():
                        if self._sock is not sock:
                            return
                        # Queue changes, advancing ACKs and close notify this condition. Only
                        # the test stall can clear without notification, so it retains a timeout.
                        stalled = self._stall.is_set()
                        wait = WRITER_WAIT_SECONDS if stalled else self._motion_wait()
                        if wait is None and self._window_open():
                            continue
                        waited_at = time.monotonic()
                        self._cond.wait(wait)
                        if stalled:
                            timing.add("writer_wait_lag", time.monotonic() - waited_at - wait)
                    if self._sock is not sock:
                        return
                    if self._input_ready():
                        message = self._take_input_locked()
                    else:
                        message = self._bulk_outbox.popleft()
                        self._queued_bytes = max(0, self._queued_bytes - _weight(message))
                    queued_at = self._queued_at.pop((message.get("data") or {}).get("seq"), None)
                    self._writing = True
                    self._last_progress = self._clock()
                seq = message.get("data", {}).get("seq")
                if (message.get('type') == pip.MESSAGE and
                        (session is not self._session or not self._screen_allowed()
                         or not self._screen_view_service.may_send(session, message))):
                    with self._cond:
                        self._writing = False
                    continue
                if (message.get('type') == 'app_beam' and
                        (session is not self._session or not self._app_beam_allowed()
                         or not self._app_beam_service.may_send(session, message))):
                    with self._cond:
                        self._writing = False
                    continue
                if (message.get('type') == setup_once.MESSAGE and
                        (session is not self._session or not self._setup_allowed(outgoing=True, capability=setup_once.capability(message)))):
                    with self._cond:
                        self._writing = False
                    continue
                if (message.get('type') == portal_wire.MESSAGE
                        and not self._portal_may_send(message, session)):
                    with self._cond:
                        self._writing = False
                    continue
                if message.get('type') in _VIDEO_TYPES and not self._video_may_send(message, session):
                    with self._cond:
                        self._writing = False
                    continue
                if message.get('type') in _SCREEN_STREAM_TYPES and not self._screen_stream_may_send(message, session):
                    with self._cond:
                        self._writing = False
                    continue
                if (not self._book.group_payload_allowed(self.peer_id, message, outgoing=True)
                        or ((message.get("type") in protocol.INPUT_TYPES or message.get("type") == protocol.MSG_FOCUS)
                            and not self._group_input_allowed()
                            and not self._book.release_payload_allowed(self.peer_id, message, outgoing=True))):
                    with self._cond:
                        self._writing = False
                    continue
                if isinstance(message.get('type'), str) and message['type'].startswith('beam_'):
                    allowed = self._beam_allowed()
                    if allowed and message['type'] in beam_wire.REQUEST_TYPES:
                        allowed = self.beam_client.pending(message)
                    elif allowed:
                        allowed = self.beam_endpoint.response_current(self.peer_id, message)
                    if not allowed:
                        with self._cond:
                            self._writing = False
                        continue
                write_at = time.monotonic()
                if queued_at is not None:
                    timing.add("input_queue", write_at - queued_at)
                if seq is not None and message["type"] in protocol.INPUT_TYPES:
                    # Before the write: the peer's `ack` can reach the reader before this thread
                    # runs again, and it must find the seq already counted as sent.
                    with self._lock:
                        self._written_seq = seq
                        self._sent_at.append((seq, self._clock()))
                        self._ack_stall_credit[seq] = 0.0
                    self._check_sent_record()
                if message.get("type") == protocol.MSG_PING and self._disk_usage_enabled:
                    message = disk_usage.attach(message)
                if message.get("type") == protocol.MSG_PING and self._response_time_enabled:
                    rtt_ms = self.response_time_ms
                    if rtt_ms is not None:
                        data = dict(message.get("data") or {})
                        data["rtt_ms"] = rtt_ms
                        message = dict(message, data=data)
                if message.get('type') in _SCREEN_STREAM_TYPES | _VIDEO_TYPES:
                    from core.screen_view_contract import to_wire
                    message = to_wire(message, wrapped=self.peer_platform in ('ios', 'android'))
                message = timing.trace.prepare(message)
                frame = memoryview(session.seal(message))
                counter = int.from_bytes(frame[4:8], "big")
                timing.trace.queue_depth(sock)
                timing.trace.event("tx_begin", message, counter=counter, size=len(frame))
                sent = 0
                if message.get("type") == protocol.MSG_PING:
                    probe = (message.get("data") or {}).get("probe")
                    if probe is not None and self._response_time_enabled:
                        self._response_time.sent(probe)
                while sent < len(frame):
                    try:
                        sent += sock.send(frame[sent:sent + SEND_CHUNK])
                        self._last_progress = self._clock()
                    except socket.timeout:
                        if self._sock is not sock:
                            return
                timing.trace.event("tx_done", message, counter=counter, size=len(frame))
                timing.trace.queue_depth(sock)
                if message.get("type") == protocol.MSG_PING and "echo" not in (message.get("data") or {}):
                    with self._cond:
                        self._ping_queued = False
                self._last_tx = self._clock()
                if idle_quiet.real(message):
                    self._real_message(self._last_tx)
                timing.add("write", time.monotonic() - write_at)
                self._writing = False
        except (OSError, protocol.ProtocolError, ValueError) as exc:
            LOGGER.info("Sending to %s failed: %s", self.peer_name, exc)
            self._close(only=sock)

    # Acknowledgements (section 9)

    def _check_sent_record(self):
        if len(self._sent_at) > SENT_RECORD_LIMIT:
            raise protocol.ProtocolError("the peer has not acknowledged anything it was sent")

    def _ack(self, ack):
        seq, held = ack["seq"], ack["held_us"]
        now = self._clock()
        with self._lock:
            if seq < self._last_ack_seq:
                raise protocol.ProtocolError("ack moved backwards")
            if seq > self._written_seq:
                raise protocol.ProtocolError("ack is ahead of anything sent")
            advanced = seq > self._last_ack_seq
            if advanced and seq > 0:
                self._last_ack_progress_at = now
            self._last_ack_seq = seq
            self.last_ack_at = now
            sent = None
            while self._sent_at and self._sent_at[0][0] <= seq:
                sent_seq, at = self._sent_at.popleft()
                self._ack_stall_credit.pop(sent_seq, None)
                if sent_seq == seq:
                    sent = at
            if advanced and sent is not None:
                sample = max(0.0, now - sent - held / 1_000_000)
                if sample > SLOW_LINK_SECONDS and sent >= self._few_unanswered_since:
                    self._link_slow_until = now + SLOW_LINK_FOR_SECONDS
                if self._late(sample):
                    self._move_spacing = MOVE_SPACING_SECONDS
                else:
                    self._move_spacing *= MOVE_SPACING_STEP
                    if self._move_spacing < MOVE_SPACING_FLOOR:
                        self._move_spacing = 0.0
                self._samples.append((now, sample))
                self._period.append((sample, held))
            while self._samples and now - self._samples[0][0] > WINDOW_SECONDS:
                self._samples.popleft()
            if self._few_unanswered_since == math.inf and len(self._sent_at) < LATE_WINDOW:
                self._few_unanswered_since = now
            if advanced:
                self._cond.notify_all()
            if ack["locked"] and not self._locked:
                self._desktop_action_session = object()
            self._locked = ack["locked"]

    @property
    def peer_locked(self):
        return bool(getattr(self, "_locked", False)) and self._live

    def round_trips(self, max_age=WINDOW_SECONDS):
        """The round trips measured in the last `max_age` seconds (thirty at most), oldest first."""
        now = self._clock()
        with self._lock:
            return [sample for at, sample in self._samples if now - at <= min(max_age, WINDOW_SECONDS)]

    # Following a peer to a new endpoint (section 6)

    def _another_computer_at(self, entry):
        names = {name for address, port, name in self._heard
                 if (address, port) == (entry.get("host"), entry.get("port"))}
        return bool(names) and entry.get("name") not in names

    def follow(self, machines):
        """`machines`: what discovery hears, dicts with `name`, `address` and, while that machine shows
        a code, `id`. Only an endpoint learnt into an empty entry may follow discovery; saved choices,
        including older entries without provenance, stay put. A link down for ten seconds is
        tried once at a beacon endpoint with this entry's exact name, at most every thirty seconds.
        A beacon without a port uses the saved port. The endpoint is saved only once the link
        authenticates. Two machines may share a name, so a beacon whose `id` is another machine's
        is passed over, one at another paired machine's saved endpoint is tried after the
        rest (the two may have swapped endpoints), and several are tried in turn rather than the
        first for ever."""
        if self._live or self.key_id is None:
            return
        self._heard = tuple((machine.get("address"), machine.get("port"), machine.get("name"))
                            for machine in machines if isinstance(machine, dict))
        now = self._clock()
        if now - self.down_since < FOLLOW_AFTER_SECONDS:
            return
        if self._followed_at is not None and now - self._followed_at < FOLLOW_EVERY_SECONDS:
            return
        entry = self.entry()
        if entry is None or self._target(entry) is None or not entry.get("name"):
            return
        if entry.get("host_pinned") is not False:
            return
        others = {(peer.get("host"), peer.get("port")) for peer in self._book.peers()
                  if peer.get("token") != self.token}
        own_id = entry.get("id")
        found = []
        for machine in machines:
            if not isinstance(machine, dict) or machine.get("name") != entry["name"]:
                continue
            address = machine.get("address")
            port = machine.get("port", entry.get("port"))
            if (not isinstance(address, str) or not address or isinstance(port, bool)
                    or not isinstance(port, int) or not 1 <= port <= 65535
                    or (address, port) == (entry.get("host"), entry.get("port"))
                    or (own_id and machine.get("id") and machine["id"] != own_id)):
                continue
            if (address, port) not in found:
                found.append((address, port))
        found = [endpoint for endpoint in found if endpoint not in others] + [endpoint for endpoint in found if endpoint in others]
        if not found:
            return
        endpoint = found[(found.index(self._followed_to) + 1) % len(found)] if self._followed_to in found else found[0]
        self._followed_at = now
        self._followed_to = endpoint
        with self._lock:
            self._try_host, self._try_port = endpoint
        self._wake.set()


class _Interruptible:
    """The handshake's socket: `recv` waits in short slices so `stop()` is noticed within a tenth
    of a second. Shutting a socket down from another thread does not wake a blocked read on every
    platform (macOS does not), and a handshake can otherwise hold a stopped link for five seconds."""

    def __init__(self, sock, stopped):
        self._sock = sock
        self._stopped = stopped
        self._timeout = None

    def settimeout(self, value):
        self._timeout = value

    def recv(self, size):
        end = None if self._timeout is None else time.monotonic() + self._timeout
        while True:
            if self._stopped.is_set():
                raise OSError(errno.ECONNABORTED, "the link was stopped")
            left = 0.1 if end is None else min(0.1, end - time.monotonic())
            if left <= 0:
                raise socket.timeout("timed out")
            self._sock.settimeout(left)
            try:
                return self._sock.recv(size)
            except socket.timeout:
                continue

    def __getattr__(self, name):
        return getattr(self._sock, name)


def _is_outgoing_clipboard_frame(message):
    if not isinstance(message, dict):
        return False
    kind = message.get("type")
    if kind == protocol.MSG_CLIPBOARD:
        return True
    if kind == clipboard_sync.MESSAGE:
        data = message.get("data")
        return isinstance(data, dict) and data.get("kind") in ("offer", "chunk", "finish")
    return False


def _weight(message):
    """Account for payload-bearing frames in the bounded outbox."""
    if message.get("type") == protocol.MSG_MOUSEMOVE:
        return len((message.get("data") or {}).get("samples", ())) * 32
    if message.get("type") == protocol.MSG_FILE:
        data = message.get("data")
        if isinstance(data, dict) and data.get("kind") == "chunk" and isinstance(data.get("bytes"), str):
            return len(data["bytes"]) + 128
        return len(json.dumps(message, ensure_ascii=True).encode("utf-8"))
    if message.get("type") in (clipboard_sync.MESSAGE, portal_wire.MESSAGE, pip.MESSAGE):
        return len(json.dumps(message, ensure_ascii=True).encode("utf-8"))
    if message.get("type") != protocol.MSG_CLIPBOARD:
        return 0
    data = message.get("data") or {}
    return len(data.get("text") or "") * 4 + len(data.get("image") or "")


def _close_socket(sock):
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass
