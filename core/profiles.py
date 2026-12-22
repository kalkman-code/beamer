"""Pure crossing profiles, migration, and independently stamped desk registers.

Only the live projection contains permissions or connection details. Rows and wire
messages are constructed field by field, never by copying a peer entry.
"""

import copy
import hashlib
import json
import time

from core import desk_zones, drawn, edge_segments, feature_flags, peerlist, profile_preferences, protocol, return_edge, screen_names, settings_sync, virtual_desktops, ways
from core.i18n import N_, joined, tr

FORMAT = 1
DESK_ID = protocol.id_text(bytes(16))
MAX_PROFILES = 8
MAX_HELD = 64
PRUNED_KEPT = 4 * MAX_HELD
MAX_DESK_BYTES = 48 * 1024
AHEAD = 600
APP_VERSION = "1.5.5"
ZONE_REGISTERS_CAPABILITY = "desk_zone_registers_v1"
UPGRADE_PENDING = "_crossing_profiles_upgrade_pending"


def _now(now):
    return int(time.time() if now is None else now)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def frames(desk):
    """A desk message packed register by register into frames of at most MAX_DESK_BYTES, so only a
    single register is ever bounded (a row of 32 peers, a picture of 33 tiles, both far below it):
    the whole desk never is, and two valid desks always merge. Each frame is read and taken alone."""
    result, frame, size = [], {}, 0
    for path, register in _paths(desk):
        one = {}
        _store(one, path, register)
        length = len(_json(one))
        if frame and size + length > MAX_DESK_BYTES:
            result.append(frame)
            frame, size = {}, 0
        _store(frame, path, register)
        size += length
    return result + ([frame] if frame else [])


def desk_size(settings):
    """The largest single register this desk holds, which is what MAX_DESK_BYTES bounds."""
    # Every crossing event measures its result, so this reads the registers in place: copying the
    # desk to measure it cost more than most events.
    return max((len(_json(_nest(path, register)))
                for path, register in _paths(settings.get("crossing_desk", {}))), default=0)


def removed(desk, profile_id):
    """Whether a profile's tombstone takes effect: never for the active profile."""
    profile = desk.get("profiles", {}).get(profile_id)
    return (not isinstance(profile, dict) or profile.get("removed") is not None
            and profile_id != desk.get("active", {}).get("value"))


def prune_removed(settings, limit):
    """Drop whole removed profiles, oldest tombstone first (ties by id), until at most `limit` are
    held: the same rule on every machine, so desks still agree. Their ids are kept, never sent, so
    a late delta for one is ignored rather than making it again without its tombstone."""
    profiles, own = settings["crossing_desk"].get("profiles", {}), settings["crossing_own"]
    while len(profiles) > limit:
        candidates = [pid for pid in profiles if removed(settings["crossing_desk"], pid)]
        if not candidates:
            break
        oldest = min(candidates, key=lambda pid: (_pair(profiles[pid].get("removed")), pid))
        del profiles[oldest]
        own["pruned"] = [*pruned(settings), oldest][-PRUNED_KEPT:]


def pruned(settings):
    held = settings.get("crossing_own", {}).get("pruned")
    return [pid for pid in held if isinstance(pid, str)] if isinstance(held, list) else []


def row_entry(settings, peer):
    entry = ways._entry(settings, peer) or {}
    # A malformed local JSON must still be recoverable; the legacy reader assumes
    # thirds is iterable, whereas a hand-edited file need not satisfy that.
    if isinstance(entry.get("ways"), dict) and not isinstance(entry["ways"].get("thirds", []), (list, tuple)):
        settings = copy.deepcopy(settings)
        ways._entry(settings, peer)["ways"].pop("thirds", None)
    return {"ways": ways._read_intent(settings, peer), "notch_return": entry.get("notch_return") is not False}


def live_row(settings, send_only=True):
    return {entry["id"]: row_entry(settings, entry["id"])
            for entry in settings.get("peers", []) if isinstance(entry, dict) and ways._zoned(entry)
            and (not send_only or entry.get("send", True) is True)}


def canonical_row(row):
    if not isinstance(row, dict):
        return {}
    scratch = {"peers": [{"id": peer, "port": 24820,
                          "ways": value.get("ways", {}), "notch_return": value.get("notch_return") is not False}
                         for peer, value in row.items() if isinstance(peer, str) and peer
                         and isinstance(value, dict)]}
    return live_row(scratch)


def register(value, now, by, held=None, floor=0):
    return {"value": copy.deepcopy(value), "set_at": max(_now(now), (held or {}).get("set_at", 0) + 1, floor),
            "by": by}


def _pair(reg):
    return ((reg or {}).get("set_at", -1), settings_sync._id((reg or {}).get("by", "")) or b"")


def _blank_desk():
    return {"format": FORMAT, "on": {"value": False, "set_at": 0, "by": ""},
            "active": {"value": DESK_ID, "set_at": 0, "by": ""},
            "profiles": {DESK_ID: {"name": {"value": "Desk", "set_at": 0, "by": ""},
                "mode": {"value": "edges", "set_at": 0, "by": ""},
                "zones": {"value": desk_zones.empty(), "set_at": 0, "by": ""},
                "zone_registers": {}, "notch_registers": {},
                "removed": None, "home": {"shake": {"value": True, "set_at": 0, "by": ""},
                         "sensitivity": {"value": 100, "set_at": 0, "by": ""}}, "rows": {}}},
            "status": {}}


def crossing_sharing_title(settings, *, hide=False):
    peers = peerlist.desktops(settings.get("peers", []))
    if len(peers) == 1:
        name = peerlist.label_for(peers, peer_id=peers[0].get("id"), hide=hide)
        if name:
            return tr("Share crossing settings with {computer}").format(computer=name)
    return tr("Share crossing settings with paired computers")


def same_ways_on(settings):
    return settings.get("crossing_desk", {}).get("on", {}).get("value") is True


def active_id(settings):
    desk = settings.get("crossing_desk")
    register = desk.get("active") if isinstance(desk, dict) else None
    value = register.get("value") if isinstance(register, dict) else None
    return value if isinstance(value, str) and value else DESK_ID


def profile_label(entry):
    if entry is None:
        return tr("Unavailable")
    label = entry["label"]
    return tr("Desk") if entry["id"] == DESK_ID and label == "Desk" else label


def active_preferences(settings):
    return profile_preferences.snapshot(settings)


def _preference_profiles(settings):
    desk = settings.get("crossing_desk", {})
    return {pid for pid in desk.get("profiles", {}) if _profile_id(pid) and not removed(desk, pid)}


def refresh_preferences(settings, *, previous=None):
    active, profile_ids = active_id(settings), _preference_profiles(settings)
    if active in profile_ids:
        profile_preferences.refresh(settings, sorted(profile_ids), active, previous=previous)


def crossing_mode(settings, profile_id=None):
    """Return the active desk's edge mode, deriving it for profiles from older versions."""
    desk = settings.get("crossing_desk", {})
    pid = profile_id or desk.get("active", {}).get("value")
    profile = desk.get("profiles", {}).get(pid, {}) if isinstance(pid, str) else {}
    register = profile.get("mode", {}) if isinstance(profile, dict) else {}
    value = register.get("value") if isinstance(register, dict) else None
    if value in ("edges", "shortcut"):
        return value
    rows = profile.get("rows", {}) if isinstance(profile, dict) else {}
    if any(_row_has_crossings(row_register.get("value", {}) if isinstance(row_register, dict) else {})
           for row_register in rows.values()):
        return "edges"
    return "shortcut"


def _migration_mode(settings, profile_id, fallback_row=None):
    desk = settings.get("crossing_desk")
    active = desk.get("active", {}).get("value") if isinstance(desk, dict) else None
    shared = isinstance(desk, dict) and desk.get("on", {}).get("value") is True
    if not shared and (profile_id == active or active is None or fallback_row is not None):
        own = settings.get("crossing_own")
        row = own.get("row") if isinstance(own, dict) else None
        if isinstance(row, dict):
            return "edges" if _row_has_crossings(row) else "shortcut"
    if isinstance(fallback_row, dict):
        return "edges" if _row_has_crossings(fallback_row) else "shortcut"
    return crossing_mode(settings, profile_id)


def _row_has_crossings(row):
    if not isinstance(row, dict):
        return False
    for intent in row.values():
        ways_value = intent.get("ways", {}) if isinstance(intent, dict) else {}
        if not isinstance(ways_value, dict):
            continue
        if (ways_value.get("edge") is True or ways_value.get("corner") is True
                or ways_value.get("corners") or ways_value.get("notch") is True
                or ways_value.get("drawn")):
            return True
    return False


def _legacy_zone_document(settings):
    machine = settings.get("machine_id", "")
    if not isinstance(machine, str) or not machine.isascii() or not machine:
        return desk_zones.empty()
    holder = ways.notch_holder(settings)
    return desk_zones.migrate(machine, settings.get("peers", []),
                              settings.get("virtual_desktops", {}), notch_target=holder)


def profile_zone_document(profile):
    """Return the stable document API, projecting per-object registers when available."""
    if not isinstance(profile, dict):
        return desk_zones.empty()
    zones, notches = profile.get("zone_registers"), profile.get("notch_registers")
    if isinstance(zones, dict) or isinstance(notches, dict):
        return desk_zones.from_registers(zones, notches)
    legacy = profile.get("zones", {})
    value = legacy.get("value") if isinstance(legacy, dict) else None
    return desk_zones.normalise(value)


def zone_document(profile):
    return profile_zone_document(profile)


def put_zone_document(profile, profile_id, document, now, by, floor=0):
    """Stamp changed zones and notches independently; return the register paths changed."""
    document = desk_zones.normalise(document)
    before = profile_zone_document(profile)
    old_zones, old_notches = desk_zones.zone_values(before)
    new_zones, new_notches = desk_zones.zone_values(document)
    zone_registers = profile.setdefault("zone_registers", {})
    notch_registers = profile.setdefault("notch_registers", {})
    changed = []
    next_floor = floor
    for identity in sorted(set(old_zones) | set(new_zones)):
        value = new_zones.get(identity)
        held = zone_registers.get(identity)
        if old_zones.get(identity) != value or not isinstance(held, dict):
            zone_registers[identity] = register(value, now, by, held=held, floor=next_floor)
            next_floor = zone_registers[identity]["set_at"] + 1
            changed.append(("zone", profile_id, identity))
    for computer, display in sorted(set(old_notches) | set(new_notches), key=lambda key: (key[0], key[1] or "")):
        value = new_notches.get((computer, display))
        display_key = display or ""
        registers = notch_registers.setdefault(computer, {})
        held = registers.get(display_key)
        if old_notches.get((computer, display)) != value or not isinstance(held, dict):
            registers[display_key] = register(value, now, by, held=held, floor=next_floor)
            next_floor = registers[display_key]["set_at"] + 1
            changed.append(("notch", profile_id, computer, display_key))
    return changed


def _seed_zone_registers(profile):
    zone_registers = profile.get("zone_registers")
    notch_registers = profile.get("notch_registers")
    both_empty = (isinstance(zone_registers, dict) and not zone_registers
                  and isinstance(notch_registers, dict) and not notch_registers)
    legacy = profile.get("zones", {})
    legacy_value = legacy.get("value") if isinstance(legacy, dict) else None
    legacy_document = desk_zones.normalise(legacy_value)
    needs_legacy_seed = both_empty and bool(legacy_document["zones"] or legacy_document["notches"])
    if (not isinstance(zone_registers, dict) or not isinstance(notch_registers, dict)
            or needs_legacy_seed):
        document = legacy_document
        source = legacy if isinstance(legacy, dict) else {"set_at": 0, "by": ""}
        stamp = {"set_at": source.get("set_at", 0), "by": source.get("by", "")}
        zones, notches = desk_zones.zone_values(document)
        if not isinstance(profile.get("zone_registers"), dict):
            profile["zone_registers"] = {}
        if not isinstance(profile.get("notch_registers"), dict):
            profile["notch_registers"] = {}
        for identity, value in zones.items():
            profile["zone_registers"].setdefault(identity, dict(stamp, value=value))
        for (computer, display), value in notches.items():
            profile["notch_registers"].setdefault(computer, {}).setdefault(display or "", dict(stamp, value=value))


def sync_legacy_zone_snapshot(profile):
    """Keep the old whole-document register as a projection for 1.6 beta peers."""
    document = profile_zone_document(profile)
    registers = [reg for reg in profile.get("zone_registers", {}).values() if isinstance(reg, dict)]
    for displays in profile.get("notch_registers", {}).values():
        if isinstance(displays, dict):
            registers.extend(reg for reg in displays.values() if isinstance(reg, dict))
    latest = max(registers, key=lambda reg: (_pair(reg), reg.get("by", "")), default=None)
    current = profile.get("zones")
    if (isinstance(current, dict) and current.get("value") == document
            and (latest is None or _pair(current) >= _pair(latest))):
        return False
    if latest is None:
        profile["zones"] = {"value": document, "set_at": 0, "by": ""}
    else:
        profile["zones"] = {"value": document, "set_at": latest["set_at"], "by": latest["by"]}
    return True


def _lock_key(value):
    return isinstance(value, str) and value.isascii() and len(value) <= 128


def screen_locked(settings, computer, display, profile_id=None):
    """Whether one Map screen is locked in a profile (the active one by default). A screen with no
    register of its own follows the 1.6 beta's whole-map flag, so a map locked before the per-screen
    padlock stays locked until each screen is unlocked."""
    desk = settings.get("crossing_desk", {}) if isinstance(settings, dict) else {}
    pid = profile_id or desk.get("active", {}).get("value", DESK_ID)
    profile = desk.get("profiles", {}).get(pid)
    registers = profile.get("lock_registers", {}) if isinstance(profile, dict) else {}
    displays = registers.get(computer) if isinstance(registers, dict) else None
    held = displays.get(display or "") if isinstance(displays, dict) else None
    if isinstance(held, dict) and type(held.get("value")) is bool:
        return held["value"]
    return settings.get("crossing_map_locked") is True if isinstance(settings, dict) else False


def tile_locked(settings, computer, tile, display=None):
    """Whether an Arrange tile may not move: its one screen is locked, or with no screen named
    (the whole computer moves), any of its screens is. Keys match core.editor_displays."""
    if display is not None:
        return screen_locked(settings, computer, str(display))
    displays = tile.get("displays") if isinstance(tile, dict) else None
    return any(screen_locked(settings, computer, str(key)) for key in (displays or {"0": {}}))


def put_screen_lock(profile, profile_id, computer, display, locked, now, by, floor=0):
    """Stamp one screen's lock; return the register paths changed."""
    registers = profile.setdefault("lock_registers", {}).setdefault(computer, {})
    key = display or ""
    held = registers.get(key)
    if isinstance(held, dict) and held.get("value") is bool(locked):
        return []
    registers[key] = register(bool(locked), now, by, held=held, floor=floor)
    return [("lock", profile_id, computer, key)]


def screen_name(settings, computer, display, profile_id=None, *, tile=None):
    """Return one screen's saved custom name in a profile, or '' if unnamed."""
    return screen_names.screen_name(settings, computer, display, profile_id=profile_id, tile=tile)


def screen_label(settings, computer, display, *, tile=None, number=None, profile_id=None):
    """Return one screen's custom name if set, else 'Screen N'."""
    return screen_names.screen_label(settings, computer, display, tile=tile, number=number,
                                     profile_id=profile_id)


def put_screen_name(profile, profile_id, computer, stable_id, name, now, by, floor=0):
    """Stamp one screen's custom name (empty clears to default 'Screen N'); return changed paths."""
    cleaned = screen_names.normalise_name(name)
    if cleaned is None:
        raise ValueError("invalid screen name")
    key = stable_id or ""
    existing_map = profile.get("screen_name_registers")
    existing_comp = existing_map.get(computer) if isinstance(existing_map, dict) else None
    held = existing_comp.get(key) if isinstance(existing_comp, dict) else None
    if isinstance(held, dict) and held.get("value") == cleaned:
        return []
    if held is None and cleaned == "":
        return []
    registers = profile.setdefault("screen_name_registers", {}).setdefault(computer, {})
    registers[key] = register(cleaned, now, by, held=held, floor=floor)
    return [("screen_name", profile_id, computer, key)]


def has_vm_screen_override(settings):
    """Whether any VM screen (display peer) host assignment is configured."""
    if not isinstance(settings, dict):
        return False
    display_peers = settings.get("display_peers")
    assignments = display_peers.get("assignments") if isinstance(display_peers, dict) else None
    return isinstance(assignments, dict) and bool(assignments)


def has_custom_ledger_setup(settings):
    """Whether active desktop peers have legacy ledger overrides Easy mode cannot represent."""
    if not isinstance(settings, dict):
        return False
    for entry in settings.get("peers", []):
        if not isinstance(entry, dict) or not ways._zoned(entry):
            continue
        if (entry.get("left_out") is True or entry.get("in_use", True) is False
                or peerlist.dormant_reason(entry) is not None):
            continue
        if drawn.read(entry.get("drawn")) is not None:
            return True
        peer_id = entry.get("id")
        if not isinstance(peer_id, str) or not peer_id:
            continue
        intent = ways._read_intent(settings, peer_id)
        if (intent["edge"] is False or intent["edges"] or intent["corners"]
                or set(intent["thirds"]) != set(ways.PARTS)):
            return True
    return False


def _active_profile(settings):
    if not isinstance(settings, dict):
        return {}
    desk = settings.get("crossing_desk")
    if not isinstance(desk, dict):
        return {}
    pid = active_id(settings)
    profile = desk.get("profiles", {}).get(pid)
    return profile if isinstance(profile, dict) else {}


def _zone_author(profile, zone_id):
    registers = profile.get("zone_registers") if isinstance(profile, dict) else None
    reg = registers.get(zone_id) if isinstance(registers, dict) else None
    return reg.get("by", "") if isinstance(reg, dict) else ""


def has_own_custom_zones(settings):
    """Whether this computer has any custom painted zones (active or paused) in the active profile."""
    if not isinstance(settings, dict):
        return False
    machine = settings.get("machine_id", "")
    profile = _active_profile(settings)
    if machine and desk_zones.custom_zones(profile_zone_document(profile), computer=machine):
        return True
    own = settings.get("crossing_own")
    paused = own.get("paused_zones") if isinstance(own, dict) else None
    pid = active_id(settings)
    return isinstance(paused, dict) and bool(paused.get(pid))


def shared_desk_has_custom_zones(settings):
    """Whether another machine on a Shared desk saved custom painted zones while this machine is in Easy mode."""
    if not isinstance(settings, dict) or not same_ways_on(settings) or advanced_edges_on(settings):
        return False
    machine = settings.get("machine_id", "")
    profile = _active_profile(settings)
    for zone in desk_zones.custom_zones(profile_zone_document(profile)):
        author = _zone_author(profile, zone["id"])
        if author and author != machine:
            return True
        if zone["computer"] != machine:
            return True
    return False


def needs_advanced_edges(settings):
    """Whether existing zones, VM screen overrides, or custom ledger intent require Advanced edges."""
    if not isinstance(settings, dict):
        return False
    machine = settings.get("machine_id", "")
    profile = _active_profile(settings)
    if machine and not desk_zones.is_easy_compatible(profile_zone_document(profile), computer=machine):
        return True
    if has_vm_screen_override(settings):
        return True
    if has_custom_ledger_setup(settings):
        return True
    return False


def advanced_edges_on(settings):
    """Whether Advanced edges override Easy mode on this computer (local per-machine UI switch)."""
    if not isinstance(settings, dict):
        return False
    own = settings.get("crossing_own")
    choice = own.get("advanced_edges") if isinstance(own, dict) else None
    if type(choice) is bool:
        return choice
    return needs_advanced_edges(settings)


def opens_in_advanced_edges(settings):
    """Whether Crossing opens straight inside the legacy Advanced deck.

    Granular edge segments now live directly on the Crossing map, so Crossing always opens
    on the map rather than redirecting to a separate deck.
    """
    return False


def show_advanced_upgrade_notice(settings):
    """Whether to show the one-time notice for existing users whose custom setup opened in Advanced."""
    if not isinstance(settings, dict):
        return False
    own = settings.get("crossing_own")
    if not isinstance(own, dict):
        return False
    return (own.get("advanced_edges") is None
            and own.get("advanced_upgrade_notice_dismissed") is not True
            and needs_advanced_edges(settings))


def _paused_zone_ids(settings, profile, machine):
    """Locally paused custom zone IDs omitted from runtime while in Easy mode.

    On a Shared desk, custom zones authored by another machine are honoured at runtime so the desk
    stays consistent even if this machine stays in Easy mode.
    """
    if not isinstance(settings, dict) or not machine or advanced_edges_on(settings):
        return []
    own = settings.get("crossing_own")
    if not isinstance(own, dict) or own.get("custom_zones_paused") is not True:
        return []
    shared = same_ways_on(settings)
    backed_up = (own.get("paused_zones") or {}).get(active_id(settings), [])
    backed_up_ids = {zone["id"] for zone in backed_up}
    paused = []
    for zone in profile_zone_document(profile)["zones"]:
        if zone["computer"] != machine:
            continue
        author = _zone_author(profile, zone["id"])
        if shared and author and author != machine:
            continue
        if zone["id"] in backed_up_ids or desk_zones.easy_zone_part(zone) is None:
            paused.append(zone["id"])
    return sorted(paused)


def custom_zones_paused(settings):
    """Whether this computer currently has custom painted zones paused in Easy mode."""
    if not isinstance(settings, dict) or advanced_edges_on(settings):
        return False
    own = settings.get("crossing_own")
    if not isinstance(own, dict) or own.get("custom_zones_paused") is not True:
        return False
    machine = settings.get("machine_id", "")
    profile = _active_profile(settings)
    if _paused_zone_ids(settings, profile, machine):
        return True
    paused = own.get("paused_zones")
    return isinstance(paused, dict) and bool(paused.get(active_id(settings)))


def effective_zone_document(settings, profile=None):
    """Return the active profile's zone document after omitting locally paused custom zones."""
    active_prof = _active_profile(settings) if profile is None else profile
    doc = profile_zone_document(active_prof)
    machine = settings.get("machine_id", "") if isinstance(settings, dict) else ""
    paused_ids = _paused_zone_ids(settings, active_prof, machine)
    if not paused_ids:
        return doc
    return desk_zones.without_custom_zones(doc, machine, zone_ids=paused_ids)


def in_force(settings):
    own = settings["crossing_own"]
    desk = settings["crossing_desk"]
    if not same_ways_on(settings):
        return own["row"], False
    profile = desk["profiles"].get(desk["active"]["value"], {})
    return profile.get("rows", {}).get(settings.get("machine_id"), {}).get("value", {}), True


def runtime_mode(settings):
    return crossing_mode(settings) if same_ways_on(settings) else "edges"


def runtime_row(settings, row=None):
    """Disable crossing ways at runtime while retaining the profile's saved joins."""
    row = in_force(settings)[0] if row is None else row
    if runtime_mode(settings) != "shortcut":
        return row
    projected = copy.deepcopy(row)
    for entry in projected.values():
        intent = entry.get("ways", {}) if isinstance(entry, dict) else {}
        # Empty thirds plus a disabled edge suppress peer routes while local actions remain available.
        intent.update(edge=False, thirds=[], corner=False, corners=[], notch=False)
        entry["ways"] = intent
    return projected


def _zone_display_targets(document, layout, machine):
    own_tile = layout.get(machine) if isinstance(layout, dict) else None
    if not isinstance(own_tile, dict):
        return {}
    targets = {}
    for zone in document.get("zones", []):
        job = zone.get("job") or {}
        peer = job.get("target") if job.get("kind") == "cross" else None
        peer_tile = layout.get(peer) if isinstance(peer, str) else None
        if not isinstance(peer_tile, dict):
            continue
        sides = ([zone["edge"]] if zone.get("shape") == "corner" else
                 [piece["side"] for piece in zone.get("path", [])])
        for screen, contact, target in ways.display_contacts(own_tile, peer_tile):
            if screen.get("display") != zone.get("display") or contact[0] not in sides:
                continue
            targets[(peer, zone.get("display"), contact[0])] = target.get("display")
    return targets


def archive(settings, row, why, now, by=None):
    row = canonical_row(row)
    ident = hashlib.sha256(_json(row)).hexdigest()
    item = {"id": ident, "why": why, "at": _now(now), "row": row}
    if by is not None:
        item["by"] = by
    saved = settings["crossing_own"].setdefault("saved", [])
    saved[:] = [entry for entry in saved if entry.get("id") != ident]
    saved.append(item)


def _archive_edit(settings, row, key, now):
    editing = settings["crossing_own"].setdefault("editing", {})
    if not editing.get(key):
        archive(settings, row, "edited", now)
        editing[key] = True


def put_row(settings, profile_id, machine, row, now, why="edited", by=None, stamp=None):
    desk = settings["crossing_desk"]
    rows = desk["profiles"][profile_id].setdefault("rows", {})
    held = rows.get(machine)
    if machine == settings.get("machine_id"):
        if held is not None:
            if why == "edited":
                _archive_edit(settings, held["value"], profile_id, now)
            else:
                archive(settings, held["value"], why, now, by=by)
        if why != "edited":
            settings["crossing_own"].setdefault("editing", {}).pop(profile_id, None)
    author = settings.get("machine_id", "") if by is None else by
    reg = register(canonical_row(row), now, author, held, floor=desk["on"]["set_at"] + 1)
    if stamp is not None:
        reg["set_at"] = stamp
    rows[machine] = reg
    return ("row", profile_id, machine)


def _local_shape(own, desk):
    def row_shape(row):
        return (isinstance(row, dict) and all(isinstance(peer, str) and isinstance(entry, dict)
                and isinstance(entry.get("ways"), dict) and type(entry.get("notch_return", False)) is bool
                for peer, entry in row.items()))
    shape = (isinstance(own, dict) and type(own.get("format")) is int and own["format"] == FORMAT
            and type(own.get("use_own")) is bool and type(own.get("shake")) is bool
            and type(own.get("shake_sensitivity", 100)) is int
            and 50 <= own.get("shake_sensitivity", 100) <= 200
            and row_shape(own.get("row")) and row_shape(own.get("applied"))
            and isinstance(own.get("saved"), list)
            and all(isinstance(item, dict) and row_shape(item.get("row"))
                    and isinstance(item.get("id"), str) and type(item.get("at")) is int
                    and isinstance(item.get("why"), str) for item in own["saved"])
            and isinstance(desk, dict) and type(desk.get("format")) is int and desk["format"] == FORMAT
            and isinstance(desk.get("on"), dict) and type(desk["on"].get("value")) is bool
            and isinstance(desk.get("active"), dict) and isinstance(desk.get("profiles"), dict)
            and isinstance(desk.get("status"), dict)
            and isinstance(desk["active"].get("value"), str)
            and desk["active"].get("value") in desk["profiles"]
            and all(isinstance(p, dict) and isinstance(p.get("rows"), dict)
                    and isinstance(p.get("home"), dict)
                    and all(isinstance(r, dict) and isinstance(r.get("value"), dict)
                            for r in p["rows"].values()) for p in desk["profiles"].values()))
    if not shape or not isinstance(own.get("editing", {}), dict):
        return False
    if "advanced_edges" in own and own["advanced_edges"] is not None and type(own["advanced_edges"]) is not bool:
        return False
    if "custom_zones_paused" in own and type(own["custom_zones_paused"]) is not bool:
        return False
    if ("advanced_upgrade_notice_dismissed" in own
            and type(own["advanced_upgrade_notice_dismissed"]) is not bool):
        return False
    if "paused_zones" in own:
        pz = own["paused_zones"]
        if (not isinstance(pz, dict)
                or any(not isinstance(k, str) or not isinstance(v, list)
                       or any(not desk_zones.valid_zone(z) for z in v)
                       for k, v in pz.items())):
            return False
    if "applied_paused_zones" in own:
        apz = own["applied_paused_zones"]
        if not isinstance(apz, list) or any(not isinstance(item, str) for item in apz):
            return False
    if any(not _profile_id(pid) for pid in desk["profiles"]):
        return False
    for path, reg in _paths(desk):
        if not _valid_stamp(reg, settings_sync.MAX_STAMP):
            return False
        kind, value = path[0], reg.get("value")
        if kind == "active" and not _profile_id(value):
            return False
        if kind == "name" and (not isinstance(value, str) or not 1 <= len(value.strip()) <= 32):
            return False
        if kind == "home" and not (path[2] == "shake" and type(value) is bool
                or path[2] == "sensitivity" and type(value) is int and 50 <= value <= 200):
            return False
        if kind == "row" and (protocol.read_id(path[2]) is None or not _valid_row(value)):
            return False
        if kind == "status" and (reg["by"] != path[1] or not _valid_status(value)):
            return False
        if kind == "picture" and _picture(reg) is None:
            return False
        if kind == "zone" and (not isinstance(path[2], str) or not path[2].isascii()
                or not 1 <= len(path[2]) <= 128
                or value is not None and (not desk_zones.valid_zone(value) or value.get("id") != path[2])):
            return False
        if kind == "notch" and (not isinstance(path[2], str) or not path[2].isascii()
                or not 1 <= len(path[2]) <= 128 or not isinstance(path[3], str)
                or not path[3].isascii() or len(path[3]) > 128 or value is not None and (
                    not desk_zones.valid_notch(value) or value.get("computer") != path[2]
                    or (value.get("display") or "") != path[3])):
            return False
        if kind == "screen_name" and (not _lock_key(path[2]) or path[2] == ""
                or not _lock_key(path[3])
                or screen_names.normalise_name(value) is None
                or value != screen_names.normalise_name(value)):
            return False
    return True


def _migrate_painted_profile(profile, profile_id, now, by):
    doc = profile_zone_document(profile)
    migrated, changed = edge_segments.migrate_painted_document(doc)
    if not changed:
        return False
    put_zone_document(profile, profile_id, migrated, now, by)
    sync_legacy_zone_snapshot(profile)
    return True


def _migrate_paused_zones(own):
    paused_map = own.get("paused_zones")
    if not isinstance(paused_map, dict):
        return
    for pid, zones in list(paused_map.items()):
        if not isinstance(zones, list) or not zones:
            continue
        doc = desk_zones.normalise({"version": desk_zones.VERSION, "zones": zones, "notches": []})
        migrated, changed = edge_segments.migrate_painted_document(doc)
        if changed:
            paused_map[pid] = migrated["zones"]


def before_load(raw, *, now=None):
    saved = copy.deepcopy(raw)
    if isinstance(saved.get("zones"), list):
        # Empty painted remnants carry no area; they must not become unrestricted legacy edges.
        saved["zones"] = [zone for zone in saved["zones"]
                          if not isinstance(zone, dict) or "contact_span" not in zone
                          or return_edge.normalise_contact_span(zone["contact_span"]) is not None]
    now = _now(now)
    notes = []
    own, desk = saved.get("crossing_own"), saved.get("crossing_desk")
    if not _local_shape(own, desk):
        for key in ("crossing_own", "crossing_desk"):
            if key in saved:
                aside = key + "_unreadable"
                if aside in saved:
                    saved.setdefault(aside + "_history", []).append(saved[aside])
                saved[aside] = saved[key]
        row = live_row(saved, send_only=False)
        migration_mode = _migration_mode(saved, DESK_ID, fallback_row=row)
        saved["crossing_own"] = dict(format=FORMAT, use_own=False, row=row, shake=True,
                                     shake_sensitivity=100,
                                     applied=copy.deepcopy(row), saved=[])
        saved["crossing_desk"] = _blank_desk()
        profile = saved["crossing_desk"]["profiles"][DESK_ID]
        profile["mode"] = register(migration_mode, now, saved.get("machine_id", ""))
        profile["zones"] = register(_legacy_zone_document(saved), now, saved.get("machine_id", ""))
        _seed_zone_registers(profile)
        _migrate_painted_profile(profile, DESK_ID, now, saved.get("machine_id", ""))
        for peer in saved.get("peers", []):
            if isinstance(peer, dict):
                peer.pop("drawn", None)
        archive(saved, row, "upgrade", now)
        saved[UPGRADE_PENDING] = True
        return saved, ["upgraded"]
    own["row"] = canonical_row(own["row"])
    own["applied"] = canonical_row(own["applied"])
    own.setdefault("shake_sensitivity", 100)
    # 1.5.18 left this absent on non-sending peers; keep its recorded choice across the new default.
    for entry in saved.get("peers", []):
        applied = own["applied"].get(entry.get("id")) if isinstance(entry, dict) else None
        if applied is not None and "notch_return" not in entry:
            entry["notch_return"] = applied["notch_return"]
    current = live_row(saved, send_only=False)
    changed = {peer: entry for peer, entry in current.items()
               if peer in own["applied"] and entry != own["applied"][peer]}
    if changed:
        archive(saved, own["row"], "older_version", now)
        own["row"].update(copy.deepcopy(changed))
        own["use_own"] = True
        own.setdefault("editing", {}).pop("own", None)
        notes.append("older_version")
    for peer, entry in current.items():
        if peer not in own["applied"] and peer not in own["row"]:
            own["row"][peer] = entry
    for profile_id, profile in desk["profiles"].items():
        if not isinstance(profile.get("mode"), dict):
            profile["mode"] = register(_migration_mode(saved, profile_id), now,
                                        saved.get("machine_id", ""))
        if not isinstance(profile.get("zones"), dict):
            document = _legacy_zone_document(saved) if profile_id == desk["active"]["value"] else desk_zones.empty()
            profile["zones"] = register(document, now, saved.get("machine_id", ""))
            if profile_id == desk["active"]["value"]:
                for peer in saved.get("peers", []):
                    if isinstance(peer, dict):
                        peer.pop("drawn", None)
        _seed_zone_registers(profile)
        _migrate_painted_profile(profile, profile_id, now, saved.get("machine_id", ""))
    _migrate_paused_zones(own)
    if own.get("use_own") is True:
        if same_ways_on(saved):
            profile_id = desk["active"]["value"]
            if profile_id in desk["profiles"] and saved.get("machine_id"):
                held = desk["profiles"][profile_id].get("rows", {}).get(saved["machine_id"])
                if held is None or canonical_row(held.get("value")) != canonical_row(own["row"]):
                    put_row(saved, profile_id, saved["machine_id"], own["row"], now,
                            why="replaced_by")
        own["use_own"] = False
    # The loader has acknowledged these changes; reconcile must not misattribute
    # them to a fresh page edit or send them back into the shared desk.
    own["applied"] = current
    return saved, notes


def after_load(settings, *, platform, capable=(), now=None, app=APP_VERSION):
    saved = copy.deepcopy(settings)
    if saved.pop(UPGRADE_PENDING, False):
        saved["crossing_own"]["row"] = live_row(saved, send_only=False)
        saved["crossing_own"]["applied"] = live_row(saved, send_only=False)
    saved, paths = reconcile(saved, platform=platform, capable=capable, now=now, app=app)
    refresh_preferences(saved)
    return saved, paths


def apply_transitions(settings, before_desk, now):
    desk, own = settings["crossing_desk"], settings["crossing_own"]
    machine = settings.get("machine_id", "")
    was_on = before_desk["on"]["value"] is True
    is_on = desk["on"]["value"] is True
    old_id, active = before_desk["active"]["value"], desk["active"]["value"]
    paths = []
    if was_on and not is_on:
        old = before_desk["profiles"].get(old_id, {}).get("rows", {}).get(machine)
        if old is not None:
            archive(settings, own["row"], "sync_off", now)
            own["row"] = canonical_row(old["value"])
            own.setdefault("editing", {}).pop("own", None)
    profile = desk["profiles"].get(active)
    if profile is None:
        return paths
    row = profile.setdefault("rows", {}).get(machine)
    if not was_on and is_on and (row is None or row["set_at"] <= desk["on"]["set_at"]):
        paths.append(put_row(settings, active, machine, own["row"], now, why="seeded",
                             stamp=desk["on"]["set_at"]))
    elif is_on and row is None:
        paths.append(put_row(settings, active, machine, own["row"], now, why="seeded", stamp=0))
    if old_id != active and was_on:
        old = before_desk["profiles"].get(old_id, {}).get("rows", {}).get(machine)
        if old:
            archive(settings, old["value"], "replaced_by", now, by=desk["active"]["by"])
    return paths


def reconcile(settings, *, platform, capable=(), live=None, gone=None, now=None, app=APP_VERSION):
    saved = copy.deepcopy(settings)
    if "crossing_own" not in saved or saved.get(UPGRADE_PENDING):
        return saved, []
    now = _now(now)
    own, desk = saved["crossing_own"], saved["crossing_desk"]
    active, machine = desk["active"]["value"], saved.get("machine_id", "")
    # The caller's desk is the one before: apply_transitions only reads it, and `saved` is a copy.
    paths = apply_transitions(saved, settings["crossing_desk"], now)
    row, shared = in_force(saved)
    row = canonical_row(row)
    # Every desktop peer is captured, whether or not this machine sends to it, so an edit made while
    # sending is off is never projected over when it is turned back on.
    current, applied = live_row(saved, send_only=False), canonical_row(own.get("applied", {}))
    edits = {peer: value for peer, value in current.items() if peer in applied and value != applied[peer]}
    updates = {peer: value for peer, value in current.items() if peer not in row}
    updates.update(edits)
    if updates:
        if shared:
            updated = {**row, **updates}
            paths.append(put_row(saved, active, machine, updated, now))
            row = updated
        else:
            if edits:
                _archive_edit(saved, row, "own", now)
            row.update(copy.deepcopy(updates))
            own["row"] = row
    entries = {entry["id"]: entry for entry in saved.get("peers", [])
               if isinstance(entry, dict) and ways._zoned(entry) and entry.get("send", True) is True}
    for peer, intent in row.items():
        if peer in entries:
            entries[peer]["ways"] = copy.deepcopy(intent["ways"])
            entries[peer]["ways"]["notch"] = platform == "mac" and intent["ways"]["notch"]
            entries[peer]["notch_return"] = intent["notch_return"]
    # One notch, by exactly the rule every crossing event applies first (crossing_state._initial):
    # ways.notch_holder, the first machine in peer order that is in use, not left out and not dormant.
    # A different rule here would have each event untick what this ticks, and the next reconcile would
    # take that for a person's edit.
    holder = ways.notch_holder(saved)
    if holder is not None:
        for entry in saved.get("peers", []):
            if ways._zoned(entry) and entry.get("id") != holder and isinstance(entry.get("ways"), dict):
                entry["ways"]["notch"] = False
    changed = live_row(saved, send_only=False) != current
    compile_settings = copy.deepcopy(saved)
    if runtime_mode(saved) == "shortcut":
        runtime = runtime_row(saved, row)
        runtime_by_peer = {peer: intent["ways"] for peer, intent in runtime.items()}
        for entry in compile_settings.get("peers", []):
            peer = entry.get("id") if isinstance(entry, dict) else None
            if peer in runtime_by_peer:
                entry["ways"] = copy.deepcopy(runtime_by_peer[peer])
                entry.pop("drawn", None)
    layout = compile_settings.get("layout") or ways.derive_layout(compile_settings)
    result = ways.compile_layout(compile_settings, layout, platform=platform, capable=capable,
                                 live=live, gone=gone, now=now)
    if result.get("accepted"):
        compiled_settings = result["settings"]
        if changed:
            desired_peers = {entry.get("id"): entry for entry in saved.get("peers", [])
                             if isinstance(entry, dict)}
            for entry in compiled_settings.get("peers", []):
                held = desired_peers.get(entry.get("id")) if isinstance(entry, dict) else None
                if held is not None:
                    for key in ("ways", "notch_return", "drawn"):
                        if key in held:
                            entry[key] = copy.deepcopy(held[key])
                        else:
                            entry.pop(key, None)
            saved = compiled_settings
            own, desk = saved["crossing_own"], saved["crossing_desk"]
        else:
            saved["zones"] = compiled_settings.get("zones", [])
    active_profile = desk.get("profiles", {}).get(active, {})
    paused_ids = _paused_zone_ids(saved, active_profile, machine)
    zone_document = desk_zones.runtime_document(effective_zone_document(saved, active_profile), saved)
    display_targets = _zone_display_targets(zone_document, saved.get("layout", {}), machine)
    compiled = desk_zones.compile_runtime(
        zone_document, machine,
        display_targets=display_targets,
        unavailable_targets={entry.get("id") for entry in saved.get("peers", [])
                             if isinstance(entry, dict) and ways.crossing_unavailable(entry, gone)})

    def zone_key(zone):
        contact_span = zone.get("contact_span")
        return (zone.get("peer"), zone.get("kind"), zone.get("display"), zone.get("side"),
                tuple(contact_span) if isinstance(contact_span, list) else contact_span,
                zone.get("corner"))
    peer_sides = {entry.get("id"): entry.get("side") for entry in saved.get("peers", [])
                  if isinstance(entry, dict)}
    routes = []
    for source in saved.get("zones", []):
        if source.get("peer") == "":
            continue
        zone = dict(source)
        if zone.get("kind") in ("edge", "part") and zone.get("side") not in ways.EDGES:
            side = peer_sides.get(zone.get("peer"))
            if side in ways.EDGES:
                zone["side"] = side
        routes.append(zone)
    runtime_zones = desk_zones.mask_automatic_zones(routes, zone_document, machine)
    known_zones = {zone_key(zone) for zone in runtime_zones}
    runtime_zones.extend(zone for zone in compiled["zones"] if zone_key(zone) not in known_zones)
    legacy = desk_zones.mask_automatic_zones(ways.legacy_zones(saved), zone_document, machine)
    saved["zones"] = runtime_zones + legacy
    compiled_actions = compiled["actions"] if feature_flags.edge_actions_enabled() else []
    if isinstance(saved.get("virtual_desktops"), dict) or compiled_actions:
        desktops = virtual_desktops.normalise(saved.get("virtual_desktops"),
                                               platform=platform if platform in ("mac", "linux") else "windows")
        owned_ids = {identity for profile in desk.get("profiles", {}).values()
                     if isinstance(profile, dict) and isinstance(profile.get("zone_registers"), dict)
                     for identity in profile["zone_registers"]}
        for paused_list in (own.get("paused_zones") or {}).values():
            if isinstance(paused_list, list):
                owned_ids.update(z.get("id") for z in paused_list if isinstance(z, dict) and z.get("id"))
        owned_ids.update(action.get("id") for action in compiled["actions"])
        retained = [action for action in desktops["actions"]
                    if not _zone_action_owned(action.get("id"), owned_ids)]
        saved["virtual_desktops"] = {**desktops, "actions": [*retained, *compiled_actions]}
    if paused_ids:
        own["applied_paused_zones"] = paused_ids
    else:
        own.pop("applied_paused_zones", None)
    own["applied"] = live_row(saved, send_only=False)
    peer_ids = {p.get("id") for p in saved.get("peers", []) if isinstance(p, dict)}
    held_row = desk["profiles"][active].get("rows", {}).get(machine)
    mode_register = desk["profiles"][active].get("mode", {})
    zones_register = desk["profiles"][active].get("zones", {})
    zone_revision = _zone_revision(desk["profiles"][active])
    value = {"app": app, "platform": platform, "in_force": "desk" if shared else "own", "profile": active,
             "row": [held_row["set_at"], held_row["by"]] if shared and held_row else None,
             "waiting": [peer for peer in row if peer not in peer_ids],
             "mode": [mode_register.get("set_at", 0), mode_register.get("by", "")],
             "zones": [zones_register.get("set_at", 0), zones_register.get("by", "")],
             "zone_revision": zone_revision}
    held = desk["status"].get(machine)
    if held is None or held.get("value") != value:
        desk["status"][machine] = register(value, now, machine, held)
        paths.append(("status", machine))
    return saved, list(dict.fromkeys(paths))


def reconciled(settings, *, platform, app=APP_VERSION):
    """True only when reconcile would give these settings back as they are (by ==) and send nothing:
    reconcile's own steps, read without copying. A machine relaying a burst meets this on nearly
    every message, and reconcile's copy of the whole settings was most of what each one cost. False
    whenever any step would write, so the caller runs reconcile itself."""
    if "crossing_own" not in settings or settings.get(UPGRADE_PENDING):
        return False
    if any(isinstance(zone, dict) and "contact_span" in zone
           and return_edge.normalise_contact_span(zone.get("contact_span")) is None
           for zone in settings.get("zones", [])):
        return False
    own, desk = settings["crossing_own"], settings["crossing_desk"]
    active, machine = desk["active"]["value"], settings.get("machine_id", "")
    profile = desk["profiles"].get(active)
    if not isinstance(profile, dict) or not isinstance(profile.get("rows"), dict):
        return False
    # apply_transitions, with nothing having changed since: only seeding this machine's row.
    if desk["on"]["value"] is True and profile["rows"].get(machine) is None:
        return False
    row, shared = in_force(settings)
    row = canonical_row(row)
    current, applied = live_row(settings, send_only=False), canonical_row(own.get("applied", {}))
    if any(peer not in row or peer in applied and value != applied[peer] for peer, value in current.items()):
        return False
    # The in-force row projected onto the peers, then the notch unticked from all but its holder.
    entries = {entry["id"]: entry for entry in settings.get("peers", [])
               if isinstance(entry, dict) and ways._zoned(entry) and entry.get("send", True) is True}
    for peer, intent in row.items():
        entry = entries.get(peer)
        if entry is None:
            continue
        projected = {**intent["ways"], "notch": platform == "mac" and intent["ways"]["notch"]}
        if entry.get("ways") != projected or entry.get("notch_return", None) != intent["notch_return"]:
            return False
    holder = ways.notch_holder(settings)
    if holder is not None and any(
            ways._zoned(entry) and entry.get("id") != holder and isinstance(entry.get("ways"), dict)
            and entry["ways"].get("notch") is not False for entry in settings.get("peers", [])):
        return False
    if own.get("applied") != current:
        return False
    paused_ids = _paused_zone_ids(settings, profile, machine)
    if paused_ids:
        if own.get("applied_paused_zones") != paused_ids:
            return False
    elif "applied_paused_zones" in own:
        return False
    peer_ids = {p.get("id") for p in settings.get("peers", []) if isinstance(p, dict)}
    held_row = profile["rows"].get(machine)
    mode_register = profile.get("mode", {})
    zones_register = profile.get("zones", {})
    zone_revision = _zone_revision(profile)
    value = {"app": app, "platform": platform, "in_force": "desk" if shared else "own", "profile": active,
             "row": [held_row["set_at"], held_row["by"]] if shared and held_row else None,
             "waiting": [peer for peer in row if peer not in peer_ids],
             "mode": [mode_register.get("set_at", 0), mode_register.get("by", "")],
             "zones": [zones_register.get("set_at", 0), zones_register.get("by", "")],
             "zone_revision": zone_revision}
    held = desk.get("status", {}).get(machine)
    return held is not None and held.get("value") == value


def _profile_id(value):
    return value == DESK_ID or protocol.read_id(value) is not None


def _valid_stamp(reg, now):
    if not isinstance(reg, dict) or type(reg.get("set_at")) is not int:
        return False
    stamp, by = reg["set_at"], reg.get("by")
    return (0 <= stamp <= settings_sync.MAX_STAMP and stamp <= now + AHEAD
            and (by == "" and stamp == 0 or protocol.read_id(by) is not None))


def _valid_row(row):
    if not isinstance(row, dict) or len(row) > 32:
        return False
    for peer, entry in row.items():
        if protocol.read_id(peer) is None or not isinstance(entry, dict) or not isinstance(entry.get("ways"), dict):
            return False
        intent = entry["ways"]
        if set(entry) - {"ways", "notch_return"} or set(intent) - {"edge", "thirds", "edges", "corner", "corner_at", "corners", "notch"}:
            return False
        if any(type(intent[key]) is not bool for key in ("edge", "corner", "notch") if key in intent):
            return False
        if "notch_return" in entry and type(entry["notch_return"]) is not bool:
            return False
        for key, choices in (("thirds", ways.PARTS), ("edges", ways.EDGES), ("corners", ways.CORNERS)):
            if key in intent:
                picked = intent[key]
                if (not isinstance(picked, list) or key == "thirds" and not picked
                        or any(not isinstance(v, str) or v not in choices for v in picked)
                        or len(picked) != len(set(picked))):
                    return False
        if "corner_at" in intent and intent["corner_at"] not in ways.CORNERS:
            return False
    return True


def _valid_status(value):
    return (isinstance(value, dict) and "row" in value
            and isinstance(value.get("app"), str) and len(value["app"]) <= 64
            and value.get("platform") in ("mac", "pc", "windows", "linux")
            and value.get("in_force") in ("own", "desk") and _profile_id(value.get("profile"))
            and isinstance(value.get("waiting"), list) and len(value["waiting"]) <= 32
            and all(protocol.read_id(peer) is not None for peer in value["waiting"])
            and (value.get("row") is None or isinstance(value["row"], list) and len(value["row"]) == 2
                 and type(value["row"][0]) is int and 0 <= value["row"][0] <= settings_sync.MAX_STAMP
                 and (value["row"][1] == "" or protocol.read_id(value["row"][1]) is not None))
            and all(key not in value or isinstance(value[key], list) and len(value[key]) == 2
                    and type(value[key][0]) is int and 0 <= value[key][0] <= settings_sync.MAX_STAMP
                    and (value[key][1] == "" or protocol.read_id(value[key][1]) is not None)
                    for key in ("mode", "zones"))
            and ("zone_revision" not in value or isinstance(value["zone_revision"], str)
                 and len(value["zone_revision"]) == 64
                 and all(char in "0123456789abcdef" for char in value["zone_revision"])))


def _zone_revision(profile):
    zones = profile.get("zone_registers", {})
    notches = profile.get("notch_registers", {})
    payload = {"zones": zones if isinstance(zones, dict) else {},
               "notches": notches if isinstance(notches, dict) else {}}
    return hashlib.sha256(_json(payload)).hexdigest()


def _zone_action_owned(action_id, zone_ids):
    if not isinstance(action_id, str):
        return False
    for identity in zone_ids:
        if action_id == identity:
            return True
        prefix = f"{identity}-piece-"
        suffix = action_id[len(prefix):] if action_id.startswith(prefix) else ""
        if suffix.isdigit() and int(suffix) > 0:
            return True
    return False


def _picture(reg):
    tiles = reg.get("tiles")
    if not isinstance(tiles, dict) or len(tiles) > 33:
        return None
    result = {}
    for peer, tile in tiles.items():
        if (protocol.read_id(peer) is None or not isinstance(tile, dict)
                or any(type(tile.get(key)) is not int for key in ("x", "y", "w", "h"))
                or tile["w"] <= 0 or tile["h"] <= 0):
            return None
        result[peer] = {key: tile[key] for key in ("x", "y", "w", "h")}
        if "display_picture" in tile:
            from core.physical_displays import valid_picture
            if not valid_picture(tile["display_picture"]):
                return None
            result[peer]["display_picture"] = copy.deepcopy(tile["display_picture"])
        from core import screen_sizes
        if screen_sizes.MAP_FRAMES in tile:
            picture = tile[screen_sizes.MAP_FRAMES]
            if not screen_sizes.valid_frames(picture):
                return None
            result[peer][screen_sizes.MAP_FRAMES] = copy.deepcopy(picture)
        offsets = tile.get("display_offsets", {})
        if (not isinstance(offsets, dict) or len(offsets) > 16 or any(
            not isinstance(key, str) or not key.isascii() or not 1 <= len(key) <= 64
            or not isinstance(offset, dict) or any(type(offset.get(k)) is not int for k in ("x", "y"))
            for key, offset in offsets.items())):
            return None
        if offsets:
            result[peer]["display_offsets"] = {key: {k: offset[k] for k in ("x", "y")}
                                              for key, offset in offsets.items()}
    return {"set_at": reg["set_at"], "by": reg["by"], "tiles": result}


def _paths(desk):
    for key in ("on", "active"):
        if key in desk:
            yield (key,), desk[key]
    for pid, profile in desk.get("profiles", {}).items():
        for key in ("name", "removed", "picture", "mode", "zones"):
            if profile.get(key) is not None:
                yield (key, pid), profile[key]
        zone_registers = profile.get("zone_registers", {})
        if isinstance(zone_registers, dict):
            for identity, reg in zone_registers.items():
                yield ("zone", pid, identity), reg
        notch_registers = profile.get("notch_registers", {})
        if isinstance(notch_registers, dict):
            for computer, displays in notch_registers.items():
                if isinstance(displays, dict):
                    for display, reg in displays.items():
                        yield ("notch", pid, computer, display), reg
        lock_registers = profile.get("lock_registers", {})
        if isinstance(lock_registers, dict):
            for computer, displays in lock_registers.items():
                if isinstance(displays, dict):
                    for display, reg in displays.items():
                        yield ("lock", pid, computer, display), reg
        screen_name_registers = profile.get("screen_name_registers", {})
        if isinstance(screen_name_registers, dict):
            for computer, displays in screen_name_registers.items():
                if isinstance(displays, dict):
                    for display, reg in displays.items():
                        yield ("screen_name", pid, computer, display), reg
        for key, value in profile.get("home", {}).items():
            yield ("home", pid, key), value
        for machine, row in profile.get("rows", {}).items():
            yield ("row", pid, machine), row
    for machine, status in desk.get("status", {}).items():
        yield ("status", machine), status


def _nest(path, value):
    """`value` alone at `path`, shaped as _store would place it in an empty desk, not copied."""
    kind = path[0]
    if kind in ("on", "active"):
        return {kind: value}
    if kind == "status":
        return {"status": {path[1]: value}}
    if kind in ("row", "home"):
        return {"profiles": {path[1]: {"rows" if kind == "row" else "home": {path[2]: value}}}}
    if kind == "zone":
        return {"profiles": {path[1]: {"zone_registers": {path[2]: value}}}}
    if kind == "notch":
        return {"profiles": {path[1]: {"notch_registers": {path[2]: {path[3]: value}}}}}
    if kind == "lock":
        return {"profiles": {path[1]: {"lock_registers": {path[2]: {path[3]: value}}}}}
    if kind == "screen_name":
        return {"profiles": {path[1]: {"screen_name_registers": {path[2]: {path[3]: value}}}}}
    return {"profiles": {path[1]: {kind: value}}}


def _store(desk, path, value):
    kind = path[0]
    if kind in ("on", "active"):
        desk[kind] = copy.deepcopy(value)
    elif kind == "status":
        desk.setdefault("status", {})[path[1]] = copy.deepcopy(value)
    else:
        profile = desk.setdefault("profiles", {}).setdefault(path[1], {})
        if kind in ("row", "home"):
            profile.setdefault("rows" if kind == "row" else "home", {})[path[2]] = copy.deepcopy(value)
        elif kind == "zone":
            profile.setdefault("zone_registers", {})[path[2]] = copy.deepcopy(value)
        elif kind == "notch":
            profile.setdefault("notch_registers", {}).setdefault(path[2], {})[path[3]] = copy.deepcopy(value)
        elif kind == "lock":
            profile.setdefault("lock_registers", {}).setdefault(path[2], {})[path[3]] = copy.deepcopy(value)
        elif kind == "screen_name":
            profile.setdefault("screen_name_registers", {}).setdefault(path[2], {})[path[3]] = copy.deepcopy(value)
        else:
            profile[kind] = copy.deepcopy(value)


def changed_paths(before, after):
    """The register paths whose register differs between two desks (each a desk_message), for
    sending whatever changed a desk, whichever event changed it."""
    held = dict(_paths(before or {}))
    return [path for path, register in _paths(after or {}) if held.get(path) != register]


def desk_message(settings, paths=None):
    desk = settings.get("crossing_desk", {})
    if paths is None:
        return copy.deepcopy({key: value for key, value in desk.items() if key != "format"})
    selected = {tuple(path) for path in paths}
    result = {}
    for path, value in _paths(desk):
        if path in selected:
            _store(result, path, value)
    return result


def read_desk_state(data, now=None, capabilities=None):
    now = _now(now)
    if not settings_sync._valid_envelope(data, now):
        return None
    desk = data.get("desk")
    if not isinstance(desk, dict):
        return None
    try:
        if len(_json(desk)) > MAX_DESK_BYTES:
            return None
    except (TypeError, ValueError, UnicodeError):
        return None
    clean = {}
    # Structural containers are checked before walking them; each leaf stands alone.
    source = {key: desk[key] for key in ("on", "active") if key in desk}
    source["status"] = desk.get("status") if isinstance(desk.get("status"), dict) else {}
    source["profiles"] = {}
    if isinstance(desk.get("profiles"), dict):
        for pid, profile in desk["profiles"].items():
            if not _profile_id(pid) or not isinstance(profile, dict):
                continue
            source["profiles"][pid] = {key: profile[key] for key in (
                "name", "removed", "picture", "mode", "zones") if key in profile}
            accept_zone_registers = (capabilities is None
                                     or ZONE_REGISTERS_CAPABILITY in capabilities)
            if accept_zone_registers:
                for key in ("zone_registers", "notch_registers"):
                    if isinstance(profile.get(key), dict):
                        source["profiles"][pid][key] = profile[key]
            for key in ("home", "rows", "lock_registers", "screen_name_registers"):
                if isinstance(profile.get(key), dict):
                    source["profiles"][pid][key] = profile[key]
    for path, reg in _paths(source):
        if not _valid_stamp(reg, now):
            continue
        kind, value = path[0], reg.get("value")
        good = False
        if kind == "on":
            good = type(value) is bool
        elif kind == "active":
            good = _profile_id(value)
        elif kind == "name":
            good = isinstance(value, str) and 1 <= len(value.strip()) <= 32
            if good:
                value = value.strip()
        elif kind == "mode":
            good = value in ("edges", "shortcut")
        elif kind == "zones":
            good = desk_zones.validate(value)
        elif kind == "zone":
            good = (isinstance(path[2], str) and path[2].isascii() and 1 <= len(path[2]) <= 128 and (
                value is None or desk_zones.valid_zone(value) and value.get("id") == path[2])
                    )
        elif kind == "notch":
            good = (isinstance(path[2], str) and path[2].isascii() and 1 <= len(path[2]) <= 128
                    and isinstance(path[3], str) and path[3].isascii() and len(path[3]) <= 128
                    and (value is None or
                    desk_zones.valid_notch(value) and value.get("computer") == path[2]
                    and (value.get("display") or "") == path[3]))
        elif kind == "lock":
            good = (_lock_key(path[2]) and path[2] != "" and _lock_key(path[3])
                    and type(value) is bool)
        elif kind == "screen_name":
            normalised = screen_names.normalise_name(value)
            good = (_lock_key(path[2]) and path[2] != "" and _lock_key(path[3])
                    and normalised is not None)
            if good:
                value = normalised
        elif kind == "removed":
            _store(clean, path, {"set_at": reg["set_at"], "by": reg["by"]})
            continue
        elif kind == "home":
            good = (path[2] == "shake" and type(value) is bool
                    or path[2] == "sensitivity" and type(value) is int and 50 <= value <= 200)
        elif kind == "row":
            good = protocol.read_id(path[2]) is not None and _valid_row(value)
            if good:
                value = canonical_row(value)
        elif kind == "status":
            good = protocol.read_id(path[1]) is not None and reg["by"] == path[1] and _valid_status(value)
            if good:
                value = {key: value[key] for key in ("app", "platform", "in_force", "profile", "row", "waiting",
                                                   "mode", "zones", "zone_revision") if key in value}
        elif kind == "picture":
            picture = _picture(reg)
            if picture is not None:
                _store(clean, path, picture)
            continue
        if good:
            _store(clean, path, {"value": copy.deepcopy(value), "set_at": reg["set_at"], "by": reg["by"]})
    return clean


def _sort_incoming(desk, incoming, gone, machine):
    """The incoming registers merge_desk takes, each with its register, and the paths it answers
    because this desk holds them newer. Read only."""
    held = dict(_paths(desk))
    taken, answer = [], []
    incoming_paths = dict(_paths(incoming))
    # Expand legacy snapshots here, while absence still means deletion rather than lost context.
    for profile_id, profile in incoming.get("profiles", {}).items():
        legacy = profile.get("zones")
        if (not isinstance(legacy, dict) or profile.get("zone_registers")
                or profile.get("notch_registers")):
            continue
        zones, notches = desk_zones.zone_values(legacy["value"])
        present = set()
        for identity, value in zones.items():
            path = ("zone", profile_id, identity)
            incoming_paths[path] = dict(legacy, value=value)
            present.add(path)
        for (computer, display), value in notches.items():
            path = ("notch", profile_id, computer, display or "")
            incoming_paths[path] = dict(legacy, value=value)
            present.add(path)
        held_profile = desk.get("profiles", {}).get(profile_id, {})
        for path, _register in _paths({"profiles": {profile_id: held_profile}}):
            if path[0] in ("zone", "notch") and path not in present:
                incoming_paths[path] = {"value": None, "set_at": legacy["set_at"], "by": legacy["by"]}
    for path, reg in incoming_paths.items():
        if path[0] not in ("on", "active", "status") and path[1] in gone:
            continue
        old = held.get(path)
        if path == ("active",) and reg["value"] in gone:
            if _pair(reg) > _pair(old):
                taken.append((path, reg))
            answer.append(path)
        elif path[0] == "status" and path[1] == machine:
            if old is not None and _pair(old) > _pair(reg):
                answer.append(path)
        elif _zone_rank(path, reg) > _zone_rank(path, old):
            taken.append((path, reg))
        elif _zone_rank(path, old) > _zone_rank(path, reg):
            answer.append(path)
    return taken, answer


def _zone_rank(path, register_value):
    if path[0] not in ("zone", "notch"):
        return (_pair(register_value),)
    value = (register_value or {}).get("value")
    return (_pair(register_value), value is None, _json(value) if value is not None else b"")


def merge_desk(settings, state, *, source, now=None, borrow=False):
    """Take the newer registers of a desk `state` from `source`: (settings, paths, forward, answer,
    accepted, reason). With `borrow`, a merge that changes nothing hands back `settings` itself, not
    a copy, for a caller that copies what it keeps."""
    now = _now(now)
    unchanged = (lambda: settings) if borrow else (lambda: copy.deepcopy(settings))
    entry = ways._entry(settings, source)
    if (entry is None or entry.get("allow_drive") is not True or entry.get("linked") is not True
            or peerlist.dormant_reason(entry) is not None):
        return unchanged(), [], {}, {}, False, "not_allowed"
    incoming = read_desk_state({"on": False, "set_at": 0, "by": "", "desk": state}, now)
    if incoming is None:
        return unchanged(), [], {}, {}, False, "invalid_desk"
    machine, gone = settings.get("machine_id", ""), set(pruned(settings))
    # The caller's desk is the one before: nothing below writes to `settings`.
    before = settings["crossing_desk"]
    taken, answer = _sort_incoming(before, incoming, gone, machine)
    active = before["active"]["value"]
    if (not taken and active in before["profiles"] and len(before["profiles"]) <= MAX_HELD
            and all(isinstance(p, dict) and "rows" in p and "home" in p for p in before["profiles"].values())
            and not (before["on"]["value"] is True and before["profiles"][active]["rows"].get(machine) is None)):
        # A duplicate or a stale register, the most of what a mesh relays: the full path below would
        # copy everything only to change nothing (no container to add, nothing to prune or seed).
        return unchanged(), [], {}, desk_message(settings, answer), True, ""
    saved = copy.deepcopy(settings)
    desk = saved["crossing_desk"]
    held = dict(_paths(before))
    for path, reg in taken:
        if path == ("active",) and reg["value"] in gone:
            desk["active"] = register(desk["active"]["value"], now, machine, held=desk["active"],
                                      floor=reg["set_at"] + 1)
            continue
        old = held.get(path)
        if path[0] == "row" and path[2] == machine and old is not None:
            archive(saved, old["value"], "replaced_by", now, by=reg["by"])
            saved["crossing_own"].setdefault("editing", {}).pop(path[1], None)
        _store(desk, path, reg)
    affected = {path[1] for path, _reg in taken if path[0] in ("zone", "notch")}
    for profile_id in sorted(affected):
        profile = desk.get("profiles", {}).get(profile_id)
        if isinstance(profile, dict) and sync_legacy_zone_snapshot(profile):
            path = ("zones", profile_id)
            if path not in {item[0] for item in taken}:
                taken.append((path, profile["zones"]))
    taken = [path for path, _ in taken]
    # Independently forwarded deltas can precede the profile's name/home. Keep
    # their active stamp and an empty container so later metadata can complete it.
    active = desk["active"]["value"]
    desk["profiles"].setdefault(active, {"rows": {}, "home": {}})
    for profile in desk["profiles"].values():
        profile.setdefault("rows", {})
        profile.setdefault("home", {})
    for profile_id, profile in desk["profiles"].items():
        # Missing metadata is a placeholder, never a locally authored edit that can beat a delayed register.
        profile.setdefault("mode", {"value": crossing_mode({"crossing_desk": desk}, profile_id),
                                    "set_at": 0, "by": ""})
        profile.setdefault("zones", {"value": desk_zones.empty(), "set_at": 0, "by": ""})
        _seed_zone_registers(profile)
    # MAX_PROFILES limits making one here; two machines apart can each make one, and their union is
    # still taken, or the desk could never agree. Tombstones past MAX_HELD go oldest first, by the
    # same rule on every machine, so MAX_HELD only stops a peer flooding the file with live ones.
    prune_removed(saved, MAX_HELD)
    if len(desk["profiles"]) > MAX_HELD:
        return unchanged(), [], {}, {}, False, "desk_full"
    forward = desk_message(saved, taken)
    reply = desk_message(saved, answer)
    paths = apply_transitions(saved, before, now)
    return saved, paths, forward, reply, True, ""


def _shelved_peers(settings):
    return {entry.get("id") for entry in settings.get("peers", [])
            if entry.get("left_out") is True or entry.get("in_use", True) is False
            or peerlist.dormant_reason(entry) is not None}


def machines_on_desk(settings):
    shelved = _shelved_peers(settings)
    found = [settings.get("machine_id", "")]
    found.extend(entry.get("id") for entry in peerlist.desktops(settings.get("peers", []))
                 if entry.get("id") not in shelved)
    desk = settings.get("crossing_desk", {})
    found.extend(desk.get("status", {}))
    for pid, profile in desk.get("profiles", {}).items():
        if not removed(desk, pid):
            found.extend(profile.get("rows", {}))
            for row in profile.get("rows", {}).values():
                found.extend(row.get("value", {}))
    return list(dict.fromkeys(peer for peer in found if peer and peer not in shelved))


def view_row(settings, machine):
    if machine == settings.get("machine_id"):
        return copy.deepcopy(in_force(settings)[0])
    desk = settings["crossing_desk"]
    return copy.deepcopy(desk["profiles"][desk["active"]["value"]].get("rows", {}).get(machine, {}).get("value", {}))


def view_platform(settings, machine):
    """"mac" or "pc", for drawing a machine's row: its own status says, else this machine's guess."""
    if machine == settings.get("machine_id"):
        return "mac" if settings.get("crossing_desk", {}).get("status", {}).get(machine, {}).get(
            "value", {}).get("platform") == "mac" else "pc"
    status = settings.get("crossing_desk", {}).get("status", {}).get(machine, {}).get("value", {})
    if status.get("platform"):
        return "mac" if status["platform"] == "mac" else "pc"
    return "mac" if (ways._entry(settings, machine) or {}).get("platform") in ("mac", "macos") else "pc"


def view_settings(settings, machine):
    """Settings shaped as `machine` would hold them, so its desk row is drawn by the same ledger and
    ways.reach as this machine's own: its id, the shared picture, and one entry per other machine in
    the picture carrying that row's ways. Built field by field: no token, address or permission."""
    if machine == settings.get("machine_id"):
        return copy.deepcopy(settings)
    row = view_row(settings, machine)
    # Machines not yet in the stored picture sit where the derived layout puts them, as the map
    # and ways.reach draw them, so none drops out of another machine's view.
    layout = {**ways.derive_layout(settings, gap=0), **copy.deepcopy(settings.get("layout", {}))}
    peers = []
    shelved = _shelved_peers(settings)
    for ident in layout:
        if ident == machine:
            continue
        intent = row.get(ident) or {"ways": ways._read_intent({"peers": []}, ident), "notch_return": True}
        contact = ways._rect_contact(layout[machine], layout[ident]) if machine in layout else None
        peers.append({"id": ident, "name": _name(settings, ident), "port": 24820, "send": True,
                      "allow_drive": True, "in_use": True,
                      **({"left_out": True} if ident in shelved else {}),
                      "side": contact[0] if contact and contact[0] in ways.EDGES else "",
                      "ways": copy.deepcopy(intent["ways"]), "notch_return": intent.get("notch_return") is not False})
    return {"schema": 6, "machine_id": machine, "name": _name(settings, machine), "peers": peers,
            "zones": [], "layout": layout, "layout_set_at": settings.get("layout_set_at", 0),
            "layout_by": settings.get("layout_by", "")}


def tile_word(settings, machine, *, linked, caps):
    """The status word on a machine's tile while Same ways is on: Desk, Own, Offline, or Older for a
    machine without profiles. Empty while Same ways is off."""
    if not same_ways_on(settings):
        return ""
    if machine == settings.get("machine_id"):
        return tr("Desk") if in_force(settings)[1] else tr("Own")
    if "profiles" not in caps:
        # Translators: on a map tile, a machine running a Beamer too old to share ways. Keep it short.
        return tr("Older")
    if not linked:
        return tr("Offline")
    status = settings.get("crossing_desk", {}).get("status", {}).get(machine, {}).get("value", {})
    return tr("Own") if status.get("in_force") == "own" else tr("Desk")


def _saved_name(settings, machine):
    entry = ways._entry(settings, machine) or {}
    if not feature_flags.phone_peer_allowed(entry):
        return ""
    layout = settings.get("layout")
    tile = layout.get(machine, {}) if isinstance(layout, dict) else {}
    tile_name = tile.get("name") if isinstance(tile, dict) else None
    return peerlist._name(entry) or (tile_name.strip() if isinstance(tile_name, str) else "")


def _name(settings, machine):
    if machine == settings.get("machine_id"):
        return settings.get("name") or tr("This computer")
    return _saved_name(settings, machine) or tr(peerlist.UNKNOWN_COMPUTER)


def waiting_for_active_row(settings, machine):
    desk = settings.get("crossing_desk")
    desk = desk if isinstance(desk, dict) else {}
    statuses = desk.get("status")
    status = statuses.get(machine, {}) if isinstance(statuses, dict) else {}
    value = status.get("value") if isinstance(status, dict) else None
    active = desk.get("active")
    profile_id = active.get("value") if isinstance(active, dict) else None
    profile = desk.get("profiles", {}).get(profile_id)
    row = profile.get("rows", {}).get(machine) if isinstance(profile, dict) else None
    if (not isinstance(value, dict) or value.get("in_force") != "desk"
            or value.get("profile") != profile_id or not isinstance(row, dict)
            or value.get("row") != [row.get("set_at"), row.get("by")]
            or not isinstance(row.get("value"), dict) or not isinstance(value.get("waiting"), list)):
        return []
    peers = settings.get("peers")
    peers = peers if isinstance(peers, list) else []
    hidden_phones = {entry.get("id") for entry in peers if isinstance(entry, dict)
                     and not feature_flags.phone_peer_allowed(entry)}
    if machine == settings.get("machine_id"):
        paired = {entry.get("id") for entry in peers if isinstance(entry, dict)}
        waiting = [peer for peer in row["value"] if peer not in paired]
    else:
        # A pairing on this computer does not establish a pairing on the remote computer.
        waiting = value["waiting"]
    return [peer for peer in waiting
            if protocol.read_id(peer) is not None and peer in row["value"] and peer not in hidden_phones]


def unlabelled_waiting(settings, machine):
    """Unpaired row peers with no saved name, only while their status matches the active row."""
    return [peer for peer in waiting_for_active_row(settings, machine)
            if not _saved_name(settings, peer)]


def machine_line(settings, machine, *, linked, caps, last_heard):
    """The line under a machine's name on the Crossing page. Its status is restamped only when it
    changes, so `last_heard` is the time its link came up only while no desk message has arrived
    from it on that link; the caller passes None once one has."""
    if "profiles" not in caps:
        return tr("An older Beamer. Its ways are set on it; update it to set them here. Read only")
    if not linked:
        return tr("Offline. It takes these when it next connects")
    desk = settings["crossing_desk"]
    status = desk.get("status", {}).get(machine)
    if status is None:
        return tr("Sending…")
    if isinstance(last_heard, (int, float)) and status["set_at"] < last_heard:
        # This machine's own clock: zoneinfo needs tzdata, which Windows' Python does not ship.
        when = time.strftime("%d-%m-%Y %H:%M", time.localtime(status["set_at"]))
        return tr("Last heard {time}").format(time=when)
    value = status["value"]
    if value.get("in_force") == "own":
        return tr("Keeps its own ways. The desk's are saved for when it uses them")
    waiting = waiting_for_active_row(settings, machine)
    if waiting:
        return tr("Needs pairing with {name}").format(name=joined([_name(settings, p) for p in waiting]))
    row = desk["profiles"][desk["active"]["value"]].get("rows", {}).get(machine)
    if (row is None or value.get("profile") != desk["active"]["value"]
            or value.get("row") != [row["set_at"], row["by"]]):
        return tr("Sending…")
    if machine == settings.get("machine_id"):
        off = [p for p in row["value"] if (ways._entry(settings, p) or {}).get("send") is False]
        if off:
            return tr("{name} is off on that computer").format(name=joined([_name(settings, p) for p in off]))
    return tr("Uses the desk's ways")


def no_way_back(settings, machine):
    desk = settings["crossing_desk"]
    status = desk.get("status", {})
    def known_row(ident):
        value = status.get(ident, {}).get("value")
        if ident != settings.get("machine_id") and not value and not view_row(settings, ident):
            # Neither a status nor a desk row (Same ways off, an older Beamer): unknown, not a wall.
            return None
        if ident != settings.get("machine_id") and value:
            if value.get("in_force") == "own":
                return None  # Own rows never travel; absence of knowledge is not a wall.
            reg = desk["profiles"].get(value.get("profile"), {}).get("rows", {}).get(ident)
            if reg is None or value.get("row") != [reg["set_at"], reg["by"]]:
                return None
            return reg["value"]
        return view_row(settings, ident)
    def zones_from(ident):
        row = known_row(ident)
        if row is None:
            return None
        peers = []
        shelved = _shelved_peers(settings)
        for peer, intent in row.items():
            entry = {"id": peer, "port": 24820, "send": True, **copy.deepcopy(intent)}
            if ident == settings.get("machine_id"):
                actual = ways._entry(settings, peer)
                if actual is None or actual.get("send", True) is False:
                    continue
                for key in ("send", "in_use", "left_out", "side", "dormant"):
                    if key in actual:
                        entry[key] = actual[key]
                if peerlist.dormant_reason(actual) is not None:
                    entry["in_use"] = False
            elif peer in shelved:
                entry["left_out"] = True
            peers.append(entry)
        synthetic = {"machine_id": ident, "peers": peers, "layout": copy.deepcopy(settings.get("layout", {}))}
        platform = status.get(ident, {}).get("value", {}).get("platform", "pc")
        compiled = ways.compile_layout(synthetic, synthetic["layout"], platform=platform,
                                       capable=set(synthetic["layout"]), now=0)
        return [zone for zone in compiled.get("settings", {}).get("zones", []) if not zone.get("off")]
    outgoing = zones_from(machine)
    if outgoing is None:
        return []
    result = []
    for target in dict.fromkeys(zone["peer"] for zone in outgoing):
        back = zones_from(target)
        if back is not None and not any(zone.get("peer") == machine and zone.get("kind") in ("edge", "part")
                                        for zone in back):
            result.append(_name(settings, target))
    return result


def saved_list(settings):
    return sorted(copy.deepcopy(settings.get("crossing_own", {}).get("saved", [])),
                  key=lambda entry: entry["at"], reverse=True)


def shake_on(settings):
    if not same_ways_on(settings):
        return settings["crossing_own"]["shake"] is True
    desk = settings["crossing_desk"]
    return desk["profiles"][desk["active"]["value"]].get("home", {}).get("shake", {}).get("value", True) is True


def shake_sensitivity(settings):
    if not same_ways_on(settings):
        value = settings.get("crossing_own", {}).get("shake_sensitivity", 100)
    else:
        desk = settings.get("crossing_desk", {})
        profile = desk.get("profiles", {}).get(desk.get("active", {}).get("value"), {})
        value = profile.get("home", {}).get("sensitivity", {}).get("value", 100)
    return value if type(value) is int and 50 <= value <= 200 else 100


SHAKE_SENSITIVITY_CHOICES = ((75, N_("Low")), (100, N_("Normal")), (150, N_("High")))


def shake_sensitivity_choice(settings):
    # Display the closest preset without rewriting a saved slider value.
    value = shake_sensitivity(settings)
    return min(SHAKE_SENSITIVITY_CHOICES, key=lambda choice: abs(choice[0] - value))[0]


def profile_list(settings):
    profiles = settings["crossing_desk"]["profiles"]
    desk = settings["crossing_desk"]
    active = {pid: p for pid, p in profiles.items() if not removed(desk, pid) and p.get("name")}
    result = []
    for pid, profile in active.items():
        name = profile["name"]["value"]
        stamps = [reg["set_at"] for _, reg in _paths({"profiles": {pid: profile}}) if reg["set_at"]]
        made = min(stamps, default=0)
        label = name
        if sum(p["name"]["value"] == name for p in active.values()) > 1:
            date = time.strftime("%d-%m-%Y", time.localtime(made))
            label = tr("{name} · {date}").format(name=name, date=date)
        result.append({"id": pid, "name": name, "label": label, "made": made})
    return result
