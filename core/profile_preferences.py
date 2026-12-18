"""The local preferences attached to an existing Crossing profile ID."""

import copy
import os
import tempfile
import time
from pathlib import Path

from core import (audio_product, clipboard, crossing_gate, effect_gallery, effects, keytable, phone_zone, protocol,
                  settings_sync)


KEY = "profile_preferences"
BACKUP_SUFFIX = ".before-global-profiles"

_DESIGN_KEYS = tuple(key for key in settings_sync.DESIGN_KEYS if key != "crossing_designs")
_CROSSING_KEYS = settings_sync.CROSSING_GROUP_KEYS + tuple(
    key for key in settings_sync.SHORTCUT_KEYS
    if key not in (*settings_sync.MAC_TOP_LEVEL, "shortcut", "media_policy"))
_CROSSING_EXTRAS = ("hold_full_screen", "own_screens_hold_full_screen", "own_screens_resistance",
                    "own_screens_resistance_px", "centre_pointer_on_leave")
_MAC_FIELDS = (*_DESIGN_KEYS, *_CROSSING_KEYS, *_CROSSING_EXTRAS, "crossing_excluded_apps", "glow", "notch_style",
               "notch_after_ms", "haptics", "haptic_feel", "haptic_steps")
_QT_FIELDS = {settings_sync.PC_FIELDS.get(key, key): key
              for key in (*_DESIGN_KEYS, *_CROSSING_KEYS, *_CROSSING_EXTRAS, "edge_glow")}
_TOP_FIELDS = ("appearance", "shake_animation", "hide_addresses", "shortcut", "trigger_key", "trigger_style",
               "double_tap_ms", "crossing_modifier", "crossing_excluded_apps", "files_receive", "files_max_mib",
               "files_destination", "clipboard_send_enabled", "clipboard_receive_enabled", "clipboard_excluded_apps")
_PHONE_FIELDS = ("enabled", "position", "size")
_AUDIO_FIELDS = ("enabled", "send_muted", "playback_muted", "hear_controlled")
_LOCAL_SHAKE_FIELDS = ("shake", "shake_sensitivity")
_BOOL_FIELDS = {"glow", "edge_glow", "haptics", "hold_full_screen", "own_screens_hold_full_screen",
                "own_screens_resistance", "centre_pointer_on_leave", "hide_addresses", "files_receive",
                "clipboard_send_enabled",
                "clipboard_receive_enabled", "enabled", "send_muted", "playback_muted", "hear_controlled",
                "shake", "same_names"}
_CHOICES = {"appearance": ("system", "light", "dark"), "shake_animation": ("standard", "cloud-dust", "firefly-flick"),
            "position": phone_zone.POSITIONS, "size": phone_zone.SIZES, "notch_style": ("beam", "island"),
            "haptic_feel": ("light", "medium", "firm"), "haptic_steps": ("quarters", "halves", "breakthrough"),
            "crossing_modifier": ("", "shift", "ctrl", "alt", "cmd")}
_BOUNDS = {"notch_after_ms": (300, 3000), "own_screens_resistance_px": (0, protocol.MAX_RESISTANCE_PX),
           "files_max_mib": (1, 65536), "shake_sensitivity": (50, 200)}
_TRIGGER_KEYS = keytable.SPEC_NAMES


def _record(value):
    return value if isinstance(value, dict) else {}


def _valid(key, value):
    if key in _BOOL_FIELDS:
        return type(value) is bool
    if key in _CHOICES:
        return isinstance(value, str) and value in _CHOICES[key]
    if key in _BOUNDS:
        low, high = _BOUNDS[key]
        return type(value) is int and low <= value <= high
    if key == "files_destination":
        return isinstance(value, str) and "\x00" not in value and (not value or os.path.isabs(value))
    if key == "trigger_key":
        return isinstance(value, str) and value in _TRIGGER_KEYS
    return settings_sync._valid(key, value, _TRIGGER_KEYS)


def _field(result, source, field, key):
    if field not in source:
        return
    value = source[field]
    if key == "style_favourites":
        fav = effect_gallery.clean_favourites(value)
        allowed_styles = settings_sync.GLOW_STYLES + effects.SWITCH_STYLES
        result[field] = {scope: [item for item in items if item in allowed_styles] for scope, items in fav.items()}
    elif key == "clipboard_excluded_apps":
        try:
            result[field] = clipboard.validate_exclusions(value)
        except ValueError:
            pass
    elif key == "crossing_excluded_apps":
        try:
            result[field] = crossing_gate.validate_exclusions(value)
        except ValueError:
            pass
    elif _valid(key, value):
        result[field] = list(value) if key == "surprise_styles" else value


def _select(source, fields):
    source = _record(source)
    result = {}
    pairs = fields.items() if isinstance(fields, dict) else ((key, key) for key in fields)
    for field, key in pairs:
        _field(result, source, field, key)
    return result


def _clean(value):
    value = _record(value)
    result = _select(value, (*_TOP_FIELDS, "same_names"))
    result.update(_select(value, _QT_FIELDS))
    for key, fields in (("crossing", _MAC_FIELDS), ("phone_zone", _PHONE_FIELDS), ("audio_follow", _AUDIO_FIELDS),
                        ("crossing_own", _LOCAL_SHAKE_FIELDS)):
        section = _select(value.get(key), fields)
        if section:
            result[key] = section
    return result


def snapshot(settings):
    result = _clean(settings)
    if "audio_follow" in settings:
        result["audio_follow"] = _select(audio_product.normalise(settings["audio_follow"]), _AUDIO_FIELDS)
    if "phone_zone" in settings:
        result["phone_zone"] = _select(phone_zone.normalise(settings["phone_zone"]), _PHONE_FIELDS)
    mac = isinstance(settings.get("crossing"), dict)
    selected = result.setdefault("crossing", {}) if mac else result
    _field(selected, {"style_favourites": effect_gallery.migrated_favourites(settings)},
           "style_favourites", "style_favourites")
    result["same_names"] = "names" in _groups(settings)
    return result


def _groups(settings):
    defaults = settings_sync.ALL_GROUPS if settings.get("same_on_both") is True else ()
    return set(settings_sync.normalise_groups(settings.get("same_groups", defaults)))


def project(settings, value):
    """Restore the preference fields, merging back anything outside this profile's scope."""
    for field in (*_TOP_FIELDS, *_QT_FIELDS):
        if field in value:
            settings[field] = copy.deepcopy(value[field])
        else:
            settings.pop(field, None)
    for key, fields, defaults in (("crossing", _MAC_FIELDS, {}),
                                  ("phone_zone", _PHONE_FIELDS, _select(phone_zone.DEFAULT_CONFIG, _PHONE_FIELDS)),
                                  ("audio_follow", (*_AUDIO_FIELDS, "muted"), _select(audio_product.normalise(None), _AUDIO_FIELDS)),
                                  ("crossing_own", _LOCAL_SHAKE_FIELDS, {"shake": True, "shake_sensitivity": 100})):
        if key in settings or key in value:
            section = {field: item for field, item in _record(settings.get(key)).items() if field not in fields}
            section.update(defaults)
            section.update(copy.deepcopy(value.get(key, {})))
            settings[key] = section
    if "audio_follow" in settings:
        audio = settings["audio_follow"]
        audio["muted"] = audio["send_muted"] or audio["playback_muted"]
    crossing = settings.get("crossing")
    if (isinstance(crossing, dict) and isinstance(crossing.get("methods"), list)
            and ("shortcut" in crossing["methods"]) != settings.get("shortcut", True)):
        crossing["methods"] = settings_sync._with_shortcut(crossing["methods"], settings.get("shortcut", True))
    groups = _groups(settings)
    if value.get("same_names") != ("names" in groups):
        had_groups = bool(groups)
        groups.discard("names")
        if value.get("same_names") is True:
            groups.add("names")
        settings["same_groups"] = list(settings_sync.normalise_groups(groups))
        if settings.get("same_on_both") is True or not had_groups:
            settings["same_on_both"] = bool(settings["same_groups"])


def refresh(settings, profile_ids, active, *, previous=None):
    """Capture the live active values and seed newly seen profiles before projecting a switch."""
    source = settings if previous is None else previous
    current = snapshot(source)
    held = _record(source.get(KEY))
    values = {pid: _clean(held[pid]) if isinstance(held.get(pid), dict) else copy.deepcopy(current)
              for pid in profile_ids}
    if previous is not None:
        old_active = previous["crossing_desk"]["active"]["value"]
        if old_active != active:
            if old_active in values:
                values[old_active] = current
            project(settings, values[active])
    values[active] = snapshot(settings)
    settings[KEY] = values


def stamp_switch(before, after, *, platform, now=None):
    """Treat a local switch as an edit to the active values in the existing sharing protocol."""
    now = time.time() if now is None else now
    keys = [key for key in settings_sync.STAMPED_KEYS if key not in ("crossing_designs", "media_policy")]
    machine = after.get("machine_id", "")
    def shared_values(settings):
        if platform == "mac":
            top = (*settings_sync.MAC_TOP_LEVEL, "shortcut")
            crossing = settings.get("crossing", {})
            return {key: (settings if key in top else crossing).get(key) for key in keys}
        return {key: settings.get(settings_sync.PC_FIELDS.get(key, key)) for key in keys}

    old, new = shared_values(before), shared_values(after)
    held = settings_sync.held_stamps(after.get("same_stamps"), after.get("same_set_at"), after.get("same_by"))
    stamps, stamp = settings_sync.stamp_changes(held, old, new, machine, after.get("same_set_at", 0), now)
    groups_changed = _groups(before) != _groups(after)
    if stamp is not None or groups_changed:
        after["same_stamps"] = settings_sync.stored_stamps(stamps)
    if groups_changed:
        after["same_set_at"] = settings_sync.policy_stamp(
            after.get("same_set_at", 0), now,
            stamps=after.get("same_stamps"), design_set_at=after.get("design_set_at", 0))
        after["same_by"] = machine
    design_changed = any(old.get(key) != new.get(key) for key in _DESIGN_KEYS)
    if design_changed:
        after["design_set_at"] = settings_sync.next_stamp(after.get("design_set_at", 0), now)
        after["design_by"] = machine
    return stamp is not None or groups_changed or design_changed


def backup(path):
    """Save the original bytes exclusively, including ciphertext in a portable installation."""
    target = path.with_name(path.name + BACKUP_SUFFIX)
    if target.is_symlink() or target.exists() and not target.is_file():
        raise OSError(f"{target.name} is not a regular settings backup")
    if target.is_file():
        return
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{target.name}.", delete=False) as handle:
            temporary_path = Path(handle.name)
            handle.write(path.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        try:
            # Windows rename is exclusive and also works on FAT32 and exFAT.
            if os.name == "nt":
                os.rename(temporary_path, target)
            else:
                os.link(temporary_path, target)
        except FileExistsError:
            if target.is_symlink() or not target.is_file():
                raise
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
