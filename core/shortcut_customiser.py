"""Shortcut inventory and edits, independent of native widgets and settings files.

Values exposed here describe physical keys. Windows activation hooks retain their existing
semantic spelling, where ``cmd`` denotes the physical Control key; OS output chords do not.
"""

import copy
from dataclasses import dataclass

from core import settings_sync, virtual_desktops, ways
from core import key_names
from core.i18n import N_, tr


@dataclass(frozen=True)
class Shortcut:
    key: str
    title: str
    group: str
    value: str
    default: str
    kind: str
    enabled: bool


_COMMON_APPLICATION_TITLES = {
    "quit": N_("Quit Beamer"), "close": N_("Close window"),
    "zoom_in": N_("Zoom in"), "zoom_out": N_("Zoom out"), "zoom_reset": N_("Reset Settings window zoom"),
    "page:crossing": N_("Show Crossing"), "page:features": N_("Show Keys & mouse"), "page:design": N_("Show Design"),
    "page:transfers": N_("Show Transfers"), "page:audio": N_("Show Audio"), "page:readiness": N_("Show Readiness"),
    "page:app": N_("Show App settings"),
}
_MAC_APPLICATION_TITLES = {
    "hide": N_("Hide Beamer"), "hide_others": N_("Hide other apps"), "minimise": N_("Minimise window"),
    "undo": N_("Undo"), "redo": N_("Redo"), "cut": N_("Cut"), "copy": N_("Copy"),
    "paste": N_("Paste"), "select_all": N_("Select all"),
}
_EDIT_COMMANDS = {"undo", "redo", "cut", "copy", "paste", "select_all"}
_UNSUPPORTED_APPLICATION_KEYS = {
    "caps_lock", "num_lock", "scroll_lock", "menu", "pause", "print_screen",
    "browser_back", "browser_forward", "volume_mute", "volume_down", "volume_up",
    "media_next", "media_prev", "media_stop", "media_play_pause",
}
_DESKTOP_TITLES = {"previous": N_("Previous desktop"), "next": N_("Next desktop"),
                   "normal": N_("Normal desktop")}
_TRIGGERS = (ways._JUMP_KEYS - {"enter", "tab", "space", "backspace", "esc", "print_screen"}
             - {key for key in ways._JUMP_KEYS if key.startswith(("volume_", "media_", "browser_"))}
             | {"ctrl", "ctrl_r", "alt", "alt_r", "shift", "shift_r", "cmd", "cmd_r"}
             | {f"f{index}" for index in range(1, 25)})


def _windows(platform):
    return platform in ("windows", "win", "win32")


def snapshot(settings, platform="mac"):
    """Extract only editable shortcut state; peer credentials never enter the UI model."""
    home = settings if _windows(platform) else settings.get("crossing", {})
    return copy.deepcopy({
        "trigger_key": settings.get("trigger_key", "cmd_r" if _windows(platform) else "alt_r"),
        "trigger_style": settings.get("trigger_style", "double_tap"),
        "switch_enabled": settings.get("shortcut", True),
        "home_chord": home.get("home_chord", "ctrl+alt+shift+h"),
        "pause_chord": home.get("pause_chord", ""),
        "peers": [{key: peer[key] for key in ("id", "name", "port", "jump_key") if key in peer}
                  for peer in settings.get("peers", [])],
        "virtual_desktops": settings.get("virtual_desktops", {}),
        "application_shortcuts": settings.get("application_shortcuts", {}),
    })


def apply_document(settings, state, platform="mac", now=None):
    """Apply shortcut fields to a fresh native document without replacing peer records."""
    before = snapshot(settings, platform)
    updated = copy.deepcopy(settings)
    for key in ("trigger_key", "trigger_style", "virtual_desktops", "application_shortcuts"):
        if key in state:
            updated[key] = copy.deepcopy(state[key])
    if "switch_enabled" in state:
        updated["shortcut"] = state["switch_enabled"]
    for key in ("home_chord", "pause_chord"):
        if key in state:
            home = updated if _windows(platform) else updated.setdefault("crossing", {})
            home[key] = state[key]
    jumps = {peer["id"]: peer["jump_key"] for peer in state.get("peers", [])
             if "id" in peer and "jump_key" in peer}
    for peer in updated.get("peers", []):
        if peer.get("id") in jumps:
            peer["jump_key"] = jumps[peer["id"]]
    after = snapshot(updated, platform)
    before_values = {key: before[key] for key in ("trigger_key", "trigger_style", "home_chord", "pause_chord")}
    after_values = {key: after[key] for key in before_values}
    before_values["shortcut"], after_values["shortcut"] = before["switch_enabled"], after["switch_enabled"]
    held = settings_sync.held_stamps(settings.get("same_stamps"), settings.get("same_set_at", 0),
                                     settings.get("same_by", ""))
    stamps, stamp = settings_sync.stamp_changes(
        held, before_values, after_values, settings.get("machine_id", ""),
        floor=max(settings.get("same_set_at", 0), settings.get("design_set_at", 0)), now=now)
    if stamp is not None:
        updated["same_stamps"] = settings_sync.stored_stamps(stamps)
        if updated.get("same_on_both") and settings_sync.changed(
                before_values, after_values, updated.get("same_groups", settings_sync.ALL_GROUPS)):
            updated["same_set_at"] = stamp
            updated["same_by"] = settings.get("machine_id", "")
    return updated


def application_defaults(platform="mac"):
    modifier = "ctrl" if _windows(platform) else "cmd"
    result = {"quit": f"{modifier}+q", "close": f"{modifier}+w",
              "zoom_in": f"{modifier}+plus", "zoom_out": f"{modifier}+-",
              "zoom_reset": f"{modifier}+0"}
    for key, index in (("crossing", 1), ("features", 2), ("design", 3),
                       ("transfers", 4), ("audio", 5), ("readiness", 6), ("app", 7)):
        result[f"page:{key}"] = f"{modifier}+{index}"
    if _windows(platform):
        result["back"] = "alt+left"
    else:
        result.update(hide="cmd+h", hide_others="alt+cmd+h", minimise="cmd+m",
                      undo="cmd+z", redo="shift+cmd+z", cut="cmd+x", copy="cmd+c",
                      paste="cmd+v", select_all="cmd+a")
    return result


def application_titles(platform="mac"):
    result = dict(_COMMON_APPLICATION_TITLES)
    if _windows(platform):
        result["back"] = N_("Back to previous setting")
    else:
        result.update(_MAC_APPLICATION_TITLES)
    return {key: tr(title) for key, title in result.items()}


def normalise_chord(value):
    """Accept a recorded chord and return its stable modifier order."""
    if not isinstance(value, str):
        raise ValueError(tr("Choose a modifier and one non-modifier key."))
    parts = value.lower().split("+")
    if len(parts) != len(set(parts)):
        raise ValueError(tr("Each key can appear only once."))
    chord = ways.jump_chord(parts[:-1], parts[-1])
    if chord is None or any(part not in ways._JUMP_MODIFIERS for part in parts[:-1]):
        raise ValueError(tr("Choose a modifier and one non-modifier key."))
    return chord


def valid_application_shortcuts(value, platform="mac"):
    if not isinstance(value, dict):
        return False
    defaults = application_defaults(platform)
    for key, chord in value.items():
        if key not in defaults or not isinstance(chord, str):
            return False
        if chord:
            try:
                if normalise_chord(chord) != chord or chord.split("+")[-1] in _UNSUPPORTED_APPLICATION_KEYS:
                    return False
            except ValueError:
                return False
    return True


def _activation(value, platform):
    if not value or not _windows(platform):
        return value or ""
    parts = value.split("+")
    swapped = [{"ctrl": "cmd", "cmd": "ctrl", "ctrl_r": "cmd_r", "cmd_r": "ctrl_r"}.get(part, part)
               for part in parts]
    return normalise_chord("+".join(swapped)) if len(swapped) > 1 else swapped[0]


def entries(state, platform="mac"):
    result = []
    def add(key, title, group, value, default="", kind="chord", enabled=None):
        value = value or ""
        result.append(Shortcut(key, title, tr(group), value, default, kind,
                               bool(value) if enabled is None else enabled))

    switch_on = state.get("switch_enabled", True)
    switch_default = "ctrl_r" if _windows(platform) else "alt_r"
    add("switch", tr("Switch between computers"), N_("Move between computers"),
        _activation(state.get("trigger_key", "cmd_r" if _windows(platform) else "alt_r"), platform)
        if switch_on else "", switch_default, "trigger", bool(switch_on))
    add("home", tr("Always return home"), N_("Move between computers"),
        _activation(state.get("home_chord", "ctrl+alt+shift+h"), platform),
        _activation("ctrl+alt+shift+h", platform))
    add("pause", tr("Pause crossing"), N_("Move between computers"),
        _activation(state.get("pause_chord", ""), platform))
    for peer in state.get("peers", []):
        if peer.get("port") == 0 or not peer.get("id"):
            continue
        add(f"peer:{peer['id']}", tr("Jump to {name}").format(name=peer.get("name") or tr("Unnamed computer")),
            N_("Move between computers"), _activation(peer.get("jump_key", ""), platform))
    desktops = state.get("virtual_desktops") or {}
    for action in desktops.get("actions", []):
        if action.get("shape") != "hotkey" or not action.get("id"):
            continue
        title = tr(_DESKTOP_TITLES[action["action"]]) if action.get("action") in _DESKTOP_TITLES else None
        if action.get("action") == "desktop":
            title = tr("Go to desktop {number}").format(number=action.get("desktop", ""))
        title = action.get("name") or title or tr("Desktop action")
        enabled = bool(action.get("enabled"))
        add(f"action:{action['id']}", title, N_("Desktop actions"),
            _activation(action.get("hotkey", ""), platform) if enabled else "", enabled=enabled)
    overrides = state.get("application_shortcuts") or {}
    titles = application_titles(platform)
    for key, default in application_defaults(platform).items():
        add(f"application:{key}", titles[key], N_("Text editing") if key in _EDIT_COMMANDS else N_("Beamer window"),
            overrides.get(key, default), default)
    desktop_platform = state.get("desktop_platform", "windows" if _windows(platform) else platform)
    defaults = virtual_desktops.normalise(None, platform=desktop_platform)["shortcuts"]
    configured = desktops.get("shortcuts", {})
    for key, title in _DESKTOP_TITLES.items():
        add(f"desktop:{key}", tr(title), N_("Desktop system shortcuts"), configured.get(key, defaults[key]), defaults[key])
    for number in range(1, 17):
        add(f"numbered:{number}", tr("Go to desktop {number}").format(number=number),
            N_("Desktop system shortcuts"), desktops.get("numbered_shortcuts", {}).get(str(number), ""))
    return result


def change(state, key, value, platform="mac"):
    row = next((row for row in entries(state, platform) if row.key == key), None)
    if row is None:
        raise ValueError(tr("That shortcut is no longer available."))
    if value:
        if row.kind == "trigger":
            if value not in _TRIGGERS:
                raise ValueError(tr("Choose a modifier, function key or navigation key."))
        else:
            value = normalise_chord(value)
            if key.startswith("application:") and value.split("+")[-1] in _UNSUPPORTED_APPLICATION_KEYS:
                raise ValueError(tr("Choose a typing, function or navigation key for this command."))
    elif value != "":
        raise ValueError(tr("Choose a key combination, or disable this shortcut."))
    updated = copy.deepcopy(state)
    if key == "switch":
        updated["switch_enabled"] = bool(value)
        if value:
            updated["trigger_key"] = _activation(value, platform)
    elif key == "home":
        updated["home_chord"] = _activation(value, platform)
    elif key == "pause":
        updated["pause_chord"] = _activation(value, platform)
    elif key.startswith("peer:"):
        for peer in updated["peers"]:
            if peer.get("id") == key[5:]:
                peer["jump_key"] = _activation(value, platform)
    elif key.startswith("application:"):
        updated.setdefault("application_shortcuts", {})[key[12:]] = value
    else:
        desktops = updated.setdefault("virtual_desktops", {})
        if key.startswith("action:"):
            for action in desktops.get("actions", []):
                if action.get("id") == key[7:]:
                    action["enabled"] = bool(value)
                    if value:
                        action["hotkey"] = _activation(value, platform)
        elif key.startswith("desktop:"):
            name = key[8:]
            desktops.setdefault("shortcuts", {})[name] = value
            desktops.setdefault("setup_checked", {})[name] = False
        elif key.startswith("numbered:"):
            number = key[9:]
            desktops.setdefault("numbered_shortcuts", {})[number] = value
            desktops.setdefault("numbered_checked", {})[number] = False
    return updated


def reset(state, key=None, platform="mac"):
    rows = entries(state, platform)
    if key is not None and key not in {row.key for row in rows}:
        raise ValueError(tr("That shortcut is no longer available."))
    updated = copy.deepcopy(state)
    for row in rows:
        if key is not None and row.key != key:
            continue
        updated = change(updated, row.key, row.default, platform)
        if row.key == "switch":
            updated["trigger_style"] = "double_tap"
        if row.key.startswith("application:"):
            updated.setdefault("application_shortcuts", {}).pop(row.key[12:], None)
    if key is None:
        updated["application_shortcuts"] = {}
    return updated


def _system_shortcuts(platform):
    if _windows(platform):
        return {"alt+tab": N_("switch apps"), "alt+f4": N_("close the active window"),
                "ctrl+alt+delete": N_("Windows security"), "cmd+l": N_("lock the computer"),
                "cmd+d": N_("show the desktop"), "cmd+tab": N_("Task View"),
                "cmd+space": N_("change input language"), "cmd+r": N_("Run"),
                "shift+cmd+s": N_("screen capture"), "ctrl+esc": N_("Start menu")}
    return {"cmd+space": N_("Spotlight"), "cmd+tab": N_("switch apps"),
            "alt+cmd+esc": N_("Force Quit"), "ctrl+cmd+q": N_("lock the computer"),
            "cmd+q": N_("quit the active app"), "cmd+w": N_("close the active window"),
            "cmd+h": N_("hide the active app"), "alt+cmd+h": N_("hide other apps"),
            "cmd+m": N_("minimise the active window"), "shift+cmd+3": N_("screen capture"),
            "shift+cmd+4": N_("screen capture")}


def conflict(state, key, value, platform="mac"):
    if value == "":
        return ""
    try:
        candidate_state = change(state, key, value, platform)
    except ValueError as exc:
        return str(exc)
    candidate = next(row for row in entries(candidate_state, platform) if row.key == key)
    current = entries(state, platform)
    for row in current:
        if row.key != key and row.enabled and row.value == candidate.value:
            return tr("Already used by {name}. Choose another combination.").format(name=row.title)
        if (_windows(platform) and row.key == "application:zoom_in" and row.key != key
                and row.value == row.default and candidate.value in ("ctrl+=", "ctrl+shift+=", "ctrl+shift+plus")):
            return tr("Already used by {name}. Choose another combination.").format(name=row.title)
    trigger = candidate if key == "switch" else next(row for row in current if row.key == "switch")
    if trigger.enabled:
        for row in current if key == "switch" else (candidate,):
            # Standard window commands still work with the other modifier key. In particular,
            # holding Right Ctrl must not invalidate Windows' established Left Ctrl commands.
            standard_other_side = trigger.value.endswith("_r") and row.value == row.default
            owns_input = (row.key.startswith(("peer:", "action:")) or
                          row.key.startswith("application:") and state.get("trigger_style") == "hold"
                          and not standard_other_side)
            if row.enabled and owns_input and ways._trigger_in_chord(trigger.value, row.value):
                if key == "switch":
                    return tr("That switching key is used by {name}. Choose another key.").format(name=row.title)
                return tr("Includes switching key {key}. Choose a combination without it.").format(
                    key=" + ".join(keycaps(trigger.value, platform)))
    # Emergency return is handled before trigger dispatch on both capture paths, so its
    # established chord remains available even when it shares the switching modifier.
    # OS fields describe keys sent to the system; matching a system binding is their purpose.
    if key.startswith(("desktop:", "numbered:")) or candidate.kind == "trigger":
        return ""
    if key.startswith("application:") and candidate.value == candidate.default:
        return ""
    system_action = _system_shortcuts(platform).get(candidate.value)
    return (tr("Used by the system to {action}. Choose another combination.").format(action=tr(system_action))
            if system_action else "")


def keycaps(value, platform="mac"):
    if not value:
        return ()
    names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win"} if _windows(platform) else {
        "ctrl": "⌃", "alt": "⌥", "shift": "⇧", "cmd": "⌘"}
    names.update(plus="+", left="←", right="→", up="↑", down="↓", enter="Enter", esc="Esc",
                 space="Space", tab="Tab", page_up="Page Up", page_down="Page Down",
                 caps_lock="Caps Lock", backspace="Backspace", delete="Delete")
    return tuple(tr("Right {key}").format(key=names.get(part[:-2], part[:-2])) if part.endswith("_r")
                 else key_names.shown(names.get(part, part.upper() if len(part) == 1 or part.startswith("f")
                                                else part.replace("_", " ").title())) for part in value.split("+"))
