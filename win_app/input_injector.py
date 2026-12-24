"""Win32 SendInput keyboard and mouse injection."""

import ctypes
import functools
import logging
import os
import subprocess
import sys
import threading
import time
import unicodedata
from typing import Callable, Dict, List, Optional, Set, Tuple

from core.keytable import EVDEV_US
from core.i18n import tr
from core import windows_tools
from input_blocker import foreground_blocker
from firewall_win import is_elevated
try:
    from keyboard_language import (
        current_language as current_keyboard_language,
        select_language as sync_keyboard_language,
    )
except ModuleNotFoundError:
    from win_app.keyboard_language import (
        current_language as current_keyboard_language,
        select_language as sync_keyboard_language,
    )


LOGGER = logging.getLogger(__name__)
cursor_moved = threading.Event()
on_problem = None
# Called with (blocker, kind) on the input thread each time Windows proves a higher-integrity
# foreground keeps Beamer's input out; it must hand off and return at once.
on_blocked = None
_problem_at = float("-inf")
_problem_logged = None
# Blocker key: when its notice was shown. A window that stays put (Lorby's 57 refusals) is told
# once, but the NVIDIA tray menu keeps one window for days and was silent the next time.
_problem_notified = {}
PROBLEM_REARM_SECONDS = 3600
_problem_lock = threading.Lock()
RELEASE_DESKTOP = "BeamerRelease-"
desktop_gate = threading.Lock()


def report_input_problem(blocker=None, *, operation="input", error=None) -> None:
    global _problem_logged
    blocker = blocker if blocker is not None else foreground_blocker()
    with _problem_lock:
        log_problem = blocker.key != _problem_logged
        _problem_logged = blocker.key
    if log_problem:
        LOGGER.warning(
            "%s refused (last_error=%s): process=%r pid=%s class=%r elevated=%s integrity=%s query_error=%s",
            operation, error, blocker.process_name, blocker.pid, blocker.window_class,
            blocker.elevated, blocker.integrity, blocker.query_error,
        )
    kind = blocker.blocking(receiver_elevated=is_elevated())
    blocked = on_blocked
    if kind is None or blocked is None:
        notify_input_problem(blocker)
        return
    try:
        blocked(blocker, kind)
    except Exception:
        LOGGER.exception("Could not report the blocked input")


def notify_input_problem(blocker) -> None:
    global _problem_at
    with _problem_lock:
        now = time.monotonic()
        told = _problem_notified.get(blocker.key)
        notify = on_problem if (on_problem is not None and (told is None or now - told >= PROBLEM_REARM_SECONDS)
                                and now - _problem_at >= 30) else None
        if notify is not None:
            _problem_at = now
            _problem_notified[blocker.key] = now
    if notify is not None:
        notify(blocker.message(receiver_elevated=is_elevated()))

_IS_WINDOWS = sys.platform == "win32"

user32 = ctypes.WinDLL("user32", use_last_error=True) if _IS_WINDOWS else None
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if _IS_WINDOWS else None


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

if _IS_WINDOWS:
    user32.VkKeyScanW.restype = ctypes.c_short
    user32.VkKeyScanW.argtypes = [ctypes.c_wchar]
    user32.VkKeyScanExW.restype = ctypes.c_short
    user32.VkKeyScanExW.argtypes = [ctypes.c_wchar, ctypes.c_void_p]
    user32.MapVirtualKeyW.restype = ctypes.c_uint
    user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
    user32.MapVirtualKeyExW.restype = ctypes.c_uint
    user32.MapVirtualKeyExW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    user32.GetKeyboardLayout.restype = ctypes.c_void_p
    user32.GetKeyboardLayout.argtypes = [ctypes.c_ulong]
    user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.ToUnicodeEx.restype = ctypes.c_int
    user32.ToUnicodeEx.argtypes = [
        ctypes.c_uint, ctypes.c_uint, ctypes.c_char * 256, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p,
    ]
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetKeyState.restype = ctypes.c_short
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    user32.MonitorFromPoint.argtypes = [_POINT, ctypes.c_uint]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong),
    ]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

# Stamped into the dwExtraInfo of every INPUT this module sends, and the same
# value the Mac stamps into kCGEventSourceUserData. Raw Input has no injected
# flag: a SendInput move reaches a WM_INPUT sink exactly as the hand's does,
# hDevice NULL, and this value coming back in RAWMOUSE.ulExtraInformation is
# the only thing that tells the two apart.
INJECTED_MARK = 0xBEA3

# What each key types on a US keyboard, by scan code, which names the key's place rather than its
# label. Key messages carry it as `us` both ways, and a character this layout cannot type lands on
# its place when it has to (_by_place). Set-1 scan codes are evdev codes, so it is the key table's.
SCAN_TO_US: Dict[int, str] = EVDEV_US
US_SCAN_CODES = {char: scan for scan, char in SCAN_TO_US.items()}
MAPVK_VSC_TO_VK = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MAPVK_VK_TO_VSC = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
XBUTTON1 = 0x0001
XBUTTON2 = 0x0002
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _INPUTUNION)]


def _send_input(*inputs: INPUT) -> None:
    if user32 is None:
        raise RuntimeError("Win32 SendInput is only available on Windows")
    count = len(inputs)
    array = (INPUT * count)(*inputs)
    with desktop_gate:
        ctypes.set_last_error(0)
        sent = user32.SendInput(count, array, ctypes.sizeof(INPUT))
        error = ctypes.get_last_error() or None
    if sent != count:
        blocker = foreground_blocker()
        report_input_problem(blocker, operation="SendInput", error=error)
        if blocker.window_class == GAMEINPUT_WINDOW_CLASS:
            release_gameinput_foreground()
        raise OSError(error or 0, "Windows refused Beamer's input")


def _foreground_layout():
    if user32 is None:
        raise RuntimeError("GetKeyboardLayout is only available on Windows")
    window = user32.GetForegroundWindow()
    thread = user32.GetWindowThreadProcessId(window, None) if window else 0
    return user32.GetKeyboardLayout(thread)


def _vk_key_scan(ch: str) -> int:
    """Look up the VK + shift-state byte for a character via VkKeyScanExW on the foreground layout.

    Returns the raw 16-bit result (low byte VK, high byte shift state) or
    -1 if the character can't be produced by the current keyboard layout.
    """
    if user32 is None:
        raise RuntimeError("VkKeyScanW is only available on Windows")
    layout = _foreground_layout()
    if layout and hasattr(user32, "VkKeyScanExW"):
        return user32.VkKeyScanExW(ch, layout)
    return user32.VkKeyScanW(ch)


def _map_virtual_key(vk: int) -> int:
    """Look up the hardware scan code for a virtual-key code."""
    if user32 is None:
        raise RuntimeError("MapVirtualKeyW is only available on Windows")
    layout = _foreground_layout()
    if layout and hasattr(user32, "MapVirtualKeyExW"):
        return user32.MapVirtualKeyExW(vk, MAPVK_VK_TO_VSC, layout)
    return user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)


def _key_at(us: str) -> Optional[Tuple[int, Optional[str]]]:
    """The virtual key at `us`'s place on this layout and the character it types there
    unshifted (None for a dead key or none), or None for a place with no scan code."""
    if user32 is None:
        raise RuntimeError("MapVirtualKeyW is only available on Windows")
    scan = US_SCAN_CODES.get(us)
    if scan is None:
        return None
    layout = _foreground_layout()
    vk = (user32.MapVirtualKeyExW(scan, MAPVK_VSC_TO_VK, layout)
          if layout and hasattr(user32, "MapVirtualKeyExW")
          else user32.MapVirtualKeyW(scan, MAPVK_VSC_TO_VK))
    if not vk:
        return None
    # Not MapVirtualKeyW's MAPVK_VK_TO_CHAR, which answers A to Z for the letter keys on every
    # layout: on Russian the C key would read as "c" and a letter from an English Mac stay text.
    # Flag 1<<2 leaves the keyboard state alone, so a dead key here eats no accent being typed.
    buffer = ctypes.create_unicode_buffer(8)
    count = user32.ToUnicodeEx(vk, scan, (ctypes.c_char * 256)(), buffer, len(buffer), 1 << 2, layout)
    return vk, buffer.value[:count] if count == 1 else None


VK_MAP = {
    **{f"numpad_{digit}": 0x60 + digit for digit in range(10)},
    "numpad_multiply": 0x6a, "numpad_add": 0x6b, "numpad_separator": 0x6c,
    "numpad_subtract": 0x6d, "numpad_decimal": 0x6e, "numpad_divide": 0x6f,
    "numpad_enter": 0x0d, "numpad_equal": 0x92,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "page_down": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "shift": 0xA0,
    "shift_r": 0xA1,
    "ctrl": 0xA2,
    "ctrl_r": 0xA3,
    "alt": 0xA4,
    "alt_r": 0xA5,
    "cmd": 0x5B,
    "cmd_r": 0x5C,
    "caps_lock": 0x14,
    "hangul": 0x15,
    "hanja": 0x19,
    "insert": 0x2D,
    "menu": 0x5D,
    "num_lock": 0x90,
    "scroll_lock": 0x91,
    "print_screen": 0x2C,
    "pause": 0x13,
    "media_play_pause": 0xB3,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "browser_back": 0xA6,
    "browser_forward": 0xA7,
    "browser_refresh": 0xA8,
    "browser_stop": 0xA9,
    "browser_search": 0xAA,
    "browser_favourites": 0xAB,
    "browser_home": 0xAC,
    "mail": 0xB4,
    "media_select": 0xB5,
    "launch_app1": 0xB6,
    "launch_app2": 0xB7,
}

for _index in range(1, 13):
    VK_MAP[f"f{_index}"] = 0x70 + (_index - 1)
for _index in range(13, 21):
    VK_MAP[f"f{_index}"] = 0x7C + (_index - 13)

# Named keys that require the extended-key flag (E0 scan prefix) so games,
# RDP sessions and low-level keyboard hooks read them correctly.
EXTENDED_KEYS = {
    "numpad_divide", "numpad_enter",
    "up",
    "down",
    "left",
    "right",
    "insert",
    "delete",
    "home",
    "end",
    "page_up",
    "page_down",
    "ctrl_r",
    "alt_r",
    "cmd",
    "cmd_r",
    "num_lock",
    "print_screen",
    "media_play_pause",
    "media_next",
    "media_prev",
    "media_stop",
    "volume_mute",
    "volume_down",
    "volume_up",
    "browser_back",
    "browser_forward",
    "browser_refresh",
    "browser_stop",
    "browser_search",
    "browser_favourites",
    "browser_home",
    "mail",
    "media_select",
    "launch_app1",
    "launch_app2",
}

# Modifier key names that participate in chording with character keys.
MODIFIER_KEYS = {"ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r", "shift", "shift_r"}

# Either shift key satisfies a VkKeyScanW "shift required" result: the Mac
# forwards shift physically as its own keydown/keyup, so if one is currently
# held, the keyboard state agrees with what VkKeyScanW resolved the
# character from.
SHIFT_KEYS = {"shift", "shift_r"}

CHORD_KEYS = MODIFIER_KEYS - SHIFT_KEYS

VkLookup = Callable[[str], int]
ScanLookup = Callable[[int], int]
PlaceLookup = Callable[[str], Optional[Tuple[int, Optional[str]]]]

# Characters we've already logged an unsupported-combo warning for, so we
# don't spam the log for every repeat keypress.
_warned_chars: Set[str] = set()


def _keybd_input(vk: int, scan: int, flags: int) -> INPUT:
    key_input = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=INJECTED_MARK)
    return INPUT(type=INPUT_KEYBOARD, union=_INPUTUNION(ki=key_input))


def caps_lock_on() -> bool:
    """Caps Lock as Windows has it right now: the flip a plain letter key here would apply."""
    if not _IS_WINDOWS or user32 is None:
        return False
    return bool(user32.GetKeyState(0x14) & 1)


US_SHIFTED = {
    "`": "~", "1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
    "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|", ";": ":", "'": '"', ",": "<", ".": ">", "/": "?",
}


def _script(character: str) -> str:
    return unicodedata.name(character, "").split(" ")[0]


def _by_place(ch: str, us: Optional[str], mods_down: Set[str], place_lookup: Optional[PlaceLookup]) -> Optional[Tuple[int, Optional[str]]]:
    """The virtual key at `us`, the place the sender's key sits on a US keyboard, and what it
    types here, for a character this layout cannot type: under a chord, which has to reach the
    app as a shortcut, and for a letter of another script than the one this layout types there,
    so a Mac on Russian types this PC's English and one on English its Russian, as the PC's own
    keyboard would. Anything else, an é from a French Mac say, stays text: the key it sits on
    types something unrelated here. The twin of input_injector_mac._by_place."""
    if us is None or place_lookup is None:
        return None
    place = place_lookup(us)
    if place is None:
        return None
    here = place[1]
    if mods_down & CHORD_KEYS:
        return place
    if ch.isalpha() and here and (
            here.isalpha() and _script(ch) != _script(here)
            or not here.isalpha() and _script(ch) != "LATIN"):
        return place
    if us in US_SHIFTED and not ch.isalpha() and here:
        us_character = US_SHIFTED.get(us) if mods_down & SHIFT_KEYS else us
        if ch != us_character:
            return place
    if here and ch == (US_SHIFTED.get(us) if mods_down & SHIFT_KEYS else us):
        # A US keyboard's own character, on a layout of another script, types what this PC's
        # keyboard types there: @ from an English PC is " on a Russian one (GitHub #67).
        letter = here if here.isalpha() else (place_lookup("a") or (0, None))[1]
        if letter and letter.isalpha() and _script(letter) != "LATIN":
            return place
    return None


def plan_key_inputs(
    name: str,
    down: bool,
    mods_down: Set[str],
    char_vk_down: Dict[str, int],
    vk_lookup: VkLookup,
    scan_lookup: ScanLookup,
    us: Optional[str] = None,
    place_lookup: Optional[PlaceLookup] = None,
    caps_lock: Optional[bool] = None,
) -> List[Tuple[int, int, int]]:
    """Pure planning logic: decide which (wVk, wScan, flags) tuples to send.

    Mutates mods_down / char_vk_down to track state across calls, exactly
    like inject_key does, so callers (tests) can inspect the bookkeeping.
    Returns an empty list if the key should be dropped. `us` is where the
    key sits on a US keyboard, sent by a physical keyboard and absent from
    a phone's. `caps_lock` is this PC's Caps Lock, given only for a key from
    a peer whose letters carry their case (the `caps_case` capability): the
    letter is then typed in the case it arrived in. None keeps 1.6's
    receiver-owned lock behaviour for legacy peers.
    """
    keyup_flag = 0 if down else KEYEVENTF_KEYUP
    lowered = name.lower()

    if lowered in MODIFIER_KEYS:
        if down:
            mods_down.add(lowered)
        else:
            mods_down.discard(lowered)

    # Named key (arrows, modifiers, function keys, etc.)
    if lowered in VK_MAP:
        vk = VK_MAP[lowered]
        scan = scan_lookup(vk)
        flags = keyup_flag
        if 0x60 <= vk <= 0x69 or vk == 0x6E:
            # VK_NUMPADn forces digits; physical scans let this PC's Num Lock select navigation.
            flags |= KEYEVENTF_SCANCODE
        if lowered in EXTENDED_KEYS:
            flags |= KEYEVENTF_EXTENDEDKEY
        return [(vk, scan, flags)]

    # Single character. Prefer the real VK+scan keystroke path whenever the
    # current keyboard layout can produce it plainly, or with only the shift
    # state the Mac is already physically forwarding -- not just when a
    # chord modifier (ctrl/alt/win) happens to be held. A bare character
    # sent purely as KEYEVENTF_UNICODE produces WM_CHAR-style text but no
    # usable keyCode, so anything listening for a real keydown (games, media
    # shortcuts like YouTube's "k" to pause) never sees it, even though a
    # text field happily receives the character. Unicode remains the
    # fallback for whatever the VK path can't safely cover.
    if len(name) == 1:
        ch = name
        if ch in char_vk_down:
            # A repeat stays on the key the press went down on, even if the layout changed since,
            # so its release lets go of the key that is actually down.
            vk = char_vk_down[ch] if down else char_vk_down.pop(ch)
            return [(vk, scan_lookup(vk), keyup_flag)]

        result = vk_lookup(ch) if down else -1
        place = (_by_place(ch, us, mods_down, place_lookup)
                 if result == -1 or (not ch.isalpha() and not (mods_down & CHORD_KEYS))
                 else None)
        if not down:
            return [(0, ord(ch), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        if place is not None:
            vk, here = place
            if (caps_lock is not None and here and here.isalpha() and ch.isalpha() and not mods_down & CHORD_KEYS
                    and (bool(mods_down & SHIFT_KEYS) ^ caps_lock) != ch.isupper()):
                typed = here.upper() if ch.isupper() else here.lower()
                if len(typed) == 1:
                    return [(0, ord(typed), KEYEVENTF_UNICODE)]
            char_vk_down[ch] = vk
            return [(vk, scan_lookup(vk), keyup_flag)]
        if result == -1:
            if ch not in _warned_chars:
                LOGGER.warning("Unsupported character for this keyboard layout: %r", ch)
                _warned_chars.add(ch)
            return [(0, ord(ch), KEYEVENTF_UNICODE | keyup_flag)]

        vk = result & 0xFF
        shift_state = (result >> 8) & 0xFF
        shift_only = shift_state == 0x01
        # From a peer whose letters carry their case (`caps_case`), this PC's Caps Lock must not
        # have the last word over it: a plain key here would type capitals on a locked PC whatever
        # was sent, and a Caps Lock that came on could not be turned off from the sender's keyboard.
        # Chords are exempt: they have no case and must reach the app as the real key.
        if (caps_lock is not None and ch.isalpha() and not mods_down & CHORD_KEYS
                and (bool(mods_down & SHIFT_KEYS) ^ caps_lock) != ch.isupper()):
            return [(0, ord(ch), KEYEVENTF_UNICODE | keyup_flag)]
        # Legacy peers (caps_lock is None) keep 1.6's receiver-owned lock behaviour: physical
        # letters use this PC's Caps Lock and the forwarded Shift, never the sender's case.
        physical_letter = caps_lock is None and us is not None and ch.isalpha()
        if (mods_down & CHORD_KEYS or shift_state == 0
                or (shift_only and (mods_down & SHIFT_KEYS or physical_letter))):
            scan = scan_lookup(vk)
            char_vk_down[ch] = vk
            return [(vk, scan, keyup_flag)]
        if shift_state & 0xFE:
            # Needs ctrl/alt (AltGr) or some other combo bit we can't
            # fabricate without also toggling a modifier the user isn't
            # actually holding.
            if ch not in _warned_chars:
                LOGGER.warning("Combo not possible for this character on this layout: %r", ch)
                _warned_chars.add(ch)
        # Text without a physical place still preserves its requested case (for example, a phone).
        return [(0, ord(ch), KEYEVENTF_UNICODE | keyup_flag)]

    LOGGER.warning("Unknown key name ignored: %r", name)
    return []


_mods_down: Set[str] = set()
_char_vk_down: Dict[str, int] = {}
_named_down: Dict[str, Tuple[int, int, int]] = {}
_release_generation = 0
# One lock over the held-key bookkeeping and the send it describes: a session
# thread injecting while a reconnect's release_all snapshots and clears would
# otherwise press a key that nothing then remembers to release.
_state_lock = threading.RLock()


def _locked(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _state_lock:
            return function(*args, **kwargs)

    return wrapper


@_locked
def inject_key(name: str, down: bool, us: Optional[str] = None, cased: bool = False) -> None:
    LOGGER.debug("key %s %s (mods held: %s)", name, "down" if down else "up", sorted(_mods_down))
    lowered = name.lower()
    chords = {"search": (0x5B, 0x53), "dictation": (0x5B, 0x48), "mic_mute": (0x5B, 0x12, 0x4B)}
    if lowered in chords:
        if down:
            sequence = chords[lowered]
            plan = [(vk, 0, 0) for vk in sequence]
            plan += [(vk, 0, KEYEVENTF_KEYUP) for vk in reversed(sequence)]
            _send_input(*(_keybd_input(vk, scan, flags) for vk, scan, flags in plan))
        return
    if lowered in ("brightness_up", "brightness_down"):
        from brightness_worker import submit

        if down:
            submit(1 if lowered == "brightness_up" else -1)
        return
    held = _named_down.get(lowered) if lowered in VK_MAP and lowered not in MODIFIER_KEYS else None
    mods = set(_mods_down)
    chars = None
    if held is not None:
        vk, scan, flags = held
        plan = [(vk, scan, flags if down else flags | KEYEVENTF_KEYUP)]
    else:
        chars = dict(_char_vk_down)
        plan = plan_key_inputs(name, down, mods, chars, _vk_key_scan, _map_virtual_key, us, _key_at,
                               caps_lock=caps_lock_on() if cased else None)
    if not plan:
        return
    _send_input(*(_keybd_input(vk, scan, flags) for vk, scan, flags in plan))
    _mods_down.clear()
    _mods_down.update(mods)
    if lowered in VK_MAP and lowered not in MODIFIER_KEYS:
        if down:
            _named_down[lowered] = plan[0]
        else:
            _named_down.pop(lowered, None)
    if chars is not None:
        _char_vk_down.clear()
        _char_vk_down.update(chars)


def inject_cased_key(name: str, down: bool, us: Optional[str] = None) -> None:
    """A key from a peer with the `caps_case` capability (WIRE.md section 2): its letters follow the
    Caps Lock presses it forwarded, so each is typed in the case it arrived in. The receiver calls
    this in place of inject_key for such a peer, and inject_key for every other."""
    inject_key(name, down, us, cased=True)


def plan_text_inputs(text: str) -> List[Tuple[int, int, int]]:
    """(vk, scan, flags) for typing `text` as characters: a Unicode down and up for each UTF-16 code
    unit, so a character outside the Basic Multilingual Plane goes as its surrogate pair."""
    plan = []
    data = text.encode("utf-16-le")
    for index in range(0, len(data), 2):
        unit = int.from_bytes(data[index:index + 2], "little")
        plan.append((0, unit, KEYEVENTF_UNICODE))
        plan.append((0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    return plan


@_locked
def inject_text(text: str) -> None:
    """Types `text` as it stands (WIRE.md section 10): the layout and any modifier held play no part."""
    plan = plan_text_inputs(text)
    if plan:
        _send_input(*(_keybd_input(vk, scan, flags) for vk, scan, flags in plan))


def _mouse_input(dx: int, dy: int, data: int, flags: int) -> INPUT:
    mouse_input = MOUSEINPUT(dx=dx, dy=dy, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=INJECTED_MARK)
    return INPUT(type=INPUT_MOUSE, union=_INPUTUNION(mi=mouse_input))


def inject_mouse_move(dx: int, dy: int) -> None:
    _check_moves_land(dx, dy)
    _send_input(_mouse_input(dx, dy, 0, MOUSEEVENTF_MOVE))
    if dx or dy:
        cursor_moved.set()
    watch_foreground()


# Moves in a row that had room to move the cursor and left it where it was.
DROPPED_MOVES = 12
MONITOR_DEFAULTTONULL = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _fresh_moves() -> dict:
    return {"at": None, "room": False, "dropped": 0, "told": False}


_moves = _fresh_moves()


def _check_moves_land(dx: int, dy: int) -> None:
    """Windows can drop a SendInput move while SetCursorPos still works. If the dropped moves
    leave the pointer at an edge, a move in the other direction can send input home without
    warning. SendInput is asynchronous, so each move is judged by the cursor the next one
    finds: a move that had room on a monitor and left the cursor still counts as dropped."""
    point = _POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        return
    at = (point.x, point.y)
    if at != _moves["at"]:
        _moves.update(at=at, dropped=0, told=False)
    elif _moves["room"]:
        _moves["dropped"] += 1
        if _moves["dropped"] >= DROPPED_MOVES and not _moves["told"]:
            _moves["told"] = True
            hwnd = user32.GetForegroundWindow()
            LOGGER.warning(
                "Windows is dropping the moves Beamer injects: the pointer stays at %s while %r (%s) has the "
                "foreground; a click on this PC frees it",
                at, _window_class(hwnd) if hwnd else "", _foreground_process_name(hwnd),
            )
            if not release_gameinput_foreground():
                # Moves vanish in silence: SendInput still counts them sent. Only a foreground whose
                # token outranks Beamer's is reported, since a game holding its own cursor (SDL_app,
                # javaw.exe) drops moves the same way and must keep the visit.
                blocker = foreground_blocker()
                if blocker.blocking(receiver_elevated=is_elevated()) is not None:
                    report_input_problem(blocker, operation="SendInput move")
    step = _POINT(at[0] + (dx > 0) - (dx < 0), at[1] + (dy > 0) - (dy < 0))
    _moves["room"] = (step.x, step.y) != at and bool(user32.MonitorFromPoint(step, MONITOR_DEFAULTTONULL))


def _foreground_process_name(hwnd) -> str:
    """The exe behind `hwnd`, or why it cannot be read: a process Beamer cannot open is itself the
    tell that it runs above Beamer's integrity level."""
    if not hwnd:
        return "no foreground window"
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return "pid %d, not readable by Beamer" % pid.value
    try:
        size = ctypes.c_ulong(1024)
        name = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return "pid %d" % pid.value
        return "pid %d, %s" % (pid.value, name.value.rsplit("\\", 1)[-1])
    finally:
        kernel32.CloseHandle(handle)


# GameInputSvc.exe runs as SYSTEM in the console session and keeps a hidden
# window of this class, and Windows can hand that window the foreground when
# the foreground app closes (closing a Hyper-V VM Connection window did it).
# While it is in front, UIPI refuses every SetCursorPos
# and silently drops every SendInput from Beamer, which is elevated but not
# SYSTEM, so the Mac's pointer goes dead on the PC. Nothing Beamer can call
# takes the foreground back -- SetForegroundWindow, SwitchToThisWindow and an
# injected Alt tap were all refused -- and moving the PC's own mouse does not
# either; a click on the PC does, and so does restarting the service, which
# takes the window with it and leaves Windows to activate an ordinary one.
GAMEINPUT_WINDOW_CLASS = "GameInputServiceWindow"
GAMEINPUT_RECOVERY_TASK = "Beamer-GameInputRecovery"
_seen_foreground = [None]
_gameinput_lock = threading.Lock()
_gameinput_restarted_at = float("-inf")
_gameinput_running = False
_gameinput_afters = []


def _window_class(hwnd) -> str:
    name = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, name, 128)
    return name.value


def foreground_class() -> str:
    hwnd = user32.GetForegroundWindow()
    return _window_class(hwnd) if hwnd else ""


def watch_foreground() -> None:
    """Called after every move the peer sends: one GetForegroundWindow, and a
    class lookup only when the foreground has changed since the last move or
    GameInput's window still holds it."""
    hwnd = user32.GetForegroundWindow()
    if hwnd == _seen_foreground[0]:
        return
    if hwnd and _window_class(hwnd) == GAMEINPUT_WINDOW_CLASS:
        release_gameinput_foreground()
        return
    _seen_foreground[0] = hwnd


def release_gameinput_foreground(after: Optional[Callable[[], None]] = None) -> bool:
    """Request the installer's fixed SYSTEM task without elevating the input process."""
    global _gameinput_restarted_at, _gameinput_running, _gameinput_afters
    if foreground_class() != GAMEINPUT_WINDOW_CLASS:
        return False
    report_input_problem()
    with _gameinput_lock:
        if _gameinput_running:
            if after is not None:
                _gameinput_afters.append(after)
            return True
        now = time.monotonic()
        if now - _gameinput_restarted_at < 60:
            return False
        _gameinput_restarted_at = now
        _gameinput_running = True
        _gameinput_afters = [after] if after is not None else []

    def recover():
        global _gameinput_running, _gameinput_afters
        finished = False
        try:
            # Never resolve a privileged helper through the current folder or PATH.
            system = ctypes.create_unicode_buffer(32768)
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            if not kernel.GetSystemDirectoryW(system, len(system)):
                raise ctypes.WinError(ctypes.get_last_error())
            completed = subprocess.run(
                [os.path.join(system.value, "schtasks.exe"), "/Run", "/TN", GAMEINPUT_RECOVERY_TASK],
                capture_output=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode:
                LOGGER.warning("GameInput recovery task could not start (exit %s); repair Beamer with its installer",
                               completed.returncode)
                return
            # /Run acknowledges dispatch, not completion. Only retry after the blocking window leaves.
            for _ in range(100):
                if foreground_class() != GAMEINPUT_WINDOW_CLASS:
                    with _gameinput_lock:
                        callbacks = _gameinput_afters
                        _gameinput_afters = []
                        _gameinput_running = False
                        finished = True
                    LOGGER.info("GameInput foreground released after recovery task")
                    # Different link threads can register out of visit order; each callback owns its guard.
                    for callback in callbacks:
                        try:
                            callback()
                        except Exception:
                            LOGGER.exception("Could not place the pointer after GameInput recovery")
                    return
                time.sleep(0.1)
            LOGGER.warning("GameInput still holds foreground after recovery task; a local click is needed")
        except Exception:
            LOGGER.exception("GameInput recovery failed; a local click is needed")
        finally:
            if not finished:
                with _gameinput_lock:
                    _gameinput_running = False
                    _gameinput_afters = []

    try:
        threading.Thread(target=recover, name="Beamer-gameinput", daemon=True).start()
    except Exception:
        with _gameinput_lock:
            _gameinput_running = False
            _gameinput_afters = []
        raise
    return True


BUTTON_DOWN_FLAGS = {
    "left": MOUSEEVENTF_LEFTDOWN,
    "right": MOUSEEVENTF_RIGHTDOWN,
    "middle": MOUSEEVENTF_MIDDLEDOWN,
    "back": MOUSEEVENTF_XDOWN,
    "forward": MOUSEEVENTF_XDOWN,
}

BUTTON_UP_FLAGS = {
    "left": MOUSEEVENTF_LEFTUP,
    "right": MOUSEEVENTF_RIGHTUP,
    "middle": MOUSEEVENTF_MIDDLEUP,
    "back": MOUSEEVENTF_XUP,
    "forward": MOUSEEVENTF_XUP,
}

# Which X button, carried in mouseData: the side buttons share one pair of flags.
BUTTON_DATA = {"back": XBUTTON1, "forward": XBUTTON2}


_buttons_down: Set[str] = set()


@_locked
def inject_mouse_button(button: str, down: bool) -> None:
    flags = (BUTTON_DOWN_FLAGS if down else BUTTON_UP_FLAGS).get(button)
    if flags is None:
        LOGGER.warning("Unknown mouse button ignored: %r", button)
        return
    if down:
        _buttons_down.add(button)
    else:
        _buttons_down.discard(button)
    _send_input(_mouse_input(0, 0, BUTTON_DATA.get(button, 0), flags))


@_locked
def release_all() -> None:
    """Let go of every key and button this module is holding, the twin of
    input_injector_mac.release_all: the receiver calls it when the peer's
    input goes home or its link dies, so a modifier held through a switch
    does not stay down on this PC."""
    global _release_generation
    _release_generation += 1
    for name in sorted(_named_down):
        try:
            inject_key(name, down=False)
        except Exception:
            LOGGER.exception("Could not release %r", name)
    for name in sorted(_mods_down):
        try:
            inject_key(name, down=False)
        except Exception:
            LOGGER.exception("Could not release %r", name)
    for ch in sorted(_char_vk_down):
        try:
            inject_key(ch, down=False)
        except Exception:
            LOGGER.exception("Could not release %r", ch)
    for button in sorted(_buttons_down):
        try:
            inject_mouse_button(button, down=False)
        except Exception:
            LOGGER.exception("Could not release the %s mouse button", button)
    _mods_down.clear()
    _named_down.clear()
    _buttons_down.clear()
    _scroll_accum[0] = 0.0
    _scroll_accum[1] = 0.0


# Continuous (trackpad) scroll deltas arrive in points, not wheel "clicks".
# This converts px -> the same 120-per-notch wheel-unit scale a discrete
# click uses, so pixel-mode motion feels proportionate to line-mode motion.
# Tunable: raise it to make trackpad scrolling slower, lower it for faster.
WHEEL_UNITS_PER_PIXEL = 120 / 40  # 3.0

# Fractional wheel units carried across calls, per axis, for pixel-mode
# scroll (see plan_scroll_units). Module state, like _mods_down/_char_vk_down
# above: there is one physical scroll wheel to drive, regardless of how many
# scroll messages arrive.
_scroll_accum = [0.0, 0.0]  # [y, x]


def plan_scroll_units(dy, dx, mode: str, accum: List[float]) -> Tuple[int, int]:
    """Pure planning logic: decide the whole wheel-unit deltas to send for one
    scroll event, given accumulator state `accum` (a mutable [y, x] pair,
    mutated in place so callers/tests can inspect the carried residue exactly
    like inject_scroll does). Returns (whole_y, whole_x); either may be 0,
    meaning nothing to send on that axis for this event.

    mode "line": dy/dx are whole wheel clicks (as sent by a discrete mouse
    wheel); each maps to +/-120 wheel units -- unchanged from before dx/mode
    existed.

    mode "pixel": dy/dx are continuous trackpad point deltas; converted to
    wheel units via WHEEL_UNITS_PER_PIXEL and accumulated across calls so
    slow, precise motion isn't lost to integer truncation.

    Sign convention: dy and dx are the wire's, Core Graphics' axes 1 and 2.
    Axis 1 positive moves the view up, as MOUSEEVENTF_WHEEL's positive does;
    axis 2 positive moves it left, where MOUSEEVENTF_HWHEEL's positive moves
    it right, so dx is turned round here (test_horizontal_scroll.py).
    """
    if mode == "pixel":
        accum[0] += dy * WHEEL_UNITS_PER_PIXEL
        accum[1] -= dx * WHEEL_UNITS_PER_PIXEL
    else:
        # float, not int: a receiver's scroll speed can make a click a fraction of one.
        accum[0] += float(dy) * 120
        accum[1] -= float(dx) * 120
    whole_y = int(accum[0])
    whole_x = int(accum[1])
    accum[0] -= whole_y
    accum[1] -= whole_x
    return whole_y, whole_x


def inject_scroll(dy, dx=0.0, mode: str = "line") -> None:
    whole_y, whole_x = plan_scroll_units(dy, dx, mode, _scroll_accum)
    if whole_y:
        _send_input(_mouse_input(0, 0, whole_y, MOUSEEVENTF_WHEEL))
    if whole_x:
        _send_input(_mouse_input(0, 0, whole_x, MOUSEEVENTF_HWHEEL))


# What each Mac gesture becomes here: first a real touchpad swipe, replayed
# through a synthetic Precision Touchpad so this PC's own Settings > Touchpad
# choices apply and Task View animates as it would under fingers; if that
# device cannot be made, the shortcut that means the same thing by default.
# Finger direction maps 1:1 because content follows the fingers on both
# systems: fingers moving left reveal the desktop on the right, which is
# Win+Ctrl+Right. Launchpad has no touchpad gesture on Windows, so it opens
# Start. "cmd" is the Windows key in VK_MAP.
GESTURE_PLAN: Dict[str, Tuple[Optional[Tuple[int, str]], Tuple[str, ...]]] = {
    "swipe_up": ((3, "up"), ("cmd", "tab")),
    "swipe_down": ((3, "down"), ("cmd", "d")),
    "spread": ((3, "down"), ("cmd", "d")),
    "swipe_left": ((4, "left"), ("cmd", "ctrl", "right")),
    "swipe_right": ((4, "right"), ("cmd", "ctrl", "left")),
    "pinch": (None, ("cmd",)),
}


def inject_gesture(name: str, swipe=None) -> None:
    """`swipe` is touchpad_injector.swipe unless a test passes its own; it
    returns False when Windows refuses, and the chord is pressed instead."""
    plan = GESTURE_PLAN.get(name)
    if plan is None:
        LOGGER.warning("Unknown gesture ignored: %r", name)
        return
    touchpad, chord = plan
    with _state_lock:
        generation = _release_generation

    def press_chord() -> None:
        with _state_lock:
            if _release_generation != generation:
                return
            held = frozenset(_mods_down)
            pressed = [key for key in chord if key not in held]
            for key in pressed:
                inject_key(key, down=True)
            for key in reversed(pressed):
                inject_key(key, down=False)

    if touchpad is not None:
        if swipe is None:
            import touchpad_injector

            if touchpad_injector.swipe_async(*touchpad, on_failure=press_chord):
                return
        elif swipe(*touchpad):
            return
    press_chord()
