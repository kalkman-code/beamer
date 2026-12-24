"""Local crossing gates: physical modifier requirement and per-app crossing exclusions."""

import fnmatch
import ntpath
import time
from typing import Optional

from .i18n import N_, tr

BLOCKED = {
    "paused": N_("Crossing to {name} is paused. Choose Resume crossing in Beamer."),
    "drawing": N_("Drawing stops crossing to {name}. Finish drawing to cross."),
    "drag": N_("Drag protection stopped crossing to {name}. Release the mouse button and push again."),
    "full_screen": N_("Full-screen crossing is paused. Leave full screen to cross to {name}."),
    "excluded": N_("This app pauses crossing to {name}. Remove it from Pause edge crossing for these apps."),
    "modifier": N_("Crossing to {name} needs a key. Hold {key} while pushing through the edge."),
    "disabled": N_("Sending input to {name} is off. In Computers, change Input direction for {name}."),
    "offline": N_("Crossing to {name} is unavailable. Open Beamer on {name} to reconnect."),
    "held": N_("{name} just returned control. Wait a moment before crossing again."),
    "viewer": N_("The screen for {name} is unavailable. Choose the screen again in Crossing."),
    "display": N_("The display link to {name} is no longer active. Confirm the display in Crossing."),
    "driven": N_("Another computer is controlling this one. Bring input back before switching to {name}."),
    "starting": N_("Beamer is still starting. Try switching to {name} again when it connects."),
    "receive": N_("{name} isn't accepting input. On {name}, change Input direction in Computers."),
    "split": N_("Crossing to {name} needs both devices. In Keys & mouse, set Send from this computer to Keyboard and mouse."),
}


def explanation(reason, name, modifier="", *, mac=False):
    keys = {"shift": tr("Shift"), "ctrl": tr("Control"), "alt": tr("Option") if mac else tr("Alt"),
            "cmd": tr("Command") if mac else tr("Win")}
    return tr(BLOCKED[reason]).format(name=name, key=keys.get(modifier, modifier))


class BlockedPush:
    """A deliberate push at a configured edge, independent of actual crossing pressure."""

    def __init__(self):
        self.contact = None
        self.last = self.distance = 0
        self.shown = {}

    def allow(self, peer, reason, outward):
        now = time.monotonic()
        contact = (peer, reason)
        if self.contact != contact or now - self.last > .4 or outward <= 0:
            self.distance = 0
        self.contact, self.last = contact, now
        self.distance += max(0, outward)
        if self.distance < 40 or now - self.shown.get(contact, float("-inf")) < 30:
            return False
        self.shown[contact] = now
        return True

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
        raise ValueError(N_("Use up to 128 excluded apps."))
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 255 or any(ord(c) < 32 for c in item):
            raise ValueError(N_("Enter an app name, executable name or bundle ID."))
        cleaned = item.strip()
        folded = cleaned.casefold()
        if folded not in seen:
            seen.add(folded)
            result.append(cleaned)
    return result


def migrate_exclusions(settings):
    """Move the former app-pause list into the existing local exclusion setting."""
    crossing = settings.get("crossing")
    if not isinstance(crossing, dict):
        crossing = {}
    legacy_nested = crossing.pop("pause_while_frontmost", None)
    legacy = settings.pop("pause_while_frontmost", legacy_nested)
    nested = crossing.pop("crossing_excluded_apps", None)
    if "crossing_excluded_apps" not in settings:
        if nested is not None:
            settings["crossing_excluded_apps"] = nested
        elif legacy is not None:
            settings["crossing_excluded_apps"] = legacy
    return settings


def app_pause_status(name):
    return tr("Crossing paused while {name} is in front.").format(name=name) if name else ""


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
    # Full Windows executable paths identify a particular installation. Keep name
    # and wildcard matching on the separate process-name candidates.
    if ntpath.isabs(cand) or ntpath.isabs(pat):
        if not (ntpath.isabs(cand) and ntpath.isabs(pat)):
            return False
        cand, pat = ntpath.normpath(cand), ntpath.normpath(pat)
        return cand == pat or (any(ch in _GLOB_CHARS for ch in pat) and fnmatch.fnmatchcase(cand, pat))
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
        return identifier.strip() or tr("An app")
    if isinstance(identifier, (list, tuple)):
        items = [item.strip() for item in identifier if isinstance(item, str) and item.strip()]
    else:
        items = list(_candidates(identifier))
    if not items:
        return tr("An app")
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
