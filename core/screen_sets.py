
import copy
import math

from core import profiles, screen_sizes, ways

MEMORY = "crossing_screen_memory"
MAX_ARRANGEMENTS = 24
MAX_LOCKS = 64
ECHO_SECONDS = 5
FRESH_SECONDS = 60
LATE_SECONDS = 1
MAX_TRIALS = 12
THIRDS_BY_TARGET = (1, 6, 5)
GONE = "gone:"
SHARE = 0.37
GEOMETRY = ("x", "y", "w", "h", "display_offsets", "display_picture", screen_sizes.MAP_FRAMES)
_TOLERANCE = ways.DISPLAY_CONTACT_TOLERANCE
_ACROSS = {"left": ("x", "y", "w", "h"), "right": ("x", "y", "w", "h"),
           "top": ("y", "x", "h", "w"), "bottom": ("y", "x", "h", "w")}


def memory(settings):
    held = settings.get(MEMORY)
    held = held if isinstance(held, dict) else {}
    arrangements = held.get("arrangements")
    locks = held.get("locks")
    return {"arrangements": [entry for entry in arrangements if _valid_entry(entry)][-MAX_ARRANGEMENTS:]
            if isinstance(arrangements, list) else [],
            "locks": copy.deepcopy(locks) if isinstance(locks, dict) else {},
            "settled": copy.deepcopy(held.get("settled")),
            **{key: held.get(key) if type(held.get(key)) is int else 0 for key in ("changed_at", "mended_at")}}


def _valid_entry(entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("profile"), str):
        return False
    screens, layout = entry.get("screens"), entry.get("layout")
    return (isinstance(screens, list) and bool(screens) and all(isinstance(item, str) for item in screens)
            and isinstance(layout, dict) and bool(layout)
            and all(isinstance(tile, dict) and all(type(tile.get(axis)) is int for axis in ("x", "y", "w", "h"))
                    and tile["w"] > 0 and tile["h"] > 0 and ways._valid_tile_displays(tile)
                    for tile in layout.values()))


def identities(displays, known=None):
    found = {}
    for key, screen in displays.items():
        ident = screen.get("stable_id")
        twin = (known or {}).get(key)
        if not ident and twin and all(twin.get(axis) == screen.get(axis) for axis in ("w", "h")):
            ident = twin.get("stable_id")
        found[key] = ident or "#" + key
    names = list(found.values())
    return {key: ident if names.count(ident) == 1 else "#" + key for key, ident in found.items()}


def _pair(old, new):
    before, after = identities(old, new), identities(new)
    where = {ident: key for key, ident in before.items()}
    pairs = {key: where[ident] for key, ident in after.items() if ident in where}
    if not pairs:
        free = sorted(old)
        for key in sorted(new, key=lambda item: (item not in old, item)):
            if free:
                chosen = key if key in free else free[0]
                free.remove(chosen)
                pairs[key] = chosen
    return pairs


def _size(screen):
    return screen.get("pixel_w", screen["w"]), screen.get("pixel_h", screen["h"]), screen["w"], screen["h"]


def _rescaled(old, new, pairs):
    before, after = identities(old, new), identities(new)
    if len(pairs) != len(old) or len(old) != len(new) or any(before[was] != after[key] for key, was in pairs.items()):
        return False
    first, second = _bounds(old.values()), _bounds(new.values())
    factor = second[2] / first[2]
    slack = max(1, factor)
    return all(abs(new[key]["x"] - second[0] - (old[was]["x"] - first[0]) * factor) <= slack
               and abs(new[key]["y"] - second[1] - (old[was]["y"] - first[1]) * factor) <= slack
               and abs(new[key]["w"] - old[was]["w"] * factor) <= slack
               and abs(new[key]["h"] - old[was]["h"] * factor) <= slack for key, was in pairs.items())


def _bounds(screens):
    left, top = min(item["x"] for item in screens), min(item["y"] for item in screens)
    return (left, top, max(item["x"] + item["w"] for item in screens) - left,
            max(item["y"] + item["h"] for item in screens) - top)


def _plain(tile, displays):
    left, top, width, height = _bounds(displays.values())
    sx, sy = tile["w"] / width, tile["h"] / height
    return {key: dict(display=key, x=tile["x"] + (item["x"] - left) * sx, y=tile["y"] + (item["y"] - top) * sy,
                      w=item["w"] * sx, h=item["h"] * sy) for key, item in displays.items()}


def plain_picture(displays):
    share = max(1, math.ceil(max(item[axis] for item in displays.values() for axis in "wh") / 5000))
    return {key: {axis: max(1, round(item[axis] / share)) if axis in "wh" else round(item[axis] / share)
                  for axis in ("x", "y", "w", "h")} for key, item in displays.items()}


def _matched(tile):
    return bool(tile.get("display_picture")) and tile["display_picture"] != plain_picture(tile["displays"])


def _near(first, second, slack):
    return all(abs(first[axis] - second[axis]) <= slack for axis in ("x", "y", "w", "h"))


def _frames(tile):
    return {frame["display"]: frame for frame in ways._display_frames(tile)}


def _shift(frames, dx, dy):
    return [{**frame, "x": frame["x"] + dx, "y": frame["y"] + dy} for frame in frames]


def _clear(frames, placed):
    return not any(ways._overlaps(frame, other, _TOLERANCE)
                   for frame in frames for group in placed.values() for other in group)


def _beside(frame, anchor, side, along, need):
    axis, other, breadth, length = _ACROSS[side]
    across = anchor[axis] - frame[breadth] if side in ("left", "top") else anchor[axis] + anchor[breadth]
    need = min(need, frame[length], anchor[length])
    along = max(anchor[other] - frame[length] + need, min(anchor[other] + anchor[length] - need, along))
    return across, along


def _contacts(first, second):
    found = []
    for one in first:
        for two in second:
            contact = ways._rect_contact(one, two, _TOLERANCE)
            if contact and contact[0] in ways.EDGES:
                found.append((contact[2] - contact[1], one, contact[0], two))
    return sorted(found, key=lambda item: (-item[0], str(item[1]["display"]), str(item[3]["display"])))


def _lost(old, key):
    return any(str(frame["display"]).startswith(GONE)
               for group in old.values() for _overlap, frame, _side, _mine in _contacts(group, old[key]))


def settle(old, new, root, home, sides=None, exact=()):
    placed = {root: new[root]}
    pending = [key for key in new if key != root]
    gone = {key: old[key] for key in home if key in old and key not in new}

    def commit(key, dx, dy):
        placed[key] = _shift(new[key], dx, dy)
        pending.remove(key)

    def attempt(key, frame, anchor, side, along, need):
        axis, other = _ACROSS[side][:2]
        across, along = _beside(frame, anchor, side, along, need)
        moves = {axis: across - frame[axis], other: along - frame[other]}
        if key not in exact:
            moves = {name: round(value) for name, value in moves.items()}
        shifted = _shift(new[key], moves["x"], moves["y"])
        return (moves["x"], moves["y"]) if _clear(shifted, placed) else None

    def follow(key):
        for parent in list(placed):
            if parent not in old or key not in old:
                continue
            for overlap, anchor, side, frame in _contacts(old[parent], old[key]):
                target = next((item for item in placed[parent] if item["display"] == anchor["display"]), None)
                moving = next((item for item in new[key] if item["display"] == frame["display"]), None)
                if target is None or moving is None:
                    continue
                other, length = _ACROSS[side][1], _ACROSS[side][3]
                need = overlap
                if _lost(old, key) or target[length] != anchor[length] and overlap * 6 >= anchor[length]:
                    need = max(overlap, target[length] * SHARE)
                move = attempt(key, moving, target, side, frame[other] + target[other] - anchor[other], need)
                if move is None:
                    continue
                if key in home or parent in home or not wanted_sides(key) or any(
                        _contacts(placed[name], _shift(new[key], *move)) for name in home if name in placed):
                    return move
        return None

    def reseat(key, wanted):
        anchors = [frame for name in home if name in placed for frame in placed[name]]
        options = []
        for anchor in anchors:
            for side in ways.EDGES:
                other, length = _ACROSS[side][1], _ACROSS[side][3]
                for moving in new[key]:
                    for along in (moving[other], anchor[other], anchor[other] + anchor[length] - moving[length],
                                  anchor[other] + (anchor[length] - moving[length]) / 2):
                        move = attempt(key, moving, anchor, side, along, anchor[length] * SHARE)
                        if move is not None:
                            options.append((side not in wanted, math.hypot(*move), ways.EDGES.index(side), *move))
        if options:
            return min(options)[-2:]
        left = min(frame["x"] for frame in new[key])
        right = max(frame["x"] + frame["w"] for group in placed.values() for frame in group)
        return math.ceil(right - left), 0

    def wanted_sides(key):
        found = set((sides or {}).get(key, ()))
        for name in home:
            for source in (old.get(name), gone.get(name)):
                if source and key in old:
                    found.update(item[2] for item in _contacts(source, old[key]))
        return found

    while pending:
        for key in pending:
            move = follow(key)
            if move is not None:
                commit(key, *move)
                break
        else:
            waiting = sorted(pending, key=lambda item: (not wanted_sides(item), item not in home, str(item)))
            key = waiting[0]
            wanted = wanted_sides(key)
            linked = any(_contacts(old[other], old[key]) for other in old if other != key and key in old)
            if not wanted and not linked and _clear(new[key], placed):
                commit(key, 0, 0)
            else:
                commit(key, *reseat(key, wanted))
    return placed


def _encode(displays, frames, held):
    sizes = {key: frames[key]["w"] / displays[key]["w"] for key in displays}
    first = min(displays, key=lambda key: (displays[key]["y"], displays[key]["x"], key))
    scale = sizes[first]
    left, top, width, height = _bounds(displays.values())
    tile = dict(x=round(frames[first]["x"] - (displays[first]["x"] - left) * scale),
                y=round(frames[first]["y"] - (displays[first]["y"] - top) * scale),
                w=max(1, round(width * scale)), h=max(1, round(height * scale)))
    if len(displays) == 1:
        tile = {axis: max(1, round(frames[first][axis])) if axis in "wh" else round(frames[first][axis])
                for axis in ("x", "y", "w", "h")}
    base = _plain(tile, displays)
    offsets = {key: dict(x=round(frames[key]["x"] - base[key]["x"]), y=round(frames[key]["y"] - base[key]["y"]))
               for key in displays}
    offsets = {key: value for key, value in offsets.items() if value["x"] or value["y"]}
    if len(displays) > 1 and offsets:
        tile["display_offsets"] = offsets
    drawn = _plain(tile, displays)
    for key, value in tile.get("display_offsets", {}).items():
        drawn[key]["x"] += value["x"]
        drawn[key]["y"] += value["y"]
    pictures = {}
    if len(displays) > 1 and any(not _near(drawn[key], frames[key], 1e-6) for key in displays):
        for key in displays:
            offset = tile.get("display_offsets", {}).get(key, {"x": 0, "y": 0})
            pixels = screen_sizes.detected({"displays": displays}, key)
            if pixels is None:
                pictures = {}
                break
            pictures[key] = dict(x=(frames[key]["x"] - tile["x"] - offset["x"]) / tile["w"],
                                 y=(frames[key]["y"] - tile["y"] - offset["y"]) / tile["h"],
                                 w=frames[key]["w"] / tile["w"], h=frames[key]["h"] / tile["h"],
                                 pixels=list(pixels), auto=True, scale=frames[key]["w"] / pixels[0] / tile["w"])
    for key, value in held.items():
        if len(displays) == 1:
            pictures[key] = {**value, "x": 0, "y": 0, "w": 1, "h": 1}
        elif key in pictures:
            pictures[key].update(pixels=value["pixels"], auto=value["auto"], scale=value["scale"])
    if pictures:
        tile[screen_sizes.MAP_FRAMES] = pictures
    tile["displays"] = copy.deepcopy(displays)
    return tile


def _renamed(tile, displays, pairs):
    result = {axis: tile[axis] for axis in ("x", "y", "w", "h")}
    for field in GEOMETRY[4:]:
        if isinstance(tile.get(field), dict):
            result[field] = {key: copy.deepcopy(tile[field][held]) for key, held in pairs.items()
                             if held in tile[field]}
            if not result[field]:
                del result[field]
    result["displays"] = copy.deepcopy(displays)
    return result


def carry(before, own, displays, tiles, shelf=(), sides=None):
    held = before[own]
    old = held["displays"]
    pairs = _pair(old, displays)
    same_set = len(pairs) == len(old) == len(displays)
    unchanged = {key for key, was in pairs.items() if _size(old[was]) == _size(displays[key])}
    placed_alike = same_set and all(displays[key]["x"] == old[was]["x"] and displays[key]["y"] == old[was]["y"]
                                    for key, was in pairs.items())
    drawn = _frames(held)
    plain = _plain(held, old)
    arranged = any(not _near(drawn[key], plain[key], 0.5) for key in old) and len(old) > 1
    groups = {peer: list(_frames(tile).values()) for peer, tile in before.items()
              if peer != own and peer in tiles and peer not in shelf}
    current = {peer: list(_frames(tile).values()) for peer, tile in tiles.items() if peer != own and peer not in shelf}
    screens = {}
    if same_set and unchanged == set(displays) and (placed_alike or arranged):
        if placed_alike or held.get("display_picture") or len(held.get(screen_sizes.MAP_FRAMES, {})) == len(old):
            result = _renamed(held, displays, pairs)
            screens = _frames(result)
    if not screens:
        anchor = min(pairs, key=lambda key: (key not in unchanged, displays[key]["y"], displays[key]["x"], key))
        was = old[pairs[anchor]]
        start = drawn[pairs[anchor]]
        scale = start["w"] / _size(was)[0] * _size(displays[anchor])[0] / displays[anchor]["w"]
        if _rescaled(old, displays, pairs):
            screens = {key: {**drawn[was], "display": key} for key, was in pairs.items()}
        elif arranged:
            screens = _arranged(old, displays, drawn, pairs, unchanged, held, groups, before)
        else:
            upright = start["h"] / was["h"] if len(unchanged) == len(pairs) else scale
            _left, _top, width, height = _bounds(displays.values())
            box = dict(w=max(1, round(width * scale)), h=max(1, round(height * upright)),
                       x=round(start["x"] - (displays[anchor]["x"] - _left) * scale),
                       y=round(start["y"] - (displays[anchor]["y"] - _top) * upright))
            screens = _plain(box, displays)
        kept = {}
        for key in unchanged:
            frame = held.get(screen_sizes.MAP_FRAMES, {}).get(pairs[key])
            if frame is not None and (len(displays) == 1 or not frame["auto"]):
                kept[key] = copy.deepcopy(frame)
        result = _encode(displays, screens, kept)
        screens = _frames(result)
    home = {}
    for key, was in pairs.items():
        home[was] = key
    old_home = [{**frame, "display": home.get(key, GONE + key)} for key, frame in drawn.items()]
    olds = {own: old_home, **groups}
    settled = settle(olds, {own: list(screens.values()), **current}, own, (own,), sides)
    layout = {}
    for peer, tile in tiles.items():
        if peer == own:
            layout[peer] = result
        elif peer in settled:
            origin, moved = current[peer][0], settled[peer][0]
            layout[peer] = {**copy.deepcopy(tile), "x": tile["x"] + round(moved["x"] - origin["x"]),
                            "y": tile["y"] + round(moved["y"] - origin["y"])}
        else:
            layout[peer] = copy.deepcopy(tile)
    return layout


def _arranged(old, displays, drawn, pairs, unchanged, held, groups, before):
    def name(key):
        return "own", key

    olds = {name(key): [{**drawn[was], "display": key}] for key, was in pairs.items()}
    news = {}
    for key, was in pairs.items():
        frame = drawn[was]
        if key in unchanged:
            size = frame["w"], frame["h"]
        else:
            ratio = frame["w"] / _size(old[was])[0]
            size = _size(displays[key])[0] * ratio, _size(displays[key])[1] * ratio
        news[name(key)] = [dict(display=key, x=frame["x"], y=frame["y"], w=size[0], h=size[1])]
    root = min(pairs, key=lambda key: (key not in unchanged, displays[key]["y"], displays[key]["x"], key))
    if unchanged != set(pairs):
        settled = settle({**olds, **groups}, {**news, **groups}, name(root), tuple(olds), exact=tuple(olds))
        result = {key: settled[name(key)][0] for key in pairs}
    else:
        result = {key: news[name(key)][0] for key in pairs}
    added = {name(key): [frame] for key, frame in result.items()}
    for key in sorted(set(displays) - set(pairs), key=lambda item: (displays[item]["y"], displays[item]["x"], item)):
        screen = displays[key]

        def distance(other):
            peer = displays[other]
            return (max(peer["x"] - screen["x"] - screen["w"], screen["x"] - peer["x"] - peer["w"], 0)
                    + max(peer["y"] - screen["y"] - screen["h"], screen["y"] - peer["y"] - peer["h"], 0), other)

        near = min(result, key=distance)
        frame, source = result[near], displays[near]
        ratio = frame["w"] / source["w"]
        width, height = screen["w"] * ratio, screen["h"] * ratio
        if _matched(held) and screen.get("mm_w") and source.get("mm_w"):
            width, height = (screen["mm_w"] * frame["w"] / source["mm_w"], screen["mm_h"] * frame["w"] / source["mm_w"])
        x = frame["x"] + (screen["x"] - source["x"]) * ratio
        y = frame["y"] + (screen["y"] - source["y"]) * frame["h"] / source["h"]
        if screen["x"] + screen["w"] <= source["x"]:
            x = frame["x"] - width - (source["x"] - screen["x"] - screen["w"]) * ratio
        elif screen["x"] >= source["x"] + source["w"]:
            x = frame["x"] + frame["w"] + (screen["x"] - source["x"] - source["w"]) * ratio
        if screen["y"] + screen["h"] <= source["y"]:
            y = frame["y"] - height - (source["y"] - screen["y"] - screen["h"]) * ratio
        elif screen["y"] >= source["y"] + source["h"]:
            y = frame["y"] + frame["h"] + (screen["y"] - source["y"] - source["h"]) * ratio
        fresh = [dict(display=key, x=x, y=y, w=width, h=height)]
        if not _clear(fresh, added):
            fresh = settle({}, {**added, name(key): fresh}, name(near), tuple(added),
                           exact=(*added, name(key)))[name(key)] if len(added) == 1 else _free(fresh, added)
        added[name(key)] = fresh
        result[key] = fresh[0]
    return result


def _free(frames, placed):
    best = None
    frame = frames[0]
    for group in placed.values():
        for anchor in group:
            for side in ways.EDGES:
                other = _ACROSS[side][1]
                for along in (frame[other], anchor[other]):
                    across, position = _beside(frame, anchor, side, along, min(frame["w"], frame["h"]) / 3)
                    axis = _ACROSS[side][0]
                    moved = {**frame, axis: across, other: position}
                    cost = math.hypot(moved["x"] - frame["x"], moved["y"] - frame["y"])
                    if _clear([moved], placed) and (best is None or cost < best[0]):
                        best = cost, moved
    if best is not None:
        return [best[1]]
    return [{**frame, "x": max(item["x"] + item["w"] for group in placed.values() for item in group)}]


def fit_sizes(before, sized, own):
    held = before[own]
    olds = {peer: list(_frames(tile).values()) for peer, tile in before.items()}
    news = {peer: list(_frames(tile).values()) for peer, tile in sized.items()}
    layout = copy.deepcopy(sized)
    root, home, exact = own, (own,), ()
    drawn = _frames(held)
    split = len(drawn) > 1 and any(not _near(drawn[key], frame, 0.5) for key, frame in _plain(held, held["displays"]).items())
    if split:
        for group in (olds, news):
            group.update({("own", frame["display"]): [frame] for frame in group.pop(own)})
        for key, frame in drawn.items():
            news["own", key] = [{**news["own", key][0], "x": frame["x"], "y": frame["y"]}]
        exact = home = tuple(key for key in news if isinstance(key, tuple))
        root = home[0]
    settled = settle(olds, news, root, home, exact=exact)
    for peer in sized:
        if peer != own:
            for axis in ("x", "y"):
                layout[peer][axis] += round(settled[peer][0][axis] - news[peer][0][axis])
    if split:
        layout[own] = {**layout[own], **_encode(held["displays"], {key[1]: settled[key][0] for key in home}, {})}
        if "display_picture" in held:
            layout[own]["display_picture"] = plain_picture(held["displays"])
        else:
            layout[own].pop("display_picture", None)
    return layout


def _geometry(layout):
    return {peer: {key: copy.deepcopy(tile[key]) for key in GEOMETRY if key in tile} for peer, tile in layout.items()}


def _alike(layout, own, displays):
    held = layout.get(own, {}).get("displays")
    if not held:
        return False
    before, after = identities(held, displays), identities(displays, held)
    where = {ident: held[key] for key, ident in before.items()}
    return set(where) == set(after.values()) and all(
        _size(where[ident]) == _size(displays[key]) and all(where[ident][axis] == displays[key][axis] for axis in "xy")
        for key, ident in after.items())


def _same_tile(first, second):
    return (all(first.get(axis) == second.get(axis) for axis in ("w", "h", "displays"))
            and ("display_picture" in first or "display_picture" not in second))


def _same_screens(first, second, own):
    return (first.keys() == second.keys() and _alike(first, own, second[own]["displays"])
            and all(first[peer].get("displays") == second[peer].get("displays") for peer in first if peer != own))


def _newest(arrangements):
    return {(entry["profile"], tuple(entry["screens"])): entry for entry in arrangements}.values()


def remember(settings, profile, screens, layout):
    held, own = memory(settings), settings.get("machine_id")
    wanted = sorted(screens)
    arrangements = [entry for entry in held["arrangements"]
                    if (entry["profile"], entry["screens"]) != (profile, wanted)
                    or not _same_screens(entry["layout"], layout, own)]
    kept = _geometry(layout)
    for peer, tile in layout.items():
        if "displays" in tile:
            kept[peer]["displays"] = copy.deepcopy(tile["displays"])
    arrangements.append({"profile": profile, "screens": wanted, "layout": kept})
    while len(arrangements) > MAX_ARRANGEMENTS:
        newest = _newest(arrangements)
        spare = next((entry for entry in arrangements if all(entry is not item for item in newest)), arrangements[0])
        arrangements = [entry for entry in arrangements if entry is not spare]
    held["arrangements"] = arrangements
    settings[MEMORY] = held


def _keep_newest(settings):
    held = memory(settings)
    held["arrangements"] = list(_newest(held["arrangements"]))
    settings[MEMORY] = held


def recall(settings, profile, screens, displays, *, alike=False, tiles=None, shelf=()):
    own, wanted = settings.get("machine_id"), sorted(screens)
    found = [entry["layout"] for entry in reversed(memory(settings)["arrangements"])
             if (entry["profile"], entry["screens"]) == (profile, wanted)]
    same = [layout for layout in found if _alike(layout, own, displays)]
    whole = next((layout for layout in same if tiles is not None and _whole(layout, tiles, own, shelf)), None)
    chosen = whole or next(iter(same), None)
    if chosen is None and found and not alike:
        chosen = found[0]
    return copy.deepcopy(chosen)


def _active_frames(layout, shelf=()):
    return {peer: list(_frames(tile).values()) for peer, tile in layout.items() if peer not in shelf}


def _older(settings):
    from core import updates

    status = settings.get("crossing_desk", {}).get("status", {})
    versions = {peer: updates.parse_version(held.get("value", {}).get("app", "")) for peer, held in status.items()
                if peer != settings.get("machine_id")}
    return {peer for peer, version in versions.items() if version is not None and version < THIRDS_BY_TARGET}


def _links(groups, older=()):
    found = set()
    for one, screens in groups.items():
        held, corners = {}, {}
        for other, targets in groups.items():
            if other == one:
                continue
            for index, screen in enumerate(screens):
                for target in targets:
                    contact = ways._rect_contact(screen, target, _TOLERANCE)
                    if contact is None:
                        continue
                    side, start, end = contact
                    if side == "corner":
                        corners.setdefault((index, start), set()).add(other)
                        continue
                    _axis, along, _breadth, length = _ACROSS[side]
                    need = screen[length] / 6 if one in older else ways.third_share(side, screen, target)
                    part = screen[length] / len(ways.PARTS)
                    for third in range(len(ways.PARTS)):
                        overlap = (min(end, screen[along] + (third + 1) * part)
                                   - max(start, screen[along] + third * part))
                        if overlap + 1e-9 >= need:
                            held[index, side, third] = max(held.get((index, side, third), (0, "")), (overlap, other))
        edges = {other for _overlap, other in held.values()}
        found |= {(one, other, "edge") for other in edges}
        found |= {(one, other, "any") for other in edges.union(*corners.values())}
    return found


def _clusters(groups, own):
    left, found = sorted(key for key in groups if key != own), []
    while left:
        party, waiting = set(), [left[0]]
        while waiting:
            key = waiting.pop()
            if key not in party:
                party.add(key)
                waiting += [other for other in left if other not in party and _contacts(groups[key], groups[other])]
        left = [key for key in left if key not in party]
        found.append(sorted(party))
    return found


def keep_links(layout, tiles, plain, own, wanted, reached, crossing, sides, shelf=(), older=()):
    def lost(arrangement, routes=True):
        gone = wanted - _links(_active_frames(arrangement, shelf), older)
        held = (crossing(arrangement) or {}) if routes else reached
        less = {peer for peer, value in reached.items() if peer in arrangement and held.get(peer, 0) < value}
        return gone, less

    def cost(gone, less):
        return len(gone - spared[0]) + len(less - spared[1]), len(gone) + len(less)

    gone, less = lost(layout)
    if not gone and not less:
        return layout
    usable = {peer: tile for peer, tile in plain.items() if peer not in shelf}
    spared = (set(), set())
    if not ways.screens_overlap(usable):
        spared = lost(plain)
        options = [(cost(*spared), plain)]
    else:
        spared, options = (wanted, set(reached)), []
    best = cost(gone, less), layout
    origins = [tiles]
    if any(_geometry(plain)[peer] != _geometry(tiles)[peer] for peer in tiles if peer != own):
        origins.append({**plain, own: tiles[own]})
    for _round in range(len(tiles)):
        tried = []
        frames = _active_frames(best[1], shelf)
        for origin in origins:
            groups = _active_frames(origin, shelf)
            for party in _clusters(groups, own):
                still = {key: frames[key] for key in frames if key not in party}
                if not all(_clear(groups[key], {other: groups[other] for other in party if other != key})
                           for key in party):
                    continue
                around = {**still, **{key: groups[key] for key in party}}
                for anchor in party:
                    for dx, dy in _places(around, own, anchor, sides.get(anchor, ())):
                        if all(_clear(_shift(groups[key], dx, dy), still) for key in party):
                            trial = {key: {**tile, "x": origin[key]["x"] + dx, "y": origin[key]["y"] + dy}
                                     if key in party else tile for key, tile in best[1].items()}
                            tried.append((cost(*lost(trial, False)), len(tried), trial))
        better = None
        for rough, _order, trial in sorted(tried, key=lambda item: item[:2])[:MAX_TRIALS]:
            if rough >= best[0] or better is not None and rough >= better[0]:
                break
            exact = cost(*lost(trial))
            if exact < best[0] and (better is None or exact < better[0]):
                better = exact, trial
        if better is None:
            break
        best = better
        if best[0] == (0, 0):
            break
    return min([best, *options], key=lambda item: item[0])[1]


def _whole(layout, tiles, own, shelf):
    peers = tiles.keys() - {own, *shelf}
    return peers == layout.keys() - {own, *shelf} and all(_same_tile(layout[peer], tiles[peer]) for peer in peers)


def _store(settings, profile, screens, layout):
    if memory(settings)["settled"] != _geometry(layout):
        remember(settings, profile, screens, layout)
        _keep_newest(settings)
    elif not any(_same_screens(entry["layout"], layout, settings.get("machine_id"))
                 for entry in memory(settings)["arrangements"]
                 if (entry["profile"], entry["screens"]) == (profile, sorted(screens))):
        remember(settings, profile, screens, layout)


def followed(settings, before, after, now, stamp, author):
    own = settings.get("machine_id")
    if not all(ways._valid_tile_displays(layout.get(own, {})) and layout.get(own, {}).get("displays")
               for layout in (before, after)):
        return False
    peers = [peer for peer in after if peer != own and peer in before]
    changed = any(before[peer].get("displays") and after[peer].get("displays")
                  and before[peer]["displays"] != after[peer]["displays"] for peer in peers)
    held = memory(settings)
    if changed and abs(now - stamp) > FRESH_SECONDS or not changed and held["settled"] != _geometry(before):
        return False
    if before[own]["displays"] != after[own]["displays"] and not any(
            entry["layout"].get(own, {}).get("displays") == after[own]["displays"] for entry in held["arrangements"]):
        return False
    soon = 0 <= now - held["changed_at"] <= ECHO_SECONDS
    crossed = (author != settings.get("layout_by")
               and stamp - int(settings.get("layout_set_at") or 0) <= LATE_SECONDS)
    late = not changed and soon and crossed and _late(held, _active(settings), before, after, own)
    if not (changed or soon or _echo(held, _active(settings), before, after, own, peers)):
        return False
    _store(settings, _active(settings), set(identities(before[own]["displays"]).values()), before)
    if not changed and not late and _same_screens(before, after, own):
        remember(settings, _active(settings), set(identities(after[own]["displays"]).values()), after)
    settings[MEMORY]["settled"] = _geometry(after)
    if changed:
        settings[MEMORY]["changed_at"] = int(now)
    if late:
        settings[MEMORY]["mended_at"] = held["changed_at"]
    return late or changed and (_spots(after) == _spots(before) or _seen(held, _active(settings), after))


def _seen(held, profile, layout):
    return any(_spots(entry["layout"]) == _spots(layout) for entry in held["arrangements"]
               if entry["profile"] == profile)


def _spots(layout):
    return {peer: (tile["x"], tile["y"]) for peer, tile in layout.items()}


def _late(held, profile, before, after, own):
    return (held["mended_at"] != held["changed_at"] and before[own]["displays"] == after[own]["displays"]
            and _same_screens(before, after, own) and _spots(before) != _spots(after)
            and any(_spots(entry["layout"]) == _spots(after) and not _same_screens(entry["layout"], after, own)
                    for entry in held["arrangements"] if entry["profile"] == profile))


def _echo(held, profile, before, after, own, peers):
    if before[own]["displays"] == after[own]["displays"]:
        return False
    was, now = _geometry(before), _geometry(after)
    if all(was[peer] == now[peer] for peer in peers) and all(was[own][axis] == now[own][axis] for axis in "xy"):
        return True
    return any(_same_screens(entry["layout"], after, own) and _geometry(entry["layout"]) == now
               for entry in held["arrangements"] if entry["profile"] == profile)


def restored(settings, shelf=()):
    layout, own = settings["layout"], settings.get("machine_id")
    displays = layout[own]["displays"]
    saved = recall(settings, _active(settings), set(identities(displays).values()), displays,
                   alike=True, tiles=layout, shelf=shelf)
    if saved is None or not _whole(saved, layout, own, shelf):
        return False
    result = _returned(saved, layout, own, shelf)
    if _geometry(result) == _geometry(layout) or ways.screens_overlap(
            {peer: tile for peer, tile in result.items() if peer not in shelf}):
        return False
    settings["layout"] = result
    settings[MEMORY]["settled"] = _geometry(result)
    return True


def _returned(saved, layout, own, shelf):
    kept = _geometry(saved)
    return {peer: copy.deepcopy(tile) if peer in shelf else
            {**{key: copy.deepcopy(value) for key, value in tile.items() if key not in GEOMETRY}, **kept[peer]}
            for peer, tile in layout.items()}


def _active(settings):
    return settings.get("crossing_desk", {}).get("active", {}).get("value", "")


def _surplus(layout, own):
    groups = {}
    for peer, tile in layout.items():
        if peer != own:
            for screen, contact, _target in ways.display_contacts(layout[own], tile):
                if contact[0] in ways.EDGES:
                    groups.setdefault((screen["display"], contact[0]), set()).add(peer)
    return sum(max(0, len(group) - len(ways.PARTS)) for group in groups.values())


def _behind(groups, own, peer):
    joined = {key: {other for other in groups if other != key and _contacts(groups[key], groups[other])}
              for key in groups}

    def spread(start, without):
        seen, waiting = set(start), list(start)
        while waiting:
            for other in joined[waiting.pop()] - seen - without:
                seen.add(other)
                waiting.append(other)
        return seen

    return spread([peer], {own}) - spread([own], {peer}) - {peer}


def _attach(groups, left, follow):
    placed = {key: group for key, group in groups.items() if key not in follow}
    moves, waiting = {}, sorted(follow, key=str)
    while waiting:
        for key in waiting:
            options = []
            for near in placed:
                if near not in left or not _contacts(left[near], left[key]):
                    continue
                for anchor in placed[near]:
                    for index, side in enumerate(ways.EDGES):
                        axis, other, _breadth, length = _ACROSS[side]
                        for moving in left[key]:
                            for along in (moving[other], anchor[other],
                                          anchor[other] + anchor[length] - moving[length]):
                                across, along = _beside(moving, anchor, side, along, anchor[length] * SHARE)
                                move = {axis: round(across - moving[axis]), other: round(along - moving[other])}
                                if _clear(_shift(left[key], move["x"], move["y"]), placed):
                                    options.append((math.hypot(*move.values()), index, move["x"], move["y"]))
            if options:
                moves[key] = min(options)[-2:]
                placed[key] = _shift(left[key], *moves[key])
                waiting.remove(key)
                break
        else:
            return None
    return moves


def _places(groups, own, peer, sides):
    found = []
    others = [frame for key, group in groups.items() if key not in (own, peer) for frame in group]
    for anchor in groups[own]:
        for index, side in enumerate(ways.EDGES):
            axis, other, breadth, length = _ACROSS[side]
            part = anchor[length] / len(ways.PARTS)
            for moving in groups[peer]:
                share = ways.third_share(side, anchor, moving)
                across = anchor[axis] - moving[breadth] if side in ("left", "top") else anchor[axis] + anchor[breadth]
                for number in range(len(ways.PARTS)):
                    start = anchor[other] + number * part - moving[other]
                    low, high = math.ceil(start + share - moving[length]), math.floor(start + part - share)
                    if low > high:
                        continue
                    wanted = [0, low, high, (low + high) // 2]
                    for frame in others:
                        wanted += [math.floor(frame[other] - moving[length] - moving[other]),
                                   math.ceil(frame[other] + frame[length] - moving[other])]
                    for along in {max(low, min(high, value)) for value in wanted}:
                        move = {axis: round(across - moving[axis]), other: along}
                        found.append((side not in sides, math.hypot(*move.values()), index, move["x"], move["y"]))
    return [item[-2:] for item in sorted(set(found))]


def keep_reach(layout, own, wanted, crossing, sides, shelf=(), moved=()):
    for _round in range(2 * len(layout)):
        now = crossing(layout)
        surplus = _surplus({key: tile for key, tile in layout.items() if key not in shelf}, own)
        held = now or {}
        lost = [peer for peer in wanted if peer in layout and held.get(peer, 0) < wanted[peer]]
        for peer in sorted(lost, key=lambda key: (key not in moved, str(key))):
            better = _reached(layout, own, peer, wanted, held, surplus, crossing, sides.get(peer, ()), shelf)
            if better is not None:
                layout = better
                break
        else:
            break
    return layout


def _reached(layout, own, peer, wanted, held, surplus, crossing, sides, shelf):
    groups = {key: list(_frames(tile).values()) for key, tile in layout.items() if key not in shelf}
    behind = _behind(groups, own, peer)
    for party in ({peer, *behind}, {peer}) if behind else ({peer},):
        still = {key: group for key, group in groups.items() if key not in {peer, *behind}}
        for dx, dy in _places(groups, own, peer, sides):
            if not all(_clear(_shift(groups[key], dx, dy), still) for key in party):
                continue
            moves = dict.fromkeys(party, (dx, dy))
            if behind and party == {peer}:
                rest = _attach({**still, peer: _shift(groups[peer], dx, dy)}, groups, behind)
                if rest is None:
                    continue
                moves.update(rest)
            trial = {key: {**tile, "x": tile["x"] + moves[key][0], "y": tile["y"] + moves[key][1]}
                     if key in moves else tile for key, tile in layout.items()}
            if surplus:
                if _surplus({key: tile for key, tile in trial.items() if key not in shelf}, own) < surplus:
                    return trial
                continue
            after = crossing(trial)
            if after is not None and after.get(peer, 0) >= wanted[peer] and all(
                    after.get(key, 0) >= min(value, wanted.get(key, 0)) for key, value in held.items()):
                return trial
    return None


def rearrange(settings, before, shelf=(), held=None, crossing=None, at=0):
    own = settings.get("machine_id")
    displays = settings["layout"][own].get("displays")
    old = before.get(own, {}).get("displays")
    if not old or not displays or not ways._valid_tile_displays(before[own]):
        return
    now, was = set(identities(displays).values()), set(identities(old, displays).values())
    source, tiles, sides = before, {**settings["layout"]}, {}
    profile = _active(settings)
    known = (held or {}).get(own, {}).get("displays") or {}
    if now != was and set(identities(known, displays).values()) == now:
        remember(settings, profile, now, held)
    _store(settings, profile, was, before)
    saved = recall(settings, profile, now, displays, alike=now == was, tiles=tiles, shelf=shelf)
    if saved is not None and saved.get(own, {}).get("displays") == displays and _whole(saved, tiles, own, shelf):
        layout = _returned(saved, settings["layout"], own, shelf)
        if not ways.screens_overlap({peer: tile for peer, tile in layout.items() if peer not in shelf}):
            settings["layout"] = layout
            settings[MEMORY].update(settled=_geometry(layout), changed_at=int(at or 0))
            return
    if saved is not None and saved.get(own, {}).get("displays"):
        own_frames = list(_frames(before[own]).values())
        for peer, tile in before.items():
            if peer == own or peer in shelf:
                continue
            kept = saved.get(peer)
            if kept is None:
                sides[peer] = {item[2] for item in _contacts(own_frames, list(_frames(tile).values()))}
            elif _same_tile(kept, tile):
                tiles[peer] = {**{key: value for key, value in tile.items() if key not in GEOMETRY}, **kept}
            else:
                tiles[peer] = {**tile, "x": kept["x"], "y": kept["y"]}
        source = saved
    layout = carry(source, own, displays, tiles, shelf, sides)
    if "display_picture" in before[own] and "display_picture" not in layout[own]:
        layout[own]["display_picture"] = plain_picture(displays)
    if crossing is not None:
        reached, touching = {}, {}
        for arrangement in (before, source):
            found = crossing(arrangement) or {}
            screens = list(_frames(arrangement[own]).values())
            for peer, tile in arrangement.items():
                if peer != own and peer in tiles and peer not in shelf:
                    reached[peer] = found.get(peer, 0)
                    touching[peer] = {item[2] for item in _contacts(screens, list(_frames(tile).values()))}
        moved = {peer for peer, tile in layout.items()
                 if any(tile[axis] != tiles[peer][axis] for axis in ("x", "y"))}
        layout = keep_reach(layout, own, {peer: value for peer, value in reached.items() if value},
                            crossing, touching, shelf, moved)
        older = _older(settings)
        links = _links(_active_frames({peer: tile for peer, tile in before.items() if peer in layout}, shelf), older)
        if saved is not None:
            known = {peer for peer in saved if peer in layout and peer not in shelf}
            links = {link for link in links if not known.issuperset(link[:2])} | _links(
                _active_frames({peer: saved[peer] for peer in known}), older)
        reached = {peer: value for peer, value in reached.items() if value}
        layout = keep_links(layout, {**tiles, own: layout[own]}, settings["layout"], own, links, reached,
                            crossing, touching, shelf, older)
    if all(ways._valid_tile_displays(tile) for tile in layout.values()):
        name = settings["layout"][own].get("name")
        settings["layout"] = layout
        if name is not None:
            layout[own]["name"] = name
    settings[MEMORY].update(settled=_geometry(settings["layout"]), changed_at=int(at or 0))


def carry_locks(settings, old, new, now):
    own = settings.get("machine_id")
    desk = settings.get("crossing_desk")
    if not old or not isinstance(desk, dict) or not isinstance(desk.get("profiles"), dict):
        return []
    before, after = identities(old, new), identities(new)
    if before == after:
        return []
    held, paths = memory(settings), []
    floor = int(desk.get("on", {}).get("set_at", 0)) + 1
    for pid, profile in desk["profiles"].items():
        if not isinstance(profile, dict) or profiles.removed(desk, pid):
            continue
        known = held["locks"].get(pid)
        known = {key: value for key, value in known.items() if type(value) is bool} if isinstance(known, dict) else {}
        for key, ident in before.items():
            known.pop(ident, None)
            known[ident] = profiles.screen_locked(settings, own, key, pid)
        for key, ident in after.items():
            if ident.startswith("#") or before.get(key) == ident or before.get(key, "").startswith("#"):
                continue
            wanted = known.get(ident, settings.get("crossing_map_locked") is True)
            if profiles.screen_locked(settings, own, key, pid) is not wanted:
                paths += profiles.put_screen_lock(profile, pid, own, key, wanted, now, own, floor)
        held["locks"][pid] = {key: value for key, value in list(known.items())[-MAX_LOCKS:]
                              if not key.startswith("#")}
    held["locks"] = {pid: value for pid, value in held["locks"].items() if pid in desk["profiles"]}
    settings[MEMORY] = held
    return paths
