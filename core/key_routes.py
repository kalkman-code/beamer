"""Bounded, local selected-key policies and their consent-bound wire messages."""

from . import protocol
from .i18n import N_, tr

# Exact, authenticated grants negotiate this extension without spending another
# slot in the legacy handshake. A legacy media_keys peer never sends these grants.
CAPABILITY = "media_keys"
MESSAGE = "key_route"
GRANTS = "key_route_grants"
MAX_KEYS = 32
MAX_SOURCES = 32
MEDIA_KEYS = ("media_play_pause", "media_next", "media_prev",
              "volume_up", "volume_down", "volume_mute")
KEY_CHOICES = (
    ("media_play_pause", N_("Play / pause")), ("media_next", N_("Next track")),
    ("media_prev", N_("Previous track")),
    ("volume_up", N_("Volume up")), ("volume_down", N_("Volume down")), ("volume_mute", N_("Mute")),
    *((f"f{n}", f"F{n}") for n in range(1, 21)),
    ("esc", N_("Escape")), ("tab", N_("Tab")), ("space", N_("Space")), ("enter", N_("Enter")),
    ("backspace", N_("Backspace")), ("delete", N_("Delete")),
    ("left", N_("Left arrow")), ("right", N_("Right arrow")), ("up", N_("Up arrow")), ("down", N_("Down arrow")),
    ("home", N_("Home")), ("end", N_("End")), ("page_up", N_("Page up")), ("page_down", N_("Page down")),
)
KEYS = frozenset(key for key, _ in KEY_CHOICES)


def validate_routes(value):
    if (not isinstance(value, dict) or len(value) > MAX_KEYS
            or any(key not in KEYS or protocol.read_id(peer) is None for key, peer in value.items())):
        raise ValueError("invalid selected key routes")
    return dict(value)


def validate_sources(value):
    if not isinstance(value, dict) or len(value) > MAX_KEYS:
        raise ValueError("invalid selected key sources")
    for key, peers in value.items():
        if (key not in KEYS or not isinstance(peers, list) or len(peers) > MAX_SOURCES
                or any(protocol.read_id(peer) is None for peer in peers)):
            raise ValueError("invalid selected key sources")
    return {key: list(dict.fromkeys(peers)) for key, peers in value.items()}


def read(message):
    parsed = protocol.read_message(message)
    if parsed is None:
        return None
    kind, data = parsed
    if kind == MESSAGE and set(data) == {"key", "down"}:
        if isinstance(data["key"], str) and data["key"] in KEYS and type(data["down"]) is bool:
            return kind, dict(data)
    elif kind == GRANTS and set(data) == {"keys"}:
        keys = data["keys"]
        if (isinstance(keys, list) and len(keys) <= MAX_KEYS
                and all(isinstance(key, str) and key in KEYS for key in keys)
                and len(set(keys)) == len(keys)):
            return kind, {"keys": list(keys)}
    return None


def key_message(name, down):
    return {"type": MESSAGE, "data": {"key": name, "down": down}}


def grants_message(keys):
    return {"type": GRANTS, "data": {"keys": sorted(keys)}}


def status_text(routes, statuses, peers):
    groups = {}
    for key, target in routes.items():
        groups.setdefault((target, statuses.get(key, "unlinked")), []).append(key)
    labels = dict(KEY_CHOICES)
    lines = []
    for (target, status), keys in groups.items():
        machine = peers.get(target, tr("Unavailable computer"))
        names = ", ".join(tr(labels[key]) for key in keys)
        if status == "ready":
            line = tr("Ready: {keys} to {machine}.")
        elif status == "send_disabled":
            line = tr("Media keys stay on this computer. To send {keys} to {machine}, set Media keys to Send only or Follow the pointer.")
        elif status == "unlinked":
            line = tr("{machine} is not linked. Chosen keys work here until it reconnects.")
        elif status == "not_allowed":
            line = tr("On {machine}, open Allow routed keys here, choose this computer and allow {keys}. Until then, these keys work here.")
        else:
            line = tr("Key routing to {machine} is unavailable on this connection. Chosen keys work here.")
        lines.append(line.format(machine=machine, keys=names))
    return "\n".join(lines)
