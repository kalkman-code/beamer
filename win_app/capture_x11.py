"""Keyboard and mouse capture on X11: the twin of capture_win.py, with the same Hooks, Trigger and
names, so the bridge and the sender drive it unchanged.

X has no per-event swallow, so capture is two things. A listener: XInput2 raw events, selected on
the root window, report every key, button and movement whoever has focus. And, while input is on
another machine, an active grab of every master device, which keeps their events from every other
client until it is let go. The grab is the capture thread's alone, taken and let go between
bounded batches of events as `grab_while`'s predicate says; it lives on this thread's own
connection, so a process that dies takes it with its socket, and a watchdog closes that socket if
the thread stops answering while it holds the grab, as Windows removes a hook that stops answering.

Raw events reach a client that holds a grab only through the grab's own event mask. An empty
mask stopped a grabbed pointer's motion on Xvfb, so each grab asks for those events again.

Keys from inside a grab come from the grab's XI2 key events, which carry the state at the moment
of the key: modifiers, layout group and the auto-repeat flag. Raw key events are used for keys
from outside one. Which side of a grab an event came from is read from its sequence number against
the grab's request, not from whether the grab is held when the event is read: a release queued
just before the grab would otherwise be lost, and one queued inside it read twice. A key's release
and repeats go out under the name its press went out under.

An event inside a grab that the sender hands back (an input on the stays-here list, a key at the
moment input came home) is played to this machine through XTest with the grab let go around it,
since the grab has already kept it from every app.

Movement is the mouse's own unaccelerated counts from raw motion, as Windows reads WM_INPUT, and
each one is also reported as a WM_MOUSEMOVE so the sender's pin warps the pointer back while input
is away: XWarpPointer makes no raw event, as SetCursorPos makes no WM_INPUT. No confine_to: a
confined pointer would swallow the sender's arrival warp when input comes home by a crossing. The
wheel is the scroll valuators of a smooth-scrolling device (libinput), whose emulated buttons 4 to
7 are skipped, and buttons 4 to 7 of any other.

Events from the XTEST devices are this machine's own injection, dropped as capture_win drops
LLKHF_INJECTED. A pointer that reports absolute positions (a tablet, a VM's pointer) moves the pin
but gives no pressure, as on Windows.

python-xlib and libxkbcommon are reached only when the hooks start, so this module imports
anywhere."""

import collections
import ctypes
import ctypes.util
import logging
import queue
import select
import socket
import struct
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

# The pure pieces are Windows' own: the sender and the bridge read Windows mouse messages, and the
# trigger is platform-free.
from capture_win import (  # noqa: F401  (re-exported for the bridge, which reads them from here)
    BUTTON_TITLES,
    MODIFIER_NAMES,
    REDIRECT,
    RETURN,
    TOGGLE,
    WHEEL_DELTA,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MBUTTONDOWN,
    WM_MBUTTONUP,
    WM_MOUSEHWHEEL,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    WM_RBUTTONDOWN,
    WM_RBUTTONUP,
    WM_XBUTTONDOWN,
    WM_XBUTTONUP,
    Trigger,
    button_of,
    mouse_event,
    wheel_notches,
)
from core import key_names, key_routes, keytable
from core.i18n import tr
import lock_watch_linux
import x11_seams

LOGGER = logging.getLogger(__name__)

# The key-route probe checks passive and active XI2 transitions on Xvfb.
SELECTED_KEY_ROUTING_QUALIFIED = True

# XI2.h, so nothing here needs Xlib to import.
XI_KEY_PRESS, XI_KEY_RELEASE = 2, 3
XI_HIERARCHY_CHANGED = 11
XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE = 13, 14
XI_RAW_BUTTON_PRESS, XI_RAW_BUTTON_RELEASE = 15, 16
XI_RAW_MOTION = 17
XI_ALL_DEVICES, XI_ALL_MASTER_DEVICES = 0, 1
XI_MASTER_POINTER, XI_MASTER_KEYBOARD, XI_SLAVE_POINTER = 1, 2, 3
XI_KEY_REPEAT = 1 << 16
XI_POINTER_EMULATED = 1 << 16
XI_MODE_ABSOLUTE = 1
XI_SCROLL_VERTICAL = 1
GENERIC_EVENT = 35
MAPPING_NOTIFY = 34
MAPPING_POINTER = 2

RAW_MASK = sum(1 << kind for kind in (XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE, XI_RAW_BUTTON_PRESS, XI_RAW_BUTTON_RELEASE, XI_RAW_MOTION))
POINTER_GRAB_MASK = sum(1 << kind for kind in (XI_RAW_BUTTON_PRESS, XI_RAW_BUTTON_RELEASE, XI_RAW_MOTION))
KEYBOARD_GRAB_MASK = sum(1 << kind for kind in (XI_KEY_PRESS, XI_KEY_RELEASE, XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE))

# Core modifier bits. Control, Mod1 (Alt) and Mod4 (Super) are where every desktop maps them.
SHIFT_MASK, LOCK_MASK, CONTROL_MASK, MOD1_MASK, MOD2_MASK, MOD4_MASK = 1, 2, 4, 8, 16, 64
CHORD_MASK = CONTROL_MASK | MOD1_MASK | MOD4_MASK
NUM_LOCK_MASK = MOD2_MASK

KEYCODE_OFFSET = 8  # an X keycode is the evdev code plus 8, on every server that uses evdev or libinput
TICK_SECONDS = 0.05
MAX_BATCH = 128  # events read before the grab is looked at again, however fast they come
STALL_SECONDS = 2.0
# How long a let-go grab's span is kept: every event from inside it has been read long before, and a
# span kept for ever would match again once the 16-bit sequence number came round.
SPAN_KEEP_SECONDS = 5.0
HOLD_WAIT_SECONDS = 0.3
HOLD_RETRY_SECONDS = 0.01
HOLD_REFUSED_SECONDS = 2.0
HOLD_KEEP_SECONDS = 0.25
PLAYED_GRACE_SECONDS = 0.5
LOCK_YIELD_SECONDS = 2.0

# Wire names by evdev code, Mac-shaped as capture_win's: this keyboard's Ctrl is "cmd" and its Super
# key "ctrl", the Semantic style the sender swaps back to physical names.
VK_TO_NAME: Dict[int, str] = {
    code: keytable.wire_name(physical, "linux", "macos", "semantic") for code, physical in keytable.EVDEV_NAMES.items()
}

# The keypad with Num Lock off moves, as Windows' VK_HOME and the rest do.
KEYPAD_NAMES = {0xFF95: "home", 0xFF96: "left", 0xFF97: "up", 0xFF98: "right", 0xFF99: "down",
                0xFF9A: "page_up", 0xFF9B: "page_down", 0xFF9C: "end", 0xFF9E: "insert", 0xFF9F: "delete"}

_TITLES = {
    "shift": "Left Shift", "shift_r": "Right Shift", "ctrl": "Left Ctrl", "ctrl_r": "Right Ctrl",
    "alt": "Left Alt", "alt_r": "Right Alt", "cmd": "Left Super", "cmd_r": "Right Super", "caps_lock": "Caps Lock",
    "hangul": "Han/Yeong", "hanja": "Hanja",
    "backspace": "Backspace", "tab": "Tab", "enter": "Enter", "esc": "Esc", "space": "Space", "delete": "Delete",
    "insert": "Insert", "home": "Home", "end": "End", "page_up": "Page Up", "page_down": "Page Down", "left": "Left",
    "right": "Right", "up": "Up", "down": "Down", "menu": "Menu", "print_screen": "Print Screen", "pause": "Pause",
    "num_lock": "Num Lock", "scroll_lock": "Scroll Lock", "browser_back": "Browser Back",
    "browser_forward": "Browser Forward", "browser_stop": "Browser Stop", "browser_home": "Browser Home",
    "browser_refresh": "Browser Refresh", "search": "Search", "mail": "Mail", "calculator": "Calculator",
    "brightness_up": "Brightness Up", "brightness_down": "Brightness Down", "mic_mute": "Microphone Mute",
    "volume_mute": "Mute", "volume_down": "Volume Down", "volume_up": "Volume Up",
    "media_next": "Next Track", "media_prev": "Previous Track", "media_stop": "Stop", "media_play_pause": "Play/Pause",
}
_TITLES.update({f"f{index}": f"F{index}" for index in range(1, 25)})
_TITLES.update({name: name.replace("numpad_", "Num ").replace("_", " ").title()
                for name in keytable.EVDEV_NAMES.values() if name.startswith("numpad_")})
VK_TITLES: Dict[int, str] = {code: _TITLES[physical] for code, physical in keytable.EVDEV_NAMES.items()}
VK_TITLES[96] = "Num Enter"

# Offered by the recorder or not, as app_config reads capture_win's: media and browser keys are for
# the stays-here list, and typing keys a double-tap or a hold would take from every app. On X the
# trigger also reaches apps at home, so Print Screen stays out as on Windows.
NOT_TRIGGER_VKS = {code for code, physical in keytable.EVDEV_NAMES.items()
                    if physical.startswith(("media_", "volume_", "browser_", "brightness_", "mic_"))
                    or physical in ("search", "mail", "calculator", "hangul", "hanja")}
UNRECORDABLE_TRIGGER_VKS = {code for code, physical in keytable.EVDEV_NAMES.items()
                            if physical in ("backspace", "tab", "enter", "esc", "space", "print_screen")}


def hook_vk(vk: int, scan: int) -> int:
    """The evdev code of a key a Qt window saw: Qt on X11 gives the X keycode as the native scan
    code, and the native virtual key is a keysym, which names the character rather than the key."""
    return scan - KEYCODE_OFFSET if scan > KEYCODE_OFFSET else 0


def input_title(entry: str) -> str:
    """The name an ignored-inputs entry is shown under."""
    kind, _, value = entry.partition(":")
    if kind == "button":
        return tr(BUTTON_TITLES[value]) if value in BUTTON_TITLES else tr("Button {number}").format(number=value)
    if kind == "key" and value.isdigit():
        code = int(value)
        if code in VK_TITLES:
            return key_names.shown(VK_TITLES[code])
        if code in keytable.EVDEV_US:
            return keytable.EVDEV_US[code].upper()
        return tr("Key {number}").format(number=code)
    return entry


def parse_raw(data: bytes) -> Tuple[int, int, int, int, Dict[int, float]]:
    """(deviceid, detail, sourceid, flags, raw valuators) from the bytes of an XI2 raw event after
    its first ten, which is what python-xlib hands over: it registers no parser for raw events.
    The raw values are the device's own, unaccelerated; the accelerated ones before them are
    skipped."""
    deviceid, _time, detail, sourceid, mask_len, flags = struct.unpack_from("=HIIHHI", data, 0)
    offset = 22
    mask = data[offset:offset + mask_len * 4]
    offset += mask_len * 4
    numbers = [bit for bit in range(mask_len * 32) if mask[bit // 8] >> (bit % 8) & 1]
    offset += 8 * len(numbers)
    raw = {}
    for number in numbers:
        integral, fraction = struct.unpack_from("=iI", data, offset)
        offset += 8
        raw[number] = integral + fraction / 2 ** 32
    return deviceid, detail, sourceid, flags, raw


_xkb = []


def _keysym_to_utf32():
    if not _xkb:
        function = None
        name = ctypes.util.find_library("xkbcommon") or "libxkbcommon.so.0"
        if name:
            try:
                function = ctypes.CDLL(name).xkb_keysym_to_utf32
                function.restype = ctypes.c_uint32
                function.argtypes = [ctypes.c_uint32]
            except (OSError, AttributeError):
                function = None
        _xkb.append(function)
    return _xkb[0]


_KEYPAD_TEXT = {0xFFAA: "*", 0xFFAB: "+", 0xFFAC: ",", 0xFFAD: "-", 0xFFAE: ".", 0xFFAF: "/"}
_KEYPAD_TEXT.update({0xFFB0 + digit: str(digit) for digit in range(10)})


def keysym_text(keysym: int) -> Optional[str]:
    """The character a keysym types, or None. libxkbcommon knows every keysym; without it (the
    tests on the Mac), Latin-1, the keypad and the Unicode keysyms."""
    if not keysym:
        return None
    convert = _keysym_to_utf32()
    if convert is not None:
        point = convert(keysym)
        return chr(point) if point else None
    if 0x20 <= keysym <= 0x7E or 0xA0 <= keysym <= 0xFF:
        return chr(keysym)
    if keysym in _KEYPAD_TEXT:
        return _KEYPAD_TEXT[keysym]
    if keysym & 0xFF000000 == 0x01000000:
        return chr(keysym & 0x00FFFFFF)
    return None


def character(keycode: int, mods: int, group: int, keymap) -> Optional[str]:
    """What a key with no fixed name sends (WIRE.md section 7): the character with Shift, Caps Lock
    and Num Lock applied as the layout applies them, or, while Ctrl, Alt or Super is held, the
    key's own unshifted character, so a chord arrives as a modifier and the plain key. A keypad
    key with Num Lock off is the key it moves by. None for a key that types nothing printable (a
    dead key). AltGr selects nothing here, as on Windows. `keymap` is an xkb_x11.Keymap."""
    if mods & CHORD_MASK:
        use = mods & NUM_LOCK_MASK
    else:
        use = mods & (SHIFT_MASK | LOCK_MASK | NUM_LOCK_MASK)
    keysym = keymap.keysym(keycode, use, group)
    named = KEYPAD_NAMES.get(keysym)
    if named is not None:
        return named
    text = keymap.text(keysym)
    return text if text and text.isprintable() else None


# A button's logical number to the Windows messages the bridge reads. 4 to 7 are the wheel.
_BUTTONS = {
    1: (WM_LBUTTONDOWN, WM_LBUTTONUP, 0),
    2: (WM_MBUTTONDOWN, WM_MBUTTONUP, 0),
    3: (WM_RBUTTONDOWN, WM_RBUTTONUP, 0),
    8: (WM_XBUTTONDOWN, WM_XBUTTONUP, 1 << 16),
    9: (WM_XBUTTONDOWN, WM_XBUTTONUP, 2 << 16),
}
_WHEEL = {4: (WM_MOUSEWHEEL, WHEEL_DELTA), 5: (WM_MOUSEWHEEL, -WHEEL_DELTA),
          6: (WM_MOUSEHWHEEL, -WHEEL_DELTA), 7: (WM_MOUSEHWHEEL, WHEEL_DELTA)}


def _wheel_data(units: int) -> int:
    return (max(-0x8000, min(0x7FFF, units)) & 0xFFFF) << 16


def _at_or_after(sequence: int, serial: int) -> bool:
    """Sequence numbers are 16 bits and wrap: `sequence` is at or after `serial` when it is less
    than half the circle ahead of it."""
    return ((sequence - serial) & 0xFFFF) < 0x8000


class Device:
    def __init__(self, deviceid: int, use: int, name: str, absolute: bool = False, scrolls=None) -> None:
        self.deviceid, self.use, self.name, self.absolute = deviceid, use, name, absolute
        # Valuator number to (vertical, increment) for a smooth-scrolling device.
        self.scrolls: Dict[int, Tuple[bool, float]] = scrolls or {}


class _Connection:
    """The capture thread's own X connection, and an XKB view of the layout beside it: everything
    here speaks to the server, so what the hooks decide can be driven by a fake in tests. Events
    come out as plain tuples."""

    def __init__(self) -> None:
        from Xlib import X, display, error
        from Xlib.ext import xinput, xtest

        import xkb_x11

        self._X, self._xinput, self._xtest = X, xinput, xtest
        self._BadAccess = error.BadAccess
        self.display = display.Display()
        self.keymap = None
        try:
            if not self.display.has_extension("XInputExtension"):
                raise RuntimeError("This X server has no XInput extension")
            if not self.display.has_extension("XTEST"):
                raise RuntimeError("This X server has no XTEST extension")
            self._opcode = self.display.display.get_extension_major("XInputExtension")
            # XI 2.3 is needed only for the optional XFixes seam barriers.
            reply = xinput.XIQueryVersion(display=self.display.display, opcode=self._opcode, major_version=2, minor_version=3)
            self._xi_version = (reply.major_version, reply.minor_version)
            if (reply.major_version, reply.minor_version) < (2, 1):
                raise RuntimeError(f"This X server has XInput {reply.major_version}.{reply.minor_version}; Beamer needs 2.1")
            self.keymap = xkb_x11.Keymap(self.display.get_display_name())
            self.root = self.display.screen().root
            self._beam_grab = None
            self._route_grabs = set()
            self.root.xinput_select_events([(XI_ALL_MASTER_DEVICES, RAW_MASK), (XI_ALL_DEVICES, 1 << XI_HIERARCHY_CHANGED)])
            self._seam_controller = None
            self._seam_unavailable = False
            # An invisible cursor for the pointer grab: a 1x1 pixmap with an empty mask.
            pixmap = self.root.create_pixmap(1, 1, 1)
            gc = pixmap.create_gc(foreground=0)
            pixmap.fill_rectangle(gc, 0, 0, 1, 1)
            self._cursor = pixmap.create_cursor(pixmap, (0, 0, 0), (0, 0, 0), 0, 0)
            gc.free()
            pixmap.free()
            self._wake_out, self._wake_in = socket.socketpair()
            self._wake_out.setblocking(False)
            self._wake_in.setblocking(False)
            self.display.sync()
        except Exception:
            try:
                if self.keymap is not None:
                    self.keymap.close()
            finally:
                self.display.close()
            raise

    def events(self, timeout: float) -> list:
        display = self.display
        if not display.pending_events():
            if self._wake_out in select.select([display.fileno(), self._wake_out], [], [], timeout)[0]:
                self._drain_wake()
        found = []
        while len(found) < MAX_BATCH and display.pending_events():
            event = display.next_event()
            kind = event.type
            if kind == MAPPING_NOTIFY:
                display.refresh_keyboard_mapping(event)
                if event.request != MAPPING_POINTER:
                    try:
                        self.keymap.reload()
                    except Exception:
                        # A keymap changing as it is read: the old one serves until the next change.
                        LOGGER.exception("The keyboard layout could not be read again; keeping the last one")
                found.append(("mapping", event.request))
            elif kind == GENERIC_EVENT and event.extension == self._opcode:
                found.extend(self._generic(event))
            elif self._beam_grab is not None:
                grab_kind, grab_code = self._beam_grab
                if (grab_kind == "button" and kind in (self._X.ButtonPress, self._X.ButtonRelease)
                        and event.detail == grab_code):
                    found.append(("beam", grab_kind, event.detail, kind == self._X.ButtonPress))
                elif (grab_kind == "key" and kind in (self._X.KeyPress, self._X.KeyRelease)
                      and event.detail == grab_code):
                    found.append(("beam", grab_kind, event.detail, kind == self._X.KeyPress))
        return found

    def _drain_wake(self) -> None:
        try:
            while self._wake_out.recv(64):
                pass
        except OSError:
            pass

    def wake(self) -> None:
        try:
            self._wake_in.send(b"x")
        except OSError:
            pass

    def _generic(self, event) -> list:
        kind = event.evtype
        if XI_RAW_KEY_PRESS <= kind <= XI_RAW_MOTION:
            deviceid, detail, sourceid, flags, raw = parse_raw(event.data)
            return [("raw", kind, detail, sourceid, flags, raw, deviceid, event.sequence_number)]
        if kind in (XI_KEY_PRESS, XI_KEY_RELEASE):
            data = event.data
            return [("key", kind == XI_KEY_PRESS, data.detail, data.sourceid, data.flags,
                     data.mods.effective_mods, data.groups.effective_group, data.deviceid, event.sequence_number)]
        if kind == XI_HIERARCHY_CHANGED:
            return [("hierarchy",)]
        return []

    def devices(self) -> List[Device]:
        xinput = self._xinput
        found = []
        for info in self.display.xinput_query_device(XI_ALL_DEVICES).devices:
            name = info.name.decode("utf-8", "replace") if isinstance(info.name, bytes) else str(info.name)
            absolute = False
            scrolls = {}
            for item in info.classes:
                kind = getattr(item, "type", None)
                if kind == xinput.ValuatorClass and item.number in (0, 1) and item.mode == XI_MODE_ABSOLUTE:
                    absolute = True
                elif kind == xinput.ScrollClass and item.increment:
                    scrolls[item.number] = (item.scroll_type == XI_SCROLL_VERTICAL, float(item.increment))
            found.append(Device(info.deviceid, info.use, name, absolute, scrolls))
        return found

    def grab(self, device: Device) -> Optional[int]:
        """The grab request's serial when it was granted, None when another client holds the device."""
        keyboard = device.use == XI_MASTER_KEYBOARD
        request = self._xinput.XIGrabDevice(
            display=self.display.display, opcode=self._opcode, deviceid=device.deviceid, grab_window=self.root,
            time=self._X.CurrentTime, cursor=self._X.NONE if keyboard else self._cursor,
            grab_mode=self._xinput.GrabModeAsync, paired_device_mode=self._xinput.GrabModeAsync, owner_events=False,
            mask=KEYBOARD_GRAB_MASK if keyboard else POINTER_GRAB_MASK,
        )
        return request._serial if request.status == 0 else None

    def configure_beam_trigger(self, trigger: Optional[str]) -> None:
        """Install a passive root grab; declined presses are replayed to their original target."""
        from Xlib import X

        if self._beam_grab is not None:
            old_kind, old_code = self._beam_grab
            if old_kind == "button":
                self.root.ungrab_button(old_code, X.AnyModifier)
                self.display.ungrab_pointer(X.CurrentTime)
            else:
                self.root.ungrab_key(old_code, X.AnyModifier)
                self.display.ungrab_keyboard(X.CurrentTime)
            self.display.allow_events(X.AsyncBoth, X.CurrentTime)
            self._beam_grab = None
        if trigger is None:
            self.display.sync()
            return
        kind, _, name = trigger.partition(":")

        if kind == "button":
            logical = {"middle": 2, "back": 8, "forward": 9}.get(name)
            if logical is None:
                raise ValueError("Unsupported X11 Beam mouse button")
            self.root.grab_button(
                logical, X.AnyModifier, False,
                X.ButtonPressMask | X.ButtonReleaseMask | X.PointerMotionMask,
                X.GrabModeSync, X.GrabModeAsync, X.NONE, X.NONE,
            )
            self._beam_grab = (kind, logical)
        elif kind == "key":
            code = next((evdev + KEYCODE_OFFSET for evdev, key in VK_TO_NAME.items() if key == name), None)
            if code is None:
                raise ValueError("Unsupported X11 Beam key")
            self.root.grab_key(code, X.AnyModifier, False, X.GrabModeSync, X.GrabModeAsync)
            self._beam_grab = (kind, code)
        else:
            raise ValueError("Unsupported X11 Beam trigger")
        self.display.sync()

    def _core_key_free(self, code):
        """Whether no other client holds a core passive grab on `code`. An XI2 passive grab succeeds
        over a shortcut daemon's XGrabKey and would take its key (proved on Xvfb), so the core
        protocol is asked with a momentary AnyModifier grab, which BadAccess refuses."""
        refused = []
        # Sync keyboard mode: a press landing inside the probe freezes rather than being taken, and
        # ReplayKeyboard, sent after the ungrab, hands it on to the focused window.
        self.root.grab_key(code, self._X.AnyModifier, False, self._X.GrabModeAsync,
                           self._X.GrabModeSync, onerror=lambda err, *_: refused.append(err) or True)
        self.display.sync()
        if refused:
            if any(not isinstance(err, self._BadAccess) for err in refused):
                raise refused[0]
            return False
        self.root.ungrab_key(code, self._X.AnyModifier)
        self.display.allow_events(self._X.ReplayKeyboard, self._X.CurrentTime)
        return True

    def configure_key_routes(self, codes):
        """A failed AnyModifier request leaves that entire key on the local desktop."""
        wanted = set(codes)
        for code in self._route_grabs - wanted:
            self.root.xinput_ungrab_keycode(XI_ALL_MASTER_DEVICES, code, [self._xinput.AnyModifier])
        retained = self._route_grabs & wanted
        for code in sorted(wanted - retained):
            if not self._core_key_free(code):
                LOGGER.warning("Another app reserves X11 keycode %s; leaving it local", code)
                continue
            reply = self.root.xinput_grab_keycode(
                XI_ALL_MASTER_DEVICES, self._X.CurrentTime, code,
                self._xinput.GrabModeAsync, self._xinput.GrabModeAsync,
                False, (1 << XI_KEY_PRESS) | (1 << XI_KEY_RELEASE), [self._xinput.AnyModifier])
            if not reply.modifiers:
                retained.add(code)
            else:
                self.root.xinput_ungrab_keycode(XI_ALL_MASTER_DEVICES, code, [self._xinput.AnyModifier])
                LOGGER.warning("Another app reserves X11 keycode %s; leaving it local", code)
        self._route_grabs = retained
        self.display.sync()
        return set(retained)

    def release_key_route_grab(self, master):
        self.display.xinput_ungrab_device(master, self._X.CurrentTime)
        self.display.sync()

    def finish_beam_trigger(self, kind: str, accepted: bool) -> None:
        from Xlib import X

        if kind == "button":
            mode = X.AsyncPointer if accepted else X.ReplayPointer
        else:
            mode = X.AsyncKeyboard if accepted else X.ReplayKeyboard
        self.display.allow_events(mode, X.CurrentTime)
        self.display.flush()

    def grab_pointer_for_beam_key(self) -> bool:
        from Xlib import X

        result = self.root.grab_pointer(
            False, X.PointerMotionMask | X.ButtonPressMask | X.ButtonReleaseMask,
            X.GrabModeAsync, X.GrabModeAsync, X.NONE, self._cursor, X.CurrentTime,
        )
        self.display.sync()
        return result.status == X.GrabSuccess

    def ungrab_pointer_for_beam_key(self) -> None:
        self.display.ungrab_pointer(self._X.CurrentTime)
        self.display.sync()

    def ungrab(self, device: Device) -> int:
        request = self.display.xinput_ungrab_device(device.deviceid, self._X.CurrentTime)
        self.display.sync()
        return request._serial

    def fake_key(self, keycode: int, down: bool) -> None:
        self._xtest.fake_input(self.display, self._X.KeyPress if down else self._X.KeyRelease, keycode)
        self.display.sync()

    def fake_button(self, button: int, down: bool) -> None:
        self._xtest.fake_input(self.display, self._X.ButtonPress if down else self._X.ButtonRelease, button)
        self.display.sync()

    def pointer_mapping(self) -> List[int]:
        return list(self.display.get_pointer_mapping())

    def pointer_position(self) -> Tuple[int, int]:
        point = self.root.query_pointer()
        return point.root_x, point.root_y

    def state(self) -> Tuple[int, int]:
        """(modifier bits, layout group) now. The core state carries the group in bits 13 and 14
        for any client, XKB-aware or not."""
        mask = self.root.query_pointer().mask
        return mask & 0xFF, (mask >> 13) & 3

    def abort(self) -> None:
        """From another thread: end the connection under the capture thread, which the server
        answers by releasing every grab it holds."""
        try:
            self.display.display.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        try:
            try:
                if self._seam_controller is not None:
                    self._seam_controller.close()
                    self._seam_controller = None
            finally:
                self.keymap.close()
        finally:
            self._wake_out.close()
            self._wake_in.close()
            self.display.close()

    def configure_seams(self, monitors, resistance_px: int, enabled: bool = True,
                        display_map=None, models=()) -> bool:
        """Configure XFixes holds on internal RandR monitor seams."""
        if self._seam_unavailable:
            return False
        try:
            if self._seam_controller is None:
                if not self.display.has_extension("XFIXES"):
                    self._seam_unavailable = True
                    LOGGER.info("X11 seam holds need XFixes 5; leaving this desktop unchanged")
                    return False
                from Xlib.ext import xfixes

                # python-xlib's convenience method asks for 4.0, so query 5.0 explicitly here.
                version = xfixes.QueryVersion(
                    display=self.display.display,
                    opcode=self.display.display.get_extension_major("XFIXES"),
                    major_version=5,
                    minor_version=0,
                )
                if (version.major_version, version.minor_version) < (5, 0):
                    self._seam_unavailable = True
                    LOGGER.info("X11 seam holds need XFixes 5; leaving this desktop unchanged")
                    return False
                self.root.xinput_select_events([
                    (XI_ALL_MASTER_DEVICES, RAW_MASK),
                    (XI_ALL_DEVICES, 1 << XI_HIERARCHY_CHANGED),
                ])
                self.display.sync()
                self._seam_controller = x11_seams.Controller(x11_seams.XlibBackend(self.display, self.root))
            self._seam_controller.configure(monitors, resistance_px, enabled,
                                            display_map=display_map, models=models)
            self.display.flush()
            return True
        except Exception:
            LOGGER.exception("X11 seam holds are unavailable; disabling them for this session")
            self._seam_unavailable = True
            if self._seam_controller is not None:
                try:
                    self._seam_controller.close()
                except Exception:
                    LOGGER.exception("Could not remove X11 seam barriers after setup failed")
                self._seam_controller = None
            return False

class _HoldRequest:
    def __init__(self, keyboard: bool, pointer: bool) -> None:
        self.keyboard, self.pointer = keyboard, pointer
        self.done = threading.Event()
        self.held = self.abandoned = False


class Hooks:
    """The listener, the grab and the thread that owns both, with capture_win.Hooks' callbacks:
    `on_key(name, down, vk, us)`, `on_mouse(message, x, y, mouse_data)` and `on_motion(dx, dy)`.
    `vk` is the evdev code. An answer of False to a key or button from inside a grab means it was
    this machine's, and it is played here."""

    def __init__(self, on_key, on_mouse, on_motion, connect: Optional[Callable[[], object]] = None,
                 on_own_motion=None) -> None:
        self._on_key = on_key
        self._on_mouse = on_mouse
        self._on_motion = on_motion
        self._on_own_motion = on_own_motion
        self._on_absolute_motion = None
        self._last_pointer_position = None
        self._beam_trigger: Optional[str] = None
        self._beam_controller = None
        self._beam_config_lock = threading.Lock()
        self._beam_pending = None
        self._beam_pointer_grabbed = False
        self._connect = connect or _Connection
        self._connection = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._failure: Optional[BaseException] = None
        self._predicate: Optional[Callable[[], bool]] = None
        self._device_predicates = None
        self._route_provider = self._route_callback = self._route_cancel = None
        self._route_config = None
        self._route_codes = set()
        self._route_down = set()
        self._route_raw_released = set()
        self._seam_lock = threading.Lock()
        self._seam_config = None
        # The proof harness turns this off to read its own injection back.
        self.drop_injected = True
        self._masters: List[Device] = []
        self._xtest: set = set()
        self._absolute: set = set()
        self._scrolls: Dict[int, Dict[int, Tuple[bool, float]]] = {}
        self._buttons: List[int] = []
        self._grabbed: List[Device] = []
        self._taking = False
        # Per master device, the (first, after-last) request serials of its recent grabs; the
        # after-last is None while it is held.
        self._spans: Dict[int, collections.deque] = {}
        self._names_down: Dict[int, str] = {}
        self._ime_repeat_handled: Dict[int, bool] = {}
        # Keys and buttons this machine was given through XTest after a grab kept them from it,
        # held until their own release arrives, whichever way it comes.
        self._played_keys: set = set()
        self._played_buttons: set = set()
        # Called on the capture thread with the exception when capture stops on its own after it
        # started (the X server gone, the watchdog), so input can come home.
        self.on_failure: Optional[Callable[[BaseException], None]] = None
        self.on_hold_lost: Optional[Callable[[], None]] = None
        self.on_desktop_lock: Optional[Callable[[], None]] = None
        self._lock_watch = None
        self._hold_requests: "queue.SimpleQueue[_HoldRequest]" = queue.SimpleQueue()
        self._hold_kept: Tuple[frozenset, float] = (frozenset(), 0.0)
        self._hold_refused_at: Optional[float] = None
        self._yield_until = 0.0
        self._played_at: Optional[float] = None
        self._replaying = False
        self._grab_unseen: Dict[int, int] = {}
        self._kept_keys: set = set()
        self._kept_buttons: set = set()
        self._refused_said = False
        self._carry = [0.0, 0.0]
        self._scroll_carry: Dict[Tuple[int, int], float] = {}
        self._beat = time.monotonic()
        self._follow_caps = False
        self._sent_caps_lock: Optional[bool] = None
        self._last_caps_lock = False

    def follow_caps_lock(self, following: bool) -> None:
        """The sender's word that this machine's keyboard is on a peer with `caps_case`, or no
        longer is. Tracked lazily from the next X11 event's modifier state so off-thread calls
        never touch the Xlib socket."""
        if not following:
            self._follow_caps = False
            self._sent_caps_lock = None
        else:
            self._follow_caps = True

    def caps_lock_sent(self) -> None:
        """The sender's word that one Caps Lock press went to a `caps_case` peer."""
        if not self._follow_caps:
            return
        if self._sent_caps_lock is None:
            self._sent_caps_lock = not self._last_caps_lock
        else:
            self._sent_caps_lock = not self._sent_caps_lock

    def grab_while(self, predicate: Callable[[], bool]) -> None:
        """Hold every master device for as long as `predicate` is true: asked after every batch of
        events and at least every TICK_SECONDS. It runs on the capture thread, so it must be cheap
        and never block."""
        self._predicate = predicate
        self._device_predicates = None

    def grab_devices_while(self, keyboard: Callable[[], bool], pointer: Callable[[], bool]) -> None:
        """Select the master categories to capture; predicates follow `grab_while`'s contract."""
        self._device_predicates = (keyboard, pointer)

    def configure_key_routes(self, provider, callback, cancel):
        """The capture thread reads local policy; raw observation never invokes the router."""
        self._route_provider, self._route_callback, self._route_cancel = provider, callback, cancel

    def _sync_key_routes(self):
        requested = {}
        if SELECTED_KEY_ROUTING_QUALIFIED and self._route_provider is not None:
            requested = key_routes.validate_routes(self._route_provider())
        beam = self._beam_trigger
        codes = {code + KEYCODE_OFFSET for code, name in VK_TO_NAME.items()
                 if name in requested and beam != "key:" + name}
        config = (tuple(sorted(requested.items())), beam)
        if config == self._route_config:
            return
        if self._route_config is not None and self._route_down and self._route_cancel is not None:
            self._route_cancel()
        configure = getattr(self._connection, "configure_key_routes", None)
        self._route_codes = set(configure(codes)) if callable(configure) else set()
        self._route_config = config

    def configure_beam_trigger(self, trigger: Optional[str], controller=None) -> None:
        """Queue live changes; only the capture thread may alter an X11 grab."""
        if trigger is not None:
            kind, _, name = trigger.partition(":")
            if kind == "key" and not name.startswith("f"):
                raise ValueError("X11 Beam keyboard triggers must be spare function keys")
        with self._beam_config_lock:
            if self._thread is not None and self._thread.is_alive():
                self._beam_pending = (trigger, controller)
            else:
                self._beam_trigger = trigger
                self._beam_controller = controller
                self._beam_pending = None

    def _sync_beam_configuration(self) -> None:
        with self._beam_config_lock:
            pending, self._beam_pending = self._beam_pending, None
        if pending is None:
            return
        trigger, controller = pending
        old = self._beam_controller
        if old is not None:
            old.cancel("disabled")
        self._release_beam_pointer_grab()
        self._connection.configure_beam_trigger(trigger)
        self._beam_trigger = trigger
        self._beam_controller = controller

    def pointer_position(self):
        return self._last_pointer_position

    def sync_pointer_position(self, point) -> None:
        """Record a programmatic cursor warp (e.g. return landing) that makes no raw XInput move."""
        self._last_pointer_position = None if point is None else (int(point[0]), int(point[1]))

    def configure_seams(self, monitors, resistance_px: int, display_map=None, models=()) -> None:
        """Enable X11 internal-monitor seam holds using X root-pixel rectangles.

        Live providers are read on the capture thread, so hot-plug and changes to armed zones take
        effect together with the existing pause and redirect state.
        """
        with self._seam_lock:
            self._seam_config = (monitors, max(0, int(resistance_px)), display_map, models)

    @property
    def display_peer_ready(self):
        connection = self._connection
        return (connection is not None and getattr(connection, "_seam_controller", None) is not None
                and not getattr(connection, "_seam_unavailable", True))

    def hold_for_crossing(self, keyboard: bool = True, pointer: bool = True) -> bool:
        thread = self._thread
        if threading.current_thread() is thread:
            return self._hold_now(keyboard, pointer)
        if thread is None or not thread.is_alive() or self._stopping.is_set():
            return False
        request = _HoldRequest(keyboard, pointer)
        self._hold_requests.put(request)
        self._wake()
        if not request.done.wait(HOLD_WAIT_SECONDS + 4 * TICK_SECONDS):
            request.abandoned = True
        return request.held and not request.abandoned

    def yield_devices(self, seconds: float) -> None:
        self._yield_until = time.monotonic() + seconds
        self._wake()

    def _wake(self) -> None:
        wake = getattr(self._connection, "wake", None)
        if callable(wake):
            wake()

    def _answer_holds(self) -> None:
        while True:
            try:
                request = self._hold_requests.get_nowait()
            except queue.Empty:
                return
            if not request.abandoned and self._hold_now(request.keyboard, request.pointer):
                self._hold_kept = (frozenset(device.deviceid for device in self._selected(request.keyboard, request.pointer)),
                                   time.monotonic() + HOLD_KEEP_SECONDS)
                request.held = True
            request.done.set()

    def _selected(self, keyboard: bool, pointer: bool) -> List[Device]:
        return [device for device in self._masters
                if (device.use == XI_MASTER_KEYBOARD and keyboard) or (device.use == XI_MASTER_POINTER and pointer)]

    def _holds(self, devices) -> bool:
        return {device.deviceid for device in devices} <= {device.deviceid for device in self._grabbed}

    def _hold_now(self, keyboard: bool, pointer: bool) -> bool:
        devices = self._selected(keyboard, pointer)
        now = time.monotonic()
        if not devices or now < self._yield_until:
            return False
        recent = self._hold_refused_at is not None and now - self._hold_refused_at < HOLD_REFUSED_SECONDS
        deadline = now if recent else now + HOLD_WAIT_SECONDS
        while not self._holds(devices):
            self._take([device for device in devices if device not in self._grabbed])
            if self._holds(devices):
                break
            if time.monotonic() >= deadline or self._stopping.is_set() or time.monotonic() < self._yield_until:
                self._hold_refused_at = time.monotonic()
                return False
            time.sleep(HOLD_RETRY_SECONDS)
        self._hold_refused_at = None
        return True

    @property
    def grabbed(self) -> bool:
        return bool(self._grabbed)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            if self._stopping.is_set():
                # A stop that timed out: a second thread would share this one's bookkeeping while
                # its connection may still hold the grab.
                raise RuntimeError("The last capture thread has not stopped yet")
            return
        self._ready.clear()
        self._stopping.clear()
        self._failure = None
        self._thread = threading.Thread(target=self._run, name="Beamer-hooks", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("The input hooks did not start within five seconds")
        if self._failure is not None:
            raise self._failure
        self._stop_lock_watch()
        if self.on_desktop_lock is not None:
            self._lock_watch = lock_watch_linux.LockWatch(self._desktop_locking)
            self._lock_watch.start()

    def _stop_lock_watch(self) -> None:
        watch, self._lock_watch = self._lock_watch, None
        if watch is not None:
            watch.stop()

    def _desktop_locking(self) -> None:
        self.yield_devices(LOCK_YIELD_SECONDS)
        if self.on_desktop_lock is not None:
            self.on_desktop_lock()

    def stop(self) -> None:
        self._stop_lock_watch()
        self._stopping.set()
        thread = self._thread
        if thread is None:
            return
        thread.join(timeout=2.0)
        if thread.is_alive():
            LOGGER.error("The capture thread did not stop within two seconds; closing its connection")
            connection = self._connection
            if connection is not None:
                connection.abort()
            thread.join(timeout=1.0)
        if not thread.is_alive():
            self._thread = None

    def _run(self) -> None:
        connection = None
        try:
            connection = self._connection = self._connect()
            configure_trigger = getattr(connection, "configure_beam_trigger", None)
            if callable(configure_trigger):
                configure_trigger(self._beam_trigger)
            self._read_devices()
            self._buttons = connection.pointer_mapping()
            self._sync_key_routes()
            pointer_reader = getattr(connection, "pointer_position", None)
            if callable(pointer_reader):
                self._last_pointer_position = pointer_reader()
            self._beat = time.monotonic()
            threading.Thread(target=self._watch, args=(connection,), name="Beamer-hooks-watch", daemon=True).start()
            self._ready.set()
            while not self._stopping.is_set():
                self._beat = time.monotonic()
                for event in connection.events(TICK_SECONDS):
                    self._beat = time.monotonic()
                    try:
                        self._handle(event)
                    except Exception:
                        LOGGER.exception("An input event could not be read; carrying on")
                self._sync_beam_configuration()
                self._sync_key_routes()
                self._sync_beam_pointer_grab()
                self._beat = time.monotonic()
                self._answer_holds()
                self._tick()
        except Exception as exc:
            LOGGER.exception("Keyboard and mouse capture stopped")
            started = self._ready.is_set()
            self._failure = exc
            self._ready.set()
            if started and not self._stopping.is_set() and self.on_failure is not None:
                try:
                    self.on_failure(exc)
                except Exception:
                    LOGGER.exception("Could not report that capture stopped")
        finally:
            if self._route_down and self._route_cancel is not None:
                try:
                    self._route_cancel()
                except Exception:
                    LOGGER.exception("Could not cancel selected-key routes after capture stopped")
            self._route_down.clear()
            self._route_raw_released.clear()
            self._release_beam_pointer_grab()
            self._let_go()
            self._release_played()
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    LOGGER.exception("The capture connection did not close cleanly")
            self._connection = None
            self._grab_unseen.clear()
            self._kept_keys.clear()
            self._kept_buttons.clear()
            self._follow_caps = False
            self._sent_caps_lock = None
            self._stopping.set()

    def _watch(self, connection) -> None:
        """The safety net under a capture thread stuck in a callback or a round trip while it
        holds the grab: nothing else can let go of it, so its connection is ended."""
        while not self._stopping.wait(STALL_SECONDS / 8):
            holding = self._grabbed or self._taking
            if holding and time.monotonic() - self._beat > STALL_SECONDS:
                LOGGER.error("The capture thread has not answered for %s s while holding the keyboard and mouse; "
                             "closing its connection to free them", STALL_SECONDS)
                connection.abort()
                return

    # The grab

    def _tick(self) -> None:
        if self._beam_controller is not None:
            self._beam_controller.expire()
        keyboard = pointer = False
        try:
            predicates = self._device_predicates
            if predicates is not None:
                keyboard, pointer = (bool(predicate()) for predicate in predicates)
            elif self._predicate is not None:
                keyboard = pointer = bool(self._predicate())
        except Exception:
            keyboard = pointer = False
            LOGGER.exception("Could not tell whether input is away; letting go")
        away = keyboard or pointer
        keyboard = keyboard or bool(self._route_down)
        self._sync_seams(not pointer)
        wanted = self._selected(keyboard, pointer)
        now = time.monotonic()
        if now < self._yield_until:
            wanted = []
        elif away:
            self._hold_kept = (frozenset(), 0.0)
        elif now < self._hold_kept[1]:
            wanted = [device for device in self._masters if device in wanted or device.deviceid in self._hold_kept[0]]
        if {device.deviceid for device in wanted} != {device.deviceid for device in self._grabbed}:
            self._let_go()
            if wanted:
                self._take(wanted)
                if away and not self._holds(wanted):
                    self._hold_lost()

    def _hold_lost(self) -> None:
        if self.on_hold_lost is None:
            return
        if self._played_keys or self._played_buttons or (
                self._played_at is not None and time.monotonic() - self._played_at < PLAYED_GRACE_SECONDS):
            return
        LOGGER.info("The keyboard and mouse cannot be held; input comes home")
        try:
            self.on_hold_lost()
        except Exception:
            LOGGER.exception("Could not bring input home")

    def _sync_seams(self, enabled: bool) -> None:
        configure = getattr(self._connection, "configure_seams", None)
        if not callable(configure):
            return
        with self._seam_lock:
            config = self._seam_config
        if config is None:
            return
        try:
            monitors, resistance, display_map, models = config
            if callable(monitors):
                monitors = monitors()
            if callable(display_map):
                display_map = display_map()
            if callable(models):
                models = models()
            configure(monitors, resistance, enabled=enabled, display_map=display_map, models=models)
        except Exception:
            LOGGER.exception("Could not update X11 seam barriers; disabling them")
            try:
                configure((), 0, enabled=False)
            except Exception:
                LOGGER.exception("Could not clear X11 seam barriers")

    def _take(self, devices=None) -> None:
        self._taking = True
        try:
            for device in self._masters if devices is None else devices:
                if not self._grab_one(device):
                    # Every selected master must be held before this capture can be used.
                    # Another client's grab (an open menu) refuses ours; it is asked again next tick.
                    if not self._refused_said:
                        self._refused_said = True
                        LOGGER.warning("Another app holds %s; trying again until it lets go", device.name)
                    self._let_go()
                    return
            self._refused_said = False
        finally:
            self._taking = False

    def _grab_one(self, device: Device) -> bool:
        self._beat = time.monotonic()
        try:
            serial = self._connection.grab(device)
        except Exception:
            LOGGER.exception("Grabbing %s failed", device.name)
            return False
        if serial is None:
            return False
        spans = self._spans.setdefault(device.deviceid, collections.deque(maxlen=8))
        spans.append([serial, None, None, False])
        if not self._replaying:
            self._grab_unseen[device.deviceid] = serial
        self._grabbed.append(device)
        return True

    def _let_go_of(self, device: Device) -> None:
        self._beat = time.monotonic()
        try:
            serial = self._connection.ungrab(device)
        except Exception:
            LOGGER.exception("Letting go of %s failed", device.name)
            serial = None
        # Only now: the watchdog watches for as long as anything is held, the ungrab's round trip too.
        if device in self._grabbed:
            self._grabbed.remove(device)
        spans = self._spans.get(device.deviceid)
        if spans and spans[-1][1] is None:
            spans[-1][1] = serial
            spans[-1][2] = time.monotonic()

    def _let_go(self) -> None:
        for device in list(self._grabbed):
            self._let_go_of(device)

    def _note_sequence(self, sequence: int) -> None:
        for master, serial in list(self._grab_unseen.items()):
            if _at_or_after(sequence, serial):
                del self._grab_unseen[master]
        for spans in self._spans.values():
            if spans and spans[-1][1] is None and not spans[-1][3]:
                spans[-1][3] = 0x4000 <= (sequence - spans[-1][0]) & 0xFFFF < 0x8000

    def _pointer_held(self) -> bool:
        return any(device.use == XI_MASTER_POINTER for device in self._grabbed)

    def _pointer_wanted(self) -> bool:
        return self._is_away(1)

    def _went_here(self, master: int, device_use: int) -> bool:
        if not self._is_away(0 if device_use == XI_MASTER_KEYBOARD else 1):
            return False
        return master in self._grab_unseen or not any(device.deviceid == master for device in self._grabbed)

    def _is_away(self, category: int) -> bool:
        predicates = self._device_predicates
        predicate = predicates[category] if predicates is not None else self._predicate
        try:
            return predicate is not None and bool(predicate())
        except Exception:
            return False

    def _inside(self, master: int, sequence: int) -> bool:
        """Whether an event from `master` stamped `sequence` was made while this client held it."""
        spans = self._spans.get(master)
        if not spans:
            return False
        now = time.monotonic()
        while spans and spans[0][2] is not None and now - spans[0][2] > SPAN_KEEP_SECONDS:
            spans.popleft()
        for first, after, _closed, seen in spans:
            if (seen or _at_or_after(sequence, first)) and (after is None or not _at_or_after(sequence, after)):
                return True
        return False

    def _play_key(self, keycode: int, down: bool) -> None:
        if down:
            self._played_keys.add(keycode)
        else:
            self._played_keys.discard(keycode)
        self._replay(XI_MASTER_KEYBOARD, lambda connection: connection.fake_key(keycode, down))

    def _play_button(self, button: int, down: bool) -> None:
        if down:
            self._played_buttons.add(button)
        else:
            self._played_buttons.discard(button)
        self._replay(XI_MASTER_POINTER, lambda connection: connection.fake_button(button, down))

    def _release_played(self) -> None:
        """XTest holds a played key until told otherwise, and the server would repeat it for ever."""
        for keycode in sorted(self._played_keys):
            self._play_key(keycode, False)
        for button in sorted(self._played_buttons):
            self._play_button(button, False)

    def _replay(self, device_use: int, play: Callable[[object], None]) -> None:
        """Play one event here that a grab kept from every app: the grab is let go around it, so
        XTest's copy reaches the focused window, then taken again, all of it or none."""
        self._played_at = time.monotonic()
        held = next((device for device in self._grabbed if device.use == device_use), None)
        selected = set(self._route_codes) if device_use == XI_MASTER_KEYBOARD else set()
        if selected:
            self._connection.configure_key_routes(())
        if held is not None:
            self._let_go_of(held)
        try:
            play(self._connection)
        except Exception:
            LOGGER.exception("Could not play an input on this machine")
        finally:
            self._replaying = True
            try:
                refused = held is not None and not self._grab_one(held)
            finally:
                self._replaying = False
            if refused:
                self._let_go()
                if self._route_down and self._route_cancel is not None:
                    self._route_cancel()
            if selected:
                self._route_codes = set(self._connection.configure_key_routes(selected))

    # Events

    def _read_devices(self) -> None:
        devices = self._connection.devices()
        before = {device.deviceid for device in self._masters}
        self._masters = [device for device in devices if device.use in (XI_MASTER_POINTER, XI_MASTER_KEYBOARD)]
        self._xtest = {device.deviceid for device in devices if "XTEST" in device.name}
        self._absolute = {device.deviceid for device in devices if device.use == XI_SLAVE_POINTER and device.absolute}
        self._scrolls = {device.deviceid: device.scrolls for device in devices if device.scrolls}
        if self._grabbed and {device.deviceid for device in self._masters} != before:
            # A master added or gone: what is held is no longer every device; the next tick takes them all.
            self._let_go()

    def _handle(self, event: tuple) -> None:
        kind = event[0]
        if kind == "beam":
            _, trigger_kind, detail, down = event
            if trigger_kind == "button":
                physical = self._buttons.index(detail) + 1 if detail in self._buttons else detail
                self._button(physical, down, 0, True)
            else:
                self._key(detail, down, None, None, True)
        elif kind == "raw":
            _, evtype, detail, sourceid, flags, raw, master, sequence = event
            self._note_sequence(sequence)
            if self.drop_injected and sourceid in self._xtest:
                if evtype == XI_RAW_MOTION:
                    self._last_pointer_position = None
                return
            if evtype in (XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE):
                if self._is_beam_key(detail):
                    return
                if (evtype == XI_RAW_KEY_RELEASE and detail in self._route_down
                        and not self._inside(master, sequence)):
                    # _replay lets routed grabs go for a moment; a routed key released then
                    # sends only this raw release, so it is routed here and its grabbed twin dropped.
                    self._route_raw_released.add(detail)
                    self._key(detail, False, None, None, True)
                    return
                if (detail in self._route_codes and not self._inside(master, sequence)
                        and (evtype == XI_RAW_KEY_PRESS or detail not in self._played_keys)):
                    return
                if not self._inside(master, sequence):  # inside a grab, its key event says it
                    if self._kept(self._kept_keys, detail, evtype == XI_RAW_KEY_PRESS, master, XI_MASTER_KEYBOARD):
                        return
                    self._key(detail, evtype == XI_RAW_KEY_PRESS, None, None, False)
            elif evtype in (XI_RAW_BUTTON_PRESS, XI_RAW_BUTTON_RELEASE):
                if self._is_beam_button(detail):
                    return
                inside = self._inside(master, sequence)
                if self._kept(self._kept_buttons, detail, evtype == XI_RAW_BUTTON_PRESS, None if inside else master,
                              XI_MASTER_POINTER):
                    return
                self._button(detail, evtype == XI_RAW_BUTTON_PRESS, flags, inside)
            elif evtype == XI_RAW_MOTION:
                held = self._pointer_held()
                if held and not self._inside(master, sequence):
                    return
                self._motion(sourceid, raw)
                if not held and not self._refused_said and self._pointer_wanted():
                    self._tick()
        elif kind == "key":
            _, down, detail, sourceid, flags, mods, group, master, sequence = event
            self._note_sequence(sequence)
            if self.drop_injected and sourceid in self._xtest:
                return
            if detail in self._route_raw_released:
                self._route_raw_released.discard(detail)
                if not down:
                    return
            if detail in self._kept_keys:
                if down and flags & XI_KEY_REPEAT:
                    return
                self._kept_keys.discard(detail)
                if not down:
                    return
            if down and detail in self._route_codes and not self._inside(master, sequence):
                keyboards = [device for device in self._masters if device.use == XI_MASTER_KEYBOARD]
                self._take([device for device in keyboards if device not in self._grabbed])
                if not keyboards or {device.deviceid for device in keyboards} - {device.deviceid for device in self._grabbed}:
                    try:
                        self._connection.release_key_route_grab(master)
                    except Exception:
                        self._connection.abort()
                        raise
                    self._replay(XI_MASTER_KEYBOARD, lambda connection: connection.fake_key(detail, down))
                    return
            self._key(detail, down, mods, group, True, repeat=bool(flags & XI_KEY_REPEAT))
        elif kind == "hierarchy":
            self._read_devices()
        elif kind == "mapping" and event[1] == MAPPING_POINTER:
            self._buttons = self._connection.pointer_mapping()
        elif kind == "mapping":
            if self._route_down and self._route_cancel is not None:
                self._route_cancel()
            self._route_config = None

    def _kept(self, kept: set, detail: int, down: bool, master: Optional[int], device_use: int) -> bool:
        if down:
            kept.discard(detail)
            if master is None or not self._went_here(master, device_use):
                return False
            kept.add(detail)
            return True
        if detail in kept:
            kept.discard(detail)
            return True
        return False

    def _key(self, keycode: int, down: bool, mods: Optional[int], group: Optional[int], swallowed: bool,
             repeat: bool = False) -> None:
        code = keycode - KEYCODE_OFFSET
        lock_mask = globals().get("LOCK_MASK", 2)
        follow_caps = getattr(self, "_follow_caps", False)
        sent_caps = getattr(self, "_sent_caps_lock", None)
        if mods is not None:
            self._last_caps_lock = bool(mods & lock_mask)
            if follow_caps and sent_caps is None:
                sent_caps = self._sent_caps_lock = self._last_caps_lock
        name = self._names_down.get(code) if down else self._names_down.pop(code, None)
        if name is None:
            name = VK_TO_NAME.get(code)
        if name is None:
            if mods is None:
                # Outside a grab an event carries no state: one round trip, for character keys only.
                mods, group = self._connection.state()
                self._last_caps_lock = bool(mods & lock_mask)
                if follow_caps and sent_caps is None:
                    sent_caps = self._sent_caps_lock = self._last_caps_lock
            eff_mods = mods
            if sent_caps is not None:
                eff_mods = mods | lock_mask if sent_caps else mods & ~lock_mask
            name = character(keycode, eff_mods, group, self._connection.keymap)
            if name is None:
                return
        if down:
            self._names_down[code] = name
        # A repeat follows the first press's local/remote decision; only a remotely handled IME
        # tap is swallowed here, leaving an ignored key's existing replay path untouched.
        selected = swallowed and (keycode in self._route_down or keycode in self._route_codes)
        if selected and self._route_callback is not None:
            answer = self._route_callback(name, down, keytable.EVDEV_US.get(code))
            if answer is True and down:
                self._route_down.add(keycode)
            if not down:
                self._route_down.discard(keycode)
            if answer is None:
                answer = self._on_key(name, down, code, keytable.EVDEV_US.get(code))
        elif (
            down and repeat and name in ("hangul", "hanja")
            and self._ime_repeat_handled.get(code) is True
        ):
            answer = True
        else:
            answer = self._on_key(name, down, code, keytable.EVDEV_US.get(code))
            if down and not repeat and name in ("hangul", "hanja"):
                self._ime_repeat_handled[code] = answer
        if not down:
            self._ime_repeat_handled.pop(code, None)
        if (self._beam_controller is not None and self._beam_controller.trigger_kind == "key"
                and name == self._beam_controller.trigger_name and swallowed):
            self._connection.finish_beam_trigger("key", bool(answer))
            answer = True
        if not down and keycode in self._played_keys:
            self._play_key(keycode, False)  # its press was played here, whatever is answered now
        elif answer is False and swallowed:
            self._play_key(keycode, down)
            if name == "caps_lock" and down and not repeat:
                sent = getattr(self, "caps_lock_sent", None)
                if callable(sent):
                    sent()

    def _button(self, physical: int, down: bool, flags: int, swallowed: bool) -> None:
        buttons = self._buttons
        logical = buttons[physical - 1] if 0 < physical <= len(buttons) else physical
        wheel = _WHEEL.get(logical)
        if wheel is not None:
            if not down or flags & XI_POINTER_EMULATED:
                return  # a smooth-scrolling device's wheel is its scroll valuators
            message, delta = wheel
            answer = self._on_mouse(message, 0, 0, _wheel_data(delta))
            if answer is False and swallowed:
                self._play_button(logical, True)
                self._play_button(logical, False)
            return
        fixed = _BUTTONS.get(logical)
        if fixed is not None:
            press, release, data = fixed
            answer = self._on_mouse(press if down else release, 0, 0, data)
            if (self._beam_controller is not None and self._beam_controller.trigger_kind == "button"
                    and logical == {"middle": 2, "back": 8, "forward": 9}.get(self._beam_controller.trigger_name)
                    and swallowed):
                self._connection.finish_beam_trigger("button", bool(answer))
                answer = True
            if not down and logical in self._played_buttons:
                self._play_button(logical, False)
            elif answer is False and swallowed:
                self._play_button(logical, down)

    def _is_beam_key(self, keycode: int) -> bool:
        controller = self._beam_controller
        return bool(controller is not None and controller.enabled and controller.trigger_kind == "key"
                    and VK_TO_NAME.get(keycode - KEYCODE_OFFSET) == controller.trigger_name)

    def _is_beam_button(self, physical: int) -> bool:
        controller = self._beam_controller
        if controller is None or not controller.enabled or controller.trigger_kind != "button":
            return False
        logical = self._buttons[physical - 1] if 0 < physical <= len(self._buttons) else physical
        return logical == {"middle": 2, "back": 8, "forward": 9}.get(controller.trigger_name)

    def _sync_beam_pointer_grab(self) -> None:
        controller = self._beam_controller
        if controller is None or controller.trigger_kind != "key":
            return
        if controller.active and not self._beam_pointer_grabbed:
            self._beam_pointer_grabbed = self._connection.grab_pointer_for_beam_key()
            if not self._beam_pointer_grabbed:
                controller.cancel("modal")
        elif not controller.active:
            self._release_beam_pointer_grab()

    def _release_beam_pointer_grab(self) -> None:
        if self._beam_pointer_grabbed:
            try:
                self._connection.ungrab_pointer_for_beam_key()
            finally:
                self._beam_pointer_grabbed = False

    def _motion(self, sourceid: int, raw: Dict[int, float]) -> None:
        scrolls = self._scrolls.get(sourceid)
        if scrolls:
            for number, value in raw.items():
                axis = scrolls.get(number)
                if axis is None:
                    continue
                vertical, increment = axis
                key = (sourceid, number)
                # One increment is one notch, positive down and right; Windows' wheel is positive
                # up, its horizontal wheel positive right.
                carry = self._scroll_carry.get(key, 0.0) + (-value if vertical else value) / increment * WHEEL_DELTA
                whole = int(carry)
                self._scroll_carry[key] = carry - whole
                if whole:
                    self._on_mouse(WM_MOUSEWHEEL if vertical else WM_MOUSEHWHEEL, 0, 0, _wheel_data(whole))
        if 0 not in raw and 1 not in raw:
            return
        self._on_mouse(WM_MOUSEMOVE, 0, 0, 0)
        if sourceid in self._absolute:
            # Absolute devices skip the delta path; the local-action tick samples their pointer.
            if self._on_absolute_motion is not None:
                self._on_absolute_motion()
            return
        carry = self._carry
        carry[0] += raw.get(0, 0.0)
        carry[1] += raw.get(1, 0.0)
        dx, dy = int(carry[0]), int(carry[1])
        carry[0] -= dx
        carry[1] -= dy
        if dx or dy:
            before = self._last_pointer_position
            pointer_reader = getattr(self._connection, "pointer_position", None)
            current = pointer_reader() if callable(pointer_reader) else None
            if current is not None:
                if before is None:
                    before = current
                self._last_pointer_position = current
            if self._on_own_motion is not None and current is not None and before is not None:
                try:
                    move_x, move_y = current[0] - before[0], current[1] - before[1]
                    blocked = self._on_own_motion(move_x, move_y, before)
                    if blocked:
                        self._last_pointer_position = pointer_reader()
                except Exception:
                    LOGGER.exception("Local-screen pointer sampling failed")
            self._on_motion(dx, dy)
            if callable(pointer_reader):
                self._last_pointer_position = pointer_reader()
