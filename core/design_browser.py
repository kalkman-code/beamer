"""Local catalogue preferences; effect IDs survive translated family names."""

SETTING = "design_browser"
CATEGORIES = ("All", "Favourites", "Light & Optics", "Portals & Energy",
              "Physical & Craft", "Comic & Arcade")
DEFAULT_FAVOURITES = ("two_portals", "thread")


def read(settings, scope):
    saved = settings.get(SETTING, {})
    saved = saved.get(scope, {}) if isinstance(saved, dict) else {}
    saved = saved if isinstance(saved, dict) else {}
    favourites = saved.get("favourites", DEFAULT_FAVOURITES)
    if not isinstance(favourites, (list, tuple)):
        favourites = DEFAULT_FAVOURITES
    category = saved.get("category", "Favourites")
    seen_styles = saved.get("seen_styles", ())
    if not isinstance(seen_styles, (list, tuple)):
        seen_styles = ()
    return {"expanded": saved.get("expanded") is True,
            "category": category if category in CATEGORIES else "Favourites",
            "favourites": [key for key in favourites if isinstance(key, str)],
            "seen_styles": [key for key in seen_styles if isinstance(key, str)]}


def family_names(groups, state):
    keys = set(state["favourites"])
    return {name for name, entries in groups if any(key in keys for key, _label, _detail in entries)}


def featured_styles(groups, current, favourites=(), recent=(), limit=6):
    """Return the current style, recent additions, favourites, then catalogue leaders."""
    groups = tuple((name, tuple(entries)) for name, entries in groups)
    by_key = {key: entry for _name, entries in groups for entry in entries
              for key in (entry[0],)}
    chosen = []

    def add(key):
        if key in by_key and key not in {entry[0] for entry in chosen} and len(chosen) < limit:
            chosen.append(by_key[key])

    add(current)
    for key in recent:
        add(key)
    for name, entries in groups:
        if name in favourites and entries:
            add(entries[0][0])
    for _name, entries in groups:
        if entries:
            add(entries[0][0])
    return tuple(chosen)


def snapshot(groups, category, favourites, expanded, previous_favourites=(), seen_styles=()):
    available = {key for _name, entries in groups for key, _label, _detail in entries}
    retained = [key for key in previous_favourites if key not in available]
    return {"expanded": bool(expanded), "category": category,
            "favourites": retained + [entries[0][0] for name, entries in groups if name in favourites and entries],
            "seen_styles": list(dict.fromkeys(seen_styles))}


def playlist_styles(groups, favourites):
    from core import effects

    offered = set(effects.CLASSIC) | set(effects.EFFECT_IDS)
    return list(dict.fromkeys(key for name, entries in groups if name in favourites
                              for key, _label, _detail in entries if key in offered))


def shuffle_values(enabled, playlist, saved_styles=()):
    return {"surprise_style": bool(enabled), "surprise_colour": bool(enabled),
            "surprise_size": bool(enabled), "surprise_length": bool(enabled),
            "surprise_style_pool": "selected" if playlist is not None else "all",
            "surprise_styles": list(playlist if playlist is not None else saved_styles)}
