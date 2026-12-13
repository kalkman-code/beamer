"""Granular edge segments: split/resize/merge/configure segments backed by desk_zones."""

import copy
import hashlib
import math

from core import desk_zones, drawn, feature_flags, ways
from core.i18n import tr

MIN_SEGMENT_SPAN = 0.05
MAX_SEGMENTS = 12
SNAP_STEP = 0.05
FINE_STEP = 0.01
THIRD_SNAP_TOLERANCE = 0.018
ACTION_JOB_KINDS = ("wrap", "next", "previous", "desktop", "shell")


def editing_help():
    return tr("Select an edge on the map to choose where the pointer crosses. "
              "Turn on Advanced edges to split an edge, block a section or move a divider.")


def is_action_job(job):
    return isinstance(job, dict) and job.get("kind") in ACTION_JOB_KINDS


def segment_kind(job, *, automatic=False, touching_peer=None):
    """Classify a segment into 'cross', 'action', or 'blocked'."""
    if automatic:
        return "cross" if touching_peer else "blocked"
    if isinstance(job, dict):
        kind = job.get("kind")
        if kind == "cross":
            return "cross"
        if kind in ACTION_JOB_KINDS:
            return "action"
    return "blocked"


def snap_position(position, *, free=False, low_bound=MIN_SEGMENT_SPAN, high_bound=1.0 - MIN_SEGMENT_SPAN):
    """Snap a boundary position to clean 5% / third stops (or 1% when free=True), clamped to bounds."""
    if type(position) not in (int, float) or not math.isfinite(position):
        raise ValueError("position must be finite")
    low = max(0.0, float(low_bound))
    high = min(1.0, float(high_bound))
    if low > high:
        raise ValueError("invalid boundary bounds")
    clamped = max(low, min(high, float(position)))
    if not free:
        for third in (round(1.0 / 3.0, drawn.SPAN_PLACES), round(2.0 / 3.0, drawn.SPAN_PLACES)):
            if low <= third <= high and abs(clamped - third) <= THIRD_SNAP_TOLERANCE:
                return third
        step = SNAP_STEP
    else:
        step = FINE_STEP
    snapped = round(round(clamped / step) * step, drawn.SPAN_PLACES)
    return round(max(low, min(high, snapped)), drawn.SPAN_PLACES)


def touching_spans_for_edge(tiles, own_id, display, side, *, shelf_ids=()):
    """Return ordered list of `([low, high], peer_id)` where active peers touch `(own_id, display, side)`."""
    if not isinstance(tiles, dict) or own_id not in tiles or side not in desk_zones.EDGES:
        return []
    own_tile = tiles[own_id]
    if not isinstance(own_tile, dict):
        return []
    shelf = set(shelf_ids or ())
    found = []
    for peer, tile in tiles.items():
        if peer == own_id or peer in shelf or not isinstance(tile, dict):
            continue
        for screen, contact, _target in ways.display_contacts(own_tile, tile):
            if contact[0] != side:
                continue
            if screen.get("display") is not None and display is not None and str(screen["display"]) != str(display):
                continue
            axis_start = screen["y"] if side in ("left", "right") else screen["x"]
            axis_len = max(1.0, float(screen["h"] if side in ("left", "right") else screen["w"]))
            low = round(max(0.0, min(1.0, (contact[1] - axis_start) / axis_len)), drawn.SPAN_PLACES)
            high = round(max(0.0, min(1.0, (contact[2] - axis_start) / axis_len)), drawn.SPAN_PLACES)
            if high - low > drawn.MIN_SPAN:
                found.append(([low, high], peer))
    found.sort(key=lambda item: (item[0][0], item[0][1], item[1]))
    return found


def touching_peer_for_span(touching, span):
    """Return the peer with the largest overlap against `span`, or None."""
    if not touching:
        return None
    best = None
    for tspan, peer_id in touching:
        if drawn.overlaps(tspan, span):
            overlap = min(tspan[1], span[1]) - max(tspan[0], span[0])
            if best is None or overlap > best[0]:
                best = (overlap, peer_id)
    return best[1] if best is not None else None


def _is_notch_bridge(pieces, notch_span=None, display_width_px=None):
    """Whether two top-edge pieces of one zone are separated solely by a MacBook notch gap."""
    if len(pieces) != 2 or any(p["side"] != "top" for p in pieces):
        return False
    ordered = sorted(pieces, key=lambda item: item["span"][0])
    first, second = ordered[0]["span"], ordered[1]["span"]
    if not (first[1] < second[0]):
        return False
    if notch_span is not None:
        checked = desk_zones._span(notch_span)
        if checked is not None:
            margin = (desk_zones.NOTCH_CLEARANCE_PX / float(display_width_px)
                      if display_width_px and display_width_px > 0 else 0.0)
            n_low = max(0.0, checked[0] - margin)
            n_high = min(1.0, checked[1] + margin)
            return abs(first[1] - n_low) <= 0.025 and abs(second[0] - n_high) <= 0.025
    return False


def _logical_edge_pieces(zone, side, *, notch_span=None, display_width_px=None):
    """Extract logical spans on `side` for `zone`, bridging top-edge notch cuts and touching endpoints."""
    pieces = [p for p in zone.get("path", []) if p.get("side") == side]
    if not pieces:
        return []
    ordered = sorted(pieces, key=lambda item: item["span"][0])
    if side == "top" and len(ordered) == 2 and _is_notch_bridge(ordered, notch_span, display_width_px):
        spans = [[ordered[0]["span"][0], ordered[1]["span"][1]]]
    else:
        spans = []
        for piece in ordered:
            low, high = float(piece["span"][0]), float(piece["span"][1])
            if spans and abs(low - spans[-1][1]) <= drawn.MIN_SPAN:
                spans[-1][1] = high
            else:
                spans.append([low, high])
    normalised = []
    for low, high in spans:
        if low <= desk_zones.EASY_TOLERANCE:
            low = 0.0
        if high >= 1.0 - desk_zones.EASY_TOLERANCE:
            high = 1.0
        if high - low > drawn.MIN_SPAN:
            normalised.append([round(low, drawn.SPAN_PLACES), round(high, drawn.SPAN_PLACES)])
    return normalised


def segments_for_edge(document, computer, display, side, *, touching=(), notch_span=None, display_width_px=None):
    """Return a contiguous list of segment dicts partitioning `[0.0, 1.0]` on `(computer, display, side)`."""
    if side not in desk_zones.EDGES:
        return []
    base = desk_zones.normalise(document)
    zones = [zone for zone in base["zones"]
             if zone["computer"] == computer and zone["display"] == display and zone.get("shape") != "corner"]
    if not zones and display is not None:
        zones = [zone for zone in base["zones"]
                 if zone["computer"] == computer and zone["display"] is None and zone.get("shape") != "corner"]

    covered = []
    for zone in zones:
        for span in _logical_edge_pieces(zone, side, notch_span=notch_span, display_width_px=display_width_px):
            covered.append((span, zone))

    points = [0.0, 1.0]
    for span, _zone in covered:
        points.extend(span)
    points.sort()
    cuts = []
    for value in points:
        if not cuts or value - cuts[-1] > drawn.MIN_SPAN:
            cuts.append(value)
    if cuts:
        cuts[0] = 0.0
        cuts[-1] = 1.0

    segments = []
    for index, (low, high) in enumerate(zip(cuts, cuts[1:])):
        if high - low <= drawn.MIN_SPAN:
            continue
        mid = (low + high) / 2.0
        owner = next((zone for span, zone in covered if span[0] - 1e-6 <= mid <= span[1] + 1e-6), None)
        touching_peer = touching_peer_for_span(touching, [low, high])
        if owner is not None:
            job = copy.deepcopy(owner["job"])
            kind = segment_kind(job, automatic=False)
            target = job.get("target") if isinstance(job, dict) and job.get("kind") == "cross" else None
            segments.append({
                "index": len(segments),
                "span": [round(low, drawn.SPAN_PLACES), round(high, drawn.SPAN_PLACES)],
                "status": "override",
                "automatic": False,
                "job": job,
                "kind": kind,
                "target": target,
                "zone_id": owner["id"],
            })
        else:
            kind = segment_kind(None, automatic=True, touching_peer=touching_peer)
            segments.append({
                "index": len(segments),
                "span": [round(low, drawn.SPAN_PLACES), round(high, drawn.SPAN_PLACES)],
                "status": "automatic",
                "automatic": True,
                "job": None,
                "kind": kind,
                "target": touching_peer,
                "zone_id": None,
            })
    return segments


def _segment_zone_id(used, computer, display, side, index, span):
    identity = repr((computer, display, side, index, span)).encode("ascii")
    return desk_zones._unique_zone_id(used, "seg-" + hashlib.sha256(identity).hexdigest()[:24])


def _write_edge_segments(base, computer, display, side, segments, *, notch_span=None, display_width_px=None,
                         paused_zone_ids=()):
    """Replace all non-paused edge zones on `(computer, display, side)` with `segments`."""
    corners = {zone["corner"] for zone in base["zones"]
               if (zone["computer"], zone["display"]) == (computer, display)
               and zone.get("shape") == "corner"}
    kept = []
    for old in base["zones"]:
        if ((old["computer"], old["display"]) != (computer, display)
                or old.get("shape") == "corner"
                or old["id"] in paused_zone_ids):
            kept.append(old)
            continue
        remainder = [piece for piece in old["path"] if piece["side"] != side]
        if remainder:
            kept.append(dict(old, path=remainder))
    doc = desk_zones.normalise({"version": desk_zones.VERSION, "zones": kept, "notches": base["notches"]})
    used = {zone["id"] for zone in doc["zones"]}
    for index, seg in enumerate(segments):
        if seg.get("automatic"):
            continue
        span = desk_zones._corner_trim_span(seg["span"], side, corners)
        if span[1] - span[0] <= drawn.MIN_SPAN:
            continue
        path = [{"side": side, "span": span}]
        if side == "top" and notch_span is not None and display_width_px:
            path = desk_zones._notch_cut(path, notch_span, display_width_px)
            if not path:
                continue
        zone_id = _segment_zone_id(used, computer, display, side, index, span)
        doc = desk_zones.paint(
            doc, computer, display, path, seg.get("job"), zone_id=zone_id,
            notch_span=notch_span if side == "top" else None,
            display_width_px=display_width_px if side == "top" and notch_span is not None else None,
        )
    return doc


def _explicit_job_for(segment, touching):
    if not segment.get("automatic"):
        return copy.deepcopy(segment.get("job"))
    peer = touching_peer_for_span(touching, segment["span"])
    return {"kind": "cross", "target": peer} if peer else None


def split_edge(document, computer, display, side, position=None, *, segment_index=None, touching=(),
               notch_span=None, display_width_px=None, displays=(), paused_zone_ids=()):
    """Split one segment on `(computer, display, side)` into two contiguous segments."""
    if not (desk_zones._name(computer) and desk_zones._display(display)) or side not in desk_zones.EDGES:
        raise ValueError("invalid segment edge target")
    base = desk_zones._materialise_wildcards(
        desk_zones.normalise(document), computer, display, displays, paused_zone_ids)
    segments = segments_for_edge(base, computer, display, side, touching=touching,
                                 notch_span=notch_span, display_width_px=display_width_px)
    if not segments or len(segments) >= MAX_SEGMENTS:
        raise ValueError("cannot split edge further")

    if position is not None:
        if type(position) not in (int, float) or not math.isfinite(position):
            raise ValueError("invalid split position")
        pos = float(position)
        target_index = next(
            (i for i, seg in enumerate(segments) if seg["span"][0] <= pos <= seg["span"][1]),
            None,
        )
        if target_index is None:
            raise ValueError("split position out of range")
        seg = segments[target_index]
        low, high = seg["span"]
        if high - low < 2 * MIN_SEGMENT_SPAN - 1e-6:
            raise ValueError("segment too narrow to split")
        split_at = round(max(low + MIN_SEGMENT_SPAN, min(high - MIN_SEGMENT_SPAN, pos)), drawn.SPAN_PLACES)
    else:
        if segment_index is None:
            target_index = max(range(len(segments)), key=lambda i: segments[i]["span"][1] - segments[i]["span"][0])
        else:
            if not isinstance(segment_index, int) or not 0 <= segment_index < len(segments):
                raise ValueError("invalid segment index")
            target_index = segment_index
        seg = segments[target_index]
        low, high = seg["span"]
        if high - low < 2 * MIN_SEGMENT_SPAN - 1e-6:
            raise ValueError("segment too narrow to split")
        split_at = round((low + high) / 2.0, drawn.SPAN_PLACES)

    first_span = [low, split_at]
    second_span = [split_at, high]
    first_seg = {"span": first_span, "automatic": False,
                 "job": _explicit_job_for({**seg, "span": first_span}, touching)}
    second_seg = {"span": second_span, "automatic": False,
                  "job": _explicit_job_for({**seg, "span": second_span}, touching)}
    updated = [*segments[:target_index], first_seg, second_seg, *segments[target_index + 1:]]
    return _write_edge_segments(base, computer, display, side, updated,
                                notch_span=notch_span, display_width_px=display_width_px,
                                paused_zone_ids=paused_zone_ids)


def resize_boundary(document, computer, display, side, boundary_index, new_position, *, touching=(),
                    notch_span=None, display_width_px=None, displays=(), paused_zone_ids=()):
    """Move divider `boundary_index` between segments `boundary_index` and `boundary_index + 1`."""
    if not (desk_zones._name(computer) and desk_zones._display(display)) or side not in desk_zones.EDGES:
        raise ValueError("invalid segment edge target")
    if type(new_position) not in (int, float) or not math.isfinite(new_position):
        raise ValueError("invalid boundary position")
    base = desk_zones._materialise_wildcards(
        desk_zones.normalise(document), computer, display, displays, paused_zone_ids)
    segments = segments_for_edge(base, computer, display, side, touching=touching,
                                 notch_span=notch_span, display_width_px=display_width_px)
    if not isinstance(boundary_index, int) or not 0 <= boundary_index < len(segments) - 1:
        raise ValueError("invalid boundary index")
    left_seg = dict(segments[boundary_index], span=list(segments[boundary_index]["span"]))
    right_seg = dict(segments[boundary_index + 1], span=list(segments[boundary_index + 1]["span"]))
    min_pos = left_seg["span"][0] + MIN_SEGMENT_SPAN
    max_pos = right_seg["span"][1] - MIN_SEGMENT_SPAN
    if min_pos > max_pos + 1e-6:
        raise ValueError("adjacent segments too narrow to resize")
    clamped = round(max(min_pos, min(max_pos, float(new_position))), drawn.SPAN_PLACES)
    left_seg["span"][1] = clamped
    right_seg["span"][0] = clamped
    updated = [*segments[:boundary_index], left_seg, right_seg, *segments[boundary_index + 2:]]
    return _write_edge_segments(base, computer, display, side, updated,
                                notch_span=notch_span, display_width_px=display_width_px,
                                paused_zone_ids=paused_zone_ids)


def merge_boundary(document, computer, display, side, boundary_index, *, keep="left", touching=(),
                   notch_span=None, display_width_px=None, displays=(), paused_zone_ids=()):
    """Remove divider `boundary_index`, merging adjacent segments while keeping `left` or `right`'s job."""
    if not (desk_zones._name(computer) and desk_zones._display(display)) or side not in desk_zones.EDGES:
        raise ValueError("invalid segment edge target")
    if keep not in ("left", "right"):
        raise ValueError("keep must be 'left' or 'right'")
    base = desk_zones._materialise_wildcards(
        desk_zones.normalise(document), computer, display, displays, paused_zone_ids)
    segments = segments_for_edge(base, computer, display, side, touching=touching,
                                 notch_span=notch_span, display_width_px=display_width_px)
    if not isinstance(boundary_index, int) or not 0 <= boundary_index < len(segments) - 1:
        raise ValueError("invalid boundary index")
    left_seg = segments[boundary_index]
    right_seg = segments[boundary_index + 1]
    winner = left_seg if keep == "left" else right_seg
    merged = {
        "span": [left_seg["span"][0], right_seg["span"][1]],
        "automatic": winner.get("automatic", False),
        "job": copy.deepcopy(winner.get("job")),
    }
    updated = [*segments[:boundary_index], merged, *segments[boundary_index + 2:]]
    return _write_edge_segments(base, computer, display, side, updated,
                                notch_span=notch_span, display_width_px=display_width_px,
                                paused_zone_ids=paused_zone_ids)


def set_segment_job(document, computer, display, side, segment_index, job=None, *, automatic=False,
                    touching=(), notch_span=None, display_width_px=None, displays=(), paused_zone_ids=()):
    """Set one segment to automatic crossing, Crosses (peer), Action, or Blocked (job=None)."""
    if not (desk_zones._name(computer) and desk_zones._display(display)) or side not in desk_zones.EDGES:
        raise ValueError("invalid segment edge target")
    if not automatic and desk_zones._job(job) is False:
        raise ValueError("invalid segment job")
    base = desk_zones._materialise_wildcards(
        desk_zones.normalise(document), computer, display, displays, paused_zone_ids)
    segments = segments_for_edge(base, computer, display, side, touching=touching,
                                 notch_span=notch_span, display_width_px=display_width_px)
    if not isinstance(segment_index, int) or not 0 <= segment_index < len(segments):
        raise ValueError("invalid segment index")
    updated = [dict(seg, span=list(seg["span"])) for seg in segments]
    updated[segment_index]["automatic"] = bool(automatic)
    updated[segment_index]["job"] = None if automatic else copy.deepcopy(job)
    return _write_edge_segments(base, computer, display, side, updated,
                                notch_span=notch_span, display_width_px=display_width_px,
                                paused_zone_ids=paused_zone_ids)


def reset_edge(document, computer, display, side, *, displays=(), paused_zone_ids=()):
    """Remove all segment overrides on `(computer, display, side)`, restoring 1 automatic segment."""
    if not (desk_zones._name(computer) and desk_zones._display(display)) or side not in desk_zones.EDGES:
        raise ValueError("invalid segment edge target")
    base = desk_zones._materialise_wildcards(
        desk_zones.normalise(document), computer, display, displays, paused_zone_ids)
    return _write_edge_segments(base, computer, display, side, [], paused_zone_ids=paused_zone_ids)


def _zone_needs_migration(zone, notch_spans=None):
    if zone.get("shape") == "corner":
        return False
    pieces = zone.get("path", [])
    if len(pieces) <= 1:
        return False
    notch = None
    if isinstance(notch_spans, dict):
        notch = notch_spans.get((zone["computer"], zone["display"]))
    if _is_notch_bridge(pieces, notch):
        return False
    # Also recognise legacy easy/seg top-edge notch cuts when notch_spans is unavailable.
    if (len(pieces) == 2 and pieces[0]["side"] == "top" and pieces[1]["side"] == "top"
            and (zone["id"].startswith("easy-") or zone["id"].startswith("seg-"))):
        ordered = sorted(pieces, key=lambda item: item["span"][0])
        if 0.2 <= ordered[0]["span"][1] < ordered[1]["span"][0] <= 0.8:
            return False
    return True


def needs_migration(document, computer=None, *, notch_spans=None):
    """Whether any legacy multi-side or multi-piece painted zone should migrate into per-edge segments."""
    base = desk_zones.normalise(document)
    for zone in base["zones"]:
        if computer is not None and zone["computer"] != computer:
            continue
        if _zone_needs_migration(zone, notch_spans=notch_spans):
            return True
    return False


def migrate_painted_document(document, computer=None, *, notch_spans=None):
    """Migrate legacy painted zones into clean per-edge segment zones.

    Returns `(migrated_document, changed)`.
    - Corner zones and notches are preserved unchanged.
    - Single-piece edge zones are already valid segments and are preserved unchanged.
    - Multi-side or disjoint multi-piece painted zones are split into one single-side
      segment zone per contiguous piece, preserving exact spans and jobs.
    """
    base = desk_zones.normalise(document)
    if not needs_migration(base, computer=computer, notch_spans=notch_spans):
        return base, False
    used = {zone["id"] for zone in base["zones"]}
    out_zones = []
    changed = False
    for zone in base["zones"]:
        if (computer is not None and zone["computer"] != computer) or not _zone_needs_migration(zone, notch_spans):
            out_zones.append(zone)
            continue
        changed = True
        by_side = {}
        for piece in zone["path"]:
            by_side.setdefault(piece["side"], []).append(list(piece["span"]))
        merged_pieces = []
        for side in sorted(by_side):
            spans = by_side[side]
            spans.sort(key=lambda item: item[0])
            merged = []
            for low, high in spans:
                if merged and low <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], high)
                else:
                    merged.append([low, high])
            # These are saved coordinates, not new pointer positions. Rounding
            # to 0 or 1 can claim a corner and drop the entire blocked edge
            # when registers are projected in a different order on reload.
            merged_pieces.extend((side, span) for span in merged)
        for index, (side, span) in enumerate(merged_pieces, start=1):
            base_id = f"seg-{zone['id']}-{side}-{index}"
            zid = desk_zones._unique_zone_id(used, base_id)
            out_zones.append({
                "id": zid,
                "computer": zone["computer"],
                "display": zone["display"],
                "path": [{"side": side, "span": span}],
                "job": copy.deepcopy(zone["job"]),
            })
    migrated = {"version": desk_zones.VERSION, "zones": out_zones, "notches": base["notches"]}
    # A split can exceed the document limit. Keep the valid legacy document
    # intact instead of normalising away the rows that no longer fit.
    return (migrated, changed) if desk_zones.validate(migrated) else (base, False)


def format_span_percent(span):
    """Format a [low, high] span as a readable percentage range, e.g. '0%–35%'."""
    low = int(round(span[0] * 100))
    high = int(round(span[1] * 100))
    return f"{low}%–{high}%"


def describe_segment(segment, *, peer_labels=None, actions_enabled=None, short=False):
    """Short human-readable status label for one segment."""
    if actions_enabled is None:
        actions_enabled = feature_flags.edge_actions_enabled()
    labels = peer_labels or {}
    kind = segment.get("kind", "blocked")
    job = segment.get("job")
    if kind == "cross":
        target = segment.get("target")
        name = labels.get(target)
        if name:
            return name if short else tr("Crosses to {computer}").format(computer=name)
        return tr("Crosses")
    if kind == "action" and actions_enabled and isinstance(job, dict):
        jkind = job.get("kind")
        if jkind == "wrap":
            return tr("Wrap")
        if jkind == "next":
            return tr("Next") if short else tr("Next desktop")
        if jkind == "previous":
            return tr("Previous") if short else tr("Previous desktop")
        if jkind == "desktop":
            return tr("Desktop {number}").format(number=job.get("number", 1))
        if jkind == "shell":
            return tr("Terminal")
        return tr("Action")
    return tr("Blocked")
