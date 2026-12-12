"""Safe reciprocal crossing choices for a selected design leader."""

import copy

from core import peerlist, profiles, protocol, return_edge, ways

FIELDS = {"side", "edge", "thirds", "edges", "corners"}
MAX_ROWS = 32


def _available(entry):
    return (isinstance(entry, dict) and ways._zoned(entry)
            and protocol.read_id(entry.get("id")) is not None
            and entry.get("send", True) is True and entry.get("in_use", True) is True
            and entry.get("left_out") is not True and peerlist.dormant_reason(entry) is None)


def snapshot(settings):
    row = profiles.in_force(settings)[0] if "crossing_own" in settings else {}
    result = {}
    for entry in settings.get("peers", []):
        if not _available(entry) or entry["id"] == settings.get("machine_id"):
            continue
        intent = row.get(entry["id"], {}).get("ways") or ways._read_intent(settings, entry["id"])
        result[entry["id"]] = {"side": entry.get("side") if entry.get("side") in ways.EDGES else "",
                                "edge": intent["edge"], "thirds": list(intent["thirds"]),
                                "edges": list(intent["edges"]), "corners": list(intent["corners"])}
        if len(result) == MAX_ROWS:
            break
    return result


def read(value):
    if not isinstance(value, dict) or len(value) > MAX_ROWS:
        return None
    for peer, entry in value.items():
        if (protocol.read_id(peer) is None or not isinstance(entry, dict) or set(entry) != FIELDS
                or entry["side"] not in (*ways.EDGES, "") or type(entry["edge"]) is not bool):
            return None
        for key, choices in (("thirds", ways.PARTS), ("edges", ways.EDGES), ("corners", ways.CORNERS)):
            picked = entry[key]
            if (not isinstance(picked, list) or key == "thirds" and not picked
                    or any(not isinstance(item, str) or item not in choices for item in picked)
                    or len(picked) != len(set(picked))):
                return None
    return copy.deepcopy(value)


def follow(settings, source, incoming, *, platform, capable=(), live=None, gone=None, now=None):
    from core import crossing_state

    accepted = read(incoming)
    own = settings.get("machine_id")
    entry = ways._entry(settings, source)
    if accepted is None or own not in accepted or source == own or not _available(entry):
        return crossing_state._outcome(settings)
    return crossing_state._profile_event(_follow)(settings, source, accepted[own], platform=platform,
                                                 capable=capable, live=live, gone=gone, now=now)


def _follow(settings, source, incoming, *, platform, capable=(), live=None, gone=None, now=None):
    from core import crossing_state

    saved = crossing_state._initial(settings, capable)
    entry = ways._entry(saved, source)
    intent = entry["ways"]
    intent.update(edge=incoming["edge"], thirds=list(incoming["thirds"]),
                  edges=[return_edge.OPPOSITE[side] for side in incoming["edges"]])
    # A corner crosses both outward boundaries, so its reciprocal reverses both axes.
    corners = ["_".join(return_edge.OPPOSITE[part] for part in corner.split("_"))
               for corner in incoming["corners"]]
    corners = [corner for corner in ways.CORNERS if corner in corners]
    intent.update(corner=bool(corners), corners=corners)
    if corners:
        intent["corner_at"] = corners[0]
    entry.pop("drawn", None)
    side = incoming["side"]
    own = saved.get("machine_id")
    before_layout = copy.deepcopy(saved["layout"])
    if side:
        side = return_edge.OPPOSITE[side]
        entry["side"] = side
        saved["layout"].setdefault(source, dict(x=0, y=0, w=160, h=100))
        saved["layout"][source] = ways.place_beside(saved["layout"], own, source, side)
        if saved["layout"] != before_layout:
            crossing_state._stamp(saved, now)
    result = crossing_state._compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    if not result.get("accepted"):
        return crossing_state._outcome(settings, accepted=False, reason="invalid_layout")
    saved = result["settings"]
    profile_paths = []
    if "crossing_own" in saved:
        app = saved.get("crossing_desk", {}).get("status", {}).get(own, {}).get(
            "value", {}).get("app", profiles.APP_VERSION)
        # The raw compiler cannot retain profile-owned zones such as a display-scoped notch.
        saved, profile_paths = profiles.reconcile(saved, platform=platform, capable=capable,
                                                   live=live, gone=gone, now=now, app=app)
    if incoming["side"] and ways._entry(saved, source).get("side") != return_edge.OPPOSITE[incoming["side"]]:
        return crossing_state._outcome(settings, accepted=False, reason="opposite_edge_occupied")
    return crossing_state._outcome(settings, saved, result,
                                    tell=crossing_state._tells(settings, saved, sides=True),
                                    send_desk=profile_paths,
                                    send_picture=saved["layout"] != settings.get("layout"))
