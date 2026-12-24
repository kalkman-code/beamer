"""The control window's pages, which one opens first, and which carry a dot in the sidebar.

Pure, so the rules are tested without AppKit. The Design page's groups of styles and colours live here
for the same reason.
"""

from __future__ import annotations

import socket

from core import desk_zones, effects, feature_flags, profiles
from core import overview as core_overview
from core.i18n import N_, joined, tr
from core import display_identity
from core import peerlist
from core.settings_catalogue import PAGE_TITLES
from core import ways as core_ways
from core.ways import DIAGRAM_GAP, DIAGRAM_THIS, diagram_layout, part_names, parts_phrase, toggle_part

# (key, name, SF Symbol, what the page is for), in sidebar and keyboard-shortcut order.
PAGES = (
    ("overview", PAGE_TITLES["overview"], "rectangle.grid.1x2", core_overview.PURPOSE),
    ("crossing", PAGE_TITLES["crossing"], "arrow.left.arrow.right",
     N_("Arrange computers and choose how input moves between them.")),
    ("features", PAGE_TITLES["features"], "keyboard",
     N_("Choose keyboard and mouse settings for this computer.")),
    ("design", PAGE_TITLES["design"], "sparkles",
     N_("Choose animations for crossings, shortcuts and shaking. Adjust their colour and timing.")),
    ("mobile", PAGE_TITLES["mobile"], "iphone",
     N_("Pair a phone or tablet, check its connection and choose where its phone zone sits.")),
    ("transfers", PAGE_TITLES["transfers"], "folder",
     N_("Send and receive files. Choose what the clipboard shares between computers.")),
    ("audio", PAGE_TITLES["audio"], "headphones", ''),
    ("computers", N_("Computers"), "desktopcomputer",
     N_("Pair computers, manage connections, groups and shared settings.")),
    ("readiness", PAGE_TITLES["readiness"], "checkmark.shield",
     N_("Check permissions, setup and recovery.")),
    ("app", PAGE_TITLES["app"], "slider.horizontal.3",
     N_("Choose how Beamer starts up.")),
)
if feature_flags.APP_BEAM_ENABLED:
    PAGES = PAGES[:7] + (("app-beam", N_("App Beam"), "macwindow.on.rectangle",
        N_("Share one app window with a paired computer. Each session needs approval.")),) + PAGES[7:]
if not feature_flags.PHONE_FEATURES:
    PAGES = tuple(page for page in PAGES if page[0] != "mobile")
KEYS = tuple(page[0] for page in PAGES)


def page_for_destination(key):
    """Keep older control destinations attached to their current sidebar page."""
    if key == "mobile" and not feature_flags.PHONE_FEATURES:
        return "overview"
    return {"keyboard": "features", "files": "transfers",
            "permissions": "readiness", "settings": "app", "beam": "features",
            "advanced": "computers", "connection": "computers", "diagnostics": "computers",
            "animation": "design", "frame-rate": "design"}.get(key, key)


# Under the purpose on the pages whose settings are this Mac's alone, so nobody looks for the other
# machine's on the Mac: each app sets only its own machine, and the other's are in Beamer there.
SCOPE = {
    "features": N_("Each feature says whose input, screen or settings it changes."),
    "transfers": N_("Receiving settings, size limit and destination apply to this Mac only. Originals stay in place."),
    "audio": N_("Audio permissions apply to this computer and the sources you allow."),
    "app-beam": N_("View only. Permissions end when the stream stops or disconnects."),
    "readiness": N_("Access applies to this Mac. No permission is granted until macOS confirms it."),
    "advanced": N_("Addresses, Wake-on-LAN and frame rate belong to this Mac only."),
    "crossing": N_("These ways lead to the selected computer. Its side is shared with it. Resistance, drag protection and Shortcut apply to every destination from this Mac."),
    "design": N_("Crossing styles may follow another computer. Notch style and window appearance stay on this Mac."),
    "keyboard": N_("Modifier keys and the keys and buttons kept here apply to this Mac's input. Pointer speed and scrolling apply when another computer controls this screen."),
    "files": N_("Receiving settings, size limit and destination apply to this Mac only. Originals stay in place."),
}
# With Same on all machines on, under each row of the shared pages that stays this Mac's own.
OWN_ROW = N_("This Mac only.")
OWN_NOTCH = N_("Notch settings apply to this Mac only.")
# The window's footer, and the pages where its first sentence would be untrue.
FOOTER_APPLIES = N_("Changes apply as you make them.")
FOOTER_RUNNING = N_("Closing this window keeps Beamer running.")
EXPLICIT_PAGES = ("overview", "mobile", "computers", "readiness", "advanced")


def footer(page, menu_bar=True):
    """The commit bar's line for a page. The shorter menu bar sentence is only true while the
    menu bar item is shown; with only the Dock icon left, closing is described plainly."""
    if page == "overview":
        return ""
    close = tr(FOOTER_RUNNING)
    if page in EXPLICIT_PAGES:
        return close
    stays = tr('Beamer stays in the menu bar.') if menu_bar else close
    return f"{tr(FOOTER_APPLIES)} {stays}"


def setup_needed(accessibility, input_monitoring, paired, post_event=True):
    """Whether access or pairing still needs attention on its own page."""
    return not (accessibility and post_event and input_monitoring and paired)


def opening_page(last, accessibility, input_monitoring, paired=True, post_event=True):
    """Open missing access first, then Computers for pairing, else the last page or Overview."""
    if not (accessibility and post_event and input_monitoring):
        return "readiness"
    if not paired:
        return "computers"
    if page_for_destination(last) in KEYS:
        return page_for_destination(last)
    return "overview"


def dots(accessibility, input_monitoring, link_key, dormant=False, needs_relaunch=False, post_event=True,
         listening_failed=False):
    """Pairing faults belong to Computers; missing Mac access belongs to Readiness."""
    marks = {}
    if not (accessibility and post_event and input_monitoring) or needs_relaunch:
        marks["readiness"] = "amber"
    if listening_failed:
        marks["readiness"] = "fault"
    if link_key == "token":
        marks["computers"] = "fault"
    if dormant:
        marks.update({"computers": "amber", "features": "amber"})
    return marks


def shortcut_only(settings):
    """Whether this shared desk profile explicitly selects shortcut-only mode."""
    desktops = [entry for entry in peerlist.desktops(settings.get("peers", []))
                if entry.get("in_use", True) is True and entry.get("left_out") is not True]
    return (len(desktops) > 0 and profiles.same_ways_on(settings)
            and profiles.crossing_mode(settings) == "shortcut")


def crossing_mode_visible(settings):
    """The mode belongs to a shared desk; local ways keep their individual controls."""
    return profiles.same_ways_on(settings) and bool(peerlist.desktops(settings.get("peers", [])))


local_wrap_document = desk_zones.local_wrap_document

# Saved zone jobs the desktop actions run. While they are off (feature_flags.BEAM_ENABLED) a screen
# shows such a job as Blocked; the saved zone itself is left untouched.
ACTION_JOB_KINDS = ("wrap", "next", "previous", "desktop", "shell")


def visible_job(job):
    """The job a screen may show: a saved action job reads as None (Blocked) while actions are off."""
    if (isinstance(job, dict) and job.get("kind") in ACTION_JOB_KINDS
            and not feature_flags.action_runs(job["kind"])):
        return None
    return job


def paint_zone_document(document, computer, display, path, job, *, zone_id,
                        notch_span=None, display_width_px=None):
    """Paint one shared desk zone while keeping the Mac notch outside the stroke."""
    return desk_zones.paint(document, computer, display, path, job, zone_id=zone_id,
                            notch_span=notch_span, display_width_px=display_width_px)


def notch_zone_document(document, computer, display, job):
    """Set a display's separate notch job without changing painted edge zones."""
    return desk_zones.set_notch(document, computer, display, job)


def local_zone_job_kinds(document, computer):
    """Return the local jobs shown while crossing edges are disabled."""
    return {(zone.get("job") or {}).get("kind") for zone in document.get("zones", [])
            if isinstance(zone, dict) and zone.get("computer") == computer}


def step(current, direction):
    """The page an arrow key moves to, stopping at either end of the list."""
    current = page_for_destination(current)
    index = KEYS.index(current) if current in KEYS else 0
    return KEYS[min(max(index + direction, 0), len(KEYS) - 1)]


# The Design page's styles and colours. The classic Glow and Beam come first and stay the default;
# the crossing effects follow in effects.DIRECTIONS order, each direction a row of quiet, medium
# and showpiece, and its three colour packs a row of swatches.
TODAY = N_("Light")
TODAY_STYLES = (
    ("glow", N_("Glow"), N_("A band of light that deepens the harder you push.")),
    ("beam", N_("Beam"), N_("A thin line with a comet of light running along it.")),
    ("aperture", N_("Aperture"), N_("A ring of light opens as you push and closes behind the arriving pointer.")),
)
INTENSITIES = {"quiet": N_("Quiet"), "medium": N_("Medium"), "showpiece": N_("Showpiece"), "classic": N_("Classic")}


def effects_load_error():
    """None when every crossing effect loads, else the exception: the Design page then offers only
    today's styles and colours rather than failing to build."""
    try:
        effects._load()
    except Exception as exc:
        return exc
    return None


def style_groups(with_effects=True):
    """[(group, [(style id, name, detail)])] for the style tiles."""
    with_effects = with_effects and effects_load_error() is None
    # Glow and Beam's detail is their kind, as an effect's is its intensity; what they do is said
    # under the preview.
    classic_styles = TODAY_STYLES if with_effects else TODAY_STYLES[:2]
    groups = [(tr(TODAY), [(value, tr(name), tr(INTENSITIES[effects.CLASSIC[value].intensity]))
                       for value, name, _blurb in classic_styles])]
    for _module, direction, effect_ids, _packs in effects.DIRECTIONS if with_effects else ():
        row = []
        for effect_id in effect_ids:
            fx = effects.effect(effect_id)
            row.append((effect_id, tr(fx.name), tr(INTENSITIES[fx.intensity])))
        groups.append((tr(direction), row))
    return groups


SIMPLE = N_("Simple")


def switch_style_groups(with_effects=True):
    """[(group, [(value, name, detail)])] for the style tiles in Switch mode: what a switch plays,
    effects.SWITCH_STYLES, with the effects grouped as the crossing's are."""
    simple = [("match", tr(N_("Same as crossing")), tr(N_("Plays Glow"))),
              ("locator", tr(N_("Ring")), tr(N_("Closes onto the pointer"))),
              ("random", tr(N_("Randomise")), tr(N_("Chooses an animation for each arrival")))]
    with_effects = with_effects and effects_load_error() is None
    aperture = [(tr(TODAY), [("aperture", tr(effects.CLASSIC["aperture"].name),
                              tr(INTENSITIES[effects.CLASSIC["aperture"].intensity]))])] if with_effects else []
    returns = [(tr(name), [(effect_id, tr(effects.effect(effect_id).name),
                             tr(INTENSITIES[effects.effect(effect_id).intensity]))
                            for effect_id in effect_ids])
                for _module, name, effect_ids, _packs in effects.SWITCH_DIRECTIONS] if with_effects else []
    return [(tr(SIMPLE), simple)] + aperture + style_groups(with_effects)[1:] + returns


FAMILY_CATEGORIES = (
    N_("All"), N_("Favourites"), N_("Light & Optics"), N_("Portals & Energy"),
    N_("Physical & Craft"), N_("Comic & Arcade"),
)
_FAMILY_CATEGORY = {
    "Light": "Light & Optics", "Two portals": "Portals & Energy", "Sparks": "Portals & Energy",
    "Knock-out burst": "Comic & Arcade", "Bubble": "Comic & Arcade",
    "Pipe pop": "Comic & Arcade", "Swirl gate": "Portals & Energy",
    "Ink splat": "Physical & Craft", "Lightning hop": "Portals & Energy",
    "Slingshot": "Portals & Energy", "Cartoon exits": "Comic & Arcade",
    "Charge": "Portals & Energy", "Pointer handoff": "Portals & Energy",
    "Membrane": "Physical & Craft",
    "Instrument": "Physical & Craft", "Folio": "Physical & Craft",
    "Selvedge": "Physical & Craft", "Rocket": "Portals & Energy",
}


def family_cards(with_effects=True):
    """Family records for the Design picker, in catalogue order."""
    return tuple((name, family_category(name), tuple(styles))
                 for name, styles in style_groups(with_effects))


def family_category(name):
    for source, category in _FAMILY_CATEGORY.items():
        if name in (source, tr(source)):
            return category
    return "Physical & Craft"


def filter_family_cards(cards, category="All", query="", favourites=()):
    """Apply the picker category, search and favourites filters without AppKit."""
    needle = str(query).strip().casefold()
    favourites = set(favourites)
    result = []
    for name, group, styles in cards:
        if category not in ("All", "Favourites") and group != category:
            continue
        matching = tuple(item for item in styles if needle in
                         " ".join((name, group, *item)).casefold())
        if not matching:
            continue
        if category == "Favourites" and name not in favourites:
            continue
        result.append((name, group, matching))
    return tuple(result)


COLOUR_NAMES = {"signal": N_("Signal"), "colourful": N_("Colourful"), "ocean": N_("Ocean"), "sunset": N_("Sunset"),
                "mono": N_("Mono"), "aurora": N_("Aurora")}


def colour_groups(today_colours, with_effects=True):
    """[(group, [(colour id, name)])] for the swatches; `today_colours` is crossing.GLOW_COLOURS."""
    return effects.colour_groups([(name, COLOUR_NAMES.get(name, name.capitalize())) for name in today_colours]
                                 + [("aurora", COLOUR_NAMES["aurora"])], with_effects)


def notch_style_applies(style):
    """A crossing effect draws the notch itself, so the notch style only matters under Glow and Beam."""
    return style not in effects.EFFECT_IDS


def share_sentence(holders, side, name):
    """Name the machines already using the side the chosen machine wants."""
    names = joined(holders)
    side_name = tr(SIDE_NAMES.get(side, side)).lower() if side in SIDE_NAMES else side
    if len(holders) == 1:
        return tr("{names} already crosses from the {side} edge of this Mac. The thirds you pick go to {name}; the rest stay with {holder}.").format(
            names=names, side=side_name, name=name, holder=holders[0])
    return tr("{names} already cross from the {side} edge of this Mac. The thirds you pick go to {name}; the rest stay where they are.").format(
        names=names, side=side_name, name=name)


# The ways in, in the Crossing page's order.
WAYS = ("shortcut", "edge", "part", "corner", "notch")
_EXCLUSIVE = {"edge": "part", "part": "edge"}


def toggle_way(methods, way, on):
    """The ways in after `way` is switched on or off. Edge and Part of the edge exclude each other:
    the whole edge already includes any part of it."""
    chosen = set(methods) - {way}
    if on:
        chosen = (chosen | {way}) - {_EXCLUSIVE.get(way)}
    return [name for name in WAYS if name in chosen]


MARK = 3.0
CORNER_MARK = 12.0


SIDES = ("left", "right", "top", "bottom")
SIDE_NAMES = {"left": N_("Left"), "right": N_("Right"), "top": N_("Top"), "bottom": N_("Bottom")}
PART_ORDER = ("start", "middle", "end")


def arrangement(width, height, side):
    """Where the two screens sit with one machine paired: (this, other) as (x, y, w, h)."""
    this, (other,) = diagram_layout(width, height, [(side, None)])
    return this, other


def placement(machine):
    """A machine as diagram_layout takes it: its side, and its first third when it crosses by Part
    of the edge."""
    parts = [PART_ORDER.index(part) for part in machine["parts"] if part in PART_ORDER]
    return machine["side"] if machine["side"] in SIDES else "", min(parts) if "part" in machine["methods"] and parts else None


def diagram_marks(this, machines):
    """What lights on this Mac's screen in the drawing. `machines` are dicts with `key`, `side`,
    `methods`, `parts`, `corner` and `chosen`. Returns (marks, notch): marks maps (key, "edge"),
    (key, "corner") and (key, "part", third) to (frame or None, tone or None), the tone "chosen"
    for the chosen machine's ways, "other" for another's, "track" for a third of the chosen
    machine's edge it does not use and no other machine does, and None for nothing lit; notch is
    the tone of the notch, or None."""
    held = {}
    for machine in machines:
        side, methods = machine["side"], machine["methods"]
        if side in SIDES and ("edge" in methods or "part" in methods):
            for part in PART_ORDER if "edge" in methods else machine["parts"]:
                held.setdefault((side, part), []).append(machine["key"])
    marks = {}
    for machine in machines:
        key, side, methods = machine["key"], machine["side"], machine["methods"]
        tone = "chosen" if machine["chosen"] else "other"
        placed = side in SIDES
        marks[(key, "edge")] = (side_mark(this, side) if placed else None, tone if placed and "edge" in methods else None)
        thirds = third_marks(this, side) if placed else {}
        for part in PART_ORDER:
            lit = None
            if placed and "part" in methods:
                if part in machine["parts"]:
                    lit = tone
                elif machine["chosen"] and not held.get((side, part)):
                    lit = "track"
            marks[(key, "part", part)] = (thirds.get(part), lit)
        marks[(key, "corner")] = (corner_mark(this, machine["corner"]), tone if "corner" in methods else None)
    notch = [machine["chosen"] for machine in machines if "notch" in machine["methods"]]
    return marks, ("chosen" if any(notch) else "other") if notch else None


_WHERE = {"left": N_("to the left of"), "right": N_("to the right of"), "top": N_("above"), "bottom": N_("below")}




def not_placed(machines):
    """The line under the drawing naming the machines with no side yet; "" when every one has one."""
    names = [machine["label"] for machine in machines if machine["side"] not in SIDES]
    return tr("Not placed yet: {names}").format(names=joined(names)) if names else ""


def arrangement_description(machines, sentence):
    """What VoiceOver reads for the drawing: where every machine is, then the chosen one's ways in."""
    where = [tr("{name} is {position} this Mac.").format(name=machine["label"], position=tr(_WHERE[machine["side"]])) if machine["side"] in SIDES
             else tr("{name} is not placed yet.").format(name=machine["label"]) for machine in machines]
    return " ".join(where + [sentence + "." if sentence else tr("No way in is on.")])


def send_items(peers, on, hide, live=lambda entry: True):
    """The menu bar's items for sending input with more than one machine to send to: (id, title,
    enabled) for each machine this Mac sends to, "Bring input back" on the one input is on (`on`). A
    machine whose link is down (`live`) is listed dimmed as unavailable: Beamer is not running there,
    or the machine is off or away. [] with one or none, where the one Send input item stands as it
    always has."""
    labels = peerlist.labels(peers, hide=hide)
    targets = [entry for entry in peers if entry.get("id") and entry.get("in_use", True) is True
               and entry.get("send") is True and entry.get("port") != 0]
    if len(targets) < 2:
        return []
    items = []
    for entry in targets:
        if entry["id"] == on:
            items.append((entry["id"], tr("Bring input back"), True))
        elif live(entry):
            items.append((entry["id"], tr("Send input to {name}").format(name=labels[entry['token']]), True))
        else:
            items.append((entry["id"], tr("{name} is unavailable").format(name=labels[entry['token']]), False))
    return items


def where_caption(label):
    """The caption of the side control: today's words with one machine, the chosen one's name with several."""
    return tr("Where {name} is").format(name=label) if label else tr("Where the other computer is")




def shown_side(side, machines):
    """The side the page shows for a machine. With one machine paired, or none, one not placed yet
    shows Right as it always has; with several, nothing, so no two default onto one side."""
    return side or ("right" if machines <= 1 else "")


def side_mark(screen, side):
    """The strip of `screen` along `side` that lights for the Edge way."""
    x, y, w, h = screen
    return {
        "left": (x, y, MARK, h),
        "right": (x + w - MARK, y, MARK, h),
        "top": (x, y, w, MARK),
        "bottom": (x, y + h - MARK, w, MARK),
    }[side]


def third_marks(screen, side, gap=2.0):
    """The three thirds of the side strip, start to end as return_edge.PARTS runs: top to bottom
    on a side edge, left to right along the top or bottom."""
    x, y, w, h = side_mark(screen, side)
    if side in ("left", "right"):
        length = (h - 2 * gap) / 3
        return {part: (x, y + index * (length + gap), w, length) for index, part in enumerate(("start", "middle", "end"))}
    length = (w - 2 * gap) / 3
    return {part: (x + index * (length + gap), y, length, h) for index, part in enumerate(("start", "middle", "end"))}


def corner_mark(screen, corner):
    x, y, w, h = screen
    size = CORNER_MARK
    vertical, horizontal = corner.split("_")
    return (x if horizontal == "left" else x + w - size, y if vertical == "top" else y + h - size, size, size)


def notch_mark(screen):
    x, y, w, _h = screen
    width = round(w * 0.2)
    return (x + (w - width) / 2, y, width, 6.0)


def crossing_state_sentence(paired, sending, connected, armed, paused, full_screen_app):
    """The Crossing page's line under Pause: why nothing can cross, first match wins, and only then
    whether crossing is on, held or paused."""
    if not paired:
        return tr("Pair a computer on Computers to use edges and the switching shortcut.")
    if not sending:
        return tr("No computer is driven by this Mac, so edges and the shortcut do nothing.")
    if not connected:
        return tr("Not connected to any computer, so edges and the shortcut do nothing yet.")
    if not armed:
        return tr("Only the shortcut is switched on; there is nothing to pause.")
    if paused:
        return tr("Pauses pointer crossing through this screen, including another computer's pointer. Shortcuts and jump keys still work. Resets when Beamer restarts.")
    if full_screen_app is not None:
        return tr("Held: an app is full screen.")
    return tr("On. Pause it to lean on an edge without switching.")


def crossing_state_blocked(paired, sending, connected):
    """Whether crossing_state_sentence is giving a reason nothing can cross."""
    return not (paired and sending and connected)


PLACES = {"edge": N_("the edge"), "corner": N_("a corner"), "notch": N_("the notch")}


def preview_place(methods):
    """Where the Design page's preview opens: the first of the pointer's ways in it can show, Part of
    the edge shown as the edge, or the edge when the only way in is the shortcut."""
    chosen = set(methods)
    for place, ways in (("edge", {"edge", "part"}), ("corner", {"corner"}), ("notch", {"notch"})):
        if chosen & ways:
            return place
    return "edge"


def place_note(style, place, methods, has_notch):
    """The line under the preview's Edge / Corner / Notch switch: why nothing would cross there, or
    how the chosen style plays there; empty when there is nothing to add."""
    if place == "notch" and not has_notch:
        return tr("This Mac has no notch, so this only shows how it would look.")
    ways = {"edge": {"edge", "part"}, "corner": {"corner"}, "notch": {"notch"}}[place]
    off = not set(methods) & ways
    if off:
        place_name = tr(PLACES[place])
        place_name = place_name[0].upper() + place_name[1:]
    else:
        place_name = ""
    if place != "notch":
        return tr("{place} is off. This is a preview. Turn it on in Crossing.").format(place=place_name) if off else ""
    if notch_style_applies(style):
        return tr("{place} is off. Turn it on in Crossing.").format(place=place_name) if off else ""
    name = effects.effect(style).name if effects.effect(style) is not None else "The effect"
    return (tr("{place} is off. Turn it on in Crossing. {name} uses its own notch animation.").format(place=place_name, name=name)
            if off else tr("{name} draws its own form round the notch.").format(name=name))


def design_target_choices(settings, *, hide=False):
    """The Design page's crossing targets from `settings`: `([(key, title)], {key: (peer id, way)})`,
    the default first, then one entry for each way the Crossing page has set."""
    peers = settings.get("peers", [])
    choices = [("default", tr("All crossings without a custom design"))]
    targets = {"default": (None, None)}
    for peer in peerlist.desktops(peers):
        peer_id = peer.get("id")
        if not peer_id:
            continue
        name = peerlist.label_for(peers, peer_id=peer_id, hide=hide) or tr("an unknown computer")
        configured = core_ways.ways(settings, peer_id)
        side = configured.get("side")
        methods = configured.get("methods", ())
        crossings = []
        if "edge" in methods and side:
            crossings.append(("edge:" + side, tr("{side} edge → {name}").format(
                side=tr(core_ways.EDGE_NAMES.get(side, side)), name=name)))
        if "part" in methods and side:
            for part in configured.get("parts", ()):
                crossings.append((f"part:{side}:{part}", tr("{side} edge · {part} → {name}").format(
                    side=tr(core_ways.EDGE_NAMES.get(side, side)), part=tr(part), name=name)))
        if "corner" in methods:
            for corner in configured.get("corners") or ([configured["corner"]] if configured.get("corner") else ()):
                crossings.append(("corner:" + corner, tr("{corner} → {name}").format(
                    corner=tr(core_ways.CORNER_NAMES.get(corner, corner)), name=name)))
        if "notch" in methods:
            crossings.append(("notch", tr("Top notch → {name}").format(name=name)))
        for way, title in crossings:
            key = f"crossing:{peer_id}:{way}"
            targets[key] = (peer_id, way)
            choices.append((key, title))
    return choices, targets


def design_target_for_mode(mode, target):
    """Only crossing designs can edit a directed target."""
    return (None, None) if mode in ("shortcut", "switch", "shake") else target


def notch_or_corner_only(methods):
    """The pointer's only ways in are the notch and/or a corner, so input arrives by their own side
    and Where the other machine is does not steer it."""
    chosen = set(methods)
    return bool(chosen & {"notch", "corner"}) and not chosen & {"edge", "part"}


def notch_or_corner_note(label):
    """The note under the side control while only the notch or a corner leads there; `label` is the
    chosen machine's with several paired, None with one."""
    if label:
        return tr("With only the notch or a corner on, input arrives by the notch's or corner's own side, so this choice does nothing on this Mac; {name}'s own push still follows it.").format(name=label)
    return tr("With only the notch or a corner on, input arrives by the notch's or corner's own side, so this choice does nothing on this Mac; the other computer's own push still follows it.")


def crossing_rows(methods):
    """Which Crossing modules show for these ways; Corner and the drag guard stay in place."""
    chosen = set(methods)
    pointer = bool(chosen & {"edge", "part", "corner", "notch"})
    return {
        # Where the other machine sits, which every way in uses: a crossing arrives by it, and with
        # only the shortcut on it is still that machine's edge that leads back here.
        "edge": True,
        "parts": bool(chosen & {"edge", "part"}),
        "corner": True,
        "dragging": True,
        "resistance": pointer,
        "shortcut": "shortcut" in chosen,
    }


def redact(text, hide):
    """Mask addresses and this Mac's host name when address hiding is on."""
    if not hide or not text:
        return text
    hostname = socket.gethostname()
    return display_identity.redact(text, hide, (hostname, hostname.partition(".")[0]))
