"""The desktop's own shortcut list, sent one way to a paired phone as a full replacement."""

import json
import uuid

from . import phone_layout, protocol

CAPABILITY = "desktop_shortcuts_v1"
MESSAGE = "desktop_shortcuts_sync"
PHONES = frozenset(("ios", "android"))
MAX_SHORTCUTS = 32
MAX_NAME = 48
MAX_BYTES = 32768
MAX_REVISION = 9007199254740991
ICONS = phone_layout.DRAWER_ICONS
MODIFIERS = phone_layout.CHORD_MODIFIERS
NAMED_KEYS = (
    ("enter", "esc", "tab", "space", "backspace", "delete", "insert", "home", "end",
     "page_up", "page_down", "left", "right", "up", "down")
    + tuple(f"f{n}" for n in range(1, 25)))
_SHORTCUT_FIELDS = {"id", "name", "icon", "chord"}


def capability_offer(base, peer_caps, platform, *, enabled=True):
    """Offer the capability to a phone that asked for it, evicting only a slot phones never use."""
    result = [cap for cap in base if cap != CAPABILITY]
    if (not enabled or platform not in PHONES
            or peer_caps is not None and CAPABILITY not in peer_caps):
        return result
    if len(result) >= protocol.MAX_CAPS:
        victim = next((cap for cap in ("profiles", "design_sync", "settings", "node_mode_v1") if cap in result), None)
        if victim is None:
            return result
        result.remove(victim)
    if len(result) < protocol.MAX_CAPS:
        result.append(CAPABILITY)
    return result


def _name(value):
    if type(value) is not str:
        raise ValueError("Name must be text")
    value = value.strip()
    if not 1 <= len(value) <= MAX_NAME or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        raise ValueError(f"Name must be 1 to {MAX_NAME} characters")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("Name has invalid Unicode") from None
    return value


def _chord(value):
    try:
        chord = phone_layout.validate_chord(value)
    except phone_layout.LayoutValidationError as exc:
        raise ValueError(f"Shortcut key: {exc.reason}") from None
    key = chord["key"]
    if len(key) != 1 and key not in NAMED_KEYS:
        raise ValueError("Shortcut key is not one a desktop can press")
    if key.isupper():
        raise ValueError("Shortcut key must be lower case")
    return {"key": key, "modifiers": [m for m in MODIFIERS if m in chord["modifiers"]]}


def shortcut(value):
    """The canonical shortcut for `value`, or ValueError saying what is wrong."""
    if type(value) is not dict or set(value) != _SHORTCUT_FIELDS:
        raise ValueError("A shortcut is exactly id, name, icon and chord")
    try:
        ident = phone_layout.validate_uuid(value["id"], "id")
    except phone_layout.LayoutValidationError:
        raise ValueError("Shortcut id must be a lowercase UUID") from None
    if value["icon"] not in ICONS:
        raise ValueError("Unknown symbol")
    return {"id": ident, "name": _name(value["name"]), "icon": value["icon"], "chord": _chord(value["chord"])}


def new_shortcut(name, icon, chord):
    return shortcut({"id": str(uuid.uuid4()), "name": name, "icon": icon, "chord": chord})


def shortcuts(value):
    """A settings value repaired: invalid or repeated entries dropped, at most 32 kept."""
    result, seen = [], set()
    for item in value if isinstance(value, list) else []:
        try:
            item = shortcut(item)
        except ValueError:
            continue
        if item["id"] not in seen and len(result) < MAX_SHORTCUTS:
            seen.add(item["id"])
            result.append(item)
    return result


def document(value):
    """The settings value `{revision, shortcuts}`, repaired. Revision is 0 until first saved; a list never travels at 0."""
    value = value if isinstance(value, dict) else {}
    revision = value.get("revision")
    if type(revision) is not int or not 0 <= revision <= MAX_REVISION:
        revision = 0
    items = shortcuts(value.get("shortcuts"))
    return {"revision": revision or (1 if items else 0), "shortcuts": items}


def saved(previous, items):
    """The next settings value for a save: the revision rises only when the list changed."""
    previous = document(previous)
    items = [shortcut(item) for item in items]
    if len(items) > MAX_SHORTCUTS:
        raise ValueError(f"At most {MAX_SHORTCUTS} shortcuts")
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("Repeated shortcut id")
    if items == previous["shortcuts"]:
        return previous
    return {"revision": min(previous["revision"] + 1, MAX_REVISION), "shortcuts": items}


def message(peer_id, doc):
    doc = document(doc)
    return {"type": MESSAGE, "data": {"version": 1, "peer_id": peer_id,
                                      "revision": doc["revision"], "shortcuts": doc["shortcuts"]}}


def read(value):
    """The message when `value` is exactly what `message` writes, else None."""
    if not isinstance(value, dict) or set(value) != {"type", "data"} or value.get("type") != MESSAGE:
        return None
    data = value["data"]
    if (not isinstance(data, dict) or set(data) != {"version", "peer_id", "revision", "shortcuts"}
            or type(data["version"]) is not int or data["version"] != 1
            or type(data["revision"]) is not int or not 0 <= data["revision"] <= MAX_REVISION
            or not isinstance(data["shortcuts"], list) or len(data["shortcuts"]) > MAX_SHORTCUTS
            or data["revision"] == 0 and data["shortcuts"]
            or not phone_layout.valid_machine_id(data["peer_id"])):
        return None
    try:
        items = [shortcut(item) for item in data["shortcuts"]]
        if len({item["id"] for item in items}) != len(items):
            return None
        canonical = message(data["peer_id"], {"revision": data["revision"], "shortcuts": items})
        if canonical != value or len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_BYTES:
            return None
    except (ValueError, TypeError, UnicodeError, OverflowError):
        return None
    return canonical


_MODIFIER_WORDS = {
    "macos": {"primary": "Cmd", "cmd": "Cmd", "ctrl": "Ctrl", "alt": "Opt", "shift": "Shift"},
    "other": {"primary": "Ctrl", "cmd": "Win", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift"},
}
_KEY_WORDS = {"page_up": "Page up", "page_down": "Page down", "esc": "Esc"}


def chord_text(chord, platform="other"):
    """A chord as the editor lists it, for example `Cmd+Shift+B`, in this machine's words."""
    words = _MODIFIER_WORDS["macos" if platform == "macos" else "other"]
    key = chord["key"]
    key = _KEY_WORDS.get(key) or (key.upper() if len(key) <= 3 else key.capitalize())
    return "+".join([words[m] for m in chord["modifiers"]] + [key])
