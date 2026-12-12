"""Quartz CGEvent keyboard and mouse injection, the Mac twin of
win_app/input_injector.py.

`receiver.py` calls the same five functions on either machine. The wire's key
names are already Mac-shaped -- "cmd" is Command here and the Windows key
there -- so the Windows capture does the semantic mapping before sending and
nothing is translated on arrival.

Every non-scroll event posted from here carries INJECTED_MARK in its source
user data, which is how bridge.py's event tap tells Beamer's own injection
apart from a real hand on the Mac's own keyboard or trackpad: without that the
tap would read a pointer the PC is driving as a push against the Mac's crossing
edge and switch input straight back. Scroll events leave source user data at 0
so smooth-scrolling tools such as Mos can write their own marker across
CGEventCreateCopy; bridge.py recognises Beamer's own scroll events from
kCGEventSourceUnixProcessID instead.

Quartz is imported at module level and guarded the same way clipboard_mac
guards AppKit, so this module stays importable, and its behaviour fakeable,
on a machine without it.
"""

import ctypes
import functools
import logging
import sys
import threading
import time
import unicodedata
from typing import Dict, List, Optional, Set, Tuple

import keyboard_layout
from key_codes import KEY_NAME_TO_CODE, US_KEY_CODES

try:
    import Quartz
except ImportError:  # pragma: no cover - exercised only off macOS
    Quartz = None

try:
    import AppKit
except ImportError:  # pragma: no cover - exercised only off macOS
    AppKit = None

from core import protocol

LOGGER = logging.getLogger("Beamer")

# Stamped into every injected event's kCGEventSourceUserData. Any non-zero
# value would do; this one is recognisable in a log.
INJECTED_MARK = 0xBEA3

MODIFIER_FLAG_NAMES = {
    "cmd": "kCGEventFlagMaskCommand",
    "cmd_r": "kCGEventFlagMaskCommand",
    "shift": "kCGEventFlagMaskShift",
    "shift_r": "kCGEventFlagMaskShift",
    "alt": "kCGEventFlagMaskAlternate",
    "alt_r": "kCGEventFlagMaskAlternate",
    "ctrl": "kCGEventFlagMaskControl",
    "ctrl_r": "kCGEventFlagMaskControl",
    "caps_lock": "kCGEventFlagMaskAlphaShift",
}
# The modifiers that make a keystroke a shortcut rather than text. Shift is
# not one of them: a shifted character arrives as the character it produced.
CHORD_MODIFIERS = {"cmd", "cmd_r", "alt", "alt_r", "ctrl", "ctrl_r"}
US_SHIFTED = {
    "`": "~", "1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
    "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|", ";": ":", "'": '"', ",": "<", ".": ">", "/": "?",
}

BUTTONS = ("left", "right", "middle", "back", "forward")
# How close together, in seconds and pixels, two clicks must be for the
# second to count as a double click. Matches macOS's own default interval;
# a click whose clickState is never set past 1 can never open a file.
DOUBLE_CLICK_SECONDS = 0.5
DOUBLE_CLICK_SLOP_PX = 5

# Wheel units per line of "line"-mode scroll. Both platforms call one wheel
# notch a line, so this is 1; it is named rather than inlined because it is
# the knob to turn if a mouse wheel feels wrong on the Mac.
LINES_PER_NOTCH = 1.0
# A PC scrolls three lines a notch by default, so its notch posted as one line here moved a page a
# third as far as on the PC.
PC_LINES_PER_NOTCH = 3.0

# Media keys are not key events on a Mac: they arrive as NSSystemDefined events of subtype 8, the
# reverse of media_keys.decode. The NX key codes are IOKit's ev_keymap.h. There is no stop key on
# a Mac, and mapping it to play/pause would start playback that was paused, so it is dropped.
NX_SUBTYPE_AUX_CONTROL_BUTTONS = 8
NX_SYSDEFINED_EVENT_TYPE = 14
MEDIA_NX_KEYS = {
    "volume_up": 0,
    "volume_down": 1,
    "volume_mute": 7,
    "media_play_pause": 16,
    "media_next": 17,
    "media_prev": 18,
    "brightness_up": 2,
    "brightness_down": 3,
}
_MEDIA_STATE_DOWN = 0x0A
_MEDIA_STATE_UP = 0x0B

# Keys a PC has and a Mac keyboard does not, at the place an Apple extended keyboard puts them:
# F13, F14 and F15 are Print Screen, Scroll Lock and Pause, and the keypad's Clear is Num Lock.
WINDOWS_ONLY_KEY_CODES = {
    "print_screen": 0x69,
    "scroll_lock": 0x6B,
    "pause": 0x71,
    "num_lock": 0x47,
}
# The PC's browser back and forward keys, as the shortcut every Mac browser and Finder answers to.
BROWSER_KEY_CHORDS = {"browser_back": "[", "browser_forward": "]"}

# What each system gesture becomes: the shortcuts System Settings ships for them. Fingers moving
# left reveal the Space on the right, so swipe_left is Control+Right. Pinch was Launchpad, which
# macOS 26 removed along with its shortcut, so it has nothing to press.
GESTURE_CHORDS = {
    protocol.GESTURE_SWIPE_UP: ("ctrl", "up"),
    protocol.GESTURE_SWIPE_DOWN: ("ctrl", "down"),
    protocol.GESTURE_SWIPE_LEFT: ("ctrl", "right"),
    protocol.GESTURE_SWIPE_RIGHT: ("ctrl", "left"),
    protocol.GESTURE_SPREAD: ("f11",),
}

# A real arrow, function key, Home, End, Page Up, Page Down or forward delete event carries the Fn
# flag, and the arrows the numeric-pad flag too; system shortcuts (Control+arrows for Spaces, F11
# for Show Desktop) match on it, and a keyboard event made from nothing does not have it.
_ARROW_CODES = {KEY_NAME_TO_CODE[name] for name in ("left", "right", "up", "down")}
_KEYPAD_CODES = {code for name, code in KEY_NAME_TO_CODE.items() if name.startswith("numpad_")}
_FN_CODES = _ARROW_CODES | {KEY_NAME_TO_CODE[name] for name in ("home", "end", "page_up", "page_down", "delete")}
_FN_CODES |= {KEY_NAME_TO_CODE[f"f{number}"] for number in range(1, 21)}

_mods_down: Set[str] = set()
_held_codes: Dict[str, int] = {}
_keys_down: Set[str] = set()
_buttons_down: Set[str] = set()
_home_event_number = 50000
_last_click: Dict[str, Tuple[float, int, int, int]] = {}
_warned_names: Set[str] = set()
# The fraction of a wheel step not yet posted, per unit and axis (vertical, horizontal): a wheel
# event carries whole numbers only, so a scroll speed under one, or a trackpad's small deltas,
# would otherwise round to nothing every time.
_scroll_remainders: Dict[str, List[float]] = {"line": [0.0, 0.0], "pixel": [0.0, 0.0]}
_scroll_gesture = (False, False)
# One lock over the held-key bookkeeping and the post it describes: a session
# thread injecting while a reconnect's release_all snapshots and clears would
# otherwise press a key that nothing then remembers to release.
_state_lock = threading.RLock()
_HID_QUARTZ = Quartz
_power_api = None
_power_assertion_id = ctypes.c_uint32(0)
_power_last_activity = float("-inf")
_power_warning_logged = False
_POWER_API_UNAVAILABLE = object()
_IOPM_USER_ACTIVE_LOCAL = 0


def _load_power_api():
    if not sys.platform == "darwin":
        raise OSError("IOKit display activity is only available on macOS")
    core_foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    create_string = core_foundation.CFStringCreateWithCString
    create_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    create_string.restype = ctypes.c_void_p
    name = create_string(None, b"Beamer remote input", 0x08000100)
    if not name:
        raise OSError("CFStringCreateWithCString failed")
    declare_activity = iokit.IOPMAssertionDeclareUserActivity
    declare_activity.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    declare_activity.restype = ctypes.c_int32
    return declare_activity, name


def _wake_display_for_remote_input() -> None:
    global _power_api, _power_last_activity, _power_warning_logged
    now = time.monotonic()
    if now - _power_last_activity < 1.0 or _power_api is _POWER_API_UNAVAILABLE:
        return
    _power_last_activity = now
    try:
        if _power_api is None:
            _power_api = _load_power_api()
        declare_activity, name = _power_api
        status = declare_activity(name, _IOPM_USER_ACTIVE_LOCAL, ctypes.byref(_power_assertion_id))
        if status != 0:
            raise OSError(f"IOPMAssertionDeclareUserActivity returned {status}")
    except Exception as error:
        if not _power_warning_logged:
            LOGGER.warning("Could not wake the Mac display for remote input: %s", error)
            _power_warning_logged = True
        if _power_api is None:
            _power_api = _POWER_API_UNAVAILABLE


def _locked(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _state_lock:
            return function(*args, **kwargs)

    return wrapper


def _require():
    if Quartz is None:
        raise RuntimeError("Quartz event injection is only available on macOS")
    return Quartz


def current_flags(mods_down: Set[str]) -> int:
    quartz = _require()
    flags = 0
    for name in mods_down:
        attribute = MODIFIER_FLAG_NAMES.get(name)
        if attribute is not None:
            flags |= getattr(quartz, attribute)
    return flags


def key_flags(key_code: int) -> int:
    quartz = _require()
    flags = 0
    if key_code in _FN_CODES:
        flags |= quartz.kCGEventFlagMaskSecondaryFn
    if key_code in _ARROW_CODES or key_code in _KEYPAD_CODES:
        flags |= quartz.kCGEventFlagMaskNumericPad
    return flags


def _script(character: str) -> str:
    return unicodedata.name(character, "").split(" ")[0]


def _by_place(name: str, us: Optional[str], mods_down: Set[str]) -> Optional[int]:
    """The key at `us`, the place the sender's key sits on a US keyboard, for a character this
    layout cannot place: under a chord, which has to reach the app as a shortcut, and for a letter
    of another script than the one this layout types there, so a PC on Russian types this Mac's
    English and one on English types its Russian, as the Mac's own keyboard would. Anything else,
    an é from a French PC say, stays text: the key it sits on types something unrelated here."""
    code = US_KEY_CODES.get(us)
    if code is None:
        return None
    if mods_down & CHORD_MODIFIERS:
        return code
    here = keyboard_layout.char_for(code)
    us_character = US_SHIFTED.get(us) if mods_down & {"shift", "shift_r"} else us
    if name.isalpha() and here and (
            here.isalpha() and _script(name) != _script(here)
            or not here.isalpha() and _script(name) != "LATIN"):
        return code
    if here and name == us_character:
        # A US keyboard's own character, on a layout of another script, types what this Mac's
        # keyboard types there: ; from an English PC is ж on a Russian Mac (GitHub #44, #67).
        letter = here if here.isalpha() else keyboard_layout.char_for(US_KEY_CODES["a"])
        if letter and letter.isalpha() and _script(letter) != "LATIN":
            return code
    if (us in US_SHIFTED and not name.isalpha() and here
            and name != us_character):
        return code
    return None


# In `held`, in place of a key code: the press was typed as text and so is everything after it.
_TYPED_AS_TEXT = -1


def plan_key_event(name: str, down: bool, mods_down: Set[str], held: Optional[Dict[str, int]] = None, us: Optional[str] = None,
                   cased: bool = False) -> Optional[Tuple[int, Optional[str]]]:
    """Pure planning: (key code, unicode string or None) for one key, or None
    when there is nothing to send. Mutates `mods_down` exactly as inject_key
    does, so a test can inspect the bookkeeping. `held` keeps the key each
    character went down on, so its release lets go of that key even if the
    layout changed in between. `us` is where the key sits on a US keyboard,
    sent by a physical keyboard and absent from a phone's. `cased` is set for
    a key from a peer whose letters carry their case (the `caps_case`
    capability)."""
    lowered = name.lower()
    if lowered in MODIFIER_FLAG_NAMES:
        # Recorded before the event is built, so the modifier's own event
        # already carries the flag it sets -- which is what a flagsChanged
        # event does on real hardware.
        if down:
            mods_down.add(lowered)
        else:
            mods_down.discard(lowered)
    key_code = KEY_NAME_TO_CODE.get(lowered)
    if key_code is None:
        key_code = WINDOWS_ONLY_KEY_CODES.get(lowered)
    if key_code is not None:
        return key_code, None
    if len(name) != 1:
        if name not in _warned_names:
            LOGGER.warning("Unknown key name ignored: %r", name)
            _warned_names.add(name)
        return None
    # The key that types it on this Mac's own layout, so a chord like Cmd+C lands on the right
    # key, and a plain "z" from the PC is not posted as the US Z key, which types "y" on a
    # German Mac. keyboard_layout is also what bridge.py reads keys with, so the two directions
    # agree about which key is which.
    if held is not None and name in held:
        # A repeat stays on the key the press went down on, even if the layout changed since, so
        # its release lets go of the key that is actually down.
        key_code = held[name] if down else held.pop(name)
        return (0, name) if key_code == _TYPED_AS_TEXT else (key_code, None)
    if cased and name.isalpha() and name.islower() and mods_down & {"shift", "shift_r"} and not mods_down & CHORD_MODIFIERS:
        # A small letter with Shift held, as a keyboard with Caps Lock on sends one: the key with
        # Shift's flag would type its capital. Remembered, so that its repeats and its release go
        # the same way even after Shift is let go.
        if held is not None and down:
            held[name] = _TYPED_AS_TEXT
        return 0, name
    key_code = (_by_place(name, us, mods_down)
                if not name.isalpha() and not (mods_down & CHORD_MODIFIERS)
                else None)
    if key_code is None:
        key_code = keyboard_layout.code_for(name.lower())
    if key_code is None:
        key_code = _by_place(name, us, mods_down)
        if key_code is not None and name.isupper() and not mods_down:
            # A capital from caps lock: posting the key would type this layout's small letter.
            return 0, keyboard_layout.char_for(key_code).upper()
    if key_code is not None and (name.islower() or not name.isalpha() or mods_down):
        if held is not None and down:
            held[name] = key_code
        return key_code, None
    # A character this layout table cannot place -- an accent, an em dash, a
    # capital with no shift held. Typed as text: it lands correctly in a text
    # field, which is all a character with no chord on it has to do.
    return 0, name


def handles_key(name: str) -> bool:
    """Whether `name` is a key this module posts by some route other than a key code."""
    lowered = name.lower()
    return lowered in MEDIA_NX_KEYS or lowered in BROWSER_KEY_CHORDS or lowered in ("search", "spotlight", "dictation")


def _inject_media_key(nx_key: int, down: bool) -> None:
    if AppKit is None:
        raise RuntimeError("Media keys need AppKit, which is only available on macOS")
    state = _MEDIA_STATE_DOWN if down else _MEDIA_STATE_UP
    ns_event = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
        NX_SYSDEFINED_EVENT_TYPE,
        (0, 0),
        state << 8,
        0,
        0,
        None,
        NX_SUBTYPE_AUX_CONTROL_BUTTONS,
        (nx_key << 16) | (state << 8),
        -1,
    )
    event = None if ns_event is None else ns_event.CGEvent()
    if event is None:
        raise RuntimeError(f"NSEvent failed for media key {nx_key}")
    _post(event)


def _inject_browser_key(character: str) -> None:
    quartz = _require()
    # The US key, not this layout's: a German or French layout has no unshifted bracket, and its
    # plan would be key code 0, which under Command is Select All.
    code = US_KEY_CODES[character]
    flags = current_flags(_mods_down) | quartz.kCGEventFlagMaskCommand
    for down in (True, False):
        event = quartz.CGEventCreateKeyboardEvent(None, code, down)
        if event is None:
            raise RuntimeError(f"CGEventCreateKeyboardEvent failed for {character!r}")
        quartz.CGEventSetFlags(event, flags)
        _post(event)


def _inject_shortcut(modifier: str, key: str) -> None:
    quartz = _require()
    modifier_code = KEY_NAME_TO_CODE[modifier]
    key_code = KEY_NAME_TO_CODE[key]
    held = current_flags(_mods_down)
    held_with_modifier = held | quartz.kCGEventFlagMaskCommand
    steps = ((modifier_code, True, held_with_modifier), (key_code, True, held_with_modifier),
             (key_code, False, held_with_modifier), (modifier_code, False, held))
    for code, down, flags in steps:
        event = quartz.CGEventCreateKeyboardEvent(None, code, down)
        if event is None:
            raise RuntimeError(f"CGEventCreateKeyboardEvent failed for {key!r}")
        quartz.CGEventSetFlags(event, flags)
        _post(event)


@_locked
def inject_key(name: str, down: bool, us: Optional[str] = None, cased: bool = False) -> None:
    quartz = _require()
    lowered = name.lower()
    if lowered in MEDIA_NX_KEYS:
        _inject_media_key(MEDIA_NX_KEYS[lowered], bool(down))
        return
    if lowered in BROWSER_KEY_CHORDS:
        # One shortcut per press: the release has nothing left to let go of.
        if down:
            _inject_browser_key(BROWSER_KEY_CHORDS[lowered])
        return
    if lowered in ("search", "spotlight"):
        if down:
            _inject_shortcut("cmd", "space")
        return
    if lowered == "dictation":
        name = lowered = "f5"
    mods, held = set(_mods_down), dict(_held_codes)
    plan = plan_key_event(name, down, mods, held, us, cased)
    if plan is None:
        return
    key_code, text = plan
    event = quartz.CGEventCreateKeyboardEvent(None, key_code, bool(down))
    if event is None:
        raise RuntimeError(f"CGEventCreateKeyboardEvent failed for {name!r}")
    # Repeated downs arrive without a wire flag. Fresh CGEvents otherwise turn a hold into taps.
    quartz.CGEventSetIntegerValueField(event, quartz.kCGKeyboardEventAutorepeat,
                                     int(down and name in _keys_down))
    if text is None:
        quartz.CGEventSetFlags(event, current_flags(mods) | key_flags(key_code))
    else:
        quartz.CGEventKeyboardSetUnicodeString(event, len(text.encode("utf-16-le")) // 2, text)
        # Flags are deliberately cleared: the string says what to type, and
        # leaving shift set would have some apps type it twice over.
        quartz.CGEventSetFlags(event, 0)
    _post(event)
    _mods_down.clear()
    _mods_down.update(mods)
    _held_codes.clear()
    _held_codes.update(held)
    if lowered not in MODIFIER_FLAG_NAMES:
        if down:
            _keys_down.add(name)
        else:
            _keys_down.discard(name)


def inject_cased_key(name: str, down: bool, us: Optional[str] = None) -> None:
    """A key from a peer with the `caps_case` capability (WIRE.md section 2): each letter is typed
    in the case it arrived in. The receiver calls this in place of inject_key for such a peer."""
    inject_key(name, down, us, cased=True)


def sync_keyboard_language(language: str) -> bool:
    """Receiver-facing entry point for switching the active macOS input source."""
    return keyboard_layout.sync_keyboard_language(language)


def current_keyboard_language() -> Optional[str]:
    """Cached active input language for receiver-side layout sync."""
    return keyboard_layout.current_language()


def clamp_to_displays(x: int, y: int, rects) -> Tuple[int, int]:
    """The nearest point inside a display to (x, y). A move is clamped to the
    display it is already on where it can be, so a pointer on a shorter
    monitor cannot be pushed into the empty space beside a taller one and
    stick there -- which is the same outer-edge rule the return edge uses."""
    if not rects:
        return x, y
    for rect in rects:
        if rect.x <= x <= rect.right and rect.y <= y <= rect.bottom:
            return x, y
    best = None
    for rect in rects:
        cx = min(max(x, rect.x), rect.right)
        cy = min(max(y, rect.y), rect.bottom)
        distance = (cx - x) ** 2 + (cy - y) ** 2
        if best is None or distance < best[0]:
            best = (distance, cx, cy)
    return best[1], best[2]


def plan_click_state(button: str, x: int, y: int, now: float, last_click: Dict) -> int:
    """Pure planning: the clickState for this press -- 2 for a double click,
    3 for a triple -- given where and when the last one landed. Mutates
    `last_click`, as inject_mouse_button does."""
    previous = last_click.get(button)
    state = 1
    if previous is not None:
        when, px, py, previous_state = previous
        if (
            now - when <= DOUBLE_CLICK_SECONDS
            and abs(px - x) <= DOUBLE_CLICK_SLOP_PX
            and abs(py - y) <= DOUBLE_CLICK_SLOP_PX
        ):
            state = min(previous_state + 1, 3)
    last_click[button] = (now, x, y, state)
    return state


MOVE_EVENTS = {
    None: "kCGEventMouseMoved",
    "left": "kCGEventLeftMouseDragged",
    "right": "kCGEventRightMouseDragged",
    "middle": "kCGEventOtherMouseDragged",
    "back": "kCGEventOtherMouseDragged",
    "forward": "kCGEventOtherMouseDragged",
}
BUTTON_EVENTS = {
    "left": ("kCGEventLeftMouseDown", "kCGEventLeftMouseUp", "kCGMouseButtonLeft"),
    "right": ("kCGEventRightMouseDown", "kCGEventRightMouseUp", "kCGMouseButtonRight"),
    "middle": ("kCGEventOtherMouseDown", "kCGEventOtherMouseUp", "kCGMouseButtonCenter"),
    # The side buttons have no CoreGraphics constant; they are other buttons 3 and 4.
    "back": ("kCGEventOtherMouseDown", "kCGEventOtherMouseUp", 3),
    "forward": ("kCGEventOtherMouseDown", "kCGEventOtherMouseUp", 4),
}


# CGEventKeyboardSetUnicodeString carries a short string; longer text goes as several events.
TEXT_CHUNK_UNITS = 16


def text_chunks(text: str) -> List[str]:
    """`text` cut so that no chunk is longer than TEXT_CHUNK_UNITS UTF-16 units and a character
    outside the BMP, which takes two, is never split."""
    chunks, current, units = [], [], 0
    for char in text:
        size = 2 if ord(char) > 0xFFFF else 1
        if units + size > TEXT_CHUNK_UNITS:
            chunks.append("".join(current))
            current, units = [], 0
        current.append(char)
        units += size
    if current:
        chunks.append("".join(current))
    return chunks


@_locked
def inject_text(text: str) -> None:
    """Type `text` as characters rather than keys (WIRE.md section 10): each chunk is a key event
    that carries its string, with no flags so a held modifier cannot turn it into a shortcut."""
    quartz = _require()
    for chunk in text_chunks(text):
        for down in (True, False):
            event = quartz.CGEventCreateKeyboardEvent(None, 0, down)
            if event is None:
                raise RuntimeError("CGEventCreateKeyboardEvent failed for text")
            quartz.CGEventKeyboardSetUnicodeString(event, len(chunk.encode("utf-16-le")) // 2, chunk)
            quartz.CGEventSetFlags(event, 0)
            _post(event)


def _held_button() -> Optional[str]:
    for button in BUTTONS:
        if button in _buttons_down:
            return button
    return None


def _post(event, *, mark_user_data: bool = True) -> None:
    quartz = _require()
    # Only an event bound for the system's HID tap is user activity; a swapped-in fake must not keep a real display awake.
    if quartz is _HID_QUARTZ:
        _wake_display_for_remote_input()
    if mark_user_data:
        quartz.CGEventSetIntegerValueField(event, quartz.kCGEventSourceUserData, INJECTED_MARK)
    quartz.CGEventPost(quartz.kCGHIDEventTap, event)


def _mouse_event(event_name: str, x: int, y: int, button_name: Optional[str]):
    quartz = _require()
    if button_name is None:
        button = 0
    elif isinstance(button_name, int):
        button = button_name
    else:
        button = getattr(quartz, button_name)
    event = quartz.CGEventCreateMouseEvent(
        None, getattr(quartz, event_name), quartz.CGPointMake(float(x), float(y)), button
    )
    if event is None:
        raise RuntimeError(f"CGEventCreateMouseEvent failed for {event_name}")
    quartz.CGEventSetFlags(event, current_flags(_mods_down))
    return event


def inject_mouse_move(dx: int, dy: int) -> None:
    import desktop_mac

    quartz = _require()
    x, y = desktop_mac.cursor_position()
    x, y = clamp_to_displays(x + int(dx), y + int(dy), desktop_mac.monitors())
    held = _held_button()
    event = _mouse_event(MOVE_EVENTS[held], x, y, None if held is None else BUTTON_EVENTS[held][2])
    # The deltas as well as the point: anything reading raw mouse movement --
    # a game, a 3D viewport -- sees nothing without them.
    quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventDeltaX, int(dx))
    quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventDeltaY, int(dy))
    _post(event)
    desktop_mac.note_posted((x, y))


def place_pointer(x: int, y: int) -> None:
    """Move the pointer to a point behind any posted move still in flight (desktop_mac)."""
    import desktop_mac

    quartz = _require()
    held = _held_button()
    event = _mouse_event(MOVE_EVENTS[held], x, y, None if held is None else BUTTON_EVENTS[held][2])
    _post(event)
    desktop_mac.note_posted((x, y))


@_locked
def inject_home_press(x, y) -> None:
    global _home_event_number
    quartz = _require()
    source = quartz.CGEventSourceCreate(quartz.kCGEventSourceStatePrivate)
    if source is None:
        raise RuntimeError("CGEventSourceCreate failed for home press")
    quartz.CGEventSourceSetLocalEventsSuppressionInterval(source, 0)
    _home_event_number += 1
    for down in (False, True):
        event = quartz.CGEventCreateMouseEvent(
            source, quartz.kCGEventLeftMouseDown if down else quartz.kCGEventLeftMouseUp,
            quartz.CGPointMake(float(x), float(y)), quartz.kCGMouseButtonLeft)
        if event is None:
            raise RuntimeError("CGEventCreateMouseEvent failed for home press")
        quartz.CGEventSetFlags(event, current_flags(_mods_down))
        quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventNumber, _home_event_number)
        quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventClickState, 1)
        if down:
            _buttons_down.add("left")
            _last_click["left"] = (time.monotonic(), x, y, 1)
        else:
            _buttons_down.discard("left")
        _post(event)


@_locked
def inject_mouse_button(button: str, down: bool) -> None:
    import desktop_mac

    quartz = _require()
    names = BUTTON_EVENTS.get(button)
    if names is None:
        LOGGER.warning("Unknown mouse button ignored: %r", button)
        return
    down_name, up_name, button_name = names
    x, y = desktop_mac.cursor_position()
    event = _mouse_event(down_name if down else up_name, x, y, button_name)
    if down:
        _buttons_down.add(button)
        state = plan_click_state(button, x, y, time.monotonic(), _last_click)
    else:
        _buttons_down.discard(button)
        previous = _last_click.get(button)
        state = previous[3] if previous is not None else 1
    quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventClickState, state)
    _post(event)


def plan_scroll_units(
    dy, dx, mode: str, remainders: Dict[str, List[float]], lines_per_notch=LINES_PER_NOTCH
) -> Tuple[int, int, int]:
    """Pure planning: (unit, whole vertical steps, whole horizontal steps) for one scroll, the
    fraction not yet whole kept in `remainders` for the next. The same arithmetic the PC's
    plan_scroll_units does, truncating toward zero so a remainder never reverses direction."""
    quartz = _require()
    if mode == "pixel":
        unit, key, scale = quartz.kCGScrollEventUnitPixel, "pixel", 1.0
    else:
        unit, key, scale = quartz.kCGScrollEventUnitLine, "line", lines_per_notch
    accum = remainders[key]
    accum[0] += float(dy) * scale
    accum[1] += float(dx) * scale
    whole_y, whole_x = int(accum[0]), int(accum[1])
    accum[0] -= whole_y
    accum[1] -= whole_x
    return unit, whole_y, whole_x


def _inject_scroll(dy, dx, mode, lines_per_notch, phase=0, momentum=0) -> None:
    global _scroll_gesture
    quartz = _require()
    unit, wheel_y, wheel_x = plan_scroll_units(dy, dx, mode, _scroll_remainders, lines_per_notch)
    if not wheel_y and not wheel_x and not phase and not momentum:
        return
    event = quartz.CGEventCreateScrollWheelEvent(None, unit, 2, wheel_y, wheel_x)
    if event is None:
        raise RuntimeError("CGEventCreateScrollWheelEvent failed")
    quartz.CGEventSetFlags(event, current_flags(_mods_down))
    if phase or momentum:
        quartz.CGEventSetIntegerValueField(event, quartz.kCGScrollWheelEventIsContinuous, 1)
        quartz.CGEventSetIntegerValueField(event, quartz.kCGScrollWheelEventScrollPhase, phase)
        quartz.CGEventSetIntegerValueField(event, quartz.kCGScrollWheelEventMomentumPhase, momentum)
    _post(event, mark_user_data=False)
    if phase or momentum:
        _scroll_gesture = (phase in (1, 2, 128), momentum in (1, 2))


@_locked
def inject_scroll(dy, dx=0.0, mode: str = "line") -> None:
    _inject_scroll(dy, dx, mode, LINES_PER_NOTCH)


@_locked
def inject_scroll_from_peer(dy, dx=0.0, mode: str = "line", peer_platform="") -> None:
    lines_per_notch = PC_LINES_PER_NOTCH if peer_platform in ("windows", "linux") else LINES_PER_NOTCH
    _inject_scroll(dy, dx, mode, lines_per_notch)


@_locked
def inject_scroll_phased(dy, dx, phase, momentum) -> None:
    _inject_scroll(dy, dx, "pixel", LINES_PER_NOTCH, phase, momentum)


def reset_scroll_remainders() -> None:
    for accum in _scroll_remainders.values():
        accum[0] = accum[1] = 0.0


@_locked
def inject_gesture(name: str) -> None:
    """A system gesture the sender classified, pressed as the shortcut System Settings binds to
    it, so this Mac's own choices in Trackpad and Keyboard Shortcuts apply. A gesture with no
    shortcut is logged once and dropped."""
    chord = GESTURE_CHORDS.get(name)
    if chord is None:
        if name not in _warned_names:
            LOGGER.warning("Gesture %r has no shortcut on this Mac and is ignored", name)
            _warned_names.add(name)
        return
    # A modifier the sender is already holding is part of the chord and stays down after it.
    pressed = [key for key in chord if key not in _mods_down]
    for key in pressed:
        inject_key(key, down=True)
    for key in reversed(pressed):
        inject_key(key, down=False)


@_locked
def release_all() -> None:
    """Release held keys, buttons and scroll gestures when input ownership ends."""
    global _scroll_gesture
    phase, momentum = _scroll_gesture
    if phase or momentum:
        try:
            _inject_scroll(0, 0, "pixel", LINES_PER_NOTCH, 8 if phase else 0, 3 if momentum else 0)
        except Exception:
            LOGGER.exception("Could not end the remote scroll gesture")
        finally:
            _scroll_gesture = (False, False)
    for name in sorted(_mods_down) + sorted(_keys_down | _held_codes.keys()):
        try:
            inject_key(name, down=False)
        except Exception:
            LOGGER.exception("Could not release %r", name)
    for button in sorted(_buttons_down):
        try:
            inject_mouse_button(button, down=False)
        except Exception:
            LOGGER.exception("Could not release the %s mouse button", button)
    _mods_down.clear()
    _held_codes.clear()
    _keys_down.clear()
    _buttons_down.clear()
    reset_scroll_remainders()
