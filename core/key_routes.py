"""Bounded, local selected-key policies and their consent-bound wire messages."""

from . import media_key_policy, protocol
from .i18n import N_, tr

# Exact, authenticated grants negotiate this extension without spending another
# slot in the legacy handshake. A legacy media_keys peer never sends these grants.
CAPABILITY = "media_keys"
MESSAGE = "key_route"
GRANTS = "key_route_grants"
REFUSED = "key_refused"
MEDIA_RECEIVE = "media_receive_enabled"
REFUSALS = ("not_allowed", "restricted", "accessibility", "remote_desktop", "busy")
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


def validate_media_mode(value):
    if value not in ("", "off", "send", "receive", "both"):
        raise ValueError("invalid media route mode")
    return value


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


def read(message, *, paired_media=False):
    parsed = protocol.read_message(message)
    if parsed is None:
        return None
    kind, data = parsed
    if kind == MESSAGE and set(data) == {"key", "down"}:
        if isinstance(data["key"], str) and data["key"] in KEYS and type(data["down"]) is bool:
            return kind, dict(data)
    elif (kind == GRANTS and set(data) == {"keys"}
          and type(message.get("keyboard_media", True)) is bool):
        keys = data["keys"]
        # The separate pairing grant can add the full media preset to 32 local overrides.
        if (isinstance(keys, list) and len(keys) <= MAX_KEYS + len(MEDIA_KEYS)
                and all(isinstance(key, str) and key in KEYS for key in keys)
                and (len(keys) <= MAX_KEYS or paired_media and set(MEDIA_KEYS).issubset(keys))
                and len(set(keys)) == len(keys)):
            return kind, {"keys": list(keys)}
    return None


def key_message(name, down):
    return {"type": MESSAGE, "data": {"key": name, "down": down}}


def grants_message(keys, *, keyboard_media):
    # Older peers require exactly {"keys"} inside data, including on revocation.
    return {"type": GRANTS, "data": {"keys": sorted(keys)}, "keyboard_media": keyboard_media}


SEND_DISABLED = N_("Media keys are set to stay here. Choose {name} under Media keys go to.")


def refusal_text(key, reason, name):
    if reason == "direction":
        from . import crossing_gate
        return crossing_gate.explanation("receive", name)
    if reason in ("accessibility", "remote_desktop"):
        from . import peerlist
        return peerlist.refusal_text(reason, name, None)
    if reason == "send_disabled":
        return tr(SEND_DISABLED).format(name=name)
    if reason == "unlinked":
        return tr("Keys stayed here because {name} is disconnected. Open Beamer on {name}.").format(name=name)
    if reason == "unavailable":
        return tr("This connection to {name} cannot send selected keys. Connect directly using the latest Beamer on both computers.").format(name=name)
    if reason == "unsupported":
        return tr("{name} cannot receive media keys. Update Beamer on {name}.").format(name=name)
    if reason == "ready":
        return tr("Beamer could not send the key to {name}. Reconnect to {name} in Computers.").format(name=name)
    if reason == "busy":
        return tr("{name} is busy switching control. Try the key again in a moment.").format(name=name)
    if key in media_key_policy.MEDIA_KEYS:
        if reason == "restricted":
            return tr("{name} hasn't allowed media keys from this computer. On {name}, select this computer in More under Media keys and turn on Allow media keys.").format(name=name)
        return tr("{name} hasn't allowed media keys from this computer. On {name}, turn on Let other computers send media keys here.").format(name=name)
    return tr("{name} hasn't allowed {key} from this computer. On {name}, select {key} in More under Media keys and turn on Allow this key.").format(
        name=name, key=tr(dict(KEY_CHOICES)[key]))


def media_choices(policy, mode, routes, peers):
    choices = [("local", tr("This computer")), ("follow", tr("Follow the pointer")), *peers.items()]
    if not media_key_policy.permits_send(policy):
        return choices, "local"
    if media_key_policy.follows_pointer(policy, mode):
        return choices, "follow"
    targets = {routes.get(key, "follow") for key in MEDIA_KEYS}
    if len(targets) == 1:
        return choices, targets.pop()
    return [*choices, ("mixed", tr("Custom media destinations"))], "mixed"


def media_targets(policy, mode, routes, peers):
    if not media_key_policy.permits_send(policy):
        return set()
    if media_key_policy.follows_pointer(policy, mode):
        return set(peers)
    return set(peers).intersection(routes.get(key) for key in MEDIA_KEYS)


def receive_note(policy, mode, sources, granted=()):
    if granted and not media_key_policy.permits_receive(policy):
        return tr("Only computers you approved can send media keys. Turn this off to revoke access.")
    if media_key_policy.permits_receive(policy) and (
            not media_key_policy.grants_allowed(policy, mode) or not any(sources.get(key) for key in MEDIA_KEYS)):
        return tr("Only with the keyboard. To receive them separately, allow a computer in More.")
    return tr("Choose which paired computers and keys to allow in More.")


def edit_media(policy, mode, direction, choice, routes):
    updated = choice or media_key_policy.allowing(policy, direction)
    if direction:
        enabled = (media_key_policy.permits_receive(updated) if direction == "receive"
                   else any(key in routes for key in MEDIA_KEYS))
        mode = media_key_policy.changed_mode(policy, mode, direction, enabled)
    return updated, mode


def receive_settings(policy, sources, paired, enabled):
    if not enabled:
        return ("send" if media_key_policy.permits_send(policy) else "local"), sources
    # Snapshot paired desktops only on first consent. Never expand a saved subset.
    if paired and not any(sources.get(key) for key in MEDIA_KEYS):
        sources = {**sources, **{key: list(paired) for key in MEDIA_KEYS}}
    return media_key_policy.allowing(policy, "receive"), sources


def status_text(routes, statuses, peers, setup=None):
    groups = {}
    for key, target in routes.items():
        status = statuses.get(key, "unlinked")
        if (status == "not_allowed" and key in MEDIA_KEYS and setup is not None
                and setup.queue.requested(target, "media_receive")):
            status = ("media_control_off" if setup.queue.decision(target, "media_receive") == "allowed"
                      else "media_setup")
        groups.setdefault((target, status), []).append(key)
    labels = dict(KEY_CHOICES)
    lines = []
    for (target, status), keys in groups.items():
        machine = peers.get(target, tr("Unavailable computer"))
        names = ", ".join(tr(labels[key]) for key in keys)
        if status == "ready":
            line = tr("Ready: {keys} to {machine}.")
        elif status == "send_disabled":
            line = tr("Media keys stay on this computer. To send {keys} to {machine}, choose {machine} under Media keys go to.")
        elif status == "unlinked":
            line = tr("{machine} is not linked. Chosen keys work here until it reconnects.")
        elif status == "media_control_off":
            line = tr("{machine} approved media keys but is not accepting input. Check incoming control in Computers there.")
        elif status == "media_setup":
            line = tr("{machine} has not enabled {keys}. These keys work here until it allows them.")
        elif status == "not_allowed":
            line = tr("On {machine}, open More under Media keys, choose this computer and allow {keys}. Until then, these keys work here.")
        else:
            line = tr("Key routing to {machine} is unavailable on this connection. Chosen keys work here.")
        lines.append(line.format(machine=machine, keys=names))
    return "\n".join(lines)
