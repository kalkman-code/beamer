"""What each key types on this Mac's current keyboard layout.

The wire carries characters, and two places must turn a key into a character, or a character into
a key, the way the layout printed on the keys does: a shortcut sent to Windows (Cmd+Z has to arrive
as Ctrl+Z on a German Mac, whose Z sits where a US keyboard has Y) and a letter typed from the PC
onto this Mac (posting the US Z key code types "y" on that same Mac). A US table got both wrong for
every layout that moves letters, while US and UK, which share letter positions, never showed it.

The table is read with UCKeyTranslate from the layout's own `uchr` data, with no modifiers, so it
holds the key's unshifted character. Dead keys are left out: posting one starts an accent instead
of typing, so a dead key has no character here and no US one either: a "=" from the PC must not
land on German's accent key, which is where US keeps "=", but be typed as text.

⚠ The Text Input Sources calls must run on the main thread (macOS asserts on it), while the event
tap and the injector read the table from their own threads. So `refresh()` runs on the main thread,
at start and whenever the selected input source changes, and swaps in a new pair of dicts that the
readers only ever look up.
"""

import ctypes
import ctypes.util
import logging
import threading
from typing import Collection, Dict, Optional, Tuple

from key_codes import PRINTABLE_KEY_FALLBACKS
from core import keyboard_sync
from core.capture_types import DeadKey

LOGGER = logging.getLogger("Beamer")

# The keys worth reading: every key the US table covers, plus the ISO key beside Z (0x0A), which
# the US table has no character for.
LAYOUT_KEY_CODES = tuple(sorted(set(PRINTABLE_KEY_FALLBACKS) | {0x0A}))

INPUT_SOURCE_CHANGED = "com.apple.Carbon.TISNotifySelectedKeyboardInputSourceChanged"

_K_UC_KEY_ACTION_DOWN = 0
_K_UC_KEY_TRANSLATE_NO_DEAD_KEYS = 1
_K_CF_STRING_ENCODING_UTF8 = 0x08000100

_chars: Dict[int, Optional[str]] = dict(PRINTABLE_KEY_FALLBACKS)
_codes: Dict[str, int] = {}
_translations = {}
_generation = 0
_language: Optional[str] = None
for _code, _char in sorted(PRINTABLE_KEY_FALLBACKS.items()):
    _codes.setdefault(_char, _code)


def char_for(keycode) -> Optional[str]:
    """The unshifted character `keycode` types on the current layout, or None."""
    return _chars.get(keycode)


def code_for(character) -> Optional[int]:
    """The key that types `character` unshifted on the current layout, or None."""
    return _codes.get(character)


def carbon_modifiers(flags):
    # Carbon's modifier byte uses Shift=2, Caps=4 and Option=8, unlike CGEvent's flags.
    return ((flags >> 14) & 4) | ((flags >> 16) & 0x0a)


def translation_for(keycode, flags):
    return _translations.get((keycode, carbon_modifiers(flags)))


def generation():
    return _generation


def install(chars: Dict[int, Optional[str]], translations=None) -> None:
    """Swaps in a table read from a layout, where a dead key maps to None. Keys the layout leaves
    out keep the US answer, so a shortcut on an unreadable key still goes somewhere sensible."""
    global _chars, _codes, _translations, _generation
    merged: Dict[int, Optional[str]] = dict(PRINTABLE_KEY_FALLBACKS)
    merged.update(chars)
    codes: Dict[str, int] = {}
    for code, char in sorted(chars.items()):
        if char is not None:
            codes.setdefault(char, code)
    # A US character this layout does not type at all still has somewhere to go; one it types on
    # another key does not keep its US key.
    for code, char in sorted(PRINTABLE_KEY_FALLBACKS.items()):
        if code not in chars and char not in codes:
            codes[char] = code
    _chars, _codes = merged, codes
    _translations = translations or {}
    _generation += 1


class _Carbon:
    def __init__(self):
        carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        core = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        self.carbon = carbon
        self.core = core
        carbon.TISCopyCurrentKeyboardLayoutInputSource.restype = ctypes.c_void_p
        carbon.TISCopyCurrentKeyboardInputSource.restype = ctypes.c_void_p
        carbon.TISCreateInputSourceList.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        carbon.TISCreateInputSourceList.restype = ctypes.c_void_p
        carbon.TISSelectInputSource.argtypes = [ctypes.c_void_p]
        carbon.TISSelectInputSource.restype = ctypes.c_int32
        carbon.TISGetInputSourceProperty.restype = ctypes.c_void_p
        carbon.TISGetInputSourceProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        carbon.LMGetKbdType.restype = ctypes.c_uint8
        carbon.UCKeyTranslate.restype = ctypes.c_int32
        carbon.UCKeyTranslate.argtypes = [
            ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_uint16),
        ]
        core.CFDataGetBytePtr.restype = ctypes.c_void_p
        core.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
        core.CFArrayGetCount.restype = ctypes.c_long
        core.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        core.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        core.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        core.CFStringGetCString.restype = ctypes.c_bool
        core.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        core.CFBooleanGetValue.restype = ctypes.c_bool
        core.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        core.CFRelease.argtypes = [ctypes.c_void_p]
        self.layout_data_key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyUnicodeKeyLayoutData").value
        self.languages_key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyInputSourceLanguages").value
        self.source_id_key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyInputSourceID").value
        self.enabled_key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyInputSourceIsEnabled").value
        self.select_capable_key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyInputSourceIsSelectCapable").value

    def translate(self, layout, keycode, kbd_type, options, modifiers=0, dead_state=0):
        dead = ctypes.c_uint32(dead_state)
        length = ctypes.c_ulong(0)
        buffer = (ctypes.c_uint16 * 8)()
        status = self.carbon.UCKeyTranslate(
            layout, keycode, _K_UC_KEY_ACTION_DOWN, modifiers, kbd_type, options,
            ctypes.byref(dead), len(buffer), ctypes.byref(length), buffer,
        )
        if status != 0:
            return None, 0
        text = bytes(bytearray(ctypes.string_at(buffer, 2 * length.value))).decode("utf-16-le", "ignore")
        return text, dead.value

    def layout_chars(self, source) -> Dict[int, Optional[str]]:
        """The table for one input source (a TISInputSourceRef), None for a dead key, and empty
        when it has no `uchr` data."""
        data = self.carbon.TISGetInputSourceProperty(source, self.layout_data_key)
        if not data:
            return {}
        layout = self.core.CFDataGetBytePtr(data)
        kbd_type = self.carbon.LMGetKbdType()
        chars = {}
        for code in LAYOUT_KEY_CODES:
            text, dead = self.translate(layout, code, kbd_type, 0)
            if dead:
                chars[code] = None
                continue
            if text and len(text) == 1 and text.isprintable() and not text.isspace():
                chars[code] = text
        return chars

    def current_chars(self) -> Dict[int, Optional[str]]:
        source = self.carbon.TISCopyCurrentKeyboardLayoutInputSource()
        if not source:
            return {}
        try:
            return self.layout_chars(source)
        finally:
            self.core.CFRelease(source)

    def layout_translations(self, source):
        data = self.carbon.TISGetInputSourceProperty(source, self.layout_data_key)
        if not data:
            return {}
        layout = self.core.CFDataGetBytePtr(data)
        kbd_type = self.carbon.LMGetKbdType()
        translations = {}
        dead_keys = {}
        for modifiers in (0, 2, 4, 6, 8, 10, 12, 14):
            for code in (*LAYOUT_KEY_CODES, 0x31):
                text, dead = self.translate(layout, code, kbd_type, 0, modifiers)
                if dead:
                    spacing, _ = self.translate(layout, code, kbd_type, _K_UC_KEY_TRANSLATE_NO_DEAD_KEYS, modifiers)
                    if spacing and len(spacing) == 1:
                        dead_keys[code, modifiers] = (spacing, dead)
                elif text and len(text) == 1 and text.isprintable():
                    translations[code, modifiers] = text
        compositions = {}
        for dead_state in {state for _spacing, state in dead_keys.values()}:
            results = {}
            for code, modifiers in translations:
                composed, _ = self.translate(layout, code, kbd_type, 0, modifiers, dead_state)
                if composed and composed.isprintable():
                    results[code, modifiers] = composed
            compositions[dead_state] = results
        for key, (spacing, dead_state) in dead_keys.items():
            translations[key] = DeadKey(spacing, compositions=compositions[dead_state])
        return translations

    def current_translations(self):
        source = self.carbon.TISCopyCurrentKeyboardLayoutInputSource()
        if not source:
            return {}
        try:
            return self.layout_translations(source)
        finally:
            self.core.CFRelease(source)

    def _cf_string(self, ref) -> Optional[str]:
        if not ref:
            return None
        for size in (256, 1024):
            buf = ctypes.create_string_buffer(size)
            if self.core.CFStringGetCString(ref, buf, size, _K_CF_STRING_ENCODING_UTF8):
                return buf.value.decode("utf-8", "ignore")
        return None

    def _cf_bool(self, ref) -> bool:
        return bool(ref and self.core.CFBooleanGetValue(ref))

    def source_languages(self, source) -> Tuple[str, ...]:
        array = self.carbon.TISGetInputSourceProperty(source, self.languages_key)
        if not array:
            return ()
        count = int(self.core.CFArrayGetCount(array))
        result = []
        for index in range(max(0, count)):
            item = self.core.CFArrayGetValueAtIndex(array, index)
            text = self._cf_string(item)
            if text:
                result.append(text)
        return tuple(result)

    def source_id(self, source) -> Optional[str]:
        ref = self.carbon.TISGetInputSourceProperty(source, self.source_id_key)
        return self._cf_string(ref)

    def source_is_selectable(self, source) -> bool:
        enabled = self.carbon.TISGetInputSourceProperty(source, self.enabled_key)
        capable = self.carbon.TISGetInputSourceProperty(source, self.select_capable_key)
        return self._cf_bool(enabled) and self._cf_bool(capable)

    def source_language(
        self,
        source,
        *,
        allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
    ) -> Optional[str]:
        return keyboard_sync.language_from_tis(
            self.source_languages(source),
            self.source_id(source),
            allowed=allowed,
        )

    def current_language(
        self,
        *,
        allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
    ) -> Optional[str]:
        source = self.carbon.TISCopyCurrentKeyboardInputSource()
        if not source:
            return None
        try:
            return self.source_language(source, allowed=allowed)
        finally:
            self.core.CFRelease(source)

    def enabled_languages(
        self,
        *,
        allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
    ) -> Tuple[str, ...]:
        sources = self.carbon.TISCreateInputSourceList(None, False)
        if not sources:
            return ()
        found = []
        try:
            count = int(self.core.CFArrayGetCount(sources))
            for index in range(max(0, count)):
                source = self.core.CFArrayGetValueAtIndex(sources, index)
                if not source or not self.source_is_selectable(source):
                    continue
                lang = self.source_language(source, allowed=allowed)
                if lang is not None and lang not in found:
                    found.append(lang)
        finally:
            self.core.CFRelease(sources)
        return tuple(found)

    def select_language(
        self,
        language: str,
        *,
        allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
    ) -> bool:
        sources = self.carbon.TISCreateInputSourceList(None, False)
        if not sources:
            return False
        try:
            count = int(self.core.CFArrayGetCount(sources))
            for index in range(max(0, count)):
                source = self.core.CFArrayGetValueAtIndex(sources, index)
                if not source or not self.source_is_selectable(source):
                    continue
                if self.source_language(source, allowed=allowed) == language:
                    if self.carbon.TISSelectInputSource(source) == 0:
                        return True
        finally:
            self.core.CFRelease(sources)
        return False


_carbon = None


def _read_language(*, allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES) -> Optional[str]:
    if _carbon is None or not hasattr(_carbon, "current_language"):
        return None
    return _carbon.current_language(allowed=allowed)


def refresh() -> bool:
    """Main thread only. Re-reads the current layout into the table; on any failure the table
    keeps what it had, and the US answers stay underneath."""
    global _carbon, _language
    try:
        if _carbon is None:
            _carbon = _Carbon()
        if hasattr(_carbon, "current_language"):
            _language = _read_language()
        chars = _carbon.current_chars()
        if not chars:
            LOGGER.info("the keyboard layout has no key table; keys follow US positions")
            return False
        translations = _carbon.current_translations()
    except Exception:
        LOGGER.exception("could not read the keyboard layout; keys follow US positions")
        return False
    install(chars, translations)
    return True


def current_language() -> Optional[str]:
    """Cached by the main-thread observer; safe on the event-tap and link threads."""
    return _language


def installed_languages(*, allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES) -> Tuple[str, ...]:
    """Main thread only. Return unique normalised languages of enabled selectable input sources."""
    global _carbon
    if _carbon is None:
        refresh()
    if _carbon is None or not hasattr(_carbon, "enabled_languages"):
        return ()
    return _carbon.enabled_languages(allowed=allowed)


def _select_language(
    language: str,
    *,
    allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
) -> bool:
    global _carbon, _language
    target = keyboard_sync.normalise_language(language, allowed=allowed)
    if target is None:
        return False
    if _carbon is None:
        refresh()
    if _carbon is None or not hasattr(_carbon, "select_language"):
        return False
    if _read_language(allowed=allowed) == target:
        if allowed is keyboard_sync.LANGUAGES or target in keyboard_sync.LANGUAGES:
            _language = target
        return True
    if _carbon.select_language(target, allowed=allowed):
        refresh()
        confirmed = _read_language(allowed=allowed) == target
        if confirmed and (allowed is keyboard_sync.LANGUAGES or target in keyboard_sync.LANGUAGES):
            _language = target
        return confirmed
    LOGGER.warning("No enabled keyboard input source for %s; leaving the active source unchanged", target)
    return False


def _dispatch_on_main(callback) -> None:
    from PyObjCTools import AppHelper
    AppHelper.callAfter(callback)


def select_language(
    language: str,
    *,
    timeout: float = 0.5,
    allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
    admit=None,
) -> bool:
    """TIS APIs run on the main thread; cancel unstarted work and wait for an admitted call to finish."""
    target = keyboard_sync.normalise_language(language, allowed=allowed)
    if target is None:
        return False

    def select() -> bool:
        operation = lambda: _select_language(target, allowed=allowed)
        return bool(admit(operation) if admit is not None else operation())

    if threading.current_thread() is threading.main_thread():
        return select()
    if current_language() == target:
        return True
    done = threading.Event()
    cancelled = threading.Event()
    admission_lock = threading.Lock()
    started = False
    result = []

    def apply():
        nonlocal started
        with admission_lock:
            if cancelled.is_set():
                done.set()
                return
            started = True
        try:
            result.append(select())
        except Exception:
            LOGGER.exception("Could not select the keyboard input source")
        finally:
            done.set()

    try:
        _dispatch_on_main(apply)
    except Exception:
        LOGGER.exception("Could not queue keyboard input-source change on the main thread")
        return False
    if not done.wait(max(0.0, float(timeout))):
        with admission_lock:
            if not started:
                cancelled.set()
                LOGGER.warning("Timed out waiting for the keyboard input-source change")
                return False
        # TIS cannot cancel a call already running. Wait for it to finish before returning.
        done.wait()
    return bool(result and result[0])


def sync_keyboard_language(language: str) -> bool:
    """Receiver-facing entry point for switching the active macOS input source."""
    return select_language(language)


try:
    import Foundation
except ImportError:  # pragma: no cover - off macOS
    Foundation = None
else:
    class _LayoutObserver(Foundation.NSObject):
        def layoutChanged_(self, _note):
            refresh()


def watch():
    """Main thread. Refreshes now and on every change of input source, which macOS announces on the
    distributed centre and delivers on this thread's run loop. Returns the observer, which the
    caller keeps alive."""
    refresh()
    if Foundation is None:  # pragma: no cover - off macOS
        return None
    observer = _LayoutObserver.alloc().init()
    Foundation.NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_(
        observer, "layoutChanged:", INPUT_SOURCE_CHANGED, None
    )
    return observer
