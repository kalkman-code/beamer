"""Vernier theming for the macOS sender.

Wraps tokens.py, the one home for every colour, size and face both apps draw with, so no hex value
is written twice. Two palettes, dark and light: `T` holds the one in use and is swapped in place, so
every reader of `T` and every colour from `colour()` follows a switch without being handed anything.
"""

from __future__ import annotations

from pathlib import Path
from functools import lru_cache

import AppKit
import objc

import tokens
from core import ui_font
from core.row_descriptions import SETTINGS_SIDEBAR_WIDTH

T: dict[str, str] = tokens.tokens()
PALETTE = tokens.PALETTE
PALETTE_LIGHT = tokens.PALETTE_LIGHT
APPEARANCES = tokens.APPEARANCES
UI_FONTS = tokens.UI_FONTS
PALETTES = tokens.PALETTES
TYPE = tokens.TYPE
RADIUS = tokens.RADIUS
TRACKING = tokens.TRACKING
MODULE_PADDING = tokens.MODULE_PADDING
RACK_GAP = tokens.RACK_GAP
MIN_WINDOW = tokens.MIN_WINDOW["mac"]

# Derived here rather than added to the shared tokens: the mock's negative tracking on the large
# display figures, the looser tracking on the mono permission state, and the peer name, which has
# to fit a third of the status module at 640.
TIGHT = {"status_word": -0.03, "readout": -0.04, "numeral": -0.05}
STATE_TRACKING = 0.06
PEER_SIZE = 17.0
PEER_SIZE_NARROW = 14.0
# The lit edge of the resistance preview's little screen at rest, so it reads as a screen and
# not as an empty field.
PREVIEW_REST = 0.18
# The sidebar and its pages. The sidebar gives up to 30pt toward the minimum window so the page
# keeps its width; the page title is the one large Hanken Grotesk line on each page. Padding is
# top, leading, bottom, trailing.
SIDEBAR_WIDTH = (150.0, float(SETTINGS_SIDEBAR_WIDTH))
SIDEBAR_WORD = 15.0
PAGE_TITLE = 26.0
PAGE_TITLE_NARROW = 22.0
PAGE_PADDING = (28.0, 32.0, 36.0, 32.0)
PAGE_PADDING_NARROW = (22.0, 22.0, 28.0, 22.0)
MODULE_GAP = 20.0

_sans = "SF Pro Text"
_mono = "SF Mono"
_font_choice = ui_font.DEFAULT
_fonts_registered = False
_available_families: set[str] | None = None
_seen_sans_families: set[str] = {"SF Pro Text"}
_seen_mono_families: set[str] = {"SF Mono", "Menlo"}

# NSFontManager's 0-15 weight scale, against the numeric weights the tokens name.
_MANAGER_WEIGHTS = {400: 5, 500: 6, 600: 8, 700: 9}
_SYSTEM_WEIGHTS = {
    400: AppKit.NSFontWeightRegular,
    500: AppKit.NSFontWeightMedium,
    600: AppKit.NSFontWeightSemibold,
    700: AppKit.NSFontWeightBold,
}

_FONT_SOURCE = Path(__file__).resolve().parent / "win_app" / "assets"


def _register_source_fonts() -> None:
    """The bundle carries the faces under ATSApplicationFontsPath, which macOS registers before the
    app runs. From source nothing does, so the same files the Windows receiver ships are
    registered for this process only."""
    global _fonts_registered
    if _fonts_registered:
        return
    try:
        import CoreText
        import Foundation
    except ImportError:
        return
    for name in tokens.FONT_FILES:
        path = _FONT_SOURCE / name
        if path.exists():
            CoreText.CTFontManagerRegisterFontsForURL(
                Foundation.NSURL.fileURLWithPath_(str(path)), CoreText.kCTFontManagerScopeProcess, None
            )
    _fonts_registered = True


def init_fonts(choice: str | None = None) -> None:
    global _available_families
    # Before the first family query: NSFontManager caches the family list on that call, so a face
    # registered after it never appears. In the bundle the source folder is absent and this does
    # nothing.
    _register_source_fonts()
    _available_families = set(AppKit.NSFontManager.sharedFontManager().availableFontFamilies())
    _clear_font_cache()
    set_ui_font(_font_choice if choice is None else choice, available=_available_families)


def ui_font_choice() -> str:
    return _font_choice


def set_ui_font(choice: str | None = None, *, available=None) -> bool:
    """Select the active UI font choice ('default', 'system', or 'readable') and resolve faces."""
    global _font_choice, _sans, _mono, _available_families
    mode = ui_font.normalise(_font_choice if choice is None else choice)
    families = available
    if families is None:
        if _available_families is None:
            _available_families = set(AppKit.NSFontManager.sharedFontManager().availableFontFamilies())
        families = _available_families
    new_sans, new_mono = ui_font.resolve(mode, platform="darwin", available=families)
    changed = (_font_choice != mode or _sans != new_sans or _mono != new_mono)
    if changed:
        _clear_font_cache()
    _font_choice = mode
    _sans = new_sans
    _mono = new_mono
    _seen_sans_families.add(_sans)
    _seen_mono_families.add(_mono)
    return changed


def sans() -> str:
    return _sans


def mono() -> str:
    return _mono


def _named(family: str, size: float, weight: int):
    return AppKit.NSFontManager.sharedFontManager().fontWithFamily_traits_weight_size_(
        family, 0, _MANAGER_WEIGHTS.get(weight, 5), size
    )


# NSFont objects are immutable and shared, so each face is looked up once per family, size and
# weight: building a settings page asked NSFontManager for the same few faces about a thousand
# times. The family is part of the key, so a UI font switch gets the new faces; registering
# fonts or switching clears the cache anyway, so a fallback taken before a face was registered
# is never kept.
_font_cache: dict = {}


def _clear_font_cache() -> None:
    _font_cache.clear()


def _tabular_nsfont(face, size: float):
    import CoreText

    descriptor = face.fontDescriptor().fontDescriptorByAddingAttributes_({
        AppKit.NSFontFeatureSettingsAttribute: [{
            AppKit.NSFontFeatureTypeIdentifierKey: CoreText.kNumberSpacingType,
            AppKit.NSFontFeatureSelectorIdentifierKey: CoreText.kMonospacedNumbersSelector,
        }]
    })
    return AppKit.NSFont.fontWithDescriptor_size_(descriptor, size) or face


def _is_tabular_nsfont(nsfont) -> bool:
    descriptor_fn = getattr(nsfont, "fontDescriptor", None)
    if not callable(descriptor_fn):
        return False
    descriptor = descriptor_fn()
    attrs_fn = getattr(descriptor, "fontAttributes", None)
    if not callable(attrs_fn):
        return False
    import CoreText

    features = (attrs_fn() or {}).get(AppKit.NSFontFeatureSettingsAttribute) or ()
    return any(
        item.get(AppKit.NSFontFeatureTypeIdentifierKey) == CoreText.kNumberSpacingType
        and item.get(AppKit.NSFontFeatureSelectorIdentifierKey) == CoreText.kMonospacedNumbersSelector
        for item in features
    )


def font(size: float, weight: int = 400, *, tabular: bool = False):
    key = ("sans", _sans, size, weight, bool(tabular))
    cached = _font_cache.get(key)
    if cached is not None:
        return cached
    mapped = ui_font.cleartype_weight(weight)
    if _sans == "SF Pro Text":
        face = AppKit.NSFont.systemFontOfSize_weight_(size, _SYSTEM_WEIGHTS[mapped])
    else:
        face = _named(_sans, size, mapped) or AppKit.NSFont.systemFontOfSize_weight_(size, _SYSTEM_WEIGHTS[mapped])
    if face is not None and tabular:
        face = _tabular_nsfont(face, size)
    if face is not None:
        _font_cache[key] = face
    return face


def mono_font(size: float | None = None, weight: int = 400):
    size = size if size is not None else TYPE["field_mono"]
    key = ("mono", _mono, size, weight)
    cached = _font_cache.get(key)
    if cached is not None:
        return cached
    mapped = ui_font.cleartype_weight(weight)
    if _mono == "SF Mono":
        face = AppKit.NSFont.monospacedSystemFontOfSize_weight_(size, _SYSTEM_WEIGHTS[mapped])
    else:
        face = _named(_mono, size, mapped) or AppKit.NSFont.monospacedSystemFontOfSize_weight_(
            size, _SYSTEM_WEIGHTS[mapped]
        )
    if face is not None:
        _font_cache[key] = face
    return face


def rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) / 255 for index in range(0, 6, 2))


_dark = True
_static: dict = {}
_dynamic: dict = {}


def is_dark() -> bool:
    return _dark


def set_dark(dark: bool) -> None:
    global _dark
    _dark = bool(dark)
    T.clear()
    T.update(tokens.PALETTE if _dark else tokens.PALETTE_LIGHT)


def wants_dark(choice: str, system_dark: bool) -> bool:
    """The palette an `appearance` setting asks for: its own, or the system's for "system"."""
    return {"dark": True, "light": False}.get(choice, bool(system_dark))


def system_dark() -> bool:
    """Whether macOS is in dark mode now. Read off the app, which Beamer never pins; only its settings
    window is ever given an appearance of its own."""
    appearance = AppKit.NSApplication.sharedApplication().effectiveAppearance()
    names = [AppKit.NSAppearanceNameAqua, AppKit.NSAppearanceNameDarkAqua]
    return appearance.bestMatchFromAppearancesWithNames_(names) == AppKit.NSAppearanceNameDarkAqua


def _resolved(name: str):
    key = (_dark, name)
    if key not in _static:
        role = ("well" if _dark else "panel") if name == "tile_hover" else name
        _static[key] = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb(T[role]), 1.0)
    return _static[key]


def colour(name: str):
    """A colour that resolves against the palette in use each time it is drawn, so a label, a field or
    a drawRect keeps up with a switch by being redrawn. It ignores the appearance AppKit offers: the
    window's appearance is set from the same choice, and a CGColor taken outside drawing would
    otherwise resolve against the system's."""
    if name not in _dynamic:
        _dynamic[name] = AppKit.NSColor.colorWithName_dynamicProvider_(None, lambda _appearance: _resolved(name))
    return _dynamic[name]


def cg(name: str, alpha: float = 1.0):
    """The palette colour as a CGColor, fixed at the palette in use: layers keep what they are given,
    so set one with `tint` if it must follow a switch."""
    return _resolved(name).colorWithAlphaComponent_(alpha).CGColor()


# A layer's palette colours are kept on the layer under these keys (CALayer stores any key) as
# "name" or "name@alpha", and a gradient's as "|"-joined, so `retint` can resolve them again.
_ROLES = {
    "background": "setBackgroundColor_",
    "border": "setBorderColor_",
    "shadow": "setShadowColor_",
    "fill": "setFillColor_",
    "stroke": "setStrokeColor_",
    "foreground": "setForegroundColor_",
}
_KEY = "beamerTint_"
# Python wrappers may disappear while their native layers remain alive.
_tinted_layers = AppKit.NSHashTable.weakObjectsHashTable()


def _spec(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    name, alpha = value
    return f"{name}@{alpha}"


def _cg_spec(spec: str):
    name, _, alpha = spec.partition("@")
    return cg(name, float(alpha) if alpha else 1.0)


def tint(layer, **roles) -> None:
    """Sets layer colours by palette name, `background="panel"` or `border=("signal", 0.4)`, and
    remembers them so `retint` can follow a switch. None clears the colour. `colours=[...]` sets a
    gradient's stops the same way."""
    held = dict(layer.valueForKey_(_KEY + "roles") or {})
    for role, value in roles.items():
        if role == "colours":
            specs = [_spec(item) for item in value]
            layer.setColors_([_cg_spec(spec) for spec in specs])
            held[role] = "|".join(specs)
            layer.setValue_forKey_(held[role], _KEY + role)
            continue
        spec = _spec(value)
        getattr(layer, _ROLES[role])(_cg_spec(spec) if spec else None)
        layer.setValue_forKey_(spec, _KEY + role)
        if spec is None:
            held.pop(role, None)
        else:
            held[role] = spec
    layer.setValue_forKey_(held, _KEY + "roles")
    _tinted_layers.addObject_(layer)


def _retint_layer(layer):
    for role, spec in (layer.valueForKey_(_KEY + "roles") or {}).items():
        if role == "colours":
            layer.setColors_([_cg_spec(item) for item in str(spec).split("|")])
        else:
            getattr(layer, _ROLES[role])(_cg_spec(str(spec)))


def retint(layer, *, seen=None) -> None:
    """Resolves every tinted colour on `layer` and its sublayers against the palette in use."""
    if seen is None:
        seen = set()
    identity = objc.pyobjc_id(layer)
    if identity in seen:
        return
    seen.add(identity)
    _retint_layer(layer)
    for sublayer in layer.sublayers() or ():
        retint(sublayer, seen=seen)


@lru_cache(maxsize=None)
def _colour_refresher(view_type):
    # A missing instance attribute asks PyObjC to search Objective-C methods. Most views
    # have no Python hook; resolve that once per class, including inherited hooks.
    for base in view_type.__mro__:
        if "refresh_colours" in vars(base):
            return getattr(view_type, "refresh_colours")
    return None


def repaint(view, *, seen=None, visible_only=False) -> None:
    """Brings a view tree up to the palette in use: tinted layers resolve again, views that keep a
    colour of their own get `refresh_colours()`, and everything redraws. The weak native registry
    covers detached layers too, without walking AppKit's unthemed backing-layer trees.
    When the window's native appearance changes, hidden views inherit it and redraw on reveal."""
    if seen is None:
        seen = set()
    if not seen:
        for layer in _tinted_layers.allObjects():
            _retint_layer(layer)
    if visible_only and view.isHidden():
        return
    identity = objc.pyobjc_id(view)
    if identity in seen:
        return
    seen.add(identity)
    refresh = _colour_refresher(type(view))
    if callable(refresh):
        refresh(view)
    view.setNeedsDisplay_(True)
    for subview in view.subviews() or ():
        repaint(subview, seen=seen, visible_only=visible_only)


@lru_cache(maxsize=None)
def _font_refresher(view_type):
    for base in view_type.__mro__:
        if "refresh_fonts" in vars(base):
            return getattr(view_type, "refresh_fonts")
    return None


def _weight_from_nsfont(nsfont) -> int:
    manager_weight = AppKit.NSFontManager.sharedFontManager().weightOfFont_(nsfont)
    if manager_weight <= 5:
        return 400
    if manager_weight <= 7:
        return 500
    if manager_weight == 8:
        return 600
    return 700


def _is_mono_nsfont(nsfont) -> bool:
    family = str(nsfont.familyName() or "")
    return (
        bool(nsfont.isFixedPitch())
        or ui_font.is_mono_family(family)
        or family in _seen_mono_families
    )


def _is_managed_nsfont(nsfont) -> bool:
    family = str(nsfont.familyName() or "")
    return (
        _is_mono_nsfont(nsfont)
        or ui_font.is_sans_family(family)
        or family in _seen_sans_families
        or family.startswith(".AppleSystemUI")
    )


def _refaced(nsfont):
    """The active face for a managed font at the same size and weight, or None to leave it."""
    if nsfont is None or not _is_managed_nsfont(nsfont):
        return None
    size, weight = float(nsfont.pointSize()), _weight_from_nsfont(nsfont)
    if _is_mono_nsfont(nsfont):
        return mono_font(size, weight)
    return font(size, weight, tabular=_is_tabular_nsfont(nsfont))


def refaced_attributed(text):
    """`text` with every managed font run in the active face, keeping colour, kerning and
    paragraph style; None when nothing in it changes. Labels draw attributed strings that carry
    their own font, which a view's setFont_ does not reach (#82)."""
    if text is None or not text.length():
        return None
    copy = text.mutableCopy()
    runs = []

    def collect(value, span, _stop):
        updated = _refaced(value)
        if updated is not None and not updated.isEqual_(value):
            runs.append((span, updated))

    copy.enumerateAttribute_inRange_options_usingBlock_(
        AppKit.NSFontAttributeName, AppKit.NSMakeRange(0, copy.length()), 0, collect)
    if not runs:
        return None
    for span, updated in runs:
        copy.addAttribute_value_range_(AppKit.NSFontAttributeName, updated, span)
    return copy


def _refaced_texts(view) -> list:
    """The view's attributed text in the active faces, read before setFont_ can flatten a label's
    mixed runs to one face: [(setter, text)], written back after it."""
    # respondsToSelector_ first: a PyObjC getattr miss costs a selector search, thousands per window.
    # Views keeping text in Python (widgets._PreviewCaption) refresh through their refresh_fonts hook.
    # Selectors here are Objective-C names: "setFont_" is a selector no view answers.
    found = []
    for getter, setter in (("attributedStringValue", "setAttributedStringValue:"),
                           ("attributedTitle", "setAttributedTitle:")):
        if not (view.respondsToSelector_(getter) and view.respondsToSelector_(setter)):
            continue
        try:
            updated = refaced_attributed(getattr(view, getter)())
        except Exception:
            continue
        if updated is not None:
            found.append((setter.replace(":", "_"), updated))
    return found


def refresh_fonts(view, *, seen=None, visible_only: bool = False) -> None:
    """Re-applies the active sans/mono faces across an open AppKit view tree while preserving
    each control's point size and weight."""
    if seen is None:
        seen = set()
    if visible_only and view.isHidden():
        return
    identity = objc.pyobjc_id(view)
    if identity in seen:
        return
    seen.add(identity)
    texts = _refaced_texts(view)
    if view.respondsToSelector_("font") and view.respondsToSelector_("setFont:"):
        current = view.font()
        if current is not None and _is_managed_nsfont(current):
            size = float(current.pointSize())
            weight = _weight_from_nsfont(current)
            updated = (mono_font(size, weight) if _is_mono_nsfont(current)
                       else font(size, weight, tabular=_is_tabular_nsfont(current)))
            if updated is not None:
                view.setFont_(updated)
    for setter, text in texts:
        getattr(view, setter)(text)
    if texts:
        view.invalidateIntrinsicContentSize()
    refresh = _font_refresher(type(view))
    if callable(refresh):
        refresh(view)
    view.setNeedsLayout_(True)
    view.setNeedsDisplay_(True)
    try:
        import closed_rows
    except ImportError:
        subviews = view.subviews() or ()
    else:
        subviews = closed_rows.subviews(view)
    for subview in subviews:
        refresh_fonts(subview, seen=seen, visible_only=visible_only)


def apply_ui_font(choice: str | None, *, view=None, visible_only: bool = False) -> bool:
    """Switch the active UI font and live-refresh `view` when provided."""
    changed = set_ui_font(choice)
    if view is not None:
        refresh_fonts(view, visible_only=visible_only)
    return changed


def appearance_named(dark: bool):
    return AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua)

# The longest a line of running text may get before it wraps, whatever the window width.
READING_WIDTH = tokens.READING_WIDTH


class AppearanceWatch(AppKit.NSObject):
    """Calls `callback()` whenever macOS switches between light and dark, by watching the app's
    effective appearance, which AppKit has already updated by the time it is told."""

    def initWithCallback_(self, callback):
        self = objc.super(AppearanceWatch, self).init()
        if self is None:
            return None
        self.callback = callback
        self._watching = True
        AppKit.NSApplication.sharedApplication().addObserver_forKeyPath_options_context_(
            self, "effectiveAppearance", AppKit.NSKeyValueObservingOptionNew, None
        )
        return self

    def observeValueForKeyPath_ofObject_change_context_(self, _path, _object, _change, _context):
        callback = self.callback
        if callback is not None:
            callback()

    def stop(self):
        self.callback = None
        if not self._watching:
            return
        self._watching = False
        AppKit.NSApplication.sharedApplication().removeObserver_forKeyPath_(self, "effectiveAppearance")
