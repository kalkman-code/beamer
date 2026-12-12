"""One-screen headless routes over a temporary viewer overlay lease."""

import math

from core import protocol, return_edge, ways


def _span(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    low, high = value
    if (isinstance(low, bool) or isinstance(high, bool)
            or not isinstance(low, (int, float)) or not isinstance(high, (int, float))
            or not math.isfinite(low) or not math.isfinite(high)
            or low < 0 or high > 1 or low >= high):
        return None
    return [low, high]


def _display_map(displays):
    if not isinstance(displays, dict) or not ways._valid_tile_displays({"displays": displays}):
        return False
    if any(any(abs(rect[axis]) > 1_000_000 for axis in ("x", "y"))
           or rect["w"] > 100_000 or rect["h"] > 100_000 for rect in displays.values()):
        return False
    frames = list(displays.values())
    return not any(ways._overlaps(a, b) for i, a in enumerate(frames) for b in frames[i + 1:])


def _machine_id(value):
    if isinstance(value, bytes):
        return value if len(value) == protocol.MACHINE_ID_SIZE and value != bytes(protocol.MACHINE_ID_SIZE) else None
    return protocol.read_id(value)


def compile_route(*, displays, machine_id, peer, source_display, output_display, side,
                  contact_span, target_span, live, authorised, paused=False):
    """Compile the configured headless edge and its reciprocal return zone.

    The host may have one physical display. The output IDs belong to the active session and do
    not enter the shared physical display map; the local output is leased temporarily as overlay.
    """
    result = {"route": None, "inactive": {}}
    if (not _display_map(displays) or not isinstance(source_display, str)
            or not source_display.isascii() or not 1 <= len(source_display) <= 64
            or source_display not in displays):
        result["inactive"][source_display if isinstance(source_display, str) else ""] = "host_topology_changed"
        return result
    reason = ""
    host_id = _machine_id(machine_id)
    peer_id = _machine_id(peer)
    if type(paused) is not bool:
        reason = "invalid_state"
    elif paused:
        reason = "paused"
    elif host_id is None:
        reason = "invalid_machine"
    elif peer_id is None or peer_id == host_id:
        reason = "invalid_peer"
    elif not isinstance(output_display, str) or not output_display.isascii() or not 1 <= len(output_display) <= 64:
        reason = "invalid_output"
    elif not isinstance(side, str) or side not in return_edge.OPPOSITE:
        reason = "invalid_side"
    elif _span(contact_span) is None or _span(target_span) is None:
        reason = "invalid_span"
    elif authorised is not True:
        reason = "not_authorised"
    elif live is not True:
        reason = "peer_offline"
    if reason:
        result["inactive"][source_display] = reason
        return result

    contact, target = _span(contact_span), _span(target_span)
    opposite = return_edge.OPPOSITE[side]
    forward = {
        "peer": protocol.id_text(peer_id), "kind": "edge", "display": source_display, "side": side,
        "target_display": output_display, "target_side": opposite,
        "contact_span": contact, "target_span": target,
    }
    backward = {
        "peer": protocol.id_text(host_id), "kind": "edge", "display": output_display, "side": opposite,
        "target_display": source_display, "target_side": side,
        "contact_span": list(target), "target_span": list(contact),
    }
    result["route"] = {
        "zone": forward,
        "return_zone": backward,
        "overlay_lease": {
            "departure_display": source_display,
            "viewer_output": source_display,
            "remote_output": output_display,
        },
    }
    return result
