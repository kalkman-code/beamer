"""Vernier light/dark theming, with Windows contrast colours taking precedence.

Widgets opt into a component with a `vernier` property set before the stylesheet is applied, or
re-polished with `repolish(widget)` after it changes. QSS cannot express letter spacing, so the
tracked labels and the big numerals take a QFont. The base face is the application font, never a
QWidget rule: a stylesheet font-size beats every QFont set on a widget beneath it.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import sys
import weakref

import titlebar
import tokens
from core import ui_font, ui_text_size

_OVERRIDE_LOG = logging.getLogger("beamer.qt_override")
# What a guarded override answers when even the base class cannot, so Qt still receives a value
# of the type it expects.
_OVERRIDE_FALLBACK = {
    "event": False, "eventFilter": False, "nativeEventFilter": (False, 0), "hasHeightForWidth": False,
    "heightForWidth": -1, "minimumHeightForWidth": -1, "count": 0, "childCount": 0,
    "indexOfChild": -1, "text": "", "actionNames": [], "focusNextPrevChild": False, "hitButton": False,
}
_OVERRIDE_SIZES = frozenset(("sizeHint", "minimumSizeHint", "minimumSize", "maximumSize"))


def qt_override(method):
    """Keeps every exception inside a Python override of a Qt virtual method.

    Under PySide 6.12 an exception that escapes an override stays pending in C++, and Shiboken
    then drops one reference to the next Python override it looks up. Each override function is
    held only by its class, so one loss frees it and a later call, such as a palette change,
    crashes the process. The guard logs the exception with its traceback and answers with the
    base class's result instead.
    """
    name = method.__name__

    @functools.wraps(method)
    def guarded(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        # BaseException too: a KeyboardInterrupt or SystemExit left pending does the same damage.
        except BaseException:
            _OVERRIDE_LOG.exception("%s.%s raised inside Qt", type(self).__qualname__, name)
        owner = next((klass for klass in type(self).__mro__ if vars(klass).get(name) is guarded), None)
        try:
            return getattr(super(owner, self), name)(*args, **kwargs)
        except BaseException:
            _OVERRIDE_LOG.exception("Base %s for %s also failed", name, type(self).__qualname__)
        if name in _OVERRIDE_SIZES:
            from PySide6.QtCore import QSize

            return QSize()
        return _OVERRIDE_FALLBACK.get(name)

    guarded.qt_override = True
    return guarded

# Swapped in place by set_dark(), never reassigned, so a widget that took a reference to P (the
# stylesheet template's `values = dict(P)` included) sees the new palette without being rebuilt.
P = dict(tokens.PALETTE)
_dark = True
_high_contrast = None
TYPE = tokens.TYPE
RADIUS = tokens.RADIUS
UI_FONTS = tokens.UI_FONTS
_appearance_event_filter = None
_appearance_main_window = None

_sans = "Segoe UI"
_sans_chain: tuple[str, ...] = ("Segoe UI",)
_mono = "Consolas"
_font_choice = ui_font.DEFAULT
_text_size = ui_text_size.DEFAULT
_registered_font_paths: dict[str, set[str]] = {}
_registered_substitutions: set[str] = set()
_bundled_loaded: set[str] = set()
_seen_sans_families: set[str] = {"Segoe UI", tokens.UI_FAMILY}
_seen_mono_families: set[str] = {"Consolas", tokens.MONO_FAMILY}

# The heading size inside a module (the Windows status word, 22px, between body and status_word_narrow).
HEADING = 22.0

SIDEBAR_WIDTH = 176

# The pairing code sits beside the countdown and the Pair button, in a page narrowed by the
# sidebar -- tokens.TYPE["code"] (92px, shared with the Mac's own pairing card) does not fit
# that row at 640 wide, so this page uses its own smaller size.
PAIRING_CODE = 34.0
PAIRING_ENTRY = 20.0

# One tone per receiver state, shared by the LED, the tray dot and the heading.
STATE_TONE = {
    "connected": "signal",
    "waiting": "amber",
    "stopped": "off",
    "error": "fault",
}


def assets_dir() -> str:
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        return os.path.join(base, "assets")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def _system_qt_families() -> tuple[str | None, str | None]:
    """Read Qt's native system UI and monospace families when QGuiApplication is active."""
    try:
        from PySide6.QtGui import QFontDatabase, QGuiApplication
    except ImportError:
        return None, None
    if QGuiApplication.instance() is None:
        return None, None
    general = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family().strip()
    fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family().strip()
    return general or None, fixed or None


def _available_qt_families() -> set[str] | None:
    """All font families currently available to Qt (installed + bundled assets)."""
    available = set(_bundled_loaded)
    try:
        from PySide6.QtGui import QFontDatabase, QGuiApplication
    except ImportError:
        return available or None
    if QGuiApplication.instance() is not None:
        available.update(QFontDatabase.families())
    return available or None


def _register_font_fallbacks(*, platform: str | None = None) -> tuple[str, ...]:
    """Register Windows Cyrillic, Greek and CJK fallbacks for bundled Hanken Grotesk."""
    from PySide6.QtGui import QFont

    family = ui_font.BUNDLED_SANS
    fallbacks = ui_font.sans_fallbacks(family, platform=platform)
    if fallbacks:
        existing = list(QFont.substitutes(family))
        wanted_keys = {name.casefold() for name in fallbacks}
        ordered = list(fallbacks) + [name for name in existing if name.casefold() not in wanted_keys]
        if [name.casefold() for name in existing] != [name.casefold() for name in ordered]:
            QFont.removeSubstitutions(family)
            QFont.insertSubstitutions(family, ordered)
        _registered_substitutions.add(family)
    elif family in _registered_substitutions:
        QFont.removeSubstitutions(family)
        _registered_substitutions.discard(family)
    return fallbacks


def init_fonts(choice: str | None = None, *, platform: str | None = None) -> None:
    """Loads the bundled faces and resolves the active UI font choice. A bundled face that
    fails to load falls back cleanly to the platform's system UI font."""
    global _bundled_loaded
    from PySide6.QtGui import QFontDatabase

    loaded: set[str] = set()
    directory = assets_dir()
    for name in tokens.FONT_FILES:
        path = os.path.join(directory, name)
        if not os.path.exists(path):
            continue
        cached = _registered_font_paths.get(path)
        if cached is None:
            handle = QFontDatabase.addApplicationFont(path)
            cached = set(QFontDatabase.applicationFontFamilies(handle)) if handle != -1 else set()
            if handle != -1:
                _registered_font_paths[path] = cached
        loaded.update(cached)
    _bundled_loaded = loaded
    _register_font_fallbacks(platform=platform)
    set_ui_font(_font_choice if choice is None else choice, platform=platform)


def ui_font_choice() -> str:
    return _font_choice


def ui_text_size_choice() -> str:
    """The text size in use: 'standard' whatever is saved while the feature is off."""
    return _text_size


def set_ui_text_size(choice: str | None) -> bool:
    """Select the text size for faces made from now on; `apply_ui_text` changes the ones on show."""
    global _text_size
    chosen = ui_text_size.active(choice)
    changed, _text_size = chosen != _text_size, chosen
    return changed


def text_px(size: float) -> int:
    """The pixels type size `size` is drawn at: for a style sheet, or a box measured in type."""
    return ui_text_size.pixels(size, _text_size)


def grow_with_text(size: float) -> int:
    """A box or row height drawn around body text, `size` pixels at Standard, with room for the
    taller line of a larger text size. Use it where a height is a number and not a measurement."""
    return round(size) + round(1.3 * (text_px(TYPE["body"]) - round(TYPE["body"])))


def widen_with_text(width: float) -> int:
    """A width chosen around body text, `width` pixels at Standard, in step with the text size."""
    return round(width * text_px(TYPE["body"]) / round(TYPE["body"]))


def set_ui_font(choice: str | None = None, *, platform: str | None = None, available=None) -> bool:
    """Select the active UI font choice ('default', 'system', or 'readable') and resolve faces."""
    global _font_choice, _sans, _sans_chain, _mono
    mode = ui_font.normalise(_font_choice if choice is None else choice)
    sys_sans, sys_mono = _system_qt_families()
    families = _available_qt_families() if available is None else available
    new_sans, new_mono = ui_font.resolve(
        mode,
        platform=platform,
        available=families,
        system_sans=sys_sans,
        system_mono=sys_mono,
    )
    new_sans_chain = ui_font.family_chain(new_sans, platform=platform, monospace=False) or (new_sans,)
    changed = (
        _font_choice != mode
        or _sans != new_sans
        or _sans_chain != new_sans_chain
        or _mono != new_mono
    )
    _font_choice = mode
    _sans = new_sans
    _sans_chain = new_sans_chain
    _mono = new_mono
    _seen_sans_families.add(_sans)
    _seen_mono_families.add(_mono)
    return changed


def sans() -> str:
    return _sans


def sans_families() -> tuple[str, ...]:
    return _sans_chain


def mono() -> str:
    return _mono


def colour(name: str) -> str:
    return P[name]


def selected_ink() -> str:
    return _high_contrast["highlight_text"] if _high_contrast else P["ground"]


def set_dark(dark: bool) -> bool:
    """Updates colours in place; Windows contrast themes override the app's appearance choice."""
    global _dark, _high_contrast
    contrast = system_high_contrast()
    palette = dict(tokens.PALETTE if dark else tokens.PALETTE_LIGHT)
    if contrast:
        from PySide6.QtGui import QColor

        palette = {key: contrast["text"] for key in palette}
        palette.update({key: contrast["window"] for key in ("ground", "panel", "well", "signal_dim")})
        dark = QColor(contrast["window"]).lightnessF() < QColor(contrast["text"]).lightnessF()
    changed = _dark != dark or P != palette or _high_contrast != contrast
    _dark = dark
    _high_contrast = contrast
    P.clear()
    P.update(palette)
    return changed


def system_high_contrast() -> dict[str, str] | None:
    """Reads the user's contrast colours without changing any Windows setting."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class HIGHCONTRAST(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                        ("lpszDefaultScheme", wintypes.LPWSTR)]

        value = HIGHCONTRAST()
        value.cbSize = ctypes.sizeof(value)
        user32 = ctypes.windll.user32
        if not user32.SystemParametersInfoW(0x0042, value.cbSize, ctypes.byref(value), 0) or not value.dwFlags & 1:
            return None
        colours = {}
        for name, role in (("window", 5), ("text", 8), ("highlight", 13), ("highlight_text", 14), ("disabled", 17)):
            colour = user32.GetSysColor(role)
            colours[name] = f"#{colour & 255:02x}{(colour >> 8) & 255:02x}{(colour >> 16) & 255:02x}"
        return colours
    except (AttributeError, OSError):
        return None


def is_dark() -> bool:
    return _dark


def wants_dark(choice: str, system_dark: bool) -> bool:
    """What the `appearance` setting means for `set_dark`: "dark" and "light" are absolute,
    "system" and anything unrecognised follow the system."""
    if choice == "dark":
        return True
    if choice == "light":
        return False
    return system_dark


def system_dark() -> bool:
    """The system's own light/dark choice. AppsUseLightTheme, not the taskbar's
    SystemUsesLightTheme, which Windows lets disagree with it -- this window is an app."""
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            ) as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        pass
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        return True
    from PySide6.QtCore import Qt

    return app.styleHints().colorScheme() == Qt.ColorScheme.Dark


def watch_system(callback) -> None:
    """Refreshes light/dark and Windows contrast colours when the system theme changes."""
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        return
    hints = app.styleHints()
    if hasattr(hints, "colorSchemeChanged"):
        hints.colorSchemeChanged.connect(lambda _scheme: callback())
    if sys.platform == "win32":
        from ctypes import wintypes
        from PySide6.QtCore import QAbstractNativeEventFilter, QTimer

        class ContrastWatcher(QAbstractNativeEventFilter):
            @qt_override
            def nativeEventFilter(self, event_type, message):
                if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    native = wintypes.MSG.from_address(int(message))
                    if native.message in (0x0015, 0x001A, 0x031A):
                        QTimer.singleShot(0, callback)
                return False, 0

        watcher = ContrastWatcher()
        app.installNativeEventFilter(watcher)
        # Qt does not own native event filters; keep each window's watcher alive with the app.
        watchers = getattr(app, "_beamer_theme_watchers", [])
        watchers.append(watcher)
        app._beamer_theme_watchers = watchers


def state_tone(state: str) -> str:
    return STATE_TONE.get(state, "off")


def state_colour(state: str) -> str:
    return P[state_tone(state)]


def _is_variable_family(family: str) -> bool:
    folded = family.strip().casefold()
    return any(folded == name.casefold() for name in tokens.VARIABLE_FAMILIES)


def apply_tabular_figures(face) -> bool:
    """Enable OpenType tabular figures (`tnum`) on `face`; return True if changed."""
    from PySide6.QtGui import QFont

    if not hasattr(face, "setFeature") or not hasattr(QFont, "Tag"):
        return False
    tag = QFont.Tag("tnum")
    if face.featureValue(tag) == 1:
        return False
    face.setFeature(tag, 1)
    return True


def _apply_font_rendering(face, family: str, weight: int, *, monospace: bool = False, tabular: bool = False):
    from PySide6.QtGui import QFont

    mapped = ui_font.cleartype_weight(weight)
    if monospace:
        face.setStyleHint(QFont.StyleHint.Monospace)
    face.setWeight(QFont.Weight(mapped))
    if tabular:
        apply_tabular_figures(face)
    if _is_variable_family(family):
        # HankenGrotesk-Variable.ttf has no TrueType hinting tables (no fpgm/cvt) even though
        # its gasp table advertises gridfit. Disabling hinting keeps stems crisp and even on
        # 100%/125% Windows displays under DirectWrite/ClearType.
        face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        face.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    else:
        face.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
        face.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
    return face


def _qss_font_family(families: tuple[str, ...]) -> str:
    return ", ".join(f'"{name}"' for name in families)


def _apply_families(face, families: tuple[str, ...]) -> None:
    if families:
        face.setFamilies(list(families))


def font(size: float, weight: int = 400, *, tabular: bool = False, exact: bool = False):
    """The interface face at type size `size`, drawn at the chosen text size. `exact` draws those
    pixels whatever the choice, for text fitted to a shape, such as a screen on a map."""
    from PySide6.QtGui import QFont

    face = QFont(_sans)
    _apply_families(face, _sans_chain)
    face.setPixelSize(max(1, round(size)) if exact else text_px(size))
    return _apply_font_rendering(face, _sans, weight, monospace=False, tabular=tabular)


def mono_font(size: float, weight: int = 400, *, exact: bool = False):
    from PySide6.QtGui import QFont

    face = QFont(_mono)
    face.setFamilies([_mono])
    face.setPixelSize(max(1, round(size)) if exact else text_px(size))
    return _apply_font_rendering(face, _mono, weight, monospace=True)


def fitted_font(size: float, weight: int = 400, *, height: float, width: float | None = None,
                text: str = "", mono: bool = False):
    """The face for text painted in a fixed box: the chosen text size, or the largest below it
    that fits `height` and, given `text`, `width`. Never below Standard, which the box was drawn for."""
    from PySide6.QtGui import QFontMetrics

    make = mono_font if mono else font
    standard = max(1, round(size))
    for pixels in range(text_px(size), standard, -1):
        face = make(pixels, weight, exact=True)
        metrics = QFontMetrics(face)
        if metrics.height() <= height and (width is None or metrics.horizontalAdvance(text) <= width):
            return face
    return make(standard, weight, exact=True)


def _retarget_qfont(current, *, monospace: bool, drawn_at: str | None = None):
    """`current` in the active face; from text size `drawn_at` to the active one when given."""
    from PySide6.QtGui import QFont

    family = _mono if monospace else _sans
    updated = QFont(current)
    _apply_families(updated, (_mono,) if monospace else _sans_chain)
    drawn = current.pixelSize()
    if drawn_at is not None and drawn > 0:
        pixels = text_px(ui_text_size.logical(drawn, drawn_at))
        if pixels != drawn:
            updated.setPixelSize(pixels)
            if current.letterSpacingType() == QFont.SpacingType.AbsoluteSpacing and current.letterSpacing():
                updated.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,
                                         current.letterSpacing() * pixels / drawn)
    tabular = (hasattr(current, "featureValue") and hasattr(QFont, "Tag")
               and current.featureValue(QFont.Tag("tnum")) == 1)
    return _apply_font_rendering(updated, family, int(current.weight()), monospace=monospace, tabular=tabular)


def keep_width_floor(widget, measure, *, fixed: bool = False) -> None:
    """Give `widget` the width `measure()` returns, as its minimum (or fixed) width, now and again
    after each live font switch. A floor measured once from text kept the old face's width until
    a fresh start, wider or narrower than the text it holds (windows-82)."""
    widget.__dict__["_font_width_floor"] = (measure, fixed)
    _apply_width_floor(widget)


def _apply_width_floor(widget) -> None:
    # Read through __dict__: a miss through getattr takes PySide's slow path on every widget.
    entry = widget.__dict__.get("_font_width_floor")
    if entry is None:
        return
    measure, fixed = entry
    width = measure()
    if fixed:
        if widget.minimumWidth() != width or widget.maximumWidth() != width:
            widget.setFixedWidth(width)
    elif widget.minimumWidth() != width:
        widget.setMinimumWidth(width)


def _managed_face(current) -> bool | None:
    """Whether `current` is one of Beamer's monospace faces (True), its sans (False) or neither (None)."""
    from PySide6.QtGui import QFont

    family = current.family()
    if (current.styleHint() == QFont.StyleHint.Monospace or current.fixedPitch()
            or ui_font.is_mono_family(family) or family in _seen_mono_families):
        return True
    return False if ui_font.is_sans_family(family) or family in _seen_sans_families else None


def _every_widget(roots) -> list:
    """`roots` and everything under them, each parent before its children."""
    from PySide6.QtWidgets import QWidget

    return [widget for root in roots for widget in (root, *root.findChildren(QWidget))]


def _application_roots(app) -> list:
    """Every tree of widgets in the process: windows, panels, popups, and a settings page held
    in the zoom view's scene, which no window lists among its children."""
    return [window for window in app.topLevelWidgets() if window.parentWidget() is None]


def _explicit_faces(widgets) -> list:
    """Each widget with a Beamer face of its own, with that face as it is drawn now."""
    from PySide6.QtCore import Qt

    faces = []
    for widget in widgets:
        if widget.testAttribute(Qt.WidgetAttribute.WA_SetFont):
            current = widget.font()
            monospace = _managed_face(current)
            if monospace is not None:
                faces.append((widget, current, monospace))
    return faces


def run_font_hooks(root) -> None:
    """Re-measure everything under `root` that was measured from text. See `_remeasure`."""
    _remeasure((root,))


def _run_font_hook(widget) -> None:
    refresh = getattr(widget, "refresh_fonts", None)
    if callable(refresh):
        refresh()


def _measure_safely(widget, measure) -> None:
    """Run `measure(widget)` and keep a failure to that widget: a switch covers the whole process,
    and one page's fault must not leave every page after it in the old face."""
    from shiboken6 import isValid

    try:
        measure(widget)
    except Exception as error:
        # A row taken out of its page outlives the control it named, until it is collected.
        dismantled = isinstance(error, RuntimeError) and "already deleted" in str(error)
        if not dismantled:
            _OVERRIDE_LOG.exception("%s could not be measured in the new font",
                                    type(widget).__name__ if isValid(widget) else "A closed control")


def _remeasure(roots) -> None:
    """Lay out everything under `roots` again in the faces now showing.

    Three things were decided from the old text: width floors (`keep_width_floor`), whatever a
    `refresh_fonts` hook measured, and every layout a widget chose in `resizeEvent` or a Resize
    event filter. Widths rarely change with the font, so Qt sends no Resize and that last kind
    kept the old arrangement: the App mixer button sat in the wrong place until the window was
    resized. So each widget is sent its own size again. No page has to ask for it, and a widget
    needs a `refresh_fonts` hook only for a measurement it does not repeat in `resizeEvent`.

    Hooks run after every face is set, children before parents (#82, #48): a parent reads hints its
    children have already re-measured, so an option row decides whether to stack from its segmented
    control's new width (windows-82). A child that stacks on the replayed Resize then changes its
    parent's choice, hence the second round.

    A widget Qt still owes a Resize, because its page has not been shown at this size, is left to
    that one; its size now is not the size it will have.
    """
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QResizeEvent
    from shiboken6 import isValid

    for _round in range(2):
        widgets = _every_widget(roots)
        for widget in reversed(widgets):
            # A hook or a replayed resize may rebuild rows, and take a widget later in this list.
            if isValid(widget):
                _measure_safely(widget, _apply_width_floor)
                _measure_safely(widget, _run_font_hook)
        for widget in widgets:
            if isValid(widget):
                widget.updateGeometry()
                widget.update()
        for widget in reversed(widgets):
            if isValid(widget) and not widget.testAttribute(Qt.WidgetAttribute.WA_PendingResizeEvent):
                QCoreApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)


def keep_text_style(widget, build) -> None:
    """Give `widget` the style sheet `build()` returns, now and again after each live font or text
    size switch. A sheet that spells out a face or a size keeps the old one until it is rebuilt."""
    widget.__dict__["_text_style"] = build
    _apply_text_style(widget)


def _apply_text_style(widget) -> None:
    build = widget.__dict__.get("_text_style")
    if build is not None:
        sheet = build()
        if widget.styleSheet() != sheet:
            widget.setStyleSheet(sheet)


def refresh_fonts(root) -> None:
    """Give every explicit face under `root` the active family, then lay `root` out again."""
    for widget, face, monospace in _explicit_faces(_every_widget((root,))):
        widget.setFont(_retarget_qfont(face, monospace=monospace))
    _remeasure((root,))


def adopt_ui_font(root) -> int:
    """Give every text control under `root` that still shows an old face the active one, explicitly.

    A fresh start reads the saved font choice after main() set the application font in the default
    face. Controls whose face the stylesheet resolved at polish time (Switch, plain QPushButton,
    WayTile) kept Hanken Grotesk although the app font was reset; a live switch repolishes them, a
    fresh start does not. Set explicitly, like ActionButton, refresh_fonts retargets them later.
    Only the family changes: size and weight stay as resolved. Returns how many were retargeted.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel, QWidget

    text_controls = (QAbstractButton, QComboBox, QLabel)
    changed = 0
    for widget in (root, *root.findChildren(QWidget)):
        if not isinstance(widget, text_controls) or widget.testAttribute(Qt.WidgetAttribute.WA_SetFont):
            continue
        family = widget.font().family()
        if family in (_sans, _mono):
            continue
        is_mono = ui_font.is_mono_family(family) or family in _seen_mono_families
        if not (is_mono or ui_font.is_sans_family(family) or family in _seen_sans_families):
            continue
        widget.setFont(_retarget_qfont(widget.font(), monospace=is_mono))
        changed += 1
    return changed


def apply_ui_text(font_choice: str | None = None, text_size: str | None = None, *, app=None, windows=None) -> bool:
    """Switch the interface font, the text size or both, live, everywhere. None keeps a choice.

    It covers every widget in the process instead of a list of windows or pages, so there is none
    to forget, and each explicit size is converted exactly once. Returns whether anything changed."""
    from PySide6.QtWidgets import QApplication

    drawn_at = _text_size
    app = QApplication.instance() if app is None else app
    # Read every face before setting any: a child takes unset attributes from its parent, and
    # would be scaled a second time if its parent had already grown.
    roots = (_application_roots(app) if windows is None else list(windows)) if app is not None else []
    faces = _explicit_faces(_every_widget(roots))
    changed = set_ui_font(font_choice)
    changed = set_ui_text_size(_text_size if text_size is None else text_size) or changed
    if app is None:
        return changed
    # A page fit raises its labels to heights measured in the old face. QLabel counts that floor in
    # its size hint and keeps the hint, so the floors go before the faces that will be measured.
    import widgets as beamer_widgets
    for root in roots:
        beamer_widgets.retire_fit_minima(root)
    for widget, face, monospace in faces:
        widget.setFont(_retarget_qfont(face, monospace=monospace, drawn_at=drawn_at))
    app.setFont(font(TYPE["body"]))
    if app.styleSheet():
        apply_stylesheet(app)
    for root in roots:
        if getattr(root, "_beamer_appearance", None) is not None:
            apply_window_appearance(root)
    for widget in _every_widget(roots):
        _measure_safely(widget, _apply_text_style)
    _remeasure(roots)
    return changed


def apply_ui_font(choice: str | None, *, app=None, windows=None) -> bool:
    """Switch the interface font alone. See `apply_ui_text`."""
    return apply_ui_text(choice, app=app, windows=windows)


def eyebrow_font(key: str = "eyebrow"):
    from PySide6.QtGui import QFont

    face = font(TYPE[key], 700)
    from core import i18n
    # Qt's capitals ignore the language: Turkish "i" must become "İ", so Eyebrow upper-cases it itself.
    if not i18n.turkic():
        face.setCapitalization(QFont.Capitalization.AllUppercase)
    face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,
                          TYPE[key] * tokens.TRACKING[key] * face.pixelSize() / round(TYPE[key]))
    return face


def repolish(widget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def stylesheet() -> str:
    return _stylesheet(P, _dark, _high_contrast)


def _mix(colour: str, towards: str, amount: float) -> str:
    start = [int(colour[index:index + 2], 16) for index in (1, 3, 5)]
    end = [int(towards[index:index + 2], 16) for index in (1, 3, 5)]
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in zip(start, end))


def hover_fill(palette=None) -> str:
    palette = palette or P
    return _mix(palette["well"], palette["ink"], 0.08)


def pressed_fill(palette=None) -> str:
    palette = palette or P
    return _mix(palette["well"], palette["ink"], 0.18)


def paint_row_state(painter, option, *, focused):
    """Paint a delegate's background before its text, keeping the keyboard ring on a selected row."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QPen
    from PySide6.QtWidgets import QStyle

    flags = QStyle.StateFlag
    selected = bool(option.state & flags.State_Selected)
    high_contrast_selection = selected and _high_contrast is not None
    background = (
        _high_contrast["highlight"] if high_contrast_selection else
        pressed_fill() if option.state & flags.State_Sunken else
        hover_fill() if option.state & flags.State_MouseOver else
        colour("signal_dim") if selected else
        colour("panel")
    )
    painter.fillRect(option.rect, QColor(colour("panel")))
    frame = QRectF(option.rect).adjusted(1, 1, -1, -1)
    painter.fillRect(frame, QColor(background))
    if focused:
        painter.save()
        painter.setPen(QPen(QColor(colour("signal")), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(frame, RADIUS["field"], RADIUS["field"])
        painter.restore()
    if high_contrast_selection:
        ink = selected_ink()
        return ink, ink, ink
    return colour("ink"), colour("ink_2"), colour("ink_2" if selected else "ink_3")


def _stylesheet(palette, dark, contrast) -> str:
    values = dict(palette)
    # Qt rounds a fractional font-size half up, where font() rounds half to even: 12.5 is 13 here.
    sized = lambda size: text_px(int(size + 0.5))
    state_horizontal, state_vertical = tokens.STATE_PADDING
    selected_bg = contrast["highlight"] if contrast else palette["ink"]
    selected_ink = contrast["highlight_text"] if contrast else palette["ground"]
    ink = tuple(int(palette["ink"][index:index + 2], 16) for index in (1, 3, 5))
    checkbox_check = "checkbox-check-dark.svg" if dark else "checkbox-check-light.svg"
    checkbox_check = os.path.join(assets_dir(), checkbox_check).replace("\\", "/")
    choice_arrow = os.path.join(assets_dir(), "choice-arrow-dark.svg" if dark else "choice-arrow-light.svg").replace("\\", "/")
    values.update(
        # Interaction states, one set for every button: hover and pressed step the well towards
        # the ink, and a pressed link fill steps its hover fill towards the signal, so pressed
        # never reads as hover. Measured: ink on each of them stays above 4.5:1 in both palettes.
        state_hover=hover_fill(palette),
        state_pressed=pressed_fill(palette),
        state_fill_pressed=_mix(palette["signal_dim"], palette["signal"], 0.3),
        state_selected_hover=_mix(selected_bg, selected_ink, 0.08),
        state_selected_pressed=_mix(selected_bg, selected_ink, 0.18),
        state_horizontal=state_horizontal, state_vertical=state_vertical,
        link_horizontal=tokens.LINK_PADDING[0], link_vertical=tokens.LINK_PADDING[1],
        choice_vertical=state_vertical + 1,
        field_vertical=state_vertical + 3,
        field_focus_vertical=state_vertical + 2,
        field_focus_horizontal=state_horizontal - 1,
        status_amber=_mix(palette["panel"], palette["amber"], 0.22),
        status_fault=_mix(palette["panel"], palette["fault"], 0.22),
        tile_hover_border=f"rgba({ink[0]}, {ink[1]}, {ink[2]}, 46)",
        tile_hover_background=palette["well"] if dark else palette["panel"],
        sans=_qss_font_family(_sans_chain),
        mono=_qss_font_family((_mono,)),
        checkbox_check=checkbox_check,
        choice_arrow=choice_arrow,
        body=text_px(TYPE["body"]),
        section=sized(TYPE["section"]), option=sized(TYPE["option"]), child=sized(TYPE["child"]),
        grouped_description=sized(TYPE["note"]), grouped_scope=sized(TYPE["small"]),
        grouped_page_title=sized(TYPE["page_title"]),
        note=text_px(TYPE["note"]),
        small=text_px(TYPE["small"]),
        compact_small=sized(TYPE["small"] - 1),
        compact_tile=sized(12.5),
        chip=text_px(13),
        foot=text_px(11),
        field_mono=text_px(TYPE["field_mono"]),
        pairing_entry=text_px(PAIRING_ENTRY),
        button=text_px(TYPE["button"]),
        r_field=round(RADIUS["field"]),
        r_button=round(RADIUS["button"]),
        r_keycap=round(RADIUS["keycap"]),
        selected_bg=selected_bg,
        selected_ink=selected_ink,
        selection_bg=palette["signal_dim"],
        selection_ink=palette["ink"],
        menu_selected_bg=palette["well"],
        menu_selected_ink=palette["ink"],
        checkbox_rules=_CHECKBOX_TEMPLATE.format(**palette, checkbox_check=checkbox_check),
        choice_rules='QComboBox::drop-down {{ border: 0; width: 20px; }}\n'
                     'QComboBox::down-arrow {{ image: url("{choice_arrow}"); width: 8px; height: 5px; }}'.format(choice_arrow=choice_arrow),
    )
    if contrast:
        values.update(
            selection_bg=contrast["highlight"], selection_ink=contrast["highlight_text"],
            menu_selected_bg=contrast["highlight"], menu_selected_ink=contrast["highlight_text"],
            checkbox_rules="", choice_rules="",
        )
    current = _TEMPLATE.format(**values)
    if contrast:
        current += '\nQWidget[vernier="rack"] {{ background: {window}; }}\n'.format(**contrast)
        current += 'QPushButton:disabled, QCheckBox:disabled, QLineEdit:disabled, QComboBox:disabled {{ color: {disabled}; }}\n'.format(**contrast)
        current += 'QPushButton[keyboard_ring="true"]:focus {{ outline: 2px solid {text}; outline-offset: 2px; }}\n'.format(**contrast)
    return current


_CHECKBOX_TEMPLATE = """
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {edge}; border-radius: 3px; background: {well}; }}
QCheckBox::indicator:hover {{ border-color: {ink_3}; }}
QCheckBox::indicator:checked {{ background: {signal}; border-color: {signal}; image: url("{checkbox_check}"); }}
"""


_TEMPLATE = """
QWidget {{
    background: {ground};
    color: {ink};
}}
QWidget[vernier="rack"] {{ background: {rule}; }}
QFrame[vernier="module"] {{ background: {panel}; border: 0; }}
QFrame#mobile_download_stage {{ background: {panel}; border: 1px solid {edge}; border-radius: {r_button}px; }}
QFrame[vernier="well"] {{ background: {well}; border: 1px solid {rule}; border-radius: {r_button}px; }}
QFrame[vernier="inspector"] {{ background: {well}; border: 1px solid {inspector_edge}; border-radius: {r_button}px; }}
QFrame[design_family="true"] {{ background: {panel}; border-color: {rule}; }}
QFrame[design_family="true"]:hover {{ border-color: {ink_3}; }}
QFrame[vernier="banner"] {{ background: {well}; border: 1px solid {rule}; border-radius: {r_button}px; }}
QFrame[vernier="commit"] {{ background: {ground}; border: 0; border-top: 1px solid {rule}; }}
QWidget[vernier="plain"] {{ background: transparent; }}
QWidget[vernier="rule"] {{ background: {rule}; }}
QWidget[vernier="sidebar"] {{ background: {panel}; }}
QWidget[vernier="sidebar-viewport"], QScrollArea[vernier="sidebar-list"] {{ background: {panel}; }}

QLabel {{ background: transparent; color: {ink_2}; }}
QLabel[vernier="eyebrow"] {{ color: {ink_3}; }}
QWidget[vernier="rack"] QLabel[vernier="eyebrow"] {{ color: {ink_2}; }}
QLabel[vernier="heading"] {{ color: {ink}; }}
QLabel[vernier="heading-amber"] {{ color: {amber}; }}
QLabel[vernier="heading-fault"] {{ color: {fault}; }}
QLabel[vernier="note"] {{ color: {ink_2}; font-size: {note}px; }}
QLabel[vernier="note-amber"] {{ color: {amber}; font-size: {note}px; }}
QLabel[vernier="note-fault"] {{ color: {fault}; font-size: {note}px; }}
QLabel[vernier="note-live"] {{ color: {signal}; font-size: {note}px; }}
QLabel[vernier="note-quiet"] {{ color: {ink_3}; font-size: {note}px; }}
QLabel[profile_warning="true"] {{ border: 1px solid {rule}; padding: 8px; }}
QLabel[profile_heading="true"] {{ font-weight: 600; }}
QLabel[vernier="key"] {{ color: {ink_2}; font-size: {note}px; }}
QLabel[vernier="mono"] {{ color: {ink_2}; font-family: {mono}; font-size: {note}px; }}
QLabel[vernier="readout"] {{ color: {ink}; font-family: {sans}; font-size: {note}px; font-weight: 700; }}
QLabel[vernier="code"] {{ color: {ink}; }}
QLabel[vernier="code-idle"] {{ color: {ink_3}; }}
QLabel[vernier="count"] {{ color: {ink}; }}
QLabel[vernier="count-idle"] {{ color: {ink_3}; }}
QLabel[vernier="sidebar-link"] {{ color: {ink}; font-size: {body}px; font-weight: 700; }}

QPushButton {{
    background: {well};
    border: 1px solid {edge};
    border-radius: {r_button}px;
    color: {ink};
    font-size: {button}px;
    font-weight: 600;
    padding: 5px 12px;
    outline: none;
}}
QPushButton:hover {{ background: {state_hover}; border-color: {ink_3}; }}
QPushButton:pressed {{ background: {state_pressed}; border-color: {ink_2}; }}
QPushButton[state_fill="true"] {{ padding: 0; font-size: {body}px; font-weight: 400; background: transparent; border: 1px solid transparent; border-radius: {r_button}px; }}
QPushButton[state_fill="true"][hovered="true"] {{ background: {signal_dim}; border-color: transparent; }}
QPushButton[state_fill="true"]:pressed {{ background: {state_fill_pressed}; border-color: transparent; }}
QPushButton[state_fill="true"][keyboard_ring="true"]:focus {{ border-color: {signal}; padding: 0; }}
QPushButton[overview_attention="true"] {{ background: {panel}; border-color: {fault}; border-radius: 4px; }}
QPushButton[profile_chip="true"] {{ padding: 2px 14px; font-size: {chip}px; font-weight: 600; }}
QPushButton[profile_chip="true"]:checked {{ background: {signal}; color: {ground}; }}
QLabel[overview_now="true"] {{ color: {signal}; }}
QPushButton[overview_attention="true"][hovered="true"], QPushButton[overview_attention="true"]:pressed {{ border-color: {fault}; }}
QLabel[overview_caption="true"] {{ color: {ink}; }}
QLabel[vernier="overview-chevron"] {{ color: {signal}; font-weight: 700; background: transparent; }}
QPushButton[settings_link="true"] {{ background: transparent; border: 1px solid transparent; font-size: {body}px; font-weight: 400; padding: {link_vertical}px {link_horizontal}px; color: {ink_2}; }}
QPushButton[settings_link="true"]:hover {{ background: {state_hover}; }}
QPushButton[settings_link="true"]:pressed {{ background: {state_pressed}; }}
QPushButton[settings_link="true"][keyboard_ring="true"]:focus {{ border: 1px solid {signal}; padding: {link_vertical}px {link_horizontal}px; }}
/* A cross-page jump drawn in the link colour follows the theme; a colour fixed when the page was
   built stayed pale dark-mode cyan on the light surface. */
QPushButton[settings_link="true"][link_tone="signal"] {{ color: {signal}; }}
QPushButton[settings_link="true"][vernier="small-link"] {{ color: {signal}; }}
QPushButton[settings_link="true"]:hover:enabled, QPushButton[settings_link="true"]:pressed:enabled {{ color: {ink}; }}
QPushButton[map_segment="select"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QPushButton[map_segment="paint"] {{ border-radius: 0; }}
QPushButton[map_segment="erase"] {{ border-top-left-radius: 0; border-bottom-left-radius: 0; }}
QPushButton[vernier="map_action"]:checked {{ background: {selected_bg}; border-color: {selected_bg}; color: {selected_ink}; }}
QPushButton[keyboard_ring="true"]:focus {{ border: 2px solid {signal}; padding: 4px 11px; }}
QPushButton:disabled {{ color: {ink_3}; border-color: {rule}; background: {panel}; }}
QPushButton#audio_allow_capture:disabled {{ color: {ink_3}; border-color: {rule}; background: {panel}; }}
QPushButton[vernier="primary"] {{ background: {ink}; border-color: {ink}; color: {ground}; }}
QPushButton[vernier="primary"]:hover {{ background: {ink_2}; border-color: {ink_2}; }}
QPushButton[vernier="primary"]:pressed {{ background: {ink_3}; border-color: {ink_3}; }}
QPushButton[vernier="primary"][keyboard_ring="true"]:focus {{ border: 2px solid {signal}; }}
QPushButton[vernier="primary"]:disabled {{ background: {well}; border-color: {rule}; color: {ink_3}; }}
QPushButton[vernier="live"] {{ background: {signal}; border-color: {signal}; color: {ground}; }}
QPushButton[vernier="live"][keyboard_ring="true"]:focus {{ border: 2px solid {ink}; }}
QPushButton[vernier="small"] {{ font-size: {small}px; padding: 4px 10px; }}
QPushButton[vernier="small"][keyboard_ring="true"]:focus {{ padding: 3px 9px; }}
QPushButton[flat="true"][vernier="small"] {{ background: transparent; border: 0; padding: 4px 2px; min-width: 0; color: {ink_2}; font-weight: 400; }}
QPushButton[flat="true"][vernier="small-link"] {{ background: transparent; border: 0; padding: 4px 2px; min-width: 0; color: {signal}; font-weight: 500; }}
QPushButton[flat="true"][vernier="small-link"]:hover {{ color: {ink}; }}
QPushButton[flat="true"][vernier="small"]:disabled {{ color: {ink_3}; }}
QPushButton[flat="true"][vernier="small"][keyboard_ring="true"]:focus {{ border: 1px solid {signal}; padding: 3px 1px; }}
/* The Mac's destructive button: the fault colour for words and outline, on the card's own ground. */
QPushButton[destructive="true"] {{ background: {panel}; border-color: {fault}; color: {fault}; }}
QPushButton[destructive="true"]:disabled {{ border-color: {rule}; color: {ink_3}; }}
QPushButton[vernier="choice"] {{ background: {panel}; border-color: {edge}; color: {ink_2}; font-size: {small}px; font-weight: 400; padding: {choice_vertical}px {state_horizontal}px; }}
QPushButton[vernier="scope-label"] {{ background: transparent; border: 0; color: {ink_2}; font-size: {small}px; font-weight: 400; padding: 4px 8px; }}
QPushButton[vernier="choice"][segment="first"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QPushButton[vernier="choice"][segment="middle"] {{ border-radius: 0; border-left: 0; }}
QPushButton[vernier="choice"][segment="last"] {{ border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: 0; }}
QPushButton[vernier="choice"]:enabled:hover {{ background: {state_hover}; }}
QPushButton[vernier="choice"]:enabled:pressed {{ background: {state_pressed}; }}
QPushButton[vernier="choice"]:checked {{ background: {selected_bg}; border-color: {selected_bg}; color: {selected_ink}; font-weight: 600; }}
QPushButton[vernier="choice"]:checked:enabled:hover, QPushButton[vernier="map_action"]:checked:enabled:hover {{ background: {state_selected_hover}; }}
QPushButton[vernier="choice"]:checked:enabled:pressed, QPushButton[vernier="map_action"]:checked:enabled:pressed {{ background: {state_selected_pressed}; }}
/* Ancestor pseudo-states do not constrain descendant labels in Qt. */
QPushButton[vernier="choice"][checked="true"] QLabel[vernier="small"] {{ color: {selected_ink}; }}
QPushButton[vernier="choice"][keyboard_ring="true"]:focus {{ border: 1px solid {signal}; padding: {choice_vertical}px {state_horizontal}px; }}
QPushButton[vernier="choice"][keyboard_ring="true"][segment="middle"]:focus,
QPushButton[vernier="choice"][keyboard_ring="true"][segment="last"]:focus {{ border-left: 0; }}
QPushButton[vernier="map_action"][keyboard_ring="true"]:focus {{ border-color: {signal}; }}
QPushButton[vernier="choice"]:disabled {{ color: {ink_3}; border-color: {rule}; background: {panel}; }}
QPushButton[vernier="choice"]:checked:disabled {{ background: {well}; border-color: {rule}; color: {ink_2}; }}
QPushButton[vernier="choice"][checked="true"] QLabel[vernier="small"]:disabled {{ color: {ink_2}; }}

QPushButton[vernier="page"] {{
    background: transparent;
    border: 0;
    border-radius: {r_button}px;
    color: {ink_2};
    font-size: {small}px;
    font-weight: 500;
    padding: 8px 12px 8px 38px;
    text-align: left;
}}
QPushButton[vernier="page"]:checked {{ background: {well}; color: {ink}; font-weight: 700; }}
QPushButton[vernier="page"]:hover {{ background: {state_hover}; color: {ink}; }}
QPushButton[vernier="page"]:pressed {{ background: {state_pressed}; color: {ink}; }}
QPushButton[vernier="page"][compact="true"] {{ font-size: {compact_small}px; }}
QPushButton[vernier="page"][compact="true"]:checked {{ font-weight: 500; }}
QPushButton[vernier="page"][keyboard_ring="true"]:focus {{ border: 0; padding: 8px 12px 8px 38px; }}

QPushButton[vernier="foot"] {{
    background: transparent;
    border: 0;
    color: {signal};
    font-size: {foot}px;
    font-weight: 400;
    padding: 7px 4px 7px 16px;
    text-align: left;
    text-decoration: underline;
}}
QPushButton[vernier="foot"]:hover {{ color: {ink_2}; }}
QPushButton#beamer_website_link {{ color: {signal}; text-decoration: underline; }}
QPushButton#beamer_website_link:hover {{ color: {signal}; }}
QPushButton[vernier="foot"][rail="true"] {{ border: 1px solid transparent; border-top-color: {rule}; padding: 0; text-align: center; }}
QPushButton[vernier="foot"][keyboard_ring="true"]:focus {{ border: 1px solid {signal}; padding: 6px 3px 6px 15px; }}
QPushButton[vernier="foot"][rail="true"]:hover {{ background: {state_hover}; }}
QPushButton[vernier="foot"][rail="true"]:pressed {{ background: {state_pressed}; }}
QPushButton[vernier="foot"][rail="true"][keyboard_ring="true"]:focus {{ border-color: {signal}; padding: 0; }}
QPushButton[vernier="keycap"] {{
    background: {ground};
    border: 1px solid {edge};
    border-bottom: 3px solid {edge};
    border-radius: {r_keycap}px;
    padding: 0;
}}
QPushButton[vernier="keycap"]:hover {{ border-color: {ink_3}; }}
/* Gating :focus on keyboard_ring raised the generic ring's specificity above these base rules,
   which used to win the tie by coming later; the keycap and tile restate their own focus look. */
QPushButton[vernier="keycap"][keyboard_ring="true"]:focus {{ border: 1px solid {signal}; border-bottom: 3px solid {signal}; padding: 0; }}
QPushButton[vernier="keycap-live"] {{
    background: {ground};
    border: 1px solid {signal};
    border-bottom: 3px solid {signal};
    border-radius: {r_keycap}px;
    padding: 0;
}}
QLabel[vernier="keycap"] {{ color: {ink}; }}
QLabel[vernier="keycap-live"] {{ color: {signal}; }}
QLabel[vernier="small"] {{ color: {ink_3}; font-size: {small}px; }}
QLabel[vernier="tile-name"] {{ color: {ink}; font-size: {body}px; font-weight: 600; }}
QLabel[vernier="tile-name"][compact="true"] {{ font-size: {compact_tile}px; }}
QPushButton[vernier="tile"], QPushButton[vernier="tile-on"] {{ background: {ground}; border: 1px solid {rule}; border-radius: {r_button}px; padding: 0; }}
QPushButton[vernier="tile"]:hover {{ background: {tile_hover_background}; border: 1px solid {tile_hover_border}; }}
QPushButton[vernier="tile"][keyboard_ring="true"]:focus, QPushButton[vernier="tile-on"][keyboard_ring="true"]:focus {{ border: 1px solid {rule}; padding: 0; }}
QPushButton[vernier="tile"][keyboard_ring="true"]:focus:hover {{ border: 1px solid {tile_hover_border}; }}
QLabel[vernier="preview-hint"] {{ color: {ink_2}; font-size: {note}px; }}
QFrame[vernier="entry"] {{ background: {well}; border: 1px solid {rule}; border-radius: {r_field}px; }}
QPushButton[vernier="remove"] {{
    background: transparent;
    border: 0;
    color: {ink_3};
    font-size: {small}px;
    font-weight: 500;
    padding: 2px 6px;
}}
QPushButton[vernier="remove"]:hover {{ color: {fault}; }}
QPushButton[vernier="remove"][keyboard_ring="true"]:focus {{ border: 1px solid {signal}; padding: 1px 5px; }}
QCheckBox {{ background: transparent; color: {ink}; font-size: {body}px; spacing: 8px; }}
{checkbox_rules}

QSlider::groove:horizontal {{ height: 4px; background: {well}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {signal}; border-radius: 2px; }}
QSlider::add-page:horizontal {{ background: {well}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -6px 0; border-radius: 7px; background: {ink}; border: 1px solid {ink}; }}
QSlider::handle:horizontal:hover {{ background: {signal}; border-color: {signal}; }}
QSlider::handle:horizontal:disabled {{ background: {ink_3}; border-color: {ink_3}; }}
QSlider::groove:horizontal:disabled {{ background: {panel}; }}

QLineEdit {{
    background: {ground};
    border: 1px solid {edge};
    border-radius: {r_field}px;
    color: {ink};
    font-family: {sans};
    font-size: {body}px;
    padding: {field_vertical}px {state_horizontal}px;
    selection-background-color: {selection_bg};
    selection-color: {selection_ink};
    lineedit-password-character: 8226;
}}
QLineEdit[vernier="code"], QLineEdit[vernier="mono"] {{ font-family: {mono}; font-size: {field_mono}px; }}
QLineEdit[vernier="path-note"], QLineEdit[vernier="path-note"]:focus {{
    background: transparent;
    color: {ink_2};
    font-size: {note}px;
    border: 2px solid transparent;
    border-radius: {r_field}px;
    padding: 2px 7px;
}}
/* QLineEdit paints focused text 2 px inside its contents; the idle path is painted at the contents edge. */
QLineEdit[vernier="path-note"]:focus {{ border-color: {signal}; padding: 2px 7px 2px 5px; }}
QTreeWidget#effect_library {{ background: {panel}; color: {ink}; border: 1px solid {edge}; border-radius: {r_field}px; outline: 0; }}
QTreeWidget#effect_library:focus {{ border-color: {signal}; }}
QTreeWidget#effect_library::item {{ padding: 7px 12px; border-bottom: 1px solid {rule}; }}
QTreeWidget#effect_library::item:hover {{ background: {well}; }}
QTreeWidget#effect_library::item:selected {{ background: {selection_bg}; color: {selection_ink}; }}
QTreeWidget, QComboBox QAbstractItemView {{ selection-background-color: {selection_bg}; selection-color: {selection_ink}; }}
QListWidget#settings_results {{ background: {ground}; color: {ink}; border: 0; outline: 0; }}
QListWidget#settings_results::item {{ padding: 12px; border-bottom: 1px solid {rule}; }}
QListWidget#settings_results::item:hover {{ background: {well}; }}
QListWidget#settings_results::item:selected {{ background: {selection_bg}; color: {selection_ink}; }}
QListWidget#settings_results:focus {{ border: 1px solid {signal}; }}
/* Menu-style popups use the whole work area instead of the default ten rows or one side of the control. */
QComboBox {{ combobox-popup: 1; }}
/* The text ends its right padding before the 20 px arrow box, and the arrow sits 6 px inside that box:
   8 px here leaves 14 px between a full-width choice and its arrow. More clips long translated choices
   in the grouped rows' 246 px ceiling. */
QComboBox {{ background: {well}; color: {ink}; border: 1px solid {edge}; border-radius: {r_field}px; padding: 4px 8px 4px 12px; min-height: 18px; }}
/* Menus use the buttons' shared hover and pressed fills. */
QComboBox:hover {{ background: {state_hover}; border-color: {ink_3}; }}
QComboBox:on {{ background: {state_pressed}; border-color: {signal}; }}
/* The open list is its own surface. Without a fill and an edge it read as text laid over the page,
   and the controls under it looked cut off. Rows keep 12 px of text inset inside their highlight,
   and the highlight keeps 4 px from the popup edge. */
QComboBox QAbstractItemView {{ background: {panel}; color: {ink}; border: 1px solid {edge}; border-radius: {r_field}px; outline: 0; padding: 4px {state_horizontal}px; }}
QComboBox QAbstractItemView::item {{ padding: 6px 12px; border-radius: {r_field}px; color: {ink}; }}
QComboBox QAbstractItemView::item:hover {{ background: {state_hover}; color: {ink}; }}
QComboBox QAbstractItemView::item:selected {{ background: {selection_bg}; color: {selection_ink}; }}
QComboBox QAbstractItemView::item:disabled {{ color: {ink_3}; }}
/* A disabled menu must not read as live: without this it kept the enabled ink and border. */
QComboBox:disabled {{ color: {ink_3}; border-color: {rule}; background: {panel}; }}
{choice_rules}
QComboBox[grouped_choice="true"] {{ padding: 4px 8px 4px 12px; }}
QComboBox[grouped_choice="true"]::drop-down {{ border: 0; width: 20px; }}
QComboBox[grouped_choice="true"]::down-arrow {{ width: 8px; height: 5px; }}
QComboBox#effect_palette {{ background: {well}; color: {ink}; border: 1px solid {edge}; border-radius: {r_field}px; padding: 6px 8px; }}
QComboBox#effect_palette QAbstractItemView {{ background: {panel}; color: {ink}; selection-background-color: {selection_bg}; selection-color: {selection_ink}; }}
QLineEdit[vernier="pair-code"] {{ background: transparent; border: 0; border-radius: 0; color: transparent; font-family: {mono}; font-size: {pairing_entry}px; padding: 0; selection-background-color: {selection_bg}; }}
QLineEdit[vernier="pair-code"]:focus {{ border: 0; padding: 0; }}

QScrollArea {{ background: {ground}; border: 0; }}
QScrollBar:vertical {{ background: {ground}; width: 16px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {edge}; border-radius: 3px; min-height: 32px; margin: 2px; }}
QScrollBar::handle:vertical:hover {{ background: {ink_3}; }}
QScrollBar:horizontal {{ height: 0; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QLabel[vernier="grouped-page-title"] {{ color: {ink}; font-size: {grouped_page_title}px; font-weight: 600; }}
QLabel[vernier="grouped-section"] {{ color: {ink}; font-size: {section}px; font-weight: 600; }}
QLabel[vernier="grouped-disclosure"] {{ color: {ink_2}; font-size: {option}px; font-weight: 600; }}
QLabel[vernier="grouped-option"] {{ color: {ink}; font-size: {option}px; font-weight: 600; }}
QLabel[vernier="grouped-child"] {{ color: {ink}; font-size: {child}px; font-weight: 500; }}
QLabel[vernier="grouped-child-muted"] {{ color: {ink_3}; font-size: {child}px; font-weight: 500; }}
QLabel[vernier="grouped-description"] {{ color: {ink_2}; font-size: {grouped_description}px; }}
QLabel[vernier="grouped-fine"] {{ color: {ink_3}; font-size: {grouped_scope}px; }}
QLabel[vernier="grouped-scope"] {{ color: {ink_3}; font-size: {grouped_scope}px; }}
QFrame[grouped="card"] {{ background: {panel}; border: 1px solid {rule}; border-radius: 4px; }}
QWidget[grouped="audio-section"] {{ background: {panel}; border: 1px solid {rule}; border-radius: 4px; }}
QFrame[grouped="audio-row"] {{ background: transparent; border: 0; border-bottom: 1px solid {rule}; border-radius: 0; }}
QFrame[grouped="audio-row-last"] {{ background: transparent; border: 0; }}
QFrame#audioApproval[pending="true"] {{ border-left: 1px solid {signal}; }}
QLabel[vernier="audio-approval-title"] {{ color: {ink}; font-size: {option}px; font-weight: 600; }}
QFrame#audioApproval[pending="true"] QLabel[vernier="audio-approval-title"] {{ color: {signal}; }}
QLabel[vernier="audio-status-warn"] {{ color: {amber}; font-size: {grouped_description}px; }}
QLabel[vernier="audio-volume"] {{ color: {ink_2}; font-size: {grouped_scope}px; }}
QLabel[vernier="audio-volume-muted"] {{ color: {ink_3}; font-size: {grouped_scope}px; }}
QFrame[grouped="well"] {{ background: {well}; border: none; border-top: 1px solid {rule}; }}
QFrame[grouped="nested-well"] {{ background: {panel}; border: none; border-top: 1px solid {rule}; }}
QFrame[grouped="peer-well"] {{ background: {well}; border: 1px solid {rule}; border-radius: 8px; }}
QFrame[grouped="status"] {{ background: {signal_dim}; border: none; border-radius: 5px; }}
QFrame[grouped="status"][status_variant="required"] {{ background: {panel}; border: 1px solid {signal}; }}
QFrame[search_highlight="true"] {{ background: transparent; border: 2px solid {signal}; }}
QFrame[grouped="status"] QLabel {{ color: {ink}; }}
QFrame[grouped="status"][tone="off"] {{ background: {well}; }}
QFrame[grouped="status"][tone="off"] QLabel {{ color: {ink_2}; }}
QFrame[grouped="status"][tone="amber"] {{ background: {status_amber}; }}
QFrame[grouped="status"][tone="fault"] {{ background: {status_fault}; }}
QFrame[grouped="scope"] {{ background: {well}; border: 1px solid {rule}; border-radius: 4px; }}
QWidget[grouped="disclosure-header"] {{ background: transparent; border: 0; border-radius: 3px; }}
QWidget[grouped="disclosure-header"][hovered="true"] {{ background: {state_hover}; }}
QWidget[grouped="disclosure-header"][pressed="true"] {{ background: {state_pressed}; }}
QWidget[grouped="disclosure-header"][hovered="true"] QLabel[vernier="grouped-disclosure"],
QWidget[grouped="disclosure-header"][pressed="true"] QLabel[vernier="grouped-disclosure"],
QWidget[grouped="disclosure-header"][hovered="true"] QToolButton[grouped="disclosure"],
QWidget[grouped="disclosure-header"][pressed="true"] QToolButton[grouped="disclosure"] {{ color: {ink}; }}
QToolButton[grouped="disclosure"] {{ color: {ink_2}; background: transparent; border: none; min-width: 24px; min-height: 24px; }}
QToolTip {{
    background: {well};
    border: 1px solid {edge};
    color: {ink};
    padding: 5px 8px;
}}
/* Scroll long menus instead of placing unreachable columns beyond a small screen. */
QMenu {{ menu-scrollable: 1; background: {panel}; border: 1px solid {edge}; color: {ink}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: {r_field}px; }}
QMenu::item:selected {{ background: {menu_selected_bg}; color: {menu_selected_ink}; }}
QMenu::item:disabled {{ color: {ink_3}; }}
QMenu::separator {{ height: 1px; background: {rule}; margin: 4px 6px; }}
"""


def apply_stylesheet(app) -> bool:
    import highlight_style

    highlight_style.install(app)
    current = stylesheet()
    if app.styleSheet() == current:
        return False
    app.setPalette(_palette(app))
    app.setStyleSheet(current)
    return True


def _palette(app):
    from PySide6.QtGui import QColor, QPalette

    palette = app.palette()
    for role, colour in (
        (QPalette.ColorRole.Window, "ground"),
        (QPalette.ColorRole.WindowText, "ink"),
        (QPalette.ColorRole.Base, "ground"),
        (QPalette.ColorRole.AlternateBase, "well"),
        (QPalette.ColorRole.Text, "ink"),
        (QPalette.ColorRole.Button, "well"),
        (QPalette.ColorRole.ButtonText, "ink"),
        (QPalette.ColorRole.Highlight, "signal_dim"),
        (QPalette.ColorRole.HighlightedText, "ink"),
        (QPalette.ColorRole.PlaceholderText, "ink_3"),
        (QPalette.ColorRole.Link, "signal"),
        (QPalette.ColorRole.LinkVisited, "signal"),
    ):
        palette.setColor(role, QColor(P[colour]))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(P["ink_3"]))
    if _high_contrast:
        palette.setColor(QPalette.ColorRole.Highlight, QColor(_high_contrast["highlight"]))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor(_high_contrast["highlight_text"]))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(_high_contrast["disabled"]))
    return palette


def apply_window_appearance(window) -> None:
    """Keep colour changes out of Qt's recursive stylesheet/layout reset."""
    from shiboken6 import isValid
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractSpinBox,
                                  QApplication, QComboBox, QLabel, QLineEdit,
                                  QPlainTextEdit, QTextEdit, QWidget)

    class Appearance:
        def __init__(self):
            self.generation = 0
            self.token = object()
            self.key = None
            self.contrast = None
            self.fonts = None
            self.sheet = None
            self.local_sheet = window.styleSheet()
            self.applied_sheet = None
            self.applying_stylesheet = False
            self.native_palettes = False

        def refresh(self, widget):
            stamp = (self.token, self.generation)
            if getattr(widget, "_beamer_colour_generation", None) == stamp:
                return
            widget._beamer_colour_generation = stamp
            style = QWidget.style(widget)
            if self.native_text(widget):
                # Only native text needs a new saved palette. Unpolishing every container
                # resets geometry and schedules unrelated inspector fitting.
                style.unpolish(widget)
                palette = QWidget.palette(widget)
                for role, name in ((QPalette.ColorRole.Link, "signal"),
                                   (QPalette.ColorRole.LinkVisited, "signal"),
                                   (QPalette.ColorRole.PlaceholderText, "ink_3")):
                    palette.setColor(role, QColor(P[name]))
                widget.setPalette(palette)
            style.polish(widget)
            refresh = getattr(widget, "refresh_colours", None)
            if callable(refresh):
                refresh()
            widget.update()

        @staticmethod
        def native_text(widget):
            return (isinstance(widget, (QLineEdit, QPlainTextEdit))
                    or isinstance(widget, QLabel) and widget.textFormat() != Qt.TextFormat.PlainText)

        @staticmethod
        def native_input(widget):
            return isinstance(widget, (QAbstractButton, QAbstractItemView, QAbstractSpinBox,
                                       QComboBox, QLineEdit, QPlainTextEdit, QTextEdit))

        def native_palette(self, widget, *, restore=False):
            if widget.isWindow():
                widget.setPalette(_palette(widget))
            elif self.native_input(widget) and (_high_contrast or restore
                    or getattr(widget, "_beamer_native_palette", False)):
                themed = _palette(widget)
                palette = QWidget.palette(widget)
                for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.HighlightedText):
                    palette.setColor(role, themed.color(role))
                for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText,
                             QPalette.ColorRole.ButtonText):
                    palette.setColor(QPalette.ColorGroup.Disabled, role,
                                     themed.color(QPalette.ColorGroup.Disabled, role))
                widget.setPalette(palette)
                # Retain ownership after contrast ends: a later Show can restore Qt's saved palette.
                widget._beamer_native_palette = True
                self.native_palettes = True

        def defer_refresh(self, widget):
            # Ordinary controls keep their prewarmed appearance when shown. Native palettes
            # still need restoring after a show in high contrast.
            if (getattr(widget, "_beamer_colour_generation", None) == (self.token, self.generation)
                    and not self.contrast and not widget.isWindow()
                    and not getattr(widget, "_beamer_native_palette", False)):
                return
            if getattr(widget, "_beamer_appearance_pending", False):
                return
            widget._beamer_appearance_pending = True
            reference = weakref.ref(widget)

            def apply():
                target = reference()
                if target is None or not isValid(target):
                    return
                target._beamer_appearance_pending = False
                self.refresh(target)
                # A Show polish can restore Qt's saved palette without changing our generation.
                if target.isWindow() or self.native_input(target):
                    self.native_palette(target)

            QTimer.singleShot(0, widget, apply)

        def apply(self):
            fonts = (_sans, _sans_chain, _mono, _text_size)
            key = (_dark, tuple(P.items()), _high_contrast, fonts)
            changed = self.key != key
            had_contrast = bool(self.contrast)
            if changed:
                self.key = key
                self.generation += 1
                window.setProperty("beamer_appearance", "dark" if _dark else "light")
            if self.sheet is None or self.contrast != _high_contrast or self.fonts != fonts:
                self.contrast = _high_contrast
                self.fonts = fonts
                sheets = []
                for name, palette in (("dark", tokens.PALETTE), ("light", tokens.PALETTE_LIGHT)):
                    if _high_contrast:
                        palette = P
                    sheet = _stylesheet(palette, name == "dark", _high_contrast)
                    sheet = re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)
                    scope = f'QWidget[beamer_appearance="{name}"]'
                    def selectors(match):
                        result = []
                        for selector in match[1].strip().split(","):
                            selector = selector.strip()
                            result.append(f"{scope} {selector}")
                            if selector == "QWidget":
                                result.append(scope)
                        return ", ".join(result) + " {"
                    sheets.append(re.sub(r"([^{}]+)\{", selectors, sheet))
                self.sheet = "\n".join(sheets)
            current_sheet = window.styleSheet()
            if self.applied_sheet is None or current_sheet != self.applied_sheet:
                self.local_sheet = current_sheet
            local_sheet = _scope_window_stylesheet(self.local_sheet)
            combined_sheet = self.sheet + ("\n" + local_sheet if local_sheet else "")
            sheet_changed = current_sheet != combined_sheet
            if sheet_changed:
                self.applying_stylesheet = True
                try:
                    window.setStyleSheet(combined_sheet)
                finally:
                    self.applying_stylesheet = False
            self.applied_sheet = combined_sheet
            if changed:
                for widget in (window, *window.findChildren(QWidget)):
                    if widget.isWindow() or widget.isVisibleTo(widget.window()) or self.native_text(widget):
                        self.refresh(widget)
            if changed or sheet_changed:
                # Qt stylesheet polish restores saved palettes; apply native colours afterwards.
                window.setPalette(_palette(window))
            if _high_contrast or had_contrast or self.native_palettes:
                for widget in window.findChildren(QWidget):
                    self.native_palette(widget, restore=had_contrast)

    import highlight_style

    application = QApplication.instance()
    if application is not None:
        highlight_style.install(application)
    appearance = getattr(window, "_beamer_appearance", None)
    if appearance is None:
        appearance = window._beamer_appearance = Appearance()
    appearance.apply()


def watch_parentless_windows(main_window) -> None:
    """Theme independent top-level windows on show without adding one app filter per window."""
    global _appearance_event_filter
    global _appearance_main_window
    from shiboken6 import isValid
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtWidgets import QApplication, QWidget

    _appearance_main_window = weakref.ref(main_window)
    if _appearance_event_filter is None:
        class AppearanceEventFilter(QObject):
            _EVENTS = frozenset((QEvent.Type.Show, QEvent.Type.StyleChange))

            def defer_window(self, widget):
                if getattr(widget, "_beamer_appearance_pending", False):
                    return
                widget._beamer_appearance_pending = True
                reference = weakref.ref(widget)

                def apply():
                    target = reference()
                    if target is None or not isValid(target):
                        return
                    target._beamer_appearance_pending = False
                    if target.parentWidget() is not None:
                        return
                    apply_parentless_window_appearance(target)

                QTimer.singleShot(0, widget, apply)

            @qt_override
            def eventFilter(self, widget, event):
                kind = event.type()
                if kind not in self._EVENTS or not isinstance(widget, QWidget):
                    return False
                is_window = widget.isWindow()
                if is_window and widget.parentWidget() is None:
                    if _appearance_main_window is not None and widget is _appearance_main_window():
                        return False
                    if not widget.property("beamer_theme_window"):
                        return False
                    appearance = getattr(widget, "_beamer_appearance", None)
                    if kind == QEvent.Type.Show:
                        self.defer_window(widget)
                    elif (appearance is not None and not appearance.applying_stylesheet
                          and not getattr(widget, "_beamer_refreshing_theme", False)):
                        apply_window_appearance(widget)
                elif kind == QEvent.Type.Show:
                    root = widget.window()
                    root_appearance = getattr(root, "_beamer_appearance", None)
                    while root_appearance is None and root.parentWidget() is not None:
                        root = root.parentWidget()
                        root_appearance = getattr(root, "_beamer_appearance", None)
                    if root_appearance is not None:
                        if (not is_window and not root_appearance.contrast
                                and not getattr(widget, "_beamer_native_palette", False)
                                and getattr(widget, "_beamer_colour_generation", None) == (
                                    root_appearance.token, root_appearance.generation)):
                            return False
                        if (is_window or root_appearance.native_input(widget)
                                or root_appearance.native_text(widget)):
                            root_appearance.defer_refresh(widget)
                        else:
                            root_appearance.refresh(widget)
                return False

        _appearance_event_filter = AppearanceEventFilter(QApplication.instance())
        QApplication.instance().installEventFilter(_appearance_event_filter)


def apply_parentless_window_appearance(window) -> None:
    refresh_theme = getattr(window, "refresh_theme", None)
    if callable(refresh_theme):
        window._beamer_refreshing_theme = True
        try:
            refresh_theme()
        finally:
            window._beamer_refreshing_theme = False
    apply_window_appearance(window)


def _scope_window_stylesheet(sheet: str) -> str:
    if not sheet:
        return ""
    sheet = re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)

    def selectors(match):
        scoped = []
        for selector in match[1].strip().split(","):
            selector = selector.strip()
            for name in ("dark", "light"):
                scope = f'QWidget[beamer_appearance="{name}"]'
                scoped.append(f"{scope} {selector}")
                root = re.match(r"^([^\s>+~]+)(.*)$", selector)
                if root:
                    widget_type, suffix = re.match(r"^([A-Za-z_*][\w-]*|)(.*)$", root.group(1)).groups()
                    widget_type = widget_type or "QWidget"
                    scoped.append(f'{widget_type}[beamer_appearance="{name}"]{suffix}{root.group(2)}')
        return ", ".join(dict.fromkeys(scoped)) + " {"

    return re.sub(r"([^{}]+)\{", selectors, sheet)


def apply_titlebar(hwnd: int) -> None:
    """Paints the native title bar at hwnd in Vernier's current ground, light or dark, so it stops
    following the user's accent colour."""
    titlebar.apply_caption(hwnd, P, is_dark())
