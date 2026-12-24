"""Pure crossing events shared by both desktop apps and their headless shells.

The picture owns positions, each peer owns local intent, and zones are compiled output.
Callers save the Outcome and carry out its messages before re-arming their responder.
"""

import copy
import functools
import math
import os
import time
from typing import TypedDict

from core import desk_zones, drawn, edge_segments, profile_preferences, profiles, protocol, return_edge, screen_names, screen_sets, settings_sync, ways

SCREEN_MEMORY = screen_sets.MEMORY
MAX_ARRANGEMENTS = screen_sets.MAX_ARRANGEMENTS


class Outcome(TypedDict):
    settings: dict
    changed: bool
    accepted: bool
    snap: dict
    tiles: dict
    tell: list
    send_picture: bool
    send_preferences: bool
    forward_picture: bool
    send_desk: list
    forward: dict
    answer: dict
    reason: str


def _outcome(before, saved=None, result=None, *, accepted=True, tell=(),
             send_picture=False, forward_picture=False, send_desk=(), forward=None,
             answer=None, reason="", owned=False):
    """`owned`: `saved` is a copy this event made and nothing else holds, so it is kept, not copied."""
    saved = saved if owned and saved is not None else copy.deepcopy(before if saved is None else saved)
    return Outcome(settings=saved, changed=saved != before, accepted=accepted,
                   snap=copy.deepcopy((result or {}).get("snap", {})),
                   tiles=copy.deepcopy((result or {}).get("tiles", {})),
                   tell=list(dict.fromkeys(tell)), send_picture=send_picture, send_preferences=False,
                   forward_picture=forward_picture, send_desk=list(dict.fromkeys(send_desk)),
                   forward=copy.deepcopy(forward or {}), answer=copy.deepcopy(answer or {}),
                   reason=reason)


def _initial(settings, capable=(), fill=True):
    saved = copy.deepcopy(settings)
    for entry in saved.get("peers", []):
        if ways._zoned(entry):
            entry["ways"] = ways._read_intent(settings, entry["id"])
            entry.pop("left_out_ways", None)
    # With no machine in use holding the notch, a left-out one keeps its tick for Put back.
    holder = ways.notch_holder(saved)
    for entry in saved.get("peers", []):
        if holder is not None and ways._zoned(entry) and entry["id"] != holder:
            entry["ways"]["notch"] = False
    if not saved.get("layout"):
        saved["layout"] = ways.derive_layout(saved, gap=0)
    elif fill:
        # A peer paired after the layout existed gets its tile here, or compile clears its side for
        # want of a contact and every render invents a new place for it. Not
        # stamped: a machine back from offline must not outrank the picture the others moved since.
        # Only a machine whose side is known: an unplaced one is never given a side it did not choose.
        # Only a picture machine: an old peer keeps its side without a tile, and a tile would make the
        # Mac count it as one until its link says otherwise, so every link-up re-armed the zones.
        picture = ways.picture_capable(saved, capable)
        derived = ways.derive_layout(saved, gap=0)
        for entry in saved.get("peers", []):
            if (ways._zoned(entry) and entry["id"] in picture and entry.get("side") in ways.EDGES
                    and entry["id"] not in saved["layout"] and entry["id"] in derived):
                saved["layout"][entry["id"]] = derived[entry["id"]]
    return saved


def assign_display_peer(settings, display, peer, *, target_display=None):
    """Assign a host display locally; peer=None clears it without sharing viewer ownership."""
    from core import display_peers

    saved, reason = display_peers.assign(settings, display, peer, target_display)
    return _outcome(settings, saved, accepted=not reason, reason=reason)


def _compile(saved, platform, *, capable=(), live=None, gone=None, now=None):
    return ways.compile_layout(saved, saved["layout"], platform=platform, capable=capable,
                               live=live, gone=gone, now=now)


def _tells(before, saved, *, sides=False):
    old = ways.way_back_state(before)
    told = [peer for peer, value in ways.way_back_state(saved).items() if old.get(peer) != value]
    if sides:
        held = {p.get("id"): p.get("side", "") for p in before.get("peers", [])}
        told += [p["id"] for p in saved.get("peers", [])
                 if ways._zoned(p) and held.get(p["id"], "") != p.get("side", "")]
    return list(dict.fromkeys(told))


def _stamp(saved, now):
    saved["layout_set_at"] = settings_sync.next_stamp(saved.get("layout_set_at"), now)
    saved["layout_by"] = saved.get("machine_id", "")


def _shelf(settings, gone=None):
    return {p.get("id") for p in settings.get("peers", [])
            if p.get("left_out") is True or p.get("in_use", True) is False
            or ways.peerlist.dormant_reason(p) is not None or gone is not None and gone(p.get("id"))}


def _crossing(settings, platform, *, capable=(), live=None, gone=None, now=None):
    def found(layout):
        result = ways.compile_layout(settings, layout, platform=platform, capable=capable,
                                     live=live, gone=gone, now=now)
        if "settings" not in result:
            return None
        ranks = {}
        for zone in result["settings"]["zones"]:
            if zone["kind"] in ("edge", "part", "corner"):
                ranks[zone["peer"]] = max(ranks.get(zone["peer"], 0), 1 if zone["kind"] == "corner" else 2)
        return ranks
    return found


def _own_screens(saved, own_displays, now, held, platform, *, capable=(), live=None, gone=None):
    own = saved.get("machine_id")
    before = copy.deepcopy(saved.get("layout") or {})
    if not ways.refresh_displays(saved, own_displays, now=now):
        return False, []
    known = held.get("layout", {}).get(own, {})
    paths = screen_sets.carry_locks(saved, known.get("displays") if isinstance(known, dict) else None,
                                    saved["layout"][own]["displays"], now)
    screen_sets.rearrange(saved, before, _shelf(saved, gone), held.get("layout"),
                          _crossing(saved, platform, capable=capable, live=live, gone=gone, now=now), now)
    return True, paths


def drop(settings, tiles, moved, *, platform, capable, live, gone, now, snap_radius):
    """Validate and snap a map drop, keeping shelved tiles aside."""
    saved = _initial(settings, capable)
    shelf = _shelf(saved, gone)
    if moved in shelf or not isinstance(tiles, dict):
        return _outcome(settings, accepted=False)
    held = saved["layout"]
    active = copy.deepcopy({peer: tile for peer, tile in tiles.items() if peer not in shelf})
    before, after = held.get(moved, {}), active.get(moved, {})
    display_edit = (isinstance(before, dict) and isinstance(after, dict)
                    and before.get("display_offsets", {}) != after.get("display_offsets", {})
                    and all(before.get(key) == after.get(key) for key in ("x", "y", "w", "h", "displays")))
    result = ways.compile_layout(saved, active, moved=moved, platform=platform,
                                capable=capable, live=live, gone=gone, now=now)
    if display_edit:
        if not result["accepted"]:
            return _outcome(settings, result=result, accepted=False)
        changed_displays = {key for key in after.get("displays", {})
                            if before.get("display_offsets", {}).get(key, {"x": 0, "y": 0})
                            != after.get("display_offsets", {}).get(key, {"x": 0, "y": 0})}
        surfaces = [(peer, frame) for peer, tile in active.items() for frame in ways._display_frames(tile, strict=peer == moved)]
        if any(ways._overlaps(frame, other, ways.DISPLAY_CONTACT_TOLERANCE)
               for peer, frame in surfaces if peer == moved and frame["display"] in changed_displays
               for other_peer, other in surfaces
               if (other_peer, other["display"]) != (peer, frame["display"])):
            return _outcome(settings, result=result, accepted=False)
    if not result["accepted"]:
        snap = result.get("snap", {}).get(moved)
        if snap is None or snap == active.get(moved):
            return _outcome(settings, result=result, accepted=False)
        active[moved] = {**active[moved], **snap}
        result = ways.compile_layout(saved, active, moved=moved, platform=platform,
                                    capable=capable, live=live, gone=gone, now=now)
        if not result["accepted"]:
            return _outcome(settings, result=result, accepted=False)
    if moved in active and moved != saved.get("machine_id") and not display_edit:
        original = active[moved]
        others = {peer: tile for peer, tile in active.items() if peer != moved}
        snap = ways.snap_position(original, saved["machine_id"], others, radius=snap_radius)
        if ways.within_snap_radius(original, snap, saved["machine_id"], others, snap_radius):
            candidate = {**active, moved: {**original, **snap}}
            retry = ways.compile_layout(saved, candidate, moved=moved, platform=platform,
                                        capable=capable, live=live, gone=gone, now=now)
            if retry["accepted"]:
                active, result = candidate, retry
    saved["layout"] = {**{peer: copy.deepcopy(tile) for peer, tile in held.items() if peer in shelf},
                       **active}
    _stamp(saved, now)
    entry = ways._entry(saved, moved)
    own = saved["layout"].get(saved.get("machine_id"))
    if entry is not None and moved not in capable and own is not None and moved in saved["layout"]:
        # An old peer (no `layout`) crosses by its side, not the picture: a drop is how the map sets it,
        # and the side check below sends it the arrangement.
        contact = ways._rect_contact(own, saved["layout"][moved])
        if contact and contact[0] in ways.EDGES and contact[0] != entry.get("side"):
            entry.update(side=contact[0], side_set_at=settings_sync.next_stamp(entry.get("side_set_at"), now),
                         side_by=saved.get("machine_id", ""))
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved, sides=True), send_picture=True)


def edit_ways(settings, peer, *, platform, edge=None, thirds=None, edges=None, corners=None,
              corner=None, corner_at=None, notch=None, notch_return=None, live, gone, now, capable=()):
    """Update only specified choices; an empty third selection keeps the last choice."""
    saved = _initial(settings, capable)
    entry = ways._entry(saved, peer)
    if entry is None:
        raise KeyError(peer)
    if not ways._zoned(entry):
        raise ValueError("a phone cannot have ways")
    intent = entry["ways"]
    held = (list(intent["thirds"]), list(intent["edges"]))
    for key, value in (("edge", edge), ("corner", corner), ("notch", notch)):
        if value is not None and (key != "notch" or platform == "mac"):
            intent[key] = bool(value)
    if notch_return is not None and platform == "mac":
        entry["notch_return"] = bool(notch_return)
    if notch and platform == "mac":
        # One machine has the notch: ticking it here unticks it everywhere else.
        for other in saved.get("peers", []):
            if ways._zoned(other) and other["id"] != peer:
                other["ways"]["notch"] = False
    if thirds is not None:
        picked = [part for part in ways.PARTS if part in thirds]
        if picked:
            intent["thirds"] = picked
    if edges is not None:
        intent["edges"] = [side for side in ways.EDGES if isinstance(edges, list) and side in edges]
    if (list(intent["thirds"]), list(intent["edges"])) != held:
        # Picking other thirds or sides replaces a drawn crossing, as drawing replaced them. An app
        # that sends the thirds with every Edge write sends them unchanged, which keeps it.
        entry.pop("drawn", None)
    if corners is not None:
        picked = [value for value in ways.CORNERS if isinstance(corners, list) and value in corners
                  and ways.corner_holder(saved, value, exclude=peer) is None]
        intent["corners"] = picked
        intent["corner"] = bool(picked)
        if picked:
            intent["corner_at"] = picked[0]
    if corners is None and (corner is not None or corner_at in ways.CORNERS):
        # 1.5.2's one-corner form: a held corner is refused without a write, keeping the one held.
        wanted = corner_at if corner_at in ways.CORNERS else intent["corner_at"]
        enabled = intent["corner"] if corner is None else bool(corner)
        if enabled and ways.corner_holder(saved, wanted, exclude=peer) is not None:
            return _outcome(settings, accepted=False)
        intent.update(corner_at=wanted, corners=[wanted] if enabled else [], corner=enabled)
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved))


def draw(settings, peer, drawing, *, platform, live, gone, now, capable=()):
    """Keep a crossing drawn on this machine's screen (core.drawn) as the way to `peer`, replacing
    any drawing before it, and turn Edge on; None clears it, giving back the page's own ways. A
    drawing is this machine's alone: it is never part of the shared ways or any message."""
    saved = _initial(settings, capable)
    entry = ways._entry(saved, peer)
    if entry is None:
        raise KeyError(peer)
    if not ways._zoned(entry):
        raise ValueError("a phone cannot have ways")
    if drawing is None:
        entry.pop("drawn", None)
    else:
        read = drawn.read(drawing)
        if read is None:
            raise ValueError("not a drawn crossing")
        entry["drawn"] = read
        entry["ways"]["edge"] = True
        # The newest drawing wins: another machine's drawing gives up the stretches this one crosses.
        for other in saved.get("peers", []):
            held = drawn.read(other.get("drawn")) if other is not entry else None
            if held is None or held["display"] != read["display"]:
                continue
            path = [{"side": piece["side"], "span": span} for piece in held["path"]
                    for span in drawn.cut(piece["span"], [new["span"] for new in read["path"]
                                                          if new["side"] == piece["side"]])]
            if path:
                other["drawn"] = dict(held, path=path[:drawn.MAX_PIECES])
            else:
                other.pop("drawn")
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved))


def receive_picture(settings, state, *, source, platform, capable, live, gone, own_displays, now):
    """Take newer positions, retaining omitted displays and correcting only this owner's geometry."""
    if not settings_sync.layout_arrived(state, settings.get("layout_set_at"), settings.get("layout_by", "")):
        return _outcome(settings)
    # A missing tile is placed against the arriving picture (retain_held_peer_tiles), not this one.
    saved = _initial(settings, fill=False)
    layout = ways.retain_held_peer_tiles(saved, state["tiles"], saved["layout"])
    for peer, tile in layout.items():
        held = saved["layout"].get(peer, {})
        if "displays" in held and "displays" not in tile:
            tile["displays"] = copy.deepcopy(held["displays"])
            if "display_offsets" in tile:
                tile["display_offsets"] = {key: offset for key, offset in tile["display_offsets"].items()
                                           if key in tile["displays"]}
        from core.physical_displays import valid_picture
        if ("display_picture" not in tile and isinstance(tile.get("displays"), dict)
                and valid_picture(held.get("display_picture"), tile["displays"])):
            tile["display_picture"] = copy.deepcopy(held["display_picture"])
    own = saved.get("machine_id")
    followed = screen_sets.followed(saved, saved["layout"], layout, now, state["set_at"], state["by"])
    saved.update(layout=layout, layout_set_at=state["set_at"], layout_by=state["by"])
    corrected, paths = _own_screens(saved, own_displays, now, settings, platform,
                                    capable=capable, live=live, gone=gone)
    if followed and not corrected and screen_sets.restored(saved, _shelf(saved, gone)):
        _stamp(saved, now)
        corrected = True
    # A picture that has no tile for this machine is one relayed from a machine that does not know
    # it (A-B-C with A and C unpaired). Restamping against it would make each end answer the
    # other's picture for ever; link_up and paired already tell a new peer about this machine.
    if (own_displays and not corrected and own in state["tiles"]
            and any(state["tiles"][own].get(key) != saved["layout"][own].get(key)
                    for key in ("displays", "display_picture"))):
        _stamp(saved, now)
        corrected = True
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    if not result["accepted"]:
        return _outcome(settings)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved),
                    send_picture=corrected, forward_picture=True, send_desk=paths)


def receive_arrangement(settings, peer, read, *, platform, capable, live, gone, now):
    """Picture peers supply return-way status only; old peers settle a side by its stamp."""
    saved = copy.deepcopy(settings)
    entry = ways._entry(saved, peer)
    author = read.get("by")
    edge = read.get("edge")
    stamp = read.get("set_at")
    if (entry is None or not ways._zoned(entry) or edge not in ways.EDGES
            or not isinstance(author, bytes) or len(author) != 16 or not any(author)
            or type(stamp) is not int or not 0 <= stamp <= settings_sync.MAX_STAMP
            or stamp > now + settings_sync.DAY):
        return _outcome(settings)
    back = read.get("way_back")
    if isinstance(back, bool):
        entry["way_back"] = back
        holder = read.get("way_back_by")
        if (back is False and isinstance(holder, bytes) and len(holder) == 16 and any(holder)
                and holder != protocol.read_id(settings.get("machine_id"))):
            entry["way_back_by"] = protocol.id_text(holder)
        else:
            entry.pop("way_back_by", None)
    if peer in capable:
        return _outcome(settings, saved)
    held = (int(entry.get("side_set_at") or 0), protocol.read_id(entry.get("side_by")) or b"")
    newer = (stamp, author) > held
    if newer:
        entry.update(side=return_edge.OPPOSITE[edge], side_set_at=stamp, side_by=protocol.id_text(author))
        saved = _initial(saved, capable)
        saved["layout"].setdefault(peer, dict(x=0, y=0, w=160, h=100))
        own_id = saved["machine_id"]
        placed = ways.place_beside(saved["layout"], own_id, peer, entry["side"])
        contact = ways._rect_contact(saved["layout"][own_id], placed)
        # A side another machine already holds is shared, as derive_layout shares it, not cornered.
        shared = {} if contact and contact[0] == entry["side"] else ways.share_side(
            saved["layout"], own_id, peer, entry["side"], _shelf(saved, gone))
        saved["layout"].update(shared or {peer: placed})
        if saved["layout"] != settings.get("layout"):
            _stamp(saved, now)
        result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
        saved = result["settings"]
    else:
        result = None
    changed = saved != settings
    return _outcome(settings, saved, result, tell=[*_tells(settings, saved), peer] if changed else [],
                    send_picture=newer and saved.get("layout") != settings.get("layout"))


def link_up(settings, peer, *, platform, own_displays, now, capable=()):
    saved = _initial(settings, capable)
    _changed, paths = _own_screens(saved, own_displays, now, settings, platform, capable=capable)
    result = _compile(saved, platform, capable=capable, now=now)
    saved = result["settings"]
    entry = ways._entry(saved, peer) or {}
    return _outcome(settings, saved, result, tell=[peer] if entry.get("side") in ways.EDGES else [],
                    send_picture=True, send_desk=paths)


def leave_out(settings, peer, *, platform, live=None, gone=None, now=None, capable=()):
    saved = _initial(settings, capable)
    entry = ways._entry(saved, peer)
    if entry is None:
        raise KeyError(peer)
    entry["left_out"] = True
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved))


def put_back(settings, peer, *, platform, live=None, gone=None, now=None, capable=()):
    saved = _initial(settings, capable)
    entry = ways._entry(saved, peer)
    if entry is None:
        raise KeyError(peer)
    entry.pop("left_out", None)
    # Its kept tile may sit where an active machine was placed while it was shelved: it moves, not them.
    tile, own = saved["layout"].get(peer), saved.get("machine_id")
    shelf = _shelf(saved, gone)
    others = {key: value for key, value in saved["layout"].items() if key != peer and key not in shelf}
    moved = False
    if (isinstance(tile, dict) and peer not in shelf and own in others
            and any(ways._overlaps(tile, other) for other in others.values())):
        side = entry.get("side") if entry.get("side") in ways.EDGES else ""
        shared = ways.share_side(saved["layout"], own, peer, side, shelf) if side else {}
        saved["layout"].update(shared or {peer: {**tile, **ways.snap_position(tile, own, others, radius=math.inf)}})
        moved = saved["layout"] != settings.get("layout")
        if moved:
            # Sent, or the next picture from another machine puts it back on top of the active one.
            _stamp(saved, time.time() if now is None else now)
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved), send_picture=moved)


def repair_overlap(settings, *, platform, live, gone, now, capable=()):
    """Recompute the repair from the latest settings, then commit it as a map move."""
    layout = {peer: tile for peer, tile in ways.derive_layout(settings, gap=0).items()
              if peer not in _shelf(settings, gone)}
    repair = ways.overlap_snap(layout, settings.get("machine_id"))
    if repair is None:
        return _outcome(settings)
    moved, tile = repair
    return drop(settings, {**layout, moved: tile}, moved, platform=platform, live=live,
                gone=gone, now=now, capable=capable, snap_radius=0)


def displays_changed(settings, *, platform, own_displays, now, capable=()):
    saved = _initial(settings, capable)
    changed, paths = _own_screens(saved, own_displays, now, settings, platform, capable=capable)
    result = _compile(saved, platform, capable=capable, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved), send_picture=changed,
                    send_desk=paths)


def _size_routes(settings):
    # Crossing spans may scale with the picture. The screens, sides and enabled routes must stay.
    return {
        (zone.get("peer"), zone.get("display"), zone.get("side"), zone.get("target_display"),
         zone.get("target_side"), "edge" if zone.get("kind") in ("edge", "part") else zone.get("kind"),
         zone.get("corner"), zone.get("wrap"), zone.get("drawn"))
        for zone in settings.get("zones", ())
    }


def set_screen_landing(settings, display, mode, *, platform=None, now=None):
    from core import screen_options

    own = settings.get("machine_id")
    screens = settings.get("layout", {}).get(own, {}).get("displays", {})
    if display not in screens or mode not in dict(screen_options.LANDING_CHOICES):
        return _outcome(settings, accepted=False)
    saved = copy.deepcopy(settings)
    choices = {key: value for key, value in screen_options.normalise_landing(
        saved.get(screen_options.LANDING)).items() if key in screens}
    if mode:
        choices[display] = mode
    else:
        choices.pop(display, None)
    saved[screen_options.LANDING] = choices
    return _outcome(settings, saved)


def set_crossing_resistance(settings, same=None, selected=(), distance=None, *, platform=None, now=None):
    from core import crossing_resistance
    saved = copy.deepcopy(settings)
    stored = crossing_resistance.normalise(saved.get(crossing_resistance.KEY))
    if type(same) is bool:
        stored["same"] = same
    if distance is not None:
        if not crossing_resistance._valid_distance(distance) or stored["same"]:
            return _outcome(settings, accepted=False)
        valid = {key for key, _screen, _contact in crossing_resistance.seams(
            ways.derive_layout(saved, gap=0), saved.get("machine_id"), _shelf(saved))}
        selected = valid.intersection(selected)
        if not selected or len(stored["distances"].keys() | selected) > crossing_resistance.LIMIT:
            return _outcome(settings, accepted=False)
        for key in selected:
            stored["distances"][key] = distance
    saved[crossing_resistance.KEY] = crossing_resistance.normalise(stored)
    return _outcome(settings, saved)


def set_screen_resolution(settings, machine, display, pixels, *, platform, live, gone, now, capable=()):
    """Change a screen's resolution on the map, re-placing it if needed to keep crossings and avoid overlaps."""
    from core import screen_sizes

    saved = _initial(settings, capable, fill=False)
    shelf = _shelf(saved, gone)
    tile = saved["layout"].get(machine)
    if tile is None or machine in shelf:
        return _outcome(settings, accepted=False, reason="size_arrangement")
    auto = pixels is None
    frame = next((item for item in ways._display_frames(tile) if item["display"] == display), None)
    detected = screen_sizes.detected(tile, display)
    if auto:
        pixels = detected
        if frame is None or not screen_sizes.valid_pixels(pixels):
            return _outcome(settings, accepted=False, reason="invalid_resolution")
    else:
        if frame is None:
            return _outcome(settings, accepted=False, reason="invalid_resolution")
        problem = screen_sizes.validate_custom_pixels(pixels, detected)
        if problem:
            return _outcome(settings, accepted=False, reason=problem)

    own_id = saved.get("machine_id")
    other_entries = [(peer, other) for peer, item in saved["layout"].items() if peer not in shelf
                     for other in ways._display_frames(item) if peer != machine or other["display"] != display]
    others = [other for _peer, other in other_entries]

    def contact(a, b):
        found = ways._rect_contact(a, b, ways.DISPLAY_CONTACT_TOLERANCE)
        return found[:2] if found and found[0] == "corner" else found[:1] if found else ()

    linked = [contact(frame, other) for other in others]
    anchored = {side for relation in linked for side in (
        relation[1].split("_") if relation and relation[0] == "corner" else relation)}
    own_tile = saved["layout"].get(own_id, tile)
    scale = screen_sizes.pixel_scale(own_tile, ways._display_frames(own_tile))
    width, height, _scale = screen_sizes.scaled_dimensions(tile, frame, display, pixels, desk_scale=scale)
    shrinking = width <= frame["w"] + 1e-6 and height <= frame["h"] + 1e-6
    restoring_detected = auto or (detected is not None and tuple(pixels) == tuple(detected))

    def routes(configuration):
        # Crossing spans may scale with screen size; the connected screens, sides and corners must stay.
        return {(z.get("peer"), z.get("display"), z.get("target_display"), z.get("side"),
                 "edge" if z.get("kind") in ("edge", "part") else z.get("kind"),
                 z.get("corner"))
                for z in configuration.get("zones", [])}

    def other_routes(configuration):
        return {route for route in routes(configuration)
                if (machine != own_id and route[0] != machine)
                or (machine == own_id and route[1] != display)}

    baseline = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    baseline_routes = routes(baseline["settings"]) if baseline["accepted"] else None
    baseline_other_routes = other_routes(baseline["settings"]) if baseline["accepted"] else None
    baseline_advanced = profiles.advanced_edges_on(settings)

    single_display = len(tile.get("displays", {})) <= 1
    positions = screen_sizes.candidate_positions(
        frame, width, height, anchored, others, linked, single_display=single_display)

    candidates = []
    for index, position in enumerate(positions):
        resized = screen_sizes.resized(
            tile, frame, display, pixels, anchored, auto=auto, desk_scale=scale,
            position=None if index == 0 else position)
        if not ways._valid_tile_displays(resized):
            continue
        updated = next(item for item in ways._display_frames(resized) if item["display"] == display)
        candidates.append((index, resized, updated))

    if not candidates:
        return _outcome(settings, accepted=False, reason="invalid_resolution")

    compiled_cache = {}

    def compile_candidate(index, resized):
        if index in compiled_cache:
            return compiled_cache[index]
        if resized == tile:
            out = _outcome(settings)
            compiled_cache[index] = out
            return out
        attempt = copy.deepcopy(saved)
        attempt["layout"][machine] = resized
        _stamp(attempt, now)
        result = _compile(attempt, platform, capable=capable, live=live, gone=gone, now=now)
        compiled_cache[index] = result
        return result

    def accept_compiled(result):
        if "changed" in result:
            return result
        return _outcome(settings, result["settings"], result, tell=_tells(settings, result["settings"]),
                        send_picture=True)

    def no_overlap(updated):
        return not any(ways._overlaps(updated, other, ways.DISPLAY_CONTACT_TOLERANCE) for other in others)

    def overlaps_ok(index, updated):
        if no_overlap(updated):
            return True
        if index == 0:
            return not any(screen_sizes.overlaps_increased(frame, updated, other) for other in others)
        return False

    def same_machine_contacts_ok(updated):
        return all(relation == contact(updated, other)
                   for relation, (peer, other) in zip(linked, other_entries) if peer == machine)

    def all_contacts_ok(updated):
        return all(relation == contact(updated, other) for relation, other in zip(linked, others))

    def crossing_contacts_ok(updated):
        return all(relation == contact(updated, other)
                   for relation, (peer, other) in zip(linked, other_entries)
                   if relation and (peer == own_id or machine == own_id))

    def compiled_ok(result, *, require_routes=True, require_other_routes=True):
        if "changed" in result:
            return True
        if (not baseline["accepted"] or not result["accepted"]
                or profiles.advanced_edges_on(result["settings"]) != baseline_advanced):
            return False
        if require_routes and routes(result["settings"]) != baseline_routes:
            return False
        if require_other_routes and other_routes(result["settings"]) != baseline_other_routes:
            return False
        return True

    # Tier 1: strict — prefer overlap-free placement keeping every existing contact and all crossings.
    for require_clear in (True, False):
        for index, resized, updated in candidates:
            if require_clear and not no_overlap(updated):
                continue
            if not require_clear and not overlaps_ok(index, updated):
                continue
            if not all_contacts_ok(updated):
                continue
            result = compile_candidate(index, resized)
            if compiled_ok(result, require_routes=True):
                return accept_compiled(result)

    # Tier 2: shrinking or returning to detected size — allow dropping incidental peer-to-peer
    # contacts while keeping same-machine seams, avoiding overlaps, and preserving all crossings.
    if shrinking or restoring_detected:
        for index, resized, updated in candidates:
            if not overlaps_ok(index, updated) or not same_machine_contacts_ok(updated):
                continue
            result = compile_candidate(index, resized)
            if compiled_ok(result, require_routes=True):
                return accept_compiled(result)

    # Tier 3: shrinking or returning to detected size when a small screen stays flush on its
    # crossing edge with no overlap, even if its shorter span falls below a third threshold.
    if shrinking or restoring_detected:
        for index, resized, updated in candidates:
            if (not overlaps_ok(index, updated) or not same_machine_contacts_ok(updated)
                    or not crossing_contacts_ok(updated)):
                continue
            result = compile_candidate(index, resized)
            if compiled_ok(result, require_routes=False, require_other_routes=True):
                return accept_compiled(result)

    # Auto rescue: Auto must always restore the detected size and a valid non-overlapping placement.
    if auto:
        attempt = copy.deepcopy(saved)
        resized = screen_sizes.resized(tile, frame, display, pixels, anchored, auto=True, desk_scale=scale)
        if ways._valid_tile_displays(resized):
            attempt["layout"][machine] = resized
            active = {peer: item for peer, item in attempt["layout"].items() if peer not in shelf}
            if single_display and machine != own_id:
                others_layout = {peer: item for peer, item in active.items() if peer != machine}
                if any(ways._overlaps(resized, other_frame, ways.DISPLAY_CONTACT_TOLERANCE)
                       for item in others_layout.values() for other_frame in ways._display_frames(item)):
                    snapped = ways.snap_position(resized, own_id, others_layout, radius=math.inf)
                    attempt["layout"][machine] = {**resized, **snapped}
            elif not single_display and machine != own_id:
                snapped = ways.snap_display(active, machine, display, radius=math.inf)
                if ways._valid_tile_displays(snapped):
                    attempt["layout"][machine] = snapped
                    active[machine] = snapped
                others_layout = {peer: item for peer, item in active.items() if peer != machine}
                if any(ways._overlaps(my_f, other_f, ways.DISPLAY_CONTACT_TOLERANCE)
                       for my_f in ways._display_frames(attempt["layout"][machine])
                       for item in others_layout.values() for other_f in ways._display_frames(item)):
                    snapped_tile = ways.snap_position(attempt["layout"][machine], own_id, others_layout, radius=math.inf)
                    attempt["layout"][machine] = {**attempt["layout"][machine], **snapped_tile}
            else:
                if not single_display:
                    own_frames = ways._display_frames(attempt["layout"][own_id], strict=True)
                    if any(ways._overlaps(own_frames[i], own_frames[j], ways.DISPLAY_CONTACT_TOLERANCE)
                           for i in range(len(own_frames)) for j in range(i + 1, len(own_frames))):
                        snapped = ways.snap_display(active, own_id, display, radius=math.inf)
                        if ways._valid_tile_displays(snapped):
                            attempt["layout"][own_id] = snapped
                            active[own_id] = snapped
                for peer, item in list(active.items()):
                    if peer == own_id:
                        continue
                    if any(ways._overlaps(own_f, peer_f, ways.DISPLAY_CONTACT_TOLERANCE)
                           for own_f in ways._display_frames(attempt["layout"][own_id])
                           for peer_f in ways._display_frames(item)):
                        others_layout = {k: v for k, v in attempt["layout"].items() if k not in shelf and k != peer}
                        snapped = ways.snap_position(item, own_id, others_layout, radius=math.inf)
                        attempt["layout"][peer] = {**item, **snapped}
            _stamp(attempt, now)
            result = _compile(attempt, platform, capable=capable, live=live, gone=gone, now=now)
            if result["accepted"]:
                return accept_compiled(result)

    return _outcome(settings, accepted=False, reason="size_arrangement")


def match_real_sizes(settings, *, platform, live, gone, now, capable=()):
    out = _match_sizes(settings, True, platform=platform, live=live, gone=gone, now=now, capable=capable)
    if out["accepted"] or not out["sizes"]["by_resolution"]:
        return out
    known = _match_sizes(settings, False, platform=platform, live=live, gone=gone, now=now, capable=capable)
    return known if known["accepted"] else out


def _match_sizes(settings, by_resolution, *, platform, live, gone, now, capable=()):
    from core import physical_displays

    saved = _initial(settings, capable, fill=False)
    shelf = _shelf(saved, gone)
    active = {key: tile for key, tile in saved["layout"].items() if key not in shelf}
    report = physical_displays.size_report(active, by_resolution=by_resolution)

    def finish(outcome):
        outcome["sizes"] = report
        return outcome

    sized, unknown = physical_displays.match_real_sizes(active, saved["machine_id"], by_resolution=by_resolution)
    if not ways.preserves_screen_placement(active, sized):
        if ways.screens_overlap(active):
            return finish(_outcome(settings, accepted=False, reason="size_overlap"))
        sized = screen_sets.fit_sizes(active, sized, saved["machine_id"])
        if ways.screens_overlap(sized):
            return finish(_outcome(settings, accepted=False, reason="size_overlap"))
    layout = {**saved["layout"], **sized}
    if layout == saved["layout"]:
        return finish(_outcome(settings, reason="unknown_sizes" if unknown else ""))
    baseline = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    saved["layout"] = layout
    _stamp(saved, now)
    result = _compile(saved, platform, capable=capable, live=live, gone=gone, now=now)
    if (not result["accepted"] or not baseline["accepted"]
            or _size_routes(result["settings"]) != _size_routes(baseline["settings"])
            or profiles.advanced_edges_on(result["settings"]) != profiles.advanced_edges_on(settings)):
        return finish(_outcome(settings, accepted=False, reason="size_arrangement"))
    return finish(_outcome(settings, result["settings"], result, tell=_tells(settings, result["settings"]),
                           send_picture=True, reason="unknown_sizes" if unknown else ""))


def paired(settings, *, platform, own_displays, now, capable=()):
    saved = _initial(settings, capable)
    desktops = [p for p in saved.get("peers", []) if ways._zoned(p)]
    if platform == "mac" and len(desktops) == 1 and not settings.get("layout"):
        peer = desktops[0]["id"]
        saved["layout"][peer] = ways.place_beside(saved["layout"], saved["machine_id"], peer, "right")
    _changed, paths = _own_screens(saved, own_displays, now, settings, platform, capable=capable)
    result = _compile(saved, platform, capable=capable, now=now)
    saved = result["settings"]
    return _outcome(settings, saved, result, tell=_tells(settings, saved, sides=True), send_picture=True,
                    send_desk=paths)


def migrate(settings, platform, *, capable=()):
    """Read legacy zone choices once, then discard their historical marks by compiling."""
    saved = _initial(settings, capable)
    result = _compile(saved, platform, capable=capable)
    return _outcome(settings, result["settings"], result)


def _platform(settings, supplied=None):
    if supplied in ("mac", "pc", "windows", "linux"):
        return supplied
    own = settings.get("machine_id", "")
    state = settings.get("crossing_desk", {}).get("status", {}).get(own, {})
    value = state.get("value", {}) if isinstance(state, dict) else {}
    platform = value.get("platform") if isinstance(value, dict) else None
    return platform if platform in ("mac", "pc", "windows", "linux") else "windows"


def _stamp_follow(before, outcome, now=None):
    from core import crossing_follow

    saved = outcome["settings"]
    if outcome.get("accepted", True) and crossing_follow.snapshot(before) != crossing_follow.snapshot(saved):
        saved["design_set_at"] = settings_sync.next_stamp(
            max(before.get("design_set_at", 0), saved.get("design_set_at", 0)), time.time() if now is None else now)
        saved["design_by"] = saved.get("machine_id", "")
        outcome["changed"] = True
        outcome["send_design"] = True
    return outcome


def _profile_event(function):
    """Reconcile profile-aware events at their shared boundary, including no-op events."""
    @functools.wraps(function)
    def wrapped(settings, *args, **kwargs):
        if (not isinstance(settings, dict) or "crossing_own" not in settings
                or settings.get("_crossing_profiles_upgrade_pending") is True):
            return _stamp_follow(settings, function(settings, *args, **kwargs), kwargs.get("now"))
        supplied_platform = kwargs.get("platform")
        if supplied_platform is None and function.__name__ == "migrate" and args:
            supplied_platform = args[0]
        platform = _platform(settings, supplied_platform)
        capable = kwargs.get("capable", ())
        live, gone, now = kwargs.get("live"), kwargs.get("gone"), kwargs.get("now")
        app = settings.get("crossing_desk", {}).get("status", {}).get(
            settings.get("machine_id"), {}).get("value", {}).get("app", profiles.APP_VERSION)
        original = settings
        # Settings reconcile would leave as they are go to the event uncopied: no event writes to its
        # argument (each copies first, as the unreconciled path above already relies on), so the
        # caller's settings stay untouched either way.
        if profiles.reconciled(settings, platform=platform, app=app):
            prepared, before_paths = settings, []
        else:
            prepared, before_paths = profiles.reconcile(settings, platform=platform,
                                                          capable=capable, live=live,
                                                          gone=gone, now=now, app=app)
        out = function(prepared, *args, **kwargs)
        if not out.get("accepted", True):
            out["settings"] = copy.deepcopy(original)
            out["changed"] = False
            out["send_desk"] = []
            out["tell"] = []
            out["send_picture"] = False
            out["forward_picture"] = False
            out["forward"] = {}
            out["answer"] = {}
            return out
        saved, after_paths = out["settings"], []
        # Forwarded duplicates and stale-register replies leave the prepared settings
        # untouched. Projecting them again multiplies the work of every mesh relay.
        if saved != prepared and (saved.get("zones") != prepared.get("zones")
                                  or not profiles.reconciled(saved, platform=platform, app=app)):
            saved, after_paths = profiles.reconcile(saved, platform=platform,
                                                     capable=capable, live=live,
                                                     gone=gone, now=now, app=app)
        if profiles.desk_size(saved) > profiles.MAX_DESK_BYTES:
            out["settings"] = copy.deepcopy(original)
            out["changed"] = False
            out["accepted"] = False
            out["reason"] = "desk_full"
            out["send_desk"] = []
            out["tell"] = []
            out["send_picture"] = False
            out["forward_picture"] = False
            out["forward"] = {}
            out["answer"] = {}
            return out
        selected = profiles.active_id(saved) != profiles.active_id(prepared)
        if selected or profiles._preference_profiles(saved) != profiles._preference_profiles(prepared):
            profiles.refresh_preferences(saved, previous=prepared)
        if selected and function is _switch_profile:
            out["send_design"] = profile_preferences.stamp_switch(prepared, saved, platform=platform, now=now)
        paths = [*before_paths, *out.get("send_desk", []), *after_paths]
        out["settings"] = saved
        out["changed"] = saved != original
        out["send_preferences"] = selected
        out["send_desk"] = list(dict.fromkeys(paths))
        if out["changed"]:
            out["tell"] = list(dict.fromkeys([*out.get("tell", []), *_tells(original, saved)]))
        return _stamp_follow(original, out, now)
    return wrapped


def _register_value(register, default=None):
    return register.get("value", default) if isinstance(register, dict) else default


def _desk(settings):
    return settings["crossing_desk"]


def _own(settings):
    return settings["crossing_own"]


def _active(settings):
    return _register_value(_desk(settings).get("active"), profiles.DESK_ID)


def _profile_stamp(settings, held=None, now=None, floor=0):
    own = settings.get("machine_id", "")
    current = int(held.get("set_at", 0)) if isinstance(held, dict) else 0
    return max(int(time.time() if now is None else now), current + 1, floor), own


def _desk_size(settings):
    return profiles.desk_size(settings)


def set_same_ways(settings, enabled, *, platform=None, now=None, capable=(), live=None, gone=None):
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    held = desk.get("on", {})
    if _register_value(held) is bool(enabled):
        return _outcome(settings)
    before = copy.deepcopy(desk)
    desk["on"] = profiles.register(bool(enabled), now, saved.get("machine_id", ""), held=held)
    paths = list(profiles.apply_transitions(saved, before, now))
    return _outcome(settings, saved, send_desk=[("on",), *paths])


def set_own_ways(settings, use_own, *, platform=None, now=None, capable=(), live=None, gone=None):
    saved = copy.deepcopy(settings)
    own = _own(saved)
    own["use_own"] = False
    if not use_own or not profiles.same_ways_on(saved):
        return _outcome(settings, saved)
    machine = saved.get("machine_id", "")
    profile_id = _active(saved)
    path = profiles.put_row(saved, profile_id, machine, own.get("row", {}), now,
                            why="replaced_by", by=machine)
    return _outcome(settings, saved, send_desk=[path])


def share_mine(settings, *, platform=None, now=None):
    if not profiles.same_ways_on(settings):
        return _outcome(settings, accepted=False, reason="sync_off")
    saved = copy.deepcopy(settings)
    pid, own = _active(saved), saved.get("machine_id", "")
    legacy = _own(saved)
    legacy["use_own"] = False
    path = profiles.put_row(saved, pid, own, legacy.get("row", {}), now,
                            why="replaced_by", by=own)
    return _outcome(settings, saved, send_desk=[path])


def _edit_choice_row(row, peer, *, edge=None, thirds=None, edges=None, corners=None,
                     corner=None, corner_at=None, notch=None, notch_return=None,
                     platform="mac"):
    row = profiles.canonical_row(row)
    ways_row = row.setdefault(peer, {"ways": ways._read_intent({"peers": []}, peer),
                                    "notch_return": True})
    intent = ways_row["ways"]
    for key, value in (("edge", edge), ("corner", corner), ("notch", notch)):
        if value is not None and (key != "notch" or platform == "mac"):
            intent[key] = bool(value)
    if notch_return is not None and platform == "mac":
        ways_row["notch_return"] = bool(notch_return)
    if notch and platform == "mac":
        for other, entry in row.items():
            if other != peer:
                entry["ways"]["notch"] = False
    if thirds is not None:
        picked = [part for part in ways.PARTS if part in thirds]
        if picked:
            intent["thirds"] = picked
    if edges is not None:
        intent["edges"] = [side for side in ways.EDGES if isinstance(edges, list) and side in edges]
    holders = {corner for ident, entry in row.items() if ident != peer
               for corner in entry["ways"].get("corners", [])}
    if corners is not None:
        picked = [value for value in ways.CORNERS if isinstance(corners, list) and value in corners
                  and value not in holders]
        intent["corners"] = picked
        intent["corner"] = bool(picked)
        if picked:
            intent["corner_at"] = picked[0]
    elif corner is not None or corner_at in ways.CORNERS:
        wanted = corner_at if corner_at in ways.CORNERS else intent["corner_at"]
        enabled = intent["corner"] if corner is None else bool(corner)
        if enabled and wanted in holders:
            return row, False
        intent.update(corner_at=wanted, corners=[wanted] if enabled else [], corner=enabled)
    return profiles.canonical_row(row), True


def edit_other(settings, machine, peer, *, platform=None, now=None, edge=None, thirds=None,
               edges=None, corners=None, corner=None, corner_at=None, notch=None,
               notch_return=None):
    saved = copy.deepcopy(settings)
    own = saved.get("machine_id", "")
    if machine == own:
        raise ValueError("edit_other requires another machine")
    if not profiles.same_ways_on(saved):
        return _outcome(settings, accepted=False, reason="sync_off")
    if protocol.read_id(machine) is None or protocol.read_id(peer) is None:
        return _outcome(settings, accepted=False, reason="invalid_machine")
    pid = _active(saved)
    target = _desk(saved).get("profiles", {}).get(pid)
    if not isinstance(target, dict):
        return _outcome(settings, accepted=False, reason="profile_missing")
    current = target.get("rows", {}).get(machine, {"value": {}})
    current_row = profiles.canonical_row(current.get("value", {}))
    if peer not in current_row and len(current_row) >= 32:
        return _outcome(settings, accepted=False, reason="row_full")
    # Its own status says, else what pairing recorded, so a Mac's notch can be set before it reports.
    target_platform = "mac" if profiles.view_platform(saved, machine) == "mac" else "windows"
    updated, accepted = _edit_choice_row(
        current_row, peer, edge=edge, thirds=thirds, edges=edges,
        corners=corners, corner=corner, corner_at=corner_at, notch=notch,
        notch_return=notch_return, platform=target_platform)
    if not accepted:
        return _outcome(settings, accepted=False)
    path = profiles.put_row(saved, pid, machine, updated, now, why="edited", by=own)
    if _desk_size(saved) > profiles.MAX_DESK_BYTES:
        return _outcome(settings, accepted=False, reason="desk_full")
    return _outcome(settings, saved, send_desk=[path])


def new_profile(settings, name, *, platform=None, now=None):
    trimmed = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(trimmed) <= 32:
        return _outcome(settings, accepted=False, reason="invalid_name")
    saved = copy.deepcopy(settings)
    desk, own, pid = _desk(saved), saved.get("machine_id", ""), _active(saved)
    profiles_map = desk.setdefault("profiles", {})
    profiles.prune_removed(saved, profiles.MAX_HELD - 1)
    live_profiles = [p for p in profiles_map if not profiles.removed(desk, p)]
    if len(live_profiles) >= profiles.MAX_PROFILES or len(profiles_map) >= profiles.MAX_HELD:
        return _outcome(settings, accepted=False, reason="desk_full")
    new_id = protocol.id_text(os.urandom(16))
    source = profiles_map[pid]
    stamp = max(int(time.time() if now is None else now),
                int(desk.get("on", {}).get("set_at", 0)) + 1)
    rows = {machine: {"set_at": stamp, "by": own,
                      "value": profiles.canonical_row(register.get("value", {}))}
            for machine, register in source.get("rows", {}).items()}
    source_home = source.get("home", {})
    source_mode = source.get("mode") or {}
    mode = profiles.register(source_mode.get("value", profiles.crossing_mode(saved, pid)), now, own,
                             held=source_mode, floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
    source_zones = profiles.profile_zone_document(source)
    zones = profiles.register(source_zones, now, own,
                              held=source.get("zones"), floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
    source_shake = source_home.get("shake", {})
    shake = profiles.register(source_shake.get("value", True), now, own, held=source_shake,
                              floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
    source_sensitivity = source_home.get("sensitivity", {})
    sensitivity = profiles.register(source_sensitivity.get("value", 100), now, own,
                                    held=source_sensitivity,
                                    floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
    profile = {"name": profiles.register(trimmed, now, own), "removed": None,
               "mode": mode, "zones": zones,
               "home": {"shake": shake, "sensitivity": sensitivity}, "rows": rows}
    profile["zone_registers"], profile["notch_registers"] = {}, {}
    zone_paths = profiles.put_zone_document(profile, new_id, source_zones, now, own,
                                             int(desk.get("on", {}).get("set_at", 0)) + 1)
    profiles.sync_legacy_zone_snapshot(profile)
    # A new profile starts from the current layout, its padlocks and custom screen names included.
    lock_paths = []
    for computer, displays in sorted(source.get("lock_registers", {}).items()):
        for display, held in sorted(displays.items()) if isinstance(displays, dict) else ():
            if isinstance(held, dict) and type(held.get("value")) is bool:
                lock_paths += profiles.put_screen_lock(profile, new_id, computer, display, held["value"],
                                                       now, own, int(desk.get("on", {}).get("set_at", 0)) + 1)
    name_paths = []
    for computer, displays in sorted(source.get("screen_name_registers", {}).items()):
        for display, held in sorted(displays.items()) if isinstance(displays, dict) else ():
            if isinstance(held, dict) and isinstance(held.get("value"), str) and held["value"]:
                name_paths += profiles.put_screen_name(profile, new_id, computer, display, held["value"],
                                                       now, own, int(desk.get("on", {}).get("set_at", 0)) + 1)
    profiles_map[new_id] = profile
    if _desk_size(saved) > profiles.MAX_DESK_BYTES:
        return _outcome(settings, accepted=False, reason="desk_full")
    paths = [("name", new_id), ("mode", new_id), ("zones", new_id), *zone_paths, *lock_paths, *name_paths,
             ("home", new_id, "shake"),
             ("home", new_id, "sensitivity"),
             *(('row', new_id, machine) for machine in rows)]
    return _outcome(settings, saved, send_desk=paths)


def rename_profile(settings, profile_id, name, *, platform=None, now=None):
    trimmed = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(trimmed) <= 32:
        return _outcome(settings, accepted=False, reason="invalid_name")
    saved = copy.deepcopy(settings)
    profile = _desk(saved).get("profiles", {}).get(profile_id)
    if not isinstance(profile, dict) or profiles.removed(_desk(saved), profile_id):
        return _outcome(settings, accepted=False, reason="profile_missing")
    profile["name"] = profiles.register(trimmed, now, saved.get("machine_id", ""),
                                        held=profile.get("name"))
    if _desk_size(saved) > profiles.MAX_DESK_BYTES:
        return _outcome(settings, accepted=False, reason="desk_full")
    return _outcome(settings, saved, send_desk=[("name", profile_id)])


def remove_profile(settings, profile_id, *, platform=None, now=None):
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    profile = desk.get("profiles", {}).get(profile_id)
    count = sum(not profiles.removed(desk, pid) for pid in desk.get("profiles", {}))
    if (not isinstance(profile, dict) or profiles.removed(desk, profile_id)
            or profile_id == _active(saved) or count <= 1):
        return _outcome(settings, accepted=False, reason="active_or_last_profile")
    stamp, own = _profile_stamp(saved, profile.get("removed"), now)
    profile["removed"] = {"set_at": stamp, "by": own}
    return _outcome(settings, saved, send_desk=[("removed", profile_id)])


@_profile_event
def remove_unpaired_peers(settings, machine, peers, *, platform=None, now=None):
    """Remove unresolved peers from one machine's active profile row, preserving its earlier row."""
    peer_ids = list(dict.fromkeys(peers)) if isinstance(peers, (list, tuple)) else []
    if (protocol.read_id(machine) is None or not peer_ids
            or any(protocol.read_id(peer) is None for peer in peer_ids)):
        return _outcome(settings, accepted=False, reason="invalid_peer")
    saved = copy.deepcopy(settings)
    own, profile_id = saved.get("machine_id", ""), _active(saved)
    status = _desk(saved).get("status", {}).get(machine, {})
    value = status.get("value", {}) if isinstance(status, dict) else {}
    profile = _desk(saved).get("profiles", {}).get(profile_id)
    row_register = profile.get("rows", {}).get(machine) if isinstance(profile, dict) else None
    if (not isinstance(row_register, dict) or not isinstance(value, dict)
            or value.get("in_force") != "desk" or value.get("profile") != profile_id
            or value.get("row") != [row_register.get("set_at"), row_register.get("by")]
            or not set(peer_ids).issubset(profiles.waiting_for_active_row(saved, machine))):
        return _outcome(settings, accepted=False, reason="profile_row_missing")
    row = profiles.canonical_row(row_register.get("value", {}))
    if any(peer not in row for peer in peer_ids):
        return _outcome(settings, accepted=False, reason="peer_not_waiting")
    for peer in peer_ids:
        row.pop(peer)
    path = profiles.put_row(saved, profile_id, machine, row, now, why="removed", by=own)
    return _outcome(settings, saved, send_desk=[path])


def switch_profile(settings, profile_id, *, platform=None, capable=(), live=None, gone=None, now=None):
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    profiles_map = desk.get("profiles", {})
    target = profiles_map.get(profile_id)
    if not isinstance(target, dict) or profiles.removed(desk, profile_id):
        return _outcome(settings, accepted=False, reason="profile_missing")
    old_id = _active(saved)
    if old_id == profile_id:
        return _outcome(settings)
    old = profiles_map[old_id]
    own = saved.get("machine_id", "")
    clock = int(time.time() if now is None else now)
    old_picture = old.get("picture") if isinstance(old.get("picture"), dict) else {}
    old_tiles = {}
    for peer, tile_value in saved.get("layout", {}).items():
        if not isinstance(tile_value, dict):
            continue
        tile = {key: copy.deepcopy(tile_value[key]) for key in ("x", "y", "w", "h", "display_offsets", "display_picture", "display_map_frames")
                if key in tile_value}
        displays = tile_value.get("displays")
        if isinstance(displays, dict):
            tile["display_offsets"] = {key: value for key, value in tile.get("display_offsets", {}).items()
                                       if key in displays}
            if not tile["display_offsets"]:
                tile.pop("display_offsets", None)
        else:
            tile.pop("display_offsets", None)
            tile.pop("display_picture", None)
        old_tiles[peer] = tile
    old["picture"] = {"set_at": max(clock, int(old_picture.get("set_at", 0)) + 1),
                       "by": own, "tiles": old_tiles}
    target_picture = target.get("picture")
    picture_tiles = target_picture.get("tiles", {}) if isinstance(target_picture, dict) else None
    if not isinstance(picture_tiles, dict):
        picture_tiles = {peer: tile for peer, tile in old_tiles.items()}
    layout = {}
    for peer, tile_value in picture_tiles.items():
        if not isinstance(tile_value, dict):
            continue
        tile = copy.deepcopy(tile_value)
        held = saved.get("layout", {}).get(peer, {})
        if isinstance(held, dict) and isinstance(held.get("displays"), dict):
            tile["displays"] = copy.deepcopy(held["displays"])
            from core.physical_displays import valid_picture
            if "display_picture" in tile and not valid_picture(tile["display_picture"], held["displays"]):
                tile.pop("display_picture", None)
            from core import screen_sizes
            if screen_sizes.MAP_FRAMES in tile and not screen_sizes.valid_frames(
                    tile[screen_sizes.MAP_FRAMES], tile["displays"]):
                tile.pop(screen_sizes.MAP_FRAMES)
            offsets = tile.get("display_offsets")
            if isinstance(offsets, dict):
                tile["display_offsets"] = {key: value for key, value in offsets.items()
                                            if key in held["displays"]}
                if not tile["display_offsets"]:
                    tile.pop("display_offsets", None)
        else:
            tile.pop("display_offsets", None)
            tile.pop("display_picture", None)
        layout[peer] = tile
    layout = ways.retain_held_peer_tiles(saved, layout, saved.get("layout", {}), layout)
    saved["layout"] = layout
    saved["layout_set_at"] = max(clock, int(saved.get("layout_set_at", 0)) + 1)
    saved["layout_by"] = own
    # The target keeps its picture register: dropping it here alone would leave this machine's desk
    # different from every other's. While active it is simply not read.
    active = desk.get("active", {})
    desk["active"] = profiles.register(profile_id, now, own, held=active)
    paths = list(profiles.apply_transitions(saved, copy.deepcopy(settings["crossing_desk"]), now))
    compile_result = _compile(saved, _platform(saved, platform), capable=capable,
                              live=live, gone=gone, now=now)
    if not compile_result["accepted"]:
        return _outcome(settings, accepted=False, reason="invalid_picture")
    saved = compile_result["settings"]
    return _outcome(settings, saved, compile_result, send_picture=True,
                    send_desk=[("picture", old_id), ("picture", profile_id), ("active",), *paths])


def set_shake(settings, enabled, *, platform=None, now=None):
    saved = copy.deepcopy(settings)
    desk, own = _desk(saved), _own(saved)
    if profiles.same_ways_on(saved):
        pid = _active(saved)
        profile = desk["profiles"][pid]
        held = profile.setdefault("home", {}).get("shake")
        profile["home"]["shake"] = profiles.register(bool(enabled), now,
                                                     saved.get("machine_id", ""), held=held,
                                                     floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
        paths = [("home", pid, "shake")]
    else:
        own["shake"] = bool(enabled)
        paths = []
    return _outcome(settings, saved, send_desk=paths)


def set_crossing_mode(settings, mode, *, platform=None, now=None):
    if mode not in ("edges", "shortcut"):
        return _outcome(settings, accepted=False, reason="invalid_mode")
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk["profiles"][pid]
    held = profile.get("mode")
    profile["mode"] = profiles.register(mode, now, saved.get("machine_id", ""),
                                        held=held,
                                        floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
    paths = [("mode", pid)]
    return _outcome(saved, saved, send_desk=paths)


def set_shake_sensitivity(settings, sensitivity, *, platform=None, now=None):
    if type(sensitivity) is not int or not 50 <= sensitivity <= 200:
        return _outcome(settings, accepted=False, reason="invalid_sensitivity")
    saved = copy.deepcopy(settings)
    desk, own = _desk(saved), _own(saved)
    if profiles.same_ways_on(saved):
        pid = _active(saved)
        profile = desk["profiles"][pid]
        held = profile.setdefault("home", {}).get("sensitivity")
        profile["home"]["sensitivity"] = profiles.register(
            sensitivity, now, saved.get("machine_id", ""), held=held,
            floor=int(desk.get("on", {}).get("set_at", 0)) + 1)
        paths = [("home", pid, "sensitivity")]
    else:
        own["shake_sensitivity"] = sensitivity
        paths = []
    return _outcome(settings, saved, send_desk=paths)


def set_zone_document(settings, document, *, now=None):
    if not desk_zones.validate(document):
        return _outcome(settings, accepted=False, reason="invalid_zones")
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = profiles.put_zone_document(profile, pid, document, now, saved.get("machine_id", ""), floor)
    profiles.sync_legacy_zone_snapshot(profile)
    paths.append(("zones", pid))
    return _outcome(settings, saved, send_desk=paths)


def set_screen_lock(settings, computer, display, locked, *, platform=None, now=None):
    """Lock or unlock one Map screen in the active profile; a locked screen takes no zone edits and
    does not move in Arrange."""
    if (not isinstance(computer, str) or not 1 <= len(computer) <= 128 or not computer.isascii()
            or display is not None and (not isinstance(display, str) or len(display) > 128
                                        or not display.isascii()) or type(locked) is not bool):
        return _outcome(settings, accepted=False, reason="invalid_screen")
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    held = profile.get("lock_registers", {}).get(computer, {}).get(display or "")
    if not isinstance(held, dict) and profiles.screen_locked(saved, computer, display) is locked:
        # Writing what the legacy whole-map flag already says would only stamp a no-op.
        return _outcome(settings, saved)
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = profiles.put_screen_lock(profile, pid, computer, display, locked, now,
                                     saved.get("machine_id", ""), floor)
    return _outcome(settings, saved, send_desk=paths)


def set_screen_name(settings, computer, display, name, *, stable_id=None, expected_profile_id=None,
                    platform=None, now=None):
    """Set or clear a custom monitor name in the active profile, keyed by stable display ID."""
    # The map can be a frame behind the data. Check the desk inside the
    # settings update, before a pending edit can reach another profile.
    if expected_profile_id is not None and expected_profile_id != _active(settings):
        return _outcome(settings, accepted=False, reason="profile_changed")
    if (not isinstance(computer, str) or not 1 <= len(computer) <= 128 or not computer.isascii()
            or display is not None and (not isinstance(display, str) or len(display) > 128
                                        or not display.isascii())
            or stable_id is not None and not screen_names.valid_key(stable_id)):
        return _outcome(settings, accepted=False, reason="invalid_screen")
    cleaned = screen_names.normalise_name(name)
    if cleaned is None:
        return _outcome(settings, accepted=False, reason="invalid_name")
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    tile = (saved.get("layout") or {}).get(computer) if isinstance(saved.get("layout"), dict) else None
    current_id = screen_names.stable_display_id(tile, display)
    key = stable_id if stable_id is not None else current_id
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    by = saved.get("machine_id", "")
    paths = profiles.put_screen_name(profile, pid, computer, key, cleaned, now, by, floor)
    # A screen may have been named before the OS supplied its hardware ID.
    # Sync a clear for that fallback too, so a reset sticks and the next
    # occupant of the slot does not inherit the name. Leave a reassigned
    # slot alone when the caller is editing a different hardware ID.
    slot = display or ""
    if key != slot and current_id in (key, slot):
        paths += profiles.put_screen_name(profile, pid, computer, slot, "", now, by, floor)
    if _desk_size(saved) > profiles.MAX_DESK_BYTES:
        return _outcome(settings, accepted=False, reason="desk_full")
    return _outcome(settings, saved, send_desk=paths)


def _restore_paused_zones(document, backed_up):
    current = desk_zones.normalise(document)
    existing_by_id = {zone["id"]: zone for zone in current["zones"]}
    changed = False
    for zone in backed_up:
        if not desk_zones.valid_zone(zone):
            continue
        if existing_by_id.get(zone["id"]) == zone:
            continue
        if zone["id"] in existing_by_id:
            current = {"version": desk_zones.VERSION,
                       "zones": [row for row in current["zones"] if row["id"] != zone["id"]],
                       "notches": current["notches"]}
        if zone.get("shape") == "corner":
            current = desk_zones.paint_corner(current, zone["computer"], zone["display"],
                                              zone["corner"], zone["job"], zone_id=zone["id"])
        else:
            current = desk_zones.paint(current, zone["computer"], zone["display"],
                                       zone["path"], zone["job"], zone_id=zone["id"])
        existing_by_id = {row["id"]: row for row in current["zones"]}
        changed = True
    return current, changed


def set_advanced_edges(settings, enabled, *, platform=None, capable=(), live=None, gone=None, now=None):
    """Switch this computer between Easy mode (False) and Advanced edges (True) without deleting custom zones."""
    if type(enabled) is not bool:
        return _outcome(settings, accepted=False, reason="invalid_mode")
    saved = copy.deepcopy(settings)
    desk, own = _desk(saved), _own(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    own["advanced_edges"] = enabled
    own["advanced_upgrade_notice_dismissed"] = True
    paths = []
    if not enabled:
        doc = profiles.profile_zone_document(profile)
        shared = profiles.same_ways_on(saved)
        local_custom = []
        for zone in desk_zones.custom_zones(doc, computer=machine):
            author = profiles._zone_author(profile, zone["id"])
            if shared and author and author != machine:
                continue
            local_custom.append(zone)
        existing_backup = list((own.get("paused_zones") or {}).get(pid, []))
        merged = {zone["id"]: zone for zone in existing_backup if desk_zones.valid_zone(zone)}
        for zone in local_custom:
            merged.setdefault(zone["id"], copy.deepcopy(zone))
        if merged:
            own.setdefault("paused_zones", {})[pid] = list(merged.values())
            own["custom_zones_paused"] = True
        else:
            own["custom_zones_paused"] = False
    else:
        own["custom_zones_paused"] = False
        paused_map = own.get("paused_zones")
        backed_up = paused_map.pop(pid, []) if isinstance(paused_map, dict) else []
        if isinstance(paused_map, dict) and not paused_map:
            own.pop("paused_zones", None)
        if backed_up:
            doc = profiles.profile_zone_document(profile)
            restored, doc_changed = _restore_paused_zones(doc, backed_up)
            restored, migrated = edge_segments.migrate_painted_document(restored, computer=machine)
            if doc_changed or migrated:
                floor = int(desk.get("on", {}).get("set_at", 0)) + 1
                paths = profiles.put_zone_document(profile, pid, restored, now, machine, floor)
                profiles.sync_legacy_zone_snapshot(profile)
                paths.append(("zones", pid))
        else:
            doc = profiles.profile_zone_document(profile)
            migrated_doc, migrated = edge_segments.migrate_painted_document(doc, computer=machine)
            if migrated:
                floor = int(desk.get("on", {}).get("set_at", 0)) + 1
                paths = profiles.put_zone_document(profile, pid, migrated_doc, now, machine, floor)
                profiles.sync_legacy_zone_snapshot(profile)
                paths.append(("zones", pid))
    return _outcome(settings, saved, send_desk=paths)


def dismiss_advanced_upgrade_notice(settings, *, platform=None, now=None):
    """Dismiss the one-time notice shown to upgrading users who opened in Advanced edges."""
    saved = copy.deepcopy(settings)
    _own(saved)["advanced_upgrade_notice_dismissed"] = True
    return _outcome(settings, saved)


def reset_custom_zones(settings, *, platform=None, capable=(), live=None, gone=None, now=None):
    """Permanently delete this computer's custom painted zones in the active profile."""
    saved = copy.deepcopy(settings)
    desk, own = _desk(saved), _own(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    doc = profiles.profile_zone_document(profile)
    paused_ids = profiles._paused_zone_ids(saved, profile, machine)
    cleaned = desk_zones.without_custom_zones(doc, computer=machine)
    cleaned = desk_zones.without_custom_zones(cleaned, computer=machine, zone_ids=paused_ids)
    paths = []
    if cleaned != doc:
        floor = int(desk.get("on", {}).get("set_at", 0)) + 1
        paths = profiles.put_zone_document(profile, pid, cleaned, now, machine, floor)
        profiles.sync_legacy_zone_snapshot(profile)
        paths.append(("zones", pid))
    paused_map = own.get("paused_zones")
    if isinstance(paused_map, dict):
        paused_map.pop(pid, None)
        if not paused_map:
            own.pop("paused_zones", None)
    own["custom_zones_paused"] = False
    return _outcome(settings, saved, send_desk=paths)


def _own_known_displays(settings):
    machine = settings.get("machine_id", "")
    layout = settings.get("layout") if isinstance(settings.get("layout"), dict) else {}
    tile = layout.get(machine) if isinstance(layout.get(machine), dict) else {}
    displays = tile.get("displays") if isinstance(tile.get("displays"), dict) else {}
    return tuple(str(key) for key in displays)


def _backup_paused_before_easy_edit(saved, profile, pid, machine):
    own = _own(saved)
    if own.get("custom_zones_paused") is not True:
        return
    doc = profiles.profile_zone_document(profile)
    shared = profiles.same_ways_on(saved)
    existing = list((own.get("paused_zones") or {}).get(pid, []))
    merged = {zone["id"]: zone for zone in existing if desk_zones.valid_zone(zone)}
    for zone in desk_zones.custom_zones(doc, computer=machine):
        author = profiles._zone_author(profile, zone["id"])
        if shared and author and author != machine:
            continue
        merged.setdefault(zone["id"], copy.deepcopy(zone))
    if merged:
        own.setdefault("paused_zones", {})[pid] = list(merged.values())


def easy_set_edge(settings, display, side, part, job=None, *, clear=False, touching_peer=None,
                  notch_span=None, display_width_px=None, platform=None, capable=(),
                  live=None, gone=None, now=None):
    """Apply or clear a whole-edge or third override from the Easy mode popover."""
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    _backup_paused_before_easy_edit(saved, profile, pid, machine)
    doc = profiles.profile_zone_document(profile)
    try:
        updated = desk_zones.easy_set_edge(
            doc, machine, display, side, part, job, clear=clear,
            notch_span=notch_span, display_width_px=display_width_px,
            displays=_own_known_displays(saved),
            paused_zone_ids=set(profiles._paused_zone_ids(saved, profile, machine)))
    except ValueError:
        return _outcome(settings, accepted=False, reason="invalid_zones")
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = []
    if updated != doc:
        paths.extend(profiles.put_zone_document(profile, pid, updated, now, machine, floor))
        profiles.sync_legacy_zone_snapshot(profile)
        paths.append(("zones", pid))
    if clear and isinstance(touching_peer, str) and touching_peer:
        entry = ways._entry(saved, touching_peer)
        if entry is not None:
            intent = ways._read_intent(saved, touching_peer)
            thirds = list(intent["thirds"])
            parts_to_enable = list(ways.PARTS) if part == "whole" else [part]
            changed_ways = False
            if not intent["edge"]:
                intent["edge"] = True
                changed_ways = True
            for p in parts_to_enable:
                if p not in thirds:
                    thirds.append(p)
                    changed_ways = True
            if changed_ways:
                intent["thirds"] = [p for p in ways.PARTS if p in thirds]
                entry["ways"] = intent
    return _outcome(settings, saved, send_desk=paths)


def easy_set_corner(settings, display, corner, job=None, *, clear=False, platform=None,
                    capable=(), live=None, gone=None, now=None):
    """Apply or clear a corner override from the Easy mode popover."""
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    _backup_paused_before_easy_edit(saved, profile, pid, machine)
    doc = profiles.profile_zone_document(profile)
    try:
        updated = desk_zones.easy_set_corner(
            doc, machine, display, corner, job, clear=clear,
            displays=_own_known_displays(saved),
            paused_zone_ids=set(profiles._paused_zone_ids(saved, profile, machine)))
    except ValueError:
        return _outcome(settings, accepted=False, reason="invalid_zones")
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = []
    if updated != doc:
        paths.extend(profiles.put_zone_document(profile, pid, updated, now, machine, floor))
        profiles.sync_legacy_zone_snapshot(profile)
        paths.append(("zones", pid))
    return _outcome(settings, saved, send_desk=paths)


def easy_set_notch(settings, display, job=None, *, clear=False, platform=None,
                   capable=(), live=None, gone=None, now=None):
    """Apply or clear a display notch override from the Easy mode popover."""
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    doc = profiles.profile_zone_document(profile)
    try:
        updated = desk_zones.easy_set_notch(doc, machine, display, job, clear=clear)
    except ValueError:
        return _outcome(settings, accepted=False, reason="invalid_zones")
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = []
    if updated != doc:
        paths.extend(profiles.put_zone_document(profile, pid, updated, now, machine, floor))
        profiles.sync_legacy_zone_snapshot(profile)
        paths.append(("zones", pid))
    return _outcome(settings, saved, send_desk=paths)


def _apply_segment_edit(settings, edit_fn, *, now=None, touching_peer=None):
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    doc = profiles.profile_zone_document(profile)
    try:
        updated = edit_fn(doc, machine, _own_known_displays(saved),
                          set(profiles._paused_zone_ids(saved, profile, machine)))
    except ValueError:
        return _outcome(settings, accepted=False, reason="invalid_zones")
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = []
    if updated != doc:
        paths.extend(profiles.put_zone_document(profile, pid, updated, now, machine, floor))
        profiles.sync_legacy_zone_snapshot(profile)
        paths.append(("zones", pid))
    if isinstance(touching_peer, str) and touching_peer:
        entry = ways._entry(saved, touching_peer)
        if entry is not None:
            intent = ways._read_intent(saved, touching_peer)
            if not intent["edge"] or set(intent["thirds"]) != set(ways.PARTS):
                intent["edge"] = True
                intent["thirds"] = list(ways.PARTS)
                entry["ways"] = intent
    return _outcome(settings, saved, send_desk=paths)


def split_edge_segment(settings, display, side, position=None, *, segment_index=None, touching=(),
                       notch_span=None, display_width_px=None, platform=None, capable=(),
                       live=None, gone=None, now=None):
    """Split a screen edge (or one segment on it) into two contiguous segments."""
    return _apply_segment_edit(
        settings,
        lambda doc, machine, displays, paused: edge_segments.split_edge(
            doc, machine, display, side, position, segment_index=segment_index,
            touching=touching, notch_span=notch_span, display_width_px=display_width_px,
            displays=displays, paused_zone_ids=paused),
        now=now,
    )


def resize_edge_boundary(settings, display, side, boundary_index, new_position, *, touching=(),
                         notch_span=None, display_width_px=None, platform=None, capable=(),
                         live=None, gone=None, now=None):
    """Resize two adjacent segments on an edge by moving their shared divider."""
    return _apply_segment_edit(
        settings,
        lambda doc, machine, displays, paused: edge_segments.resize_boundary(
            doc, machine, display, side, boundary_index, new_position,
            touching=touching, notch_span=notch_span, display_width_px=display_width_px,
            displays=displays, paused_zone_ids=paused),
        now=now,
    )


def merge_edge_boundary(settings, display, side, boundary_index, *, keep="left", touching=(),
                        notch_span=None, display_width_px=None, platform=None, capable=(),
                        live=None, gone=None, now=None):
    """Remove a divider between two adjacent segments, merging them into one."""
    return _apply_segment_edit(
        settings,
        lambda doc, machine, displays, paused: edge_segments.merge_boundary(
            doc, machine, display, side, boundary_index, keep=keep,
            touching=touching, notch_span=notch_span, display_width_px=display_width_px,
            displays=displays, paused_zone_ids=paused),
        now=now,
    )


def set_edge_segment(settings, display, side, segment_index, job=None, *, automatic=False,
                     touching=(), touching_peer=None, notch_span=None, display_width_px=None,
                     platform=None, capable=(), live=None, gone=None, now=None):
    """Set one segment's mode to automatic crossing, Crosses (peer), Action, or Blocked."""
    return _apply_segment_edit(
        settings,
        lambda doc, machine, displays, paused: edge_segments.set_segment_job(
            doc, machine, display, side, segment_index, job, automatic=automatic,
            touching=touching, notch_span=notch_span, display_width_px=display_width_px,
            displays=displays, paused_zone_ids=paused),
        now=now,
        touching_peer=touching_peer if automatic else None,
    )


def reset_edge_segments(settings, display, side, *, touching_peer=None, platform=None, capable=(),
                        live=None, gone=None, now=None):
    """Reset one screen edge back to a single automatic segment."""
    return _apply_segment_edit(
        settings,
        lambda doc, machine, displays, paused: edge_segments.reset_edge(
            doc, machine, display, side, displays=displays, paused_zone_ids=paused),
        now=now,
        touching_peer=touching_peer,
    )


def migrate_painted_zones(settings, *, notch_spans=None, platform=None, capable=(),
                          live=None, gone=None, now=None):
    """Migrate any legacy painted zones in the active profile into per-edge segments."""
    saved = copy.deepcopy(settings)
    desk = _desk(saved)
    pid = _active(saved)
    profile = desk.get("profiles", {}).get(pid)
    if not isinstance(profile, dict) or profiles.removed(desk, pid):
        return _outcome(settings, accepted=False, reason="profile_missing")
    machine = saved.get("machine_id", "")
    doc = profiles.profile_zone_document(profile)
    migrated, changed = edge_segments.migrate_painted_document(doc, notch_spans=notch_spans)
    if not changed:
        return _outcome(settings, saved)
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    paths = profiles.put_zone_document(profile, pid, migrated, now, machine, floor)
    profiles.sync_legacy_zone_snapshot(profile)
    paths.append(("zones", pid))
    return _outcome(settings, saved, send_desk=paths)


def restore_saved(settings, saved_id, *, platform=None, capable=(), live=None, gone=None, now=None):
    saved = copy.deepcopy(settings)
    archive = _own(saved).get("saved", [])
    item = next((entry for entry in archive if entry.get("id") == saved_id), None)
    if item is None or not isinstance(item.get("row"), dict):
        return _outcome(settings, accepted=False, reason="saved_missing")
    own = _own(saved)
    restored = profiles.canonical_row(item["row"])
    if profiles.same_ways_on(saved):
        profile_id = _active(saved)
        machine = saved.get("machine_id", "")
        path = profiles.put_row(saved, profile_id, machine, restored, now,
                                why="restored", by=machine)
        own["use_own"] = False
        own.setdefault("editing", {}).pop(profile_id, None)
        result = _compile(saved, _platform(saved, platform), capable=capable,
                          live=live, gone=gone, now=now)
        return _outcome(settings, result["settings"], result, send_desk=[path])
    profiles.archive(saved, profiles.in_force(saved)[0], "restored", now)
    profiles.archive(saved, own.get("row", {}), "restored", now)
    own["row"] = restored
    own["use_own"] = False
    own.setdefault("editing", {}).pop("own", None)
    result = _compile(saved, _platform(saved, platform), capable=capable,
                      live=live, gone=gone, now=now)
    return _outcome(settings, result["settings"], result)


def delete_saved(settings, saved_id, *, platform=None, now=None):
    saved = copy.deepcopy(settings)
    archive = _own(saved).setdefault("saved", [])
    kept = [entry for entry in archive if entry.get("id") != saved_id]
    if len(kept) == len(archive):
        return _outcome(settings, accepted=False, reason="saved_missing")
    _own(saved)["saved"] = kept
    return _outcome(settings, saved)


def desk_arrived(settings, state, *, source, platform=None, capable=(), linked=True,
                 live=None, gone=None, now=None):
    source = source if isinstance(source, str) else protocol.id_text(source)
    entry = ways._entry(settings, source)
    if (entry is None or entry.get("allow_drive") is not True or not linked
            or ways.peerlist.dormant_reason(entry) is not None):
        return _outcome(settings, accepted=False, reason="untrusted")
    saved, paths, forward, answer, accepted, reason = profiles.merge_desk(
        settings, state, source=source, now=now, borrow=True)
    if not accepted:
        return _outcome(settings, accepted=False, reason=reason)
    # A merge that took something made its own copy; one that took nothing lent `settings` back.
    return _outcome(settings, None if saved is settings else saved, accepted=True, send_desk=paths,
                    forward=forward, answer=answer, reason=reason, owned=True)


_switch_profile = switch_profile

for _event in (drop, match_real_sizes, edit_ways, draw, receive_picture, receive_arrangement, link_up, leave_out,
               put_back, displays_changed, paired, migrate, set_same_ways, set_own_ways,
               share_mine, edit_other, new_profile, rename_profile, remove_profile,
               switch_profile, set_shake, set_crossing_mode, set_zone_document, set_screen_lock,
               set_screen_name, set_shake_sensitivity, set_advanced_edges, dismiss_advanced_upgrade_notice,
               reset_custom_zones, easy_set_edge, easy_set_corner, easy_set_notch,
               split_edge_segment, resize_edge_boundary, merge_edge_boundary, set_edge_segment,
               reset_edge_segments, migrate_painted_zones,
               restore_saved, delete_saved, desk_arrived):
    globals()[_event.__name__] = _profile_event(_event)
