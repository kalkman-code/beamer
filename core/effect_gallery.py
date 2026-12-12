"""Animation families are presentation only; stored and wire values remain exact effect IDs."""

import re

from . import effects
from .i18n import N_

SCOPES = ("crossing", "switch")
STEPPED = {("skin", "film", "rupture"), ("flint", "filings", "discharge"),
           ("crease", "pleat", "concertina"), ("thread", "weave", "jacquard"),
           ("rocket_spark", "rocket", "rocket_blast")}
INDEPENDENT = {"glow", "beam", "aperture", "match", "locator", "random"}
TYPE_TITLES = (N_("Light & Optics"), N_("Portals & Energy"),
               N_("Physical & Craft"), N_("Comic & Arcade"))
FAMILY_TYPE_IDS = {
    "glow": TYPE_TITLES[0], "beam": TYPE_TITLES[0], "aperture": TYPE_TITLES[0],
    "match": TYPE_TITLES[0], "locator": TYPE_TITLES[0],
    "random": TYPE_TITLES[3], "rule": TYPE_TITLES[0],
    "two_portals": TYPE_TITLES[1], "swirl_gate": TYPE_TITLES[1],
    "rocket_spark": TYPE_TITLES[1], "lightning_hop": TYPE_TITLES[1],
    "charge_orb": TYPE_TITLES[1], "skin": TYPE_TITLES[2], "flint": TYPE_TITLES[2],
    "crease": TYPE_TITLES[2], "thread": TYPE_TITLES[2], "circuit_run": TYPE_TITLES[2],
    "dissolve": TYPE_TITLES[2], "home_fold": TYPE_TITLES[2],
    "ko_burst": TYPE_TITLES[3], "bubble": TYPE_TITLES[3], "pipe_pop": TYPE_TITLES[3],
    "ink-splat": TYPE_TITLES[3], "slingshot": TYPE_TITLES[3], "trapdoor": TYPE_TITLES[3],
}


def groups(source):
    result = []
    for name, entries in source:
        entries = tuple(entries)
        if entries and all(key in INDEPENDENT for key, *_ in entries):
            result.extend((title, ((key, title, detail),)) for key, title, detail in entries)
        elif entries:
            result.append((name, entries))
    return result


def sections(source):
    grouped = {title: [] for title in TYPE_TITLES}
    more = []
    for family, entries in groups(source):
        title = family_type(family, entries)
        (grouped[title] if title is not None else more).append((family, entries))
    result = [(title, tuple(grouped[title])) for title in TYPE_TITLES if grouped[title]]
    if more:
        result.append((N_("More"), tuple(more)))
    return tuple(result)


def family_type(_name, entries=()):
    return FAMILY_TYPE_IDS.get(family_id(entries[0][0])) if entries else None


def representative(entries, selected=None):
    keys = [entry[0] for entry in entries]
    return selected if selected in keys else keys[len(keys) // 2]


def balanced_rows(items, columns):
    """Split a family row set evenly so the last row never strands one card."""
    items = tuple(items)
    if not items:
        return ()
    columns = max(1, int(columns))
    rows = (len(items) + columns - 1) // columns
    base, extra = divmod(len(items), rows)
    result = []
    offset = 0
    for row in range(rows):
        size = base + (row < extra)
        result.append(items[offset:offset + size])
        offset += size
    return tuple(result)


def adjustment(entries):
    keys = tuple(entry[0] for entry in entries)
    return "none" if len(keys) == 1 else "slider" if keys in STEPPED else "picker"


def family_id(style):
    for _module, _name, ids, _packs in effects.DIRECTIONS + effects.SWITCH_DIRECTIONS:
        if style in ids:
            return ids[0]
    return style


def clean_favourites(value):
    value = value if isinstance(value, dict) else {}
    result = {}
    for scope in SCOPES:
        ids = value.get(scope, [])
        ids = ids if isinstance(ids, (list, tuple)) else []
        result[scope] = list(dict.fromkeys(family_id(key) for key in ids[:256]
                                          if isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key)))
    return result


def valid_favourites(value):
    return isinstance(value, dict) and value == clean_favourites(value)


def migrated_favourites(raw):
    crossing = raw.get("crossing")
    crossing = crossing if isinstance(crossing, dict) else raw
    if "style_favourites" in crossing:
        return clean_favourites(crossing["style_favourites"])
    browser = raw.get("design_browser", {})
    browser = browser if isinstance(browser, dict) else {}
    return clean_favourites({scope: state.get("favourites", [])
                             for scope in SCOPES if isinstance(state := browser.get(scope), dict)})
