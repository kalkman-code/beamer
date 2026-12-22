"""Shared painted zones, independent of the Crossing page and platform engines."""

import copy
import hashlib
import math

from core import drawn, profiles, protocol, return_edge, shell_targets, virtual_desktops

VERSION = 1
MAX_ZONES = 4096
MAX_PIECES = 64
NOTCH_CLEARANCE_PX = 4.0
EDGES = return_edge.EDGES
CORNERS = return_edge.CORNERS
EASY_TOLERANCE = 0.0015
EASY_SPANS = {
    "whole": [0.0, 1.0],
    "start": [0.0, round(1.0 / 3.0, drawn.SPAN_PLACES)],
    "middle": [round(1.0 / 3.0, drawn.SPAN_PLACES), round(2.0 / 3.0, drawn.SPAN_PLACES)],
    "end": [round(2.0 / 3.0, drawn.SPAN_PLACES), 1.0],
}


def empty():
    return {"version": VERSION, "zones": [], "notches": []}


def _name(value):
    return isinstance(value, str) and value.isascii() and 1 <= len(value) <= 128


def _display(value):
    return value is None or _name(value)


def _span(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(type(item) not in (int, float) or not math.isfinite(item) for item in value)):
        return None
    low, high = map(float, value)
    return [low, high] if 0 <= low < high <= 1 else None


def _job(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        return False
    kind = value.get("kind")
    if kind == "cross" and _name(value.get("target")):
        return {"kind": kind, "target": value["target"]}
    if kind in ("wrap", "next", "previous"):
        result = {"kind": kind}
    elif kind == "desktop" and type(value.get("number")) is int and 1 <= value["number"] <= 16:
        result = {"kind": kind, "number": value["number"]}
    elif kind == "shell" and (target := shell_targets.normalise(value.get("shell"))) is not None:
        result = {"kind": kind, "shell": target}
    else:
        return False
    peer = value.get("peer")
    if kind in ("next", "previous", "desktop") and protocol.read_id(peer) is not None:
        result["peer"] = peer
    continuation = value.get("continuation")
    if kind in ("next", "previous") and isinstance(continuation, str) and len(continuation) <= 256:
        result["continuation"] = continuation
        push_count = value.get("push_count")
        if protocol.read_id(continuation) is not None and type(push_count) is int and 1 <= push_count <= 16:
            result["push_count"] = push_count
    if set(value) - set(result) - ({"push_count"} if "continuation" in result else set()):
        return False
    if "push_count" in value and result.get("push_count") != value["push_count"]:
        return False
    if "peer" in value and result.get("peer") != peer:
        return False
    return result


def _pieces(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PIECES:
        return None
    out = []
    for piece in value:
        if not isinstance(piece, dict) or piece.get("side") not in EDGES:
            return None
        span = _span(piece.get("span"))
        if span is None:
            return None
        out.append({"side": piece["side"], "span": span})
    return out


def _zone(value):
    if not isinstance(value, dict):
        return None
    identity, computer, display = value.get("id"), value.get("computer"), value.get("display")
    job = _job(value.get("job"))
    if not (_name(identity) and _name(computer) and _display(display)) or job is False:
        return None
    shape = value.get("shape", "path")
    if (shape == "corner" and value.get("corner") in CORNERS
            and value.get("edge") in value["corner"].split("_")):
        return {"id": identity, "computer": computer, "display": display, "shape": shape,
                "corner": value["corner"], "edge": value["edge"], "path": [], "job": job}
    if shape != "path":
        return None
    pieces = _pieces(value.get("path"))
    if pieces is None:
        return None
    return {"id": identity, "computer": computer, "display": display, "path": pieces, "job": job}


def _notch(value):
    if not isinstance(value, dict):
        return None
    computer, display = value.get("computer"), value.get("display")
    raw_job = value.get("job")
    job = {"kind": "blocked"} if raw_job == {"kind": "blocked"} else _job(raw_job)
    if not (_name(computer) and _display(display)) or job is False:
        return None
    if job is not None and job.get("kind") != "cross":
        if job.get("kind") != "blocked":
            return None
    return {"computer": computer, "display": display, "job": job}


def _conflicts(one, two):
    if (one["computer"], one["display"]) != (two["computer"], two["display"]):
        return False
    if one.get("shape") == two.get("shape") == "corner":
        return one["corner"] == two["corner"]
    corner, path_zone = (one, two) if one.get("shape") == "corner" else (two, one)
    if corner.get("shape") == "corner":
        corner_edges = {
            "top_left": {"top": "start", "left": "start"},
            "top_right": {"top": "end", "right": "start"},
            "bottom_left": {"bottom": "start", "left": "end"},
            "bottom_right": {"bottom": "end", "right": "end"},
        }[corner["corner"]]
        for piece in path_zone["path"]:
            end = corner_edges.get(piece["side"])
            if (end == "start" and piece["span"][0] == 0
                    or end == "end" and piece["span"][1] == 1):
                return True
        return False
    return any(a["side"] == b["side"] and drawn.overlaps(a["span"], b["span"])
               for a in one["path"] for b in two["path"])


def validate(value):
    """Return whether a document is canonical, well-formed and free of zone overlap."""
    if not isinstance(value, dict) or value.get("version") != VERSION:
        return False
    zones, notches = value.get("zones"), value.get("notches")
    if not isinstance(zones, list) or len(zones) > MAX_ZONES or not isinstance(notches, list):
        return False
    checked, ids = [], set()
    for raw in zones:
        zone = _zone(raw)
        if zone is None or zone != raw or zone["id"] in ids or any(_conflicts(zone, other) for other in checked):
            return False
        checked.append(zone)
        ids.add(zone["id"])
    checked_notches = [_notch(item) for item in notches]
    return all(item is not None and item == raw for item, raw in zip(checked_notches, notches)) and len(set(
        (item["computer"], item["display"]) for item in checked_notches if item)) == len(notches)


def valid_zone(value):
    zone = _zone(value)
    return zone is not None and zone == value


def valid_notch(value):
    notch = _notch(value)
    return notch is not None and notch == value


def zone_values(document):
    document = normalise(document)
    return {zone["id"]: zone for zone in document["zones"]}, {
        (notch["computer"], notch["display"]): notch for notch in document["notches"]}


def from_registers(zone_registers, notch_registers):
    """Project per-zone registers into the document shape consumed by both Crossing UIs."""
    zone_rows = []
    if isinstance(zone_registers, dict):
        zone_rows = [register["value"] for identity, register in sorted(zone_registers.items())
                     if isinstance(identity, str) and isinstance(register, dict)
                     and register.get("value") is not None and valid_zone(register["value"])
                     and register["value"]["id"] == identity]
    notch_rows = []
    if isinstance(notch_registers, dict):
        for computer, displays in sorted(notch_registers.items()):
            if not isinstance(displays, dict):
                continue
            for display_key, register in sorted(displays.items()):
                if not isinstance(register, dict) or register.get("value") is None:
                    continue
                value = register["value"]
                display = None if display_key == "" else display_key
                if (isinstance(value, dict) and value.get("computer") == computer
                        and value.get("display") == display and valid_notch(value)):
                    notch_rows.append(value)
    return normalise({"zones": zone_rows, "notches": notch_rows})


def normalise(value):
    """Read a zone document, dropping malformed or overlapping rows."""
    if not isinstance(value, dict):
        return empty()
    zones, ids = [], set()
    for raw in value.get("zones", [])[:MAX_ZONES] if isinstance(value.get("zones"), list) else ():
        zone = _zone(raw)
        if zone is not None and zone.get("shape") != "corner":
            # Older trims saved slivers that cross at an edge's end pixel; they go on read.
            zone["path"] = [piece for piece in zone["path"]
                            if piece["span"][1] - piece["span"][0] > drawn.MIN_SPAN]
            if not zone["path"]:
                continue
        if zone is not None and zone["id"] not in ids and not any(_conflicts(zone, old) for old in zones):
            zones.append(zone)
            ids.add(zone["id"])
    notches, notch_keys = [], set()
    for raw in value.get("notches", [])[:MAX_ZONES] if isinstance(value.get("notches"), list) else ():
        notch = _notch(raw)
        key = (notch["computer"], notch["display"]) if notch else None
        if notch is not None and key not in notch_keys:
            notches.append(notch)
            notch_keys.add(key)
    return {"version": VERSION, "zones": zones, "notches": notches}


def runtime_document(value, settings):
    """Project the saved desk for the connected displays and current crossing mode."""
    document = normalise(value)
    machine = settings.get("machine_id")
    tile = (settings.get("layout") or {}).get(machine) or {}
    displays = tile.get("displays")
    if isinstance(displays, dict):
        for key in ("zones", "notches"):
            document[key] = [row for row in document[key]
                             if row["computer"] != machine or row["display"] is None
                             or row["display"] in displays]
    if profiles.runtime_mode(settings) != "shortcut":
        return document
    return {"version": VERSION,
            "zones": [zone for zone in document["zones"]
                      if zone["job"] is None or zone["job"]["kind"] != "cross"],
            "notches": []}


def reset_display(value, computer, display, displays):
    """Reset one display, retaining wildcard intent only on the other known displays."""
    if not (_name(computer) and _name(display)):
        raise ValueError("computer and display must be non-empty ASCII text")
    base = normalise(value)
    known = list(dict.fromkeys(item for item in displays if _name(item) and item != display))
    for row in base["zones"] + base["notches"]:
        if row["computer"] == computer and _name(row["display"]) and row["display"] != display:
            if row["display"] not in known:
                known.append(row["display"])
    result = {"version": VERSION,
              "zones": [row for row in base["zones"]
                        if row["computer"] != computer or row["display"] not in (None, display)],
              "notches": [row for row in base["notches"]
                          if row["computer"] != computer or row["display"] not in (None, display)]}
    used = {row["id"] for row in base["zones"]}

    def identity(source):
        serial = 1
        while (candidate := f"{source[:108]}-reset-{serial}") in used:
            serial += 1
        used.add(candidate)
        return candidate

    starts = {"left": "top_left", "right": "top_right", "top": "top_left", "bottom": "bottom_left"}
    ends = {"left": "bottom_left", "right": "bottom_right", "top": "top_right", "bottom": "bottom_right"}
    for target in known:
        overrides = [row for row in base["zones"]
                     if (row["computer"], row["display"]) == (computer, target)]
        for row in base["zones"]:
            if (row["computer"], row["display"]) != (computer, None):
                continue
            candidate = dict(row, display=target)
            if row.get("shape") == "corner":
                if not any(_conflicts(candidate, exact) for exact in overrides):
                    result["zones"].append(dict(candidate, id=identity(row["id"])))
                continue
            covered = [piece for exact in overrides for piece in exact["path"]]
            path = [{"side": piece["side"], "span": list(piece["span"])} for piece in row["path"]]
            for gap in covered:
                kept = []
                for piece in path:
                    low, high = piece["span"]
                    a, b = gap["span"]
                    if piece["side"] != gap["side"] or high <= a or low >= b:
                        kept.append(piece)
                        continue
                    if low < a:
                        kept.append({"side": piece["side"], "span": [low, a]})
                    if high > b:
                        kept.append({"side": piece["side"], "span": [b, high]})
                path = kept
            corners = {exact["corner"] for exact in overrides if exact.get("shape") == "corner"}
            for piece in path:
                low, high = piece["span"]
                # A corner overrides its endpoint, while the adjacent edge stays intact.
                if low == 0 and starts[piece["side"]] in corners:
                    low = math.nextafter(0.0, 1.0)
                if high == 1 and ends[piece["side"]] in corners:
                    high = math.nextafter(1.0, 0.0)
                piece["span"] = [low, high]
            path = [piece for piece in path if piece["span"][1] - piece["span"][0] > drawn.MIN_SPAN]
            for start in range(0, len(path), MAX_PIECES):
                result["zones"].append(dict(candidate, id=identity(row["id"]),
                                            path=path[start:start + MAX_PIECES]))
        if not any((row["computer"], row["display"]) == (computer, target)
                   for row in result["notches"]):
            wildcard = next((row for row in base["notches"]
                             if (row["computer"], row["display"]) == (computer, None)), None)
            if wildcard is not None:
                result["notches"].append(dict(wildcard, display=target))
    if len(result["zones"]) > MAX_ZONES or len(result["notches"]) > MAX_ZONES:
        raise ValueError("reset would exceed the zone document limit")
    return result


def compile_runtime(value, computer, *, display_targets=None, unavailable_targets=()):
    """Compile one computer's zones to receiver zones and local desktop-engine actions.

    `display_targets` maps `(target computer, source display, source side)` to the receiving
    display key. Unmapped crossings still carry their source display and target side.
    """
    document = normalise(value)
    targets = display_targets if isinstance(display_targets, dict) else {}
    unavailable = set(unavailable_targets)
    result = {"zones": [], "actions": []}

    def local_action(zone, action_id, action, piece=None):
        row = {"id": action_id, "display": zone["display"], "action": action,
               "shape": zone.get("shape", "edge"), "enabled": True}
        if piece is not None:
            row.update(edge=piece["side"], span=list(piece["span"]))
        elif zone.get("shape") == "corner":
            row.update(edge=zone["edge"], corner=zone["corner"])
        if action == "desktop":
            row["desktop"] = zone["job"]["number"]
        if action == "shell":
            row["shell"] = dict(zone["job"]["shell"])
        for key in ("peer", "continuation", "push_count"):
            if key in zone["job"]:
                row[key] = zone["job"][key]
        return row

    for zone in document["zones"]:
        if zone["computer"] != computer or zone["job"] is None:
            continue
        job = zone["job"]
        if job["kind"] == "cross" and job["target"] in unavailable:
            continue
        if job["kind"] == "cross" and zone.get("shape") == "corner":
            runtime_zone = {"peer": job["target"], "kind": "corner", "corner": zone["corner"],
                            "edge": zone["edge"]}
            if zone["display"] is not None:
                runtime_zone["display"] = zone["display"]
            target_display = targets.get((job["target"], zone["display"], zone["edge"]))
            if target_display is not None:
                runtime_zone.update(target_display=target_display,
                                    target_side=return_edge.OPPOSITE[zone["edge"]])
            result["zones"].append(runtime_zone)
            continue
        pieces = ([{"side": None, "span": None}] if zone.get("shape") == "corner"
                  else zone["path"])
        for index, piece in enumerate(pieces):
            action_id = zone["id"] if len(pieces) == 1 else f"{zone['id']}-piece-{index + 1}"
            if job["kind"] == "cross":
                if piece["side"] is None or return_edge.normalise_contact_span(piece["span"]) is None:
                    continue
                runtime_zone = {"peer": job["target"], "kind": "edge", "drawn": True,
                                "side": piece["side"], "contact_span": list(piece["span"])}
                if zone["display"] is not None:
                    runtime_zone["display"] = zone["display"]
                target_display = targets.get((job["target"], zone["display"], piece["side"]))
                if target_display is not None:
                    runtime_zone.update(target_display=target_display,
                                        target_side=return_edge.OPPOSITE[piece["side"]])
                result["zones"].append(runtime_zone)
            else:
                result["actions"].append(local_action(zone, action_id, job["kind"],
                                                       None if piece["side"] is None else piece))
    for notch in document["notches"]:
        if (notch["computer"] == computer and notch["job"] is not None
                and notch["job"]["kind"] == "cross" and notch["job"]["target"] not in unavailable):
            runtime_zone = {"peer": notch["job"]["target"], "kind": "notch"}
            if notch["display"] is not None:
                runtime_zone["display"] = notch["display"]
            result["zones"].append(runtime_zone)
    return result


def held_regions(value, computer):
    """Compile explicit 'Keep pointer here' (job=None / blocked) regions for boundary evaluation."""
    document = normalise(value)
    claims = [zone for zone in document["zones"] if zone["computer"] == computer]
    regions = []
    active_corners = {(zone["display"], zone["corner"]) for zone in claims
                      if zone.get("shape") == "corner" and zone["job"] is not None}
    for zone in claims:
        if zone.get("shape") == "corner" and zone["job"] is None:
            regions.append({"kind": "corner", "display": zone["display"],
                            "corner": zone["corner"], "edge": zone["edge"]})
    by_edge = {}
    other_by_edge = {}
    for zone in claims:
        if zone.get("shape") == "corner":
            continue
        bucket = by_edge if zone["job"] is None else other_by_edge
        for piece in zone["path"]:
            bucket.setdefault((zone["display"], piece["side"]), []).append(list(piece["span"]))
    starts = {"left": "top_left", "right": "top_right", "top": "top_left", "bottom": "bottom_left"}
    ends = {"left": "bottom_left", "right": "bottom_right", "top": "top_right", "bottom": "bottom_right"}
    for (display, side), spans in by_edge.items():
        others = other_by_edge.get((display, side), ())
        ordered = sorted(spans, key=lambda item: (item[0], item[1]))
        merged = []
        for low, high in ordered:
            if (merged and low - merged[-1][1] <= drawn.MIN_SPAN
                    and not any(drawn.overlaps(other, [merged[-1][1], low]) for other in others)):
                merged[-1][1] = max(merged[-1][1], high)
            else:
                merged.append([low, high])
        for low, high in merged:
            if low <= EASY_TOLERANCE and not any(drawn.overlaps(other, [0.0, low]) for other in others):
                low = 0.0
            if high >= 1.0 - EASY_TOLERANCE and not any(drawn.overlaps(other, [high, 1.0]) for other in others):
                high = 1.0
            if high - low <= drawn.MIN_SPAN:
                continue
            whole = low == 0.0 and high == 1.0
            blocked_corners = []
            if low == 0.0 and (display, starts[side]) not in active_corners and (None, starts[side]) not in active_corners:
                blocked_corners.append(starts[side])
            if high == 1.0 and (display, ends[side]) not in active_corners and (None, ends[side]) not in active_corners:
                blocked_corners.append(ends[side])
            regions.append({"kind": "edge", "display": display, "side": side,
                            "contact_span": [low, high], "whole": whole,
                            "corners": blocked_corners})
    for notch in document["notches"]:
        if (notch["computer"] == computer and isinstance(notch["job"], dict)
                and notch["job"].get("kind") == "blocked"):
            regions.append({"kind": "notch", "display": notch["display"]})
    return regions


def local_wrap_document(document, computer, display, sides, enabled, *, zone_id,
                        notch_span=None, display_width_px=None):
    """Set local wrap edges in free spans, keeping painted zones and notch clearance."""
    result = normalise(document)
    zones = [zone for zone in result["zones"]
             if not (zone.get("computer") == computer and zone.get("display") == display
                     and zone.get("job") == {"kind": "wrap"})]
    result["zones"] = zones
    if not enabled:
        return result
    edge_pair = ("left", "right") if sides == "horizontal" else ("top", "bottom")
    for side in edge_pair:
        occupied = [piece["span"] for zone in zones
                    if zone.get("computer") == computer and zone.get("display") == display
                    for piece in zone.get("path", []) if piece.get("side") == side]
        for zone in zones:
            if zone.get("shape") != "corner":
                continue
            probe = {"computer": computer, "display": display,
                     "path": [{"side": side, "span": [0.0, 1.0]}]}
            if _conflicts(zone, probe):
                quantum = 10 ** -drawn.SPAN_PLACES
                end = "right" if side in ("top", "bottom") else "bottom"
                occupied.append([1.0 - quantum, 1.0] if end in zone["corner"].split("_")
                                else [0.0, quantum])
        for index, span in enumerate(drawn.cut([0.0, 1.0], occupied)):
            path = _notch_cut([{"side": side, "span": span}], notch_span, display_width_px)
            if not path:
                continue
            result = paint(result, computer, display,
                path, {"kind": "wrap"}, zone_id=f"{zone_id}-{side}-{index}")
    return result


def mask_automatic_zones(zones, document, computer):
    """Remove automatic routes claimed by this computer's painted geometry and notch registers."""
    doc = normalise(document)
    claims = [zone for zone in doc["zones"] if zone["computer"] == computer]
    explicit_notches = [notch for notch in doc["notches"] if notch["computer"] == computer]
    output = []
    for source in zones:
        zone = dict(source)
        if "contact_span" in zone and return_edge.normalise_contact_span(zone["contact_span"]) is None:
            continue
        display = zone.get("display")
        if zone.get("kind") == "notch" and any(
                notch["display"] is None or display is None or notch["display"] == display
                for notch in explicit_notches):
            continue
        if zone.get("kind") == "corner":
            if any((display is None or claim["display"] is None or claim["display"] == display)
                   and _conflicts({"computer": computer,
                                   "display": claim["display"] if display is None else display,
                                   "shape": "corner", "corner": zone.get("corner"),
                                   "edge": zone.get("edge"), "path": []},
                                  dict(claim, display=claim["display"] if display is None
                                       else display)) for claim in claims):
                continue
        elif zone.get("kind") in ("edge", "part"):
            side = zone.get("side")
            covered = [piece["span"] for claim in claims
                       if claim.get("shape", "path") == "path"
                       and (display is None or claim["display"] is None or claim["display"] == display)
                       for piece in claim["path"] if piece["side"] == side]
            if covered:
                checked_contact = return_edge.normalise_contact_span(zone.get("contact_span"))
                contact = list(checked_contact) if checked_contact is not None else None
                if contact is None:
                    parts = zone.get("parts")
                    if isinstance(parts, list):
                        split = []
                        for part in parts:
                            if part not in return_edge.PARTS:
                                continue
                            part_span = drawn.third_span(part)
                            for span in drawn.cut(part_span, covered):
                                split.append(dict(zone, kind="part", parts=[part],
                                                  contact_span=span))
                        if not split:
                            continue
                        output.extend(split)
                        continue
                    else:
                        contact = [0.0, 1.0]
                if contact is not None:
                    kept = drawn.cut(contact, covered)
                    if not kept:
                        continue
                    target = _span(zone.get("target_span"))
                    if target is not None:
                        ratio = (target[1] - target[0]) / (contact[1] - contact[0])
                        for index, span in enumerate(kept):
                            item = dict(zone, contact_span=span)
                            item["target_span"] = [round(target[0] + (span[0] - contact[0]) * ratio, 6),
                                                   round(target[0] + (span[1] - contact[0]) * ratio, 6)]
                            output.append(item)
                        continue
                    if len(kept) == 1:
                        zone["contact_span"] = kept[0]
                    else:
                        output.extend(dict(zone, contact_span=span) for span in kept)
                        continue
        output.append(zone)
    return output


def _trim_path(path, covered):
    kept = []
    for piece in path:
        gaps = [other["span"] for other in covered if other["side"] == piece["side"]]
        kept.extend({"side": piece["side"], "span": span}
                    for span in drawn.cut(piece["span"], gaps))
    return kept


def _notch_cut(path, notch_span, display_width_px):
    if notch_span is None:
        return path
    span = _span(notch_span)
    if (span is None or type(display_width_px) not in (int, float)
            or not math.isfinite(display_width_px) or display_width_px <= 0):
        raise ValueError("notch span and display width must be valid")
    margin = NOTCH_CLEARANCE_PX / float(display_width_px)
    gap = [max(0.0, span[0] - margin), min(1.0, span[1] + margin)]
    out = []
    for piece in path:
        spans = drawn.cut(piece["span"], [gap]) if piece["side"] == "top" else [piece["span"]]
        out.extend({"side": piece["side"], "span": part} for part in spans)
    return out


def paint(document, computer, display, path, job, *, zone_id, notch_span=None, display_width_px=None):
    """Paint one path, trimming covered zones and leaving a 4 px gap around a top-edge notch."""
    base = normalise(document)
    if not (_name(computer) and _display(display) and _name(zone_id)):
        raise ValueError("computer and zone_id must be non-empty ASCII text; display must be valid")
    if any(zone["id"] == zone_id for zone in base["zones"]):
        raise ValueError("zone_id already exists")
    new_job = _job(job)
    new_path = _pieces(path)
    if new_job is False or new_path is None:
        raise ValueError("invalid zone path or job")
    new_path = _notch_cut(new_path, notch_span, display_width_px)
    if not new_path:
        raise ValueError("the stroke is entirely inside the notch exclusion")
    new_zone = {"id": zone_id, "computer": computer, "display": display,
                "path": new_path, "job": new_job}
    covered = new_path
    zones = []
    for old in base["zones"]:
        if (old["computer"], old["display"]) != (computer, display):
            zones.append(old)
        elif old.get("shape") == "corner":
            if not _conflicts(old, new_zone):
                zones.append(old)
        else:
            remainder = _trim_path(old["path"], covered)
            if remainder:
                zones.append(dict(old, path=remainder))
    zones.append(new_zone)
    result = {"version": VERSION, "zones": zones, "notches": base["notches"]}
    return normalise(result)


def paint_corner(document, computer, display, corner, job, *, zone_id):
    """Give a corner its own action, retaining adjacent paint up to the corner's endpoint."""
    if corner not in CORNERS:
        raise ValueError("invalid corner")
    base = normalise(document)
    zone = _zone({"id": zone_id, "computer": computer, "display": display,
                  "shape": "corner", "corner": corner, "edge": corner.split("_")[0],
                  "path": [], "job": job})
    if zone is None or any(old["id"] == zone_id for old in base["zones"]):
        raise ValueError("invalid corner, job or zone identity")
    quantum = 10 ** -drawn.SPAN_PLACES
    horizontal, vertical = corner.split("_")
    covered = [{"side": horizontal, "span": [0, quantum] if vertical == "left" else [1 - quantum, 1]},
               {"side": vertical, "span": [0, quantum] if horizontal == "top" else [1 - quantum, 1]}]
    zones = []
    for old in base["zones"]:
        if (old["computer"], old["display"]) != (computer, display):
            zones.append(old)
        elif old.get("shape") == "corner":
            if old["corner"] != corner:
                zones.append(old)
        else:
            remainder = _trim_path(old["path"], covered)
            if remainder:
                zones.append(dict(old, path=remainder))
    return normalise({"version": VERSION, "zones": [*zones, zone], "notches": base["notches"]})


def set_notch(document, computer, display, job):
    """Set the separate notch marker for one display; it never occupies painted edge geometry."""
    base = normalise(document)
    if not (_name(computer) and _display(display)):
        raise ValueError("computer must be non-empty ASCII text; display must be valid")
    checked = {"kind": "blocked"} if job == {"kind": "blocked"} else _job(job)
    if checked is False or checked is not None and checked.get("kind") not in ("cross", "blocked"):
        raise ValueError("a notch can be off, blocked or cross to a computer")
    notches = [row for row in base["notches"] if (row["computer"], row["display"]) != (computer, display)]
    notches.append({"computer": computer, "display": display, "job": checked})
    return {"version": VERSION, "zones": base["zones"], "notches": notches}


def migrate(computer, peers, desktop_settings, *, notch_target=None, notch_display="0"):
    """Migrate one computer's drawings and enabled edge/corner desktop actions."""
    if not _name(computer):
        raise ValueError("computer must be non-empty ASCII text")
    result, seen = empty(), set()
    for peer in peers if isinstance(peers, list) else ():
        peer_id = peer.get("id") if isinstance(peer, dict) else None
        drawing = drawn.read(peer.get("drawn")) if isinstance(peer, dict) else None
        if not _name(peer_id) or drawing is None:
            continue
        identity = "legacy-cross-" + peer_id
        if len(identity) > 128 or identity in seen:
            continue
        row = {"id": identity, "computer": computer, "display": drawing["display"],
               "path": drawing["path"], "job": {"kind": "cross", "target": peer_id}}
        canonical = _zone(row)
        if canonical and not any(_conflicts(canonical, old) for old in result["zones"]):
            result["zones"].append(canonical)
            seen.add(identity)
    desktops = virtual_desktops.normalise(desktop_settings)
    for action in desktops["actions"]:
        if not action["enabled"] or action["action"] == "escape" or action["shape"] not in ("edge", "corner"):
            continue
        kind = action["action"]
        job = {"kind": "desktop", "number": action["desktop"]} if kind == "desktop" else {"kind": kind}
        if kind == "shell":
            job["shell"] = dict(action["shell"])
        for key in ("peer", "continuation", "push_count"):
            if key in action:
                job[key] = action[key]
        row = {"id": action["id"], "computer": computer, "display": action["display"], "job": job}
        if action["shape"] == "corner":
            row.update(shape="corner", corner=action["corner"], edge=action["edge"], path=[])
        else:
            row["path"] = [{"side": action["edge"], "span": action["span"]}]
        canonical = _zone(row)
        if (canonical and canonical["id"] not in seen
                and not any(_conflicts(canonical, old) for old in result["zones"])):
            result["zones"].append(canonical)
            seen.add(canonical["id"])
    if _name(notch_target):
        result["notches"].append({"computer": computer, "display": notch_display,
                                  "job": {"kind": "cross", "target": notch_target}})
    return result


def easy_span_part(span):
    """Return 'whole', 'start', 'middle', 'end' if `span` matches an Easy mode stretch, else None."""
    checked = _span(span)
    if checked is None:
        return None
    low, high = checked
    for part, (ref_low, ref_high) in EASY_SPANS.items():
        if abs(low - ref_low) <= EASY_TOLERANCE and abs(high - ref_high) <= EASY_TOLERANCE:
            return part
    return None


def easy_zone_part(zone, *, notch_spans=None):
    """Describe an Easy-compatible zone as ('corner', corner) or ('edge', side, part), else None."""
    checked = _zone(zone)
    if checked is None:
        return None
    if checked.get("shape") == "corner":
        return ("corner", checked["corner"])
    pieces = checked["path"]
    if len(pieces) == 1:
        part = easy_span_part(pieces[0]["span"])
        return ("edge", pieces[0]["side"], part) if part is not None else None
    if (len(pieces) == 2 and pieces[0]["side"] == "top" and pieces[1]["side"] == "top"):
        ordered = sorted(pieces, key=lambda item: item["span"][0])
        first, second = ordered[0]["span"], ordered[1]["span"]
        if first[1] < second[0]:
            outer = easy_span_part([first[0], second[1]])
            if outer in ("whole", "middle"):
                notch = None
                if isinstance(notch_spans, dict):
                    notch = notch_spans.get((checked["computer"], checked["display"]))
                if notch is not None:
                    n_low, n_high = notch
                    if (abs(first[1] - n_low) <= 0.02 and abs(second[0] - n_high) <= 0.02):
                        return ("edge", "top", outer)
                elif checked["id"].startswith("easy-") and 0.2 <= first[1] < second[0] <= 0.8:
                    return ("edge", "top", outer)
    return None


def is_easy_compatible(document, computer=None, *, notch_spans=None):
    """Whether every zone (for `computer`, or all computers) can be edited in Easy mode."""
    base = normalise(document)
    for zone in base["zones"]:
        if computer is not None and zone["computer"] != computer:
            continue
        if easy_zone_part(zone, notch_spans=notch_spans) is None:
            return False
    return True


def custom_zones(document, computer=None, *, notch_spans=None):
    """Return zones (for `computer`, or all computers) that Easy mode cannot represent."""
    base = normalise(document)
    return [copy.deepcopy(zone) for zone in base["zones"]
            if (computer is None or zone["computer"] == computer)
            and easy_zone_part(zone, notch_spans=notch_spans) is None]


def without_custom_zones(document, computer=None, *, zone_ids=None, notch_spans=None):
    """Return a copy of `document` omitting custom zones (or specific paused `zone_ids`)."""
    base = normalise(document)
    if zone_ids is not None:
        drop = set(zone_ids)
        zones = [zone for zone in base["zones"]
                 if not ((computer is None or zone["computer"] == computer) and zone["id"] in drop)]
    else:
        zones = [zone for zone in base["zones"]
                 if (computer is not None and zone["computer"] != computer)
                 or easy_zone_part(zone, notch_spans=notch_spans) is not None]
    return {"version": VERSION, "zones": zones, "notches": base["notches"]}


def _unique_zone_id(used, prefix):
    base = prefix[:112]
    if base not in used:
        used.add(base)
        return base
    serial = 2
    while (candidate := f"{base[:104]}-{serial}") in used:
        serial += 1
    used.add(candidate)
    return candidate


def _easy_zone_id(used, computer, display, *scope):
    identity = repr((computer, display, scope)).encode("ascii")
    return _unique_zone_id(used, "easy-" + hashlib.sha256(identity).hexdigest())


def _corner_trim_span(span, side, corners):
    """Keep a span clear of any existing corner zone at either endpoint of `side`."""
    low, high = float(span[0]), float(span[1])
    starts = {"left": "top_left", "right": "top_right", "top": "top_left", "bottom": "bottom_left"}
    ends = {"left": "bottom_left", "right": "bottom_right", "top": "top_right", "bottom": "bottom_right"}
    quantum = 10 ** -drawn.SPAN_PLACES
    if low == 0.0 and starts[side] in corners:
        low = quantum
    if high == 1.0 and ends[side] in corners:
        high = round(1.0 - quantum, drawn.SPAN_PLACES)
    return [low, high]


def _materialise_wildcards(base, computer, display, displays, paused_zone_ids):
    """Expand any wildcard (display=None) zones on `computer` onto concrete displays before editing one."""
    if display is None:
        return base
    wildcards = [zone for zone in base["zones"]
                 if zone["computer"] == computer and zone["display"] is None
                 and zone["id"] not in paused_zone_ids]
    if not wildcards:
        return base
    known = list(dict.fromkeys([display, *(item for item in displays if _name(item))]))
    for row in base["zones"] + base["notches"]:
        if row["computer"] == computer and _name(row["display"]) and row["display"] not in known:
            known.append(row["display"])
    wildcard_ids = {zone["id"] for zone in wildcards}
    zones = [zone for zone in base["zones"] if zone["id"] not in wildcard_ids]
    used = {zone["id"] for zone in base["zones"]}
    for target in known:
        existing = [zone for zone in zones if (zone["computer"], zone["display"]) == (computer, target)]
        corners = {zone["corner"] for zone in existing if zone.get("shape") == "corner"}
        covered = [piece for zone in existing if zone.get("shape") != "corner" for piece in zone["path"]]
        for wild in wildcards:
            if wild.get("shape") == "corner":
                if wild["corner"] not in corners:
                    zones.append(dict(wild, display=target, id=_unique_zone_id(used, f"{wild['id']}-{target}")))
                continue
            pieces = _trim_path(wild["path"], covered)
            trimmed = []
            for piece in pieces:
                span = _corner_trim_span(piece["span"], piece["side"], corners)
                if span[1] - span[0] > drawn.MIN_SPAN:
                    trimmed.append({"side": piece["side"], "span": span})
            if trimmed:
                zones.append(dict(wild, display=target, path=trimmed,
                                  id=_unique_zone_id(used, f"{wild['id']}-{target}")))
    return normalise({"version": VERSION, "zones": zones, "notches": base["notches"]})


def easy_part_job(document, computer, display, side, part="whole", *, notch_span=None, display_width_px=None):
    """Summarise what Easy mode override covers `(computer, display, side, part)`.

    Returns:
      {"status": "automatic"}
      {"status": "override", "job": <job|None>, "zone_id": <id>}
      {"status": "mixed"}
    """
    if side not in EDGES or part not in EASY_SPANS:
        return {"status": "automatic"}
    base = normalise(document)
    target = list(EASY_SPANS[part])
    zones = [zone for zone in base["zones"]
             if zone["computer"] == computer and zone["display"] == display and zone.get("shape") != "corner"]
    if not zones and display is not None:
        zones = [zone for zone in base["zones"]
                 if zone["computer"] == computer and zone["display"] is None and zone.get("shape") != "corner"]
    hits = []
    for zone in zones:
        for piece in zone["path"]:
            if piece["side"] == side and drawn.overlaps(piece["span"], target):
                hits.append((zone, piece["span"]))
    if not hits:
        return {"status": "automatic"}
    covered = [span for _, span in hits]
    if side == "top" and notch_span is not None and display_width_px:
        n_span = _span(notch_span)
        if n_span is not None and display_width_px > 0:
            margin = NOTCH_CLEARANCE_PX / float(display_width_px)
            covered.append([max(0.0, n_span[0] - margin), min(1.0, n_span[1] + margin)])
    corners = {zone["corner"] for zone in base["zones"]
               if zone["computer"] == computer and zone["display"] in (display, None)
               and zone.get("shape") == "corner"}
    effective_target = _corner_trim_span(target, side, corners)
    uncovered = drawn.cut(effective_target, covered)
    if uncovered:
        return {"status": "mixed"}
    first_job = hits[0][0]["job"]
    if all(zone["job"] == first_job for zone, _ in hits):
        return {"status": "override", "job": copy.deepcopy(first_job), "zone_id": hits[0][0]["id"]}
    return {"status": "mixed"}


def easy_corner_job(document, computer, display, corner):
    """Summarise what Easy mode override covers `(computer, display, corner)`."""
    if corner not in CORNERS:
        return {"status": "automatic"}
    base = normalise(document)
    for target_display in ((display, None) if display is not None else (None,)):
        for zone in base["zones"]:
            if (zone["computer"] == computer and zone["display"] == target_display
                    and zone.get("shape") == "corner" and zone["corner"] == corner):
                return {"status": "override", "job": copy.deepcopy(zone["job"]), "zone_id": zone["id"]}
    return {"status": "automatic"}


def easy_notch_job(document, computer, display):
    """Summarise what Easy mode override covers `(computer, display)`'s notch."""
    base = normalise(document)
    for target_display in ((display, None) if display is not None else (None,)):
        for notch in base["notches"]:
            if notch["computer"] == computer and notch["display"] == target_display:
                return {"status": "override", "job": copy.deepcopy(notch["job"])}
    return {"status": "automatic"}


def easy_set_edge(document, computer, display, side, part, job=None, *, clear=False,
                  notch_span=None, display_width_px=None, displays=(), paused_zone_ids=()):
    """Set or clear a whole-edge or exact-third override cleanly while keeping Easy compatibility."""
    if not (_name(computer) and _display(display)) or side not in EDGES or part not in EASY_SPANS:
        raise ValueError("invalid easy edge target")
    if not clear and _job(job) is False:
        raise ValueError("invalid zone job")
    base = _materialise_wildcards(normalise(document), computer, display, displays, paused_zone_ids)
    target = list(EASY_SPANS[part])
    used = {zone["id"] for zone in base["zones"]}
    corners = {zone["corner"] for zone in base["zones"]
               if (zone["computer"], zone["display"]) == (computer, display)
               and zone.get("shape") == "corner"}
    zones = []
    for old in base["zones"]:
        if (old["computer"], old["display"]) != (computer, display) or old.get("shape") == "corner":
            zones.append(old)
            continue
        remainder = _trim_path(old["path"], [{"side": side, "span": target}])
        if not remainder:
            continue
        if old["id"] in paused_zone_ids:
            zones.append(dict(old, path=remainder))
            continue
        if part != "whole" and easy_zone_part(old) == ("edge", side, "whole"):
            fragments = []
            for third, (low, high) in EASY_SPANS.items():
                if third in ("whole", part):
                    continue
                path = _trim_path(remainder, [{"side": side, "span": [0.0, low]},
                                              {"side": side, "span": [high, 1.0]}])
                if path:
                    fragments.append((third, path))
        elif len(old["path"]) == 1 and len(remainder) > 1 and all(piece["side"] == side for piece in remainder):
            fragments = [(easy_span_part(piece["span"]) or str(index), [piece])
                         for index, piece in enumerate(remainder, start=1)]
        else:
            fragments = [(None, remainder)]
        for index, (third, path) in enumerate(fragments):
            zid = old["id"] if index == 0 else _unique_zone_id(used, f"{old['id']}-{third}")
            zones.append(dict(old, id=zid, path=path))
    trimmed_doc = normalise({"version": VERSION, "zones": zones, "notches": base["notches"]})
    if clear:
        return trimmed_doc
    span = _corner_trim_span(target, side, corners)
    zone_id = _easy_zone_id(used, computer, display, side, part)
    return paint(trimmed_doc, computer, display, [{"side": side, "span": span}], job,
                 zone_id=zone_id, notch_span=notch_span, display_width_px=display_width_px)


def easy_set_corner(document, computer, display, corner, job=None, *, clear=False, displays=(),
                    paused_zone_ids=()):
    """Set or clear a corner override in Easy mode."""
    if not (_name(computer) and _display(display)) or corner not in CORNERS:
        raise ValueError("invalid easy corner target")
    if not clear and _job(job) is False:
        raise ValueError("invalid zone job")
    base = _materialise_wildcards(normalise(document), computer, display, displays, paused_zone_ids)
    if clear:
        zones = [zone for zone in base["zones"]
                 if not ((zone["computer"], zone["display"]) == (computer, display)
                         and zone.get("shape") == "corner" and zone["corner"] == corner)]
        corner_edges = {
            "top_left": {"top": "start", "left": "start"},
            "top_right": {"top": "end", "right": "start"},
            "bottom_left": {"bottom": "start", "left": "end"},
            "bottom_right": {"bottom": "end", "right": "end"},
        }[corner]
        quantum = 10 ** -drawn.SPAN_PLACES
        high_trim = round(1.0 - quantum, drawn.SPAN_PLACES)
        restored = []
        for zone in zones:
            if (zone["computer"], zone["display"]) != (computer, display) or zone.get("shape") == "corner":
                restored.append(zone)
                continue
            new_path = []
            changed_path = False
            for piece in zone["path"]:
                end = corner_edges.get(piece["side"])
                low, high = piece["span"]
                if end == "start" and abs(low - quantum) <= 1e-9:
                    low = 0.0
                    changed_path = True
                elif end == "end" and abs(high - high_trim) <= 1e-9:
                    high = 1.0
                    changed_path = True
                new_path.append({"side": piece["side"], "span": [low, high]})
            candidate = dict(zone, path=new_path) if changed_path else zone
            if changed_path and any(_conflicts(candidate, other) for other in zones if other["id"] != zone["id"]):
                restored.append(zone)
            else:
                restored.append(candidate)
        return normalise({"version": VERSION, "zones": restored, "notches": base["notches"]})
    used = {zone["id"] for zone in base["zones"]}
    zone_id = _easy_zone_id(used, computer, display, corner)
    return paint_corner(base, computer, display, corner, job, zone_id=zone_id)


def easy_set_notch(document, computer, display, job=None, *, clear=False):
    """Set or clear a display's notch marker in Easy mode."""
    if not (_name(computer) and _display(display)):
        raise ValueError("invalid easy notch target")
    base = normalise(document)
    if clear:
        notches = [row for row in base["notches"] if (row["computer"], row["display"]) != (computer, display)]
        return {"version": VERSION, "zones": base["zones"], "notches": notches}
    return set_notch(base, computer, display, job)
