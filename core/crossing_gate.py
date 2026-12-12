"""Local crossing gates: physical modifier requirement and per-app crossing exclusions."""

import fnmatch
from typing import Optional

MODIFIERS = ("", "shift", "ctrl", "alt", "cmd")
DEFAULT_EXCLUDED_APPS = ()
MAX_EXCLUDED_APPS = 128
_GLOB_CHARS = frozenset("*?[")


def allows(required, held):
    if not isinstance(required, str) or required not in MODIFIERS:
        return False
    return not required or required in held or required + "_r" in held


def validate_exclusions(value):
    """Validate and deduplicate a list of crossing-excluded app patterns."""
    if not isinstance(value, (list, tuple)) or len(value) > MAX_EXCLUDED_APPS:
        raise ValueError("Use up to 128 excluded apps.")
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 255 or any(ord(c) < 32 for c in item):
            raise ValueError("Enter an app name, executable name or bundle ID.")
        cleaned = item.strip()
        folded = cleaned.casefold()
        if folded not in seen:
            seen.add(folded)
            result.append(cleaned)
    return result


def _candidates(identifier):
    if identifier is None:
        return ()
    if isinstance(identifier, str):
        cleaned = identifier.strip()
        return (cleaned,) if cleaned else ()
    if isinstance(identifier, (list, tuple, set, frozenset)):
        found = []
        seen = set()
        for item in identifier:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and cleaned.casefold() not in seen:
                    seen.add(cleaned.casefold())
                    found.append(cleaned)
        return tuple(found)
    return ()


def _strip_exe(text: str) -> str:
    return text[:-4] if text.endswith(".exe") and len(text) > 4 else text


def _matches_pattern(candidate: str, pattern: str) -> bool:
    cand = candidate.casefold()
    pat = pattern.casefold()
    if not cand or not pat:
        return False
    has_glob = any(ch in _GLOB_CHARS for ch in pat)
    if has_glob:
        if fnmatch.fnmatchcase(cand, pat):
            return True
        cand_stem = _strip_exe(cand)
        return cand_stem != cand and fnmatch.fnmatchcase(cand_stem, pat)
    if pat in cand:
        return True
    cand_stem = _strip_exe(cand)
    pat_stem = _strip_exe(pat)
    return pat_stem == cand_stem


def matched_exclusion(identifier, exclusions=()) -> Optional[str]:
    """Return the first matching pattern from `exclusions` for `identifier`, or None."""
    if not exclusions:
        return None
    candidates = _candidates(identifier)
    if not candidates:
        return None
    validated = validate_exclusions(exclusions)
    for pattern in validated:
        if any(_matches_pattern(candidate, pattern) for candidate in candidates):
            return pattern
    return None


def app_is_excluded(identifier, exclusions=()) -> bool:
    """Whether `identifier` (app name, bundle ID, executable or WM_CLASS) matches `exclusions`."""
    return matched_exclusion(identifier, exclusions) is not None


def _display_name(identifier) -> str:
    if isinstance(identifier, str):
        return identifier.strip() or "An app"
    if isinstance(identifier, (list, tuple)):
        items = [item.strip() for item in identifier if isinstance(item, str) and item.strip()]
    else:
        items = list(_candidates(identifier))
    if not items:
        return "An app"
    plain = [item for item in items if "." not in item]
    if plain:
        return plain[-1]
    no_exe = [item for item in items if not item.casefold().endswith(".exe")]
    if no_exe:
        return no_exe[0]
    return items[0]


def app_hold(
    *,
    hold_full_screen: bool = False,
    full_screen_app=None,
    foreground_app=None,
    excluded_apps=(),
) -> Optional[tuple]:
    """(reason, app name) for the app pausing edge crossings, reason "full_screen" or "excluded";
    None when crossing is allowed."""
    if hold_full_screen and isinstance(full_screen_app, str) and full_screen_app.strip():
        return "full_screen", full_screen_app.strip()
    target = foreground_app if foreground_app is not None else full_screen_app
    if excluded_apps and app_is_excluded(target, excluded_apps):
        return "excluded", _display_name(target)
    return None


def app_hold_reason(
    *,
    hold_full_screen: bool = False,
    full_screen_app=None,
    foreground_app=None,
    excluded_apps=(),
) -> Optional[str]:
    """Return the app name pausing edge crossings, or None when crossing is allowed."""
    hold = app_hold(hold_full_screen=hold_full_screen, full_screen_app=full_screen_app,
                    foreground_app=foreground_app, excluded_apps=excluded_apps)
    return hold[1] if hold is not None else None
