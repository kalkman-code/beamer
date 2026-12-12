"""Local policy for media keys moving with Beamer input."""

POLICIES = ("local", "follow", "send", "receive")
DEFAULT = "local"
MEDIA_KEYS = frozenset({
    "volume_mute", "volume_down", "volume_up", "media_next", "media_prev", "media_stop",
    "media_play_pause", "brightness_up", "brightness_down",
})


def legacy_default(routes, sources):
    """Preserve older explicit media routes without granting the opposite direction."""
    from . import key_routes

    outgoing = bool(set(routes or ()).intersection(key_routes.MEDIA_KEYS))
    incoming = any((sources or {}).get(name) for name in key_routes.MEDIA_KEYS)
    if outgoing and incoming:
        return "follow"
    if outgoing:
        return "send"
    if incoming:
        return "receive"
    return DEFAULT


def permits_send(value):
    return value in ("follow", "send")


def permits_receive(value):
    return value in ("follow", "receive")


def allowing(value, direction):
    """An explicit routed-key choice enables that direction, retaining the other one."""
    if direction == "send":
        return "follow" if permits_receive(value) else "send"
    if direction == "receive":
        return "follow" if permits_send(value) else "receive"
    return value


def after_destination(policy, before, picked, routed):
    """One Media keys go to change: (the policy to restore or None, the policy to remember).

    Picking a computer enables send (`allowing`) and remembers the policy it replaced. Going back
    to Follow keyboard, with no media key still routed, restores that policy unless something else
    has changed it since; otherwise Send only would outlive the pick that turned it on."""
    if picked:
        return None, policy if before is None else before
    if routed:
        return None, before
    if before is not None and before != policy and policy == allowing(before, "send"):
        return before, None
    return None, None


def for_peer(value):
    return {"send": "receive", "receive": "send"}.get(value, value)
