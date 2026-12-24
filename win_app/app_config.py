"""Configuration loading and saving for the Windows tray application.

The file is settings.json (WIRE.md section 1), migrated from 1.4.x's config.json on the first start
and never written back to it. `Config` is the flat view the window, the sender and the receiver have
always read: this PC's own settings, and the first desktop peer as the fields that used to be the Mac's
(`mac_host`, `auth_token`, `send_to_mac` and the rest). Crossing events use core.crossing_state;
the picture derives each peer's side and zones while ways retain the user's choices. Saving the
flat view cannot restore stale crossing state. Unrelated settings survive every save."""

import base64
import binascii
import copy
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from platform_parts import capture as capture_win
from beam_capture import validate_trigger
from core import crossing_gate as _crossing_gate, crossing_resistance, screen_options
from core import crossing_designs, effects, media_key_policy, effect_gallery
from core.app_version import read_app_version
from core.feature_panels import SETTING_ROWS
from core import custom_colours, colour_catalogue
from core.settings_catalogue import CONTROL_DEFAULTS, merged_crossing_controls
from core import desktop_shortcuts_wire
from core import clipboard as clipboard_core
from core import ignored
from core import peerlist
from core import feature_flags
from core import ways
from core import protocol
from core import receiver
from core import i18n
from core.i18n import N_, tr
from core import return_edge
from core import ways, crossing_state, virtual_desktops
from core import profiles
from core import profile_preferences
from core import audio_product
from core import input_mode_audit
from core import node_mode, node_storage
from core.desktop_context_wire import permissions as context_permissions
from core import feature_flags, desk_power
from core import portable_runtime
from core.portable_store import PortableStoreError
from core.pairing import local_address_towards
import tokens

LOGGER = logging.getLogger(__name__)
_PROFILE_LOAD_NOTES = {}
CROSSING_PLATFORM = "linux" if sys.platform.startswith("linux") else "pc"


def load_notes(path: Path) -> list:
    """Consume notices discovered while loading this file, without storing UI flags in it."""
    with SETTINGS_LOCK:
        return sorted(_PROFILE_LOAD_NOTES.pop(Path(path).resolve(), set()))


def _remember_profile_notes(path, notes):
    if "older_version" in notes:
        _PROFILE_LOAD_NOTES.setdefault(Path(path).resolve(), set()).add("older_version")

PROFILE_APP_VERSION = read_app_version()


# Today's two styles and five colours, then every crossing effect and colour pack in effects.py.
# Any colour goes with any style.
GLOW_STYLES = ("glow", "beam") + effects.EFFECT_IDS
GLOW_COLOURS = tuple(tokens.PALETTES) + effects.PACK_IDS
EDGES = ("left", "right", "top", "bottom")
CORNERS = ("top_left", "top_right", "bottom_left", "bottom_right")
METHODS = ("edge", "part", "corner", "shortcut")
TRIGGER_STYLES = ("double_tap", "hold")
# Any named key that is not a character can be the trigger, recorded by pressing it, as on the
# Mac: a modifier, a function key, a navigation key. Stored as its wire name, which is Mac-shaped --
# "cmd_r" is the right Ctrl key on this keyboard -- so every trigger saved before the recorder
# (eight fixed keys, 1.2 to 1.3.1) is still one. Which keys are left out, and which are loaded but
# never offered, are the capture's, in its own key codes.
TRIGGER_VKS = {
    name: vk for vk, name in capture_win.VK_TO_NAME.items() if vk not in capture_win.NOT_TRIGGER_VKS
}
TRIGGER_KEYS = {name: capture_win.VK_TITLES[vk] for name, vk in TRIGGER_VKS.items()}
UNRECORDABLE_TRIGGER_VKS = capture_win.UNRECORDABLE_TRIGGER_VKS
MODIFIER_STYLES = ("semantic", "positional", "mac_layout")


def palette_colours(colour: str) -> list | tuple:
    """The colours of a `glow_colour` id: one of today's palettes, else a crossing effect's pack.
    An unknown id is Signal's, as today's glow always drew it."""
    if colour in tokens.PALETTES:
        return tuple(tokens.PALETTES[colour])
    custom = custom_colours.palette(colour)
    if custom is not None:
        return custom
    found = effects.pack(colour) if colour in effects.PACK_IDS else None
    return tuple(found[1]) if found else tuple(tokens.PALETTES["signal"])


class ConfigError(Exception):
    pass


class SettingsFileError(ConfigError):
    """settings.json exists but this version cannot use it (another schema, a hand edit that broke
    it). Nothing is written over it."""


@dataclass
class Config:
    # Local capture authority must never follow another machine's Design settings.
    host: str
    port: int
    auth_token: str
    reconnect_interval_s: float = 2.0
    # The crossing settings that live here are how this PC's own edge looks: the
    # Mac configures the rest and tells this PC the return edge on every switch.
    edge_glow: bool = True
    glow_style: str = "glow"
    glow_colour: str = "colourful"
    shortcut_colour: str = "match"
    # A switch by the shortcut or a menu, not a crossing, plays an arrival around the pointer.
    shortcut_arrival: bool = True
    # What that plays: "match" for whatever the crossing style plays, else see effects.SWITCH_STYLES.
    shortcut_arrival_style: str = "match"
    # How long an effect takes to play through once the pointer crosses: see effects.LENGTHS.
    effect_length: str = CONTROL_DEFAULTS["effect_length"]
    effect_size: str = CONTROL_DEFAULTS["effect_size"]
    effect_pace: float = CONTROL_DEFAULTS["effect_pace"]
    effect_size_fraction: float = CONTROL_DEFAULTS["effect_size_fraction"]
    shake_animation: str = "standard"
    frame_rate: str = "display"
    surprise_style: bool = False
    surprise_style_pool: str = "all"
    surprise_styles: list = field(default_factory=list)
    surprise_colour: bool = False
    surprise_size: bool = False
    surprise_length: bool = False
    # Sparse per-crossing design overrides over the default above: see core/crossing_designs.py.
    crossing_designs: dict = field(default_factory=dict)
    style_favourites: dict = field(default_factory=lambda: {"crossing": [], "switch": []})
    # The Mac's name from the last pairing, for the window to say who this PC is paired with.
    paired_with: str = ""
    # Whether each machine may take the other's input. Two plain switches: the
    # receiver, and the outward link.
    allow_mac_to_drive: bool = True
    # Ask GitHub once a day whether a newer release is out; see updates.py.
    check_updates: bool = True
    files_receive: bool = True
    files_receive_peers: list[str] = field(default_factory=list)
    files_max_mib: int = 1024
    files_destination: str = ""
    clipboard_file_paste: bool = False
    clipboard_file_paste_max_mb: int = 50
    portal_peek_enabled: bool = False
    phone_zone: dict = field(default_factory=lambda: {
        "enabled": False, "screen_id": "primary", "position": "right", "size": "standard"
    })
    mobile_shortcuts: dict = field(default_factory=lambda: desktop_shortcuts_wire.document(None))
    pinned_portal: dict = field(default_factory=lambda: {
        "enabled": False, "receive_enabled": False, "peer_id": "", "screen_id": "primary",
        "position": "right", "size": "standard", "idle_opacity": 30
    })
    clipboard_send_enabled: bool = True
    clipboard_receive_enabled: bool = True
    clipboard_excluded_apps: list = field(default_factory=lambda: list(clipboard_core.DEFAULT_EXCLUSIONS))
    # Every address the window shows is hidden.
    hide_addresses: bool = False
    language: str = "auto"
    ui_font: str = "default"
    ui_text_size: str = "standard"
    # Same on all machines: the Crossing and Design pages kept in step with the Mac's, and the unix
    # seconds of the last change to that or to a shared value; see settings_sync.
    same_on_both: bool = False
    same_set_at: int = 0
    same_groups: list = field(default_factory=list)
    # The machine that made that last change, its id as base64: the larger id wins a tie.
    same_by: str = ""
    # Each shared value's own stamp, {key: [set_at, by]}, since 1.5.2; a key with none takes
    # same_set_at and same_by (settings_sync.held_stamps).
    same_stamps: dict = field(default_factory=dict)
    design_set_at: int = 0
    design_by: str = ""
    design_follow_peer: str = ""
    # How the Mac's pointer and scroll feel on this PC; see receiver.InputScale.
    pointer_speed: float = 1.0
    scroll_speed: float = 1.0
    reverse_scroll: bool = False
    cursor_concealment: bool = False
    send_to_mac: bool = True
    # How input leaves this PC: "shortcut" is this PC's own and is saved from here; the rest, with the
    # corner, the thirds, `mac_return_edge` and `arrangement_set_at`, are the first peer's ways as
    # loaded, never saved from here (set_ways writes each peer's).
    crossing_methods: list = field(default_factory=lambda: ["edge", "shortcut"])
    crossing_corner: str = "top_left"
    # "Part of the edge": the thirds of the edge to the Mac that cross, as return_edge.PARTS names them.
    crossing_edge_parts: list = field(default_factory=lambda: ["middle"])
    crossing_resistance_px: int = CONTROL_DEFAULTS["resistance_px"]
    crossing_modifier: str = ""
    headless_viewer_enabled: bool = False
    headless_session: dict = field(default_factory=dict)
    crossing_resistance: dict = field(default_factory=dict)
    screen_landing: dict = field(default_factory=dict)
    own_screens_resistance: bool = False
    own_screens_resistance_px: int = 120
    own_screens_drag_bypass: bool = True
    cursor_centering: str = CONTROL_DEFAULTS["cursor_centering"]
    centre_pointer_on_leave: bool = CONTROL_DEFAULTS["centre_pointer_on_leave"]
    crossing_excluded_apps: list = field(default_factory=lambda: list(CONTROL_DEFAULTS["crossing_excluded_apps"]))
    display_peers: dict = field(default_factory=dict)
    virtual_desktops: dict = field(default_factory=dict)
    shortcut_goes_to: str = "last"
    trigger_key: str = "cmd_r"
    trigger_style: str = "double_tap"
    double_tap_ms: int = 300
    # How this PC's Ctrl and Windows keys arrive on the Mac, the Mac's own two styles: Semantic
    # makes Ctrl+C Cmd+C there, Positional keeps each key where it sits.
    modifier_style: str = "semantic"
    # A push against the edge with a button held is a drag, not a crossing, as on the Mac.
    block_while_dragging: bool = True
    # A full-screen app in front holds this PC's edges. This PC's own choice, never shared.
    hold_full_screen: bool = CONTROL_DEFAULTS["hold_full_screen"]
    own_screens_hold_full_screen: bool = False
    # The tray icon, one key on all three apps (the Mac's is the menu bar item). This machine's own
    # choice, never shared.
    show_in_tray: bool = True
    tray_response_time: bool = CONTROL_DEFAULTS["tray_response_time"]
    sidebar_by_task: bool = CONTROL_DEFAULTS["sidebar_by_task"]
    # Only the machine in use shows a pointer: this PC's while it drives another, and after a driver
    # lets go of it until it moves (core/idle_pointer). This machine's own choice, never shared.
    hide_idle_pointer: bool = True
    # Linux on Wayland: a key combination bound through the desktop's GlobalShortcuts portal sends
    # input out while it is at home, where the double-tap cannot be seen. Off until chosen, since
    # turning it on asks the desktop's permission. This machine's own choice, never shared.
    home_shortcut: bool = False
    home_pill: bool = False
    escape_home: bool = False
    local_control_enabled: bool = True
    sync_keyboard_layout: bool = False
    media_policy: str = SETTING_ROWS["media-keys"]["default"]
    home_chord: str = "ctrl+alt+shift+h"
    pause_chord: str = ""
    # The Mac's address is learned, never typed: it is the peer address the
    # Mac's own link arrives from.
    mac_host: str = ""
    mac_return_edge: str = ""
    arrangement_set_at: int = 0
    # What the Mac asks for at the return edge. The PC's own push out has its
    # own number, above: one slider for each direction, because the hand does
    # not feel a trackpad and a mouse the same way.
    mac_resistance_px: int = 120
    # The Mac's hardware address, read from this PC's ARP table whenever the link comes up, so a
    # switch that finds the Mac asleep can send it a wake-on-LAN packet. Never typed.
    mac_hardware_address: str = ""
    # Keys and buttons that stay on this PC while its input is on the Mac; see ignored.py.
    ignored_inputs: list = field(default_factory=list)
    input_mode: str = "both"
    # Local receiver choices; an empty source follows the normal handover.
    independent_sources: bool = False
    shared_pointer_mode: bool = False
    keyboard_source: str = ""
    pointer_source: str = ""
    key_routes: dict = field(default_factory=dict)
    key_route_sources: dict = field(default_factory=dict)
    media_route_mode: str = ""
    mouse_back_home: bool = False
    mouse_forward_cycle: bool = False
    mouse_only: bool = False
    # The window's own palette: follow Windows, or keep one. tokens.APPEARANCES is the home of
    # these three values.
    appearance: str = "system"
    # This machine's identity from settings.json (WIRE.md section 1), for the links and Same on all
    # machines; empty until a settings file has given it one. The id never changes once made.
    machine_id: str = ""
    name: str = ""
    layout: dict = field(default_factory=dict)
    layout_set_at: int = 0
    layout_by: str = ""
    beam_capture_enabled: bool = False
    beam_trigger: str = "button:back"
    beam_show_feedback: bool = True
    application_shortcuts: dict = field(default_factory=dict)


def _stamp(value) -> int:
    """A saved unix-seconds stamp, or 0 for anything that is not one."""
    return int(value) if not isinstance(value, bool) and isinstance(value, (int, float)) and value > 0 else 0


def migrated_port(value) -> int:
    """The port to use for a config that still carries the old default.

    51820 sits inside the 49152-65535 range Windows hands out for itself, so it was never a
    port anyone could rely on keeping. Nobody chose it -- it was what the app shipped with --
    so it moves; a port a user actually typed is theirs and is left exactly as it is.
    """
    port = int(value)
    return protocol.DEFAULT_PORT if port == protocol.LEGACY_DEFAULT_PORT else port


def default_config() -> Config:
    # `host` is the address this PC shows the Mac; pairing fills it in with the
    # address that faces the Mac, so a fresh install carries none.
    return Config(host="", port=protocol.DEFAULT_PORT, auth_token="")


def default_config_path() -> Path:
    if portable_runtime.enabled():
        return portable_runtime.settings_path()
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "Beamer" / "settings.json"
    return Path.home() / ".config" / "Beamer" / "settings.json"


def legacy_config_path(path: Path) -> Path:
    """1.4.x's config.json, which sits beside settings.json and is only ever read."""
    return path.with_name("config.json")


def validate_config(config: Config) -> None:
    if config.shake_animation not in ("standard", "cloud-dust", "firefly-flick"):
        raise ConfigError("shake_animation must be standard, cloud-dust, or firefly-flick")
    from core.key_routes import validate_media_mode, validate_routes, validate_sources
    try:
        validate_media_mode(config.media_route_mode)
        validate_routes(config.key_routes)
        validate_sources(config.key_route_sources)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if type(config.beam_capture_enabled) is not bool:
        raise ConfigError("beam_capture_enabled must be true or false")
    if type(config.beam_show_feedback) is not bool:
        raise ConfigError("beam_show_feedback must be true or false")
    try:
        validate_trigger(config.beam_trigger)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    from core import crossing_gate as _crossing_gate, ui_font as _ui_font, ui_text_size as _ui_text_size
    for key in ("mouse_back_home", "mouse_forward_cycle", "independent_sources", "escape_home",
                "sync_keyboard_layout", "shared_pointer_mode", "clipboard_file_paste", "own_screens_drag_bypass"):
        if type(getattr(config, key)) is not bool:
            raise ConfigError(f"{key} must be on or off")
    if type(config.local_control_enabled) is not bool:
        raise ConfigError("local_control_enabled must be on or off")
    if not return_edge.valid_cursor_centering(config.cursor_centering):
        raise ConfigError(f"cursor_centering must be one of: {', '.join(return_edge.CURSOR_CENTERING_MODES)}")
    if not return_edge.valid_centre_pointer_on_leave(config.centre_pointer_on_leave):
        raise ConfigError("centre_pointer_on_leave must be on or off")
    try:
        config.crossing_excluded_apps = _crossing_gate.validate_exclusions(config.crossing_excluded_apps)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if not isinstance(config.ui_font, str) or config.ui_font not in _ui_font.CHOICES:
        raise ConfigError(f"ui_font must be one of: {', '.join(_ui_font.CHOICES)}")
    if not isinstance(config.ui_text_size, str) or config.ui_text_size not in _ui_text_size.CHOICES:
        raise ConfigError(f"ui_text_size must be one of: {', '.join(_ui_text_size.CHOICES)}")
    if (isinstance(config.clipboard_file_paste_max_mb, bool)
            or not isinstance(config.clipboard_file_paste_max_mb, int)
            or not 1 <= config.clipboard_file_paste_max_mb <= 65536):
        raise ConfigError("clipboard_file_paste_max_mb must be a whole number from 1 to 65536")
    for key in ("keyboard_source", "pointer_source"):
        source = getattr(config, key)
        if not isinstance(source, str) or (source not in ("", "local") and protocol.read_id(source) is None):
            raise ConfigError(f"{key} must be automatic, local or a machine id")
    if config.input_mode not in ("both", "keyboard", "mouse"):
        raise ConfigError("input_mode must be both, keyboard or mouse")
    if not isinstance(config.clipboard_send_enabled, bool) or not isinstance(config.clipboard_receive_enabled, bool):
        raise ConfigError("Send clipboard and Receive clipboard must be on or off")
    try:
        config.clipboard_excluded_apps = clipboard_core.validate_exclusions(config.clipboard_excluded_apps)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if not isinstance(config.host, str):
        raise ConfigError("host must be text")
    try:
        port = int(config.port)
    except (TypeError, ValueError) as exc:
        raise ConfigError("port must be an integer from 1 to 65535") from exc
    if isinstance(config.port, bool) or not 1 <= port <= 65535:
        raise ConfigError("port must be an integer from 1 to 65535")
    # Empty is a machine with nothing paired: it still has settings of its own to keep.
    if not isinstance(config.auth_token, str):
        raise ConfigError("auth_token must be text")
    if config.auth_token == "CHANGE_ME":
        raise ConfigError("auth_token is still the placeholder")
    if not isinstance(config.layout, dict) or not isinstance(config.layout_by, str):
        raise ConfigError("layout is invalid")
    if config.trigger_key not in TRIGGER_KEYS:
        raise ConfigError(f"trigger_key must be one of: {', '.join(TRIGGER_KEYS)}")
    if config.trigger_style not in TRIGGER_STYLES:
        raise ConfigError(f"trigger_style must be one of: {', '.join(TRIGGER_STYLES)}")
    if config.shortcut_goes_to not in ("last", "next", "ticked"):
        raise ConfigError("shortcut_goes_to must be last, next or ticked")
    try:
        double_tap_ms = int(config.double_tap_ms)
    except (TypeError, ValueError) as exc:
        raise ConfigError("double_tap_ms must be greater than zero") from exc
    if isinstance(config.double_tap_ms, bool) or not 50 <= double_tap_ms <= 2000:
        raise ConfigError("double_tap_ms must be between 50 and 2000")
    if config.modifier_style not in MODIFIER_STYLES:
        raise ConfigError(f"modifier_style must be one of: {', '.join(MODIFIER_STYLES)}")
    from core.crossing_gate import MODIFIERS
    if not isinstance(config.crossing_modifier, str) or config.crossing_modifier not in MODIFIERS:
        raise ConfigError("crossing_modifier must be empty, shift, ctrl, alt or cmd")
    if not isinstance(config.block_while_dragging, bool):
        raise ConfigError("block_while_dragging must be true or false")
    if not isinstance(config.language, str) or (config.language != "auto" and config.language not in i18n.LANGUAGES):
        raise ConfigError("language must be auto or a supported language code")
    if not isinstance(config.hold_full_screen, bool):
        raise ConfigError("hold_full_screen must be true or false")
    if not isinstance(config.own_screens_resistance, bool):
        raise ConfigError("own_screens_resistance must be true or false")
    if not isinstance(config.own_screens_hold_full_screen, bool):
        raise ConfigError("own_screens_hold_full_screen must be true or false")
    if not isinstance(config.show_in_tray, bool):
        raise ConfigError("show_in_tray must be true or false")
    if not isinstance(config.tray_response_time, bool):
        raise ConfigError("tray_response_time must be true or false")
    if not isinstance(config.sidebar_by_task, bool):
        raise ConfigError("sidebar_by_task must be true or false")
    if not isinstance(config.hide_idle_pointer, bool):
        raise ConfigError("hide_idle_pointer must be true or false")
    if not isinstance(config.headless_viewer_enabled, bool):
        raise ConfigError("headless_viewer_enabled must be true or false")
    if not isinstance(config.headless_session, dict):
        raise ConfigError("headless_session must be an object")
    if config.headless_session:
        required = {"role", "peer_id", "mode", "source_display", "side", "contact_span", "target_span"}
        saved = config.headless_session
        try:
            from core import headless_media, headless_routes
            peer = protocol.read_id(saved.get("peer_id"))
            mode = headless_media.validate_mode(saved.get("mode"))
            spans = (headless_routes._span(saved.get("contact_span")),
                     headless_routes._span(saved.get("target_span")))
        except (TypeError, ValueError):
            peer, mode, spans = None, None, (None, None)
        if (set(saved) != required or saved.get("role") != "viewer" or peer is None
                or protocol.id_text(peer) != saved.get("peer_id") or mode is None
                or not isinstance(saved.get("source_display"), str)
                or not saved["source_display"].isascii() or not saved["source_display"].isdigit()
                or saved.get("side") not in return_edge.EDGES or any(span is None for span in spans)):
            raise ConfigError("headless_session is invalid")
    if not isinstance(config.home_shortcut, bool):
        raise ConfigError("home_shortcut must be true or false")
    if not isinstance(config.home_pill, bool):
        raise ConfigError("home_pill must be true or false")
    if config.media_policy not in ("local", "follow", "send", "receive"):
        raise ConfigError("media_policy must be local, follow, send or receive")
    if config.home_chord != "" and not ways.valid_jump_key(config.home_chord):
        raise ConfigError("home_chord must be a modifier chord or empty")
    if config.pause_chord != "" and not ways.valid_jump_key(config.pause_chord):
        raise ConfigError("pause_chord must be a modifier chord or empty")
    from core.shortcut_customiser import valid_application_shortcuts
    if not valid_application_shortcuts(config.application_shortcuts, "windows"):
        raise ConfigError("application_shortcuts must contain known commands and modifier chords or empty strings")
    if not isinstance(config.mac_hardware_address, str):
        raise ConfigError("mac_hardware_address must be text")
    if not isinstance(config.crossing_methods, list) or any(
        method not in METHODS for method in config.crossing_methods
    ):
        raise ConfigError(f"crossing_methods must be a list of: {', '.join(METHODS)}")
    if config.crossing_corner not in CORNERS:
        raise ConfigError(f"crossing_corner must be one of: {', '.join(CORNERS)}")
    parts = config.crossing_edge_parts
    if not isinstance(parts, list) or not parts or not all(part in return_edge.PARTS for part in parts):
        raise ConfigError(f"crossing_edge_parts must be one or more of: {', '.join(return_edge.PARTS)}")
    for name in ("crossing_resistance_px", "mac_resistance_px", "own_screens_resistance_px"):
        value = getattr(config, name)
        try:
            resistance = int(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{name} must be a whole number of pixels from 0 to {protocol.MAX_RESISTANCE_PX}") from exc
        if isinstance(value, bool) or not 0 <= resistance <= protocol.MAX_RESISTANCE_PX:
            raise ConfigError(f"{name} must be a whole number of pixels from 0 to {protocol.MAX_RESISTANCE_PX}")
    if not isinstance(config.allow_mac_to_drive, bool):
        raise ConfigError("allow_mac_to_drive must be true or false")
    if not isinstance(config.check_updates, bool):
        raise ConfigError("check_updates must be true or false")
    if not isinstance(config.files_receive, bool):
        raise ConfigError("files_receive must be true or false")
    from core.file_transfer import valid_receive_peers
    if not valid_receive_peers(config.files_receive_peers):
        raise ConfigError("Always-allowed file senders must be paired computer IDs")
    if isinstance(config.files_max_mib, bool) or not isinstance(config.files_max_mib, int) or not 1 <= config.files_max_mib <= 65536:
        raise ConfigError("files_max_mib must be a whole number from 1 to 65536")
    if not isinstance(config.files_destination, str) or (config.files_destination and not Path(config.files_destination).is_absolute()):
        raise ConfigError("files_destination must be an absolute folder path, or empty")
    try:
        from core.phone_zone import normalise as normalise_phone_zone
        config.phone_zone = normalise_phone_zone(config.phone_zone)
        from core.pinned_portal import normalise as normalise_pinned_portal
        config.pinned_portal = normalise_pinned_portal(config.pinned_portal)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"phone_zone is invalid: {exc}") from exc
    try:
        config.mobile_shortcuts = desktop_shortcuts_wire.document(config.mobile_shortcuts)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"mobile_shortcuts is invalid: {exc}") from exc
    if type(config.portal_peek_enabled) is not bool:
        raise ConfigError('portal_peek_enabled must be true or false')
    if not isinstance(config.hide_addresses, bool):
        raise ConfigError("hide_addresses must be true or false")
    if not isinstance(config.same_on_both, bool):
        raise ConfigError("same_on_both must be true or false")
    if (not isinstance(config.same_groups, list)
            or any(group not in ("crossing", "design", "shortcut", "names") for group in config.same_groups)):
        raise ConfigError("same_groups must contain known group names")
    if not isinstance(config.same_stamps, dict):
        raise ConfigError("same_stamps must be an object")
    for name in ("pointer_speed", "scroll_speed"):
        value = getattr(config, name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.25 <= value <= 4.0:
            raise ConfigError(f"{name} must be a number from 0.25 to 4")
    if not isinstance(config.reverse_scroll, bool):
        raise ConfigError("reverse_scroll must be true or false")
    if type(config.cursor_concealment) is not bool:
        raise ConfigError("cursor_concealment must be true or false")
    if not isinstance(config.mouse_only, bool):
        raise ConfigError("mouse_only must be true or false")
    config.mouse_only = config.input_mode == "mouse"
    try:
        reconnect_interval_s = float(config.reconnect_interval_s)
    except (TypeError, ValueError) as exc:
        raise ConfigError("reconnect_interval_s must be greater than zero") from exc
    if isinstance(config.reconnect_interval_s, bool) or reconnect_interval_s <= 0:
        raise ConfigError("reconnect_interval_s must be greater than zero")
    if not isinstance(config.edge_glow, bool):
        raise ConfigError("edge_glow must be true or false")
    if config.glow_style not in GLOW_STYLES:
        raise ConfigError(f"glow_style must be one of: {', '.join(GLOW_STYLES)}")
    if config.glow_colour not in GLOW_COLOURS and not custom_colours.valid(config.glow_colour):
        raise ConfigError(f"glow_colour must be one of: {', '.join(GLOW_COLOURS)}")
    from core.settings_sync import valid_shortcut_colour
    if not valid_shortcut_colour(config.shortcut_colour):
        raise ConfigError("shortcut_colour must be match or a supported colour")
    if not isinstance(config.shortcut_arrival, bool):
        raise ConfigError("shortcut_arrival must be true or false")
    if config.shortcut_arrival_style not in effects.SWITCH_STYLES:
        raise ConfigError(f"shortcut_arrival_style must be one of: {', '.join(effects.SWITCH_STYLES)}")
    lengths = tuple(value for value, _name in effects.LENGTHS)
    if config.effect_length not in lengths:
        raise ConfigError(f"effect_length must be one of: {', '.join(lengths)}")
    sizes = tuple(value for value, _name in effects.SIZES)
    if config.effect_size not in sizes:
        raise ConfigError(f"effect_size must be one of: {', '.join(sizes)}")
    if not effects.valid_effect_pace(config.effect_pace):
        raise ConfigError("effect_pace must be a number from 0.25 to 2.5")
    if not effects.valid_effect_size_fraction(config.effect_size_fraction):
        raise ConfigError(
            f"effect_size_fraction must be a number from "
            f"{effects.MIN_EFFECT_SIZE_FRACTION:.2f} to {effects.MAX_EFFECT_SIZE_FRACTION:.2f}")
    if config.frame_rate not in tuple(value for value, _name, _divisor in effects.FRAME_RATES):
        raise ConfigError("frame_rate must be one of: display, half, quarter")
    from core import surprise
    if (type(config.surprise_style) is not bool or config.surprise_style_pool not in ("all", "selected")
            or not isinstance(config.surprise_styles, list)
            or any(not isinstance(style, str) or style not in surprise.ALL_STYLES for style in config.surprise_styles)
            or len(config.surprise_styles) != len(set(config.surprise_styles))):
        raise ConfigError("surprise style settings are invalid")
    for name in ("surprise_colour", "surprise_size", "surprise_length"):
        if type(getattr(config, name)) is not bool:
            raise ConfigError(f"{name} must be true or false")
    if config.crossing_designs != crossing_designs.clean(config.crossing_designs):
        raise ConfigError("crossing_designs holds an invalid per-crossing design")
    if not effect_gallery.valid_favourites(config.style_favourites):
        raise ConfigError("style_favourites holds invalid animation favourites")
    if not isinstance(config.paired_with, str):
        raise ConfigError("paired_with must be text")
    if not isinstance(config.send_to_mac, bool):
        raise ConfigError("send_to_mac must be true or false")
    if not isinstance(config.mac_host, str):
        raise ConfigError("mac_host must be text")
    if config.mac_return_edge not in ("",) + EDGES:
        raise ConfigError("mac_return_edge must be an edge name, or empty")
    try:
        ignored.validate(config.ignored_inputs)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if config.appearance not in tokens.APPEARANCES:
        raise ConfigError(f"appearance must be one of: {', '.join(tokens.APPEARANCES)}")
    if config.machine_id and not is_machine_id(config.machine_id):
        raise ConfigError("machine_id must be a machine id")
    if not isinstance(config.name, str):
        raise ConfigError("name must be text")


def config_from_dict(raw: dict) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("config.json must contain a JSON object")
    raw = _crossing_gate.migrate_exclusions(copy.deepcopy(raw))
    missing = [key for key in ("host", "port", "auth_token") if key not in raw]
    if missing:
        raise ConfigError(f"config.json is missing required field(s): {', '.join(missing)}")
    lengths = tuple(value for value, _name in effects.LENGTHS)
    if raw.get("effect_length", CONTROL_DEFAULTS["effect_length"]) not in lengths:
        raise ConfigError(f"effect_length must be one of: {', '.join(lengths)}")
    sizes = tuple(value for value, _name in effects.SIZES)
    if raw.get("effect_size", CONTROL_DEFAULTS["effect_size"]) not in sizes:
        raise ConfigError(f"effect_size must be one of: {', '.join(sizes)}")
    if raw.get("shake_animation", "standard") not in ("standard", "cloud-dust", "firefly-flick"):
        raise ConfigError("shake_animation must be standard, cloud-dust, or firefly-flick")
    from core import file_transfer as _file_transfer, ui_font as _ui_font, ui_text_size as _ui_text_size
    trigger_key = raw.get("trigger_key", "cmd_r")
    try:
        glow_style, glow_colour, switch_style = effects.offered(
            raw.get("glow_style", "glow"), raw.get("glow_colour", "colourful"), raw.get("shortcut_arrival_style", "match"))
        config = Config(
            host=raw["host"],
            port=migrated_port(raw["port"]),
            auth_token=raw["auth_token"],
            reconnect_interval_s=float(raw.get("reconnect_interval_s", 2.0)),
            edge_glow=raw.get("edge_glow", True),
            glow_style=glow_style,
            glow_colour=glow_colour,
            shortcut_colour=colour_catalogue.migrate(raw.get("shortcut_colour", "match")),
            shortcut_arrival=raw.get("shortcut_arrival", True),
            shortcut_arrival_style=switch_style,
            effect_length=raw.get("effect_length", CONTROL_DEFAULTS["effect_length"]),
            effect_size=raw.get("effect_size", CONTROL_DEFAULTS["effect_size"]),
            effect_pace=raw.get("effect_pace"),
            effect_size_fraction=raw.get("effect_size_fraction"),
            shake_animation=raw.get("shake_animation", "standard"),
            frame_rate=raw.get("frame_rate", "display"),
            surprise_style=raw.get("surprise_style", False),
            surprise_style_pool=raw.get("surprise_style_pool", "all"),
            surprise_styles=copy.deepcopy(raw.get("surprise_styles", [])),
            surprise_colour=raw.get("surprise_colour", False),
            surprise_size=raw.get("surprise_size", False),
            surprise_length=raw.get("surprise_length", False),
            crossing_designs=crossing_designs.migrated(raw.get("crossing_designs")),
            style_favourites=effect_gallery.migrated_favourites(raw),
            paired_with=raw.get("paired_with", "") or "",
            allow_mac_to_drive=raw.get("allow_mac_to_drive", True),
            check_updates=raw.get("check_updates", True),
            files_receive=raw.get("files_receive", True),
            files_receive_peers=copy.deepcopy(raw.get("files_receive_peers", [])),
            files_max_mib=raw.get("files_max_mib", 1024),
            files_destination=raw.get("files_destination", ""),
            clipboard_file_paste=raw.get("clipboard_file_paste", False),
            clipboard_file_paste_max_mb=raw.get("clipboard_file_paste_max_mb", _file_transfer.DEFAULT_CLIPBOARD_PASTE_MAX_MB),
            portal_peek_enabled=raw.get('portal_peek_enabled', False),
            phone_zone=copy.deepcopy(raw.get("phone_zone", {
                "enabled": False, "screen_id": "primary", "position": "right", "size": "standard"
            })),
            mobile_shortcuts=desktop_shortcuts_wire.document(raw.get("mobile_shortcuts")),
            pinned_portal=copy.deepcopy(raw.get("pinned_portal", {})),
            clipboard_send_enabled=raw.get("clipboard_send_enabled", True),
            clipboard_receive_enabled=raw.get("clipboard_receive_enabled", True),
            clipboard_excluded_apps=copy.deepcopy(raw.get("clipboard_excluded_apps", list(clipboard_core.DEFAULT_EXCLUSIONS))),
            hide_addresses=raw.get("hide_addresses", False),
            language=raw.get("language_1_6", raw.get("language", "auto")),
            ui_font=_ui_font.normalise(raw.get("ui_font", _ui_font.DEFAULT)),
            ui_text_size=_ui_text_size.normalise(raw.get("ui_text_size", _ui_text_size.DEFAULT)),
            same_on_both=raw.get("same_on_both", False),
            same_set_at=_stamp(raw.get("same_set_at", 0)),
            same_groups=raw.get("same_groups", ["crossing", "design", "shortcut", "names"]
                                if raw.get("same_on_both", False) else []),
            same_by=raw.get("same_by", "") or "",
            same_stamps=dict(raw["same_stamps"]) if isinstance(raw.get("same_stamps"), dict) else {},
            design_set_at=_stamp(raw.get("design_set_at", 0)),
            design_by=raw.get("design_by", "") or "",
            design_follow_peer=raw.get("design_follow_peer", "") or "",
            pointer_speed=raw.get("pointer_speed", 1.0),
            scroll_speed=raw.get("scroll_speed", 1.0),
            reverse_scroll=raw.get("reverse_scroll", False),
            cursor_concealment=raw.get("cursor_concealment", False),
            send_to_mac=raw.get("send_to_mac", True),
            crossing_methods=list(raw.get("crossing_methods", ["edge", "shortcut"])),
            crossing_corner=raw.get("crossing_corner", "top_left"),
            crossing_edge_parts=raw.get("crossing_edge_parts", ["middle"]),
            crossing_resistance_px=int(raw.get("crossing_resistance_px", CONTROL_DEFAULTS["resistance_px"])),
            crossing_modifier=raw.get("crossing_modifier", ""),
            headless_viewer_enabled=raw.get("headless_viewer_enabled", False),
            headless_session=copy.deepcopy(raw.get("headless_session", {})),
            crossing_resistance=crossing_resistance.normalise(raw.get(crossing_resistance.KEY)),
            screen_landing=screen_options.normalise_landing(raw.get(screen_options.LANDING)),
            own_screens_resistance=raw.get("own_screens_resistance", False),
            own_screens_resistance_px=int(raw.get("own_screens_resistance_px", 120)),
            own_screens_drag_bypass=raw.get("own_screens_drag_bypass", True),
            cursor_centering=raw.get("cursor_centering", CONTROL_DEFAULTS["cursor_centering"]),
            centre_pointer_on_leave=raw.get("centre_pointer_on_leave", CONTROL_DEFAULTS["centre_pointer_on_leave"]),
            crossing_excluded_apps=copy.deepcopy(raw.get("crossing_excluded_apps",
                                                          list(CONTROL_DEFAULTS["crossing_excluded_apps"]))),
            display_peers=copy.deepcopy(raw.get("display_peers", {})) if isinstance(raw.get("display_peers", {}), dict) else {},
            virtual_desktops=virtual_desktops.normalise(raw.get("virtual_desktops"), platform="linux" if sys.platform.startswith("linux") else "windows"),
            shortcut_goes_to=raw.get("shortcut_goes_to", "last"),
            trigger_key=trigger_key,
            trigger_style=raw.get("trigger_style", "double_tap"),
            double_tap_ms=int(raw.get("double_tap_ms", 300)),
            modifier_style=raw.get("modifier_style", "semantic"),
            block_while_dragging=raw.get("block_while_dragging", True),
            hold_full_screen=raw.get("hold_full_screen", CONTROL_DEFAULTS["hold_full_screen"]),
            own_screens_hold_full_screen=raw.get("own_screens_hold_full_screen", False),
            show_in_tray=raw.get("show_in_tray", True),
            tray_response_time=raw.get("tray_response_time", CONTROL_DEFAULTS["tray_response_time"]),
            sidebar_by_task=raw.get("sidebar_by_task", CONTROL_DEFAULTS["sidebar_by_task"]),
            hide_idle_pointer=raw.get("hide_idle_pointer", True),
            home_shortcut=raw.get("home_shortcut", False),
            home_pill=raw.get("home_pill", False),
            escape_home=raw.get("escape_home", False),
            local_control_enabled=raw.get("local_control_enabled", True),
            sync_keyboard_layout=raw.get("sync_keyboard_layout", raw.get("keyboard_sync", False)),
            media_policy=raw.get("media_policy", media_key_policy.legacy_default(
                raw.get("key_routes", {}), raw.get("key_route_sources", {}))),
            home_chord=raw.get("home_chord", "ctrl+alt+shift+h"),
            pause_chord=raw.get("pause_chord", ""),
            application_shortcuts=copy.deepcopy(raw.get("application_shortcuts", {})),
            mac_hardware_address=raw.get("mac_hardware_address", "") or "",
            mac_host=raw.get("mac_host", "") or "",
            mac_return_edge=raw.get("mac_return_edge", "") or "",
            arrangement_set_at=int(raw.get("arrangement_set_at", 0)),
            mac_resistance_px=int(raw.get("mac_resistance_px", 120)),
            ignored_inputs=raw.get("ignored_inputs", []),
            input_mode=raw.get("input_mode", "mouse" if raw.get("mouse_only", False) else "both"),
            independent_sources=raw.get("independent_sources", False),
            shared_pointer_mode=raw.get("shared_pointer_mode", False),
            keyboard_source=raw.get("keyboard_source", ""),
            pointer_source=raw.get("pointer_source", ""),
            key_routes=copy.deepcopy(raw.get("key_routes", {})),
            key_route_sources=copy.deepcopy(raw.get("key_route_sources", {})),
            media_route_mode=raw.get("media_route_mode", ""),
            mouse_back_home=raw.get("mouse_back_home", False),
            mouse_forward_cycle=raw.get("mouse_forward_cycle", False),
            mouse_only=raw.get("mouse_only", False),
            appearance=raw.get("appearance") if raw.get("appearance") in tokens.APPEARANCES else "system",
            machine_id=raw.get("machine_id", "") or "",
            name=raw.get("name", "") or "",
            layout=raw.get("layout", {}) or {},
            layout_set_at=_stamp(raw.get("layout_set_at", 0)),
            layout_by=raw.get("layout_by", "") or "",
            beam_capture_enabled=raw.get("beam_capture_enabled", False),
            beam_trigger=raw.get("beam_trigger", "button:back"),
            beam_show_feedback=raw.get("beam_show_feedback", True),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"config.json contains an invalid value: {exc}") from exc
    (config.effect_pace, config.effect_size_fraction,
     config.effect_length, config.effect_size) = effects.design_values(
        config.effect_pace, config.effect_size_fraction, config.effect_length, config.effect_size)
    if type(config.hold_full_screen) is bool and type(config.own_screens_hold_full_screen) is bool:
        resistance, hold = merged_crossing_controls(
            config.crossing_resistance_px, config.own_screens_resistance_px,
            config.hold_full_screen, config.own_screens_hold_full_screen)
        config.crossing_resistance_px = config.own_screens_resistance_px = resistance
        config.hold_full_screen = config.own_screens_hold_full_screen = hold
    validate_config(config)
    return config


def load_config(path: Path, unpaired_ok: bool = False) -> Config:
    """The flat config from settings.json at `path`, migrating 1.4.x's config.json first when there
    is no settings file yet. A machine with no peer is unpaired, which raises ConfigError as a missing
    config always did, unless `unpaired_ok`: the window then gets this machine's own settings, with no
    token, to show and keep."""
    try:
        settings = load_settings(path)
    except OSError as exc:
        raise ConfigError(f"settings could not be read or written: {exc}") from exc
    if not settings["peers"] and not unpaired_ok:
        raise ConfigError("nothing is paired yet")
    config = config_from_dict(_flat_from_settings(settings))
    return replace(config, host=_own_address(config.mac_host))


def config_to_dict(config: Config) -> dict:
    validate_config(config)
    return {
        "host": config.host.strip(),
        "port": int(config.port),
        "auth_token": config.auth_token,
        "reconnect_interval_s": float(config.reconnect_interval_s),
        "edge_glow": config.edge_glow,
        "glow_style": config.glow_style,
        "glow_colour": config.glow_colour,
        "shortcut_colour": config.shortcut_colour,
        "shortcut_arrival": config.shortcut_arrival,
        "shortcut_arrival_style": config.shortcut_arrival_style,
        "effect_length": config.effect_length,
        "effect_size": config.effect_size,
        "effect_pace": config.effect_pace,
        "effect_size_fraction": config.effect_size_fraction,
        "shake_animation": config.shake_animation,
        "frame_rate": config.frame_rate,
        "surprise_style": config.surprise_style,
        "surprise_style_pool": config.surprise_style_pool,
        "surprise_styles": list(config.surprise_styles),
        "surprise_colour": config.surprise_colour,
        "surprise_size": config.surprise_size,
        "surprise_length": config.surprise_length,
        "crossing_designs": copy.deepcopy(config.crossing_designs),
        "style_favourites": copy.deepcopy(config.style_favourites),
        "paired_with": config.paired_with,
        "allow_mac_to_drive": config.allow_mac_to_drive,
        "check_updates": config.check_updates,
        "files_receive": config.files_receive,
        "files_receive_peers": list(config.files_receive_peers),
        "files_max_mib": config.files_max_mib,
        "files_destination": config.files_destination,
        "clipboard_file_paste": config.clipboard_file_paste,
        "clipboard_file_paste_max_mb": config.clipboard_file_paste_max_mb,
        'portal_peek_enabled': config.portal_peek_enabled,
        "phone_zone": copy.deepcopy(config.phone_zone),
        "mobile_shortcuts": copy.deepcopy(config.mobile_shortcuts),
        "pinned_portal": copy.deepcopy(config.pinned_portal),
        "clipboard_send_enabled": config.clipboard_send_enabled,
        "clipboard_receive_enabled": config.clipboard_receive_enabled,
        "clipboard_excluded_apps": list(config.clipboard_excluded_apps),
        "hide_addresses": config.hide_addresses,
        "language": config.language if config.language in ("auto", "en", "it") else "auto",
        "language_1_6": config.language,
        "ui_font": config.ui_font,
        "ui_text_size": config.ui_text_size,
        "same_on_both": config.same_on_both,
        "same_set_at": int(config.same_set_at),
        "same_groups": list(config.same_groups),
        "same_by": config.same_by,
        "same_stamps": copy.deepcopy(config.same_stamps),
        "design_set_at": int(config.design_set_at),
        "design_by": config.design_by,
        "design_follow_peer": config.design_follow_peer,
        "pointer_speed": config.pointer_speed,
        "scroll_speed": config.scroll_speed,
        "reverse_scroll": config.reverse_scroll,
        "cursor_concealment": config.cursor_concealment,
        "send_to_mac": config.send_to_mac,
        "crossing_methods": list(config.crossing_methods),
        "crossing_corner": config.crossing_corner,
        "crossing_edge_parts": list(config.crossing_edge_parts),
        "crossing_resistance_px": int(config.crossing_resistance_px),
        crossing_resistance.KEY: crossing_resistance.normalise(config.crossing_resistance),
        screen_options.LANDING: screen_options.normalise_landing(config.screen_landing),
        "crossing_modifier": config.crossing_modifier,
        "headless_viewer_enabled": config.headless_viewer_enabled,
        "headless_session": copy.deepcopy(config.headless_session),
        "own_screens_resistance": config.own_screens_resistance,
        "own_screens_resistance_px": int(config.own_screens_resistance_px),
        "own_screens_drag_bypass": config.own_screens_drag_bypass,
        "cursor_centering": config.cursor_centering,
        "centre_pointer_on_leave": config.centre_pointer_on_leave,
        "crossing_excluded_apps": list(config.crossing_excluded_apps),
        "display_peers": copy.deepcopy(config.display_peers),
        "virtual_desktops": virtual_desktops.normalise(config.virtual_desktops, platform="linux" if sys.platform.startswith("linux") else "windows"),
        "shortcut_goes_to": config.shortcut_goes_to,
        "trigger_key": config.trigger_key,
        "trigger_style": config.trigger_style,
        "double_tap_ms": int(config.double_tap_ms),
        "modifier_style": config.modifier_style,
        "block_while_dragging": config.block_while_dragging,
        "hold_full_screen": config.hold_full_screen,
        "own_screens_hold_full_screen": config.own_screens_hold_full_screen,
        "show_in_tray": config.show_in_tray,
        "tray_response_time": config.tray_response_time,
        "sidebar_by_task": config.sidebar_by_task,
        "hide_idle_pointer": config.hide_idle_pointer,
        "home_shortcut": config.home_shortcut,
        "home_pill": config.home_pill,
        "escape_home": config.escape_home,
        "local_control_enabled": config.local_control_enabled,
        "sync_keyboard_layout": config.sync_keyboard_layout,
        "media_policy": config.media_policy,
        "home_chord": config.home_chord,
        "pause_chord": config.pause_chord,
        "application_shortcuts": copy.deepcopy(config.application_shortcuts),
        "mac_hardware_address": config.mac_hardware_address,
        "mac_host": config.mac_host,
        "mac_return_edge": config.mac_return_edge,
        "arrangement_set_at": int(config.arrangement_set_at),
        "mac_resistance_px": int(config.mac_resistance_px),
        "ignored_inputs": list(config.ignored_inputs),
        "input_mode": config.input_mode,
        "independent_sources": config.independent_sources,
        "shared_pointer_mode": config.shared_pointer_mode,
        "keyboard_source": config.keyboard_source,
        "pointer_source": config.pointer_source,
        "key_routes": copy.deepcopy(config.key_routes),
        "key_route_sources": copy.deepcopy(config.key_route_sources),
        "media_route_mode": config.media_route_mode,
        "mouse_back_home": config.mouse_back_home,
        "mouse_forward_cycle": config.mouse_forward_cycle,
        "mouse_only": config.mouse_only,
        "appearance": config.appearance,
        "machine_id": config.machine_id,
        "name": config.name,
        "layout": config.layout,
        "layout_set_at": int(config.layout_set_at),
        "layout_by": config.layout_by,
        "beam_capture_enabled": config.beam_capture_enabled,
        "beam_trigger": config.beam_trigger,
        "beam_show_feedback": config.beam_show_feedback,
    }


# -- settings.json (WIRE.md sections 1 and 8) ---------------------------------------------------

SCHEMA = 6
MAX_PEERS = 32
# Flat fields that settings.json keeps somewhere else (a peer entry, the zones, or the top level's
# own `port` and `name`) or no longer keeps (the PC's own address, the Mac's resistance).
_ELSEWHERE = {
    "host", "port", "auth_token", "paired_with", "mac_host", "mac_hardware_address", "send_to_mac",
    "allow_mac_to_drive", "mac_return_edge", "arrangement_set_at", "crossing_methods", "crossing_corner",
    "crossing_edge_parts", "mac_resistance_px", "machine_id", "name",
}
# Every other field keeps its 1.4.x name and value at the top level.
KEPT_FIELDS = tuple(item.name for item in fields(Config) if item.name not in _ELSEWHERE)
KINDS = ("edge", "part", "corner")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text, length: int):
    """The bytes of a `b64` text of that length, or None: it must encode back to the same text."""
    if not isinstance(text, str) or not text.isascii():
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == length and _b64(raw) == text else None


def new_machine_id() -> str:
    while True:
        raw = os.urandom(16)
        if raw != bytes(16):
            return _b64(raw)


def is_machine_id(text) -> bool:
    raw = _unb64(text, 16)
    return raw is not None and raw != bytes(16)


def is_paired_token(token) -> bool:
    """A token pairing made: 43 characters of `b64`. Any other is one a user typed into 1.4.x."""
    return _unb64(token, 32) is not None


def key_id(token: str) -> bytes:
    """The pair's key id (WIRE.md section 2), computed from a paired token when needed and never stored."""
    return protocol.hkdf_sha256(token.encode("utf-8"), b"beamer-link-v6", b"beamer-key-id")[:16]


def token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _flag(value, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _legacy_port(raw: dict) -> int:
    try:
        return migrated_port(raw.get("port", protocol.DEFAULT_PORT))
    except (TypeError, ValueError):
        return protocol.DEFAULT_PORT


def _corner_edge(corner: str, side: str) -> str:
    """The edge a corner zone crosses: the side, as 1.4.x built the PC's corner push with the return
    edge whichever edges the corner touches (WIRE.md section 8); the corner's own left or right edge
    until a side is chosen."""
    return side if side in return_edge.EDGES else corner.split("_")[1]


def _peer_entry(raw: dict, token: str, port: int, own_id: str) -> dict:
    """A peer entry for a 1.4.x pairing, from a dict in 1.4.x's field names: a migrated config.json,
    or the flat fields of a Config that has just paired."""
    side = raw.get("mac_return_edge")
    side = side if side in EDGES else ""
    set_at = _stamp(raw.get("arrangement_set_at", 0))
    methods, corner, parts = _zone_fields(raw)
    return {
        "id": "", "name": _text(raw.get("paired_with")), "platform": "macos", "token": token,
        "host": _text(raw.get("mac_host")), "port": port, "hw": _text(raw.get("mac_hardware_address")),
        "send": _flag(raw.get("send_to_mac"), True), "allow_drive": _flag(raw.get("allow_mac_to_drive"), True),
        "in_use": True,
        "side": side, "side_set_at": set_at, "side_by": own_id if set_at else "",
        "paired_with": [], "paired_at": 0, "linked": False, "from_1_4": True,
        "ways": {"edge": bool(set(methods) & {"edge", "part"}),
                 "thirds": list(ways.PARTS) if "edge" in methods else parts,
                 "corner": "corner" in methods, "corner_at": corner, "notch": False},
        "desktop_context": context_permissions(None),
    }


def _zone_fields(legacy: dict):
    methods = legacy.get("crossing_methods", ["edge", "shortcut"])
    methods = methods if isinstance(methods, list) else ["edge", "shortcut"]
    # The whole edge covers its thirds, so both on would be two zones over one stretch (WIRE.md section 8).
    methods = [m for m in methods if not (m == "part" and "edge" in methods)]
    corner = legacy.get("crossing_corner")
    parts = legacy.get("crossing_edge_parts")
    if not isinstance(parts, list) or not parts or not all(part in return_edge.PARTS for part in parts):
        parts = ["middle"]
    return methods, (corner if corner in CORNERS else "top_left"), parts


def _zones_from_methods(peer_id: str, legacy: dict, side: str) -> list:
    methods, corner, parts = _zone_fields(legacy)
    rest = {"edge": {}, "part": {"parts": list(parts)}, "corner": {"corner": corner, "edge": _corner_edge(corner, side)}}
    return [{"peer": peer_id, "kind": kind, **rest[kind], **({} if kind in methods else {"off": True})} for kind in KINDS]


def migrate(legacy, machine_id=None) -> dict:
    """The settings for a config.json in 1.4.x's shape (`None` when there is none) and a new id."""
    machine_id = machine_id or new_machine_id()
    settings = {
        "schema": SCHEMA, "machine_id": machine_id, "name": "", "port": protocol.DEFAULT_PORT, "shortcut": True,
        "mobile_ever_paired": False,
        "peers": [], "zones": [], "migrated_token_sha256": "", "layout": {}, "layout_set_at": 0, "layout_by": "",
    }
    if not isinstance(legacy, dict):
        return settings
    legacy = _crossing_gate.migrate_exclusions(copy.deepcopy(legacy))
    settings.update({key: legacy[key] for key in KEPT_FIELDS if key in legacy})
    settings["port"] = _legacy_port(legacy)
    methods, _corner, _parts = _zone_fields(legacy)
    settings["shortcut"] = "shortcut" in methods
    token = _text(legacy.get("auth_token"))
    if token:
        settings["migrated_token_sha256"] = token_sha256(token)
        peer = _peer_entry(legacy, token, settings["port"], machine_id)
        settings["peers"].append(peer)
        settings["zones"] = _zones_from_methods("", legacy, peer["side"])
    return settings


def remigrate(settings: dict, legacy: dict) -> bool:
    """A config.json whose token is not the one already migrated is a pairing made under 1.4.x after
    the upgrade: it replaces the `from_1_4` entry, or comes back if the user removed it. True when the
    settings changed."""
    if any(key in settings for key in node_mode.AUTHORITY_FIELDS):
        return False
    token = _text(legacy.get("auth_token"))
    if not token or token_sha256(token) == settings["migrated_token_sha256"]:
        return False
    settings["migrated_token_sha256"] = token_sha256(token)
    peers, zones = settings["peers"], settings["zones"]
    old = next((index for index, peer in enumerate(peers) if peer.get("from_1_4") and peer.get("port") != 0), None)
    if is_paired_token(token) and any(
        is_paired_token(peer.get("token")) and key_id(peer["token"]) == key_id(token)
        for index, peer in enumerate(peers) if index != old
    ):
        return True
    entry = _peer_entry(legacy, token, _legacy_port(legacy), settings["machine_id"])
    if old is not None:
        for zone in zones:
            if zone.get("peer") == peers[old].get("id"):
                zone["peer"] = ""
        peers[old] = entry
    elif len(peers) < MAX_PEERS:
        peers.append(entry)
        zones.extend(_zones_from_methods("", legacy, entry["side"]))
    return True


def learn_peer_id(settings: dict, index: int, peer_id: str) -> None:
    """The first link with a migrated entry says who it is: fill the id in and point the zones that
    named the empty id at it."""
    peers = settings["peers"]
    if not is_machine_id(peer_id):
        raise ConfigError(N_("The paired computer needs a valid ID."))
    if peers[index].get("id"):
        raise ConfigError(N_("That paired computer already has an ID."))
    if peer_id == settings["machine_id"] or any(peer.get("id") == peer_id for peer in peers):
        raise ConfigError(N_("Two computers cannot use the same ID."))
    for zone in settings["zones"]:
        if zone.get("peer") == "":
            zone["peer"] = peer_id
    peers[index]["id"] = peer_id


def _refuse_unreadable_target(path: Path) -> dict | None:
    """Every writer ends here, so a settings file this build cannot read (a newer Beamer's, or damaged)
    is never replaced by one written from defaults; the file is the user's to move aside."""
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        existing = None
    if not isinstance(existing, dict) or existing.get("schema") != SCHEMA:
        raise SettingsFileError(tr("{path} is not a version {version} Beamer settings file, and is left as it is").format(path=path, version=SCHEMA))
    return existing


def _write_json(path: Path, payload: dict) -> None:
    """A new file beside the old, then a rename over it."""
    from core.group_runtime import remember_settings
    if portable_runtime.enabled():
        try:
            store = _portable_store(path)
            before = copy.deepcopy(store.read())
            node_mode.ensure_writable(before, payload)
            node_storage.validate_document(payload)
            if not node_mode.management_active(payload):
                profiles.refresh_preferences(payload)
            # The established rollback goes first, so its failure leaves the folder as it was.
            _backup_before_profile_upgrade(path)
            if before.get("schema") == SCHEMA and profile_preferences.KEY in payload and not isinstance(before.get(profile_preferences.KEY), dict):
                profile_preferences.backup(path)
            remember_settings(path, payload)
            store.write(payload)
            remember_settings(path, payload, committed=True)
        except PortableStoreError as exc:
            raise SettingsFileError(N_("Portable settings could not be saved")) from exc
        settings_changed()
        input_mode_audit.record(LOGGER, before, payload)
        return
    before = _refuse_unreadable_target(path)
    try:
        node_storage.guarded_write(path, payload)
    except (ValueError, OSError) as exc:
        raise SettingsFileError(str(exc)) from exc
    if not node_mode.management_active(payload):
        profiles.refresh_preferences(payload)
    # The established rollback goes first, so its failure leaves the folder as it was.
    _backup_before_profile_upgrade(path)
    if before and profile_preferences.KEY in payload and not isinstance(before.get(profile_preferences.KEY), dict):
        profile_preferences.backup(path)
    remember_settings(path, payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(5):
            try:
                os.replace(temporary_path, path)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 4:
                    raise
                time.sleep(.025)
        temporary_path = None
        remember_settings(path, payload, committed=True)
        settings_changed()
        input_mode_audit.record(LOGGER, before, payload)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _read_object(path: Path):
    """The JSON object in a file, or None when it is missing or does not parse. A file that cannot be
    read for any other reason (locked, denied) raises, so it is never taken for a missing one."""
    if portable_runtime.enabled():
        if Path(path).resolve() == legacy_config_path(portable_runtime.settings_path()).resolve():
            return None
        try:
            settings = _portable_store(path).read()
        except PortableStoreError as exc:
            raise SettingsFileError(N_("Portable settings could not be read")) from exc
        if settings:
            settings["port"] = portable_runtime.reserve_listener(settings.get("port", 0))
        return settings
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _portable_store(path):
    if Path(path).resolve() != portable_runtime.settings_path().resolve():
        raise SettingsFileError(N_("Portable settings must stay beside the app"))
    if portable_runtime.store is None or not portable_runtime.store.is_unlocked:
        raise SettingsFileError(N_("Portable settings are locked"))
    return portable_runtime.store


def load_settings(path: Path) -> dict:
    """settings.json at `path`, made from 1.4.x's config.json beside it (or defaults) when there is
    none, and brought up to date when 1.4.x paired again after the upgrade."""
    if legacy_config_path(path) == path:
        raise ConfigError("the settings file is settings.json; config.json is 1.4.x's and is never written")
    if path.exists() and not portable_runtime.enabled():
        try:
            guarded = node_storage.read_document(path)
            node_storage.validate_document(guarded)
        except (ValueError, OSError) as exc:
            raise SettingsFileError('Node authority or settings need local recovery') from exc
        if node_mode.management_active(guarded):
            return guarded
    legacy = _read_object(legacy_config_path(path))
    if not path.exists() or (portable_runtime.enabled() and not _portable_store(path).read()):
        settings = migrate(legacy)
        if legacy is None and feature_flags.AUDIO_FOLLOW_ENABLED:
            settings['audio_follow'] = audio_product.new_install_preferences()
        if feature_flags.AUDIO_FOLLOW_ENABLED or 'audio_follow' in settings:
            settings['audio_follow'] = audio_product.desktop_preferences(settings.get('audio_follow'))
        if portable_runtime.enabled():
            settings["port"] = portable_runtime.reserve_listener()
        settings, notes = profiles.before_load(settings)
        _remember_profile_notes(path, notes)
        settings = crossing_state.migrate(settings, CROSSING_PLATFORM)["settings"]
        settings = crossing_state.paired(settings, platform=CROSSING_PLATFORM, own_displays={}, now=time.time())["settings"]
        settings, _ = profiles.after_load(settings, platform=CROSSING_PLATFORM, now=time.time(), app=PROFILE_APP_VERSION)
        with input_mode_audit.writer("migration" if legacy is not None else "defaults"):
            _write_json(path, settings)
        return settings
    settings = _read_object(path) if portable_runtime.enabled() else node_storage.read_document(path)
    if (
        settings is None or settings.get("schema") != SCHEMA or not is_machine_id(settings.get("machine_id"))
        or not isinstance(settings.get("peers"), list) or not isinstance(settings.get("zones"), list)
        or not all(isinstance(entry, dict) for entry in settings["peers"] + settings["zones"])
    ):
        raise SettingsFileError(tr("{path} is not a version {version} Beamer settings file, and is left as it is").format(path=path, version=SCHEMA))
    original = copy.deepcopy(settings)
    _crossing_gate.migrate_exclusions(settings)
    if feature_flags.AUDIO_FOLLOW_ENABLED or 'audio_follow' in settings:
        settings['audio_follow'] = audio_product.desktop_preferences(settings.get('audio_follow'))
    settings, notes = profiles.before_load(settings)
    _remember_profile_notes(path, notes)
    if any("way_back_by" in entry and not isinstance(entry["way_back_by"], str) for entry in settings["peers"]):
        raise SettingsFileError(f"{path} has a peer way_back_by that is not text, and is left as it is")
    if any("in_use" in entry and not isinstance(entry["in_use"], bool) for entry in settings["peers"]):
        raise SettingsFileError(f"{path} has a peer in_use that is not true or false, and is left as it is")
    phones_repaired = peerlist.normalise_phones(settings)
    if any("jump_key" in entry and (not isinstance(entry["jump_key"], str)
                                    or (entry["jump_key"] and not ways.valid_jump_key(entry["jump_key"])))
           for entry in settings["peers"]):
        raise SettingsFileError(f"{path} has a peer jump_key that is not a recorded modifier chord, and is left as it is")
    settings.setdefault("name", "")
    settings.setdefault("port", protocol.DEFAULT_PORT)
    settings.setdefault("shortcut", True)
    settings.setdefault("migrated_token_sha256", "")
    settings.setdefault("layout", {})
    settings.setdefault("layout_set_at", 0)
    settings.setdefault("layout_by", "")
    if (not isinstance(settings["layout"], dict) or type(settings["layout_set_at"]) is not int
            or not 0 <= settings["layout_set_at"] <= 2 ** 53 - 2
            or not isinstance(settings["layout_by"], str)
            or settings["layout_by"] and not is_machine_id(settings["layout_by"])):
        raise SettingsFileError(f"{path} has an invalid layout")
    if (len(settings["layout"]) > MAX_PEERS + 1 or any(
            not is_machine_id(machine) or not isinstance(tile, dict)
            or any(type(tile.get(key)) is not int for key in ("x", "y", "w", "h"))
            or tile["w"] < 1 or tile["h"] < 1 or not ways._valid_tile_displays(tile)
            for machine, tile in settings["layout"].items())):
        raise SettingsFileError(f"{path} has an invalid layout tile")
    remigrated = legacy is not None and remigrate(settings, legacy)
    legacy_edges = [zone.get("peer") for zone in settings["zones"]
                    if zone.get("kind") == "edge" and not zone.get("off") and not zone.get("page_off")]
    intents_repaired = False
    for entry in settings["peers"]:
        if "ways" not in entry and entry.get("port") != 0 and entry.get("id", "") in legacy_edges:
            # Legacy whole edges covered thirds; retain that precedence before canonical allocation.
            entry["ways"] = ways._read_intent(settings, entry.get("id", ""))
            entry["ways"]["thirds"] = list(ways.PARTS)
            intents_repaired = True
        elif not entry.get("id") and entry.get("port") != 0 and "ways" not in entry:
            entry["ways"] = ways._read_intent(settings, "")
    context_repaired = False
    for entry in settings["peers"]:
        if not feature_flags.phone_peer_allowed(entry):
            continue
        held = entry.get("desktop_context")
        grant = context_permissions(held)
        if held != grant or not isinstance(held, dict) or any(type(value) is not bool for value in held.values()):
            context_repaired = True
        entry["desktop_context"] = grant
    # A release with mobile disabled must not discard stored phone routes.
    crossing_raw = copy.deepcopy(settings)
    outcome = crossing_state.migrate(settings, CROSSING_PLATFORM)
    settings = outcome["settings"]
    if remigrated:
        settings = crossing_state.paired(settings, platform=CROSSING_PLATFORM, own_displays={}, now=time.time())["settings"]
    settings, _ = profiles.after_load(settings, platform=CROSSING_PLATFORM, now=time.time(), app=PROFILE_APP_VERSION)
    settings = peerlist.crossing_saved(crossing_raw, settings)
    if (remigrated or phones_repaired or intents_repaired or context_repaired or outcome["changed"] or "older_version" in notes
            or _without_profile_state(settings) != _without_profile_state(original)
            # Once the file holds profile state, a load's reconcile (its status, an older Beamer's
            # edit folded in) is saved; only an upgrade waits for the first real save.
            or "crossing_own" in original and settings != original):
        _write_json(path, settings)
    return settings


def _own_address(target: str) -> str:
    if not target:
        return ""
    try:
        return local_address_towards(target)
    except (OSError, ValueError):
        return ""




def _zones_of(settings: dict, peer_id: str) -> dict:
    found = {}
    for zone in settings["zones"]:
        if zone.get("peer") == peer_id:
            found.setdefault(zone.get("kind"), zone)
    return found


def _flat_from_settings(settings: dict) -> dict:
    """The dict `config_from_dict` reads: settings.json's kept fields, and the first desktop and its
    zones as the fields that used to be the Mac's."""
    flat = {key: settings[key] for key in KEPT_FIELDS if key in settings}
    flat[crossing_resistance.KEY] = settings.get(crossing_resistance.KEY)
    flat[screen_options.LANDING] = settings.get(screen_options.LANDING)
    if "language_1_6" in settings:
        flat["language_1_6"] = settings["language_1_6"]
    flat.update(machine_id=settings["machine_id"], name=_text(settings["name"]), port=settings["port"],
                host="", mac_host="", auth_token="")
    peer = peerlist.first_desktop(settings["peers"])
    zones = _zones_of(settings, peer.get("id", "")) if peer else {}
    flat["crossing_methods"] = [kind for kind in KINDS if kind in zones and not zones[kind].get("off")]
    if settings["shortcut"]:
        flat["crossing_methods"].append("shortcut")
    _methods, corner, parts = _zone_fields({
        "crossing_corner": zones.get("corner", {}).get("corner"), "crossing_edge_parts": zones.get("part", {}).get("parts"),
    })
    flat["crossing_edge_parts"], flat["crossing_corner"] = parts, corner
    if peer:
        flat.update(
            auth_token=peer.get("token", ""), mac_host=peer.get("host", ""), paired_with=peer.get("name", ""),
            mac_hardware_address=peer.get("hw", ""), send_to_mac=peer.get("send", True),
            allow_mac_to_drive=peer.get("allow_drive", True), mac_return_edge=peer.get("side", ""),
            arrangement_set_at=peer.get("side_set_at", 0),
        )
    return flat


def _apply_flat(settings: dict, flat: dict, *, pin_address=False) -> None:
    """Write a Config's flat fields (from `config_to_dict`) into the settings: this PC's own, and the
    first desktop's address, name and switches, never a side or a zone. A token that is not that
    desktop's is a new pairing: it replaces that entry, and its zones point at the empty id until a link
    learns the new one."""
    own_id = settings["machine_id"]
    settings.update({key: flat[key] for key in KEPT_FIELDS})
    settings["language_1_6"] = flat["language_1_6"]
    old_port, settings["port"] = settings["port"], flat["port"]
    settings["shortcut"] = "shortcut" in flat["crossing_methods"]
    settings["name"] = flat["name"]
    if not flat["auth_token"]:
        # Nothing paired: this machine's own settings are all there is to write, and no peer is made.
        return
    peers = settings["peers"]
    peer = peerlist.first_desktop(peers)
    at = peers.index(peer) if peer is not None else None
    if peer is None or peer.get("token") != flat["auth_token"]:
        entry = _peer_entry(flat, flat["auth_token"], flat["port"], own_id)
        held = peer or {}
        # The side is the pair's, settled by `arrangement`, and is not the flat view's to set.
        entry.update(side=held.get("side", ""), side_set_at=held.get("side_set_at", 0), side_by=held.get("side_by", ""))
        if at is not None:
            for zone in settings["zones"]:
                if zone.get("peer") == peer.get("id"):
                    zone["peer"] = ""
            peers[at] = entry
        else:
            peers.append(entry)
        peer = entry
    # Its name and hardware address are learnt on its link: written here only with a new address, which
    # clears what was learnt at the old one, or a save from a window read before one was learnt would
    # put the old one back.
    if flat["mac_host"] != peer.get("host"):
        peer.update(name=flat["paired_with"], hw=flat["mac_hardware_address"], host_pinned=True)
    if pin_address and flat["mac_host"]:
        peer["host_pinned"] = True
    peer.update(host=flat["mac_host"], send=flat["send_to_mac"], allow_drive=flat["allow_mac_to_drive"])
    if flat["port"] != old_port and peer.get("port") == old_port:
        peer["port"] = flat["port"]


# Held around every read-change-write of settings.json, here and by the link's PeerBook (which takes
# this lock), so an id a link has just learnt and a change the window makes cannot cross.
SETTINGS_LOCK = threading.RLock()

_generation_lock = threading.Lock()
_generation = 0


def settings_changed() -> None:
    """Settings.json changed, here (every write goes through `_write_json`) or by another process
    (the window's directory watcher): the books' cached copies are stale."""
    global _generation
    with _generation_lock:
        _generation += 1


class ReadFallbackPeerBook(receiver.PeerBook):
    """The link's PeerBook over settings.json. `load` reads the file, once for every change to it
    (`settings_changed`) for the read-only calls. One read that
    fails (a lock held by a scanner, a save half written) must not raise into a link thread for the
    read-only calls, `peers` and `zones`, which then give the last good copy. `admit` and
    `store_paired` load, change and save, and a copy the window has since changed (it writes
    settings.json directly) would be written back over that change, so a failed read raises there
    and the handshake fails and retries. With no good copy yet, every call raises.

    One lock order: the settings lock first, the responder's lock second. The window holds this
    lock while it asks the responder for its links (`_announce`, `_carry_crossing`, and ten more
    paths), so a responder thread that already holds its own lock (`outer_lock`) never waits for
    this one: its read-only calls try the lock once and otherwise give the last good copy, or with
    none yet raise. A thread not holding the responder's lock waits at most READ_WAIT_SECONDS.
    Waiting in the opposite order can deadlock as a desktop link comes up."""

    READ_WAIT_SECONDS = 0.5

    def __init__(self, load, save, lock=None) -> None:
        super().__init__(self._strict, save, lock if lock is not None else SETTINGS_LOCK)
        self._read_settings = load
        self._last_good = None
        self._good_generation = None

    def _strict(self) -> dict:
        generation = _generation
        settings = self._read_settings()
        self._last_good = copy.deepcopy(settings)
        self._good_generation = generation
        return settings

    def _tolerant(self) -> dict:
        try:
            return self._strict()
        except SettingsFileError:
            # Recovery/checkpoint failures must also revoke an earlier Full snapshot on hooks.
            self._last_good = {"node_mode": {"schema": 1, "role": "recovery",
                                           "reason": "Settings authority needs local recovery"},
                               "peers": [], "zones": []}
            self._good_generation = _generation
            raise
        except Exception:
            if self._last_good is None:
                raise
            LOGGER.warning("Could not read the settings; using the last good copy", exc_info=True)
            return copy.deepcopy(self._last_good)

    def _read_only(self) -> dict:
        """Serve peer and Node authority reads through the same nonblocking cache."""
        # The cached copy serves every read until settings.json changes (`settings_changed`): the
        # sender asks twice per input event and a parse costs 1 to 2 ms. The copy is never handed
        # out to be changed (`peers`, `read`, `zones` and `snapshot` copy).
        if self._good_generation == _generation and self._last_good is not None:
            return self._last_good
        if receiver.on_snapshot_only_thread() and self._last_good is not None:
            return self._last_good
        outer = self.outer_lock
        holds_outer = outer is not None and getattr(outer, "_is_owned", lambda: False)()
        if not self.lock.acquire(timeout=0 if holds_outer else self.READ_WAIT_SECONDS):
            if self._last_good is None:
                raise TimeoutError("The settings lock is held elsewhere and there is no good copy yet")
            LOGGER.warning("The settings lock is held elsewhere; reading the last good copy")
            return copy.deepcopy(self._last_good)
        try:
            return self._tolerant() or {}
        finally:
            self.lock.release()

    def peers(self) -> list:
        return copy.deepcopy(feature_flags.runtime_peers(self._read_only().get("peers") or []))

    def read(self) -> list:
        return self.peers()

    def zones(self) -> list:
        return copy.deepcopy(list(self._read_only().get("zones") or []))

    def snapshot(self) -> tuple[list, list]:
        settings = self._read_only()
        return (copy.deepcopy(feature_flags.runtime_peers(settings.get("peers") or [])),
                copy.deepcopy(list(settings.get("zones") or [])))


def save_config(path: Path, config: Config, *, pin_address=False) -> None:
    payload = config_to_dict(config)
    with SETTINGS_LOCK:
        settings = load_settings(path)
        if config.trigger_key != settings.get("trigger_key"):
            try:
                ways.check_trigger_key(settings, config.trigger_key)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
        old_tokens = [entry.get("token") for entry in settings["peers"]]
        _apply_flat(settings, payload, pin_address=pin_address)
        if old_tokens != [entry.get("token") for entry in settings["peers"]]:
            settings = crossing_state.paired(settings, platform=CROSSING_PLATFORM, own_displays={}, now=time.time())["settings"]
        write_settings(path, settings)


def set_jump_key(path: Path, peer_id: str, value, trigger_key: str) -> dict:
    """Sets or clears one peer's local jump chord after the shared clash checks."""
    with SETTINGS_LOCK:
        settings = load_settings(path)
        entry = next((peer for peer in settings["peers"] if peer["id"] == peer_id), None)
        if entry is None:
            raise ConfigError(N_("That computer is no longer paired with this computer. Pair them again."))
        try:
            entry["jump_key"] = ways.check_jump_key(settings, peer_id, value, trigger_key) or ""
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        write_settings(path, settings)
        return copy.deepcopy(entry)


def write_settings(path: Path, settings: dict) -> None:
    """The settings as the link changed them (an id learnt, an address, `linked`), written atomically."""
    settings = copy.deepcopy(settings)
    if feature_flags.AUDIO_FOLLOW_ENABLED or 'audio_follow' in settings:
        settings['audio_follow'] = audio_product.desktop_preferences(settings.get('audio_follow'))
    if any("in_use" in entry and not isinstance(entry["in_use"], bool) for entry in settings.get("peers", []) if isinstance(entry, dict)):
        raise SettingsFileError(f"{path} has a peer in_use that is not true or false")
    peerlist.normalise_phones(settings)
    for entry in settings.get("peers", []):
        if isinstance(entry, dict) and feature_flags.phone_peer_allowed(entry):
            entry["desktop_context"] = context_permissions(entry.get("desktop_context"))
    if any("jump_key" in entry and (not isinstance(entry["jump_key"], str)
                                    or (entry["jump_key"] and not ways.valid_jump_key(entry["jump_key"])))
           for entry in settings.get("peers", []) if isinstance(entry, dict)):
        raise SettingsFileError(f"{path} has a peer jump_key that is not a recorded modifier chord")
    _write_json(path, settings)


def node_transaction(path: Path, transform) -> dict:
    with SETTINGS_LOCK:
        if portable_runtime.enabled():
            raise SettingsFileError('Node mode is not available in portable Beamer')
        try:
            return node_storage.transaction(path, transform)
        except (ValueError, OSError) as exc:
            raise SettingsFileError(str(exc)) from exc


def set_audio_follow(path: Path, config: dict) -> dict:
    with SETTINGS_LOCK:
        settings = load_settings(path)
        settings['audio_follow'] = audio_product.desktop_preferences(config)
        write_settings(path, settings)
        return copy.deepcopy(settings['audio_follow'])


def _without_profile_state(settings: dict) -> dict:
    result = copy.deepcopy(settings)
    for name in ("crossing_own", "crossing_desk", "crossing_own_unreadable", "crossing_desk_unreadable",
                 "_crossing_profiles_upgrade_pending", profile_preferences.KEY):
        result.pop(name, None)
    return result


def _backup_before_profile_upgrade(path: Path) -> None:
    """Keep the exact upgrade source; a portable rollback stays encrypted."""
    portable = portable_runtime.enabled()
    backup = path.with_name("settings.beamer.before-1.6.0" if portable else "settings.json.before-1.5.5")
    if portable and backup.exists():
        return
    if portable:
        raw = _portable_store(path).read()
    else:
        try:
            source = path.read_bytes()
        except FileNotFoundError:
            return
        raw = json.loads(source)
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return
    own, desk = raw.get("crossing_own"), raw.get("crossing_desk")
    if profiles._local_shape(own, desk):
        if all(all(key in profile for key in (
                "mode", "zones", "zone_registers", "notch_registers"))
                for profile in desk["profiles"].values()):
            return
        if not portable:
            backup = path.with_name("settings.json.before-1.6.0")
    if backup.exists():
        return
    temporary_path = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{backup.name}.", dir=path.parent)
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        shutil.copyfile(path, temporary_path)
        try:
            # Windows rename refuses replacement and works on FAT32/exFAT too.
            if os.name == "nt":
                os.rename(temporary_path, backup)
            else:
                os.link(temporary_path, backup)
        except FileExistsError:
            pass
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def set_own(path: Path, **fields) -> None:
    """Writes fields that belong to this PC rather than to a peer (`port`, `hide_addresses`) straight into the
    settings, which works with no machine paired and leaves every peer entry as it is."""
    with SETTINGS_LOCK:
        settings = load_settings(path)
        settings.update(fields)
        _write_json(path, settings)


def learned_fields(path: Path) -> dict:
    """What links write into the first peer's entry, in the flat view's names: its token, address,
    hardware address and name, the two direction switches, and the shared layout."""
    with SETTINGS_LOCK:
        flat = _flat_from_settings(load_settings(path))
    # With no peer there is nothing for links to have written, and the flat view has no such fields.
    fallback = default_config()
    return {name: flat[name] if name in flat else getattr(fallback, name) for name in LEARNED}


# What links and a fold write while the window holds its flat view.
LEARNED = ("auth_token", "mac_host", "mac_hardware_address", "paired_with", "send_to_mac", "allow_mac_to_drive",
           "layout", "layout_set_at", "layout_by")
# The ones a link writes while the window is not looking, which a save must never overwrite.
LINK_WRITTEN = ("mac_host", "mac_hardware_address", "paired_with")


def set_peer_hardware_address(path: Path, peer: str, address: str) -> bool:
    """Writes a peer's hardware address, as learnt from the ARP table; True when it changed."""
    with SETTINGS_LOCK:
        settings = load_settings(path)
        entry = next((item for item in settings["peers"] if item.get("id") == peer), None)
        if entry is None or entry.get("port") == 0 or entry.get("hw") == address:
            return False
        entry["hw"] = address
        _write_json(path, settings)
        return True


def set_peer_desk_power(path: Path, token: str, key: str, value: bool) -> dict:
    if type(value) is not bool or key not in dict(desk_power.permission_choices()):
        raise ConfigError(N_("Power permission is unavailable or invalid"))
    with SETTINGS_LOCK:
        settings = load_settings(path)
        try:
            grant = desk_power.write_permissions(settings, token, key, value)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        write_settings(path, settings)
        return grant

def set_mobile_shortcuts(path: Path, items) -> dict:
    """Save this desktop's phone shortcuts, advancing the revision only for a change."""
    with SETTINGS_LOCK:
        settings = load_settings(path)
        try:
            settings["mobile_shortcuts"] = desktop_shortcuts_wire.saved(settings.get("mobile_shortcuts"), items)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        write_settings(path, settings)
        return copy.deepcopy(settings["mobile_shortcuts"])


def set_peer_desktop_context(path: Path, peer_id: str, **choices) -> dict:
    """Change this PC's local sharing grant; it never joins synced settings."""
    if not choices or any(name not in context_permissions(None) or type(value) is not bool
                          for name, value in choices.items()):
        raise ConfigError("only desktop context choices can be switched, each on or off")
    with SETTINGS_LOCK:
        settings = load_settings(path)
        entry = next((peer for peer in settings["peers"] if peer["id"] == peer_id), None)
        if entry is None:
            raise ConfigError(N_("That computer is no longer paired with this computer. Pair them again."))
        entry["desktop_context"] = context_permissions({**context_permissions(entry.get("desktop_context")), **choices})
        write_settings(path, settings)
        return copy.deepcopy(entry["desktop_context"])


def set_ways(path: Path, peer: str, *, side=None, methods, parts, corner, live=None, capable=()) -> bool:
    """Save local intent through the shared crossing event; side belongs to the picture."""
    with SETTINGS_LOCK:
        settings = load_settings(path)
        entry = next((item for item in settings["peers"] if item.get("id") == peer), None)
        if entry is None:
            raise ConfigError(N_("That computer is not paired with this computer. Pair them first."))
        outcome = crossing_state.edit_ways(
            settings, peer, platform=CROSSING_PLATFORM, edge=bool(set(methods) & {"edge", "part"}),
            thirds=list(ways.PARTS) if "edge" in methods else parts,
            corner="corner" in methods, corner_at=corner, live=live, gone=None,
            now=time.time(), capable=capable)
        _write_json(path, outcome["settings"])
        return entry.get("side", "") != ways._entry(outcome["settings"], peer).get("side", "")


def share_side(path: Path, side: str, thirds: dict) -> list:
    """Compatibility no-op: placement and thirds now allocate shared edges."""
    return []


def settle_presence(path: Path, live, gone):
    """Compatibility no-op: picture peers keep intent through link changes."""
    return False, []


def apply_arrangement(path: Path, peer: str, edge: str, set_at: int, by: str, way_back=None, way_back_by=None,
                      live=None, capable=()):
    """Compatibility entry point for capability-aware arrangement reception."""
    with SETTINGS_LOCK:
        settings = load_settings(path)
        outcome = crossing_state.receive_arrangement(
            settings, peer, {"edge": edge, "set_at": set_at, "by": protocol.read_id(by),
                             "way_back": way_back, "way_back_by": protocol.read_id(way_back_by)},
            platform=CROSSING_PLATFORM, capable=capable, live=live, gone=None, now=time.time())
        if outcome["changed"]:
            _write_json(path, outcome["settings"])
        return outcome["changed"], []
