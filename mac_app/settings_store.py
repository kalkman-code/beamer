"""The Mac's settings.json (WIRE.md section 1) and the migration from 1.4.x's config.json.

The app above this layer still speaks Config, so the file is read into the shape 1.4.x had, with
the first desktop feeding host and auth_token; settings.json holds the rest (other peers, zones) for the steps
that follow. config.json is only ever read, so a downgrade finds its settings as they were.
"""

import base64
import binascii
import copy
import dataclasses
import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from core.file_transfer import valid_receive_peers

import config as config_module
from core import effects, crossing_designs, custom_colours, media_key_policy
from core.settings_catalogue import CONTROL_DEFAULTS, merged_crossing_controls
from core import crossing_gate as crossing_gate_module, crossing_state
from core import clipboard as clipboard_core
from core.desktop_context_wire import permissions as context_permissions
from core import ignored
from core import peerlist, feature_flags, desk_power
from core import protocol
from core.i18n import N_, tr
from core import receiver
from core import return_edge
from core import ways
from core import profiles
from core import profile_preferences
from core import desktop_shortcuts_wire
from core import phone_zone
from core import pinned_portal
from core import audio_product
from core import beam_source
from core import display_peers
from core import input_mode_audit
from core import node_mode, node_storage

from crossing import CORNERS, EDGES, GLOW_COLOURS, GLOW_STYLES, HAPTIC_FEELS, HAPTIC_STEPS, METHODS, NOTCH_STYLES
import dock_visibility
from key_codes import KEY_NAME_TO_CODE
from core.wol import parse_mac


LOGGER = logging.getLogger(__name__)

try:
    PROFILE_APP_VERSION = (Path(os.environ.get("RESOURCEPATH") or Path(__file__).resolve().parent.parent)
                           / "VERSION").read_text().strip()
except OSError:
    PROFILE_APP_VERSION = profiles.APP_VERSION

APP_SUPPORT_DIRECTORY = Path.home() / "Library" / "Application Support" / "Beamer"
DEFAULT_SETTINGS_PATH = APP_SUPPORT_DIRECTORY / "settings.json"
LEGACY_FILE = "config.json"

SCHEMA = 6
MAX_PEERS = 32
# What moves out of `crossing` into the peer and the zones once a peer exists (WIRE.md sections 1 and 8).
MOVED_CROSSING = ("methods", "edge", "edge_parts", "corner", "arrangement_set_at")
ZONE_KINDS = tuple(method for method in METHODS if method != "shortcut")
# Fields settings.json has that Config has no name for; everything else in it is Config's own.
SETTINGS_ONLY = ("schema", "machine_id", "name", "port", "shortcut", "migrated_token_sha256", "peers", "zones", "crossing",
                 "shake_animation",
                 "mobile_ever_paired",
                 "node_mode", "node_children", "node_revocations", "node_revoked_permissions",
                 "node_parent_snapshot", "node_child_revocations", "node_proposals",
                 "layout", "layout_set_at", "layout_by", "show_in_dock", "show_in_tray", "tray_response_time", "sidebar_by_task",
                 "files_receive", "files_receive_peers", "files_max_mib", "files_destination", "clipboard_file_paste", "clipboard_file_paste_max_mb",
                 "phone_zone", "mobile_shortcuts", "pinned_portal", "audio_follow", "clipboard_send_enabled",
                 "clipboard_receive_enabled", "clipboard_excluded_apps", "beam_source", "dismissed_update_version", "display_peers", "portal_peek_enabled",
                 "crossing_resistance", "screen_landing")
SETTINGS_ONLY += (profile_preferences.KEY,)
CLIPBOARD_DEFAULTS = {"clipboard_send_enabled": True, "clipboard_receive_enabled": True,
                      "clipboard_excluded_apps": list(clipboard_core.DEFAULT_EXCLUSIONS)}
FILE_DEFAULTS = {"files_receive": True, "files_receive_peers": [], "files_max_mib": 1024,
                 "files_destination": str(Path.home() / "Downloads" / "Beamer"),
                 "clipboard_file_paste": False, "clipboard_file_paste_max_mb": 50}
PHONE_ZONE_DEFAULTS = {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"}
PHONE_ZONE_POSITIONS = frozenset(("left", "right", "top", "bottom", "top_left", "top_right",
                                  "bottom_left", "bottom_right"))
PHONE_ZONE_SIZES = frozenset(phone_zone.SIZES)
PEER_DEFAULTS = {
    "id": "", "name": "", "platform": "", "token": "", "host": "", "port": 0, "hw": "", "send": True,
    "allow_drive": True, "in_use": True, "side": "", "side_set_at": 0, "side_by": "", "paired_with": [], "paired_at": 0,
    "linked": False, "from_1_4": False, "jump_key": "", "desktop_context": context_permissions(None),
}


class SettingsError(Exception):
    pass


def _normalise_phone_zone(config):
    try:
        result = phone_zone.normalise(config)
    except (TypeError, ValueError) as exc:
        raise SettingsError("Phone zone settings are invalid") from exc
    if not isinstance(result, dict) or set(result) != set(PHONE_ZONE_DEFAULTS):
        raise SettingsError("Phone zone settings are invalid")
    if (type(result["enabled"]) is not bool or not isinstance(result["screen_id"], str)
            or not result["screen_id"] or result["position"] not in PHONE_ZONE_POSITIONS
            or result["size"] not in PHONE_ZONE_SIZES):
        raise SettingsError("Phone zone settings are invalid")
    return result


def _validate_display_peers(value):
    if (not isinstance(value, dict) or set(value) != {"host_displays", "assignments"}
            or not isinstance(value.get("host_displays"), dict)
            or not ways._valid_tile_displays({"displays": value.get("host_displays")})
            or not isinstance(value.get("assignments"), dict) or len(value["assignments"]) > 16):
        raise SettingsError("VM display assignments are invalid")
    for display, binding in value["assignments"].items():
        if (not display_peers._key(display) or not isinstance(binding, dict)
                or set(binding) != {"peer", "target_display", "peer_displays"}
                or protocol.read_id(binding.get("peer")) is None
                or not display_peers._key(binding.get("target_display"))
                or not isinstance(binding.get("peer_displays"), dict)
                or not ways._valid_tile_displays({"displays": binding.get("peer_displays")})):
            raise SettingsError("VM display assignments are invalid")


def _b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text, length):
    """The bytes of a b64 text of exactly `length` bytes, or None; one spelling only (WIRE.md, Encodings)."""
    if not isinstance(text, str):
        return None
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    return data if len(data) == length and _b64(data) == text else None


def is_machine_id(text):
    data = _unb64(text, 16)
    return data is not None and any(data)


def new_machine_id():
    while True:
        data = secrets.token_bytes(16)
        if any(data):
            return _b64(data)


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def editable_default_config():
    return config_module.Config(
        # Learned by pairing. Nothing about the PC is known on a fresh install.
        host="",
        port=protocol.DEFAULT_PORT,
        auth_token="",
        trigger_key="alt_r",
        double_tap_ms=300,
        key_map=dict(config_module.DEFAULT_KEY_MAP),
        reconnect_interval_s=2.0,
        trigger_style="double_tap",
        pc_name="",
        mac_address="",
        send_to_windows=True,
        allow_windows_to_drive=True,
        check_updates=True,
        hide_addresses=False,
        language="auto",
        ui_font="default",
        keyboard_sync=False,
        disable_awdl_while_linked=False,
        local_control_enabled=True,
        shared_pointer_mode=False,
        crossing_excluded_apps=[],
        hide_idle_pointer=True,
        same_on_both=False,
        same_set_at=0,
        same_groups=[],
        same_by="",
        same_stamps={},
        design_set_at=0,
        design_by="",
        design_follow_peer="",
        pointer_speed=1.0,
        scroll_speed=1.0,
        reverse_scroll=False,
        appearance="system",
        ignored_inputs=[],
        escape_home=False,
        mouse_only=False,
    )


def config_to_raw(cfg):
    return {
        "host": cfg.host,
        "port": cfg.port,
        "auth_token": cfg.auth_token,
        "trigger_key": cfg.trigger_key,
        "double_tap_ms": cfg.double_tap_ms,
        "key_map": config_module.key_map_style(cfg.key_map) or dict(cfg.key_map),
        "reconnect_interval_s": cfg.reconnect_interval_s,
        "trigger_style": cfg.trigger_style,
        "crossing_modifier": cfg.crossing_modifier,
        "application_shortcuts": dict(cfg.application_shortcuts),
        "crossing": {
            **cfg.crossing,
            "methods": list(cfg.crossing["methods"]),
            "edge_parts": list(cfg.crossing["edge_parts"]),
        },
        "pc_name": cfg.pc_name,
        "mac_address": cfg.mac_address,
        "send_to_windows": cfg.send_to_windows,
        "allow_windows_to_drive": cfg.allow_windows_to_drive,
        "check_updates": cfg.check_updates,
        "hide_addresses": cfg.hide_addresses,
        "language": cfg.language,
        "ui_font": cfg.ui_font,
        "keyboard_sync": cfg.keyboard_sync,
        "disable_awdl_while_linked": cfg.disable_awdl_while_linked,
        "local_control_enabled": cfg.local_control_enabled,
        "shared_pointer_mode": cfg.shared_pointer_mode,
        "crossing_excluded_apps": list(cfg.crossing_excluded_apps),
        "hide_idle_pointer": cfg.hide_idle_pointer,
        "same_on_both": cfg.same_on_both,
        "same_set_at": cfg.same_set_at,
        "same_groups": list(cfg.same_groups),
        "same_by": cfg.same_by,
        "same_stamps": {key: list(pair) for key, pair in cfg.same_stamps.items()},
        "design_set_at": cfg.design_set_at,
        "design_by": cfg.design_by,
        "design_follow_peer": cfg.design_follow_peer,
        "pointer_speed": cfg.pointer_speed,
        "scroll_speed": cfg.scroll_speed,
        "reverse_scroll": cfg.reverse_scroll,
        "cursor_concealment": cfg.cursor_concealment,
        "appearance": cfg.appearance,
        "ignored_inputs": list(cfg.ignored_inputs),
        "input_mode": cfg.input_mode,
        "independent_sources": cfg.independent_sources,
        "keyboard_source": cfg.keyboard_source,
        "pointer_source": cfg.pointer_source,
        "key_routes": copy.deepcopy(cfg.key_routes),
        "key_route_sources": copy.deepcopy(cfg.key_route_sources),
        "media_route_mode": cfg.media_route_mode,
        "mouse_back_home": cfg.mouse_back_home,
        "home_pill": cfg.home_pill,
        "mouse_forward_cycle": cfg.mouse_forward_cycle,
        "escape_home": cfg.escape_home,
        "virtual_desktops": copy.deepcopy(cfg.virtual_desktops),
        "mouse_only": cfg.mouse_only,
    }


def _corner_edge(corner):
    """The Mac's corner crossing always left by the corner's left or right edge (crossing.py); only the
    way home used the side, and that is the entry's `side`, not the zone's."""
    return corner.split("_")[1]


def _zones_for(peer_id, crossing):
    """One zone of each kind for a peer, from the crossing methods 1.4.x had (WIRE.md section 8)."""
    corner = crossing["corner"]
    wanted = [
        {"peer": peer_id, "kind": "edge"},
        {"peer": peer_id, "kind": "part", "parts": list(crossing["edge_parts"])},
        {"peer": peer_id, "kind": "corner", "corner": corner, "edge": _corner_edge(corner)},
        {"peer": peer_id, "kind": "notch"},
    ]
    methods = crossing["methods"]
    for zone in wanted:
        # The whole edge covers its thirds, so both on would be two zones over one stretch.
        if zone["kind"] not in methods or (zone["kind"] == "part" and "edge" in methods):
            zone["off"] = True
    return wanted


def _apply_zones(zones, peer_id, crossing):
    """Bring the peer's own zone of each kind to the crossing choices, keeping anything else in the list."""
    result = list(zones)
    for new in _zones_for(peer_id, crossing):
        for index, zone in enumerate(result):
            if zone.get("peer") == peer_id and zone.get("kind") == new["kind"]:
                merged = {**zone, **{key: value for key, value in new.items() if key != "off"}}
                merged.pop("aside", None)
                if new.get("off"):
                    merged["off"] = True
                else:
                    merged.pop("off", None)
                result[index] = merged
                break
        else:
            result.append(new)
    return result


def _crossing_from_zones(settings, peer):
    """The crossing choices the zones and `shortcut` stand for, read for one peer."""
    if isinstance(peer.get("ways"), dict):
        intent = ways.ways(settings, peer["id"])
        return dict(methods=(["shortcut"] if settings["shortcut"] else []) + intent["methods"],
                    edge=peer["side"] or config_module.DEFAULT_CROSSING["edge"],
                    edge_parts=intent["parts"], corner=intent["corner"],
                    arrangement_set_at=peer["side_set_at"])
    mine = {}
    for zone in settings["zones"]:
        if zone.get("peer") == peer["id"] and zone.get("kind") in ZONE_KINDS:
            mine.setdefault(zone["kind"], zone)
    parts = mine.get("part", {}).get("parts")
    corner = mine.get("corner", {}).get("corner")
    return {
        "methods": (["shortcut"] if settings["shortcut"] else [])
                   + [kind for kind in ZONE_KINDS if kind in mine and mine[kind].get("off") is not True],
        "edge": peer["side"] or config_module.DEFAULT_CROSSING["edge"],
        "edge_parts": list(parts) if isinstance(parts, list) and parts else list(config_module.DEFAULT_CROSSING["edge_parts"]),
        "corner": corner if corner in CORNERS else config_module.DEFAULT_CROSSING["corner"],
        "arrangement_set_at": peer["side_set_at"],
    }


def raw_from_settings(settings):
    """settings.json in config.json's shape, with the first desktop standing in for the one PC."""
    raw = {name: copy.deepcopy(value) for name, value in settings.items() if name not in SETTINGS_ONLY}
    from core import crossing_resistance, screen_options
    crossing = dict(settings["crossing"])
    crossing[crossing_resistance.KEY] = crossing_resistance.normalise(settings.get(crossing_resistance.KEY))
    crossing[screen_options.LANDING] = screen_options.normalise_landing(settings.get(screen_options.LANDING))
    peer = peerlist.first_desktop(settings["peers"])
    if peer is not None:
        raw.update(
            host=peer["host"], port=peer["port"], auth_token=peer["token"], pc_name=peer["name"],
            mac_address=peer["hw"], send_to_windows=peer["send"], allow_windows_to_drive=peer["allow_drive"],
        )
        crossing.update(_crossing_from_zones(settings, peer))
    else:
        raw.update(
            host="", port=settings["port"], auth_token="", pc_name="", mac_address="",
            send_to_windows=True, allow_windows_to_drive=True,
        )
    raw["crossing"] = crossing
    return raw


def _entry_from_config(cfg, machine_id):
    """The peer entry a 1.4.x pairing becomes: no id until the first link, and never linked."""
    crossing = cfg.crossing
    stamp = crossing["arrangement_set_at"]
    return {
        "id": "", "name": cfg.pc_name, "platform": "windows", "token": cfg.auth_token, "host": cfg.host,
        "port": cfg.port, "hw": cfg.mac_address, "send": cfg.send_to_windows, "allow_drive": cfg.allow_windows_to_drive,
        "side": crossing["edge"], "side_set_at": stamp, "side_by": machine_id if stamp else "",
        "paired_with": [], "paired_at": 0, "linked": False, "from_1_4": True,
    }


def _rename_zones(zones, old, new):
    return [{**zone, "peer": new} if zone.get("peer") == old else zone for zone in zones]


def _merge_config(base, cfg, *, pin_address=False):
    """`base` with `cfg`'s pairing fields in the first desktop and the rest by name."""
    settings = copy.deepcopy(base)
    raw = config_to_raw(cfg)
    machine_id = settings["machine_id"]
    for name, value in raw.items():
        if name not in ("host", "port", "auth_token", "pc_name", "mac_address", "send_to_windows",
                        "allow_windows_to_drive", "crossing"):
            settings[name] = value
    settings["shortcut"] = "shortcut" in cfg.crossing["methods"]
    crossing = {name: value for name, value in raw["crossing"].items()}
    peers, zones = settings["peers"], settings["zones"]
    peer = peerlist.first_desktop(peers)
    at = peers.index(peer) if peer is not None else None
    if not cfg.auth_token:
        if at is not None:
            gone = peers.pop(at)
            settings["zones"] = [zone for zone in zones if zone.get("peer") != gone["id"]]
    elif peer is None or peer["token"] != cfg.auth_token:
        entry = _entry_from_config(cfg, machine_id)
        if at is not None:
            zones = _rename_zones(zones, peer["id"], "")
            peers[at] = entry
        else:
            peers.append(entry)
        settings["zones"] = _apply_zones(zones, "", crossing)
    else:
        # A machine's side and zones are written by `set_ways` and `arrangement` only: the flat view
        # mirrors the first machine's, and one read before another machine's arrangement landed
        # would otherwise put the old side back.
        # Its name and hardware address are learnt on its link: written here only with a new address,
        # which clears what was learnt at the old one, or a save from a window read before one was
        # learnt would put the old one back.
        if cfg.host != peer.get("host"):
            peer.update(name=cfg.pc_name, hw=cfg.mac_address, host_pinned=True)
        peer.update(host=cfg.host, port=cfg.port, send=cfg.send_to_windows, allow_drive=cfg.allow_windows_to_drive)
    chosen = peerlist.first_desktop(peers)
    if pin_address and chosen is not None and chosen.get("host"):
        chosen["host_pinned"] = True
    settings["crossing"] = {
        name: value for name, value in crossing.items()
        if name not in ("crossing_resistance", "screen_landing")
        and not (peerlist.first_desktop(peers) is not None and name in MOVED_CROSSING)
    }
    return settings


class SettingsStore:
    """`path` is settings.json. Given a config.json instead (the name 1.4.x used), the settings go
    beside it and that file is what gets migrated."""

    def __init__(self, path=None):
        path = Path(path).expanduser() if path else DEFAULT_SETTINGS_PATH
        self.legacy_path = path.with_name(LEGACY_FILE)
        self.path = path.with_name("settings.json") if path.name == LEGACY_FILE else path
        # Held around every change to the file, and by the links around theirs (PeerBook.lock), so
        # an id learnt on a link thread and a save from the window cannot cross.
        self.lock = threading.RLock()
        self._cache = None
        self.on_change = None
        self.profile_load_notes = set()
        self._profile_load_notes_seen = set()
        # The token of the first machine in the flat settings last handed out by load() or save(),
        # which is what a window holds until it reads them again.
        self._handed_token = ""

    def current(self):
        """The settings as this process holds them: read once, then kept in step with every save,
        so the links can look at the peers a few times a second without reading the file."""
        with self.lock:
            if self._cache is None:
                self.load_settings()
            return self._cache

    def usable(self):
        with self.lock:
            try:
                return copy.deepcopy(self.current())
            except SettingsError as exc:
                raise ValueError(str(exc)) from exc

    def book(self):
        """A PeerBook over these settings, for the links."""
        return receiver.PeerBook(self.current, self.save_settings, self.lock)

    def set_files(self, **changes):
        if not changes or set(changes) - set(FILE_DEFAULTS):
            raise SettingsError("Unknown file transfer setting")
        with self.lock:
            settings = copy.deepcopy(self.current())
            if changes.get("files_receive") is False:
                settings["files_receive_peers"] = []
            settings.update(changes)
            return self.save_settings(settings)

    def set_phone_zone(self, config):
        """Persist the Mac's local drop target."""
        with self.lock:
            settings = copy.deepcopy(self.current())
            settings["phone_zone"] = _normalise_phone_zone(config)
            return self.save_settings(settings)

    def set_mobile_shortcuts(self, items):
        """Persist the desktop shortcut list Pocket shows; the revision rises when it changed."""
        with self.lock:
            settings = copy.deepcopy(self.current())
            try:
                settings["mobile_shortcuts"] = desktop_shortcuts_wire.saved(settings.get("mobile_shortcuts"), items)
            except ValueError as exc:
                raise SettingsError(str(exc)) from exc
            return self.save_settings(settings)

    def set_portal_peek(self, enabled):
        if type(enabled) is not bool:
            raise SettingsError('Portal screen sharing must be on or off')
        with self.lock:
            settings = copy.deepcopy(self.current())
            settings['portal_peek_enabled'] = enabled
            return self.save_settings(settings)

    def set_pinned_portal(self, config):
        with self.lock:
            settings = copy.deepcopy(self.current())
            settings["pinned_portal"] = pinned_portal.normalise(config)
            return self.save_settings(settings)

    def set_display_peer(self, display, peer, target_display=None):
        """Viewer assignments are local settings, separate from profiles and shared ways."""
        with self.lock:
            settings, reason = display_peers.assign(self.current(), display, peer, target_display)
            if reason:
                raise SettingsError(reason)
            return self.save_settings(settings)

    def set_audio_follow(self, config):
        with self.lock:
            settings = copy.deepcopy(self.current())
            settings['audio_follow'] = audio_product.desktop_preferences(config)
            self.save_settings(settings)
            return copy.deepcopy(self.current()['audio_follow'])

    def clipboard_settings(self):
        with self.lock:
            settings = self.current()
            return {"send_enabled": settings["clipboard_send_enabled"],
                    "receive_enabled": settings["clipboard_receive_enabled"],
                    "excluded_apps": list(settings["clipboard_excluded_apps"])}

    def set_clipboard_settings(self, **changes):
        if not changes or set(changes) - {name.removeprefix("clipboard_") for name in CLIPBOARD_DEFAULTS}:
            raise SettingsError("Unknown clipboard setting")
        with self.lock:
            settings = copy.deepcopy(self.current())
            settings.update({"clipboard_" + name: value for name, value in changes.items()})
            self.save_settings(settings)
            return self.clipboard_settings()

    def load(self):
        return self._config(self.load_settings())

    def take_profile_load_note(self, note):
        with self.lock:
            if note not in self.profile_load_notes:
                return False
            self.profile_load_notes.remove(note)
            self._profile_load_notes_seen.add(note)
            return True

    def add_peer(self, entry, replaced=None):
        """Stores a pairing (`PairingService`'s `store`): `entry` joins the peers, taking the place
        of `replaced` when there is one. Raises SettingsError, writing nothing, if it cannot be saved."""
        with self.lock:
            settings = copy.deepcopy(self.current())
            first_picture = set(settings.get("layout", {})) <= {settings["machine_id"]}
            if replaced is not None:
                held = next((peer for peer in settings["peers"] if peer["token"] == replaced.get("token")), None)
                # The snapshot `replaced` came from was taken before this lock: it may have changed
                # or gone since (WIRE.md section 6, item 4).
                if held is None or held["id"] != replaced.get("id") or held["linked"] != replaced.get("linked"):
                    raise SettingsError("the machine being replaced changed while pairing")
            peerlist.add_peer(settings, entry, replaced)
            if first_picture:
                settings["layout"] = {}
            outcome = crossing_state.paired(settings, platform="mac", own_displays={}, now=time.time())
            self.save_settings(outcome["settings"])

    def set_peer(self, token, **switches):
        """Turns a local peer switch on or off for the machine holding `token`; returns
        its entry, None when no machine holds it."""
        if not switches or any(name not in ("send", "allow_drive", "in_use", "host_pinned") or not isinstance(value, bool) for name, value in switches.items()):
            raise SettingsError("only send, allow_drive, in_use and host_pinned can be switched, each on or off")
        with self.lock:
            settings = copy.deepcopy(self.current())
            entry = next((peer for peer in settings["peers"] if peer["token"] == token), None)
            if entry is None:
                return None
            entry.update(switches)
            return copy.deepcopy(next(peer for peer in self.save_settings(settings)["peers"] if peer["token"] == token))

    def set_jump_key(self, peer_id, value, trigger_key):
        """Sets or clears one peer's local jump chord after the shared clash checks."""
        with self.lock:
            settings = copy.deepcopy(self.current())
            entry = next((peer for peer in settings["peers"] if peer["id"] == peer_id), None)
            if entry is None:
                raise SettingsError(N_("that machine is no longer paired with this Mac"))
            try:
                entry["jump_key"] = ways.check_jump_key(settings, peer_id, value, trigger_key) or ""
            except ValueError as exc:
                raise SettingsError(str(exc)) from exc
            return copy.deepcopy(next(peer for peer in self.save_settings(settings)["peers"] if peer["id"] == peer_id))

    def remove_peer(self, token):
        """Removes the machine holding `token`, with its zones, and returns its entry; None when
        no machine holds it."""
        runtime = getattr(self, "group_runtime", None)
        if runtime is not None:
            runtime.forget_pair(token)
        with self.lock:
            settings = copy.deepcopy(self.current())
            removed = peerlist.remove_peer(settings, token)
            if removed is not None:
                self.save_settings(settings)
            return removed

    def set_peer_desk_power(self, token, key, value):
        if type(value) is not bool or key not in dict(desk_power.permission_choices()):
            raise SettingsError(N_("Power permission is unavailable or invalid"))
        with self.lock:
            settings = copy.deepcopy(self.current())
            try:
                grant = desk_power.write_permissions(settings, token, key, value)
            except ValueError as exc:
                raise SettingsError(str(exc)) from exc
            self.save_settings(settings)
            return grant

    def set_peer_desktop_context(self, peer_id, **choices):
        """Change this Mac's local sharing grant; it never joins synced settings."""
        if not choices or any(name not in context_permissions(None) or type(value) is not bool
                              for name, value in choices.items()):
            raise SettingsError("only desktop context choices can be switched, each on or off")
        with self.lock:
            settings = copy.deepcopy(self.current())
            entry = next((peer for peer in settings["peers"] if peer["id"] == peer_id), None)
            if entry is None:
                raise SettingsError(N_("that machine is no longer paired with this Mac"))
            entry["desktop_context"] = context_permissions({**context_permissions(entry.get("desktop_context")), **choices})
            self.save_settings(settings)
            return copy.deepcopy(entry["desktop_context"])

    def set_ways(self, peer, *, side=None, methods, parts, corner, live=None, gone=None, capable=()):
        """Compatibility controls write local intent; the picture alone supplies the side."""
        with self.lock:
            try:
                outcome = crossing_state.edit_ways(self.current(), peer, platform="mac",
                    edge=bool(set(methods) & {"edge", "part"}),
                    thirds=list(ways.PARTS) if "edge" in methods else parts,
                    corner="corner" in methods, corner_at=corner, notch="notch" in methods,
                    live=live, gone=gone, now=time.time(), capable=capable)
            except (KeyError, ValueError) as exc:
                raise SettingsError(N_("that machine is no longer paired with this Mac")) from exc
            self.save_settings(outcome["settings"])
            return False

    def share_side(self, side, thirds):
        """Split one side's zones under the store lock, returning every machine whose zones changed."""
        with self.lock:
            settings = copy.deepcopy(self.current())
            changed = ways.share(settings, side, thirds, kinds=ZONE_KINDS)
            self.save_settings(settings)
            return changed

    def set_hardware(self, peer, address):
        """Writes the hardware address learnt for a machine (wake-on-LAN); True when it changed."""
        address = parse_mac(address)
        if address is None:
            return False
        with self.lock:
            settings = copy.deepcopy(self.current())
            entry = next((item for item in settings["peers"] if item["id"] == peer), None)
            if entry is None or entry.get("port") == 0 or entry["hw"] == address:
                return False
            entry["hw"] = address
            self.save_settings(settings)
            return True

    def settle_presence(self, live, gone):
        """Presence has no saved history in the picture model."""
        return False, []

    def arrangement(self, peer, edge, set_at, by, way_back=None, way_back_by=None, live=None,
                    gone=None, capable=()):
        """Retain return status, taking side stamps only from old peers."""
        with self.lock:
            outcome = crossing_state.receive_arrangement(self.current(), peer,
                dict(edge=edge, set_at=set_at, by=protocol.read_id(by), way_back=way_back,
                     way_back_by=protocol.read_id(way_back_by)), platform="mac", capable=capable,
                live=live, gone=gone, now=time.time())
            if outcome["changed"]:
                self.save_settings(outcome["settings"])
            return outcome["changed"], []

    def save(self, raw, settings_changes=None, remove_settings=(), *, pin_address=False):
        try:
            cfg = config_module.parse_config(raw)
        except (config_module.ConfigError, TypeError, ValueError, OverflowError) as exc:
            raise SettingsError(str(exc)) from exc
        self._validate(cfg)
        with self.lock:
            handed = self._handed_token
            base = self.load_settings()
            self._config(base)
            if cfg.trigger_key != base.get("trigger_key"):
                try:
                    ways.check_trigger_key(base, cfg.trigger_key)
                except ValueError as exc:
                    raise SettingsError(str(exc)) from exc
            cfg = self._without_stale_pairing(cfg, base, handed)
            if settings_changes:
                base.update(copy.deepcopy(settings_changes))
            for key in remove_settings:
                base.pop(key, None)
            return self._config(self.save_settings(_merge_config(base, cfg, pin_address=pin_address)))

    @staticmethod
    def _without_stale_pairing(cfg, base, handed):
        """A caller that still holds the flat settings from before the first machine changed (a
        pairing stored from the pairing service's thread, a removal) would have its old machine
        written back over the new one, or the new one popped if there had been none. Its machine
        fields are the file's own then; everything else it changed is kept."""
        desktop = peerlist.first_desktop(base["peers"])
        first = desktop["token"] if desktop is not None else ""
        if cfg.auth_token == first or cfg.auth_token != handed:
            return cfg
        current = raw_from_settings(base)
        return dataclasses.replace(
            cfg, host=current["host"], port=current["port"], auth_token=current["auth_token"], pc_name=current["pc_name"],
            mac_address=current["mac_address"], send_to_windows=current["send_to_windows"],
            allow_windows_to_drive=current["allow_windows_to_drive"],
        )

    def load_settings(self):
        """The whole of settings.json, made from config.json on the first start and kept in step with it after."""
        with self.lock:
            files = self._file_state()
            if self._cache is not None and files == getattr(self, "_loaded_files", None):
                return copy.deepcopy(self._cache)
            if self.path.exists():
                try:
                    guarded = node_storage.read_document(self.path)
                    node_storage.validate_document(guarded)
                except (ValueError, OSError) as exc:
                    raise SettingsError('Node authority or settings need local recovery') from exc
                if node_mode.management_active(guarded):
                    self._cache = copy.deepcopy(guarded)
                    self._loaded_files = files
                    return guarded
            if not self.path.exists():
                settings = self._migrate()
            else:
                settings = self._reimport(self._read())
            before = copy.deepcopy(settings)
            ways.prune_layout(settings)
            # Hidden mobile routes must survive a desktop settings save.
            settings = peerlist.crossing_saved(before, settings)
            self._ensure_zones(settings)
            if settings != before or getattr(self, "_read_migrated", False):
                settings = self._save_settings(settings)
            self._cache = copy.deepcopy(settings)
            # A writer replacing the file during the read must be noticed next time.
            self._loaded_files = files
            if self.on_change is not None:
                self.on_change()
            return settings

    def _file_state(self):
        result = []
        for path in (self.path, self.legacy_path, node_storage.authority_path(self.path),
                     self.path.with_name('node-recovery-pending.json')):
            try:
                stat = path.stat()
                result.append((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            except FileNotFoundError:
                result.append(None)
            except OSError as exc:
                raise SettingsError(str(exc)) from exc
        return tuple(result)

    def save_settings(self, settings):
        """Check and write `settings` atomically; returns what was written."""
        with self.lock:
            written = self._save_settings(settings)
            self._cache = copy.deepcopy(written)
            if self.on_change is not None:
                self.on_change()
            return written

    def node_transaction(self, transform):
        with self.lock:
            try:
                written = node_storage.transaction(self.path, transform)
            except (ValueError, OSError) as exc:
                raise SettingsError(str(exc)) from exc
            self._cache = copy.deepcopy(written)
            self._loaded_files = None
            if self.on_change is not None:
                self.on_change()
            return written

    def _save_settings(self, settings):
        settings = copy.deepcopy(settings)
        if self.path.exists():
            try:
                held = node_storage.read_document(self.path)
                if node_mode.management_active(held) or node_mode.management_active(settings):
                    node_storage.guarded_write(self.path, settings, before=held)
                    self._write(settings)
                    return settings
            except (ValueError, OSError) as exc:
                raise SettingsError(str(exc)) from exc
        try:
            before = self._read()
        except SettingsError:
            before = None
        if (before and isinstance(settings, dict) and isinstance(settings.get("peers"), list)
                and isinstance(settings.get("zones"), list)
                and all(isinstance(zone, dict) for zone in settings["zones"])):
            unnamed = next((peer for peer in before["peers"] if peer["id"] == ""), None)
            if unnamed:
                learnt = next((peer for peer in settings["peers"] if isinstance(peer, dict)
                               and peer.get("token") == unnamed["token"] and peer.get("id")), None)
                if learnt:
                    settings["zones"] = _rename_zones(settings["zones"], "", learnt["id"])
                elif any(peer.get("id") == "" and peer.get("token") == unnamed["token"]
                         for peer in settings["peers"]) and not any(zone.get("peer") == "" for zone in settings["zones"]):
                    settings["zones"].extend(copy.deepcopy(zone) for zone in before["zones"] if zone.get("peer") == "")
        settings = self._complete(settings)
        self._ensure_zones(settings)
        if settings.get("_crossing_profiles_upgrade_pending"):
            crossing_raw = copy.deepcopy(settings)
            settings, _ = profiles.after_load(
                settings, platform="mac", capable=getattr(self, "_crossing_capable", ()), now=time.time(),
                app=PROFILE_APP_VERSION
            )
            settings = peerlist.crossing_saved(crossing_raw, settings)
        else:
            profiles.refresh_preferences(settings)
        self._check(settings)
        from core.group_runtime import remember_settings
        remember_settings(self.path, settings)
        self._write(settings)
        remember_settings(self.path, settings, committed=True)
        return settings

    def _config(self, settings):
        try:
            cfg = config_module.parse_config(raw_from_settings(settings))
        except (config_module.ConfigError, TypeError, ValueError, OverflowError) as exc:
            raise SettingsError(str(exc)) from exc
        self._validate(cfg)
        self._handed_token = cfg.auth_token
        return cfg

    def _fresh(self):
        return {
            "schema": SCHEMA,
            "machine_id": new_machine_id(),
            "name": "",
            "port": protocol.DEFAULT_PORT,
            "shortcut": True,
            "shake_animation": "standard",
            "mobile_ever_paired": False,
            "migrated_token_sha256": "",
            "peers": [],
            "zones": [],
            "crossing": {},
            "layout": {},
            "layout_set_at": 0,
            "layout_by": "",
            "same_groups": [],
            "show_in_dock": True,
            "show_in_tray": True,
            "tray_response_time": CONTROL_DEFAULTS["tray_response_time"],
            "sidebar_by_task": CONTROL_DEFAULTS["sidebar_by_task"],
            **FILE_DEFAULTS,
            "phone_zone": copy.deepcopy(PHONE_ZONE_DEFAULTS),
            "mobile_shortcuts": desktop_shortcuts_wire.document(None),
            'portal_peek_enabled': False,
            "pinned_portal": copy.deepcopy(pinned_portal.DEFAULT_CONFIG),
            **copy.deepcopy(CLIPBOARD_DEFAULTS),
        }

    def _read(self):
        try:
            settings = node_storage.read_document(self.path)
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            raise SettingsError(tr("{file} could not be read: {error}").format(file=self.path.name, error=exc)) from exc
        if not isinstance(settings, dict) or settings.get("schema") != SCHEMA:
            raise SettingsError(tr("{file} is not a schema {version} settings file").format(file=self.path.name, version=SCHEMA))
        original = copy.deepcopy(settings)
        settings, notes = profiles.before_load(settings)
        self.profile_load_notes.update(set(notes) - self._profile_load_notes_seen)
        settings = self._complete(settings)
        self._ensure_zones(settings)
        crossing_raw = copy.deepcopy(settings)
        settings, _ = profiles.after_load(
            settings, platform="mac", capable=getattr(self, "_crossing_capable", ()), now=time.time(),
            app=PROFILE_APP_VERSION
        )
        settings = peerlist.crossing_saved(crossing_raw, settings)
        self._check(settings)
        # Once the file holds profile state, a load's reconcile (its status, an older Beamer's edit
        # folded in) is saved; only an upgrade waits for the first real save.
        self._read_migrated = (_without_profile_state(settings) != _without_profile_state(original)
                               or "crossing_own" in original and settings != original)
        return settings

    def _complete(self, settings):
        """A copy with every field the format has, so a hand-edited file missing one does not break a read."""
        settings = copy.deepcopy(settings)
        settings.setdefault("shake_animation", "standard")
        if settings["shake_animation"] not in ("standard", "cloud-dust", "firefly-flick"):
            raise SettingsError("Shake animation is invalid")
        settings.setdefault('portal_peek_enabled', False)
        if type(settings['portal_peek_enabled']) is not bool:
            raise SettingsError('Portal screen sharing must be on or off')
        if feature_flags.AUDIO_FOLLOW_ENABLED or 'audio_follow' in settings:
            settings['audio_follow'] = audio_product.desktop_preferences(settings.get('audio_follow'))
        try:
            settings['beam_source'] = beam_source.preferences(settings.get('beam_source'))
        except ValueError as exc:
            raise SettingsError('Beam source preferences are invalid') from exc
        for name, value in {**FILE_DEFAULTS, "phone_zone": PHONE_ZONE_DEFAULTS, **CLIPBOARD_DEFAULTS}.items():
            settings.setdefault(name, copy.deepcopy(value))
        settings["phone_zone"] = _normalise_phone_zone(settings["phone_zone"])
        settings["mobile_shortcuts"] = desktop_shortcuts_wire.document(settings.get("mobile_shortcuts"))
        settings["pinned_portal"] = pinned_portal.normalise(settings.get("pinned_portal"))
        for name in ("name", "port", "shortcut", "migrated_token_sha256", "layout", "layout_set_at", "layout_by"):
            settings.setdefault(name, self._fresh()[name])
        settings.setdefault("crossing", {})
        crossing_gate_module.migrate_exclusions(settings)
        dock_visibility.complete_settings(settings)
        settings.setdefault("tray_response_time", CONTROL_DEFAULTS["tray_response_time"])
        settings.setdefault("sidebar_by_task", CONTROL_DEFAULTS["sidebar_by_task"])
        settings.setdefault("same_groups", ["crossing", "design", "shortcut", "names"]
                            if settings.get("same_on_both", False) else [])
        for name in ("machine_id", "peers", "zones"):
            if name not in settings:
                raise SettingsError(f"{name} is missing; settings.json is not written over a file that lacks it")
        if not isinstance(settings["peers"], list):
            raise SettingsError("peers must be a list")
        settings["peers"] = [{**PEER_DEFAULTS, **peer} if isinstance(peer, dict) and feature_flags.phone_peer_allowed(peer)
                             else peer for peer in settings["peers"]]
        for peer in settings["peers"]:
            if isinstance(peer, dict) and feature_flags.phone_peer_allowed(peer):
                peer["desktop_context"] = context_permissions(peer.get("desktop_context"))
        peerlist.normalise_phones(settings)
        if not isinstance(settings["crossing"], dict):
            raise SettingsError("crossing must be a JSON object")
        settings["crossing"].setdefault("media_policy", media_key_policy.legacy_default(
            settings.get("key_routes", {}), settings.get("key_route_sources", {})))
        if (not isinstance(settings["layout"], dict) or type(settings["layout_set_at"]) is not int
                or not 0 <= settings["layout_set_at"] <= 2 ** 53 - 2
                or not isinstance(settings["layout_by"], str)
                or settings["layout_by"] and not is_machine_id(settings["layout_by"])):
            raise SettingsError("layout and its stamp are invalid")
        crossing = settings["crossing"]
        moved = MOVED_CROSSING if peerlist.first_desktop(settings["peers"]) is not None else ()
        for name, value in config_module.DEFAULT_CROSSING.items():
            if name not in crossing and name not in moved:
                crossing[name] = copy.deepcopy(value)
        from core import effect_gallery
        crossing["style_favourites"] = effect_gallery.migrated_favourites(settings)
        for name in ("resistance_px", "own_screens_resistance_px"):
            if type(crossing[name]) is not int or not 0 <= crossing[name] <= protocol.MAX_RESISTANCE_PX:
                raise SettingsError(f"crossing.{name} must be an integer from 0 to {protocol.MAX_RESISTANCE_PX}")
        if (type(crossing["own_screens_resistance_px"]) is int
                and type(crossing["own_screens_hold_full_screen"]) is bool):
            crossing["resistance_px"], crossing["hold_full_screen"] = merged_crossing_controls(
                crossing["resistance_px"], crossing["own_screens_resistance_px"],
                crossing["hold_full_screen"], crossing["own_screens_hold_full_screen"])
            crossing["own_screens_resistance_px"] = crossing["resistance_px"]
            crossing["own_screens_hold_full_screen"] = crossing["hold_full_screen"]
        self._check(settings)
        self._ensure_zones(settings)
        if not settings["layout"]:
            settings["layout"] = ways.derive_layout(settings, gap=0)
        if len(settings["layout"]) > MAX_PEERS + 1 or settings["machine_id"] not in settings["layout"] or any(
                not is_machine_id(machine) or not isinstance(tile, dict)
                or any(type(tile.get(key)) is not int for key in ("x", "y", "w", "h"))
                or tile["w"] < 1 or tile["h"] < 1 or not ways._valid_tile_displays(tile)
                for machine, tile in settings["layout"].items()):
            raise SettingsError("layout must have a valid tile for each machine id")
        return settings

    def _ensure_zones(self, settings):
        """Read legacy choices once and derive zones from the saved picture and intent."""
        if (isinstance(settings["zones"], list)
                and all(isinstance(item, dict) for item in settings["peers"] + settings["zones"])
                and all(isinstance(item.get("id"), str) for item in settings["peers"])):
            outcome = crossing_state.migrate(settings, "mac", capable=getattr(self, "_crossing_capable", ()))
            saved = peerlist.crossing_saved(settings, outcome["settings"])
            settings.clear()
            settings.update(saved)

    def _check(self, settings):
        if not isinstance(settings["tray_response_time"], bool):
            raise SettingsError("tray_response_time must be true or false")
        if not isinstance(settings["sidebar_by_task"], bool):
            raise SettingsError("sidebar_by_task must be true or false")
        if ("centre_pointer_on_leave" in settings["crossing"]
                and not return_edge.valid_centre_pointer_on_leave(settings["crossing"]["centre_pointer_on_leave"])):
            raise SettingsError("crossing.centre_pointer_on_leave must be true or false")
        if "display_peers" in settings:
            _validate_display_peers(settings["display_peers"])
        if settings["phone_zone"] != _normalise_phone_zone(settings["phone_zone"]):
            raise SettingsError("Phone zone settings are invalid")
        if settings["pinned_portal"] != pinned_portal.normalise(settings["pinned_portal"]):
            raise SettingsError("Pinned portal settings are invalid")
        for name in ("clipboard_send_enabled", "clipboard_receive_enabled"):
            if not isinstance(settings[name], bool):
                raise SettingsError("Send clipboard and Receive clipboard must be on or off")
        try:
            settings["clipboard_excluded_apps"] = clipboard_core.validate_exclusions(settings["clipboard_excluded_apps"])
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        if not isinstance(settings["files_receive"], bool):
            raise SettingsError("Receive files must be on or off")
        if not valid_receive_peers(settings["files_receive_peers"]):
            raise SettingsError("Always-allowed file senders must be paired computer IDs")
        limit = settings["files_max_mib"]
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 65536:
            raise SettingsError(N_("File transfer limit must be between 1 and 65536 MB"))
        destination = settings["files_destination"]
        if not isinstance(destination, str) or not destination or "\x00" in destination or not Path(destination).is_absolute():
            raise SettingsError(N_("Choose an absolute destination folder for received files"))
        if type(settings["clipboard_file_paste"]) is not bool:
            raise SettingsError("clipboard_file_paste must be on or off")
        paste_limit = settings["clipboard_file_paste_max_mb"]
        if isinstance(paste_limit, bool) or not isinstance(paste_limit, int) or not 1 <= paste_limit <= 65536:
            raise SettingsError(N_("Clipboard file paste limit must be between 1 and 65536 MB"))
        if not is_machine_id(settings["machine_id"]):
            raise SettingsError("machine_id must be a 16-byte id that is not all zero")
        for name, kind in (("name", str), ("shortcut", bool), ("migrated_token_sha256", str), ("zones", list)):
            if not isinstance(settings[name], kind):
                raise SettingsError(f"{name} must be {kind.__name__}")
        try:
            dock_visibility.validate_settings(settings)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        if isinstance(settings["port"], bool) or not isinstance(settings["port"], int) or not 1 <= settings["port"] <= 65535:
            raise SettingsError("port must be between 1 and 65535")
        if not all(isinstance(zone, dict) and isinstance(zone.get("peer"), str) and zone.get("kind") in ZONE_KINDS
                   for zone in settings["zones"]):
            raise SettingsError("every zone needs a peer and a kind of " + ", ".join(ZONE_KINDS))
        for zone in settings["zones"]:
            if "off" in zone and not isinstance(zone["off"], bool):
                raise SettingsError("a zone's off must be true or false")
            if zone["kind"] == "corner" and (zone.get("corner") not in CORNERS or zone.get("edge") not in EDGES):
                raise SettingsError("a corner zone needs a corner and the edge it crosses")
            if zone["kind"] == "part" and not (isinstance(zone.get("parts"), list) and zone["parts"]
                                               and all(part in return_edge.PARTS for part in zone["parts"])):
                raise SettingsError("a part zone needs thirds of " + ", ".join(return_edge.PARTS))
        peers = settings["peers"]
        if len(peers) > MAX_PEERS:
            raise SettingsError(f"at most {MAX_PEERS} peers")
        ids, key_ids, empty = set(), set(), 0
        for peer in peers:
            if not isinstance(peer, dict):
                raise SettingsError("every peer must be a JSON object")
            if not feature_flags.phone_peer_allowed(peer):
                peer = {**PEER_DEFAULTS, **peer}
            for name, default in PEER_DEFAULTS.items():
                value = peer[name]
                if isinstance(default, bool) != isinstance(value, bool) or not isinstance(value, type(default)):
                    raise SettingsError(f"peer {name} must be {type(default).__name__}")
            if "way_back_by" in peer and not isinstance(peer["way_back_by"], str):
                raise SettingsError("peer way_back_by must be str")
            if not isinstance(peer["jump_key"], str) or (peer["jump_key"] and not ways.valid_jump_key(peer["jump_key"])):
                raise SettingsError("peer jump_key must be an empty string or a recorded modifier chord")
            if peer["id"] == "":
                empty += 1
                if not peer["from_1_4"] or empty > 1:
                    raise SettingsError("only the entry migrated from 1.4.x may have an empty id")
            elif not is_machine_id(peer["id"]) or peer["id"] == settings["machine_id"] or peer["id"] in ids:
                raise SettingsError("a peer id must be a machine id that is neither ours nor another peer's")
            ids.add(peer["id"])
            if protocol.is_paired_token(peer["token"]):
                if protocol.key_id(peer["token"]) in key_ids:
                    raise SettingsError("two peers share one token")
                key_ids.add(protocol.key_id(peer["token"]))
        if any(zone["peer"] not in ids for zone in settings["zones"]):
            raise SettingsError("a zone names a peer that is not in the list")

    def _write(self, settings):
        # Every writer ends here, so a file this build cannot read (a newer Beamer's, or damaged) is
        # never replaced by one written from defaults; moving it aside is the user's call.
        existing = None
        if self.path.exists():
            try:
                existing = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = None
            if not isinstance(existing, dict) or existing.get("schema") != SCHEMA:
                raise SettingsError(tr("{file} is not a schema {version} settings file, and is left as it is").format(file=self.path.name, version=SCHEMA))
        try:
            node_storage.guarded_write(self.path, settings)
        except (ValueError, OSError) as exc:
            raise SettingsError(str(exc)) from exc
        # The established rollback goes first, so its failure leaves the folder as it was.
        _backup_before_profile_upgrade(self.path)
        if existing and profile_preferences.KEY in settings and not isinstance(existing.get(profile_preferences.KEY), dict):
            profile_preferences.backup(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=".settings.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                json.dump(settings, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, self.path)
            temporary_path = None
            input_mode_audit.record(LOGGER, existing, settings)
            os.chmod(self.path, 0o600)
        except (OSError, TypeError, ValueError) as exc:
            raise SettingsError(str(exc)) from exc
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass

    def _legacy_config(self):
        """1.4.x's config.json as a Config, or None when it is missing, unreadable or not a pairing file.

        51820 sat inside the 49152-65535 range both operating systems hand out for themselves, so it
        was never a port anyone could rely on keeping: nobody chose it, it was what the app shipped
        with, and it moves. A port a user typed is theirs and is left alone.
        """
        try:
            cfg = config_module.load_config(str(self.legacy_path))
        except (config_module.ConfigError, json.JSONDecodeError, OSError, TypeError, ValueError, OverflowError):
            return None
        if cfg.port == protocol.LEGACY_DEFAULT_PORT:
            cfg.port = protocol.DEFAULT_PORT
        return cfg

    def _migrate(self):
        legacy = self._legacy_config()
        cfg = legacy or editable_default_config()
        self._validate(cfg)
        settings = _merge_config(self._fresh(), cfg)
        settings["migrated_token_sha256"] = _sha256(cfg.auth_token)
        settings["port"] = cfg.port
        if legacy is None and feature_flags.AUDIO_FOLLOW_ENABLED and not self.legacy_path.exists():
            settings['audio_follow'] = audio_product.new_install_preferences()
        settings, _ = profiles.before_load(settings)
        with input_mode_audit.writer("migration" if legacy is not None else "defaults"):
            return self.save_settings(settings)

    def _reimport(self, settings):
        """A pair made again under 1.4.x (a new token in config.json) replaces the migrated entry, once."""
        if any(key in settings for key in node_mode.AUTHORITY_FIELDS):
            return settings
        legacy = self._legacy_config()
        if legacy is None or not legacy.auth_token or _sha256(legacy.auth_token) == settings["migrated_token_sha256"]:
            return settings
        settings = copy.deepcopy(settings)
        settings["migrated_token_sha256"] = _sha256(legacy.auth_token)
        peers = settings["peers"]
        at = next((index for index, peer in enumerate(peers) if peer["from_1_4"] and peer.get("port") != 0), None)
        taken = {protocol.key_id(peer["token"]) for index, peer in enumerate(peers)
                 if index != at and protocol.is_paired_token(peer["token"])}
        token = legacy.auth_token
        try:
            self._validate(legacy)
        except SettingsError:
            legacy = None
        clash = protocol.is_paired_token(token) and protocol.key_id(token) in taken
        if legacy is not None and not clash and (at is not None or len(peers) < MAX_PEERS):
            entry = {**PEER_DEFAULTS, **_entry_from_config(legacy, settings["machine_id"])}
            if at is None:
                peers.append(entry)
                settings["zones"] = _apply_zones(settings["zones"], "", legacy.crossing)
            else:
                settings["zones"] = _rename_zones(settings["zones"], peers[at]["id"], "")
                peers[at] = entry
        try:
            return self.save_settings(settings)
        except SettingsError:
            # The move is retried on the next start; a read-only folder must not stop the app opening.
            return self._complete(settings)

    def _validate(self, cfg):
        from core.key_routes import validate_media_mode, validate_routes, validate_sources
        try:
            validate_media_mode(cfg.media_route_mode)
            validate_routes(cfg.key_routes)
            validate_sources(cfg.key_route_sources)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        for key in ("mouse_back_home", "mouse_forward_cycle", "home_pill", "independent_sources", "escape_home",
                    "disable_awdl_while_linked", "shared_pointer_mode"):
            if type(getattr(cfg, key)) is not bool:
                raise SettingsError(f"{key} must be on or off")
        if type(cfg.local_control_enabled) is not bool:
            raise SettingsError("local_control_enabled must be on or off")
        from core import ui_font as ui_font_module, crossing_gate as crossing_gate_module
        if not isinstance(cfg.ui_font, str) or cfg.ui_font not in ui_font_module.CHOICES:
            raise SettingsError(f"ui_font must be one of: {', '.join(ui_font_module.CHOICES)}")
        try:
            crossing_gate_module.validate_exclusions(cfg.crossing_excluded_apps)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        for key in ("keyboard_source", "pointer_source"):
            source = getattr(cfg, key)
            if not isinstance(source, str) or (source not in ("", "local") and protocol.read_id(source) is None):
                raise SettingsError(f"{key} must be automatic, local or a machine id")
        if cfg.input_mode not in ("both", "keyboard", "mouse"):
            raise SettingsError("input_mode must be both, keyboard or mouse")
        if not isinstance(cfg.host, str):
            raise SettingsError("Windows host must be text")
        if not 1 <= cfg.port <= 65535:
            raise SettingsError(N_("Port must be between 1 and 65535"))
        if cfg.trigger_key not in KEY_NAME_TO_CODE:
            supported = ", ".join(sorted(KEY_NAME_TO_CODE))
            raise SettingsError(f"Unsupported trigger key. Choose one of: {supported}")
        if not 50 <= cfg.double_tap_ms <= 2000:
            raise SettingsError(N_("Double-tap threshold must be between 50 and 2000 ms"))
        if not isinstance(cfg.key_map, dict):
            raise SettingsError("key_map must be a JSON object")
        if not all(isinstance(key, str) and isinstance(value, str) for key, value in cfg.key_map.items()):
            raise SettingsError("key_map keys and values must be strings")
        if cfg.reconnect_interval_s <= 0:
            raise SettingsError(N_("Reconnect interval must be greater than zero"))
        if cfg.trigger_style not in ("double_tap", "hold"):
            raise SettingsError("trigger_style must be double_tap or hold")
        crossing = cfg.crossing
        methods = crossing["methods"]
        if not isinstance(methods, list) or not all(method in METHODS for method in methods):
            raise SettingsError(f"crossing.methods must only contain: {', '.join(METHODS)}")
        if crossing["edge"] not in EDGES:
            raise SettingsError(f"crossing.edge must be one of: {', '.join(EDGES)}")
        parts = crossing["edge_parts"]
        if not isinstance(parts, list) or not parts or not all(part in return_edge.PARTS for part in parts):
            raise SettingsError(f"crossing.edge_parts must be one or more of: {', '.join(return_edge.PARTS)}")
        if crossing["corner"] not in CORNERS:
            raise SettingsError(f"crossing.corner must be one of: {', '.join(CORNERS)}")
        if (type(crossing["resistance_px"]) is not int
                or not 0 <= crossing["resistance_px"] <= protocol.MAX_RESISTANCE_PX):
            raise SettingsError(f"crossing.resistance_px must be a whole number between 0 and {protocol.MAX_RESISTANCE_PX}")
        if not isinstance(crossing["own_screens_resistance"], bool):
            raise SettingsError("crossing.own_screens_resistance must be true or false")
        if (isinstance(crossing["own_screens_resistance_px"], bool)
                or not isinstance(crossing["own_screens_resistance_px"], int)
                or not 0 <= crossing["own_screens_resistance_px"] <= protocol.MAX_RESISTANCE_PX):
            raise SettingsError(f"crossing.own_screens_resistance_px must be a whole number between 0 and {protocol.MAX_RESISTANCE_PX}")
        if not isinstance(crossing["own_screens_hold_full_screen"], bool):
            raise SettingsError("crossing.own_screens_hold_full_screen must be true or false")
        if "own_screens_drag_bypass" in crossing and type(crossing["own_screens_drag_bypass"]) is not bool:
            raise SettingsError("crossing.own_screens_drag_bypass must be true or false")
        if "local_displays" in crossing and type(crossing["local_displays"]) is not bool:
            raise SettingsError("crossing.local_displays must be true or false")
        if "cursor_centering" in crossing and not return_edge.valid_cursor_centering(crossing["cursor_centering"]):
            raise SettingsError(f"crossing.cursor_centering must be one of: {', '.join(return_edge.CURSOR_CENTERING_MODES)}")
        if ("centre_pointer_on_leave" in crossing
                and not return_edge.valid_centre_pointer_on_leave(crossing["centre_pointer_on_leave"])):
            raise SettingsError("crossing.centre_pointer_on_leave must be true or false")
        if "crossing_excluded_apps" in crossing:
            try:
                crossing_gate_module.validate_exclusions(crossing["crossing_excluded_apps"])
            except ValueError as exc:
                raise SettingsError(str(exc)) from exc
        if crossing["notch_style"] not in NOTCH_STYLES:
            raise SettingsError(f"crossing.notch_style must be one of: {', '.join(NOTCH_STYLES)}")
        after = crossing["notch_after_ms"]
        if isinstance(after, bool) or not isinstance(after, int) or not 300 <= after <= 3000:
            raise SettingsError("crossing.notch_after_ms must be a whole number between 300 and 3000")
        choices = (
            ("haptic_feel", HAPTIC_FEELS),
            ("haptic_steps", HAPTIC_STEPS),
            # Today's styles and colours, then every crossing effect and colour pack.
            ("glow_style", GLOW_STYLES + effects.EFFECT_IDS),
            ("glow_colour", GLOW_COLOURS + ("aurora",) + effects.PACK_IDS),
            ("shortcut_arrival_style", effects.SWITCH_STYLES),
            ("effect_length", tuple(value for value, _name in effects.LENGTHS)),
            ("effect_size", tuple(value for value, _name in effects.SIZES)),
            ("frame_rate", tuple(value for value, _name, _divisor in effects.FRAME_RATES)),
        )
        for name, allowed in choices:
            if crossing[name] not in allowed and not (name == "glow_colour" and custom_colours.valid(crossing[name])):
                raise SettingsError(f"crossing.{name} must be one of: {', '.join(allowed)}")
        from design_page_model import valid_shortcut_colour
        if not valid_shortcut_colour(crossing.get("shortcut_colour", "match")):
            raise SettingsError("crossing.shortcut_colour must be a colour or match")
        for name, low, high in (("effect_pace", effects.MIN_EFFECT_PACE, effects.MAX_EFFECT_PACE),
                                ("effect_size_fraction", effects.MIN_EFFECT_SIZE_FRACTION,
                                 effects.MAX_EFFECT_SIZE_FRACTION)):
            value = crossing[name]
            valid = (effects.valid_effect_pace(value) if name == "effect_pace"
                     else effects.valid_effect_size_fraction(value))
            if not valid:
                raise SettingsError(f"crossing.{name} must be a number between {low} and {high}")
        from core import surprise
        if (type(crossing["surprise_style"]) is not bool
                or crossing["surprise_style_pool"] not in ("all", "selected")
                or not isinstance(crossing["surprise_styles"], list)
                or any(not isinstance(style, str) or style not in surprise.ALL_STYLES
                       for style in crossing["surprise_styles"])
                or len(crossing["surprise_styles"]) != len(set(crossing["surprise_styles"]))):
            raise SettingsError("crossing Surprise me style settings are invalid")
        for name in ("surprise_colour", "surprise_size", "surprise_length"):
            if type(crossing[name]) is not bool:
                raise SettingsError(f"crossing.{name} must be true or false")
        if crossing["crossing_designs"] != crossing_designs.clean(crossing["crossing_designs"]):
            raise SettingsError("crossing.crossing_designs holds an invalid per-crossing design")
        for name in ("haptics", "glow", "block_while_dragging", "shortcut_arrival", "hold_full_screen"):
            if not isinstance(crossing[name], bool):
                raise SettingsError(f"crossing.{name} must be true or false")
        for name in ("pointer_speed", "scroll_speed"):
            value = getattr(cfg, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.25 <= value <= 4.0:
                raise SettingsError(f"{name} must be a number from 0.25 to 4")
        if not isinstance(cfg.reverse_scroll, bool):
            raise SettingsError("reverse_scroll must be true or false")
        if type(cfg.cursor_concealment) is not bool:
            raise SettingsError("cursor_concealment must be true or false")
        if not isinstance(cfg.mouse_only, bool):
            raise SettingsError("mouse_only must be true or false")
        if type(cfg.keyboard_sync) is not bool:
            raise SettingsError("keyboard_sync must be true or false")
        try:
            ignored.validate(cfg.ignored_inputs)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        if cfg.mac_address and parse_mac(cfg.mac_address) is None:
            raise SettingsError("mac_address must be six hex pairs, such as 00:00:5E:00:53:07")


def _without_profile_state(settings):
    result = copy.deepcopy(settings)
    for name in ("crossing_own", "crossing_desk", "crossing_own_unreadable", "crossing_desk_unreadable",
                 "_crossing_profiles_upgrade_pending", profile_preferences.KEY):
        result.pop(name, None)
    return result


def _backup_before_profile_upgrade(path):
    """Keep the exact schema-6 source before the first save of a profile-migrated file."""
    try:
        source = path.read_bytes()
    except FileNotFoundError:
        return
    except OSError:
        raise
    raw = json.loads(source)
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return
    own, desk = raw.get("crossing_own"), raw.get("crossing_desk")
    if profiles._local_shape(own, desk):
        if all(all(key in profile for key in ("mode", "zones", "zone_registers", "notch_registers"))
               for profile in desk["profiles"].values()):
            return
        backup = path.with_name("settings.json.before-1.6.0")
    else:
        backup = path.with_name("settings.json.before-1.5.5")
    if backup.exists():
        return
    temporary_path = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{backup.name}.", dir=path.parent)
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        shutil.copyfile(path, temporary_path)
        try:
            os.link(temporary_path, backup)
        except FileExistsError:
            pass
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
