"""Local VM-viewer assignments; route geometry only, never automatic capture or wire state."""

import copy

from core import protocol, return_edge, ways


def _key(value):
    return isinstance(value, str) and value.isascii() and 1 <= len(value) <= 64


def host_contacts(screens):
    """Directed physical seams as (source, target, side, start, end), end exclusive.

    Local resistance and VM ownership must agree about actual host contacts, including
    mirrored layouts that cannot identify a unique source display. Canvas offsets do not apply.
    """
    if not isinstance(screens, dict) or not ways._valid_tile_displays({"displays": screens}):
        return []
    frames = list(screens.values())
    if any(ways._overlaps(a, b) for i, a in enumerate(frames) for b in frames[i + 1:]):
        return []
    contacts = []
    for source_id, source in screens.items():
        for target_id, target in screens.items():
            if source_id == target_id:
                continue
            contact = ways._rect_contact(source, target)
            if contact is not None and contact[0] in return_edge.OPPOSITE:
                contacts.append((source_id, target_id, *contact))
    return contacts


def _screens(settings, peer):
    layout = settings.get("layout", {})
    tile = layout.get(peer, {}) if isinstance(layout, dict) else {}
    screens = tile.get("displays") if isinstance(tile, dict) else None
    if not isinstance(screens, dict) or not ways._valid_tile_displays({"displays": screens}):
        return None
    frames = list(screens.values())
    if any(ways._overlaps(a, b) for i, a in enumerate(frames) for b in frames[i + 1:]):
        return None
    return screens


def _peer_reason(settings, peer):
    if not isinstance(peer, str) or protocol.read_id(peer) is None or peer == settings.get("machine_id"):
        return "invalid_peer"
    peers = settings.get("peers", [])
    if not isinstance(peers, list):
        return "invalid_peers"
    entry = next((entry for entry in peers
                  if isinstance(entry, dict) and entry.get("id") == peer), None)
    if entry is None:
        return "peer_missing"
    if not ways._zoned(entry):
        return "not_desktop"
    if entry.get("left_out") is True or entry.get("in_use", True) is False or entry.get("dormant") is True:
        return "peer_inactive"
    if entry.get("send") is not True:
        return "send_disabled"
    caps = entry.get("caps", [])
    if not isinstance(caps, (list, tuple, set)) or "displays" not in caps:
        return "displays_unsupported"
    return ""


def assign(settings, display, peer, target_display):
    """Return (new settings, refusal reason); clearing is allowed even after unplugging."""
    if not _key(display):
        return settings, "invalid_display"
    stored = settings.get("display_peers", {})
    assignments = stored.get("assignments", {}) if isinstance(stored, dict) else {}
    if not isinstance(assignments, dict):
        assignments = {}
    saved = copy.deepcopy(settings)
    if peer is None:
        remaining = {key: value for key, value in assignments.items() if key != display}
        if remaining:
            saved["display_peers"]["assignments"] = copy.deepcopy(remaining)
        else:
            saved.pop("display_peers", None)
        return saved, ""
    reason = _peer_reason(settings, peer)
    if reason:
        return settings, reason
    host = _screens(settings, settings.get("machine_id"))
    guest = _screens(settings, peer)
    if host is None or display not in host or len(host) < 2:
        return settings, "invalid_host_displays"
    if guest is None or not _key(target_display) or target_display not in guest:
        return settings, "invalid_guest_display"
    # An explicit reassignment after a topology change confirms only this display, not stale siblings.
    if not isinstance(stored, dict) or stored.get("host_displays") != host:
        assignments = {}
    remaining = {key: value for key, value in assignments.items() if key != display}
    if len(set(remaining) | {display}) >= len(host):
        return settings, "host_display_required"
    if any(isinstance(value, dict) and (value.get("peer"), value.get("target_display")) == (peer, target_display)
           for value in remaining.values()):
        return settings, "target_already_assigned"
    remaining[display] = dict(peer=peer, target_display=target_display, peer_displays=guest)
    saved["display_peers"] = copy.deepcopy(dict(host_displays=host, assignments=remaining))
    return saved, ""


def compile_routes(settings, *, platform, live, paused=False):
    """Return paired forward/return zones and inactive reasons, without arming ordinary zones.

    `live(peer)` must report current readiness, including the guest's input permission. A native
    caller must reserve these seams ahead of LocalScreens and install return geometry per visit.
    """
    result = {"routes": [], "inactive": {}}
    stored = settings.get("display_peers")
    if stored is None:
        return result
    assignments = stored.get("assignments") if isinstance(stored, dict) else None
    if not isinstance(assignments, dict) or not assignments or len(assignments) > 16:
        result["inactive"][""] = "invalid_assignments"
        return result
    if any(not _key(key) for key in assignments):
        result["inactive"][""] = "invalid_assignments"
        return result
    host = _screens(settings, settings.get("machine_id"))
    common_reason = ""
    if paused:
        common_reason = "paused"
    elif platform not in ("mac", "windows", "x11"):
        common_reason = "platform_unsupported"
    elif host is None or host != stored.get("host_displays") or not set(assignments) < set(host):
        common_reason = "host_topology_changed"
    targets = [(value.get("peer"), value.get("target_display"))
               for value in assignments.values() if isinstance(value, dict)]
    ready = {}
    for display, binding in sorted(assignments.items()):
        reason = common_reason
        if not reason and not isinstance(binding, dict):
            reason = "invalid_assignment"
        if not reason:
            peer, target_display = binding.get("peer"), binding.get("target_display")
            reason = _peer_reason(settings, peer)
            guest = _screens(settings, peer) if not reason else None
            if not reason and (guest is None or not _key(target_display) or target_display not in guest
                               or guest != binding.get("peer_displays")):
                reason = "guest_topology_changed"
            if not reason and targets.count((peer, target_display)) != 1:
                reason = "target_already_assigned"
            if not reason and not live(peer):
                reason = "peer_offline"
        if reason:
            result["inactive"][display] = reason
            continue
        ready[display] = binding
    contacts = host_contacts(host) if ready else []
    for display, binding in ready.items():
        peer, target_display = binding["peer"], binding["target_display"]
        represented = host[display]
        routes = []
        for source_display, target, side, low, high in sorted(contacts):
            if target != display or source_display in ready:
                continue
            source = host[source_display]
            axis, size = ("y", "h") if side in ("left", "right") else ("x", "w")
            source_span = [(low - source[axis]) / source[size], (high - source[axis]) / source[size]]
            guest_span = [(low - represented[axis]) / represented[size],
                          (high - represented[axis]) / represented[size]]
            opposite = return_edge.OPPOSITE[side]
            routes.append({
                "host_display": display,
                "zone": dict(peer=peer, kind="edge", display=source_display, side=side,
                             target_display=target_display, target_side=opposite,
                             contact_span=source_span, target_span=guest_span),
                "return_zone": dict(peer=settings["machine_id"], kind="edge", display=target_display,
                                    side=opposite, target_display=source_display, target_side=side,
                                    contact_span=list(guest_span), target_span=list(source_span)),
            })
        if not routes:
            result["inactive"][display] = "no_host_contact"
        result["routes"].extend(routes)
    return result
