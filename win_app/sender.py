"""This PC's own keyboard and mouse going to its peers: the Windows half of WIRE.md sections 3 to 5.

One outbound link per peer with `send` on (core/link.py), and the owner state machine
(core/owner.py) deciding where each input event goes: here, or to one peer. This module is the glue
between the two and the platform: it feeds the owner the events the hooks capture, carries out what
the owner answers (messages on links, the clipboard, the pointer landing, the pin that holds the
pointer still while input is elsewhere), and arms this PC's own zones (WIRE.md section 8) so a push
through one takes the peer beyond it.

No platform name is imported here: the desktop, the clipboard and the way a hook says what happened
(`on_button`, `on_wheel`, `on_pointer_move`, `on_motion`, `on_key`) are handed in, so the Linux
shell reaches the same code. Keys arrive with the names Windows capture gives them, the Windows
key as "ctrl" and Ctrl as "cmd", and leave as the physical key (`PHYSICAL`) before core/keytable.py
names them for each peer.

The shortcut and the Send button pick the machine core.ways.shortcut_peer names: the one input was
last on while it can take input, else the first that can. A tray item per machine picks its own,
and a push through a zone picks that zone's peer.
"""

import collections
import copy
import ipaddress
import logging
import os
import queue
import sys
import threading
import time
from typing import Callable, Optional, Tuple

from core import crossing_resistance, screen_options
from core import ignored
from core import input_blocked
from core import keyboard_sync
from core.mouse_shortcuts import MouseShortcuts
try:
    import keyboard_language
except ModuleNotFoundError:
    from win_app import keyboard_language
from core import clipboard as clipboard_module
from core.capture_types import LostKey
from core import media_key_policy
from core import key_routes
from core import keytable
from core import owner as owner_module
from core import peerlist
from core import protocol, feature_flags
from core import crossing_gate
from core import desk_zones, profiles
from core import special_keys
from core import receiver
from core import reverse_desktop
from core import return_edge
from core.local_screens import LocalScreens
from core.display_peer_runtime import Runtime as DisplayPeerRuntime
from core.escape_home import EscapeHome
from core.shake import HomeHold, ShakeDetector
from core import ways
from core import wol
from core.i18n import N_, tr

LOGGER = logging.getLogger(__name__)

SEND_QUEUE_SIZE = 4096
MOTION_INTERVAL_SECONDS = 0.002
# Moves are paced only once this much input is queued or unacknowledged on the link: the 2 ms wait
# exists to stop a 1000 Hz stream flooding a peer that is behind, and costs a move about a
# millisecond when the peer is not, so a link that is keeping up is sent every move at once.
PACE_BACKLOG = 4
# The longest one move waits for a behind peer that does not read `motion_path` (before 1.5.10).
OLDER_PEER_HOLD_SECONDS = 0.25
MONITORS_MAX_AGE_SECONDS = 1.0
TICK_SECONDS = 0.1
ROUND_TRIP_MAX_AGE_SECONDS = 5.0
WAKE_POLL_SECONDS = 0.5
# How long a machine that is being driven waits for its driver to let go before it gives up on
# the move it was asked for: the responder's own forced end is one second.
LET_GO_WAIT_SECONDS = 1.5
WAKING_STATUS = N_("Waking {name}…")
NOT_WOKEN_STATUS = N_("{name} did not wake")
NOT_CONNECTED_STATUS = N_("Not connected")

# The capture names this PC's Ctrl "cmd" and its Windows key "ctrl", the Semantic style; the key
# table takes the physical key, so the two are swapped back here.
PHYSICAL = {"cmd": "ctrl", "cmd_r": "ctrl_r", "ctrl": "cmd", "ctrl_r": "cmd_r"}
MEDIA_KEYS = frozenset(
    {"volume_mute", "volume_down", "volume_up", "media_next", "media_prev", "media_stop", "media_play_pause", "brightness_up", "brightness_down"}
)
MODIFIER_KEYS = frozenset({"shift", "shift_r", "ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r"})
# What this machine tells its peers it is (WIRE.md section 2); Linux and Windows read keys alike.
OWN_PLATFORM = "linux" if sys.platform.startswith("linux") else "windows"
INPUT_TYPES = protocol.INPUT_TYPES

# What the owner's reasons for bringing input home say, naming the machine (WIRE.md section 5).
HOME_REASONS = {
    "not_allowed": N_("{name} does not accept input from this computer. On {name}, change Input direction in Computers."),
    "sent_home": N_("{name} sent the input back"),
    "refused": N_("{name} would not take the input"),
    "malformed": N_("{name} would not take the input"),
}


def _at_edge(edge) -> str:
    return f", at its {edge} edge" if isinstance(edge, str) else ""


def is_this_machine(host: str, local_addresses=None, address_towards=None) -> bool:
    """Whether `host` is this PC rather than a peer. Worth a guard of its own: a peer's address is
    learned from the peer address of its own link, and when the Mac connects through the macOS 27
    SSH tunnel that address is 127.0.0.1 -- this PC's. Connecting there would reach this PC's own
    receiver, authenticate with the pair's token, and the responder would take it for the peer's
    second link and close the real one.

    Two answers are consulted, because the first one fails silently: the hostname-based address
    list is empty on a PC whose name does not resolve, and an empty list would have said "not this
    machine" for this machine's own address. The route probe asks the stack which local address
    would reach `host`; for this PC's own address that is the address itself."""
    if not host:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_loopback or address.is_unspecified:
        return True
    from core import pairing

    if local_addresses is None:
        local_addresses = pairing._local_ipv4_addresses()
    if host in local_addresses:
        return True
    if address_towards is None:
        address_towards = pairing.local_address_towards
    try:
        return address_towards(host) == host
    except OSError:
        return False


class LinkSender:
    """The links to every peer this PC may send to, and the decision -- taken on the hook thread --
    of whether each local input event belongs to this PC or to one of them.

    `book` is a `receiver.PeerBook` over the app's settings and `zones()` gives this PC's zones as
    settings.json keeps them. `identity()` is this machine as a `hello` says it. Callbacks, each
    from a worker thread (a GUI marshals them): `status_callback(connected, detail)` for the machine
    the shortcut would pick, `redirect_callback(redirecting)`, `pressure_callback(edge, pressure, crossed, part)` and
    `arrival_peer_callback(peer, edge, x, y, current)`, or the legacy `arrival_callback(edge, x, y)`.
    `driven()` says whether a peer's input is on this PC, and
    `send_peer_home()` sends it home, both the responder's, handed in by the app that owns both
    halves. `desktop` and `clipboard` are the platform's modules. `hardware(host)` is this PC's
    hardware address on the interface that reaches `host`, which each link sends in its own `hello`."""
    # Class defaults: the reverse (phone control) state exists before __init__ runs it.
    reverse_responder = None
    _reverse_peers = frozenset()
    _drag_spent_edge = False


    @property
    def jump_recording(self):
        return getattr(self, "_jump_recording", False)

    @jump_recording.setter
    def jump_recording(self, value):
        if bool(value) != getattr(self, "_jump_recording", False):
            self.recording_generation = getattr(self, "recording_generation", 0) + 1
            self._jump_modifiers.clear()
            self._jump_pressed.clear()
        self._jump_recording = bool(value)

    def __init__(
        self,
        book: receiver.PeerBook,
        identity: Callable[[], dict],
        *,
        zones: Callable[[], list] = lambda: [],
        status_callback: Callable[[bool, str], None] = None,
        redirect_callback: Callable[[bool], None] = None,
        pressure_callback: Callable[[str, float, bool, Optional[str]], None] = None,
        arrival_callback: Callable[[str, int, int], None] = None,
        arrival_peer_callback=None,
        desktop=None,
        clipboard=None,
        clipboard_settings: Callable[[], dict] = lambda: {},
        clipboard_progress: Optional[Callable[[dict], None]] = None,
        clipboard_files: Optional[Callable[[bytes, list], None]] = None,
        links=None,
        mouse_only_supported=True,
        is_local=is_this_machine,
        clock=time.monotonic,
        wake_sender=wol.send_magic_packet,
        mac_lookup=wol.lookup_mac,
        hardware: Callable[[str], str] = None,
        own_screens_pressure_callback: Callable[[str, float, bool, Optional[str], Optional[Tuple[int, int]]], None] = None,
        audio_service=None,
        headless_service=None,
        video_service=None,
        portal_peek_service=None,
        app_beam_service=None,
        screen_view_service=None,
        screen_stream_service=None,
        keyboard_language_backend=None,
    ) -> None:
        self._book = book
        self.audio_service = audio_service
        self.headless_service = headless_service
        self.video_service = video_service
        self.portal_peek_service = portal_peek_service
        self.app_beam_service = app_beam_service
        self.screen_view_service = screen_view_service
        self.screen_stream_service = screen_stream_service
        self.beam_endpoint = None
        self.beam_result_callback = None
        self._identity = identity
        self._hardware = hardware
        self._zones = zones
        self._status_callback = status_callback
        self._redirect_callback = redirect_callback
        self._pressure_callback = pressure_callback
        self._own_screens_pressure_callback = own_screens_pressure_callback
        self._arrival_callback = arrival_callback
        self._arrival_peer_callback = arrival_peer_callback
        self._desktop = desktop
        self.local_actions = None
        self.sync_pointer_position = None
        self.crossing_hold_changed = None
        self.incoming_crossing_held = lambda: False
        self._local_pointer_before = None
        self._clipboard = clipboard
        self._clipboard_settings = clipboard_settings
        self._clipboard_files = clipboard_files
        self._clipboard_generations = {}
        self._clipboard_channel = clipboard_module.ClipboardChannel(
            lambda peer, message: self.links.post(peer, message), self._received_clipboard_bundle,
            allowed=self._clipboard_receive_allowed,
            receive_enabled=lambda: self._clipboard_options().get("receive_enabled", True),
            enabled=lambda: self._clipboard_options().get("send_enabled", True),
            progress=clipboard_progress, clock=clock,
        )
        self._mouse_only_supported = mouse_only_supported
        self._is_local = is_local
        self._clock = clock
        self._wake_sender = wake_sender
        self._mac_lookup = mac_lookup

        self._config = None
        self._config_lock = threading.RLock()
        # One lock for the owner, the zone models and every decision they feed. Held for the
        # owner's call and the queueing of what it answers, never across a socket or the clipboard.
        self._lock = threading.RLock()
        self._owner: Optional[owner_module.Owner] = None
        self._own_id: Optional[bytes] = None
        self._peers: dict = {}          # peer id: the entry as the settings hold it
        self._entries: list = []        # every entry, in the order the UI shows them
        self._zone_list: list = []
        self._held_regions: list = []
        self._models: list = []         # [(peer id, model)], this PC's zones in use
        self._pressure_model = None
        self._local_screens = LocalScreens(clock=clock)
        self._display_peers = DisplayPeerRuntime(
            "wayland" if sys.platform.startswith("linux") and bool(os.environ.get("WAYLAND_DISPLAY"))
            else "x11" if sys.platform.startswith("linux") else "windows", self._display_peer_live)
        self._display_peer_models = []
        self._display_peer_signature = None
        self._display_peer_source = None
        self._display_peer_viewers = {}
        self._display_peer_recovery = None
        self._headless_runtime = None
        self._headless_pending = None
        self._headless_route = None
        self._headless_model = None
        self._headless_model_signature = None
        self.headless_begin = None
        self.headless_output_descriptor = None
        self.display_peer_capture_ready = lambda: True
        self._local_full_screen_active = False
        self._edge_cursor_error_logged = False
        self._ignore_gate = ignored.Gate()
        self.mouse_shortcuts = MouseShortcuts()
        # The name a key went down under, by virtual key, so its release matches even when Shift or
        # the style changes while it is held.
        self._keys_down: dict = {}
        self._input_method_tap_releases: set = set()
        self._pending_windows_key: Optional[int] = None
        self._intent_keys_up: set = set()
        self._intent_windows_up: set = set()
        self._accepts: dict = {}        # peer id: whether it lets this PC drive it
        self._keyboard_sync = keyboard_sync.Outbound(keyboard_language_backend or keyboard_language)
        self._sent_names: dict = {}     # (peer, physical key): the name its press went out under
        self._buttons_held = set()
        self._shake_detector = None
        self._shake_callback = None
        self._home_hold = None
        self._shake_home_pending = False
        self._escape_taps = None
        self._escape_callback = None
        self._pin_point = None
        self._landing_in_progress = False
        self._waiting_for_interior_motion = False
        self._monitors = None
        self._display_map = {}
        self._monitors_at = 0.0
        self._clipboard_stamp = None
        self._clipboard_written_stamp = None
        # The machine this PC's input last landed on, as an id text, for the shortcut's choice.
        self._last_on: Optional[str] = None
        self._jump_modifiers = set()
        self._jump_swallowed = set()
        self._media_forwarded = set()
        self._jump_pressed = set()
        self._recording_keys = {}
        self._recording_claimed_names = set()
        self.recording_generation = 0
        self.jump_recording = False
        self._reported_redirecting = False
        self._followed_at = 0.0
        self._overflowed = False
        self._armed_for = frozenset()
        self._clip_wait: dict = {}      # peer: actions held back while its clipboard is read
        self._clip_lock = threading.Lock()
        self._clip_jobs = collections.deque()
        self._clip_busy = False
        self._statuses: dict = {}
        self._waking = set()
        self._wake_lock = threading.Lock()
        self._outbound: "queue.Queue[tuple]" = queue.Queue(maxsize=SEND_QUEUE_SIZE)
        self._stop_event = threading.Event()
        self._tick_event = threading.Event()
        self._threads = []

        # Pause crossing, which a restart forgets, and the name of a full-screen app in front, set
        # by the app: both hold the edges and leave the shortcut working, as on the Mac.
        self.crossing_paused = False
        self._full_screen_app = None
        self._foreground_app = None
        self._foreground_app_pushed = False
        # While a crossing is being drawn, tracing the edge must not cross it. Not crossing_paused,
        # which is the user's own and stays as they set it.
        self.drawing_hold = False
        # (title, message) for a notification, called off the GUI thread, and the hardware address
        # of a peer that did not say its own, read from the ARP table while its entry is fresh.
        self.on_alert = None
        # What discovery hears, dicts with `name` and `address`, for following a peer whose address
        # changed (section 6); the pairing window supplies it.
        self.machines: Callable[[], list] = lambda: []
        self.hw_learned: Optional[Callable[[bytes, str], None]] = None
        # Whether this machine's input can be taken now. Always, except where only the desktop can
        # capture it (Wayland), which it does at an edge barrier: there the shortcut and the tray
        # cannot send input away, only an edge push can.
        self.input_held: Callable[[], bool] = lambda: True
        self.push_out: Optional[Callable[[bytes, Callable[[], None], Callable[[], None]], bool]] = None
        self.hold_input: Optional[Callable[[bool, bool], bool]] = None
        self.session_away: Callable[[], bool] = lambda: False
        # The responder's: whether a peer's input is on this PC, and sending it home.
        self.driven: Callable[[], bool] = lambda: False
        self.exclusive_driven: Optional[Callable[[], bool]] = None
        self.send_peer_home: Callable[[], bool] = lambda: False
        self.receiving_split: Callable[[], bool] = lambda: False
        self.split_send_available = True
        # The messages to send a peer once its link is up, and what to do with each kind that
        # arrives: set by the app, called on a link's thread.
        self.announce: Callable[[bytes], list] = lambda peer: []
        self.arrangement_callback: Optional[Callable] = None
        self.settings_callback: Optional[Callable] = None
        self.file_callback: Optional[Callable[[bytes, dict], None]] = None
        self.desktop_action_callback: Optional[Callable[[bytes, dict], None]] = None

        self.identify_callback: Optional[Callable] = None
        self.paired_callback: Optional[Callable] = None
        self.link_callback: Optional[Callable[[bytes, bool], None]] = None
        self.key_route_changed = None
        self._blocked_push = crossing_gate.BlockedPush()
        self._inactive_edges = []
        # Where this machine's letters take their case from (WIRE.md section 7), for a capture that
        # composes them itself and an app that says `caps_case`: `caps_case(True)` when keyboard
        # input lands on a peer with that capability, `caps_case(False)` otherwise, and
        # `caps_lock_sent()` for each Caps Lock press sent to such a peer.
        self.caps_case: Optional[Callable[[bool], None]] = None
        self.caps_lock_sent: Optional[Callable[[], None]] = None
        self._caps_case = False
        self.rearm_hooks: Optional[Callable[[bool, str], None]] = None
        self.capture_away_notify: Optional[Callable[[bool], None]] = None
        self.reverse_responder = None
        self._reverse_peers = set()

        self.links = links(self) if links is not None else _default_links(self)

    # -- state the GUI reads ------------------------------------------------

    @property
    def clipboard_channel(self):
        return self._clipboard_channel

    @property
    def redirecting(self) -> bool:
        owner = self._owner
        return owner is not None and owner.away

    @property
    def owner(self) -> Optional[bytes]:
        """The peer this PC's input is on, or None at home."""
        owner = self._owner
        return owner.on if owner is not None else None

    @property
    def input_mode(self):
        return self._owner.input_mode if self._owner is not None else "both"

    @property
    def pointer_redirecting(self):
        return self.redirecting and self.input_mode in ("both", "mouse")

    @property
    def keyboard_redirecting(self):
        return self.redirecting and self.input_mode in ("both", "keyboard")

    @property
    def route_chain(self) -> tuple:
        """The current route and any onward machine named by a refusal."""
        with self._lock:
            owner = self._owner
            return owner.chain if owner is not None else ()

    def expects_clipboard(self, link, began) -> bool:
        """For a link's `large` hook: whether a frame its peer began sending at `began` could be the
        clipboard of a let-go."""
        owner, peer = self._owner, protocol.read_id(link.peer_id)
        return owner is not None and peer is not None and owner.expects_clipboard(peer, began)

    @property
    def connected(self) -> bool:
        peer = self.shortcut_target()
        return peer is not None and self.links.up(peer)

    @property
    def status(self) -> str:
        """The link status of the machine the shortcut would take input to; before any entry has an
        id (the one migrated from 1.4.x), of the first this PC dials, by its token."""
        peer = self.shortcut_target()
        entry = self._peers.get(peer) if peer is not None else next(
            (item for item in self._entries if item.get("in_use", True) is True and item.get("send")
             and item.get("host") and item.get("port")), None)
        return (self._statuses.get(self.links.key_of(entry)) if entry is not None else None) or NOT_CONNECTED_STATUS

    def shortcut_target(self) -> Optional[bytes]:
        """Where the shortcut, the Send button and the tray's toggle send this PC's input (WIRE.md
        section 5, core.ways.shortcut_peer); None when this PC sends to no machine."""
        def ready(ident) -> bool:
            peer = protocol.read_id(ident)
            return peer is not None and self.links.up(peer) and self._accepts.get(peer) is True

        return protocol.read_id(ways.shortcut_peer(self._entries, self._last_on, ready))

    def _cycle_order(self, mode=None) -> list:
        config = self._setting("layout", {}) or {}
        own = protocol.id_text(self._own_id)
        layout = ways.derive_layout({"machine_id": own, "peers": self._entries,
                                     "zones": self._zone_list, "layout": config}, gap=0)
        positions = {ident: (tile["x"], tile["y"], tile["w"], tile["h"])
                     for ident, tile in layout.items()}
        return ways.shortcut_order(self._entries, own, positions,
                                   mode or self._setting("shortcut_goes_to", "last"))

    def _cycle_target(self, mode=None):
        mode = mode or self._setting("shortcut_goes_to", "last")
        target, skipped = ways.next_target({"shortcut_goes_to": mode},
                                           self._cycle_order(mode), protocol.peer_id_text(self.owner) if self.owner else None,
                                           self._cycle_ready, held=self._held_back)
        self._announce_shortcut_skips(skipped)
        return protocol.read_id(target) if target is not None else None

    def _held_back(self, ident):
        peer = protocol.read_id(ident)
        owner = self._owner
        if peer is None or owner is None:
            return False
        with self._lock:
            return owner.held_back(peer, edge=False)

    def _cycle_ready(self, ident):
        peer = protocol.read_id(ident)
        return peer is not None and self.links.up(peer) and self._accepts.get(peer) is True

    def _announce_shortcut_skips(self, skipped):
        for ident in skipped:
            name = peerlist.label_for(self._entries, peer_id=ident)
            self._alert(tr("Skipped {name}: not connected.").format(name=name or tr('Other computer')))

    def toggle_shortcut(self) -> None:
        if self._setting("shortcut_goes_to", "last") == "last":
            self.toggle()
            return
        target = self._cycle_target()
        self.set_redirecting(target is not None, peer=target)

    def models_toward(self, peer: bytes) -> list:
        """The active zone models that lead to `peer`, or none while edges are held."""
        with self._lock:
            if self.edges_held:
                return []
            return [model for target, model in self._models if target == peer]

    def hold_shortcut(self, down: bool) -> None:
        if not down:
            self.set_redirecting(False)
            return
        target, skipped = ways.hold_target(
            {"shortcut_goes_to": self._setting("shortcut_goes_to", "last")},
            self._cycle_order(), self._last_on,
            self._cycle_ready, held=self._held_back)
        self._announce_shortcut_skips(skipped)
        target = protocol.read_id(target) if target else None
        self.set_redirecting(target is not None, peer=target)

    @property
    def waking(self) -> bool:
        return bool(self._waking)

    def is_waking(self, peer: bytes) -> bool:
        return peer in self._waking

    @property
    def round_trip_ms(self) -> Optional[int]:
        """The upper median of the last few trips from an input event's send to the ACK naming it,
        less the time the peer held that ACK, on the link the input is on; None while input is
        here or nothing fresh has been acknowledged."""
        peer = self.owner
        return self.links.round_trip_ms(peer) if peer is not None else None

    @property
    def full_screen_app(self):
        """The full-screen app holding the edges, or None: also None while this PC's own setting
        has the hold off, read here so every reader of the hold agrees and a change applies at once."""
        if self._setting("hold_full_screen", False):
            return self._full_screen_app
        return None

    @full_screen_app.setter
    def full_screen_app(self, name) -> None:
        self._full_screen_app = name

    @property
    def foreground_app(self):
        return getattr(self, "_foreground_app", None)

    @foreground_app.setter
    def foreground_app(self, value) -> None:
        self._foreground_app = value
        self._foreground_app_pushed = True

    @property
    def app_hold_reason(self) -> Optional[str]:
        return crossing_gate.app_hold_reason(
            hold_full_screen=bool(self._setting("hold_full_screen", False)),
            full_screen_app=getattr(self, "_full_screen_app", None),
            foreground_app=getattr(self, "_foreground_app", None),
            excluded_apps=self._setting("crossing_excluded_apps", ()) or (),
        )

    @property
    def excluded_crossing_app(self) -> Optional[str]:
        return crossing_gate.app_hold_reason(
            hold_full_screen=False,
            full_screen_app=getattr(self, "_full_screen_app", None),
            foreground_app=getattr(self, "_foreground_app", None),
            excluded_apps=self._setting("crossing_excluded_apps", ()) or (),
        )

    @property
    def shared_pointer_mode(self) -> bool:
        owner = self._owner
        if owner is not None:
            return bool(getattr(owner, "shared_pointer_mode", False))
        return bool(self._setting("shared_pointer_mode", False))

    def _exclusively_driven(self) -> bool:
        exclusive = getattr(self, "exclusive_driven", None)
        if exclusive is not None:
            return bool(exclusive())
        if self.shared_pointer_mode:
            return False
        return bool(self.driven())

    @property
    def edges_held(self) -> bool:
        return self.crossing_held or self.app_hold_reason is not None or self.drawing_hold

    @property
    def shortcut_armed(self) -> bool:
        """Whether the double-tap may move input. The app asks before acting on the trigger, so
        turning the shortcut off here turns it off everywhere."""
        return "shortcut" in set(self._setting("crossing_methods", ("edge", "shortcut")) or ())

    # -- lifecycle ----------------------------------------------------------

    def start(self, config) -> None:
        self.update_config(config)
        if self._threads:
            return
        self._stop_event.clear()
        for name, target in (("Beamer-links-out", self._outbound_worker), ("Beamer-links-tick", self._tick_worker)):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)
        self.links.start()

    def stop(self) -> None:
        self._headless_emergency("sender_stopped")
        self._buttons_held.clear()
        self._jump_modifiers.clear()
        self.set_redirecting(False)
        # The let-go and the releases ahead of it are sent before anything stops.
        deadline = self._clock() + 1.0
        while self._threads and (not self._outbound.empty() or self._clip_wait or self._clip_busy) and self._clock() < deadline:
            time.sleep(0.01)
        self._stop_event.set()
        self._tick_event.set()
        with self._outbound.not_empty:
            self._outbound.not_empty.notify_all()
        self._clipboard_channel.forget()
        self.links.stop()
        for thread in self._threads:
            thread.join(timeout=2.0)
        self._threads = []

    def update_config(self, config) -> None:
        with self._config_lock:
            self._config = config
        mode = getattr(config, "input_mode", "mouse" if getattr(config, "mouse_only", False) else "both")
        self._ignore_gate.configure(getattr(config, "ignored_inputs", None) or (),
                                    mouse_only=self._mouse_only_supported and mode == "mouse")
        own = protocol.read_id(getattr(config, "machine_id", "")) if config is not None else None
        actions = []
        if self._headless_runtime is not None:
            if (not getattr(config, "headless_viewer_enabled", False)
                    or self.display_peer_input_reason()):
                self._headless_emergency("input_settings_changed")
        send_clip = bool(self._clipboard_options().get("send_enabled", True))
        shared_mode = bool(self._setting("shared_pointer_mode", False))
        clip_toggled = False
        with self._lock:
            if self.display_peer_input_reason():
                self.cancel_display_peer()
            if own is not None and own != self._own_id:
                self._own_id = own
                self._owner = owner_module.Owner(
                    own, self._clock, self._resistance(),
                    share_clipboard=send_clip,
                    shared_pointer_mode=shared_mode,
                )
                self._owner._crossing_local = self._crossing_paused
                self._owner.carries_home = self._file_drag_carries_home
            elif self._owner is not None:
                self._owner.resistance_px = self._resistance()
                self._owner.set_shared_pointer_mode(shared_mode)
                if self._owner.share_clipboard != send_clip:
                    clip_toggled = True
            if self._owner is not None:
                actions = self._owner.set_input_mode(mode if self._mouse_only_supported else "both")
                self._queue(actions)
        if clip_toggled:
            self.clipboard_settings_changed(send_enabled=send_clip)
        self._report(actions)
        if config is not None and hasattr(config, "escape_home"):
            self.set_escape_home(getattr(config, "escape_home") is True, on_escape=self._escape_callback)
        self._follow_caps_case(self.owner)
        if self.rearm_hooks is not None and self.redirecting:
            self._call(self.rearm_hooks, True, self.input_mode)
        self.refresh()

    def install_headless_viewer(self, runtime, *, route=None, offer=None, reciprocal_accepted=False) -> bool:
        """Install one explicitly accepted headless route; offers alone never arm crossing."""
        if not feature_flags.HEADLESS_ENABLED:
            return False
        if runtime is None or not callable(getattr(runtime, "begin", None)):
            return False
        if (route is None) != (offer is None):
            return False
        if route is not None and not self._setting("headless_viewer_enabled", False):
            return False
        with self._lock:
            if self._headless_runtime is not None:
                return False
            self._headless_runtime = runtime
            if route is not None:
                if (not isinstance(route, dict) or not isinstance(offer, dict)
                        or reciprocal_accepted is not True):
                    self._headless_runtime = None
                    return False
                self._headless_pending = {
                    "runtime": runtime, "route": copy.deepcopy(route),
                    "offer": copy.deepcopy(offer), "reciprocal_accepted": True,
                }
                self._headless_rebuild_model()
            self._tick_event.set()
        return True

    def _headless_rebuild_model(self):
        pending = self._headless_pending
        route = pending["route"] if pending is not None else self._headless_route
        if route is None:
            self._headless_model = None
            self._headless_model_signature = None
            return
        signature = (repr(route), repr(self._entries), self._resistance())
        if signature == self._headless_model_signature:
            return
        self._headless_model_signature = signature
        peer = protocol.read_id(route.get("zone", {}).get("peer"))
        try:
            models = receiver.zone_models([route["zone"]], self._entries, {peer}, self._resistance())
        except Exception:
            LOGGER.exception("Could not build the headless crossing route")
            self._headless_model = None
            return
        self._headless_model = models[0][1] if len(models) == 1 else None
        if self._headless_model is not None:
            self._headless_model.display_peer = True

    def _headless_input(self, message):
        runtime = self._headless_runtime
        if runtime is None or not runtime.local_input_suppressed:
            return False
        runtime.input(message)
        return True

    def _headless_return_crossing(self, dx, dy):
        runtime, route, model = self._headless_runtime, self._headless_route, self._headless_model
        if (runtime is None or route is None or model is None
                or not runtime.local_input_suppressed):
            return False
        desktop = self._desktop_module()
        monitors, displays = self._cached_monitors(), self._cached_display_map()
        pointer = desktop.cursor_position()
        if not model._at_edge(monitors, pointer, displays):
            model.feed(monitors, pointer, dx, dy, display_map=displays)
            return False
        if (self.edges_held or (self._home_hold is not None and self._home_hold.blocks(self._clock()))
                or (self._buttons_held and self._setting("block_while_dragging", True))):
            model.reset()
            return True
        result = model.feed(monitors, pointer, dx, dy, display_map=displays)
        self._pressure_model = model
        self._notify_pressure(model.edge, result.pressure, result.action == return_edge.CROSS, None)
        if result.action == return_edge.CROSS:
            runtime.close("return_edge")
        return result.action != return_edge.PASS or result.pressure > 0

    def _headless_emergency(self, reason, peer=None):
        runtime = self._headless_runtime
        pending = self._headless_pending
        route = pending.get("route") if pending is not None else self._headless_route
        peer_id = route.get("zone", {}).get("peer") if isinstance(route, dict) else None
        if runtime is None or (peer is not None and peer_id not in (None, peer)):
            return False
        self._headless_runtime = self._headless_pending = self._headless_route = None
        self._headless_model = None
        self._tick_event.set()
        try:
            runtime.emergency(reason)
        except Exception:
            LOGGER.exception("Headless viewer emergency release failed")
        return True

    def _read_held_regions(self) -> list:
        reader = getattr(self._book, "_read_only", None)
        settings = reader() if callable(reader) else {}
        if (not isinstance(settings, dict)
                or not isinstance(settings.get("crossing_desk"), dict)
                or not isinstance(settings.get("crossing_own"), dict)
                or not settings.get("machine_id")):
            return []
        try:
            doc = desk_zones.runtime_document(profiles.effective_zone_document(settings), settings)
            return desk_zones.held_regions(doc, settings["machine_id"])
        except Exception:
            return []

    def refresh(self) -> None:
        """Reads the peers and zones as the app holds them now, brings the links in step and
        rebuilds the zones: after any change to either, and when a link has learnt a peer's id."""
        try:
            raw_entries = self._book.peers()
            entries = self.crossing_peers(raw_entries)
            zones = list(self._zones() or [])
            holds = self._read_held_regions()
        except Exception:
            LOGGER.exception("The peers could not be read")
            return
        peers = {}
        for entry in entries:
            peer = protocol.read_id(entry.get("id"))
            if peer is not None:
                peers[peer] = entry
        with self._lock:
            self._entries, self._peers, self._zone_list, self._held_regions = entries, peers, zones, holds
            self._arm_locked()
        self.links.sync(raw_entries)
        if getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and self.reverse_responder is not None and self._owner is not None:
            # Only a phone that is a crossing target now (accepted and ready) is linked back in; a
            # live link the user stopped or that timed out stays down.
            targets = self.reverse_responder.reverse_targets()
            for peer in set(getattr(self, "_reverse_peers", ())) - self._accepts.keys():
                if protocol.id_text(peer) in targets:
                    self.on_link(peer, True, accepts=True)

    def crossing_peers(self, entries):
        if not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or self.reverse_responder is None:
            return entries
        return peerlist.crossing_peers(entries, ready=self.reverse_responder.reverse_targets())

    def _reverse_navigate(self, owner, data, down: bool, first_press: bool = True) -> bool:
        """Escape or Home while driving a phone that granted navigation goes to the phone as back
        or home, through the outbound worker and the delivery filter, and not to this desktop.
        A release goes with its press: one whose press stayed here stays here too."""
        held = getattr(self, "_reverse_nav_keys", None)
        if held is None:
            held = self._reverse_nav_keys = set()
        key = str((data or {}).get("key") or "").lower()
        peer = owner.on
        if not down and key not in held:
            return False
        if down and key in held and first_press:
            # A fresh press of a key whose release never came back through here (it went home):
            # the stale entry must not take this press's release from the local app.
            held.discard(key)
        elif down and key in held:
            # Autorepeat of a press that went to the phone: swallowed, never sent again.
            return True
        if down and (not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or not owner.away
                     or peer is None or peer not in getattr(self, "_reverse_peers", ())
                     or key not in reverse_desktop.NAVIGATE_KEYS or self.reverse_responder is None):
            return False
        link = self.reverse_responder.reverse_link(peer) if peer is not None and self.reverse_responder is not None else None
        if down and (link is None or not link.navigates()):
            return False
        if down:
            held.add(key)
        else:
            held.discard(key)
        if peer is not None and owner.away and peer in getattr(self, "_reverse_peers", ()):
            with self._lock:
                self._queue([owner_module.Send(peer, {"type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP,
                                                      "data": {"key": key}})])
        return True

    def reverse_action(self, peer: bytes, action: str) -> bool:
        """The Mobile page's Accept or Stop for a phone that offers control."""
        responder = self.reverse_responder
        if not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or responder is None or peer is None:
            return False
        return bool(responder.accept_reverse(peer) if action == "accept" else responder.stop_reverse(peer))

    def reverse_changed(self, link, ready: bool) -> None:
        peer = protocol.read_id(link.peer_id)
        if not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or peer is None:
            return
        current = self.reverse_responder.reverse_link(peer) if self.reverse_responder is not None else None
        if (ready and current is not link) or (not ready and current not in (None, link)):
            return
        if ready and link.target() is None:
            ready = False   # a late "ready" overtaken by a Stop on another thread: act on the truth
        self._reverse_peers.add(peer)
        if self._owner is not None:
            if not ready or peer not in self._accepts:
                self.on_link(peer, ready, accepts=ready)
            else:
                self.refresh()

    def reverse_message(self, link, message) -> None:
        peer = protocol.read_id(link.peer_id)
        if (peer is None or self._owner is None or self.reverse_responder is None
                or self.reverse_responder.reverse_link(peer) is not link):
            return
        kind = message.get("type")
        if kind == protocol.MSG_ACCEPT:
            read = protocol.read_accept(message)
            if read is not None:
                self._feed(lambda owner: owner.accept(peer, read))
        elif kind == protocol.MSG_REFUSE:
            read = protocol.read_refuse(message)
            if read is not None:
                self._feed(lambda owner: owner.refuse(peer, read))

    # -- the hooks' decisions -----------------------------------------------

    def _live(self) -> bool:
        """Whether input may still be taken from this PC. Deliberately cheap and lock-light: it is
        read on the hook thread for every keystroke and every mouse move, and a hook that cannot
        answer promptly is a hook Windows removes -- with the user's keyboard inside it."""
        owner = self._owner
        peer = owner.on if owner is not None else None
        # A Windows desktop switch ends the link; the owner swallows input until it is back. Between
        # the link closing and its own report, that report decides whether it resumes.
        return (peer is None or self.links.live(peer) or getattr(owner, "resuming", None) == peer
                or self._ending(peer))

    def _ending(self, peer) -> bool:
        ending = getattr(self.links, "ending", None)
        return bool(ending is not None and ending(peer))

    def _lost(self) -> None:
        peer = self.owner
        if peer is None:
            return
        LOGGER.error("the link to %s went quiet; input returns to this PC", self._name(peer))
        self.links.close(peer)
        self._forget_held(peer)
        self._feed(lambda o: o.link_down(peer))

    def recording_input(self, name, down, vk=None, us=None, *, preserve_existing=False):
        held = (name if isinstance(name, str) and name.startswith("numpad_")
                else vk if vk is not None else name)
        if name in self._recording_claimed_names:
            if not down:
                self._recording_claimed_names.discard(name)
            return True
        if not self.jump_recording and held not in self._recording_keys:
            return None
        if held not in self._recording_keys:
            if held in self._jump_swallowed:
                if not down:
                    self._jump_swallowed.discard(held)
                return True
            if held in self._keys_down and isinstance(name, str):
                return self.on_key(name, down, vk, us)
            if preserve_existing:
                return False
        if down:
            self._recording_keys[held] = name
        else:
            self._recording_keys.pop(held, None)
        return False

    def handle_jump_key(self, name: str, down: bool, vk: Optional[int] = None) -> bool:
        """Handles a recorded local chord before trigger detection or ordinary key routing. Keys are
        known by virtual key where there is one: the name carries Shift, so a Shift let go before the
        key would make its release a different name."""
        modifiers = {"alt", "alt_r", "cmd", "cmd_r", "ctrl", "ctrl_r", "shift", "shift_r"}
        if name in modifiers:
            if down:
                self._jump_modifiers.add(name)
            else:
                self._jump_modifiers.discard(name)
            return False
        held = vk if vk is not None else name
        if not down:
            self._jump_pressed.discard(held)
            if held in self._jump_swallowed:
                self._jump_swallowed.discard(held)
                return True
            return False
        # A key already down when its modifiers arrive repeats; it is not a press of the chord.
        repeat = held in self._jump_pressed
        self._jump_pressed.add(held)
        if held in self._jump_swallowed:
            return True
        if repeat or self.jump_recording:
            return False
        chord = ways.jump_chord(self._jump_modifiers, name)
        if chord and chord == getattr(self._config, "pause_chord", ""):
            self._jump_swallowed.add(held)
            self.toggle_pause()
            return True
        if chord == getattr(self._config, "home_chord", "ctrl+alt+shift+h"):
            self._jump_swallowed.add(held)
            if self.driven is not None and self.driven():
                if self.send_peer_home is not None:
                    self.send_peer_home()
            elif self._owner.away:
                self.set_redirecting(False)
            return True
        target = protocol.read_id(ways.jump_peer(self._entries, chord)) if chord else None
        if target is None:
            runtime = self.local_actions
            parts = getattr(getattr(runtime, "backend", None), "parts", None)
            if (chord is None or runtime is None or getattr(parts, "WAYLAND", False)
                    or not runtime.queue_hotkey(chord)):
                return False
            self._jump_swallowed.add(held)
            return True
        self._jump_swallowed.add(held)
        if self.owner == target:
            self.set_redirecting(False)
        else:
            self.go(target)
        return True

    def on_dead_key(self, vk: Optional[int] = None, down: bool = True) -> bool:
        """Swallow a dead key only while its live peer owns this PC's input."""
        if not down:
            if vk is not None:
                self._ignore_gate.keeps(ignored.key(vk), False)
            return True
        owner = self._owner
        if owner is None or not self.keyboard_redirecting:
            return False
        if not self._live():
            self._lost()
            return False
        if self._ignore_gate.keeps_tap(ignored.key(vk) if vk is not None else "key:dead"):
            return False
        return True

    def on_key(self, name: str, down: bool, vk: Optional[int] = None, us: Optional[str] = None) -> bool:
        """One key, from the hook thread: True when it is not for this PC. Held keys are known by
        their virtual key where there is one: the name is the character with Shift applied, so
        Shift let go before A made A's release arrive as "a" and miss."""
        if down and getattr(self, 'research', None) is not None:
            self.research.activity()
        if feature_flags.HEADLESS_ENABLED and self._headless_input({"type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP,
                                 "data": self._key_data(name, us)}):
            return True
        owner = self._owner
        if owner is None:
            return False
        held = vk if vk is not None else name
        if name in MEDIA_KEYS and owner.away:
            if down and not media_key_policy.permits_send(
                    getattr(self._config, "media_policy", media_key_policy.DEFAULT)):
                return False
            if not down and held not in self._media_forwarded:
                return False
        if name in ("hangul", "hanja"):
            # A tap goes whole on the press; only the release of a press that went is swallowed.
            held = vk if vk is not None else name
            if not down:
                self._keys_down.pop(held, None)
                if held in self._input_method_tap_releases:
                    self._input_method_tap_releases.discard(held)
                    return True
                return False
            if held in self._keys_down:
                return held in self._input_method_tap_releases
            self._keys_down[held] = self._key_data(name, us)
            if not owner.away or not owner.sends("keyboard"):
                return False
            if not self._live():
                self._lost()
                return False
            entry = ignored.key(vk) if vk is not None else f"key:{name}"
            if self._ignore_gate.keeps_tap(entry):
                return False
            if not self._input_tap(name):
                return False
            self._input_method_tap_releases.add(held)
            return True
        # Main and keypad Enter share a VK; Num Lock can change a keypad key's VK mid-hold.
        held = name if name.startswith("numpad_") else vk if vk is not None else name
        first_press = down and held not in self._keys_down
        if down:
            data = self._keys_down.get(held) or self._key_data(name, us)
            self._keys_down[held] = data
        else:
            data = self._keys_down.pop(held, None) or self._key_data(name, us)
        if self._shake_detector is not None:
            self._shake_detector.held(self._clock(), bool(self._keys_down or self._buttons_held))
        if vk in self._intent_windows_up or vk in self._intent_keys_up:
            if not down:
                self._intent_windows_up.discard(vk)
                self._intent_keys_up.discard(vk)
                self._ignore_gate.keeps(ignored.key(vk), False)
            return True
        if owner.away and not self._live():
            self._lost()
        if owner.away:
            if self._ignore_gate.keeps(ignored.key(vk) if vk is not None else f"key:{name}", down):
                return self._input({"type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP,
                                    "data": dict(data)}, retained=True)
            if (first_press and getattr(self, "_escape_taps", None) is not None
                    and getattr(owner, "sends", lambda _category: True)("keyboard")
                    and self._escape_home(held, vk == 0x1B or name == "esc")):
                return True
        elif not down:
            self._ignore_gate.keeps(ignored.key(vk) if vk is not None else f"key:{name}", False)
        if (not owner.sends("keyboard")
                and (owner.on in getattr(self, "_reverse_peers", ()) or getattr(self, "_reverse_nav_keys", None))
                and self._reverse_navigate(owner, data, down, first_press)):
            return True
        if not owner.sends("keyboard"):
            return self._input({"type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP,
                                "data": dict(data)})
        target = self._peers.get(owner.on) or {}
        to_mac = not sys.platform.startswith("linux") and target.get("platform") == "macos"
        to_linux = not sys.platform.startswith("linux") and target.get("platform") == "linux"
        if vk in (0x5B, 0x5C) and (to_mac or to_linux):
            if down:
                self._keys_down[held] = self._key_data(name, us)
                self._pending_windows_key = held
                return True
            if self._pending_windows_key == held:
                self._pending_windows_key = None
                if isinstance(name, LostKey):
                    return True
                self._input({"type": protocol.MSG_KEYDOWN, "data": dict(data)})
                return self._input({"type": protocol.MSG_KEYUP, "data": dict(data)})
        active_windows_key = self._pending_windows_key
        remote_keys = frozenset()
        if down and (to_mac or to_linux):
            with self._lock:
                remote_keys = owner.pressed_keys
        if active_windows_key is None and to_mac:
            active_windows_key = next((key for key in (0x5B, 0x5C) if key in self._keys_down
                                       and self._keys_down[key]["key"] in remote_keys), None)
        other_modifiers = {0x10, 0xA0, 0xA1, 0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5, 0x5B, 0x5C}
        other_modifiers.discard(active_windows_key)
        remote_modifiers = any(self._keys_down[key]["key"] in remote_keys
                               for key in other_modifiers.intersection(self._keys_down))
        if down and to_mac and active_windows_key is not None and vk is not None:
            intent = None if remote_modifiers else special_keys.windows_shortcut_intent(name)
            if intent is not None:
                windows_key = active_windows_key
                was_pending = self._pending_windows_key == windows_key
                if was_pending:
                    self._pending_windows_key = None
                else:
                    self._input({"type": protocol.MSG_KEYUP, "data": dict(self._keys_down[windows_key])})
                self._keys_down.pop(windows_key, None)
                self._intent_windows_up.add(windows_key)
                self._intent_keys_up.add(vk)
                if intent:
                    message = {"type": protocol.MSG_KEYDOWN, "data": {"key": intent}}
                    self._input(message)
                    return self._input(dict(message, type=protocol.MSG_KEYUP))
                return True
            pending_data = self._keys_down.get(self._pending_windows_key)
            self._pending_windows_key = None
            if pending_data is not None:
                self._input({"type": protocol.MSG_KEYDOWN, "data": dict(pending_data)})
        if down and to_linux and self._pending_windows_key is not None and vk is not None:
            intent = None if remote_modifiers else {"s": "spotlight", "h": "", "n": ""}.get(name.lower())
            if intent is not None:
                windows_key = self._pending_windows_key
                self._pending_windows_key = None
                self._keys_down.pop(windows_key, None)
                self._intent_windows_up.add(windows_key)
                self._intent_keys_up.add(vk)
                if intent:
                    message = {"type": protocol.MSG_KEYDOWN, "data": {"key": intent}}
                    self._input(message)
                    return self._input(dict(message, type=protocol.MSG_KEYUP))
                return True
            pending_data = self._keys_down.get(self._pending_windows_key)
            self._pending_windows_key = None
            if pending_data is not None:
                self._input({"type": protocol.MSG_KEYDOWN, "data": dict(pending_data)})
        sent = self._input({"type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP, "data": dict(data)})
        if (sent and first_press and data["key"] == "caps_lock"
                and getattr(self, "_caps_case", False) and getattr(self, "caps_lock_sent", None) is not None):
            self._call(self.caps_lock_sent)
        if name in MEDIA_KEYS:
            if down and sent:
                self._media_forwarded.add(held)
            elif not down:
                self._media_forwarded.discard(held)
        return sent

    @property
    def crossing_paused(self):
        state = getattr(self, "_owner", None)
        return state.crossing_paused if state is not None else getattr(self, "_crossing_paused", False)

    @crossing_paused.setter
    def crossing_paused(self, value):
        self._crossing_paused = bool(value)
        if getattr(self, "_owner", None) is not None:
            self._owner._crossing_local = bool(value)

    @property
    def crossing_held(self):
        return (self.crossing_paused or bool(getattr(getattr(self, "_owner", None), "crossing_hold_pending", False))
                or self.incoming_crossing_held())

    def toggle_pause(self) -> bool:
        cap = protocol.CROSSING_HOLD_CAPABILITY
        with self._lock:
            owner = self._owner
            if owner is None:
                self.crossing_paused = not self.crossing_paused
                actions = []
            else:
                link = self.links._link(owner.on)
                supported = link is not None and cap in link.caps and cap in link._own_caps
                actions = owner.toggle_crossing_hold(supported)
                self._queue(actions)
                self._arm_locked()
        if self.local_actions is not None:
            self.local_actions.cancel()
        if self.crossing_hold_changed is not None:
            self.crossing_hold_changed()
        self._report(actions)
        return self.crossing_paused

    def on_text(self, text: str, vk: Optional[int] = None, down: bool = True) -> bool:
        """Sends a composed key sequence as text when this PC's input is away."""
        if not down:
            if vk is not None:
                self._ignore_gate.keeps(ignored.key(vk), False)
            return True
        if feature_flags.HEADLESS_ENABLED and self._headless_input(protocol.text_msg(text)):
            return True
        owner = self._owner
        if owner is None:
            return False
        if owner.away:
            if not self._live():
                self._lost()
                return False
            elif (self._ignore_gate.keeps(ignored.key(vk), True) if vk is not None
                  else self._ignore_gate.keeps_tap("key:text")):
                return False
        actions = []
        with self._lock:
            owner = self._owner
            if owner is None:
                return False
            message = protocol.text_msg(text)
            message["_bracket_modifiers"] = True
            actions = owner.input(message)
            self._queue(actions)
        self._report(actions)
        return not any(action is owner_module.LOCAL for action in actions)

    @staticmethod
    def _key_data(name: str, us: Optional[str]) -> dict:
        """A key message's data, with the physical key's name. `us` is the key's place on a US
        keyboard, which the receiver types on when its layout cannot type the character: a PC on
        Russian sends C as "с"."""
        data = {"key": PHYSICAL.get(name, name)}
        if us is not None:
            data["us"] = us
        return data

    def _send_pending_windows_key(self) -> None:
        """The Windows key is held back until the next key says whether it begins a shortcut; a
        mouse button or the wheel is not one, so the key goes ahead of it as the modifier it is."""
        held = self._pending_windows_key
        if held is None:
            return
        self._pending_windows_key = None
        data = self._keys_down.get(held)
        if data is not None:
            self._input({"type": protocol.MSG_KEYDOWN, "data": dict(data)})

    def _mouse_shortcut(self, name, down):
        action = self.mouse_shortcuts.button(name, down, away=self.pointer_redirecting,
            back=self._setting("mouse_back_home", False),
            forward=self._setting("mouse_forward_cycle", False))
        if action == "home":
            self.set_redirecting(False)
        elif action == "next":
            target = self._cycle_target(mode="next")
            self.set_redirecting(target is not None, peer=target)
        return action is not None

    def on_button(self, name: str, down: bool) -> bool:
        if down and getattr(self, 'research', None) is not None:
            self.research.activity()
        """A mouse button, from the hook thread: True when it is not for this PC."""
        if down:
            self._buttons_held.add(name)
        else:
            self._buttons_held.discard(name)
            if name == "left":
                native_files = getattr(self, "file_drag", None)
                if native_files is not None and getattr(native_files, "handing_off", False):
                    released = getattr(native_files, "released", None)
                    if released is not None:
                        released.set()
                if self._drag_spent_edge:
                    self._drag_spent_edge = False
                    if not self.redirecting:
                        with self._lock:
                            self._arm_locked()
        if self._shake_detector is not None:
            self._shake_detector.held(self._clock(), bool(self._buttons_held or self._keys_down))
        if feature_flags.HEADLESS_ENABLED and self._headless_input({"type": protocol.MSG_MOUSEDOWN if down else protocol.MSG_MOUSEUP,
                                 "data": {"button": name}}):
            return True
        if self._mouse_shortcut(name, down):
            return True
        owner = self._owner
        if owner is None:
            return False
        if owner.away:
            if not self._live():
                self._lost()
            elif self._ignore_gate.keeps(ignored.button(name), down):
                return self._input({"type": protocol.MSG_MOUSEDOWN if down else protocol.MSG_MOUSEUP,
                                    "data": {"button": name}}, retained=True)
        elif not down:
            self._ignore_gate.keeps(ignored.button(name), False)
        if down and owner.away and owner.sends("mouse"):
            self._send_pending_windows_key()
        return self._input({"type": protocol.MSG_MOUSEDOWN if down else protocol.MSG_MOUSEUP, "data": {"button": name}})

    def on_wheel(self, dy: float, dx: float) -> bool:
        if (dy or dx) and getattr(self, 'research', None) is not None:
            self.research.activity()
        """The wheel in notches, as Windows counts them, positive up and right: True when it is
        not for this PC. The wire's dx is Core Graphics' axis 2, positive left, so it goes out
        turned round."""
        if self._headless_input(protocol.scroll_msg(dy, -dx, "line")):
            return True
        if not self.pointer_redirecting:
            return False
        if not self._live():
            self._lost()
            return False
        if self._shake_detector is not None:
            self._shake_detector.scroll(self._clock())
        self._send_pending_windows_key()
        return self._input(protocol.scroll_msg(dy, -dx, "line"))

    def scroll_phases_ready(self) -> bool:
        cap = protocol.SCROLL_PHASES_CAPABILITY
        owner = self._owner
        return bool(owner is not None and self.pointer_redirecting and self._live()
                    and cap in self._identity().get("caps", ()) and cap in self.links.caps(owner.on))

    def on_scroll(self, dy, dx, *, phase=0, momentum=0) -> bool:
        """A qualified native recogniser's pixels, positive up and right on this PC."""
        message = protocol.scroll_msg(dy, -dx, "pixel", phase=phase, momentum=momentum)
        checked = protocol.scroll_msg(dy, -dx, "pixel", 1, phase=phase, momentum=momentum)
        if not self.scroll_phases_ready() or protocol.read_input(checked) is None:
            return False
        if self._shake_detector is not None:
            self._shake_detector.scroll(self._clock())
        self._send_pending_windows_key()
        return self._input(message)

    def on_pointer_move(self) -> bool:
        """A move the hook saw, never the distance it covered, which comes from on_motion. While
        input is elsewhere the pointer is put back where it was, because a hook that returns True
        stops the message but the cursor has already been moved by the time it runs. True when the
        move is not for this PC."""
        if getattr(self, 'research', None) is not None:
            self.research.activity()
        if self._headless_runtime is not None and self._headless_runtime.local_input_suppressed:
            self._warp_to_pin()
            return True
        if getattr(self, "_landing_in_progress", False):
            # A return landing is placing the cursor on another display; swallow in-flight moves from the old pin.
            return True
        if not self.pointer_redirecting:
            return False
        if not self._live():
            self._lost()
            return False
        self._warp_to_pin()
        return True

    def on_motion(self, dx: int, dy: int) -> None:
        if (dx or dy) and getattr(self, 'research', None) is not None:
            self.research.activity()
        """One raw mouse movement, in the mouse's own counts. Consumes nothing: raw input cannot
        block an event, so the hook above is what keeps the movement off this PC."""
        if self._headless_return_crossing(int(dx), int(dy)):
            return
        if self._headless_input({"type": protocol.MSG_MOUSEMOVE,
                                 "data": {"dx": int(dx), "dy": int(dy)}}):
            return
        if self.redirecting and not self.pointer_redirecting:
            return
        if self.pointer_redirecting:
            if not self._live():
                self._lost()
                return
            now = self._clock()
            detector = self._shake_detector
            if detector is not None and detector.motion(now, dx, dy):
                peer = self.owner
                self._shake_home_pending = True
                self._home_hold = HomeHold()
                self._home_hold.motion(now)
                detector.disarm()
                self.set_redirecting(False)
                if self._shake_callback is not None and peer is not None:
                    self._call(self._shake_callback, peer)
                return
            self._input({"type": protocol.MSG_MOUSEMOVE, "data": {"dx": int(dx), "dy": int(dy)}})
            return
        now = self._clock()
        if self._press_display_peer(int(dx), int(dy)):
            return
        if self._home_hold is not None:
            if self._home_hold.blocks(now):
                self._home_hold.motion(now)
                return
            self._home_hold = None
        runtime = self.local_actions
        if runtime is not None:
            sampled, self._local_pointer_before = self._local_pointer_before, None
            pointer = sampled[1] if sampled is not None and now-sampled[0] < .04 else None
            consumed, suppress = runtime.motion(dx, dy, pointer=pointer)
            if consumed or suppress:
                for _peer, model in self._models:
                    model.reset()
                return
        self._press_edge(int(dx), int(dy))

    def on_own_screen_motion(self, dx: int, dy: int, pointer_before=None) -> bool:
        if (dx or dy) and getattr(self, 'research', None) is not None:
            self.research.activity()
        if self.redirecting:
            return False
        if pointer_before is not None:
            point = (pointer_before[0] + dx, pointer_before[1] + dy)
            self._refresh_display_peers()
            from capture_win import reserved_seam_position
            models = self.zone_models()
            native_files = getattr(self, "file_drag", None)
            if (self._buttons_held and self._setting("block_while_dragging", True) and self._still_dragging()
                    and not (native_files is not None and native_files.capture())):
                models = [model for _route, model in self._display_peer_models]
            held = reserved_seam_position(pointer_before, point, self._cached_display_map(),
                models)
            if held is not None:
                self._desktop_module().set_cursor_position(*held)
                return True
            if getattr(self, "_waiting_for_interior_motion", False) and (dx or dy):
                if self._pointer_in_interior(self._cached_monitors(), point):
                    self._waiting_for_interior_motion = False
        if self.local_actions is not None:
            self._local_pointer_before = (self._clock(), pointer_before) if pointer_before is not None else None
            last = self.local_actions.last_decision
            if last.suppress_all:
                return False
        return self._press_local_screens(int(dx), int(dy), pointer_before)

    def set_local_full_screen(self, active: bool) -> None:
        self._local_full_screen_active = bool(active)

    def reset_local_screens(self) -> None:
        self._local_screens.reset()

    def _press_local_screens(self, dx: int, dy: int, pointer_before) -> bool:
        config = self._config
        if config is None:
            return False
        hold = bool(getattr(config, "own_screens_hold_full_screen", False) and self._local_full_screen_active)
        paused = self.crossing_held
        buttons = getattr(self, "_buttons_held", None)
        still_dragging = getattr(self, "_still_dragging", None)
        dragging = bool(buttons and (still_dragging() if callable(still_dragging) else True))
        bypass_while_dragging = bool(getattr(config, "own_screens_drag_bypass", True))
        if pointer_before is None:
            try:
                pointer_before = self._desktop_module().cursor_position()
            except Exception:
                LOGGER.debug("Could not read the pointer before local-screen motion", exc_info=True)
                return False
        display_map = self._cached_display_map() if (
            self._setting("crossing_resistance", {}).get("same") is False
            or self._setting(screen_options.LANDING, {})) else {}

        own_enabled = crossing_resistance.own_screens_enabled(config)

        def seam_distance(source, target, source_index, target_index):
            return crossing_resistance.own_screen_distance(
                self._setting("crossing_resistance", {}),
                crossing_resistance.monitor_id(display_map, source, source_index),
                crossing_resistance.monitor_id(display_map, target, target_index),
                self._resistance(),
                enabled=own_enabled,
            )

        try:
            outcome = self._local_screens.feed(
                self._cached_monitors(), pointer_before, dx, dy,
                enabled=own_enabled, seam_distance=seam_distance,
                centre_landing=lambda target, index: screen_options.landing_mode(
                    self._setting(screen_options.LANDING, {}),
                    str(crossing_resistance.monitor_id(display_map, target, index)),
                    self._setting("cursor_centering", "off")) == "always",
                hold=hold, paused=paused,
                dragging=dragging, bypass_while_dragging=bypass_while_dragging,
            )
        except Exception:
            LOGGER.exception("Local-screen crossing failed; leaving the pointer movement alone")
            self._local_screens.reset()
            return False
        callback = self._own_screens_pressure_callback
        if callback is not None:
            anchor = getattr(outcome, "seam_position", None) or outcome.position
            try:
                callback(outcome.edge or "", outcome.pressure, outcome.action == return_edge.CROSS,
                         outcome.display, anchor)
            except Exception:
                LOGGER.exception("Local-screen pressure callback failed")
        if outcome.action == return_edge.PASS:
            return False
        if outcome.position is not None:
            try:
                self._desktop_module().set_cursor_position(*outcome.position)
            except Exception:
                LOGGER.exception("Could not place the pointer at the local-screen seam")
                return False
        return True

    def set_shake(self, enabled: bool, stroke: float, on_shake=None) -> None:
        """Configure the local raw-motion return gesture; disabled until the app opts in."""
        if enabled and self._shake_detector is not None:
            self._shake_detector.set_stroke(stroke)
            self._shake_callback = on_shake
            return
        self._shake_detector = ShakeDetector(stroke) if enabled else None
        self._shake_callback = on_shake
        self._home_hold = None
        self._shake_home_pending = False
        if self._shake_detector is not None and self.redirecting:
            now = self._clock()
            self._shake_detector.arm(now)
            self._shake_detector.held(now, bool(self._buttons_held or self._keys_down))

    def set_escape_home(self, enabled: bool, on_escape=None) -> None:
        """Configure the opt-in triple-Escape return; off until the user opts in."""
        self._escape_taps = EscapeHome(enabled=True) if enabled else None
        self._escape_callback = on_escape

    def _escape_home(self, held, escape: bool) -> bool:
        """A fresh press while away: True when it was the third Escape in a row, which brings input
        home here and is not sent. The first two have already gone to the machine being driven."""
        taps = getattr(self, "_escape_taps", None)
        if taps is None:
            return False
        if not escape:
            taps.other_key()
            return False
        if not taps.press(self._clock()):
            return False
        peer = self.owner
        # Its release arrives at home, where nothing waits for it.
        self._keys_down.pop(held, None)
        self.set_redirecting(False)
        if self._escape_callback is not None and peer is not None:
            self._call(self._escape_callback, peer)
        return True

    def _consume_shake_home(self) -> bool:
        """One-shot reason flag used by Wayland's capture release after a shake."""
        pending, self._shake_home_pending = self._shake_home_pending, False
        return pending

    def _input(self, message: dict, *, retained=False) -> bool:
        """Gives the owner one input event and carries out what it answers; True when this PC
        must not act on the event."""
        native_files = getattr(self, "file_drag", None)
        if native_files is not None and not retained:
            native_files.service.source_input(message)
        with self._lock:
            actions = self._owner.input(message, retained=retained)
            self._queue(actions)
        self._report(actions)
        return not any(action is owner_module.LOCAL for action in actions)

    def _input_tap(self, name: str) -> bool:
        """Queue both halves under the owner lock, so a switch cannot release a half-tap as held."""
        actions = []
        with self._lock:
            owner = self._owner
            if owner is None:
                return False
            for message in keytable.tap_messages(name, True):
                actions.extend(owner.input(message))
            self._queue(actions)
        self._report(actions)
        return not any(action is owner_module.LOCAL for action in actions)

    def _link_failure_kind(self, peer) -> str:
        allowed = ("connected", "removed", "off", "unreachable", "refused", "timeout", "stopped", "stalled",
                   "closed", "forgotten", "older", "newer", "not_beamer", "different", "unauthenticated",
                   "wrong_id", "unreadable", "blocked", "failed")
        links = getattr(self, "links", None)
        if links is None:
            return "unknown"
        key_of = getattr(links, "key_of", None)
        kind_of = getattr(links, "kind", None)
        if not callable(key_of) or not callable(kind_of):
            return "unknown"
        entry = (getattr(self, "_peers", None) or {}).get(peer) or {}
        if not entry:
            return "none"
        kind = kind_of(key_of(entry))
        if not kind:
            return "none"
        return kind if kind in allowed else "unknown"

    def _explain_edge(self, reason, dx, dy):
        models = self._models if reason else self._inactive_edges
        if not models:
            return
        try:
            pointer = self._desktop_module().cursor_position()
            for peer, model in models:
                if model._at_edge(self._cached_monitors(), pointer, self._cached_display_map()):
                    if not reason:
                        if self._owner.held_back(peer):
                            return
                        entry = self._peers.get(peer) or {}
                        if self._owner.input_mode != "both":
                            reason = "split"
                        elif entry.get("send") is not True:
                            reason = "disabled"
                        else:
                            reason = "receive" if self._accepts.get(peer) is False else "offline"
                    if self._blocked_push.allow(peer, reason, model._outward(dx, dy)):
                        edge = model.edge if getattr(model, "edge", None) in return_edge.EDGES else "none"
                        safe_reason = reason if reason in crossing_gate.BLOCKED else "unknown"
                        LOGGER.info("crossing start method=edge edge=%s", edge)
                        if safe_reason == "offline":
                            kind = self._link_failure_kind(peer) if hasattr(self, "_link_failure_kind") else "unknown"
                            LOGGER.info("crossing result=refused reason=offline link=%s", kind)
                        else:
                            LOGGER.info("crossing result=refused reason=%s", safe_reason)
                        if self.on_alert is not None:
                            self._alert(crossing_gate.explanation(reason, self._name(peer), self._setting("crossing_modifier", "")))
                    return
        except Exception:
            LOGGER.debug("Could not identify the paused edge", exc_info=True)

    def _press_edge(self, dx, dy) -> None:
        """One raw movement while input is still this PC's. Feeds the zone models, the same ones
        the responder uses for a driven pointer, so the border behaves identically whichever side
        of it the pointer starts on.

        Nothing is held here, unlike the responder's side of the same models: Windows has already
        stopped the cursor at the edge of the desktop, so the hold is the screen's own. Only the
        pressure is ours to measure, and only a breakthrough acts.

        It runs while a peer is driving this PC too. Every move a peer makes here carries
        INJECTED_MARK and never arrives, so what does is this PC's own mouse, and its push out
        means the pointer is going on with this mouse behind it."""
        if self._modifier_crossing_held():
            self._explain_edge("modifier", dx, dy)
            for _peer, model in self._models:
                model.reset()
            return
        # Wayland barriers also capture injected motion; the receiver owns crossing during a visit
        # unless shared_pointer_mode allows collaborative crossing while driven.
        if ((self.push_out is not None and getattr(self, "_exclusively_driven", self.driven)()) or self.receiving_split()
                or (self._home_hold is not None and self._home_hold.blocks(self._clock()))
                or self._owner is None):
            return
        if not self._models:
            self._explain_edge(None, dx, dy)
            return
        if self.edges_held:
            reason = ("paused" if self.crossing_held else "drawing" if self.drawing_hold else
                      "full_screen" if self._setting("hold_full_screen", False) and self._full_screen_app else "excluded")
            self._explain_edge(reason, dx, dy)
            return
        native_files = getattr(self, "file_drag", None)
        carrying = native_files is not None and native_files.capture()
        protected_drag = (self._buttons_held and self._setting("block_while_dragging", True)
                          and self._still_dragging())
        if protected_drag and not carrying:
            self._explain_edge("drag", dx, dy)
            # A drag that reaches the edge is dragging, not leaving: the push so far is dropped,
            # as the Mac drops it, so letting go at the edge does not finish a crossing.
            for _peer, model in self._models:
                model.reset()
            return
        try:
            desktop = self._desktop_module()
            monitors = self._cached_monitors()
            try:
                pointer = desktop.cursor_position()
            except Exception:
                if not self._edge_cursor_error_logged:
                    LOGGER.warning("Could not read the cursor position; skipping this edge event", exc_info=True)
                    self._edge_cursor_error_logged = True
                return
            self._edge_cursor_error_logged = False
            if getattr(self, "_waiting_for_interior_motion", False):
                if (dx or dy) and self._pointer_in_interior(monitors, pointer):
                    self._waiting_for_interior_motion = False
                else:
                    return
            display_map = self._cached_display_map()
            if any(rect.x <= pointer[0] <= rect.right and rect.y <= pointer[1] <= rect.bottom
                   for key, rect in display_map.items() if key in self._represented_displays()):
                return
            outcome = model = target = None
            represented = self._represented_displays()
            for peer, candidate in list(self._models):
                if getattr(candidate, "display", None) in represented:
                    continue
                result = candidate.feed(monitors, pointer, float(dx), float(dy), display_map=display_map)
                if result.action != return_edge.PASS:
                    outcome, model, target = result, candidate, peer
                    break
            if outcome is None:
                self._explain_edge(None, dx, dy)
                return
        except Exception:
            LOGGER.exception("The way out failed; crossing out is off until the next change")
            self._models = []
            return
        part = None
        if isinstance(model, return_edge.PartEdge):
            part = return_edge.part_of(return_edge.display_fraction(monitors, model.edge, pointer))
        elif isinstance(model, return_edge.CornerPush):
            # The corner's name, so the effects play their corner forms; the glow lights the edge.
            part = model.corner
        self._pressure_model = model
        self._notify_pressure(model.edge, outcome.pressure, outcome.action == return_edge.CROSS, part)
        if outcome.action == return_edge.CROSS:
            offset = receiver.corner_offset(model.corner, model.edge) if isinstance(model, return_edge.CornerPush) else outcome.offset
            # The model names the edge on the far side, not the one just left: it is the same
            # border, read from the other end. The display it leads to lands the pointer there, as
            # the Mac's own crossing does.
            if carrying and (native_files.cross(target, outcome.edge, offset, outcome.display, outcome.side)
                             or protected_drag):
                self._drag_spent_edge = True
            elif not self._go(target, outcome.edge, offset, outcome.display, outcome.side):
                with self._lock:
                    self._arm_locked()

    def _file_drag_carries_home(self, peer) -> bool:
        native_files = getattr(self, "file_drag", None)
        if native_files is None:
            return False
        service = getattr(native_files, "service", None)
        capable = getattr(service, "capable", None)
        return bool(callable(capable) and capable(peer))

    def zone_models(self) -> list:
        """The models of this PC's ways out, where a desktop that captures input at barriers puts
        them; none while the edges are held."""
        with self._lock:
            if (self._owner is None
                    or (self.push_out is not None and getattr(self, "_exclusively_driven", self.driven)())
                    or self._modifier_crossing_held()):
                return []
            self._refresh_display_peers()
            return [model for _route, model in self._display_peer_models] + [
                model for _peer, model in self._models
                if not self.edges_held and getattr(model, "display", None) not in self._represented_displays()]

    def _display_peer_live(self, peer):
        ident = protocol.read_id(peer)
        return (not self.display_peer_input_reason() and ident is not None
                and self.links.live(ident) and self._accepts.get(ident) is True
                and {"displays", "display_peer_v1"} <= set(self.links.caps(ident))
                and {"displays", "display_peer_v1"} <= set(self._identity().get("caps", ())))

    def display_peer_input_reason(self):
        config = self._config
        if (config is None or not hasattr(config, "input_mode")
                or not isinstance(getattr(config, "ignored_inputs", None), list)):
            return "input_settings_unavailable"
        if config.input_mode != "both":
            return "input_mode_split"
        if config.ignored_inputs:
            return "inputs_kept_local"
        return ""

    def _display_peer_settings(self):
        if not feature_flags.VM_DISPLAY_ENABLED:
            return {"display_peers": {}}
        config = self._config
        return {"machine_id": getattr(config, "machine_id", ""), "peers": self._entries,
                "layout": getattr(config, "layout", {}),
                "display_peers": getattr(config, "display_peers", {})}

    def _represented_displays(self):
        return {route["host_display"] for route, _model in self._display_peer_models}

    def _refresh_display_peers(self):
        settings = self._display_peer_settings()
        input_reason = self.display_peer_input_reason()
        if input_reason:
            self._display_peers.deactivate()
        result = self._display_peers.refresh(settings, paused=self.crossing_held and not self.redirecting)
        assignments = settings["display_peers"].get("assignments", {})
        if input_reason and isinstance(assignments, dict):
            result["inactive"].update({display: input_reason for display in assignments})
        signature = (repr(result["routes"]), self._resistance())
        if signature != self._display_peer_signature:
            self._display_peer_signature = signature
            self._display_peer_models = []
            for route in result["routes"]:
                models = receiver.zone_models([route["zone"]], self._entries,
                    {protocol.read_id(route["zone"]["peer"])}, self._resistance())
                for _peer, model in models:
                    model.display_peer = True
                self._display_peer_models.extend((route, model) for _peer, model in models)
            self._local_screens.reset()
        self._headless_rebuild_model()
        if self._display_peer_source is not None and not any(
                route == self._display_peer_source[0] for route, _model in self._display_peer_models):
            self.cancel_display_peer()
        return result

    def display_peer_state(self):
        with self._lock:
            return self._refresh_display_peers()

    def confirm_display_peer(self, display):
        if not feature_flags.VM_DISPLAY_ENABLED:
            return False
        if self.display_peer_input_reason():
            return False
        try:
            if not self.display_peer_capture_ready():
                return False
            probe = getattr(self._desktop_module(), "display_viewer", None)
            viewer = probe(display) if probe is not None else None
        except Exception:
            LOGGER.warning("VM viewer confirmation is unavailable", exc_info=True)
            return False
        if viewer is None:
            return False
        with self._lock:
            accepted = self._display_peers.activate(self._display_peer_settings(), display)
            if accepted:
                self._display_peer_viewers[display] = viewer
            self._refresh_display_peers()
            return accepted

    def check_display_peer_viewers(self):
        if self._display_peer_recovery is not None:
            try:
                self._desktop_module().set_cursor_position(*self._display_peer_recovery)
                self._display_peer_recovery = None
            except Exception:
                pass
        probe = getattr(self._desktop_module(), "display_viewer", None)
        for display, viewer in list(self._display_peer_viewers.items()):
            try:
                visible = self.display_peer_capture_ready() and probe is not None and probe(display) == viewer
            except Exception:
                visible = False
            if not visible:
                self.cancel_display_peer(display)

    def cancel_display_peer(self, display=None):
        self._display_peers.deactivate(display)
        if display is None:
            self._display_peer_viewers.clear()
        else:
            self._display_peer_viewers.pop(display, None)
        if self._display_peer_source is not None:
            self.set_redirecting(False)
            self._recover_display_peer()
        self._display_peer_signature = None
        self._local_screens.reset()

    def _recover_display_peer(self):
        saved, self._display_peer_source = self._display_peer_source, None
        self._display_peers.cancel()
        if saved is not None:
            try:
                self._desktop_module().set_cursor_position(*saved[1])
                self._sync_pointer_position(saved[1])
            except Exception:
                # Secure desktops reject cursor warps; restore the source when they release it.
                self._display_peer_recovery = saved[1]
        for _route, model in self._display_peer_models:
            model.reset()
            model.start_grace()
        self._local_screens.reset()

    def display_peer_clip_position(self, x, y):
        if self.redirecting or self._modifier_crossing_held():
            return None
        with self._lock:
            self._refresh_display_peers()
            models = [model for _route, model in self._display_peer_models]
        from capture_win import internal_seam_position
        return internal_seam_position((x, y), self._cached_monitors(), self._cached_display_map(), models)

    def _press_display_peer(self, dx, dy):
        if self._modifier_crossing_held():
            for _route, model in self._display_peer_models:
                model.reset()
            if self._headless_model is not None:
                self._headless_model.reset()
            return False
        with self._lock:
            self._refresh_display_peers()
            if (not self._display_peer_models and self._headless_model is None
                    or self._owner is None or self.receiving_split()):
                return False
            desktop = self._desktop_module()
            pointer = desktop.cursor_position()
            held = self.display_peer_clip_position(*pointer)
            if held is not None:
                pointer = held
                desktop.set_cursor_position(*held)
            monitors, displays = self._cached_monitors(), self._cached_display_map()
            pending = self._headless_pending
            model = self._headless_model
            if pending is not None and model is not None and model._at_edge(monitors, pointer, displays):
                if (self.edges_held or (self._home_hold is not None and self._home_hold.blocks(self._clock()))
                        or (self._buttons_held and self._setting("block_while_dragging", True))):
                    model.reset()
                    return True
                result = model.feed(monitors, pointer, dx, dy, display_map=displays)
                self._pressure_model = model
                self._notify_pressure(model.edge, result.pressure, result.action == return_edge.CROSS, None)
                if result.action == return_edge.CROSS:
                    route = pending["route"]
                    peer = protocol.read_id(route.get("zone", {}).get("peer"))
                    caps = {"headless_display_v1", "display_peer_v1", "displays"}
                    accepted = (self._setting("headless_viewer_enabled", False)
                                and peer is not None and self._display_peer_live(protocol.id_text(peer))
                                and caps <= set(self.links.caps(peer))
                                and caps <= set(self._identity().get("caps", ()))
                                and callable(self.headless_begin))
                    try:
                        started = accepted and self.headless_begin(
                            route, pending["offer"], edge_offset=result.offset, pin=pointer) is True
                    except Exception:
                        LOGGER.exception("Could not start the headless viewer")
                        started = False
                    if started:
                        self._headless_route = copy.deepcopy(route)
                        self._headless_pending = None
                        self._headless_rebuild_model()
                    else:
                        if peer is not None:
                            self._alert(crossing_gate.explanation("viewer", self._name(peer)))
                        model.reset()
                return True
            for route, model in self._display_peer_models:
                if not model._at_edge(monitors, pointer, displays):
                    model.feed(monitors, pointer, dx, dy, display_map=displays)
                    continue
                # The viewer seam stays reserved through peer fullscreen/drag holds.
                if (self.edges_held or (self._home_hold is not None and self._home_hold.blocks(self._clock()))
                        or (self._buttons_held and self._setting("block_while_dragging", True))):
                    model.reset()
                    return True
                result = model.feed(monitors, pointer, dx, dy, display_map=displays)
                self._pressure_model = model
                self._notify_pressure(model.edge, result.pressure, result.action == return_edge.CROSS, None)
                if result.action == return_edge.CROSS:
                    inverse = self._display_peers.begin(route)
                    if inverse is not None and self.input_mode == "both" and not self.driven():
                        self._display_peer_source = (route, pointer)
                        if not self._go(protocol.read_id(route["zone"]["peer"]), result.edge,
                                        result.offset, result.display, result.side, display_peer=inverse):
                            self._recover_display_peer()
                    else:
                        peer = protocol.read_id(route["zone"]["peer"])
                        self._alert(crossing_gate.explanation("driven" if self.driven() else "display", self._name(peer)))
                return True
        return False

    def seam_clip_position(self, x: int, y: int, before=None):
        """Keep a local pointer on an armed display edge when it enters an adjacent display."""
        if self.redirecting:
            return None
        if self.local_actions is not None and self.local_actions.last_decision.suppress_all:
            return None
        models = self.zone_models()
        if not models:
            return None
        monitors = self._cached_monitors()
        display_map = self._cached_display_map() or {str(index): monitor for index, monitor in enumerate(monitors)}
        from capture_win import internal_seam_position

        return internal_seam_position((x, y), monitors, display_map, models, before=before)

    def pressure_at(self, now: float | None = None) -> float:
        """The active local way's pressure fraction at `now`, without advancing its model."""
        model = self._pressure_model
        if model is None:
            return 0.0
        return model.pressure_at(self._clock() if now is None else now)

    def _still_dragging(self) -> bool:
        """A release the hook never saw -- let go over the secure desktop or an elevated window --
        would otherwise hold the edge shut for good, so each button is asked of Windows again."""
        is_down = getattr(self._desktop_module(), "button_down", None)
        if is_down is not None:
            try:
                self._buttons_held = {name for name in self._buttons_held if is_down(name)}
            except Exception:
                LOGGER.exception("Could not read the mouse buttons; treating none as held")
                self._buttons_held = set()
        return bool(self._buttons_held)

    # -- switching ----------------------------------------------------------

    def set_redirecting(self, value, came_home=True, peer=None) -> bool:
        """Moves this PC's input to the shortcut's machine, or home, as the shortcut, the Send button,
        the tray and the direction switch do. False when nothing moved."""
        if value:
            if self.redirecting:
                return self.go(peer) if peer is not None and peer != self.owner else False
            peer = peer or self.shortcut_target()
            if peer is None:
                LOGGER.info("crossing start method=shortcut edge=none")
                LOGGER.info("crossing result=refused reason=no_target")
                self._alert(tr("Cannot switch — {status}").format(status=self.status))
                return False
            return self._go(peer)
        if not self.redirecting:
            return False
        if self._headless_runtime is not None and self._headless_runtime.local_input_suppressed:
            self._headless_runtime.close("local_return")
            return True
        with self._lock:
            actions = self._owner.go(None)
            self._queue(actions)
        self._report(actions)
        return True

    def hold_lost(self) -> None:
        peer = self.owner
        if peer is not None and self.set_redirecting(False):
            self._alert(tr("{name} returned the input").format(name=self._name(peer)))

    def toggle(self) -> None:
        """The shortcut's way across and back, for when the pointer is not at an edge -- or the
        edge is off."""
        self.set_redirecting(not self.redirecting)

    def go(self, peer: bytes, edge: Optional[str] = None, offset: Optional[float] = None,
           display=None, side=None) -> bool:
        return self._go(peer, edge, offset, display, side)

    def _go(self, peer: bytes, edge=None, offset=None, display=None, side=None, display_peer=None) -> bool:
        LOGGER.info("crossing start method=%s edge=%s", "edge" if edge in return_edge.EDGES else "shortcut",
                    edge if edge in return_edge.EDGES else "none")
        if peer is not None and self.session_away():
            LOGGER.info("crossing result=refused reason=session_locked")
            return False
        if peer is not None and not self._book.group_input_allowed(peer):
            LOGGER.info("crossing result=refused reason=send_disabled")
            self._alert(crossing_gate.explanation("disabled", self._name(peer)))
            return False
        owner = self._owner
        if owner is None:
            LOGGER.info("crossing result=refused reason=owner_unavailable")
            if peer is not None:
                self._alert(crossing_gate.explanation("starting", self._name(peer)))
            return False
        reverse = peer in getattr(self, "_reverse_peers", ())
        if reverse and (not self._mouse_only_supported or not self.split_send_available or display_peer is not None):
            return False
        if display_peer is not None and (self.driven() or self.input_mode != "both"
                or not self._display_peer_live(protocol.id_text(peer))):
            LOGGER.info("crossing result=refused reason=display_peer_unavailable")
            self._alert(crossing_gate.explanation("display", self._name(peer)))
            return False
        if owner.input_mode != "both" and not self.split_send_available:
            LOGGER.info("crossing result=refused reason=split_unsupported")
            self._alert(tr("This desktop cannot send keyboard and mouse separately. Choose Keyboard and mouse."))
            return False
        if not self.input_held():
            if self.push_out is not None:
                def capture_failed():
                    LOGGER.info("crossing result=refused reason=capture_failed")
                    self._alert(tr(peerlist.CAPTURE_FAILED).format(name=self._name(peer)))
                if self.push_out(
                    peer,
                    on_captured=lambda: self._go(peer, edge, offset, display, side),
                    on_failed=capture_failed,
                ):
                    LOGGER.info("crossing result=deferred reason=capturing")
                    return True
            LOGGER.info("crossing result=refused reason=capture_unavailable")
            self._alert(tr('Cannot switch — on this desktop input goes to another computer only by pushing the pointer through an edge'))
            return False
        hold_input = getattr(self, "hold_input", None)
        if hold_input is not None and peer is not None and peer != self._own_id:
            mode = "mouse" if reverse else owner.input_mode
            if not hold_input(mode != "mouse", mode != "keyboard"):
                LOGGER.info("crossing result=refused reason=capture_unavailable")
                if edge is None or self._blocked_push.allow(peer, "capture", 40):
                    self._alert(tr("Cannot cross"))
                return False
        exclusively_driven = getattr(self, "_exclusively_driven", self.driven)
        if exclusively_driven():
            # A machine that is driven does not drive (section 4): its driver goes home first, then
            # the move goes ahead. Waiting happens off this thread, which may be the hook's.
            LOGGER.info("crossing result=deferred reason=letting_go")
            threading.Thread(target=self._after_let_go, args=(peer, edge, offset, display, side),
                             name="Beamer-links-home", daemon=True).start()
            return True
        with self._lock:
            if not reverse:
                self._note_clipboard()
            extra = {"display_peer": display_peer} if display_peer is not None else {}
            mode = "mouse" if reverse else self._setting("input_mode", "both")
            actions = owner.set_input_mode(mode) if reverse or owner.on in getattr(self, "_reverse_peers", ()) else []
            actions += owner.go(peer, edge, offset, display=display, side=side, **extra)
            if not actions:
                LOGGER.info("crossing result=refused reason=%s", "held_back" if owner.held_back(peer) else "unchanged")
                if peer is not None and owner.held_back(peer):
                    self._alert(crossing_gate.explanation("held", self._name(peer)))
            if reverse and not owner.away:
                actions += owner.set_input_mode(self._setting("input_mode", "both"))
            self._queue(actions)
        self._report(actions)
        if owner.away and exclusively_driven():
            # A take here won as this one was sent (section 4's busy rule): both stay at home.
            LOGGER.info("crossing result=refused reason=driver_race")
            self._alert(crossing_gate.explanation("driven", self._name(peer)))
            with self._lock:
                actions = owner.go(None)
                self._queue(actions)
            self._report(actions)
        return owner.away

    def _after_let_go(self, peer, edge, offset, display=None, side=None) -> None:
        self._go_after_let_go(peer, edge, offset, display, side)
        with self._lock:
            if not self.redirecting:
                self._arm_locked()

    def _go_after_let_go(self, peer, edge, offset, display=None, side=None) -> None:
        exclusively_driven = getattr(self, "_exclusively_driven", self.driven)
        if not self.send_peer_home() and exclusively_driven():
            LOGGER.info("crossing result=refused reason=driver_unreachable")
            self._alert(tr('Cannot switch — {name} could not be reached while this computer is being driven').format(name=self._name(peer)))
            return
        deadline = self._clock() + LET_GO_WAIT_SECONDS
        while exclusively_driven() and self._clock() < deadline and not self._stop_event.is_set():
            time.sleep(0.02)
        if not exclusively_driven() and not self.redirecting:
            self._go(peer, edge, offset, display, side)
        else:
            LOGGER.info("crossing result=refused reason=%s", "stopped" if self._stop_event.is_set() else
                        "let_go_timeout" if exclusively_driven() else "already_redirecting")
            if not self._stop_event.is_set() and exclusively_driven():
                self._alert(crossing_gate.explanation("driven", self._name(peer)))

    def set_receiving(self, receiving: bool) -> None:
        """A peer took this PC's input, or gave it back. Input cannot be here and elsewhere at
        once (section 4): if it was on a peer, it comes home unless shared_pointer_mode allows
        collaborative driving."""
        if not receiving or not self.redirecting:
            return
        if self.shared_pointer_mode:
            exclusive = getattr(self, "exclusive_driven", None)
            if exclusive is None or not exclusive():
                return
        self.set_redirecting(False)

    # -- inbound messages ---------------------------------------------------

    def _peer_has_shared_pointer(self, peer: bytes) -> bool:
        if protocol.SHARED_POINTER_CAPABILITY not in self.links.caps(peer):
            return False
        own_caps = (self._identity() or {}).get("caps")
        return not own_caps or protocol.SHARED_POINTER_CAPABILITY in own_caps

    def on_shared_focus(self, from_peer: bytes, data: dict) -> None:
        """Apply a desk-wide shared_focus update received on an outbound or inbound link (#37)."""
        owner = self._owner
        if owner is None:
            return
        with self._lock:
            actions = owner.shared_focus(from_peer, data)
            self._queue(actions)
        self._report(actions)

    def on_link(self, peer: bytes, up: bool, accepts: bool = False, resume=False) -> None:
        """A link came up (its handshake done) or went down, from its own thread. `resume`: True /
        'desktop' for a Windows desktop switch or 'network' for a transient network dropout (#74)."""
        self._clipboard_generations[peer] = self._clipboard_generations.get(peer, 0) + 1
        self._clipboard_channel.forget(peer)
        if not up:
            self._headless_emergency("link_lost", peer=peer)
        shared_cap = self._peer_has_shared_pointer(peer) if up else False
        with self._lock:
            assignments = self._display_peer_settings().get("display_peers", {}).get("assignments", {})
            for display, binding in (assignments.items() if isinstance(assignments, dict) else ()):
                if isinstance(binding, dict) and binding.get("peer") == protocol.id_text(peer):
                    self.cancel_display_peer(display)
            if up:
                self._accepts[peer] = accepts
            else:
                self._accepts.pop(peer, None)
                self._forget_held(peer)
            if up:
                wide = protocol.WIDE_RESISTANCE_CAPABILITY in self.links.caps(peer)
                actions = (self._owner.link_up(peer, accepts, shared_pointer=shared_cap, relay=False,
                                               wide_resistance=wide)
                           if peer in getattr(self, "_reverse_peers", ())
                           else self._owner.link_up(peer, accepts, shared_pointer=shared_cap,
                                                    wide_resistance=wide))
            else:
                actions = self._owner.link_down(peer, resume=resume)
            self._queue(actions)
        self._report(actions)
        self.refresh()
        self._report_status()
        if up and self.hw_learned is not None:
            threading.Thread(target=self._learn_hardware, args=(peer,), name="Beamer-links-hw", daemon=True).start()
        callback = self.link_callback
        if callback is not None:
            self._call(callback, peer, up)

    def on_message(self, peer: bytes, message: dict, began_at: Optional[float] = None, *, source=None) -> None:
        """What a peer sent back on the link this PC opened to it, from that link's thread."""
        kind = message.get("type")
        data = message.get("data") or {}
        from core.group_runtime import CAPABILITY, MESSAGE_TYPES
        if kind in MESSAGE_TYPES:
            runtime = getattr(self._book, "group_runtime", None)
            link = self.links._link(peer) if hasattr(self.links, "_link") else None
            if (runtime is not None and link is not None and link.live() and not getattr(link, "_secure_endpoint", False)
                    and CAPABILITY in self.links.caps(peer) and CAPABILITY in getattr(link, "_own_caps", ())):
                runtime.handle(peer, message)
            return
        if not self._book.group_payload_allowed(peer, message):
            return
        if kind == 'beam_invoke_result':
            self._call(self.beam_result_callback, data.get('status'))
            return
        if kind == protocol.MSG_SWITCH:
            read = protocol.read_switch(message)
            if read is not None:
                with self._lock:
                    self._note_clipboard()
                    actions = self._owner.switch(peer, read)
                    if any(isinstance(action, owner_module.Moved) and action.to is None
                           and action.edge in return_edge.EDGES for action in actions):
                        self._landing_in_progress = True
                    self._queue(actions)
                try:
                    self._report(actions)
                finally:
                    self._landing_in_progress = False
        elif kind == protocol.MSG_CROSSING_HOLD_RESULT:
            read = protocol.read_crossing_hold(message, result=True)
            link = self.links._link(peer)
            cap = protocol.CROSSING_HOLD_CAPABILITY
            if (read is not None and link is not None and link.live()
                    and cap in link.caps and cap in link._own_caps):
                with self._lock:
                    actions = self._owner.crossing_hold_result(peer, read)
                    self._queue(actions)
                self._report(actions)
        elif kind == protocol.MSG_ACCEPT:
            read = protocol.read_accept(message)
            if read is not None:
                with self._lock:
                    links = getattr(self, 'links', None)
                    outbound = links._link(peer) if hasattr(links, '_link') else None
                    if source is not None and outbound is not source:
                        return
                    self._note_clipboard()
                    wait = self._owner._wait
                    actions = self._owner.accept(peer, read) + self._owner.clipboard_pending()
                    if (wait is not None and wait.peer == peer and wait.route == read['route']
                            and self._owner._wait is None and self._owner.on == peer):
                        confirm = getattr(source, 'confirm_audio_control', None)
                        if confirm is not None:
                            confirm(read['route'])
                    if (wait is not None and not wait.chain and self._owner._wait is None
                            and self._owner.on == wait.peer and self._owner._headless_pending is None):
                        LOGGER.info("crossing result=accepted reason=acknowledged edge=%s",
                                    wait.edge if wait.edge in return_edge.EDGES else "none")
                    self._queue(actions)
                self._report(actions)
        elif kind == protocol.MSG_REFUSE:
            read = protocol.read_refuse(message)
            if read is not None:
                with self._lock:
                    actions = self._owner.refuse(peer, read)
                    self._queue(actions)
                self._report(actions)
        elif kind == protocol.MSG_ACCEPTS:
            read = protocol.read_accepts(message)
            if read is not None:
                with self._lock:
                    self._accepts[peer] = read["accepts"]
                    actions = self._owner.accepts(peer, read["accepts"])
                    self._queue(actions)
                self._report(actions)
        elif kind == protocol.MSG_CLIPBOARD:
            if not self._clipboard_options().get("receive_enabled", True):
                return
            read = protocol.read_clipboard(message)
            if read is not None:
                # Rebuilt from what was read: the owner sends it on to the machine input is on.
                clean = protocol.clipboard_msg(read["text"], read["image"])
                with self._lock:
                    actions = self._owner.clipboard_arrived(peer, began_at if began_at is not None else self._clock(), clean)
                    self._queue(actions)
                self._report(actions)
        elif kind == clipboard_module.MESSAGE:
            if not isinstance(data, dict) or clipboard_module.CAPABILITY not in self.links.caps(peer):
                return
            token = None
            if data.get("kind") == "offer":
                token = (began_at if began_at is not None else self._clock(), self._local_clipboard_stamp(),
                         self._clipboard_generations.get(peer, 0))
            self._clipboard_channel.receive(peer, message, token)
        elif kind == protocol.MSG_ARRANGEMENT:
            read = protocol.read_arrangement_v6(message, time.time())
            if read is not None and self.arrangement_callback is not None:
                self._call(self.arrangement_callback, peer, read)
        elif kind == protocol.MSG_SETTINGS:
            if isinstance(data, dict) and self.settings_callback is not None and "settings" in self.links.caps(peer):
                self._call(self.settings_callback, peer, data)
        elif kind == protocol.MSG_FILE:
            if (self.file_callback is not None and "files_v1" in self.links.caps(peer)
                    and "files_v1" in self._identity().get("caps", ())):
                self._call(self.file_callback, peer, message)
        elif kind == protocol.MSG_DESKTOP_ACTION:
            if (self.desktop_action_callback is not None
                    and protocol.DESKTOP_ACTION_CAPABILITY in self.links.caps(peer)
                    and protocol.DESKTOP_ACTION_CAPABILITY in self._identity().get("caps", ())
                    and protocol.read_desktop_action(message) is not None):
                self._call(self.desktop_action_callback, peer, message)
        elif kind == protocol.MSG_FILE_DRAG:
            native_files = getattr(self, "file_drag", None)
            if native_files is not None:
                native_files.service.receive(peer, message)

        elif kind == protocol.MSG_IDENTIFY_SCREENS:
            labels = protocol.read_identify_screens(message)
            if labels is not None and self.identify_callback is not None and "identify_screens" in self.links.caps(peer):
                self._call(self.identify_callback, peer, labels)
        elif kind == protocol.MSG_PAIRED:
            read = protocol.read_paired(message)
            if read is not None and self.paired_callback is not None:
                self._call(self.paired_callback, peer, read)
        elif kind == protocol.MSG_SHARED_FOCUS:
            if self._peer_has_shared_pointer(peer):
                read = protocol.read_shared_focus(message)
                if read is not None:
                    self.on_shared_focus(peer, read)
        elif kind == key_routes.REFUSED:
            if source is not None and self.links._link(peer) is source:
                self._alert(key_routes.refusal_text(data["key"], data["reason"], self._name(peer)))
        elif kind == input_blocked.MESSAGE:
            read = input_blocked.read(message)
            notices = self.__dict__.setdefault("_input_blocked_notices", input_blocked.DriverNotices())
            if (read is not None and input_blocked.CAPABILITY in self.links.caps(peer)
                    and notices.allow(peer, self._last_on, time.monotonic(),
                                          admin_offer=read["admin_setting"])):
                self._alert(input_blocked.text(read, self._name(peer)))
            elif input_blocked.is_clear(message) and input_blocked.CAPABILITY in self.links.caps(peer):
                with self._lock:
                    actions = self._owner.unblocked(peer)
                    self._queue(actions)
                    self._arm_locked()
                self._report(actions)

    def on_status(self, key, up: bool, detail: str) -> None:
        """A link's status text, for the peer the UI shows."""
        self._statuses[key] = detail
        self._report_status()

    def _report_status(self) -> None:
        if self._status_callback is not None:
            self._call(self._status_callback, self.connected, self.status)

    # -- sending ------------------------------------------------------------

    def send_to(self, peer: bytes, message: dict) -> bool:
        """A message of this machine's own (`arrangement`, `settings`, `paired`) on the link it
        opened to `peer`; False when there is none, and the app then tries the peer's own link."""
        return self.links.up(peer) and self.links.post(peer, message)

    def send_arrangement(self, peer: bytes, edge: str, set_at: int) -> bool:
        """Tells a peer which of this PC's edges faces it, when the change was made here."""
        settings = {"machine_id": protocol.id_text(self._own_id), "peers": self._entries, "zones": self._zone_list}
        peer_text = protocol.id_text(peer)
        way_back = ways.has_way(settings, peer_text)
        way_back_by = protocol.read_id(ways.way_back_by(settings, peer_text))
        return self.send_to(peer, protocol.arrangement_v6(edge, set_at, self._own_id,
                                                          way_back=way_back, way_back_by=way_back_by))

    def peers_up(self) -> list:
        return [peer for peer in self._peers if self.links.up(peer)]

    def _queue(self, actions) -> None:
        """Hands what the owner answered to the outbound worker, in order. Called with the lock still
        held, in the same step as the decision, so two threads' decisions cannot reach the worker the
        other way round (a release behind the press it releases would leave the key down)."""
        self._tick_event.set()
        if getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and getattr(self, "_owner", None) is not None and not self._owner.away and any(
                isinstance(action, owner_module.Moved) and action.to is None and action.left in getattr(self, "_reverse_peers", ())
                for action in actions):
            self._owner.set_input_mode(self._setting("input_mode", "both"))
        queued_actions = []
        for action in actions:
            if (isinstance(action, owner_module.Send) and action.message.get("type") == protocol.MSG_FOCUS
                    and hasattr(getattr(self, 'links', None), '_link')):
                link = self.links._link(action.peer)
                end = getattr(link, 'end_audio_control_for_focus', None)
                if end is not None:
                    end(action.message)
            if (isinstance(action, owner_module.Send) and action.peer in getattr(self, "_reverse_peers", ())
                    and action.message.get("type") in protocol.INPUT_TYPES
                    and self.reverse_responder is not None):
                link = self.reverse_responder.reverse_link(action.peer)
                if link is not None:
                    action = owner_module.Send(action.peer, {**action.message,
                        "_reverse_epoch": link.epoch, "_reverse_route": self._owner._visit_route,
                        "_reverse_at": self._clock()})
            if isinstance(action, owner_module.Send) and action.message.get("type") == protocol.MSG_TEXT:
                modifiers = [
                    data for data in action.message.pop("_pressed_keys", [])
                    if data.get("key") in MODIFIER_KEYS
                ]
                queued_actions.extend(
                    owner_module.Send(action.peer, {"type": protocol.MSG_KEYUP, "data": modifier,
                                                     "_preserve_key_name": True})
                    for modifier in modifiers
                )
                queued_actions.append(action)
                queued_actions.extend(
                    owner_module.Send(action.peer, {"type": protocol.MSG_KEYDOWN, "data": modifier})
                    for modifier in modifiers
                )
                continue
            queued_actions.append(action)

        actions = queued_actions
        for index, action in enumerate(actions):
            if isinstance(action, (owner_module.Send, owner_module.SendClipboard, owner_module.SetClipboard, owner_module.Drop)):
                with self._outbound.mutex:
                    if (isinstance(action, owner_module.Send) and action.peer not in getattr(self, "_reverse_peers", ()) and self._outbound.queue
                            and isinstance(self._outbound.queue[-1], owner_module.Send)
                            and self._outbound.queue[-1].peer == action.peer):
                        previous = self._outbound.queue[-1].message
                        merged = None
                        if (action.message.get("type") == protocol.MSG_MOUSEMOVE
                                and previous.get("type") == protocol.MSG_MOUSEMOVE):
                            merged = self._merged_move(action.peer, previous, action.message,
                                                       len(self._outbound.queue))
                        elif (action.message.get("type") == protocol.MSG_SCROLL
                              and previous.get("type") == protocol.MSG_SCROLL):
                            prev_data = previous.get("data") or {}
                            curr_data = action.message.get("data") or {}
                            if ((bool(prev_data.get("dy")), bool(prev_data.get("dx")))
                                    == (bool(curr_data.get("dy")), bool(curr_data.get("dx")))):
                                merged = protocol.coalesce_scroll(previous, action.message)
                        if merged is not None:
                            self._outbound.queue[-1] = owner_module.Send(action.peer, merged)
                            continue
                try:
                    self._outbound.put_nowait(action)
                except queue.Full:
                    LOGGER.error("the outbound queue filled up; input returns to this PC")
                    self._overflowed = True
                    # What is lost with the rest can be sent again, but a link the owner has
                    # already counted as closed must still close, or that machine stays owned.
                    for lost in actions[index:]:
                        if isinstance(lost, owner_module.Drop):
                            self._forget_held(lost.peer)
                            self.links.close(lost.peer, owner_module.DROPPED)
                    return

    def _merged_move(self, peer, previous, current, waiting):
        """Two consecutive moves for `peer` as one, or None when they must stay two. `waiting` is how
        many records already wait where these two meet.

        A peer that reads `motion_path` gets every merge with its path. An older peer (before
        1.5.10) reads only a total, so with nothing waiting its moves stay separate, apart from
        straight runs along one axis. Once input is waiting, here or unacknowledged on the link,
        they are summed whatever their direction: a 1000 Hz hand sends a diagonal report every
        millisecond, none of which merged, so against a peer applying 400 a second this queue
        filled, the pointer ran seconds behind and input came home. The sum loses the shape
        of the path between two sends and none of the distance."""
        if "motion_path" in self.links.caps(peer):
            return protocol.coalesce_mousemove(previous, current)
        merged = protocol.coalesce_mousemove(previous, current, preserve_path=False)
        if merged is None and (waiting >= PACE_BACKLOG or self.links.pending(peer) >= PACE_BACKLOG):
            merged = protocol.coalesce_mousemove(previous, current)
            if merged is not None:
                del merged["data"]["samples"]
        return merged

    def _hold_for_older_peer(self, peer) -> bool:
        """Keeps a move for a peer that does not read `motion_path` off the link while that link is
        behind; True when it waited. The link sums such a peer's waiting moves only along one axis,
        so its queue was the next thing a diagonal 1000 Hz hand filled. While this waits, the moves
        that arrive are summed into the one that follows. The wait is short and bounded: a click or
        key behind the move goes no later than that, and a peer that never answers is the link's
        own watchdog's to drop."""
        if "motion_path" in self.links.caps(peer):
            return False
        deadline = time.monotonic() + OLDER_PEER_HOLD_SECONDS
        held = False
        while (self.links.pending(peer) >= PACE_BACKLOG and time.monotonic() < deadline
               and not self._stop_event.is_set()):
            held = True
            time.sleep(MOTION_INTERVAL_SECONDS)
        return held

    def _report(self, actions) -> None:
        """What the owner reported that is not a message: where the input is now, a move that did not
        happen. Never under the lock, since it calls the app."""
        self._report_crossing_hold()
        if self._overflowed:
            self._overflowed = False
            self._lost()
        for action in actions:
            if isinstance(action, owner_module.Moved):
                self._moved(action)
            elif isinstance(action, owner_module.Unreachable):
                self._unreachable(action)

    def _report_crossing_hold(self):
        reason = self._owner.crossing_hold_reason if self._owner is not None else ""
        if reason == getattr(self, "_crossing_hold_reason", ""):
            return
        self._crossing_hold_reason = reason
        messages = {
            "unsupported": tr("The other computer does not support holding crossing. Input stays where it is."),
            "unstable": tr("Wait for the crossing to finish, then press Pause crossing again."),
            "rejected": tr("The other computer could not hold this input visit."),
            "timeout": tr("The other computer did not confirm the crossing hold."),
            "local_held": tr("Crossing is still paused on the other computer."),
        }
        if reason in messages:
            self._alert(messages[reason])

    def _outbound_worker(self) -> None:
        next_motion_at = 0.0
        while not self._stop_event.is_set():
            with self._outbound.not_empty:
                # Stop wakes this same condition, without adding an unfinished queue task.
                self._outbound.not_empty.wait_for(
                    lambda: self._stop_event.is_set() or self._outbound.queue)
                if self._stop_event.is_set():
                    return
                action = self._outbound._get()
                self._outbound.not_full.notify()
            consumed = 1
            try:
                kind = action.message.get("type") if isinstance(action, owner_module.Send) else None
                motion = kind in (protocol.MSG_MOUSEMOVE, protocol.MSG_SCROLL)
                if motion:
                    delay = next_motion_at - time.monotonic()
                    if delay > 0 and self.links.pending(action.peer) >= PACE_BACKLOG:
                        # Python's Windows sleep uses a high-resolution waitable timer; an Event
                        # wait can round this short interval to the system's 15.6 ms timer tick.
                        time.sleep(delay)
                    held = kind == protocol.MSG_MOUSEMOVE and self._hold_for_older_peer(action.peer)
                    with self._outbound.mutex:
                        while self._outbound.queue:
                            following = self._outbound.queue[0]
                            if (not isinstance(following, owner_module.Send) or following.peer != action.peer
                                    or following.message.get("type") != kind):
                                break
                            if kind == protocol.MSG_MOUSEMOVE:
                                # What gathered during a hold is summed even if the link has just
                                # drained: it was held for exactly that.
                                merged = self._merged_move(action.peer, action.message, following.message,
                                                           PACE_BACKLOG if held else len(self._outbound.queue))
                            else:
                                merged = protocol.coalesce_scroll(action.message, following.message)
                            if merged is None:
                                break
                            action = owner_module.Send(action.peer, merged)
                            self._outbound.queue.popleft()
                            consumed += 1
                        self._outbound.not_full.notify_all()
                self._deliver(action)
                if motion:
                    next_motion_at = time.monotonic() + MOTION_INTERVAL_SECONDS
            except Exception:
                # One bad message must not end the only thread that drains this queue: nothing
                # restarts it, and the hooks would keep swallowing input into a queue nobody reads.
                LOGGER.exception("outbound worker recovered")
                self._lost()
            finally:
                for _ in range(consumed):
                    self._outbound.task_done()

    def _deliver(self, action) -> None:
        """Sends in the order the owner gave them, except that reading the clipboard (which can be
        slow) never holds up another peer's messages: what follows a clipboard read for the same
        peer waits for it, and everything else goes on. The clipboard's reads and writes go one at a
        time, in the order decided, on a thread of their own, so a read never overtakes a write
        decided before it."""
        if isinstance(action, owner_module.SetClipboard):
            self._on_clipboard(lambda message=action.message: self._set_clipboard(message))
            return
        peer = action.peer
        if isinstance(action, owner_module.SendClipboard) and getattr(self.links, "secure", lambda _peer: False)(peer):
            return
        if peer in getattr(self, "_reverse_peers", ()) and isinstance(action, owner_module.SendClipboard):
            return
        if peer in getattr(self, "_reverse_peers", ()) and isinstance(action, owner_module.Send):
            driving = self.owner == peer
            verdict = reverse_desktop.deliverable(action.message, peer, driving)
            if verdict != "send":
                if verdict == "drop":
                    # Not the let-go focus (that one reaches ReverseLink.post and keeps the Accept).
                    link = self.links._link(peer)
                    if link is not None:
                        link.drop("user")
                return
        if isinstance(action, owner_module.Drop):
            # A hand-over given up before its answer: closing the link ends any ownership a late
            # accept began there, and it reconnects (WIRE.md section 5).
            self._forget_held(peer)
            self.links.close(peer, owner_module.DROPPED)
            return
        generation = stamp = epoch = None
        if isinstance(action, owner_module.SendClipboard):
            epoch = getattr(action, "clipboard_epoch", None)
            with self._lock:
                if epoch is not None and self._owner is not None and not self._owner.allows_clipboard(epoch):
                    return
                stamp = self._clipboard_stamp
                generation = self._owner._visit_route
        elif isinstance(action, owner_module.Send) and action.message.get("type") in (
                protocol.MSG_CLIPBOARD, "clipboard_bundle"):
            epoch = getattr(action, "clipboard_epoch", None)
            if epoch is not None and self._owner is not None and not self._owner.allows_clipboard(epoch):
                return
        with self._clip_lock:
            waiting = self._clip_wait.get(peer)
            if waiting is not None:
                if (isinstance(action, owner_module.Send) and waiting
                        and isinstance(waiting[-1], owner_module.Send)):
                    previous = waiting[-1].message
                    merged = None
                    if (action.message.get("type") == protocol.MSG_MOUSEMOVE
                            and previous.get("type") == protocol.MSG_MOUSEMOVE):
                        merged = self._merged_move(peer, previous, action.message, len(waiting))
                    elif (action.message.get("type") == protocol.MSG_SCROLL
                          and previous.get("type") == protocol.MSG_SCROLL):
                        merged = protocol.coalesce_scroll(previous, action.message)
                    if merged is not None:
                        waiting[-1] = owner_module.Send(peer, merged)
                        return
                waiting.append((action, generation, stamp, epoch) if isinstance(action, owner_module.SendClipboard) else action)
                return
            relay = action.message if (isinstance(action, owner_module.Send)
                                       and action.message.get("type") == "clipboard_bundle") else None
            bundle = relay.get("bundle") if relay is not None else None
            if isinstance(action, owner_module.SendClipboard) or bundle is not None:
                waiting = self._clip_wait[peer] = collections.deque()
                try:
                    args = (peer, waiting, bundle, relay, generation, stamp, epoch)
                    self._on_clipboard_locked(lambda args=args: self._clipboard_then_rest(*args))
                except RuntimeError:
                    # No thread at shutdown: nothing must wait behind a read that never starts.
                    del self._clip_wait[peer]
                    raise
                return
        self._send(peer, action.message)

    def _clipboard_then_rest(self, peer: bytes, waiting, bundle=None, relay=None, generation=None, stamp=None,
                             epoch=None) -> None:
        """The clipboard for `peer`, then what `waiting` held behind it, in order. `waiting` belongs to
        the link it was made on: once that link is lost (`_forget_held`) none of it is sent, as the
        machine that reconnects will be taken afresh. A clipboard asked for again takes its turn
        among the clipboard's other work, behind any write decided before it."""
        sent = False
        current_stamp = self._clipboard_stamp_now()
        if current_stamp is not None and current_stamp == self._clipboard_written_stamp:
            # A known peer write queued before this read may replace its original source stamp.
            stamp = current_stamp
        try:
            for attempt in range(3):
                if epoch is not None and self._owner is not None and not self._owner.allows_clipboard(epoch):
                    sent = None
                    break
                if generation is not None and (self._owner.on != peer or self._owner._visit_route != generation):
                    break
                if attempt:
                    time.sleep(0.05)
                    if stamp is None or self._clipboard_stamp_now() != stamp:
                        break
                try:
                    sent = self._send_clipboard(peer, waiting, bundle, relay, generation, stamp, epoch,
                                                last_attempt=attempt == 2)
                except Exception:
                    if attempt == 2:
                        LOGGER.exception("The clipboard could not be sent")
                        self._clipboard_channel.note("error", "send", detail="connection", peer=peer)
                if sent is not False:
                    break
        finally:
            if (sent is False and relay is None
                    and (epoch is None or self._owner is None or self._owner.allows_clipboard(epoch))):
                with self._lock:
                    self._owner.clipboard_failed(peer)
        while True:
            with self._clip_lock:
                if self._clip_wait.get(peer) is not waiting:
                    return
                if not waiting:
                    del self._clip_wait[peer]
                    return
                action = waiting.popleft()
                generation = stamp = epoch = None
                if isinstance(action, tuple):
                    if len(action) == 4:
                        action, generation, stamp, epoch = action
                    else:
                        action, generation, stamp = action
                elif isinstance(action, owner_module.Send) and action.message.get("type") in (
                        protocol.MSG_CLIPBOARD, "clipboard_bundle"):
                    epoch = getattr(action, "clipboard_epoch", None)
                if epoch is not None and self._owner is not None and not self._owner.allows_clipboard(epoch):
                    continue
                relay = action.message if (isinstance(action, owner_module.Send)
                                           and action.message.get("type") == "clipboard_bundle") else None
                bundle = relay.get("bundle") if relay is not None else None
                if isinstance(action, owner_module.SendClipboard) or bundle is not None:
                    args = (peer, waiting, bundle, relay, generation, stamp, epoch)
                    self._on_clipboard_locked(lambda args=args: self._clipboard_then_rest(*args))
                    return
            try:
                self._send(peer, action.message)
            except Exception:
                LOGGER.exception("A message held behind the clipboard could not be sent")

    def _on_clipboard(self, job) -> None:
        with self._clip_lock:
            self._on_clipboard_locked(job)

    def _on_clipboard_locked(self, job) -> None:
        """Under `_clip_lock`: `job` done after every clipboard job before it, on the one thread
        that does them, started when there is none."""
        self._clip_jobs.append(job)
        if self._clip_busy:
            return
        try:
            threading.Thread(target=self._clipboard_worker, name="Beamer-links-clipboard", daemon=True).start()
        except RuntimeError:
            self._clip_jobs.pop()
            raise
        self._clip_busy = True

    def _clipboard_worker(self) -> None:
        while True:
            with self._clip_lock:
                if not self._clip_jobs:
                    self._clip_busy = False
                    return
                job = self._clip_jobs.popleft()
            try:
                job()
            except Exception:
                LOGGER.exception("Clipboard work failed")

    def _forget_held(self, peer: bytes) -> None:
        """`peer`'s link is lost: what waited for its clipboard or sat in the outbound queue is for
        a link that is gone, so stale input never crosses onto a new desktop or triggers a false drop."""
        self._keyboard_sync.forget(peer)
        outbound = getattr(self, "_outbound", None)
        if outbound is not None and hasattr(outbound, "mutex"):
            with outbound.mutex:
                kept = collections.deque()
                dropped = 0
                for item in outbound.queue:
                    if isinstance(item, (owner_module.Send, owner_module.SendClipboard)) and item.peer == peer:
                        dropped += 1
                    else:
                        kept.append(item)
                if dropped:
                    outbound.queue.clear()
                    outbound.queue.extend(kept)
                    outbound.unfinished_tasks = max(0, outbound.unfinished_tasks - dropped)
                    if outbound.unfinished_tasks == 0:
                        outbound.all_tasks_done.notify_all()
                    outbound.not_full.notify_all()
        with self._clip_lock:
            self._clip_wait.pop(peer, None)
        self._clipboard_channel.forget(peer)
        for held in tuple(self._sent_names):
            if held[0] == peer:
                self._sent_names.pop(held, None)

    def _keyboard_sync_enabled(self) -> bool:
        return bool(self._setting("sync_keyboard_layout", False) or self._setting("keyboard_sync", False))

    def note_remote_keyboard_language(self, language: str) -> None:
        """Record a remote layout switch applied on this machine so local change echoes are suppressed."""
        self._keyboard_sync.note_remote_applied(language)

    def _send(self, peer: bytes, message: dict) -> None:
        sync_enabled = getattr(self, "_keyboard_sync_enabled", None)
        sync = getattr(self, "_keyboard_sync", None)
        sync_on = bool(
            sync is not None and callable(sync_enabled) and sync_enabled()
            and (self._owner is None or self._owner.sends("keyboard"))
        )
        if sync is not None:
            caps_fn = getattr(self.links, "caps", None)
            caps = caps_fn(peer) if (sync_on and callable(caps_fn)) else ()
            parts = sync.messages(peer, message, enabled=sync_on, caps=caps)
        else:
            parts = (message,)
        for part in parts:
            self._send_part(peer, part)

    def _send_part(self, peer: bytes, message: dict) -> None:
        kind = message["type"]
        if not self._book.group_payload_allowed(peer, message, outgoing=True):
            return
        if kind in INPUT_TYPES and not self._book.group_input_allowed(peer):
            return
        if kind == protocol.MSG_TEXT:
            # Wayland peers may support only key events. Decide after any
            # handover, when we know which peer receives the composition.
            text = message["data"]["text"]
            if len(text) == 1 and text.isprintable() and "text" not in self.links.caps(peer):
                for event in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
                    self._send_part(peer, {"type": event, "data": {"key": text}})
                return
        if kind == "clipboard_bundle":
            caps = self.links.caps(peer)
            bundle = message.get("bundle")
            if clipboard_module.CAPABILITY not in caps:
                convert = getattr(self._clipboard_module(), "legacy_bundle", None)
                if convert is not None:
                    bundle = convert(bundle)
            self._clipboard_channel.send(peer, bundle, caps)
            return
        if kind == protocol.MSG_SHARED_FOCUS:
            data = message.get("data") or {}
            self.links.post(peer, protocol.shared_focus_msg(data["target"], data["origin"], data["seq"]))
            return
        if kind == protocol.MSG_CLIPBOARD and not self._clipboard_options().get("send_enabled", True):
            return
        if kind == protocol.MSG_KEYDOWN and message.get("data", {}).get("key") == "tab":
            for transition in self._switcher_transition(peer):
                if not self.links.send_input(peer, transition):
                    self._send_failed(peer)
                    return
        if kind == protocol.MSG_FOCUS:
            data = message["data"]
            source = None
            if "physical_display_v1" in self.links.caps(peer):
                from core.physical_displays import display_at
                try:
                    desktop = self._desktop_module()
                    source = display_at(desktop.display_map(), desktop.cursor_position())
                except (RuntimeError, OSError, TypeError, ValueError):
                    pass
            message = protocol.focus_v6(
                data["route"], data["target"], data.get("edge"), data.get("offset"),
                data.get("resistance_px"), data.get("reach"), bool(data.get("stay")),
                data.get("display"), data.get("side"), data.get("display_peer"),
                data.get("headless_binding"),
                notch_return=data.get("notch_return"),
                source_display=source,
                resume=bool(data.get("resume")),
                shared_pointer=bool(data.get("shared_pointer")),
                origin=data.get("origin"),
                input_language=data.get("input_language") if data.get("target") == peer else None,
            )
            if "inputs" in data:
                message["data"]["inputs"] = data["inputs"]
        elif kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP) and peer in getattr(self, "_reverse_peers", ()):
            pass        # a phone's back/home key goes under its physical name
        elif kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
            preserve = message.pop("_preserve_key_name", False)
            message = self._key_message(peer, message, preserve=preserve)
            if message is None:
                return
        if kind in INPUT_TYPES:
            data = message.get("data")
            if isinstance(data, dict) and isinstance(data.get("origin"), (bytes, bytearray)):
                message = {"type": kind, "data": dict(data, origin=protocol.id_text(data["origin"]))}
            if not self.links.send_input(peer, message):
                LOGGER.warning("input could not be sent to %s", self._name(peer))
                self._send_failed(peer)
        else:
            self.links.post(peer, message)

    def _switcher_transition(self, peer: bytes) -> list:
        sent = {physical: name for (sent_peer, physical), name in self._sent_names.items() if sent_peer == peer}
        messages, held_as = special_keys.switcher_transitions(OWN_PLATFORM, (self._peers.get(peer) or {}).get("platform", ""), sent)
        for physical, name in held_as.items():
            self._sent_names[(peer, physical)] = name
        return messages

    def _key_message(self, peer: bytes, message: dict, preserve: bool = False) -> Optional[dict]:
        """The key as `peer` is sent it: named by the key table for the peer's platform and the
        user's style, and dropped when the peer does not take media keys."""
        data = message["data"]
        physical = data["key"]
        entry = self._peers.get(peer) or {}
        if physical in MEDIA_KEYS and "media_keys" not in self.links.caps(peer):
            if message["type"] == protocol.MSG_KEYDOWN:
                self._alert(key_routes.refusal_text(physical, "unsupported", self._name(peer)))
            return None
        held = (peer, physical)
        if message["type"] == protocol.MSG_KEYUP and held in self._sent_names and preserve:
            name = self._sent_names[held]
        elif message["type"] == protocol.MSG_KEYUP and held in self._sent_names:
            # The release leaves under the name its press went under, whatever the style says now.
            sent = {key: sent_name for (sent_peer, key), sent_name in self._sent_names.items() if sent_peer == peer}
            name = special_keys.release_key(physical, sent)
            self._sent_names.pop(held)
            if name is None:
                return None
        elif message["type"] == protocol.MSG_KEYDOWN and held in self._sent_names:
            # So does each auto-repeat of it.
            name = self._sent_names[held]
        else:
            style = self._setting("modifier_style", "semantic")
            try:
                peer_platform = entry.get("platform") or ""
                name = keytable.wire_name(physical, OWN_PLATFORM, peer_platform, style)
                name = special_keys.wire_name(name, OWN_PLATFORM, peer_platform)
            except ValueError:
                name = physical
            if name is None:
                return None
            if message["type"] == protocol.MSG_KEYDOWN:
                self._sent_names[held] = name
        return {"type": message["type"], "data": dict(data, key=name)}

    def network_resume_enabled(self) -> bool:
        """Whether transient Wi-Fi / LAN drops hold the remote visit briefly while redialling (#74)."""
        if not feature_flags.MULTI_INTERFACE_FAILOVER_ENABLED:
            return False
        return bool(self._setting("network_resume", True))

    def resuming(self, peer: bytes) -> bool:
        owner = self._owner
        return owner is not None and getattr(owner, "resuming", None) == peer

    def resume_mode(self) -> Optional[str]:
        owner = self._owner
        return getattr(owner, "resume_mode", None) if owner is not None else None

    def cancel_resume(self) -> bool:
        """Immediate local escape from an active desktop or network resume grace hold (#74)."""
        owner = self._owner
        if owner is None or getattr(owner, "resuming", None) is None:
            return False
        self._feed(lambda o: o.cancel_resume())
        return True

    def resume_failed(self, peer: bytes, *, transient: bool = False) -> None:
        """A redial attempt for the link the owner waited on failed."""
        self._feed(lambda o: o.resume_failed(peer, transient=transient))

    def _send_failed(self, peer: bytes) -> None:
        owner = self._owner
        if self._ending(peer) or (owner is not None and getattr(owner, "resuming", None) == peer):
            return  # Its link's own report decides, or the owner is already waiting for the next desktop.
        self.links.close(peer)
        self._forget_held(peer)
        self._feed(lambda o: o.link_down(peer))

    def _feed(self, call) -> None:
        with self._lock:
            actions = call(self._owner)
            self._queue(actions)
        self._report(actions)

    # -- the clipboard ------------------------------------------------------

    def _clipboard_options(self):
        try:
            return self._clipboard_settings() or {}
        except Exception:
            return {"send_enabled": False, "receive_enabled": False}

    def _local_clipboard_stamp(self):
        return self._clipboard_stamp_now()

    def _clipboard_receive_allowed(self, peer, token):
        if not self._book.group_payload_allowed(peer, {"type": clipboard_module.MESSAGE}):
            return False
        # The channel owns its lock here; taking the sender's lock would invert _send's order.
        if not isinstance(token, tuple) or len(token) != 3:
            return False
        began, stamp, generation = token
        owner = self._owner
        return (self._clipboard_options().get("receive_enabled", True)
                and generation == self._clipboard_generations.get(peer, 0)
                and self._local_clipboard_stamp() == stamp
                and owner is not None and owner.expects_clipboard(peer, began))

    def _received_clipboard_bundle(self, peer, bundle, token):
        if not self._clipboard_receive_allowed(peer, token):
            return False
        marker = {"type": "clipboard_bundle", "bundle": bundle, "_clipboard_peer": peer, "_clipboard_token": token}
        wrote = False
        for attempt in range(3):
            if attempt:
                time.sleep(0.05)
            if not self._clipboard_receive_allowed(peer, token):
                break
            try:
                wrote = clipboard_module.apply_bundle(
                    self._clipboard_module(), bundle, expected_stamp=token[1],
                    allowed=lambda: self._clipboard_receive_allowed(peer, token),
                )
            except Exception:
                if attempt == 2:
                    LOGGER.warning("Failed to apply the received clipboard")
            if wrote:
                break
        if not wrote:
            return False
        with self._lock:
            owner = self._owner
            if (not self._clipboard_options().get("receive_enabled", True)
                    or token[2] != self._clipboard_generations.get(peer, 0)
                    or owner is None or not owner.expects_clipboard(peer, token[0])):
                return False
            self._clipboard_stamp = getattr(self._clipboard_module(), "write_stamp", self._local_clipboard_stamp)()
            self._clipboard_written_stamp = self._clipboard_stamp
            marker["_clipboard_relay_stamp"] = self._clipboard_stamp
            actions = owner.clipboard_arrived(peer, token[0], marker)
            self._queue([action for action in actions if not isinstance(action, owner_module.SetClipboard)])
        self._report(actions)
        return bool(actions)

    def _clipboard_stamp_now(self):
        try:
            return getattr(self._clipboard_module(), "change_stamp", lambda: None)()
        except Exception:
            LOGGER.exception("Failed to read the local clipboard's change stamp")
            return None

    def _note_clipboard(self) -> bool:
        """Under the lock, before anything that may send the clipboard: whether it changed by this
        PC's own hand since this PC last sent or set it, which the owner needs to know (section 5)."""
        stamp = self._clipboard_stamp_now()
        if stamp is not None and stamp != self._clipboard_stamp:
            self._clipboard_stamp = stamp
            self._clipboard_channel.forget()
            self._owner.clipboard_changed()
            return True
        return False

    def _clipboard_relay_current(self, relay, stamp):
        if relay is None:
            return True
        token = relay.get("_clipboard_token")
        return (relay.get("_clipboard_relay_stamp") == stamp and isinstance(token, tuple) and len(token) == 3
                and self._clipboard_generations.get(relay.get("_clipboard_peer"), 0) == token[2])

    def clipboard_settings_changed(self, send_enabled: Optional[bool] = None) -> int:
        """Advance the clipboard send epoch and flush queued outgoing clipboard frames on live toggle (PR #81)."""
        if send_enabled is None:
            send_enabled = bool(self._clipboard_options().get("send_enabled", True))
        else:
            send_enabled = bool(send_enabled)
        with self._lock:
            epoch = (self._owner.clipboard_settings_changed(send_enabled=send_enabled)
                     if self._owner is not None else 0)
        if not send_enabled:
            self._clipboard_channel.forget()
            discard = getattr(self.links, "discard_clipboard", None)
            if callable(discard):
                discard()
        return epoch

    def _send_clipboard(self, peer: bytes, waiting, bundle=None, relay=None, generation=None, stamp=None,
                        epoch=None, *, last_attempt=False) -> Optional[bool]:
        if not self._book.group_payload_allowed(peer, {"type": clipboard_module.MESSAGE}, outgoing=True):
            self._clipboard_channel.note("blocked", "send", detail="pairing", peer=peer)
            return
        if epoch is not None and self._owner is not None and not self._owner.allows_clipboard(epoch):
            return None
        if not self._clipboard_options().get("send_enabled", True):
            self._clipboard_channel.note("blocked", "send", detail=N_("Sending clipboard is off."), peer=peer)
            return
        if generation is not None and (self._owner.on != peer or self._owner._visit_route != generation or
                                       (stamp is not None and self._clipboard_stamp_now() != stamp)):
            return False
        try:
            stamp = self._local_clipboard_stamp()
            if not self._clipboard_relay_current(relay, stamp):
                return
            caps = self.links.caps(peer)
            if bundle is None:
                bundle = clipboard_module.read_bundle(self._clipboard_module(), self._clipboard_options(),
                                                      legacy=clipboard_module.CAPABILITY not in caps)
            else:
                bundle = clipboard_module.normalise_bundle(bundle)
                if clipboard_module.CAPABILITY not in caps:
                    convert = getattr(self._clipboard_module(), "legacy_bundle", None)
                    if convert is not None:
                        bundle = convert(bundle)
            if self._local_clipboard_stamp() != stamp or not self._clipboard_relay_current(relay, stamp):
                return
        except Exception:
            LOGGER.exception("Failed to read the local clipboard for %s", self._name(peer))
            if last_attempt:
                self._clipboard_channel.note("error", "send", detail="read", peer=peer)
            return False
        if epoch is not None and self._owner is not None and not self._owner.allows_clipboard(epoch):
            return None
        if not self._clipboard_options().get("send_enabled", True):
            return None
        if generation is not None and (self._owner.on != peer or self._owner._visit_route != generation or
                                       (stamp is not None and self._clipboard_stamp_now() != stamp)):
            return False
        with self._clip_lock:
            if self._clip_wait.get(peer) is not waiting:
                return
        if not bundle.get("blocked") and bundle.get("files"):
            if self._clipboard_files is not None:
                self._call(self._clipboard_files, peer, bundle["files"])
            return True
        if bundle.get("blocked"):
            self._clipboard_channel.note("blocked", "send", detail=bundle["reason"], peer=peer)
            return None
        if not bundle.get("representations"):
            return None
        sent = self._clipboard_channel.send(peer, bundle, caps)
        if not sent and self._clipboard_channel.status()["state"] == "blocked":
            return None
        if sent and clipboard_module.CAPABILITY in caps:
            return self._clipboard_channel.wait(peer)
        return sent

    def _set_clipboard(self, message: dict) -> bool:
        if not self._clipboard_options().get("receive_enabled", True):
            return False
        token = peer = None
        if message.get("type") == "clipboard_bundle":
            token = message.get("_clipboard_token")
            peer = message.get("_clipboard_peer")
            if token is not None and (self._local_clipboard_stamp() != token[1]
                                      or self._clipboard_generations.get(peer, 0) != token[2]):
                return False
            bundle = message.get("bundle")
        else:
            bundle = clipboard_module.legacy_bundle(message)
        if bundle is None or not bundle.get("representations"):
            return False
        clipboard = self._clipboard_module()
        started_stamp = self._local_clipboard_stamp()
        def allowed():
            return (self._clipboard_options().get("receive_enabled", True)
                    and (token is None or (
                        self._clipboard_generations.get(peer, 0) == token[2]
                        and self._book.group_payload_allowed(peer, {"type": clipboard_module.MESSAGE}))))
        for attempt in range(3):
            if attempt:
                time.sleep(0.05)
                if started_stamp is None or self._local_clipboard_stamp() != started_stamp:
                    break
            try:
                written = clipboard_module.apply_bundle(clipboard, bundle, expected_stamp=started_stamp, allowed=allowed)
            except Exception:
                written = False
                if attempt == 2:
                    LOGGER.exception("Failed to set the local clipboard")
            if written:
                stamp = getattr(clipboard, "write_stamp", self._local_clipboard_stamp)()
                with self._lock:
                    self._clipboard_stamp = self._clipboard_written_stamp = stamp
                return True
        self._clipboard_channel.note("error", "receive", detail=N_("Clipboard could not be applied."))
        with self._lock:
            self._owner.clipboard_changed()
        return False

    # -- what the owner reports ---------------------------------------------

    def _moved(self, moved: owner_module.Moved) -> None:
        current = lambda: self._arrival_current(moved.route)
        if moved.to is not None:
            if moved.why == "switch":
                LOGGER.info("crossing start method=peer_request edge=%s",
                            moved.edge if moved.edge in return_edge.EDGES else "none")
            LOGGER.info("crossing result=%s reason=%s edge=%s",
                        "accepted" if moved.why == "switch" else "pending",
                        "acknowledged" if moved.why == "switch" else "take_sent",
                        moved.edge if moved.edge in return_edge.EDGES else "none")
        else:
            why = moved.why if moved.why in (*owner_module.REFUSALS, "refused", "no_answer", "link_lost", "asked",
                                           "switch", "shared_focus", "taken_over", "split_unsupported",
                                           "display_peer_unsupported", "buffer_overflow") else "unknown"
            LOGGER.info("crossing return result=%s reason=%s edge=%s",
                        "returned" if why in ("asked", "switch", "shared_focus", "link_lost", "taken_over") else "refused",
                        why, moved.edge if moved.edge in return_edge.EDGES else "none")
        if (getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and moved.to in getattr(self, "_reverse_peers", ())
                and (self.owner != moved.to or not self.links.up(moved.to))):
            return
        if self._pending_windows_key is not None:
            # A buffered modifier belongs to the old owner; its press never reached either app.
            self._intent_windows_up.add(self._pending_windows_key)
            self._pending_windows_key = None
        native_files = getattr(self, "file_drag", None)
        if native_files is not None and moved.to is None:
            native_files.service.source_home()
        taps = getattr(self, "_escape_taps", None)
        if taps is not None:
            taps.reset()
        notify_audio = getattr(self, "_notify_audio_focus", None)
        if callable(notify_audio):
            notify_audio(moved.to)
        else:
            service = getattr(self, "audio_service", None)
            handler = getattr(service, "on_focus_changed", None)
            if callable(handler):
                self._call(handler, protocol.id_text(moved.to) if moved.to is not None else None)
        follow_caps = getattr(self, "_follow_caps_case", None)
        if moved.to is not None:
            self._last_on = protocol.id_text(moved.to)
            if self._pin_point is None and self._owner.sends("mouse"):
                current = self._desktop_module().cursor_position()
                setting = getattr(self, "_setting", None)
                park_on_leave = return_edge.normalise_centre_pointer_on_leave(
                    setting("centre_pointer_on_leave", return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT)
                    if callable(setting) else return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT
                )
                if park_on_leave:
                    parked = return_edge.leave_park_position(self._cached_monitors(), current)
                    self._pin_point = parked if parked is not None else current
                    self._warp_to_pin()
                    self._sync_pointer_position(self._pin_point)
                else:
                    self._pin_point = current
                self._waiting_for_interior_motion = (moved.edge in return_edge.EDGES and not park_on_leave
                                                       and self._sees_free_pointer())
            LOGGER.info("input is on %s%s", self._name(moved.to), _at_edge(moved.edge))
            if callable(follow_caps):
                follow_caps(moved.to)
            self._report_redirecting(True)
            notify_away = getattr(self, "capture_away_notify", None)
            if callable(notify_away):
                self._call(notify_away, True)
            return
        if callable(follow_caps):
            follow_caps(None)
        self._ignore_gate.reset()
        local_screens = getattr(self, "_local_screens", None)
        if local_screens is not None:
            local_screens.reset()
        # A fresh set of models, not a reset one: a model disarms itself at breakthrough so a burst
        # of deltas still in flight cannot cross twice, and nothing else re-arms it.
        with self._lock:
            self._pin_point = None
            self._arm_locked()
            if moved.edge in return_edge.EDGES:
                # Landed by a crossing: the push that brought it here does not carry on through a zone.
                self._waiting_for_interior_motion = self._sees_free_pointer()
                for _peer, model in self._models:
                    model.start_grace()
        landed = None
        placed_before_show = False
        try:
            if moved.edge in return_edge.EDGES and isinstance(moved.offset, (int, float)):
                place_edge = getattr(self, "_place_edge_arrival", None)
                if callable(place_edge):
                    landed = place_edge(moved.edge, moved.offset, moved.display, moved.side)
                    placed_before_show = True
            elif moved.why in ("asked", "switch"):
                place_shortcut = getattr(self, "_place_shortcut_arrival", None)
                if callable(place_shortcut):
                    landed = place_shortcut(moved.display)
                    placed_before_show = True
            if landed is not None and self._pointer_in_interior(self._cached_monitors(), landed):
                self._waiting_for_interior_motion = False
        finally:
            self._landing_in_progress = False
        LOGGER.info("input returned to this PC (%s)%s", moved.why, _at_edge(moved.edge))
        self._report_redirecting(False)
        notify_away = getattr(self, "capture_away_notify", None)
        if callable(notify_away):
            self._call(notify_away, False)
        from core.link_trace import dump_peer
        dump_peer(moved.left, moved.why)
        if moved.edge in return_edge.EDGES and isinstance(moved.offset, (int, float)):
            if placed_before_show:
                if landed is not None:
                    self._report_arrival(moved.edge, landed[0], landed[1], peer=moved.left, current=current)
            else:
                self._land(moved.edge, moved.offset, moved.display, moved.side, peer=moved.left, current=current)
        elif moved.why in ("asked", "switch"):
            if placed_before_show:
                if landed is not None:
                    self._report_arrival(None, landed[0], landed[1], peer=moved.left, current=current)
                else:
                    self._report_arrival(None, peer=moved.left, current=current)
            else:
                land_shortcut = getattr(self, "_land_shortcut", None)
                if callable(land_shortcut):
                    land_shortcut(moved.display, peer=moved.left, current=current)
                else:
                    self._report_arrival(None, peer=moved.left, current=current)
        elif moved.why == "shared_focus":
            self._report_arrival(None, peer=moved.left, current=current)
        else:
            other = ""
            if isinstance(moved.other, bytes) and moved.other != self._own_id:
                other = peerlist.label_for(self._entries, peer_id=protocol.id_text(moved.other))
            reason = peerlist.refusal_text("desktop_switch" if moved.desktop_switch else moved.why,
                                           self._name(moved.left), other)
            if moved.why == "taken_over":
                reason = tr("{other} took over {name}").format(
                    other=other or tr('Another computer'), name=self._name(moved.left))
            if reason is None:
                reason = tr(HOME_REASONS.get(moved.why, N_("{name} returned the input"))).format(
                    name=self._name(moved.left))
            self._alert(reason)

    @staticmethod
    def _pointer_in_interior(monitors, pointer) -> bool:
        inset = return_edge.ARRIVAL_GRACE_PX
        x, y = pointer
        for rect in monitors:
            ix = min(inset, max(0, (rect.width - 1) // 2))
            iy = min(inset, max(0, (rect.height - 1) // 2))
            if rect.x + ix <= x <= rect.right - ix and rect.y + iy <= y <= rect.bottom - iy:
                return True
        return False

    def _sees_free_pointer(self) -> bool:
        return callable(getattr(self, "sync_pointer_position", None))

    def _sync_pointer_position(self, point) -> None:
        sync = getattr(self, "sync_pointer_position", None)
        if callable(sync):
            self._call(sync, point)

    def _place_edge_arrival(self, edge: str, offset: float, display=None, side=None):
        """Place the cursor at the returned edge and sync capture tracking before unhiding it."""
        try:
            desktop = self._desktop_module()
            display_map = getattr(desktop, "display_map", lambda: {})()
            setting = getattr(self, "_setting", None)
            centering = return_edge.normalise_cursor_centering(
                setting("cursor_centering", return_edge.CURSOR_CENTERING_DEFAULT)
                if callable(setting) else return_edge.CURSOR_CENTERING_DEFAULT
            )
            if callable(setting):
                centering = screen_options.landing_mode(setting(screen_options.LANDING, {}), display, centering)
            x, y = return_edge.arrival_position(self._cached_monitors(), edge, offset,
                                                display, side, display_map, centering=centering)
            desktop.set_cursor_position(x, y)
            self._sync_pointer_position((x, y))
        except Exception:
            LOGGER.exception("Could not place the pointer at the %s edge on arrival", edge)
            return None
        return x, y

    def _place_shortcut_arrival(self, display=None):
        """Place the cursor on a shortcut return when centering applies, and sync capture tracking."""
        overrides = self._setting(screen_options.LANDING, {})
        if display is None and overrides:
            display = self._display_under_pointer()
        centering = return_edge.normalise_cursor_centering(
            self._setting("cursor_centering", return_edge.CURSOR_CENTERING_DEFAULT)
        )
        centering = screen_options.landing_mode(overrides, display, centering)
        if return_edge.should_centre_arrival(centering, via_edge=False):
            try:
                desktop = self._desktop_module()
                display_map = getattr(desktop, "display_map", lambda: {})()
                point = return_edge.shortcut_arrival_position(
                    self._cached_monitors(), desktop.cursor_position(),
                    centering=centering, display=display, display_map=display_map,
                )
                if point is not None:
                    desktop.set_cursor_position(*point)
                    self._sync_pointer_position(point)
                    return point
            except Exception:
                LOGGER.exception("Could not centre the pointer on shortcut return")
        return None

    def _display_under_pointer(self):
        try:
            desktop = self._desktop_module()
            x, y = desktop.cursor_position()
            return next((key for key, rect in getattr(desktop, "display_map", dict)().items()
                         if rect.x <= x <= rect.right and rect.y <= y <= rect.bottom), None)
        except Exception:
            LOGGER.debug("Could not tell which screen the pointer is on", exc_info=True)
            return None

    def _notify_audio_focus(self, peer: Optional[bytes]) -> None:
        service = getattr(self, "audio_service", None)
        handler = getattr(service, "on_focus_changed", None)
        if callable(handler):
            self._call(handler, protocol.id_text(peer) if peer is not None else None)

    def _arrival_current(self, route):
        with self._lock:
            return route is not None and self._owner.on is None and self._owner.route == route

    def _land(self, edge: str, offset: float, display=None, side=None, *, peer=None, current=None) -> None:
        """The peer pushed the pointer back through its zone: land it on the edge of this PC it comes
        back to, or at the destination monitor's centre when cursor_centering is 'always'."""
        point = self._place_edge_arrival(edge, offset, display, side)
        if point is None:
            return
        self._report_arrival(edge, point[0], point[1], peer=peer, current=current)

    def _land_shortcut(self, display=None, *, peer=None, current=None) -> None:
        """Land input returning by shortcut: keep current cursor unless cursor_centering applies."""
        point = self._place_shortcut_arrival(display)
        if point is not None:
            self._report_arrival(None, point[0], point[1], peer=peer, current=current)
            return
        self._report_arrival(None, peer=peer, current=current)

    def _report_arrival(self, edge, x=None, y=None, *, peer=None, current=None) -> None:
        peer_callback = getattr(self, '_arrival_peer_callback', None)
        if self._arrival_callback is None and peer_callback is None:
            return
        try:
            if x is None:
                x, y = self._desktop_module().cursor_position()
            if peer_callback is not None:
                if current is not None and current():
                    peer_callback(peer, edge, x, y, current)
            else:
                self._arrival_callback(edge, x, y)
        except Exception:
            LOGGER.exception("Arrival callback failed")

    def _follow_caps_case(self, peer: Optional[bytes]) -> None:
        """Tells the capture whether the machine currently receiving keyboard input types letters in
        the case they arrive in. Only then do this machine's letters follow the Caps Lock presses
        it sends on; under mouse-only split routing or towards any other peer they keep this
        machine's own lock."""
        owner = self._owner
        sends_keyboard = owner is not None and peer is not None and owner.sends("keyboard")
        caps_fn = getattr(getattr(self, "links", None), "caps", None)
        self._caps_case = bool(sends_keyboard and callable(caps_fn) and protocol.CAPS_CASE_CAPABILITY in caps_fn(peer))
        callback = getattr(self, "caps_case", None)
        if callback is not None:
            self._call(callback, self._caps_case)

    def _report_redirecting(self, value: bool) -> None:
        if not value and self._display_peer_source is not None:
            self._recover_display_peer()
        if value == self._reported_redirecting:
            return
        self._reported_redirecting = value
        rearm = getattr(self, "rearm_hooks", None)
        if rearm is not None:
            self._call(rearm, value, self.input_mode)
        detector = self._shake_detector
        if detector is not None:
            if value:
                now = self._clock()
                detector.arm(now)
                detector.held(now, bool(self._buttons_held or self._keys_down))
            else:
                detector.disarm()
        if self._redirect_callback is not None:
            self._call(self._redirect_callback, value)

    def _unreachable(self, action: owner_module.Unreachable) -> None:
        from core.link_trace import dump_peer
        dump_peer(action.peer, action.why)
        why = "not_allowed" if action.why == "unreachable" and self._accepts.get(action.peer) is False else action.why
        safe_why = why if why in (*owner_module.REFUSALS, "refused", "no_answer", "link_lost", "unreachable") else "unknown"
        if safe_why == "unreachable" and not self.links.up(action.peer):
            kind = self._link_failure_kind(action.peer) if hasattr(self, "_link_failure_kind") else "unknown"
            LOGGER.info("crossing result=refused reason=unreachable link=%s", kind)
        else:
            LOGGER.info("crossing result=refused reason=%s", safe_why)
        name = self._name(action.peer)
        if action.why == "unreachable" and not self.links.up(action.peer):
            if not self.wake(action.peer):
                self._alert(tr("Cannot switch — {status}").format(status=self._status_of(action.peer)))
            return
        if action.why == "unreachable" and self._accepts.get(action.peer) is False:
            self._alert(tr("Cannot switch — {reason}").format(reason=tr(HOME_REASONS["not_allowed"]).format(name=name)))
            return
        other = ""
        if isinstance(action.other, bytes) and action.other != self._own_id:
            other = peerlist.label_for(self._entries, peer_id=protocol.id_text(action.other))
        reason = peerlist.refusal_text(action.why, name, other)
        if reason is None:
            reason = tr("Cannot switch — {name} could not be reached").format(name=name)
        self._alert(reason)

    def _learn_hardware(self, peer: bytes) -> None:
        """A peer's hardware address, read from the ARP table while the entry is fresh, for the wake-up
        a later switch may need. Only when the peer did not say its own in its `welcome`."""
        entry = self._peers.get(peer) or {}
        if entry.get("port") == 0 or entry.get("hw") or not entry.get("host"):
            return
        try:
            address = self._mac_lookup(entry["host"])
        except Exception:
            LOGGER.exception("hardware address lookup failed")
            return
        if address and self.hw_learned is not None:
            LOGGER.info("learned the hardware address of %s from the ARP table", self._name(peer))
            self._call(self.hw_learned, peer, address)

    # -- waking -------------------------------------------------------------

    def wake(self, peer: Optional[bytes] = None) -> bool:
        """Sends a peer a wake-on-LAN packet and waits up to a minute for its link. Nothing is
        queued: the person switches again once it is up. False when there is no address to wake,
        the peer answered and refused (it is awake; waking it would hide why), or a wake is
        already in flight."""
        peer = peer or self.shortcut_target()
        entry = self._peers.get(peer) if peer is not None else None
        address = (entry or {}).get("hw") or ""
        if (entry or {}).get("port") == 0 or not address or self.links.up(peer) or self.links.refused(peer):
            return False
        with self._wake_lock:
            if peer in self._waking:
                return True
            self._waking.add(peer)
        self._report_status()
        threading.Thread(target=self._wake_worker, args=(peer, address, entry), name="Beamer-wake", daemon=True).start()
        return True

    def _wake_worker(self, peer, address, entry) -> None:
        name = self._name(peer)
        started = self._clock()
        try:
            try:
                self._wake_sender(address, entry.get("host") or None)
            except (OSError, ValueError) as exc:
                LOGGER.warning("wake-on-LAN packet not sent: %s", exc)
                self._alert(tr("Could not send the wake-up packet"))
                return
            LOGGER.info("sent wake-on-LAN to %s", name)
            self._alert(tr(WAKING_STATUS).format(name=name))
            while not self._stop_event.wait(WAKE_POLL_SECONDS):
                if self.links.up(peer):
                    LOGGER.info("%s woke and connected", name)
                    self._alert(tr("{name} is awake — switch again to send input").format(name=name))
                    return
                if self._clock() - started >= wol.WAKE_WINDOW_SECONDS:
                    break
            if not self._stop_event.is_set():
                LOGGER.warning("%s did not answer within %.0fs of the wake-on-LAN packet", name, wol.WAKE_WINDOW_SECONDS)
                self._alert(tr(NOT_WOKEN_STATUS).format(name=name))
        finally:
            with self._wake_lock:
                self._waking.discard(peer)
            self._report_status()

    # -- plumbing -----------------------------------------------------------

    def _tick_worker(self) -> None:
        last_tick = self._clock()
        while not self._stop_event.is_set():
            with self._lock:
                # Decisions queue their wake under this lock, so clearing before reading the
                # deadlines cannot erase a change made between scheduling and waiting.
                self._tick_event.clear()
                now = self._clock()
                owner = self._owner
                due = self._followed_at + 1.0 if owner is not None else now + 1.0
                cadence_due = None
                if owner is not None:
                    deadline = owner.deadline()
                    if deadline is not None:
                        due = min(due, deadline)
                if ((owner is not None and owner.away) or self._headless_runtime is not None
                        or self.headless_service is not None):
                    cadence_due = last_tick + TICK_SECONDS
                    due = min(due, cadence_due)
                timeout = max(0.0, due - now)
            if self._stop_event.is_set():
                break
            if self._tick_event.wait(timeout) and self._clock() < due:
                continue
            if self._stop_event.is_set():
                break
            self.tick()
            last_tick = self._clock()
            # A fixed rate: a wake that came late or a long tick shortens the next wait rather
            # than moving every later tick, which would lose a tick in each few at 10 Hz.
            if cadence_due is not None and cadence_due <= last_tick < cadence_due + TICK_SECONDS:
                last_tick = cadence_due

    def tick(self) -> None:
        """What happens as time passes: the owner's waits and left-out peers, the zones following who
        can be reached, and following a peer's beacon to a new address."""
        runtime = self._headless_runtime
        if runtime is not None and self.headless_service is None:
            try:
                route = (self._headless_pending or {}).get("route") or self._headless_route
                peer = protocol.read_id(route.get("zone", {}).get("peer")) if isinstance(route, dict) else None
                link = self.links._link(peer) if peer is not None else None
                locked = link is not None and getattr(link, "peer_locked", False)
                if peer is not None and (link is None or not link.live() or locked):
                    self._headless_emergency("peer_locked" if locked else "link_lost", peer=peer)
                else:
                    runtime.tick()
            except Exception:
                LOGGER.exception("Headless viewer tick failed")
                self._headless_emergency("viewer_tick_failed")
        owner = self._owner
        if owner is None:
            return
        with self._lock:
            self._refresh_display_peers()
            actions = owner.tick()
            if owner.away and not getattr(self, "_exclusively_driven", self.driven)() and self._note_clipboard():
                actions += owner.clipboard_pending()
            self._queue(actions)
            if frozenset(owner.reach_for(None)) != self._armed_for:
                # A peer began to accept this PC's input, or one left out after a failed hand-over
                # has had its three seconds: the zones that lead to it are live or dead now.
                self._arm_locked()
        self._report(actions)
        now = self._clock()
        if now - self._followed_at >= 1.0:
            self._followed_at = now
            refresh_foreground = getattr(self, "refresh_foreground_app", None)
            if callable(refresh_foreground):
                refresh_foreground()
            self.links.follow(self.machines())

    def refresh_foreground_app(self) -> None:
        """Sample the foreground app off the hook thread when crossing_excluded_apps is configured (#76)."""
        if getattr(self, "_foreground_app_pushed", False):
            return
        excluded = self._setting("crossing_excluded_apps", ()) or ()
        if not excluded:
            self._foreground_app = None
            return
        try:
            desktop = self._desktop_module()
            reader = getattr(desktop, "foreground_app_ids", None)
            if callable(reader):
                self._foreground_app = reader() or None
            else:
                name_reader = getattr(desktop, "foreground_app", None)
                self._foreground_app = name_reader() if callable(name_reader) else None
        except Exception:
            LOGGER.debug("Could not sample foreground application for crossing exclusions", exc_info=True)

    def _arm_locked(self) -> None:
        """A fresh set of zone models, for the peers this PC can send to now (never the one its input
        is on: that peer's own zones lead on from there)."""
        owner = self._owner
        self._pressure_model = None
        self._inactive_edges = []
        if owner is None:
            self._models = []
            return
        allowed = set(owner.reach_for(None))
        self._armed_for = frozenset(allowed)
        try:
            previous = self._models
            self._models = receiver.zone_models(
                self._zone_list, self._entries, allowed, self._resistance(), None,
                seam_distance=self._crossing_distance,
                holds=self._held_regions,
            )
            return_edge.keep_grace(previous, self._models)
            # Explanations only. Inactive edges must never reserve a seam or capture input.
            self._inactive_edges = receiver.zone_models(
                self._zone_list, self._entries, self._peers.keys() - allowed, self._resistance(),
                holds=self._held_regions)
        except Exception:
            LOGGER.exception("Could not arm the zones")
            self._models = []

    def _status_of(self, peer) -> str:
        entry = self._peers.get(peer) or {}
        return self._statuses.get(self.links.key_of(entry)) or NOT_CONNECTED_STATUS

    def _name(self, peer) -> str:
        """What this PC's statuses and alerts call a machine: its label, so two of one name are told apart."""
        return peerlist.label_for(self._entries, peer_id=protocol.id_text(peer)) or tr('The other computer')

    def _alert(self, message: str) -> None:
        if self.on_alert is None:
            return
        try:
            self.on_alert("Beamer", message)
        except Exception:
            LOGGER.exception("Alert callback failed")

    @staticmethod
    def _call(callback, *args) -> None:
        try:
            callback(*args)
        except Exception:
            LOGGER.exception("A callback failed")

    def _modifier_crossing_held(self):
        if (not feature_flags.MODIFIER_CROSSING_ENABLED or self.redirecting or self.driven()
                or not getattr(self, "modifier_crossing_supported", True)):
            return False
        required = self._setting("crossing_modifier", "")
        held = {PHYSICAL.get(name, name) for name in self._jump_modifiers}
        return not crossing_gate.allows(required, held)

    def _setting(self, name, fallback):
        lock = getattr(self, "_config_lock", None)
        if lock is not None:
            with lock:
                config = getattr(self, "_config", None)
        else:
            config = getattr(self, "_config", None)
        if config is None:
            return fallback
        value = getattr(config, name, fallback)
        return fallback if value is None else value

    def _crossing_distance(self, source, peer, target):
        return crossing_resistance.distance(self._setting("crossing_resistance", {}), source,
                                            peer, target, self._resistance())

    def _resistance(self) -> int:
        """How hard this PC's own way out pushes back: this PC's setting, and what every peer is
        told to use at its zones while this PC's input is on it."""
        return int(self._setting("crossing_resistance_px", return_edge.DEFAULT_RESISTANCE_PX))

    def _warp_to_pin(self) -> None:
        """Put the pointer back where it was when input left. Measured: SetCursorPos produces no raw
        input at all -- a deliberate 137-pixel warp in a quiet window produced no WM_INPUT -- so the
        pin cannot feed itself back as movement nobody made."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            pin, owner = self._pin_point, self._owner
            if pin is None or owner is None:
                return
            route = owner.route
        finally:
            self._lock.release()

        def place_if_current(place):
            # The hook must not wait for an owner transaction. A native recovery retry can also
            # outlive this visit, so validate and place together before a return can land.
            if not self._lock.acquire(blocking=False):
                return None
            try:
                if self._owner is owner and owner.route == route and self._pin_point == pin:
                    return place()
                return None
            finally:
                self._lock.release()

        try:
            desktop = self._desktop_module()
            guarded = getattr(desktop, "set_cursor_position_with_callback", None)
            if callable(guarded):
                guarded(*pin, None, place_if_current=place_if_current)
            else:
                place_if_current(lambda: desktop.set_cursor_position(*pin))
        except Exception:
            LOGGER.exception("Could not hold the pointer while a peer has input")

    def _cached_monitors(self):
        now = self._clock()
        if self._monitors is None or now - self._monitors_at > MONITORS_MAX_AGE_SECONDS:
            desktop = self._desktop_module()
            self._monitors = desktop.monitors()
            # The keys the map's display-scoped zones name, read with the monitors they describe.
            reader = getattr(desktop, "display_map", None)
            self._display_map = reader() if callable(reader) else {}
            self._monitors_at = now
        return self._monitors

    def _cached_display_map(self):
        self._cached_monitors()
        return self._display_map

    def _desktop_module(self):
        if self._desktop is not None:
            return self._desktop
        import platform_parts

        return platform_parts.desktop

    def _clipboard_module(self):
        if self._clipboard is not None:
            return self._clipboard
        import platform_parts

        return platform_parts.clipboard

    def _notify_pressure(self, edge, pressure, crossed, part=None) -> None:
        if self._pressure_callback is None:
            return
        try:
            self._pressure_callback(edge, pressure, crossed, part)
        except Exception:
            LOGGER.exception("Pressure callback failed")


class LinkSet:
    """One core.link.OutboundLink for each peer entry this PC dials, keyed by the entry's token and
    found by peer id once up. What
    `LinkSender` asks of its links, and what each tells it back."""

    REFUSALS = ("older", "newer", "wrong_id", "unauthenticated", "different", "forgotten")

    def __init__(self, sender: "LinkSender", is_local=is_this_machine, link_class=None) -> None:
        self._sender = sender
        self._is_local = is_local
        self._link_class = link_class or _outbound_link()
        self._links: dict = {}          # token: OutboundLink
        self._by_peer: dict = {}        # peer id: OutboundLink, while up
        self._ending_peers: dict = {}   # peer id: count of down reports in flight for a resumable end
        self._down_logged: dict = {}    # token: the last reason logged for its link being down
        self._targets: dict = {}        # token: last dial-relevant entry shape
        self._lock = threading.RLock()
        self._started = False

    def start(self) -> None:
        with self._lock:
            self._started = True
            links = list(self._links.values())
        for link in links:
            link.start()

    def stop(self) -> None:
        with self._lock:
            self._started = False
            links = list(self._links.values())
        for link in links:
            link.stop()

    def key_of(self, entry: dict):
        return entry.get("token")

    def sync(self, entries: list) -> None:
        """Dials exactly the entries made by pairing whose address is not this PC's; an entry gone or
        turned local is stopped. The link itself ends and waits when `send` is off."""
        wanted = {
            entry["token"]: entry for entry in entries
            if entry.get("port") != 0 and protocol.linkable(entry) and not self._is_local(entry.get("host") or "")
        }
        with self._lock:
            gone = [token for token in self._links if token not in wanted]
            added = [token for token in wanted if token not in self._links]
            stale = [self._links.pop(token) for token in gone]
            for token in gone:
                self._down_logged.pop(token, None)
                self._targets.pop(token, None)
            woken = []
            for token, entry in wanted.items():
                target = (entry.get("host"), entry.get("port"), entry.get("id"),
                          entry.get("send") is True, entry.get("in_use", True) is True,
                          entry.get("dormant") is True, entry.get("group_id"))
                previous = self._targets.get(token)
                self._targets[token] = target
                if token not in added and previous is not None and previous != target:
                    existing = self._links.get(token)
                    if existing is not None and not existing.live():
                        woken.append(existing)
            downed = []
            for link in stale:
                # stop(wait=False) mutes the link's own down report, so the owner is told here.
                peer = protocol.read_id(link.peer_id)
                if peer is not None and self._by_peer.get(peer) is link:
                    del self._by_peer[peer]
                    downed.append(peer)
            fresh = []
            hooks = {"hardware": self._sender._hardware} if self._sender._hardware is not None else {}
            if getattr(self._sender, 'portal_peek_service', None) is not None:
                hooks['portal_peek_service'] = self._sender.portal_peek_service
            if getattr(self._sender, 'app_beam_service', None) is not None:
                hooks['app_beam_service'] = self._sender.app_beam_service
            if getattr(self._sender, 'screen_view_service', None) is not None:
                hooks['screen_view_service'] = self._sender.screen_view_service
            if getattr(self._sender, 'screen_stream_service', None) is not None:
                hooks['screen_stream_service'] = self._sender.screen_stream_service
            if getattr(self._sender, "audio_service", None) is not None:
                hooks["audio_service"] = self._sender.audio_service
            if getattr(self._sender, "headless_service", None) is not None:
                hooks["headless_service"] = self._sender.headless_service
            if getattr(self._sender, "video_service", None) is not None:
                hooks["video_service"] = self._sender.video_service
            if self._sender.beam_endpoint is not None:
                hooks['beam_endpoint'] = self._sender.beam_endpoint
            if hasattr(self._sender, "expects_clipboard"):
                hooks["large"] = self._sender.expects_clipboard
            if getattr(self._sender, "key_route_changed", None) is not None:
                hooks["key_route_changed"] = self._sender.key_route_changed
            for token in added:
                link = self._link_class(
                    token, self._sender._book, self._sender._identity,
                    state=self._state, up=self._up, message=self._message, **hooks,
                )
                self._links[token] = link
                fresh.append(link)
            started = self._started
        for link in stale:
            # Often the window's thread, which must not wait out a link that is in a 3 second connect.
            link.stop(wait=False)
        for peer in downed:
            self._sender.on_link(peer, False)
        if started:
            for link in fresh:
                link.start()
            for link in woken:
                link.refresh()

    def key_route_links(self):
        with self._lock:
            return tuple(self._links.values())

    def _link(self, peer):
        with self._lock:
            link = self._by_peer.get(peer)
        if link is not None:
            return link
        responder = getattr(self._sender, "reverse_responder", None)
        if not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or responder is None:
            return None
        return responder.reverse_link(peer)

    def up(self, peer) -> bool:
        link = self._link(peer)
        return link is not None and link.live()

    live = up

    def ending(self, peer) -> bool:
        """A peer's link that has closed and not yet reported: its report may resume it."""
        with self._lock:
            if self._ending_peers.get(peer, 0) > 0:
                return True
        link = self._link(peer)
        if link is None or link.live():
            return False
        if getattr(link, "peer_platform", "") == "windows":
            return True
        return bool(getattr(self._sender, "network_resume_enabled", lambda: False)())

    def secure(self, peer) -> bool:
        """Whether the active link to `peer` is on the Windows secure desktop endpoint."""
        link = self._link(peer)
        return bool(link is not None and getattr(link, "_secure_endpoint", False))

    def refused(self, peer) -> bool:
        """The peer answered as a Beamer and refused this one: it is awake, and waking it would hide why."""
        link = self._link(peer)
        if link is None:
            entry = self._sender._peers.get(peer) or {}
            link = self._links.get(entry.get("token"))
        return link is not None and link.kind in self.REFUSALS

    def caps(self, peer) -> frozenset:
        link = self._link(peer)
        return link.caps if link is not None else frozenset()

    def post(self, peer, message) -> bool:
        link = self._link(peer)
        return link is not None and link.post(message)

    def send_input(self, peer, message) -> bool:
        link = self._link(peer)
        return link is not None and link.send_input(message)

    def close(self, peer, reason="The link went quiet") -> None:
        link = self._link(peer)
        if link is not None:
            link.drop(reason)

    def discard_clipboard(self, peer=None) -> None:
        """Flush queued outgoing clipboard frames on one or all outbound links (PR #81)."""
        with self._lock:
            targets = [self._by_peer.get(peer)] if peer is not None else list(self._links.values())
        for link in targets:
            discard = getattr(link, "discard_clipboard", None)
            if callable(discard):
                discard()

    def pending(self, peer) -> int:
        link = self._link(peer)
        return link.pending() if link is not None else 0

    def round_trip_ms(self, peer) -> Optional[int]:
        """The upper median of the last few trips, with the time the peer held each ACK taken off, or
        None when nothing fresh has been acknowledged."""
        link = self._link(peer)
        if link is None:
            return None
        trips = sorted(link.round_trips(ROUND_TRIP_MAX_AGE_SECONDS))
        return int(round(trips[len(trips) // 2] * 1000)) if trips else None

    def try_connection(self, entry, *, wake=False):
        with self._lock:
            link = self._links.get(entry["token"])
        return peerlist.try_connection(entry, link, wake=(
            lambda ident: self._sender.wake(protocol.read_id(ident))) if wake else None)

    def status(self, key) -> str:
        link = self._links.get(key)
        return link.status if link is not None else ""

    def kind(self, key) -> str:
        """What the link to the entry at `key` last reported (core.link's kinds), "" when none is dialled."""
        link = self._links.get(key)
        return link.kind if link is not None else ""

    def follow(self, machines: list) -> None:
        with self._lock:
            links = list(self._links.values())
        for link in links:
            link.follow(machines)

    def _state(self, link, up, text) -> None:
        # Why a link is down, once per reason as the Mac logs it: a PC whose dials all failed
        # left nothing in its log to say why (GitHub #73).
        if up:
            self._down_logged.pop(link.token, None)
        elif self._down_logged.get(link.token) != text:
            self._down_logged[link.token] = text
            try:
                label = peerlist.label_for(self._sender._book.peers(), token=link.token)
            except Exception:
                label = None
            kind_raw = getattr(link, "kind", None)
            allowed = ("connected", "removed", "off", "unreachable", "refused", "timeout", "stopped", "stalled",
                       "closed", "forgotten", "older", "newer", "not_beamer", "different", "unauthenticated",
                       "wrong_id", "unreadable", "blocked", "failed")
            LOGGER.info("outbound link state=down kind=%s", kind_raw if kind_raw in allowed else "unknown")
            LOGGER.warning(
                "link to %s: %s",
                label or tr("a paired computer"),
                text,
            )
        if not up:
            peer = protocol.read_id(link.peer_id)
            try:
                platform = (link.entry() or {}).get("platform") or getattr(link, "peer_platform", None)
            except Exception:
                platform = getattr(link, "peer_platform", None)
            kind = getattr(link, "kind", None)
            network_resume = bool(getattr(self._sender, "network_resume_enabled", lambda: False)())
            mode = owner_module.resume_mode_for(platform, kind, network_resume=network_resume)
            marked_ending = False
            with self._lock:
                held = peer is not None and self._by_peer.get(peer) is link
                if held:
                    del self._by_peer[peer]
                    if mode is not None:
                        self._ending_peers[peer] = self._ending_peers.get(peer, 0) + 1
                        marked_ending = True
            if held:
                try:
                    if mode == "desktop":
                        self._sender.on_link(peer, False, resume=True)
                    elif mode == "network":
                        self._sender.on_link(peer, False, resume="network")
                    else:
                        self._sender.on_link(peer, False)
                finally:
                    if marked_ending:
                        with self._lock:
                            remaining = self._ending_peers.get(peer, 0) - 1
                            if remaining > 0:
                                self._ending_peers[peer] = remaining
                            else:
                                self._ending_peers.pop(peer, None)
                if mode == "desktop" and getattr(link, "_secure_endpoint", False):
                    # Back on the ordinary desktop: dial its listener now, not after two seconds.
                    link.refresh()
                elif mode == "network":
                    redial_now = getattr(link, "redial_now", None)
                    if callable(redial_now):
                        redial_now(
                            duration=owner_module.NETWORK_RESUME_WAIT,
                            interval=owner_module.NETWORK_RESUME_REDIAL,
                        )
                    else:
                        link.refresh()
            elif peer is not None and getattr(self._sender, "resuming", lambda who: False)(peer):
                active_mode = getattr(self._sender, "resume_mode", lambda: "desktop")()
                if mode == "desktop" and active_mode in (None, "desktop"):
                    # That PC answered and closed again: its desktop is still switching (locking passes
                    # through the sign-in desktop). Dial again shortly; the owner's wait bounds the tries.
                    redial = threading.Timer(owner_module.RESUME_REDIAL,
                                             lambda: self._sender.resuming(peer) and link.refresh())
                    redial.daemon = True
                    redial.start()
                elif mode == "network" and active_mode == "network":
                    self._sender.resume_failed(peer, transient=True)
                    if getattr(self._sender, "resuming", lambda who: False)(peer):
                        redial_now = getattr(link, "redial_now", None)
                        if callable(redial_now):
                            redial_now(
                                duration=owner_module.NETWORK_RESUME_WAIT,
                                interval=owner_module.NETWORK_RESUME_REDIAL,
                            )
                else:
                    # A further failure of a link the owner was waiting on: nothing came back.
                    self._sender.resume_failed(peer)
        self._sender.on_status(link.token, up, text)

    def _up(self, link, fields) -> None:
        peer = fields["id"]
        with self._lock:
            if self._links.get(link.token) is not link:
                # Its machine was removed while the handshake finished: nothing would take it out again.
                return
            self._by_peer[peer] = link
        LOGGER.info("outbound link state=up accepts=%s", "true" if fields.get("accepts") else "false")
        self._sender.on_link(peer, True, fields["accepts"])
        with self._lock:
            removed = self._links.get(link.token) is not link
        if removed:
            # sync took the machine out after the check above and told the owner it was down before
            # this told it up: that True landed last, so the owner is told down again.
            self._sender.on_link(peer, False)
            return
        try:
            announcements = list(self._sender.announce(peer))
        except Exception:
            LOGGER.exception("announce failed")
            announcements = []
        for message in announcements:
            link.post(message)

    def _message(self, link, message) -> None:
        if message.get("type") == protocol.MSG_PING and protocol.read_ping(message) is not None:
            callback = getattr(self._sender, "response_time_callback", None)
            if callback is not None:
                callback()
        peer = protocol.read_id(link.peer_id)
        if message.get('type') == 'desk_power':
            research = getattr(self._sender, 'research', None)
            if research is not None and peer is not None:
                research.receive(peer, message, lambda: self._link(peer) is link and link.live())
            return
        if message.get("type") in (protocol.MSG_ACCEPT, key_routes.REFUSED) and peer is not None:
            self._sender.on_message(peer, message, getattr(message, "began_at", None), source=link)
            return
        if message.get("type") == protocol.MSG_CROSSING_HOLD_RESULT and self._link(peer) is not link:
            return
        if peer is not None:
            self._sender.on_message(peer, message, getattr(message, "began_at", None))


def _outbound_link():
    from core.secure_link import ServiceKeyLink

    return ServiceKeyLink


def _default_links(sender):
    return LinkSet(sender, sender._is_local)
