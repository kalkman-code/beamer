"""Low-level keyboard and mouse capture on Windows: the mirror of the Mac's
Quartz event tap.

Two WH_*_LL hooks on a thread of their own, which is the only place a
low-level hook can live -- it needs a message loop, and the Qt main thread's
belongs to the UI. While input is redirected to the Mac the hook callbacks
swallow every event (return 1) and hand it to the sender instead; while it is
not, they pass everything through untouched except a pointer being pushed
against the edge that leads to the Mac, which the same return-edge model the
Mac's own crossing uses holds and finally lets through.

Three things here are safety, not features, and none of them may move off the
callback thread:

- A hook that returns 1 while whatever consumes its events is wedged takes
  the user's keyboard and mouse away with no way back. So the callback itself
  checks whether redirecting is still live, and the moment the sender says it
  is not -- a dropped link, a missed acknowledgement -- it passes the event
  through. Nothing it does can block.
- Injected mouse moves are ignored (LLMHF_INJECTED), and injected mouse
  buttons and wheel only when they carry INJECTED_MARK. Injected keys follow
  the same mark rule: keys another program types (Logi Options+, a remapper)
  are the user's and cross. Without that, every SendInput this PC makes for
  the Mac's own input would come straight back round as a captured event. Raw
  Input has no such flag, so the injector
  stamps INJECTED_MARK into every SendInput's dwExtraInfo and the WM_INPUT
  reader drops a move carrying it. Without that, the Mac's last deltas after
  a return crossing -- injected here, then reported by Raw Input as the mouse
  moving -- read as this PC's own push against the same edge and sent this
  PC's input straight out to the Mac, which left the Mac's own notch and
  shortcut dead until someone pressed Send input to Windows.
- Shortcuts use the plain key with Shift and Caps Lock applied. When right Alt
  changes that translation into printable text, AltGr's character travels as
  text with the peer's modifiers bracketed around it.

Pointer movement comes from Raw Input, not from the mouse hook, and that is
not a preference. A low-level hook reports the cursor's position, which
Windows has already clamped to the desktop, so at the very edge -- the one
place a crossing has to measure a push -- every further move reports the same
point and the pressure never builds. WM_INPUT carries the mouse's own
relative counts, which the edge does not touch. The hook still owns buttons,
the wheel and swallowing; Raw Input owns how far the hand moved.
"""

import ctypes
from core import keytable
import logging
import sys
import threading
from typing import Callable, Dict, List, Optional, Set, Tuple, Union

from core import receiver
from core.capture_types import DeadKey, TextInput, compose_dead_key as _compose_dead_key
from input_injector import INJECTED_MARK, SCAN_TO_US

LOGGER = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
user32 = ctypes.WinDLL("user32", use_last_error=True) if _IS_WINDOWS else None
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if _IS_WINDOWS else None

WM_INPUT = 0x00FF
WM_MODIFIER_RESYNC = 0x8001
WM_REARM_HOOKS = 0x8002
REARM_KEYBOARD = 1 << 0
REARM_MOUSE = 1 << 1
REARM_ALL = REARM_KEYBOARD | REARM_MOUSE
EVENT_SYSTEM_DESKTOPSWITCH = 0x0020
WINEVENT_OUTOFCONTEXT = 0
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEMOUSE = 0
MOUSE_MOVE_ABSOLUTE = 0x01
HWND_MESSAGE = -3

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_QUIT = 0x0012
THREAD_PRIORITY_HIGHEST = 2

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_MOUSEHWHEEL = 0x020E

LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01

WHEEL_DELTA = 120

KEY_DOWN_MESSAGES = {WM_KEYDOWN, WM_SYSKEYDOWN}
KEY_UP_MESSAGES = {WM_KEYUP, WM_SYSKEYUP}

BUTTON_MESSAGES = {
    WM_LBUTTONDOWN: ("left", True),
    WM_LBUTTONUP: ("left", False),
    WM_RBUTTONDOWN: ("right", True),
    WM_RBUTTONUP: ("right", False),
    WM_MBUTTONDOWN: ("middle", True),
    WM_MBUTTONUP: ("middle", False),
}

# The side buttons share one pair of messages; the high word of mouseData says which.
X_BUTTONS = {1: "back", 2: "forward"}


def button_of(message: int, mouse_data: int) -> Optional[Tuple[str, bool]]:
    """(name, down) for a button message, or None for a move or the wheel."""
    fixed = BUTTON_MESSAGES.get(message)
    if fixed is not None:
        return fixed
    if message in (WM_XBUTTONDOWN, WM_XBUTTONUP):
        name = X_BUTTONS.get((mouse_data >> 16) & 0xFFFF)
        if name is not None:
            return name, message == WM_XBUTTONDOWN
    return None


def mouse_event(message: int, mouse_data: int):
    """What a low-level mouse message says, in the sender's neutral terms: ("button", name, down),
    ("wheel", dy, dx) in notches, ("move",), or None for a message the Mac has no name for."""
    button = button_of(message, mouse_data)
    if button is not None:
        return ("button",) + button
    if message == WM_MOUSEWHEEL:
        return ("wheel", wheel_notches(mouse_data), 0.0)
    if message == WM_MOUSEHWHEEL:
        return ("wheel", 0.0, wheel_notches(mouse_data))
    if message == WM_MOUSEMOVE:
        return ("move",)
    return None


def reserved_seam_position(before, point, display_map, models):
    """Intersect the entire physical movement, even when it skips the viewer display."""
    x, y = before
    dx, dy = point[0] - x, point[1] - y
    hits = []
    for model in models:
        rect = display_map.get(getattr(model, "display", None))
        if rect is None or not (rect.x <= x <= rect.right and rect.y <= y <= rect.bottom):
            continue
        corner = getattr(model, "corner", None)
        edges = corner.split("_") if corner else (getattr(model, "edge", None),)
        for edge in edges:
            if edge in ("left", "right") and dx * (-1 if edge == "left" else 1) > 0:
                boundary = rect.x if edge == "left" else rect.right
                fraction = (boundary - x) / dx
                held = (boundary, round(y + fraction * dy))
            elif edge in ("top", "bottom") and dy * (-1 if edge == "top" else 1) > 0:
                boundary = rect.y if edge == "top" else rect.bottom
                fraction = (boundary - y) / dy
                held = (round(x + fraction * dx), boundary)
            else:
                continue
            if 0 <= fraction <= 1 and model._at_edge([], held, display_map):
                hits.append((fraction, held))
    return min(hits, key=lambda hit: hit[0])[1] if hits else None


def internal_seam_position(point, monitors, display_map, models, before=None):
    """Return the owning display edge when `point` has crossed an armed internal seam."""
    x, y = point
    for model in models:
        display = getattr(model, "display", None)
        edge = getattr(model, "edge", None)
        rect = display_map.get(display) if isinstance(display, str) else None
        if rect is None or edge not in ("left", "right", "top", "bottom"):
            continue
        if before is not None and not (
            rect.x <= before[0] <= rect.right and rect.y <= before[1] <= rect.bottom
        ):
            continue
        if edge in ("left", "right"):
            if not rect.y <= y <= rect.bottom:
                continue
            if edge == "left":
                crossed = x < rect.x and any(
                    monitor.x + monitor.width == rect.x and monitor.y <= y <= monitor.bottom
                    and monitor.x <= x <= monitor.right for monitor in monitors
                )
                held = (rect.x, y)
            else:
                crossed = x > rect.right and any(
                    monitor.x == rect.x + rect.width and monitor.y <= y <= monitor.bottom
                    and monitor.x <= x <= monitor.right for monitor in monitors
                )
                held = (rect.right, y)
        else:
            if not rect.x <= x <= rect.right:
                continue
            if edge == "top":
                crossed = y < rect.y and any(
                    monitor.y + monitor.height == rect.y and monitor.x <= x <= monitor.right
                    and monitor.y <= y <= monitor.bottom for monitor in monitors
                )
                held = (x, rect.y)
            else:
                crossed = y > rect.bottom and any(
                    monitor.y == rect.y + rect.height and monitor.x <= x <= monitor.right
                    and monitor.y <= y <= monitor.bottom for monitor in monitors
                )
                held = (x, rect.bottom)
        if crossed and model._at_edge(monitors, held, display_map):
            return held
    return None


# What the Keyboard page calls a recorded key, in Windows' own words.
VK_TITLES: Dict[int, str] = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause", 0x14: "Caps Lock", 0x15: "Han/Yeong",
    0x19: "Hanja", 0x1B: "Esc",
    0x20: "Space", 0x21: "Page Up", 0x22: "Page Down", 0x23: "End", 0x24: "Home", 0x25: "Left",
    0x26: "Up", 0x27: "Right", 0x28: "Down", 0x2C: "Print Screen", 0x2D: "Insert", 0x2E: "Delete",
    0x5B: "Left Windows", 0x5C: "Right Windows", 0x5D: "Menu", 0x6A: "Num *", 0x6B: "Num +",
    0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /", 0x90: "Num Lock", 0x91: "Scroll Lock",
    0xA0: "Left Shift", 0xA1: "Right Shift", 0xA2: "Left Ctrl", 0xA3: "Right Ctrl",
    0xA4: "Left Alt", 0xA5: "Right Alt", 0xA6: "Browser Back", 0xA7: "Browser Forward",
    0xA8: "Browser Refresh", 0xA9: "Browser Stop", 0xAA: "Browser Search", 0xAB: "Browser Favourites",
    0xAC: "Browser Home",
    0xAD: "Mute", 0xAE: "Volume Down", 0xAF: "Volume Up", 0xB0: "Next Track",
    0xB1: "Previous Track", 0xB2: "Stop", 0xB3: "Play/Pause", 0xB4: "Mail", 0xB5: "Media Select",
    0xB6: "Launch App 1", 0xB7: "Launch App 2", 0xBA: ";", 0xBB: "=", 0xBC: ",",
    0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}
for _index in range(24):
    VK_TITLES[0x70 + _index] = f"F{_index + 1}"
for _index in range(10):
    VK_TITLES[0x60 + _index] = f"Num {_index}"
BUTTON_TITLES = {"right": "Right button", "middle": "Middle button", "back": "Back button", "forward": "Forward button"}


def input_title(entry: str) -> str:
    """The name an ignored-inputs entry is shown under."""
    kind, _, value = entry.partition(":")
    if kind == "button":
        return BUTTON_TITLES.get(value, f"Button {value}")
    if kind == "key" and value.isdigit():
        vk = int(value)
        if vk in VK_TITLES:
            return VK_TITLES[vk]
        if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
            return chr(vk)
        return f"Key {vk}"
    return entry


VK_SHIFT_LEFT, VK_SHIFT_RIGHT = 0xA0, 0xA1
VK_CONTROL_LEFT, VK_CONTROL_RIGHT = 0xA2, 0xA3
VK_MENU_LEFT, VK_MENU_RIGHT = 0xA4, 0xA5
_RIGHT_SHIFT_SCAN = 0x36
_EXTENDED_SCAN = 0x100
_EXTENDED_PREFIX = 0xE000


def hook_vk(vk: int, scan: int) -> int:
    """The virtual key the low-level hook reports for a key a window saw as `vk` and `scan`. A
    window is told only Shift, Ctrl or Alt; the hook always knows which side. An extended key is
    what marks the right Ctrl and the right Alt: Qt 6 reports one with an 0xE0 prefix (0xE01D is
    the right Ctrl), and the extended bit at 0x100 is read too."""
    extended = bool(scan & _EXTENDED_SCAN) or scan & 0xFF00 == _EXTENDED_PREFIX
    if vk == 0x10:
        return VK_SHIFT_RIGHT if scan & 0xFF == _RIGHT_SHIFT_SCAN else VK_SHIFT_LEFT
    if vk == 0x11:
        return VK_CONTROL_RIGHT if extended else VK_CONTROL_LEFT
    if vk == 0x12:
        return VK_MENU_RIGHT if extended else VK_MENU_LEFT
    return vk

# Windows virtual keys to the wire's key names, which are Mac-shaped: the
# semantic mapping happens here, once, so the Mac injects what it is given
# and nothing translates on arrival. Ctrl becomes Command and the Windows key
# becomes Control, the exact inverse of the Mac's own key_map, so familiar
# shortcuts keep working in both directions -- Ctrl+C on this keyboard is
# Cmd+C on the Mac.
VK_TO_NAME: Dict[int, str] = {
    0x08: "backspace",
    0x09: "tab",
    0x0D: "enter",
    0x13: "pause",
    0x14: "caps_lock",
    0x15: "hangul",
    0x19: "hanja",
    0x1B: "esc",
    0x20: "space",
    0x21: "page_up",
    0x22: "page_down",
    0x23: "end",
    0x24: "home",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x2C: "print_screen",
    0x2D: "insert",
    0x2E: "delete",
    0x5B: "ctrl",
    0x5C: "ctrl_r",
    0x5D: "menu",
    0x90: "num_lock",
    0x91: "scroll_lock",
    0xA0: "shift",
    0xA1: "shift_r",
    0xA2: "cmd",
    0xA3: "cmd_r",
    0xA4: "alt",
    0xA5: "alt_r",
    0xA6: "browser_back",
    0xA7: "browser_forward",
    0xA8: "browser_refresh",
    0xA9: "browser_stop",
    0xAA: "browser_search",
    0xAB: "browser_favourites",
    0xAC: "browser_home",
    0xAD: "volume_mute",
    0xAE: "volume_down",
    0xAF: "volume_up",
    0xB0: "media_next",
    0xB1: "media_prev",
    0xB2: "media_stop",
    0xB3: "media_play_pause",
    0xB4: "mail",
    0xB5: "media_select",
    0xB6: "launch_app1",
    0xB7: "launch_app2",
    # The undifferentiated modifiers, which a low-level hook does not normally
    # report but a synthetic event can.
    0x10: "shift",
    0x11: "cmd",
    0x12: "alt",
}

for _index in range(1, 13):
    VK_TO_NAME[0x70 + (_index - 1)] = f"f{_index}"
for _index in range(13, 21):
    VK_TO_NAME[0x7C + (_index - 13)] = f"f{_index}"

# System and browser keys are never the trigger: they are what the stays-on-this-PC list is for.
# The undifferentiated 0x10-0x12 never reach the hook.
NOT_TRIGGER_VKS = {0x10, 0x11, 0x12, 0x15, 0x19} | set(range(0xA6, 0xB8))
# Loaded if a config names them, never offered by the recorder, as on the Mac: Backspace, Tab,
# Enter, Esc and Space are typing keys a double-tap or a hold would take from every app, and
# Windows gives a window no key-down for Print Screen, so it cannot be recorded at all.
UNRECORDABLE_TRIGGER_VKS = {0x08, 0x09, 0x0D, 0x1B, 0x20, 0x2C}

MODIFIER_NAMES = {
    "shift",
    "shift_r",
    "cmd",
    "cmd_r",
    "alt",
    "alt_r",
    "ctrl",
    "ctrl_r",
    "caps_lock",
}

_MODIFIER_VKS = frozenset({
    0x10, 0x11, 0x12,
    0x5B, 0x5C,
    0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
})

VK_SHIFT = 0x10
VK_CAPITAL = 0x14


def _kernel_key_down(vk: int) -> bool:
    if user32 is None:
        return False
    get_async = getattr(user32, "GetAsyncKeyState", None)
    if get_async is None:
        return False
    state = get_async(vk)
    return isinstance(state, int) and bool(state & 0x8000)


class KeyboardState:
    """The keyboard bytes ToUnicodeEx is asked to translate against: shift and
    caps lock as they really are, plus AltGr for text; other modifiers cleared. Held as a
    plain dict of virtual key to byte so the translation is testable without
    Windows. Dead accents stay here in software, never in Windows' keyboard state."""

    def __init__(self) -> None:
        self.shift_down = False
        self.shift_keys_down: Set[int] = set()
        self.caps_lock = False
        # The lock this PC's letters are typed with while its keyboard is on a peer with `caps_case`
        # (WIRE.md section 7): its own as the input left, turned over by each Caps Lock press sent
        # on. None at home and towards any other peer, where this PC's own lock decides.
        self.sent_caps_lock: Optional[bool] = None
        self.altgr_down = False
        self.ctrl_down: Set[int] = set()
        self.pending_dead_key: Optional[str] = None

    def bytes_for(self, altgr: bool = True) -> Dict[int, int]:
        caps_lock = self.caps_lock if self.sent_caps_lock is None else self.sent_caps_lock
        state = {VK_SHIFT: 0x80 if self.shift_down else 0x00, VK_CAPITAL: 0x01 if caps_lock else 0x00}
        if altgr and self.altgr_down and not self.ctrl_down:
            state.update({0x11: 0x80, 0x12: 0x80, 0xA5: 0x80})
        return state


NUMPAD_SCAN_NAMES = {code: name for code, name in keytable.EVDEV_NAMES.items()
                     if name.startswith("numpad_") and code < 96}
NUMPAD_VK_NAMES = {0x60 + digit: f"numpad_{digit}" for digit in range(10)}
NUMPAD_VK_NAMES.update({0x6a: "numpad_multiply", 0x6b: "numpad_add", 0x6c: "numpad_separator",
                        0x6d: "numpad_subtract", 0x6e: "numpad_decimal", 0x6f: "numpad_divide",
                        0x92: "numpad_equal"})


def key_name(
    vk: int,
    scan: int,
    state: KeyboardState,
    translate: Callable[[int, int, Dict[int, int]], Optional[Union[str, DeadKey]]],
    down: bool = True,
    extended: bool = False,
) -> Optional[Union[str, DeadKey, TextInput]]:
    """The wire name for one key press: a named key where there is one, else
    the character it types with Shift and Caps Lock applied (AltGr text is separate). A dead key
    waits for the next printable character; a key with no usable character is
    ignored."""
    if state.ctrl_down:
        state.pending_dead_key = None
    # With Num Lock off Windows reports VK_HOME etc. The scan and E0 bit still identify the pad.
    named = ("numpad_enter" if vk == 0x0d and extended else
             NUMPAD_VK_NAMES.get(vk) or (NUMPAD_SCAN_NAMES.get(scan) if not extended else None)
             or VK_TO_NAME.get(vk))
    if named is not None:
        if state.pending_dead_key and named == "space":
            character, state.pending_dead_key = state.pending_dead_key, None
            return TextInput(character) if state.altgr_down and not state.ctrl_down else character
        if state.pending_dead_key and named not in MODIFIER_NAMES:
            state.pending_dead_key = None
        return named
    character = translate(vk, scan, state.bytes_for())
    altgr_text = state.altgr_down and not state.ctrl_down and character != translate(vk, scan, state.bytes_for(False))
    if isinstance(character, DeadKey):
        if state.ctrl_down:
            return character.character
        if down:
            if state.pending_dead_key == character.character:
                state.pending_dead_key = None
                return TextInput(character.character)
            state.pending_dead_key = character.character
        return DeadKey(character.character)
    if not character or not character.isprintable():
        state.pending_dead_key = None
        return None
    if down and state.pending_dead_key:
        character = _compose_dead_key(state.pending_dead_key, character)
        state.pending_dead_key = None
        altgr_text = state.altgr_down and not state.ctrl_down
    if down and altgr_text and isinstance(character, str):
        return TextInput(character)
    return character


def wheel_notches(mouse_data: int) -> float:
    """The signed wheel delta a low-level mouse hook packs into the high word
    of mouseData, in notches. Positive is away from the hand on both
    platforms, so the sign travels unchanged."""
    delta = (mouse_data >> 16) & 0xFFFF
    if delta >= 0x8000:
        delta -= 0x10000
    return delta / WHEEL_DELTA


TOGGLE = "toggle"
REDIRECT = "redirect"
RETURN = "return"


class Trigger:
    """The shortcut that moves input by hand rather than by pushing the
    pointer, in either of the two styles the Mac offers. `feed` answers with
    TOGGLE, REDIRECT, RETURN or None; the caller decides what to do, and
    swallows the key whenever the answer is not None.

    Double-tap: two presses of `key` inside `window_ms` flip which machine has
    input. Hold: input is on the other machine for exactly as long as the key
    is held, which is the style for reaching across for one keystroke.

    The key is a wire name, so "cmd_r" is the right Ctrl key on this keyboard
    -- the same name the Mac would inject it under. That is deliberate: the
    name the capture produces and the name the setting holds are one thing,
    and cannot drift apart."""

    def __init__(self, key: str = "cmd_r", style: str = "double_tap", window_ms: int = 300) -> None:
        self.key = key
        self.style = style
        self.window_ms = window_ms
        self._last_at: Optional[float] = None
        self._held = False
        self._down = False
        self._release_owed = False

    def disarmed(self, name: str, down: bool) -> None:
        """A key while the shortcut is off: no tap may be half-made across it, but the key is
        still followed, so one held while the shortcut is armed again does not read its next
        autorepeat as a fresh tap."""
        self.configure(self.key, self.style, self.window_ms)
        if name == self.key:
            self._down = down

    def configure(self, key: str, style: str, window_ms: int) -> None:
        # `_down` is the physical key, so it survives a reconfigure of the same key.
        if key != self.key:
            self._down = False
        self.key, self.style, self.window_ms = key, style, int(window_ms)
        self._last_at = None
        self._held = False
        self._release_owed = False

    def claims(self, name: str, down: bool, redirecting: bool) -> bool:
        """Whether an event of `name` that `feed` did not act on is still the
        trigger's to swallow. Under hold, every event of the key is: its
        autorepeats and a stray release would otherwise fall through to the
        sender as ordinary keystrokes and reach the Mac as a held modifier
        with no release. Under double-tap the key is the trigger's while
        input is away, the same rule the Mac applies, and for the release of
        the tap that just moved input, whichever way it went; at home a lone
        tap is an ordinary key and passes."""
        if name != self.key:
            return False
        if self.style == "hold":
            # Except a release at home that the trigger never pressed: the key went down before
            # it became the trigger -- recorded in Hold, it is still held as it is recorded -- so
            # Windows has its key-down and must see it let go.
            return down or self._held or redirecting
        if not down and self._release_owed:
            self._release_owed = False
            return True
        return redirecting

    def feed(self, name: str, down: bool, now: float) -> Optional[str]:
        if name != self.key:
            return None
        if self.style == "hold":
            if down == self._held:
                # Key repeat while held, or a stray release: nothing changes,
                # but the key is still the trigger's and never reaches an app.
                return None
            self._held = down
            return REDIRECT if down else RETURN
        was_down, self._down = self._down, down
        if not down or was_down:
            # A down while the key is already down is autorepeat, which every capture (the
            # Windows hook, X11 and the portal) delivers as another down: counting it as a tap
            # toggled input every 66 ms while the key was held. A lost release (the secure
            # desktop takes the key-up) costs one tap, since the next release clears it.
            return None
        last = self._last_at
        self._last_at = now
        if last is not None and (now - last) * 1000.0 <= self.window_ms:
            self._last_at = None
            # The second tap's release is the trigger's too, whichever way
            # input just went: at home it would reach Windows as a key-up
            # with no key-down.
            self._release_owed = True
            return TOGGLE
        return None


class Hooks:
    """The two low-level hooks, the raw-input sink, and the thread that owns
    all three.

    `on_key(name, down, vk, us)` and `on_mouse(message, x, y, mouse_data)` are called
    on the hook thread and return True when the event has been consumed and
    must not reach the rest of Windows. `on_motion(dx, dy)` is called with
    the mouse's own relative counts and consumes nothing -- raw input is a
    listener, never a filter, which is why the hook is still what swallows a
    move. `on_seam(x, y)` may return a cursor position to hold at an internal display seam; it only
    reads cached geometry and must stay bounded like the other hook callbacks.
    """

    def __init__(self, on_key, on_mouse, on_motion, on_seam=None, on_own_motion=None, *, touchpad=None) -> None:
        self._on_key = on_key
        self._on_mouse = on_mouse
        self._on_motion = on_motion
        self._on_seam = on_seam
        self._seam_accepts_before = self._callback_accepts_before(on_seam)
        self._on_own_motion = on_own_motion
        self._touchpad = touchpad
        self._last_mouse_point = None
        self._pointer_sync_generation = 0
        self._window = None
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._state = KeyboardState()
        self._injected_caps_down = False
        self._dead_keys_swallowed: Set[int] = set()
        self._text_keyups_swallowed: Set[int] = set()
        self._key_names: Dict[Tuple[int, bool, Optional[int]], Tuple[str, Optional[str], int]] = {}
        self._physical_vks: Dict[Tuple[int, bool, Optional[int]], int] = {}
        self._seen_down_vks: Set[int] = set()
        self._composed_local: Dict[int, Union[DeadKey, TextInput]] = {}
        self._failure: Optional[BaseException] = None
        self.on_failure: Optional[Callable[[BaseException], None]] = None
        self._handles: List[int] = []
        self._hook_procs: List[Tuple[int, object]] = []
        self._rearm_lock = threading.Lock()
        self._pending_rearm_mask = 0
        self._rearm_posted = False
        self._rearmed_mask = 0
        self._desktop_hook = None
        # Kept alive for as long as the hooks are installed: a callback that
        # is garbage collected while Windows still holds its address crashes
        # the process the next time a key is pressed.
        self._callbacks: List = []

    def follow_caps_lock(self, following: bool) -> None:
        """The sender's word that this PC's keyboard is on a peer with `caps_case`, or no longer is.
        While it is there the letters are typed with the lock the presses sent on ask for, which
        starts as this PC's own: the hook swallows those presses, so its own lock never moves."""
        state = self._state
        if not following:
            state.sent_caps_lock = None
        elif state.sent_caps_lock is None:
            state.sent_caps_lock = state.caps_lock

    def caps_lock_sent(self) -> None:
        """The sender's word that one Caps Lock press went to that peer. A press kept on this PC
        is seen by the hook itself."""
        state = self._state
        if state.sent_caps_lock is not None:
            state.sent_caps_lock = not state.sent_caps_lock

    def start(self) -> None:
        if user32 is None:
            raise RuntimeError("Low-level hooks are only available on Windows")
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._failure = None
        self._thread = threading.Thread(target=self._run, name="Beamer-hooks", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("The input hooks did not start within five seconds")
        # The hook thread signals ready whether it succeeded or failed, so
        # that an installation that cannot work does not hang the caller for
        # five seconds. It must still be the caller that hears about it:
        # silently returning here is a Beamer that says it is connected, takes
        # the shortcut, and does nothing at all.
        if self._failure is not None:
            raise self._failure

    def _clear_key_state(self) -> None:
        self._text_keyups_swallowed.clear()
        self._key_names.clear()
        self._physical_vks.clear()
        self._seen_down_vks.clear()
        self._dead_keys_swallowed.clear()
        self._composed_local.clear()
        self._state.sent_caps_lock = None

    def stop(self) -> None:
        thread_id = self._thread_id
        if thread_id is not None:
            user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():
                LOGGER.error("The hook thread did not stop within two seconds")
            else:
                self._clear_key_state()
        else:
            self._clear_key_state()
        with self._rearm_lock:
            self._pending_rearm_mask = 0
            self._rearm_posted = False
            self._rearmed_mask = 0
        self._thread = None
        self._thread_id = None

    @staticmethod
    def _rearm_mask(keyboard: bool, mouse: bool, input_mode: Optional[str] = None) -> int:
        if input_mode is not None:
            mode = str(input_mode).lower()
            if mode == "keyboard":
                return REARM_KEYBOARD
            if mode == "mouse":
                return REARM_MOUSE
            return REARM_ALL
        return (REARM_KEYBOARD if keyboard else 0) | (REARM_MOUSE if mouse else 0)

    def rearm(self, *, keyboard: bool = True, mouse: bool = True, input_mode: Optional[str] = None) -> bool:
        """Move selected low-level input hooks back to the top of the Windows hook chain.

        Windows dispatches WH_KEYBOARD_LL and WH_MOUSE_LL in LIFO order, so any hook tool
        started after Beamer intercepts input before Beamer can swallow it. Coalescing into a
        bitmask avoids redundant reinstalls while reinstalling on the hook thread puts Beamer
        back first.
        """
        mask = self._rearm_mask(keyboard, mouse, input_mode)
        if not mask or user32 is None:
            return False
        window = self._window
        if not window:
            return False
        with self._rearm_lock:
            self._pending_rearm_mask |= mask
            if self._rearm_posted:
                return True
            self._rearm_posted = True
        if not user32.PostMessageW(window, WM_REARM_HOOKS, 0, 0):
            with self._rearm_lock:
                self._rearm_posted = False
                self._pending_rearm_mask = 0
                self._rearmed_mask &= ~mask
            LOGGER.warning("Could not queue input hook rearm")
            return False
        return True

    def rearm_for_mode(self, redirecting: bool, input_mode: str = "both") -> bool:
        """Rearm only hooks newly required on redirection entry or live split-mode upgrade."""
        if not redirecting:
            with self._rearm_lock:
                self._rearmed_mask = 0
            return False
        if user32 is None or not self._window:
            return False
        wanted = self._rearm_mask(True, True, input_mode)
        with self._rearm_lock:
            missing = wanted & ~self._rearmed_mask
            if not missing:
                return False
            self._rearmed_mask |= missing
        if not self.rearm(keyboard=bool(missing & REARM_KEYBOARD), mouse=bool(missing & REARM_MOUSE)):
            with self._rearm_lock:
                self._rearmed_mask &= ~missing
            return False
        return True

    def _rearm_hooks(self, mask: int = REARM_ALL) -> None:
        if not self._hook_procs or not self._handles or not mask:
            return
        updated: List[int] = []
        for (hook_id, proc), old_handle in zip(self._hook_procs, self._handles):
            bit = REARM_KEYBOARD if hook_id == WH_KEYBOARD_LL else REARM_MOUSE if hook_id == WH_MOUSE_LL else 0
            if bit and not (mask & bit):
                updated.append(old_handle)
                continue
            new_handle = user32.SetWindowsHookExW(hook_id, proc, None, 0)
            if new_handle:
                user32.UnhookWindowsHookEx(old_handle)
                updated.append(new_handle)
            else:
                last_error = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
                error = ctypes.WinError(last_error) if hasattr(ctypes, "WinError") else last_error
                LOGGER.warning("Could not rearm input hook %s: %s", hook_id, error)
                updated.append(old_handle)
        self._handles = updated

    @staticmethod
    def _callback_accepts_before(callback) -> bool:
        if callback is None:
            return False
        import inspect
        try:
            params = list(inspect.signature(callback).parameters.values())
        except (TypeError, ValueError):
            return False
        if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params):
            return True
        positional = [p for p in params if p.kind in (
            inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
        return len(positional) >= 3

    def pointer_position(self):
        """The last native pointer point observed by this hook thread."""
        return self._last_mouse_point

    def sync_pointer_position(self, point) -> None:
        """Record a programmatic cursor placement (e.g. return landing) that bypasses WH_MOUSE_LL."""
        self._last_mouse_point = None if point is None else (int(point[0]), int(point[1]))
        self._pointer_sync_generation = getattr(self, "_pointer_sync_generation", 0) + 1

    def _run(self) -> None:
        # Windows removes a hook that stalls: a peer book read here never waits (the settings lock, the disk).
        receiver.snapshot_only_thread()
        keyboard = _LL_HOOK_PROC(self._keyboard_proc)
        mouse = _LL_HOOK_PROC(self._mouse_proc)
        window_proc = _WNDPROC(self._window_proc)
        desktop_proc = _WINEVENTPROC(self._desktop_proc)
        self._callbacks = [keyboard, mouse, window_proc, desktop_proc]
        module = kernel32.GetModuleHandleW(None)
        self._thread_id = kernel32.GetCurrentThreadId()
        # Highest within Beamer's above-normal class: this thread answers the
        # hooks, and a callback that misses LowLevelHooksTimeout is removed by
        # Windows without a word, taking the shortcut and the swallow with it.
        if not kernel32.SetThreadPriority(kernel32.GetCurrentThread(), THREAD_PRIORITY_HIGHEST):
            LOGGER.warning("Could not raise the hook thread's priority: %s", ctypes.WinError(ctypes.get_last_error()))
        try:
            point = POINT()
            if user32.GetCursorPos(ctypes.byref(point)):
                self._last_mouse_point = (point.x, point.y)
            self._window = _create_message_window(window_proc, module)
            _register_raw_mouse(self._window)
            if self._touchpad is not None:
                try:
                    self._touchpad.start(self._window)
                except Exception:
                    LOGGER.exception("Precision touchpad capture unavailable; keeping wheel fallback")
                    self._touchpad = None
            self._hook_procs = [(WH_KEYBOARD_LL, keyboard), (WH_MOUSE_LL, mouse)]
            for hook_id, proc in self._hook_procs:
                # NULL, not this process's module handle: a low-level hook
                # whose procedure lives in the calling process takes no
                # module, and naming one that does not contain the procedure
                # -- which a ctypes callback never does -- fails with
                # "The specified module could not be found".
                handle = user32.SetWindowsHookExW(hook_id, proc, None, 0)
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                self._handles.append(handle)
            self._desktop_hook = user32.SetWinEventHook(
                EVENT_SYSTEM_DESKTOPSWITCH, EVENT_SYSTEM_DESKTOPSWITCH, None, desktop_proc, 0, 0,
                WINEVENT_OUTOFCONTEXT,
            )
            if not self._desktop_hook:
                raise RuntimeError("Could not monitor Windows input desktop changes")
            self._state.caps_lock = read_caps_lock()
            self._injected_caps_down = False
            self._ready.set()
            message = MSG()
            while True:
                status = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if status == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if status == 0:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception as exc:
            LOGGER.exception("The input hooks stopped")
            self._failure = exc
            self._ready.set()
        finally:
            if self._desktop_hook:
                user32.UnhookWinEvent(self._desktop_hook)
                self._desktop_hook = None
            for handle in self._handles:
                user32.UnhookWindowsHookEx(handle)
            self._handles = []
            self._hook_procs = []
            rearm_lock = getattr(self, "_rearm_lock", None)
            if rearm_lock is not None:
                with rearm_lock:
                    self._pending_rearm_mask = 0
                    self._rearm_posted = False
                    self._rearmed_mask = 0
            if self._touchpad is not None and self._window:
                try:
                    self._touchpad.stop(self._window)
                except Exception:
                    LOGGER.exception("Could not stop precision touchpad capture")
            if self._window:
                user32.DestroyWindow(self._window)
                self._window = None
            # The class goes with it. A window class holds the address of the
            # procedure it was registered with, and these callbacks are
            # released on the next line: a second start would skip
            # registration, build a window on the old class, and crash inside
            # a freed callback on its first WM_INPUT.
            _unregister_window_class(module)
            self._callbacks = []
            clear_key_state = getattr(self, "_clear_key_state", None)
            if callable(clear_key_state):
                clear_key_state()
            else:
                for attr in ("_text_keyups_swallowed", "_key_names", "_physical_vks", "_seen_down_vks",
                             "_dead_keys_swallowed", "_composed_local"):
                    collection = getattr(self, attr, None)
                    if collection is not None:
                        collection.clear()
                state = getattr(self, "_state", None)
                if state is not None:
                    state.sent_caps_lock = None
            if self._failure is not None and self.on_failure is not None:
                try:
                    self.on_failure(self._failure)
                except Exception:
                    LOGGER.exception("The input capture failure could not be reported")

    def _desktop_proc(self, _hook, _event, _hwnd, _object, _child, _thread, _time):
        # OUTOFCONTEXT delivers on this hook thread; defer the snapshot to its window queue.
        if self._window and not user32.PostMessageW(self._window, WM_MODIFIER_RESYNC, 0, 0):
            LOGGER.warning("Could not queue the keyboard state after an input desktop switch")

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == WM_REARM_HOOKS:
            try:
                with self._rearm_lock:
                    mask = self._pending_rearm_mask
                    self._pending_rearm_mask = 0
                    self._rearm_posted = False
                self._rearm_hooks(mask or REARM_ALL)
            except Exception:
                LOGGER.exception("Could not rearm the input hooks")
            return 0
        if message == 0x0113 and wparam == 0xBEA4 and self._touchpad is not None:
            try:
                self._touchpad.tick()
            except Exception:
                LOGGER.exception("Precision touchpad inertia failed")
            return 0
        if message == WM_MODIFIER_RESYNC:
            try:
                from desktop_win import _on_default_desktop

                # A secure desktop makes GetAsyncKeyState return zero even for held keys.
                if _on_default_desktop():
                    shift_down = {vk for vk in self._state.shift_keys_down
                                  if user32.GetAsyncKeyState(vk) & 0x8000}
                    ctrl_down = {vk for vk in self._state.ctrl_down if user32.GetAsyncKeyState(vk) & 0x8000}
                    altgr_down = self._state.altgr_down and bool(user32.GetAsyncKeyState(0xA5) & 0x8000)
                    self._state.shift_keys_down.intersection_update(shift_down)
                    self._state.shift_down = bool(self._state.shift_keys_down)
                    # Only prune observed real Ctrl presses: AltGr's synthetic Ctrl also reads down.
                    self._state.ctrl_down.intersection_update(ctrl_down)
                    self._state.altgr_down = altgr_down
                    point = POINT()
                    if user32.GetCursorPos(ctypes.byref(point)):
                        self._last_mouse_point = (point.x, point.y)
            except Exception:
                LOGGER.exception("Could not restore the keyboard state after an input desktop switch")
            return 0
        if message == WM_INPUT:
            if self._touchpad is not None:
                try:
                    self._touchpad.read(lparam)
                except Exception:
                    LOGGER.exception("Precision touchpad input failed; keeping raw mouse input")
            try:
                motion = _raw_mouse_motion(lparam)
                if motion is not None:
                    self._on_motion(*motion)
            except Exception:
                LOGGER.exception("Raw mouse input failed")
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _keyboard_proc(self, code, wparam, lparam):
        if code != HC_ACTION:
            return user32.CallNextHookEx(None, code, wparam, lparam)
        try:
            data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if data.flags & LLKHF_INJECTED and data.dwExtraInfo == INJECTED_MARK:
                if data.vkCode == VK_CAPITAL:
                    down = wparam in KEY_DOWN_MESSAGES
                    if down and not self._injected_caps_down:
                        self._state.caps_lock = not self._state.caps_lock
                    self._injected_caps_down = down
                return user32.CallNextHookEx(None, code, wparam, lparam)
            down = wparam in KEY_DOWN_MESSAGES
            if not down and wparam not in KEY_UP_MESSAGES:
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if data.vkCode == 0xA2 and data.scanCode == 0x21D:
                # AltGr's synthetic Ctrl shares a VK with a real held Ctrl, but is not its release.
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if data.vkCode in (0xA0, 0xA1, 0x10):  # noqa: shift, either side
                if down:
                    self._state.shift_keys_down.add(data.vkCode)
                else:
                    self._state.shift_keys_down.discard(data.vkCode)
                self._state.shift_down = bool(self._state.shift_keys_down)
            elif data.vkCode == 0xA5:
                self._state.altgr_down = down
            elif data.vkCode in (0x11, 0xA2, 0xA3) and data.scanCode != 0x21D:
                # Windows marks AltGr's synthetic left Ctrl with scan code 0x21D.
                if down:
                    self._state.ctrl_down.add(data.vkCode)
                else:
                    self._state.ctrl_down.discard(data.vkCode)
            if data.vkCode in self._composed_local:
                if not down:
                    self._seen_down_vks.discard(data.vkCode)
                    name = self._composed_local.pop(data.vkCode)
                    self._on_key(name, False, data.vkCode, None)
                return user32.CallNextHookEx(None, code, wparam, lparam)
            extended = bool(data.flags & LLKHF_EXTENDED)
            # Only keypad scans may change VK mid-hold when Num Lock changes.
            # Keep the VK elsewhere: synthetic right Ctrl/Alt can omit E0.
            keypad = not extended and data.scanCode in NUMPAD_SCAN_NAMES
            physical = (data.scanCode, extended, None if keypad else data.vkCode)
            held = self._key_names.get(physical)
            # A missing scan cannot identify which held key changed VK.
            if held is None and not down and data.scanCode:
                matches = [key for key in self._key_names if key[:2] == (data.scanCode, extended)]
                if len(matches) == 1:
                    physical = matches[0]
                    held = self._key_names[physical]
            if held is not None:
                if not down:
                    del self._key_names[physical]
                    self._seen_down_vks.discard(data.vkCode)
                    self._seen_down_vks.discard(held[2])
                    pressed_vk = self._physical_vks.pop(physical, None)
                    if pressed_vk is not None:
                        self._seen_down_vks.discard(pressed_vk)
                # Sender and ignore decisions use the press's VK, even when its release changes VK.
                if self._on_key(held[0], down, held[2], held[1]):
                    if not down and data.vkCode in _MODIFIER_VKS and _kernel_key_down(data.vkCode):
                        return user32.CallNextHookEx(None, code, wparam, lparam)
                    return 1
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if data.vkCode in self._dead_keys_swallowed:
                if not down:
                    self._dead_keys_swallowed.discard(data.vkCode)
                    self._seen_down_vks.discard(data.vkCode)
                    self._on_key(DeadKey(""), False, data.vkCode, None)
                return 1
            if data.vkCode in self._text_keyups_swallowed:
                if not down:
                    self._text_keyups_swallowed.discard(data.vkCode)
                    self._seen_down_vks.discard(data.vkCode)
                    self._on_key(TextInput(""), False, data.vkCode, None)
                else:
                    repeated = key_name(data.vkCode, data.scanCode, self._state, _to_unicode, True)
                    if self._state.ctrl_down and isinstance(repeated, str):
                        us = None if data.flags & LLKHF_EXTENDED else SCAN_TO_US.get(data.scanCode)
                        self._text_keyups_swallowed.discard(data.vkCode)
                        self._key_names[physical] = (repeated, us, data.vkCode)
                        self._physical_vks[physical] = data.vkCode
                        self._seen_down_vks.add(data.vkCode)
                        if self._on_key(repeated, True, data.vkCode, us):
                            return 1
                        return user32.CallNextHookEx(None, code, wparam, lparam)
                    elif isinstance(repeated, str) and len(repeated) == 1:
                        self._on_key(TextInput(repeated), True, data.vkCode, None)
                    elif isinstance(repeated, TextInput):
                        self._on_key(repeated, True, data.vkCode, None)
                return 1
            if not down:
                was_seen = data.vkCode in self._seen_down_vks
                self._seen_down_vks.discard(data.vkCode)
                if not was_seen:
                    # A key-up whose press this hook never saw (for example, another hook ate
                    # KEYDOWN before rearm(), or the key went down before hooks started) must pass
                    # downstream so neither that hook nor Windows leaves the key stuck down.
                    return user32.CallNextHookEx(None, code, wparam, lparam)
            composing = down and self._state.pending_dead_key and not self._state.ctrl_down
            name = key_name(data.vkCode, data.scanCode, self._state, _to_unicode, down,
                            bool(data.flags & LLKHF_EXTENDED))
            # A committed character no longer belongs to the physical base key.
            # Sending é with us=e lets the receiving layout substitute that key.
            if composing and isinstance(name, str) and len(name) == 1:
                name = TextInput(name)
            if isinstance(name, TextInput):
                if down:
                    self._seen_down_vks.add(data.vkCode)
                if down and self._on_key(name, down, data.vkCode, None):
                    self._text_keyups_swallowed.add(data.vkCode)
                    return 1
                if down:
                    self._composed_local[data.vkCode] = name
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if isinstance(name, DeadKey):
                if down:
                    self._seen_down_vks.add(data.vkCode)
                if down and self._on_key(name, down, data.vkCode, None):
                    self._dead_keys_swallowed.add(data.vkCode)
                    return 1
                if down:
                    self._state.pending_dead_key = None
                    self._composed_local[data.vkCode] = name
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if name is None:
                return user32.CallNextHookEx(None, code, wparam, lparam)
            us = None if data.flags & LLKHF_EXTENDED else SCAN_TO_US.get(data.scanCode)
            if down:
                # A repeat and release belong to this press even if layout or AltGr changes.
                self._key_names[physical] = (name, us, data.vkCode)
                self._physical_vks[physical] = data.vkCode
                self._seen_down_vks.add(data.vkCode)
            if self._on_key(name, down, data.vkCode, us):
                if not down and data.vkCode in _MODIFIER_VKS and _kernel_key_down(data.vkCode):
                    return user32.CallNextHookEx(None, code, wparam, lparam)
                return 1
            if data.vkCode == VK_CAPITAL and down:
                # Only an accepted first press changes this PC; swallowed presses belong to its peer.
                self._state.caps_lock = not self._state.caps_lock
                # Kept here while the input is away (the ignored list): the letters follow it still.
                self.caps_lock_sent()
        except Exception:
            # Never let an exception here swallow a key: fail open, log once
            # per event, and let Windows have it.
            LOGGER.exception("Keyboard hook failed; passing the key through")
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _mouse_proc(self, code, wparam, lparam):
        if code != HC_ACTION:
            return user32.CallNextHookEx(None, code, wparam, lparam)
        try:
            data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if data.flags & LLMHF_INJECTED and (
                wparam == WM_MOUSEMOVE or data.dwExtraInfo == INJECTED_MARK
            ):
                if wparam == WM_MOUSEMOVE:
                    self._last_mouse_point = (data.pt.x, data.pt.y)
                return user32.CallNextHookEx(None, code, wparam, lparam)
            if (self._touchpad is not None
                    and self._touchpad.consume_wheel(wparam, data.pt.x, data.pt.y, data.mouseData)):
                return 1
            sync_gen = getattr(self, "_pointer_sync_generation", 0)
            before = self._last_mouse_point if wparam == WM_MOUSEMOVE else None
            dx = dy = 0
            if before is not None and self._on_own_motion is not None:
                dx, dy = data.pt.x - before[0], data.pt.y - before[1]
            if self._on_mouse(wparam, data.pt.x, data.pt.y, data.mouseData):
                if wparam == WM_MOUSEMOVE and getattr(self, "_pointer_sync_generation", 0) == sync_gen:
                    point = POINT()
                    if user32.GetCursorPos(ctypes.byref(point)):
                        self._last_mouse_point = (point.x, point.y)
                return 1
            if wparam == WM_MOUSEMOVE and getattr(self, "_pointer_sync_generation", 0) != sync_gen:
                # A programmatic landing warp updated the cursor concurrently: swallow this stale move.
                return 1
            if before is not None and self._on_own_motion is not None and (dx or dy):
                if self._on_own_motion(dx, dy, before):
                    point = POINT()
                    if user32.GetCursorPos(ctypes.byref(point)):
                        self._last_mouse_point = (point.x, point.y)
                    return 1
            if wparam == WM_MOUSEMOVE and self._on_seam is not None:
                if before is not None and getattr(self, "_seam_accepts_before", False):
                    position = self._on_seam(data.pt.x, data.pt.y, before)
                else:
                    position = self._on_seam(data.pt.x, data.pt.y)
                if position is not None and user32.SetCursorPos(*position):
                    self._last_mouse_point = tuple(position)
                    return 1
            if wparam == WM_MOUSEMOVE:
                self._last_mouse_point = (data.pt.x, data.pt.y)
        except Exception:
            LOGGER.exception("Mouse hook failed; passing the event through")
        return user32.CallNextHookEx(None, code, wparam, lparam)

if _IS_WINDOWS:
    ULONG_PTR = ctypes.c_size_t

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", ctypes.c_ulong),
            ("scanCode", ctypes.c_ulong),
            ("flags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", POINT),
            ("mouseData", ctypes.c_ulong),
            ("flags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [
            ("dwType", ctypes.c_ulong),
            ("dwSize", ctypes.c_ulong),
            ("hDevice", ctypes.c_void_p),
            ("wParam", ctypes.c_size_t),
        ]

    class RAWMOUSE(ctypes.Structure):
        _fields_ = [
            ("usFlags", ctypes.c_ushort),
            ("usButtonFlags", ctypes.c_ushort),
            ("usButtonData", ctypes.c_short),
            ("ulRawButtons", ctypes.c_ulong),
            ("lLastX", ctypes.c_long),
            ("lLastY", ctypes.c_long),
            ("ulExtraInformation", ctypes.c_ulong),
        ]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [
            ("usUsagePage", ctypes.c_ushort),
            ("usUsage", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("hwndTarget", ctypes.c_void_p),
        ]

    class WNDCLASS(ctypes.Structure):
        _fields_ = [
            ("style", ctypes.c_uint),
            ("lpfnWndProc", ctypes.c_void_p),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", ctypes.c_void_p),
            ("hIcon", ctypes.c_void_p),
            ("hCursor", ctypes.c_void_p),
            ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", ctypes.c_wchar_p),
            ("lpszClassName", ctypes.c_wchar_p),
        ]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
            ("time", ctypes.c_ulong),
            ("pt", POINT),
        ]

    _LL_HOOK_PROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t
    )
    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t
    )
    _WINEVENTPROC = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_long, ctypes.c_long,
        ctypes.c_ulong, ctypes.c_ulong,
    )

    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _LL_HOOK_PROC, ctypes.c_void_p, ctypes.c_ulong]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    user32.SetWinEventHook.restype = ctypes.c_void_p
    user32.SetWinEventHook.argtypes = [
        ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p, _WINEVENTPROC, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    user32.UnhookWinEvent.argtypes = [ctypes.c_void_p]
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.ToUnicodeEx.restype = ctypes.c_int
    user32.ToUnicodeEx.argtypes = [
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_char * 256,
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_void_p,
    ]
    user32.GetKeyboardLayout.restype = ctypes.c_void_p
    user32.GetKeyboardLayout.argtypes = [ctypes.c_ulong]
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetForegroundWindow.argtypes = []
    user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    # Handles are pointers: without these, ctypes truncates them to a 32-bit
    # int and a 64-bit module handle comes back as rubbish.
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetCurrentThreadId.restype = ctypes.c_ulong
    kernel32.GetCurrentThread.restype = ctypes.c_void_p
    kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.PostThreadMessageW.argtypes = [ctypes.c_ulong, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
    user32.UnregisterClassW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
    user32.GetKeyState.restype = ctypes.c_short
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.CreateWindowExW.argtypes = [
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), ctypes.c_uint, ctypes.c_uint]
    user32.GetRawInputData.argtypes = [
        ctypes.c_ssize_t,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint),
        ctypes.c_uint,
    ]
else:  # pragma: no cover - the structures above are only used on Windows
    POINT = KBDLLHOOKSTRUCT = MSLLHOOKSTRUCT = MSG = None
    RAWINPUT = RAWINPUTDEVICE = WNDCLASS = None
    _LL_HOOK_PROC = _WNDPROC = _WINEVENTPROC = None


_WINDOW_CLASS_NAME = "BeamerRawInput"
_window_class_registered = False


def read_caps_lock() -> bool:
    """Caps lock as Windows has it right now. Read when the hooks go in: the
    hook only ever sees the key being pressed, so starting from a guess means
    a caps-on keyboard types in the wrong case on the Mac until it is toggled
    twice."""
    if user32 is None:
        return False
    return bool(user32.GetKeyState(VK_CAPITAL) & 1)


def _create_message_window(window_proc, module):
    """A message-only window, which exists for one reason: RIDEV_INPUTSINK
    needs a window to deliver WM_INPUT to, and only a window can receive raw
    input while another application is in the foreground -- which is every
    moment that matters here."""
    global _window_class_registered
    if not _window_class_registered:
        window_class = WNDCLASS()
        window_class.lpfnWndProc = ctypes.cast(window_proc, ctypes.c_void_p)
        window_class.hInstance = module
        window_class.lpszClassName = _WINDOW_CLASS_NAME
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            raise ctypes.WinError(ctypes.get_last_error())
        _window_class_registered = True
    window = user32.CreateWindowExW(
        0, _WINDOW_CLASS_NAME, _WINDOW_CLASS_NAME, 0, 0, 0, 0, 0, HWND_MESSAGE, None, module, None
    )
    if not window:
        raise ctypes.WinError(ctypes.get_last_error())
    return window


def _unregister_window_class(module) -> None:
    global _window_class_registered
    if not _window_class_registered:
        return
    if user32.UnregisterClassW(_WINDOW_CLASS_NAME, module):
        _window_class_registered = False
    else:
        LOGGER.warning("The raw-input window class could not be unregistered")


def _register_raw_mouse(window):
    device = RAWINPUTDEVICE(usUsagePage=0x01, usUsage=0x02, dwFlags=RIDEV_INPUTSINK, hwndTarget=window)
    if not user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(RAWINPUTDEVICE)):
        raise ctypes.WinError(ctypes.get_last_error())


def _raw_mouse_motion(lparam):
    """The hand's relative counts in one WM_INPUT, or None."""
    size = ctypes.c_uint(ctypes.sizeof(RAWINPUT))
    raw = RAWINPUT()
    read = user32.GetRawInputData(
        lparam, RID_INPUT, ctypes.byref(raw), ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER)
    )
    if read == ctypes.c_uint(-1).value or raw.header.dwType != RIM_TYPEMOUSE:
        return None
    return hand_motion(raw.mouse.usFlags, raw.mouse.lLastX, raw.mouse.lLastY, raw.mouse.ulExtraInformation)


def hand_motion(flags: int, last_x: int, last_y: int, extra_information: int) -> Optional[Tuple[int, int]]:
    """What one RAWMOUSE says the hand did, or None when it did nothing that
    an edge can measure. A tablet or a remote-desktop pointer reports absolute
    positions instead; there is nothing to measure in those, and the hook's
    own point is the honest reading for them. A move carrying the injector's
    stamp is the Mac's pointer, not the hand's: Raw Input reports a SendInput
    move exactly as it reports the mouse, and the stamp in ulExtraInformation
    is the only difference."""
    if flags & MOUSE_MOVE_ABSOLUTE:
        return None
    if extra_information == INJECTED_MARK:
        return None
    if not last_x and not last_y:
        return None
    return last_x, last_y


def _to_unicode(vk: int, scan: int, state: Dict[int, int]) -> Optional[Union[str, DeadKey]]:
    """The character `vk` types under `state`, or None. Called with the
    shortcut modifiers cleared, or AltGr added to read its printable text.

    ToUnicodeEx is asked not to change the keyboard state (the 1<<2 flag):
    the dead accent is tracked in KeyboardState instead.
    """
    if user32 is None:
        raise RuntimeError("ToUnicodeEx is only available on Windows")
    key_state = (ctypes.c_char * 256)()
    for key, value in state.items():
        key_state[key] = bytes([value])
    buffer = ctypes.create_unicode_buffer(8)
    # The hook's thread does not follow the foreground app's input-language changes.
    window = user32.GetForegroundWindow()
    thread = user32.GetWindowThreadProcessId(window, None) if window else 0
    layout = user32.GetKeyboardLayout(thread)
    count = user32.ToUnicodeEx(vk, scan, key_state, buffer, len(buffer), 1 << 2, layout)
    if count < 0:
        return DeadKey(buffer.value[:abs(count)]) if buffer.value else None
    if count == 0:
        return None
    return buffer.value[:count]
