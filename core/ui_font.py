"""Local UI font preference and cross-platform family resolution.

Like `core.ui_zoom`, the UI font preference stays local to each computer and is never
synced across peers.
"""

from __future__ import annotations

from collections.abc import Collection
import sys

SETTING = "ui_font"
DEFAULT = "default"
CHOICES = ("default", "system", "readable")

BUNDLED_SANS = "Hanken Grotesk"
BUNDLED_MONO = "B612 Mono"

# Standard ClearType-safe numeric weights so Windows DirectWrite / GDI does not render thin
# or blurry synthetic weights for variable TrueType fonts at 100%/125% display scaling.
CLEARTYPE_WEIGHTS = (400, 500, 600, 700)

# Ordered Windows script fallback chain for faces whose glyphs only cover Latin (such as
# bundled Hanken Grotesk): Cyrillic and Greek come from Segoe UI, Simplified Chinese from
# Microsoft YaHei UI, Japanese from Yu Gothic UI, and Korean from Malgun Gothic, avoiding
# Qt/DirectWrite's legacy Tahoma, MS UI Gothic and SimSun defaults.
WINDOWS_SANS_FALLBACKS: tuple[str, ...] = (
    "Segoe UI",
    "Microsoft YaHei UI",
    "Yu Gothic UI",
    "Malgun Gothic",
)

# Ordered family candidates per platform and preference choice.
# On Windows and macOS the system entries name the OS UI typefaces; on Linux callers that
# query QFontDatabase.systemFont() pass it via system_sans/system_mono and fall back here.
_CANDIDATES: dict[str, dict[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "windows": {
        "default": (
            (BUNDLED_SANS, "Segoe UI"),
            (BUNDLED_MONO, "Consolas"),
        ),
        "system": (
            ("Segoe UI", "Arial"),
            ("Consolas", "Courier New"),
        ),
        "readable": (
            ("Verdana", "Tahoma", "Segoe UI"),
            ("Consolas", "Lucida Console"),
        ),
    },
    "mac": {
        "default": (
            (BUNDLED_SANS, "SF Pro Text"),
            (BUNDLED_MONO, "SF Mono", "Menlo"),
        ),
        "system": (
            ("SF Pro Text", "Helvetica Neue"),
            ("SF Mono", "Menlo"),
        ),
        "readable": (
            ("Verdana", "Helvetica Neue", "SF Pro Text"),
            ("Menlo", "SF Mono"),
        ),
    },
    "linux": {
        "default": (
            (BUNDLED_SANS, "Noto Sans", "Ubuntu", "Cantarell", "DejaVu Sans", "Liberation Sans", "Sans Serif"),
            (BUNDLED_MONO, "Noto Sans Mono", "Ubuntu Mono", "DejaVu Sans Mono", "Liberation Mono", "Monospace"),
        ),
        "system": (
            ("Sans Serif", "Noto Sans", "Ubuntu", "Cantarell", "DejaVu Sans", "Liberation Sans"),
            ("Monospace", "Noto Sans Mono", "Ubuntu Mono", "DejaVu Sans Mono", "Liberation Mono"),
        ),
        "readable": (
            ("DejaVu Sans", "Liberation Sans", "Noto Sans", "Sans Serif"),
            ("DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono", "Monospace"),
        ),
    },
}

# macOS provides SF Pro Text and SF Mono through NSFont.systemFontOfSize_weight_ and
# monospacedSystemFontOfSize_weight_, even though NSFontManager.availableFontFamilies()
# does not list them as named families.
_MAC_NATIVE_SYSTEM = frozenset(("SF Pro Text", "SF Mono"))

_KNOWN_SANS = (
    frozenset(
        name.casefold()
        for per_choice in _CANDIDATES.values()
        for sans_list, _mono_list in per_choice.values()
        for name in sans_list
    )
    | frozenset(name.casefold() for name in WINDOWS_SANS_FALLBACKS)
    | frozenset((".applesystemuifont", "system font", "sans-serif"))
)

_KNOWN_MONO = frozenset(
    name.casefold()
    for per_choice in _CANDIDATES.values()
    for _sans_list, mono_list in per_choice.values()
    for name in mono_list
) | frozenset((".applesystemuifontmonospaced", "monaco", "courier"))


def normalise(value) -> str:
    """Return a valid UI font choice key, falling back to 'default' on unknown or invalid input."""
    if not isinstance(value, str):
        return DEFAULT
    cleaned = value.strip().lower()
    return cleaned if cleaned in CHOICES else DEFAULT


def platform_key(platform: str | None = None) -> str:
    """Map a sys.platform value to 'windows', 'mac', or 'linux'."""
    raw = (sys.platform if platform is None else str(platform)).strip().lower()
    if raw.startswith("win"):
        return "windows"
    if raw == "darwin" or raw.startswith("mac"):
        return "mac"
    return "linux"


def candidates(choice: str | None = DEFAULT, platform: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ordered (sans_candidates, mono_candidates) for `choice` on `platform`."""
    return _CANDIDATES[platform_key(platform)][normalise(choice)]


def sans_fallbacks(family: str | None = BUNDLED_SANS, *, platform: str | None = None) -> tuple[str, ...]:
    """Return ordered script fallback families for `family` on `platform`.

    Bundled Hanken Grotesk lacks Cyrillic, Greek and CJK glyphs. On Windows, pairing it
    with Segoe UI, Microsoft YaHei UI, Yu Gothic UI and Malgun Gothic keeps non-Latin UI
    text off legacy Tahoma, MS UI Gothic and SimSun without changing Latin resolution.
    """
    if platform_key(platform) != "windows":
        return ()
    if not isinstance(family, str) or family.strip().casefold() != BUNDLED_SANS.casefold():
        return ()
    return WINDOWS_SANS_FALLBACKS


def family_chain(family: str, *, platform: str | None = None, monospace: bool = False) -> tuple[str, ...]:
    """Return the ordered `(primary, *fallbacks)` family list for `family` on `platform`."""
    if not isinstance(family, str):
        return ()
    cleaned = family.strip()
    if not cleaned:
        return ()
    if monospace:
        return (cleaned,)
    return _dedupe([cleaned, *sans_fallbacks(cleaned, platform=platform)])


def cleartype_weight(weight) -> int:
    """Snap numeric weights to ClearType-safe standard stops (400, 500, 600, 700)."""
    if isinstance(weight, bool) or not isinstance(weight, (int, float)):
        return 400
    value = int(round(weight))
    if value < 450:
        return 400
    if value < 550:
        return 500
    if value < 650:
        return 600
    return 700


def is_bundled(family: str | None) -> bool:
    """Whether `family` names one of Beamer's bundled Vernier typefaces."""
    if not isinstance(family, str):
        return False
    folded = family.strip().casefold()
    return folded in (BUNDLED_SANS.casefold(), BUNDLED_MONO.casefold())


def is_sans_family(family: str | None) -> bool:
    if not isinstance(family, str):
        return False
    return family.strip().casefold() in _KNOWN_SANS


def is_mono_family(family: str | None) -> bool:
    if not isinstance(family, str):
        return False
    return family.strip().casefold() in _KNOWN_MONO


def _clean_system_override(name: str | None, bundled: str) -> str | None:
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if not cleaned or cleaned.casefold() == bundled.casefold():
        return None
    return cleaned


def _dedupe(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            ordered.append(item)
    return tuple(ordered)


def _pick(
    options: tuple[str, ...],
    lookup: dict[str, str],
    *,
    allow_mac_native: bool,
    fallback: str,
) -> str:
    for name in options:
        if allow_mac_native and name in _MAC_NATIVE_SYSTEM:
            return name
        matched = lookup.get(name.casefold())
        if matched is not None:
            return matched
    return fallback


def resolve(
    choice: str | None = DEFAULT,
    *,
    platform: str | None = None,
    available: Collection[str] | None = None,
    system_sans: str | None = None,
    system_mono: str | None = None,
) -> tuple[str, str]:
    """Resolve `(sans_family, mono_family)` for `choice` on `platform`.

    When `available` is provided, the first available family in the candidate order is returned
    (treating macOS's native SF Pro Text / SF Mono system faces as always available on macOS).
    On Linux, `system_sans` and `system_mono` let Qt pass the desktop's own system font ahead
    of generic fallbacks.
    """
    mode = normalise(choice)
    plat = platform_key(platform)
    sans_base, mono_base = _CANDIDATES[plat][mode]
    sys_sans = _clean_system_override(system_sans, BUNDLED_SANS)
    sys_mono = _clean_system_override(system_mono, BUNDLED_MONO)

    sans_list = list(sans_base)
    mono_list = list(mono_base)
    if plat == "linux":
        if mode == "system":
            if sys_sans:
                sans_list.insert(0, sys_sans)
            if sys_mono:
                mono_list.insert(0, sys_mono)
        elif mode == "default":
            if sys_sans:
                sans_list.insert(1, sys_sans)
            if sys_mono:
                mono_list.insert(1, sys_mono)

    sans_options = _dedupe(sans_list)
    mono_options = _dedupe(mono_list)

    if available is None:
        return sans_options[0], mono_options[0]

    lookup = {
        name.strip().casefold(): name.strip()
        for name in available
        if isinstance(name, str) and name.strip()
    }
    allow_mac_native = plat == "mac"

    if plat == "linux" and mode == "system":
        # Fontconfig generic aliases ("Sans Serif", "Monospace") are not listed in
        # QFontDatabase.families(); prefer concrete installed families before falling back.
        sans_check = _dedupe([n for n in sans_options if n != "Sans Serif"])
        mono_check = _dedupe([n for n in mono_options if n != "Monospace"])
        sans_fallback = sys_sans or "Sans Serif"
        mono_fallback = sys_mono or "Monospace"
        return (
            _pick(sans_check, lookup, allow_mac_native=False, fallback=sans_fallback),
            _pick(mono_check, lookup, allow_mac_native=False, fallback=mono_fallback),
        )

    sans_fallback = "SF Pro Text" if allow_mac_native else sans_options[-1]
    mono_fallback = "SF Mono" if allow_mac_native else mono_options[-1]
    return (
        _pick(sans_options, lookup, allow_mac_native=allow_mac_native, fallback=sans_fallback),
        _pick(mono_options, lookup, allow_mac_native=allow_mac_native, fallback=mono_fallback),
    )
