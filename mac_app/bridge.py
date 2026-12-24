import collections
import copy
import errno
import hashlib
import inspect
import logging
import math
import os
import platform
import queue
import socket
import sys
import subprocess
import threading
import time
import traceback
import types
import dataclasses
from dataclasses import dataclass

import objc
import Quartz
from PyObjCTools import AppHelper

import awdl_mac
import clipboard_mac
import config as config_module
import crossing
import desktop_mac
import display_peer_mac
import local_actions_mac
from core import crossing_resistance, screen_options
from core import alpha as core_alpha
from core import local_actions as local_actions_module
from input_injector_mac import INJECTED_MARK
import input_injector_mac
import gestures
from core import idle_pointer
from core import ignored
from core import input_blocked
from core.mouse_shortcuts import MouseShortcuts
from core import crossing_state
from core import desk_zones
from core.escape_home import EscapeHome
from core import profiles
from core import shake
from core import effects
from core import identify_screens
import frame_clock
from core.file_transfer import FileTransfers, send_status_text
import keyboard_layout
import fn_language
import media_keys
from core import keyboard_sync
from core import keytable
from core.capture_types import MacDeadKeys
from core import link as link_module
from core.secure_link import ServiceKeyLink
from core import local_screens as local_screens_module
from core import display_peer_runtime
from core import owner as owner_module
from core import peerlist
from core import protocol
from core import reverse_desktop
from core import return_edge
from core import special_keys
from core import clipboard as clipboard_sync
from core import receiver
from core import settings_sync
from core import group_runtime
from core import media_key_policy
from core import key_routes
from core import ways
from core import feature_flags
from core import crossing_gate
from core.beam_gestures import CaptureContext, CaptureResult, GateEvent
from core.i18n import N_, tr
from beam_capture import BeamInputEvent, BeamMacCapture, CaptureDisposition
from pointer_hide import PointerHider
from key_codes import (
    KEY_NAME_TO_CODE,
    MODIFIER_KEY_CODES,
    PRINTABLE_KEY_FALLBACKS,
    SPECIAL_KEY_NAMES,
)

# AppKit is only needed to read gesture-event fields (see
# _default_gesture_event_converter below); guarded the same way
# clipboard_mac guards it, so this module stays importable -- and its
# gesture behaviour fakeable in tests -- on a machine without it.
try:
    import AppKit
except ImportError:  # pragma: no cover - exercised only off macOS
    AppKit = None


class _EventTapCallback:
    # PyObjC Quartz 12.2.2's m_CGEventTapCallBack leaks its Python result
    # (pyobjc#694). Let that reference land on one holder per tap instead of
    # each CGEvent. Keep the event alive through native conversion and replace
    # it on the next callback. This also works when upstream fixes the leak:
    # tap_callback_ref owns the holder, so no manual decref/version gate is needed.
    __slots__ = ("callback", "__pyobjc_object__")

    def __init__(self, callback):
        self.callback = callback
        self.__pyobjc_object__ = None

    def __call__(self, proxy, event_type, event, refcon):
        result = self.callback(proxy, event_type, event, refcon)
        self.__pyobjc_object__ = result
        return None if result is None else self


CONNECT_TIMEOUT_SECONDS = link_module.CONNECT_SECONDS
OUTBOUND_QUEUE_SIZE = 2048
# The outbound worker ticks the owner every 50 ms only while something is timed: input sent to
# another machine (the tap watchdog and clipboard), a headless session or an owner deadline. With
# none of these it waits for queued work, and whatever starts one wakes it (_wake_outbound).
# A fixed 50 ms interval woke the app 20 times a second throughout its lifetime.
OUTBOUND_TICK_SECONDS = 0.05
_OUTBOUND_WAKE = {"type": "_outbound_wake"}


class _StopEvent(threading.Event):
    def __init__(self, on_set):
        super().__init__()
        self._on_set = on_set

    def set(self):
        super().set()
        self._on_set()

SSH_FALLBACK_HOST = "127.0.0.1"
# Below 49152 for the same reason the listening ports are: macOS hands out
# 49152-65535 itself, and a forward whose local port is taken never comes up.
SSH_FALLBACK_PORT = 24822
DESKTOP_BOUNDS_MAX_AGE_SECONDS = 1.0
CROSSING_RETRY_SECONDS = 30.0
# The shortest gap between two identical "crossing held by app" log lines.
APP_HOLD_LOG_SECONDS = 60.0
TAP_HID_STALL_SECONDS = 2.0
SECURE_INPUT_MAX_AGE_SECONDS = 0.25
SESSION_CHECK_SECONDS = 0.5
# The HID event time is rebuilt from an age read a moment before this process's own clock, so an
# event the tap has had can come out a few milliseconds newer than the tap's stamp for it.
TAP_HID_CLOCK_SLACK_SECONDS = 0.25
TAP_HID_EVENT_LABELS = (
    ("kCGEventMouseMoved", "mouse_moved"),
    ("kCGEventLeftMouseDown", "left_mouse_down"),
    ("kCGEventLeftMouseUp", "left_mouse_up"),
    ("kCGEventRightMouseDown", "right_mouse_down"),
    ("kCGEventRightMouseUp", "right_mouse_up"),
    ("kCGEventLeftMouseDragged", "left_mouse_dragged"),
    ("kCGEventRightMouseDragged", "right_mouse_dragged"),
    ("kCGEventOtherMouseDown", "other_mouse_down"),
    ("kCGEventOtherMouseUp", "other_mouse_up"),
    ("kCGEventOtherMouseDragged", "other_mouse_dragged"),
    ("kCGEventScrollWheel", "scroll_wheel"),
    ("kCGEventKeyDown", "key_down"),
    ("kCGEventKeyUp", "key_up"),
    ("kCGEventFlagsChanged", "flags_changed"),
)
ROUND_TRIP_SAMPLES = 8
ROUND_TRIP_MAX_AGE_SECONDS = 5.0
# A driven Mac that is asked to drive waits this long for its owner to let go (the responder ends
# the ownership by force after one second), then goes ahead.
LET_GO_WAIT_SECONDS = 1.3
OWN_PLATFORM = "macos"
CAPABILITIES = ("clipboard", "clipboard_image", "gestures", "media_keys", "text", "settings", "design_sync", "layout", "profiles", "desk_zone_registers_v1", "displays", "display_peer_v1", "ping_rtt", "phone_layout_v1", "pointer_style", "files_v1", "files_v2", "clipboard_v2", "desktop_context_v1", "desktop_actions_v1", "identify_screens", "motion_path")
MEDIA_KEY_NAMES = frozenset({"volume_mute", "volume_down", "volume_up", "media_next", "media_prev", "media_stop", "media_play_pause", "brightness_up", "brightness_down"})
CAPABILITIES += (protocol.CROSSING_HOLD_CAPABILITY, protocol.SCROLL_PHASES_CAPABILITY, "physical_display_v1",
                 protocol.INPUT_BLOCKED_CAPABILITY, protocol.CAPS_CASE_CAPABILITY,
                 protocol.INPUT_LANGUAGE_CAPABILITY, protocol.CLIPBOARD_FILE_PASTE_CAPABILITY,
                 protocol.SHARED_POINTER_CAPABILITY, protocol.WIDE_RESISTANCE_CAPABILITY,
                 protocol.SETUP_ONCE_CAPABILITY, protocol.MEDIA_SETUP_CAPABILITY)

# Why input came home, in words, for the alert. A why that is not here comes home quietly.
WHY_TEXT = {
    "not_allowed": N_("{name} does not accept input from this Mac. On {name}, change Input direction in Computers."),
    "malformed": N_("{name} could not read the request to take it"),
    "refused": N_("{name} refused the input"),
}


# NX device-specific modifier bits (IOLLEvent.h), keyed by keycode. Unlike the
# generic kCGEventFlagMask* bits, these distinguish left/right and are set
# directly from the current flags — deriving is_down from them makes
# modifier tracking stateless (no dependency on a remembered down/up toggle
# that a missed event could desync).
NX_DEVICE_MODIFIER_BITS = {
    0x36: 0x0010,
    0x37: 0x0008,
    0x38: 0x0002,
    0x3A: 0x0020,
    0x3B: 0x0001,
    0x3C: 0x0004,
    0x3D: 0x0040,
    0x3E: 0x2000,
}
CAPS_LOCK_KEY_CODE = 0x39
ESCAPE_KEY_CODE = 0x35
INPUT_METHOD_KEY_CODES = frozenset({0x66, 0x68})  # Hanja and Han/Yeong, sent as taps
# Command, Option and Control, left and right. Shift and caps lock are
# excluded on purpose -- see _unicode_character.
CHORD_MODIFIER_KEY_CODES = frozenset({0x36, 0x37, 0x3A, 0x3B, 0x3D, 0x3E})

# CoreGraphics numbers the other buttons from 2; 3 and 4 are a mouse's back and forward side
# buttons, which Windows calls XBUTTON1 and XBUTTON2.
WIRE_OTHER_BUTTONS = {2: "middle", 3: "back", 4: "forward"}

_ALL_NX_DEVICE_MODIFIER_BITS = 0
for _bit in NX_DEVICE_MODIFIER_BITS.values():
    _ALL_NX_DEVICE_MODIFIER_BITS |= _bit


@dataclass
class KeyResult:
    is_trigger: bool
    is_down: bool
    is_repeat: bool
    messages: list


class QuartzEventTranslator:
    def __init__(self, quartz=Quartz):
        self.quartz = quartz
        self.modifier_down = set()
        self.printable_down = {}
        self.dead_keys = MacDeadKeys()
        # The lock this Mac's letters are composed with while keyboard input is on a peer with
        # `caps_case` (WIRE.md section 7): its own as the input left, turned over once by each
        # Caps Lock press made while it is there, whether or not macOS also changes its own flag.
        # None at home, in mouse-only split mode, and towards any other peer.
        self.remote_caps_lock = None
        # Sub-pixel remainder carried across mousemove events: slow, precise
        # trackpad motion reports fractional per-event deltas that truncate
        # to zero if read as integers and dropped outright. Accumulating as
        # floats and emitting only the whole-number part (toward zero) keeps
        # that motion instead of losing it.
        self._move_accum_x = 0.0
        self._move_accum_y = 0.0
        self._momentum_cancelled = False
        self._in_momentum = False
        # Shared with KVMController: which raw event types are mouse
        # move/drag (as opposed to buttons or scroll) -- both mouse_messages
        # below and the cursor-pin warp in _event_tap_callback need exactly
        # this set.
        self.movement_event_types = {
            quartz.kCGEventMouseMoved,
            quartz.kCGEventLeftMouseDragged,
            quartz.kCGEventRightMouseDragged,
            quartz.kCGEventOtherMouseDragged,
        }
        self.modifier_flags = {
            0x36: quartz.kCGEventFlagMaskCommand,
            0x37: quartz.kCGEventFlagMaskCommand,
            0x38: quartz.kCGEventFlagMaskShift,
            0x39: quartz.kCGEventFlagMaskAlphaShift,
            0x3A: quartz.kCGEventFlagMaskAlternate,
            0x3B: quartz.kCGEventFlagMaskControl,
            0x3C: quartz.kCGEventFlagMaskShift,
            0x3D: quartz.kCGEventFlagMaskAlternate,
            0x3E: quartz.kCGEventFlagMaskControl,
        }

    def key_result(self, event_type, event, trigger_code, key_map, compose=True):
        quartz = self.quartz
        keycode = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventKeycode))
        is_trigger = keycode == trigger_code
        if event_type == quartz.kCGEventFlagsChanged:
            if keycode not in MODIFIER_KEY_CODES:
                return KeyResult(is_trigger, False, False, [])
            self._momentum_cancelled = True
            self._in_momentum = False
            if keycode == CAPS_LOCK_KEY_CODE:
                messages = [] if is_trigger else self._caps_lock_messages(key_map)
                return KeyResult(is_trigger, True, False, messages)
            is_down = self._modifier_transition(keycode, event)
            messages = [] if is_trigger else self._special_key_messages(keycode, is_down, key_map)
            return KeyResult(is_trigger, is_down, False, messages)
        if event_type not in (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp):
            return KeyResult(is_trigger, False, False, [])
        self._momentum_cancelled = True
        self._in_momentum = False
        flags = quartz.CGEventGetFlags(event)
        if flags:
            self.modifier_down.difference_update(
                [code for code in self.modifier_down if not flags & self.modifier_flags.get(code, 0)])
        is_down = event_type == quartz.kCGEventKeyDown
        is_repeat = bool(
            quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventAutorepeat)
        )
        if is_trigger:
            self.dead_keys.reset()
            return KeyResult(True, is_down, is_repeat, [])
        composed = self._dead_key_messages(keycode, is_down, event, compose)
        if composed is not None:
            return KeyResult(False, is_down, is_repeat, composed)
        name = SPECIAL_KEY_NAMES.get(keycode)
        if name in ("hangul", "hanja"):
            # Only the keyboard's own key: an input-source switch may post these keycodes itself.
            physical = quartz.CGEventGetIntegerValueField(event, quartz.kCGEventSourceStateID) == quartz.kCGEventSourceStateHIDSystemState
            return KeyResult(False, is_down, is_repeat, keytable.tap_messages(name, physical and is_down and not is_repeat))
        special_messages = self._special_key_messages(keycode, is_down, key_map)
        if special_messages:
            return KeyResult(False, is_down, is_repeat, special_messages)
        if is_down:
            # A repeat sends what the first press sent, so switching layout mid-hold cannot start
            # a second key on Windows that the release, which sends the saved one, never lets go.
            character = self.printable_down.get(keycode) if is_repeat else None
            if character is None:
                character = self._unicode_character(event, keycode)
                if character is not None:
                    self.printable_down[keycode] = character
        else:
            character = self.printable_down.pop(keycode, None)
            if character is None:
                character = self._unicode_character(event, keycode)
        if character is None:
            return KeyResult(False, is_down, is_repeat, [])
        message_type = protocol.MSG_KEYDOWN if is_down else protocol.MSG_KEYUP
        data = {"key": character}
        # Where the key sits on a US keyboard, for a PC whose layout cannot type the character.
        if keycode in PRINTABLE_KEY_FALLBACKS:
            data["us"] = PRINTABLE_KEY_FALLBACKS[keycode]
        return KeyResult(False, is_down, is_repeat, [{"type": message_type, "data": data}])

    def mouse_messages(self, event_type, event, motion=None, *, phases=False):
        quartz = self.quartz
        if event_type in self.movement_event_types:
            self._momentum_cancelled = True
            self._in_momentum = False
            dx = quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaX)
            dy = quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaY)
            if motion is not None and motion(dx, dy):
                self.reset_mouse_accumulators()
                return []
            self._move_accum_x += dx
            self._move_accum_y += dy
            int_x = int(self._move_accum_x)  # truncates toward zero
            int_y = int(self._move_accum_y)
            self._move_accum_x -= int_x
            self._move_accum_y -= int_y
            if int_x == 0 and int_y == 0:
                return []
            return [{"type": protocol.MSG_MOUSEMOVE, "data": {"dx": int_x, "dy": int_y}}]
        button_events = {
            quartz.kCGEventLeftMouseDown: (protocol.MSG_MOUSEDOWN, "left"),
            quartz.kCGEventLeftMouseUp: (protocol.MSG_MOUSEUP, "left"),
            quartz.kCGEventRightMouseDown: (protocol.MSG_MOUSEDOWN, "right"),
            quartz.kCGEventRightMouseUp: (protocol.MSG_MOUSEUP, "right"),
        }
        if event_type in button_events:
            self._momentum_cancelled = True
            self._in_momentum = False
            message_type, button = button_events[event_type]
            return [{"type": message_type, "data": {"button": button}}]
        if event_type in (quartz.kCGEventOtherMouseDown, quartz.kCGEventOtherMouseUp):
            self._momentum_cancelled = True
            self._in_momentum = False
            name, is_down = self.button_of(event_type, event)
            if name not in WIRE_OTHER_BUTTONS.values():
                return []
            message_type = protocol.MSG_MOUSEDOWN if is_down else protocol.MSG_MOUSEUP
            return [{"type": message_type, "data": {"button": name}}]
        if event_type == quartz.kCGEventScrollWheel:
            is_continuous = bool(
                quartz.CGEventGetIntegerValueField(event, quartz.kCGScrollWheelEventIsContinuous)
            )
            if is_continuous:
                scroll_phase = int(
                    quartz.CGEventGetIntegerValueField(
                        event, getattr(quartz, "kCGScrollWheelEventScrollPhase", 99)
                    )
                )
                momentum_phase = int(
                    quartz.CGEventGetIntegerValueField(
                        event, getattr(quartz, "kCGScrollWheelEventMomentumPhase", 123)
                    )
                )
                if scroll_phase in (8, 128):
                    self._momentum_cancelled = True
                    self._in_momentum = False
                    return [protocol.scroll_msg(0, 0, "pixel", phase=scroll_phase)] if phases else []
                if momentum_phase != 0:
                    if self._momentum_cancelled or momentum_phase == 3:
                        ending = phases and momentum_phase == 3 and self._in_momentum
                        if momentum_phase == 3:
                            self._momentum_cancelled = False
                        self._in_momentum = False
                        return [protocol.scroll_msg(0, 0, "pixel", momentum=3)] if ending else []
                    self._in_momentum = True
                else:
                    self._in_momentum = False
                # Trackpad (and momentum from a trackpad swipe): reported in
                # points, as floats, so smooth motion stays smooth end to
                # end instead of being quantized into wheel "clicks" early.
                dy = quartz.CGEventGetDoubleValueField(
                    event, quartz.kCGScrollWheelEventPointDeltaAxis1
                )
                dx = quartz.CGEventGetDoubleValueField(
                    event, quartz.kCGScrollWheelEventPointDeltaAxis2
                )
                if momentum_phase == 0 and (scroll_phase in (1, 2, 4) or (scroll_phase == 0 and (dx != 0 or dy != 0))):
                    self._momentum_cancelled = False
                if dx == 0 and dy == 0 and not (phases and scroll_phase):
                    return []
                return [protocol.scroll_msg(dy, dx, "pixel", phase=scroll_phase if phases else 0,
                                            momentum=momentum_phase if phases else 0)]
            # A real (discrete) wheel: whole line/click deltas.
            self._momentum_cancelled = True
            self._in_momentum = False
            dy = int(
                quartz.CGEventGetIntegerValueField(event, quartz.kCGScrollWheelEventDeltaAxis1)
            )
            dx = int(
                quartz.CGEventGetIntegerValueField(event, quartz.kCGScrollWheelEventDeltaAxis2)
            )
            if dx == 0 and dy == 0:
                return []
            return [{"type": protocol.MSG_SCROLL, "data": {"dy": dy, "dx": dx, "mode": "line"}}]
        return []

    def button_of(self, event_type, event):
        """(name, is_down) for a button event, else None. Left, right and the other buttons by
        name where the wire has one -- middle, back, forward -- and by their 1-based number
        where it does not, so a sixth button can still be kept on this Mac."""
        quartz = self.quartz
        fixed = {
            quartz.kCGEventLeftMouseDown: ("left", True),
            quartz.kCGEventLeftMouseUp: ("left", False),
            quartz.kCGEventRightMouseDown: ("right", True),
            quartz.kCGEventRightMouseUp: ("right", False),
        }
        if event_type in fixed:
            return fixed[event_type]
        if event_type not in (quartz.kCGEventOtherMouseDown, quartz.kCGEventOtherMouseUp):
            return None
        number = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGMouseEventButtonNumber))
        return WIRE_OTHER_BUTTONS.get(number, str(number + 1)), event_type == quartz.kCGEventOtherMouseDown

    def reset_mouse_accumulators(self):
        """Drop any sub-pixel remainder carried across mousemove events.
        Called when redirecting turns off so a stale fractional carry from
        one redirect session doesn't nudge the pointer at the start of the
        next one."""
        self._move_accum_x = 0.0
        self._move_accum_y = 0.0
        self._momentum_cancelled = False
        self._in_momentum = False

    def _wire_flags(self, event):
        """Use the forwarded lock state without changing Shift, Option or Control."""
        flags = self.quartz.CGEventGetFlags(event)
        remote_lock = getattr(self, "remote_caps_lock", None)
        if remote_lock is None:
            return flags
        mask = self.quartz.kCGEventFlagMaskAlphaShift
        return flags | mask if remote_lock else flags & ~mask

    def _modifier_transition(self, keycode, event):
        """Derive is_down from the event's own flags rather than toggling a
        remembered state. A missed key-up (tap timeout/restart) can no longer
        desync detection, since every event is judged independently.

        `modifier_down` is still maintained (add/discard) for bookkeeping and
        so update_config can clear stale state, but nothing here depends on
        its prior contents to decide is_down.
        """
        flags = self.quartz.CGEventGetFlags(event)
        device_bit = NX_DEVICE_MODIFIER_BITS.get(keycode, 0)
        if device_bit and (flags & _ALL_NX_DEVICE_MODIFIER_BITS):
            is_down = bool(flags & device_bit)
        else:
            # No device-specific bits present in these flags at all (seen from
            # non-standard event sources, e.g. tests) — fall back to the
            # generic mask for this modifier's family.
            generic_mask = self.modifier_flags.get(keycode, 0)
            is_down = bool(generic_mask and flags & generic_mask)
        if is_down:
            self.modifier_down.add(keycode)
        else:
            self.modifier_down.discard(keycode)
        return is_down

    def _dead_key_messages(self, keycode, down, event, compose):
        if not compose:
            self.dead_keys.reset()
            return None
        if keycode in self.printable_down:
            return None
        wire_flags = getattr(self, "_wire_flags", None)
        flags = wire_flags(event) if wire_flags is not None else self.quartz.CGEventGetFlags(event)
        shortcut = bool(self.modifier_down & {0x36, 0x37, 0x3b, 0x3e}
                        or flags & (self.quartz.kCGEventFlagMaskCommand | self.quartz.kCGEventFlagMaskControl))
        if down and shortcut and self.dead_keys.swallowed.get(keycode):
            # A composed hold can become a shortcut; its next down and release must balance.
            self.dead_keys.swallowed.pop(keycode)
            self.dead_keys.pending = None
            return None
        translated = keyboard_layout.translation_for(keycode, flags)
        text = self.dead_keys.feed(keycode, down, translated, keyboard_layout.generation(), shortcut,
                                   modifiers=keyboard_layout.carbon_modifiers(flags),
                                   option_text=(feature_flags.INTERNATIONAL_TYPING_ENABLED
                                                and bool(flags & self.quartz.kCGEventFlagMaskAlternate)))
        if text is None:
            return None
        if not text:
            return []
        message = {"type": protocol.MSG_TEXT, "data": {"text": text}}
        if feature_flags.INTERNATIONAL_TYPING_ENABLED:
            message["_bracket_modifiers"] = True
        return [message]

    def _special_key_messages(self, keycode, is_down, key_map):
        name = SPECIAL_KEY_NAMES.get(keycode)
        if name is None:
            return []
        wire_name = key_map.get(name, name)
        message_type = protocol.MSG_KEYDOWN if is_down else protocol.MSG_KEYUP
        return [{"type": message_type, "data": {"key": wire_name}}]

    def _caps_lock_messages(self, key_map):
        wire_name = key_map.get("caps_lock", "caps_lock")
        return [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": wire_name}},
            {"type": protocol.MSG_KEYUP, "data": {"key": wire_name}},
        ]

    def _unicode_character(self, event, keycode):
        # While a chord modifier is held, what macOS composes is not the key
        # the chord is made of: Option+V is "\u221a", not "v", so forwarding the
        # composed character sends Windows a square-root sign and the Alt+V
        # chord never exists on the other side. Ctrl behaves the same way with
        # control characters, and only survives today because those are not
        # printable and already fall through. So while one of those is down,
        # the key's own unshifted character is what Windows needs, read from
        # this Mac's layout so a German Cmd+Z is Ctrl+Z, not Ctrl+Y. Shift and
        # caps lock are deliberately not in that set -- they are meant to
        # change the character, and the receiver reconciles them.
        if (self.modifier_down & CHORD_MODIFIER_KEY_CODES
                or self.quartz.CGEventGetFlags(event) & (
                    self.quartz.kCGEventFlagMaskCommand | self.quartz.kCGEventFlagMaskControl
                    | self.quartz.kCGEventFlagMaskAlternate)):
            base = keyboard_layout.char_for(keycode)
            if base is not None:
                return base
        length, characters = self.quartz.CGEventKeyboardGetUnicodeString(
            event, 16, None, None
        )
        if getattr(self, "remote_caps_lock", None) is not None:
            flags = self._wire_flags(event)
            if flags != self.quartz.CGEventGetFlags(event):
                translated = keyboard_layout.translation_for(keycode, flags)
                if isinstance(translated, str) and len(translated) == 1:
                    return translated
                if length and isinstance(characters, str) and len(characters) == 1:
                    swapped = characters.swapcase()
                    if len(swapped) == 1 and swapped.isprintable():
                        return swapped
        if length and isinstance(characters, str) and len(characters) == 1 and characters.isprintable():
            return characters
        return keyboard_layout.char_for(keycode)


class _GestureEventView:
    """Lazy, defensive adapter from a real AppKit NSEvent to the plain
    `.magnification`/`.deltaX`/`.deltaY`/`.phase` surface GestureTranslator
    expects. Each accessor is only invoked when actually read -- gesture.py
    reads just the one or two fields relevant to the event's own type, so
    this never calls an accessor (e.g. `.magnification()`) that a different
    gesture subtype (e.g. a swipe) may not support. Any exception raised by
    the underlying NSEvent method propagates to the caller, which is exactly
    what GestureTranslator.translate already treats as "no gesture"."""

    def __init__(self, ns_event):
        self._ns_event = ns_event

    @property
    def magnification(self):
        return float(self._ns_event.magnification())

    @property
    def deltaX(self):
        return float(self._ns_event.deltaX())

    @property
    def deltaY(self):
        return float(self._ns_event.deltaY())

    @property
    def phase(self):
        return int(self._ns_event.phase())


def _macos_major():
    """The running macOS major version, which keys the DockControl sign
    table in gestures.py. Falls back to the newest measured version when
    the string cannot be read, which is what the table does anyway."""
    try:
        return int(platform.mac_ver()[0].split(".")[0])
    except (ValueError, IndexError):
        return 26


def _default_gesture_event_converter(cg_event):
    """Convert a raw CGEvent carrying a gesture (magnify/swipe/etc.) into the
    `_GestureEventView` surface GestureTranslator consumes. Returns None if
    AppKit is unavailable or the conversion itself fails -- both treated by
    the caller as "gesture data unreadable; let this one event pass through
    locally" rather than an error. This is unsupported API surface (see
    gestures.py): NSEvent.eventWithCGEvent_ is not documented to accept a
    gesture-type CGEvent at all, only observed to work in practice."""
    if AppKit is None:
        return None
    ns_event = AppKit.NSEvent.eventWithCGEvent_(cg_event)
    if ns_event is None:
        return None
    return _GestureEventView(ns_event)


def _on_main_thread(callback):
    if threading.current_thread() is threading.main_thread():
        return callback()
    completed = threading.Event()
    result = []

    def run():
        try:
            result.append((True, callback()))
        except BaseException as exc:
            result.append((False, exc))
        finally:
            completed.set()

    AppHelper.callAfter(run)
    completed.wait()
    succeeded, value = result[0]
    if not succeeded:
        raise value
    return value


def _default_system_event_converter(cg_event):
    """Read (subtype, data1) off a system-defined CGEvent. Returns None if
    AppKit is unavailable or the event does not carry those fields, which
    the caller treats as "not a media key; pass it through locally"."""
    if AppKit is None:
        return None
    ns_event = AppKit.NSEvent.eventWithCGEvent_(cg_event)
    if ns_event is None:
        return None
    return int(ns_event.subtype()), int(ns_event.data1())


def links_from_store(settings_store, app_version):
    """The book and the identity the links run on, from the settings store; (None, None) when the
    settings cannot be read, so the controller starts from the defaults instead of failing."""
    try:
        settings_store.current()
    except Exception:
        logging.getLogger("Beamer").exception("the links start from the defaults, as the settings could not be read")
        return None, None

    def identity():
        settings = settings_store.current()
        name = (settings.get("name") or socket.gethostname().split(".")[0] or "Mac")[:48]
        return {"id": protocol.read_id(settings["machine_id"]), "name": name, "platform": OWN_PLATFORM, "app": app_version,
                "caps": feature_flags.headless_capabilities(CAPABILITIES), "port": settings["port"]}

    return settings_store.book(), identity


class _MemoryBook(receiver.PeerBook):
    """The peers a controller built from a Config alone has: peers[0] from the flat fields, nothing
    on disk. The app hands in the settings store's book instead; this is what the controller has
    when it is given none, and what keeps `KVMController(cfg)` working for a caller with no store."""

    def __init__(self, cfg):
        self.data = {"schema": 6, "machine_id": protocol.id_text(_random_id()), "peers": [], "zones": []}
        super().__init__(lambda: self.data, self._store)
        self.follow(cfg)

    def _store(self, data):
        self.data = copy.deepcopy(data)

    def follow(self, cfg):
        """Keep peers[0] in step with the flat Config the app still speaks."""
        with self.lock:
            peers = self.data["peers"]
            if not cfg.auth_token:
                peers.clear()
                return
            entry = peers[0] if peers and peers[0].get("token") == cfg.auth_token else None
            if entry is None:
                entry = {
                    "id": "", "name": "", "platform": "windows", "token": cfg.auth_token, "host": "", "port": 0, "hw": "",
                    "send": True, "allow_drive": True, "side": "", "side_set_at": 0, "side_by": "", "paired_with": [],
                    "paired_at": 0, "linked": False, "from_1_4": True,
                }
                peers[:1] = [entry]
            entry.update(host=cfg.host, port=cfg.port, name=cfg.pc_name or entry["name"], hw=cfg.mac_address,
                         send=cfg.send_to_windows, allow_drive=cfg.allow_windows_to_drive)


def _random_id():
    import secrets
    while True:
        data = secrets.token_bytes(protocol.MACHINE_ID_SIZE)
        if any(data):
            return data


class KVMController:
    # Class defaults: the reverse (phone control) state exists before __init__ runs it.
    reverse_responder = None
    _reverse_peers = frozenset()

    @property
    def responder(self):
        return getattr(self, "_responder", None)

    @responder.setter
    def responder(self, server):
        self._responder = server
        if server is not None:
            server._keyboard_sync_provider = lambda: bool(getattr(self.cfg, "keyboard_sync", False))
            server._crossing_resistance_provider = lambda: self.cfg.crossing.get(crossing_resistance.KEY)
            server._screen_landing_provider = lambda: self.cfg.crossing.get(screen_options.LANDING)
            server._cursor_centering_provider = lambda: self.cfg.crossing.get(
                "cursor_centering", return_edge.CURSOR_CENTERING_DEFAULT
            )
            server._centre_pointer_on_leave_provider = lambda: bool(self.cfg.crossing.get(
                "centre_pointer_on_leave", return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT
            ))
            server._shared_pointer_provider = lambda: bool(getattr(self.cfg, "shared_pointer_mode", False))
            callbacks = getattr(server, "_callbacks", None)
            if isinstance(callbacks, dict) and callbacks.get("shared_focus") is None:
                callbacks["shared_focus"] = self._on_responder_shared_focus

    @property
    def jump_recording(self):
        return getattr(self, "_jump_recording", False)

    @jump_recording.setter
    def jump_recording(self, value):
        if bool(value) != getattr(self, "_jump_recording", False):
            if getattr(self, "_trigger_press_claimed", False):
                self._recording_claimed_keys.add(self.trigger_code)
                self._trigger_press_claimed = False
            self.last_trigger_down = 0.0
            self.trigger_suppressed = False
        self._jump_recording = bool(value)

    @property
    def pointer_redirecting(self):
        return self.redirecting and self.owner.sends("mouse")

    @property
    def keyboard_redirecting(self):
        return self.redirecting and self.owner.sends("keyboard")

    @property
    def crossing_paused(self):
        state = getattr(self, "owner", None)
        return state.crossing_paused if state is not None else getattr(self, "_crossing_paused", False)

    @crossing_paused.setter
    def crossing_paused(self, value):
        self._crossing_paused = bool(value)
        if getattr(self, "owner", None) is not None:
            self.owner._crossing_local = bool(value)

    @property
    def crossing_held(self):
        server = getattr(self, "responder", None)
        return (self.crossing_paused or bool(getattr(getattr(self, "owner", None), "crossing_hold_pending", False))
                or server is not None and server.crossing_held)

    @property
    def redirecting(self):
        return self._redirecting

    @redirecting.setter
    def redirecting(self, value):
        old = self._redirecting
        self._redirecting = bool(value)
        if old != self._redirecting:
            self._wake_outbound()
            reset_local = getattr(self, "_reset_local_screens", None)
            if reset_local is not None:
                reset_local()
            esc = getattr(self, "escape_home", None)
            if esc is not None:
                esc.reset()
            self.logger.info("redirecting %s -> %s (thread %s)", old, self._redirecting, threading.current_thread().name)
            if self._redirecting:
                follow = getattr(self, "_follow_caps_lock", None)
                if follow is not None:
                    follow(self.owner.on)
                self._refresh_shake()
                if self._shake_enabled:
                    self.shake.arm(self.clock())
                    with self._shake_presses_lock:
                        self.shake.held(self.clock(), bool(self._shake_presses))
            else:
                translator = getattr(self, "translator", None)
                if translator is not None:
                    translator.remote_caps_lock = None
                self.shake.disarm()
        if not self._redirecting:
            self.pointer.show()
        callback = getattr(self, 'on_status_change', None)
        if old != self._redirecting and callback is not None:
            callback()

    def _follow_caps_lock(self, peer):
        """This Mac's input is on `peer`. A machine that says `caps_case`, as this Mac does, types
        each letter in the case it arrives in, and the letters follow the Caps Lock presses made
        while keyboard input is routed there, starting from this Mac's own lock; macOS never sees
        a press that is sent on, so its own lock would keep every letter in the case it had. To
        any other machine, or when keyboard input stays local, they keep this Mac's own lock."""
        link = self._peers_up.get(peer) if peer else None
        if (link is None or protocol.CAPS_CASE_CAPABILITY not in link.caps
                or not self.owner.sends("keyboard") or getattr(self.cfg, "mouse_only", False)):
            self.translator.remote_caps_lock = None
        elif self.translator.remote_caps_lock is None:
            flags_fn = getattr(self.quartz, "CGEventSourceFlagsState", None)
            flags = flags_fn(self.quartz.kCGEventSourceStateHIDSystemState) if flags_fn is not None else 0
            self.translator.remote_caps_lock = bool(flags & self.quartz.kCGEventFlagMaskAlphaShift)

    def __init__(
        self,
        cfg,
        logger=None,
        quartz=Quartz,
        clock=time.monotonic,
        socket_factory=socket.create_connection,
        clipboard=clipboard_mac,
        gesture_event_converter=_default_gesture_event_converter,
        system_event_converter=_default_system_event_converter,
        dock_event_reader=None,
        macos_major=None,
        desktop_bounds=None,
        book=None,
        identity=None,
        link_factory=ServiceKeyLink,
        hardware=None,
        wifi_check=None,
        audio_service=None,
        audio_approvals_store=None,
        speaker_mute_store=None,
        headless_service=None,
        portal_peek_service=None,
        app_beam_service=None,
        video_service=None,
        awdl_controller=None,
        awdl_marker=None,
        secure_input=None,
    ):
        self.cfg = cfg
        self._secure_input = secure_input or (
            desktop_mac.secure_input_enabled if quartz is Quartz else lambda: False)
        self._secure_input_on = False
        self._secure_input_at = float("-inf")
        self._session_checked_at = float("-inf")
        self.audio_service = audio_service
        self.headless_service = headless_service
        self.portal_peek_service = portal_peek_service
        self.app_beam_service = app_beam_service
        self.video_service = video_service
        from core.screen_view_platform import compose_for
        from core.screen_view_service import ScreenViewService
        source, decoder = compose_for(OWN_PLATFORM)
        self.screen_stream_service = ScreenViewService(source=source, decoder=decoder,
            start_worker=source is not None or decoder is not None)
        self._headless_session_state = None
        if self.audio_service is None and feature_flags.AUDIO_FOLLOW_ENABLED:
            from core.audio_service import AudioService
            self.audio_service = AudioService(platform="macos", wifi_check=wifi_check,
                                              notice=lambda message: self._alert("Beamer", message),
                                              approvals_store=audio_approvals_store,
                                              mute_store=speaker_mute_store)
        frame_clock.set_divisor(effects.frame_divisor(cfg.crossing.get("frame_rate")))
        self.logger = logger or logging.getLogger("Beamer")
        self.quartz = quartz
        self.clock = clock
        self._drag19_trace_until = 0.0
        self._drag19_trace_moves = 0
        self._drag19_annotated_moves = 0
        self._drag19_trace_sample = False
        self._drag19_trace_gate_counts = {}
        self._drag19_pending_owner_request = None
        self._drag19_trace_request_id = 0
        self.socket_factory = socket_factory
        self.clipboard = clipboard
        self.gesture_event_converter = gesture_event_converter
        self.system_event_converter = system_event_converter
        self.dock_event_reader = dock_event_reader or self._default_dock_event_reader
        self.gesture_translator = gestures.GestureTranslator(logger=self.logger)
        self.dock_classifier = gestures.DockSwipeClassifier(
            macos_major=_macos_major() if macos_major is None else macos_major,
            logger=self.logger,
        )
        self._gesture_capture_logged = False
        self._overlay_gesture_capture_logged = False
        # Belt-and-braces cursor pinning (see _warp_cursor_to_pin): on some
        # macOS versions CGAssociateMouseAndMouseCursorPosition(False) is
        # silently ineffective, so the Mac cursor is additionally warped
        # back to this point on every captured mouse move/drag while
        # redirecting. None whenever not redirecting.
        self.cursor_pin_point = None
        self._waiting_for_interior_motion = False
        # Hidden for as long as input is on the other machine. Made before `redirecting`, whose
        # setter shows it: input being local is the one condition under which it is never hidden.
        self.pointer = PointerHider(quartz, logger=self.logger)
        # Hidden once a driver lets go of this Mac, until it moves; a hide of its own, since the
        # window server counts hides and the one above is shown whenever input comes home.
        idle_hider = PointerHider(quartz, logger=self.logger)
        self.idle_pointer = idle_pointer.IdlePointer(
            hide=idle_hider.hide, show=idle_hider.show, position=self._pointer_location, logger=self.logger,
        )
        self._cursor_assoc_status_logged = False
        self._cursor_warp_error_logged = False
        self._redirecting = False
        self.shake = shake.ShakeDetector(shake.STROKE_MAC)
        self.home_hold = shake.HomeHold()
        self._shake_enabled = True
        self._shake_presses = {}
        self._shake_press_seq = 0
        self._shake_presses_lock = threading.Lock()
        self.desk_last_heard = {}
        self.desk_link_times = {}
        self._repair_lock = threading.Lock()
        self._repair_running = False
        self._repair_again = False
        self._repair_disagreement_seen = False
        self.redirecting = False
        # True while another machine is driving this Mac over a link it opened. The tap passes
        # everything through while it is, except this Mac's own trigger key, so the two directions
        # can never both own the keyboard. Set by the app that owns both halves, which also hands
        # in `send_peer_home`: the responder's way of sending its owner back.
        self.receiving = False
        self.driver = None               # the id text of the machine driving this Mac, set by the app
        self.send_peer_home = None
        self._media_forwarded = set()
        # The responder, once WindowsInput has made it: `driven` is how a take it is deciding is
        # seen from here (WIRE.md section 4, "a machine never drives and is driven at once").
        self.responder = None
        self.stop_event = _StopEvent(self._wake_workers)
        self.outbound = queue.Queue(maxsize=OUTBOUND_QUEUE_SIZE)
        self._outbound_resting = False
        self.on_user_alert = None
        self.on_file_receive_consent = None
        # The peer's arrangement (mac_edge, set_at, by), its settings (data, peer id) and its
        # `paired` list (peer id, ids), handed to the app, which owns the settings file.
        self.on_arrangement = None
        self.on_settings = None
        self.on_paired = None
        # What to send a peer the moment its link is up: the app's own messages, of which only the
        # settings state goes on to a peer that keeps it (the arrangement and `paired` are made here).
        self.announce = lambda: []
        self.threads = []
        self.started = False
        self.capture_lock = threading.Lock()
        self._capture_activation_lock = threading.Lock()
        self._capture_permissions_changed = False
        self.capture_thread = None
        self.input_error = None
        self._connection_status = tr("Waiting to connect")
        self.tap_ready = threading.Event()
        self.event_tap = None
        self.tap_source = None
        self.tap_run_loop = None
        self.tap_callback_ref = _EventTapCallback(self._event_tap_callback)
        self._drag19_annotated_tap = None
        self._drag19_annotated_source = None
        self._drag19_annotated_callback_ref = _EventTapCallback(self._drag19_annotated_callback)
        self.translator = QuartzEventTranslator(quartz)
        self._keyboard_sync = keyboard_sync.Outbound(keyboard_layout)
        self._fn_language = fn_language.FnLanguageWatcher(quartz)
        self._sent_names = {}
        self.trigger_code = KEY_NAME_TO_CODE[cfg.trigger_key]
        self._jump_swallowed = set()
        self._recording_keys = set()
        self._recording_claimed_keys = set()
        self._trigger_press_claimed = False
        self.jump_recording = False
        self.last_trigger_down = 0.0
        self.trigger_suppressed = False
        self.redirect_started_at = 0.0
        self._last_tap_event_at = self.clock()
        self._last_tap_event_type = None
        self._last_tap_disabled_reason = None
        self._hid_unseen_since = None
        self._move_reason = None
        self.escape_home = EscapeHome(enabled=bool(getattr(cfg, "escape_home", False)))
        self._escape_home_swallowed = False
        self.on_escape_home = None
        self.ignore_gate = ignored.Gate(cfg.ignored_inputs, mouse_only=cfg.mouse_only or cfg.input_mode == "mouse")
        # Crossing: the engine is pure and runs on the event-tap thread; the
        # desktop bounds come from CoreGraphics (already in the top-left
        # global space CGEventGetLocation uses, so nothing is flipped) and are
        # cached because they are read on every local mouse move. The notch
        # range needs NSScreen, so the app measures it on the main thread and
        # assigns it here. on_crossing is fed (kind, step) off the tap and
        # link threads for haptics and the glow; the app marshals it.
        # A PC whose address changed, after a router restart hands it a new lease, still beacons
        # under its name. With `discovery` set (anything with `pcs()` or `machines()` giving dicts
        # of `name` and `address`), a link down for ten seconds tries the address its peer's name
        # is heard at, and only once that address has passed the authenticated handshake is it
        # saved (by the link, through the book) and `on_host_learned(host)` called for the app.
        self.discovery = None
        self.on_host_learned = None
        self.crossing = crossing.CrossingEngine.from_config(cfg.crossing)
        self.mouse_shortcuts = MouseShortcuts()
        self.local_screens = local_screens_module.LocalScreens(clock=clock)
        self._local_screens_pointer = None
        self._local_screens_monitors = None
        self.desktop_bounds = desktop_bounds or self._default_desktop_bounds
        self.notch_range = None
        self.notch_depth = 0.0
        self.on_crossing = None
        self.on_local_screens = None
        self.local_actions_backend = local_actions_mac.Backend(self)
        self.local_actions = local_actions_module.Runtime(
            self.local_actions_backend, cfg.virtual_desktops, platform="mac", clock=clock,
            ssh_launcher=self._launch_ssh, ssh_notice=self._ssh_notice)
        self._local_action_pointer = None

        self.on_identify_screens = None
        self._crossing_failed = False
        self._crossing_failed_at = 0.0
        self._cursor_read_error_logged = False
        self._bounds_cache = None
        self._bounds_at = 0.0
        self._displays_cache = None
        self._displays_at = 0.0
        # Both hold the pointer methods off while the shortcut keeps working. Paused is the
        # person's own choice from the menu and deliberately not a setting, so a pause nobody
        # remembers cannot survive a restart; full_screen_app is the name of the frontmost app
        # while it is full screen, measured by the app on the main thread like notch_range.
        self.crossing_paused = False
        # The draw-the-crossing overlay holds the edges while it is up, so a pointer swept round them
        # crosses nowhere; it is not crossing_paused, which stays as the person set it.
        self.drawing_hold = False
        self._full_screen_app = None
        self._blocked_push = crossing_gate.BlockedPush()
        # The frontmost app's bundle id, fed once a second with the app holds, for the hold log.
        self.front_app_bundle = None
        self._app_hold_logged = None
        self._foreground_app = None
        # The links: one outbound link per peer with `send` on, and the owner (WIRE.md sections 4
        # and 5) that decides where this Mac's input is. Every call into the owner is made under
        # `_owner_lock`; what a call asks for locally (the pointer, an alert) is done under
        # `_effects_lock`, taken before the owner's is let go so it runs in the order it was decided.
        self._memory = None
        if book is None:
            self._memory = book = _MemoryBook(cfg)
        self.book = book
        self.beam_endpoint = None
        self.on_beam_action = None
        self.beam_feedback_paused = False
        self.beam_capture = BeamMacCapture(clock=clock)
        self.on_beam_capture_result = None
        self.on_beam_status = None
        self._beam_results = queue.Queue(maxsize=16)
        self._beam_route_generation = 0
        self._identity_fn = identity
        self._hardware = hardware        # host: this Mac's hardware address on the interface towards it
        self._wifi_check = wifi_check    # local address: whether it is on Wi-Fi with AWDL active
        self.awdl_controller = (
            awdl_controller if awdl_controller is not None
            else awdl_mac.AwdlController(
                enabled=bool(getattr(cfg, "disable_awdl_while_linked", False)),
                logger=self.logger,
                on_status_change=lambda _snapshot: self._on_awdl_status_change(),
                marker_path=awdl_marker,
            )
        )
        self.link_factory = link_factory
        self.links = {}                  # token: OutboundLink
        self._peers_up = {}              # peer id: link, while its handshake is done
        self._up_names = {}
        self._accepts = {}               # peer id: whether it lets this Mac drive it
        self._reverse_peers = set()
        self._primary_token = None
        self._primary_link = None
        self._stopped_retry = {}         # token: {"attempts": int, "delay": float, "due": float, "timer": Timer | None}
        self._links_lock = threading.RLock()
        self._file_links_lock = threading.RLock()
        self._file_peer_caps = {}
        self._file_known_peers = set()
        self.clipboard_file_paste = clipboard_sync.ClipboardFilePaste(
            self.clipboard,
            allowed=self._clipboard_file_paste_allowed,
            on_populated=self._on_clipboard_files_populated,
        )
        self.file_transfers = FileTransfers(
            self._send_file,
            self.file_settings,
            offered=self._file_offered,
            receive_consent=self._file_receive_consent,
            send_notice=self._file_send_notice,
            clipboard_ready=self._clipboard_file_ready,
            trusted_peer=self._clipboard_paste_trusted,
        )
        # Whoever assigns `cfg` or builds a copy of it from the current one: a link thread learning
        # an address must not put back a settings change the main thread made meanwhile.
        self._cfg_lock = threading.Lock()
        self._owner_lock = threading.RLock()
        self._effects_lock = threading.RLock()
        # A peer whose clipboard is being read, and what was decided for it meanwhile, in order; and
        # the pasteboard's reads and writes, done one at a time in order on a thread of their own.
        self._clip_lock = threading.Lock()
        self._clip_wait = {}
        self._pasteboard_jobs = collections.deque()
        self._pasteboard_busy = False
        self.owner = owner_module.Owner(
            protocol.id_text(self.identity()["id"]),
            clock,
            resistance_px=int(self.crossing.resistance_px),
            share_clipboard=bool(self.clipboard_settings()["send_enabled"]),
            shared_pointer_mode=bool(getattr(cfg, "shared_pointer_mode", False)),
        )
        self.owner.set_input_mode(getattr(cfg, "input_mode", "both"))
        self.display_peers = display_peer_runtime.Runtime("mac", self._display_peer_ready)
        self._display_peer_lock = threading.RLock()
        self._display_peer_viewers = {}
        self._display_peer_confirmed = {}
        self._display_peer_result = {"routes": [], "inactive": {}}
        self._display_peer_engine = crossing.CrossingEngine(ways=[])
        self._display_peer_visit = None
        self._display_peer_recovery = None
        self._display_peer_observed_at = 0.0
        self._display_peer_engine_config = None
        self._display_peer_fullscreen_display = None
        self._headless_runtime = None
        self._headless_viewer_pump_token = None
        self._headless_pending = None
        self._headless_route = None
        self._headless_output = None
        self._headless_crossing_engine = crossing.CrossingEngine(ways=[])
        self._headless_crossing_engine_config = None
        self._headless_topology_key = None
        self._headless_topology_generation = 0
        self._clipboard_stamp = None
        self._clipboard_status = {}
        self._transfer_notices = peerlist.RefusalThrottle()
        self.clipboard_channel = clipboard_sync.ClipboardChannel(
            self._post_clipboard, self._apply_rich_clipboard, allowed=self._rich_clipboard_allowed,
            receive_enabled=lambda: self.clipboard_settings()['receive_enabled'],
            enabled=lambda: self.clipboard_settings()['send_enabled'], progress=self._clipboard_progress)
        self._clipboard_written_stamp = None
        self._paired_ids = ()
        self._go_generation = 0
        self._home_notify = True
        self._home_presses = set()
        self._captured_presses = {}
        self._local_presses = {}
        self._home_releases = set()
        # Presses macOS saw go down at home whose release goes to a peer with a file drag: the
        # release is sent and also left to macOS, or the session keeps the button held.
        self._carried_releases = set()
        self._letting_go = False
        # The machine this Mac's input was last on, which the shortcut goes back to.
        self._last_peer = None
        self._reconnected_setup_peers = set()
        self._missing_media_grant_peers = set()
        self.session_away = False
        self._sync_links()
        self.crossing = self._crossing_engine()

    # The machines, and which one a shortcut or a status means

    def file_settings(self):
        with self.book.lock:
            return dict(self.book._load() or {})

    def clipboard_settings(self):
        settings = self.file_settings()
        return {'send_enabled': settings.get('clipboard_send_enabled', True),
                'receive_enabled': settings.get('clipboard_receive_enabled', True),
                'excluded_apps': settings.get('clipboard_excluded_apps', list(clipboard_sync.DEFAULT_EXCLUSIONS))}

    def set_clipboard_settings(self, **changes):
        if set(changes) - {'send_enabled', 'receive_enabled', 'excluded_apps'}:
            raise ValueError('Unknown clipboard setting')
        if 'excluded_apps' in changes:
            changes['excluded_apps'] = clipboard_sync.validate_exclusions(changes['excluded_apps'])
        if any(type(value) is not bool for key, value in changes.items() if key != 'excluded_apps'):
            raise ValueError('Clipboard switches must be on or off')
        with self.book.lock:
            settings = copy.deepcopy(self.book._load())
            settings.update({'clipboard_' + key: value for key, value in changes.items()})
            self.book._save(settings)
        self.clipboard_settings_changed()
        return self.clipboard_settings()

    def clipboard_settings_changed(self):
        settings = self.clipboard_settings()
        send_enabled = bool(settings['send_enabled'])
        self.clipboard_channel.forget()
        if hasattr(self, "clipboard_file_paste"):
            self.clipboard_file_paste.forget()
        if not send_enabled:
            for link in list(self.links.values()):
                discard = getattr(link, "discard_clipboard", None)
                if callable(discard):
                    discard()
        responder = self.responder
        if responder is not None:
            changed = getattr(responder, "clipboard_settings_changed", None)
            if callable(changed):
                changed()
            else:
                responder.clipboard_channel.forget()
        self._clipboard_progress({'state': 'idle', 'direction': '', 'done': 0, 'total': 0, 'detail': N_('Clipboard settings saved.')})
        with self._owner_lock:
            self.owner.clipboard_settings_changed(send_enabled=send_enabled)

    def _clipboard_progress(self, status):
        if 'peer' in status:
            peer = status['peer']
            name = self._name_of(protocol.id_text(peer) if isinstance(peer, bytes) else peer)
            message = clipboard_sync.send_problem_text(status['detail'], name)
            status = {**status, 'detail': message}
            if self._transfer_notices.allow(message):
                self._alert(core_alpha.titled("Beamer"), message)
        self._clipboard_status = dict(status)

    def clipboard_status(self):
        self.clipboard_channel.status()
        if self.responder is not None:
            self.responder.clipboard_channel.status()
        return dict(self._clipboard_status)

    def _post_clipboard(self, peer, message):
        link = self._peers_up.get(peer)
        return bool(link is not None and link.post(message))

    def _rich_clipboard_allowed(self, peer, token):
        if not self.book.group_payload_allowed(peer, {"type": clipboard_sync.MESSAGE}):
            return False
        if not isinstance(token, tuple) or len(token) != 3:
            return False
        began, stamp, link = token
        return (self.clipboard_settings()['receive_enabled'] and self._peers_up.get(peer) is link
                and self.owner.expects_clipboard(peer, began) and self._clipboard_stamp_now() == stamp)

    def _apply_rich_clipboard(self, peer, bundle, token):
        if not self._rich_clipboard_allowed(peer, token):
            return False
        wrote = False
        for attempt in range(3):
            if attempt:
                time.sleep(0.05)
            if not self._rich_clipboard_allowed(peer, token):
                break
            try:
                wrote = clipboard_sync.apply_bundle(
                    self.clipboard, bundle, expected_stamp=token[1],
                    allowed=lambda: self._rich_clipboard_allowed(peer, token))
            except Exception:
                if attempt == 2:
                    self.logger.warning("failed to apply the received clipboard")
            if wrote:
                break
        if not wrote:
            return False
        with self._owner_lock:
            if (not self.clipboard_settings()['receive_enabled'] or self._peers_up.get(peer) is not token[2]
                    or not self.owner.expects_clipboard(peer, token[0])):
                return False
            self._clipboard_stamp = getattr(self.clipboard, "write_stamp", self._clipboard_stamp_now)()
            self._clipboard_written_stamp = self._clipboard_stamp
            marker = {'type': 'clipboard_bundle', 'bundle': bundle, '_clipboard_stamp': self._clipboard_stamp}
            actions = self.owner.clipboard_arrived(peer, token[0], marker)
            effects = self._execute([action for action in actions if not isinstance(action, owner_module.SetClipboard)])
        self._apply_effects(effects)
        return True

    def _clipboard_paste_trusted(self, peer):
        try:
            text = protocol.peer_id_text(peer)
        except (TypeError, ValueError):
            return False
        if not self.book.group_payload_allowed(text, {"type": "file"}):
            return False
        return any(
            entry.get("id") == text
            and entry.get("in_use", True) is True
            and entry.get("platform") in ("macos", "windows", "linux")
            and (entry.get("send") is True or entry.get("allow_drive") is True)
            for entry in self.book.peers()
        )

    def _clipboard_file_paste_allowed(self, peer):
        return (
            bool(self.clipboard_settings().get("receive_enabled", True))
            and bool(self.file_settings().get("clipboard_file_paste", False))
            and self._clipboard_paste_trusted(peer)
        )

    def _on_clipboard_files_populated(self, _peer, _paths, stamp):
        if stamp is not None:
            with self._owner_lock:
                self._clipboard_stamp = stamp
                self._clipboard_written_stamp = stamp

    def _clipboard_file_ready(self, peer, paths, row):
        return self.clipboard_file_paste.populate(
            peer, paths, row, expected_stamp=self._clipboard_stamp_now()
        )

    def clipboard_files(self, peer, paths):
        if not (self.clipboard_settings()['send_enabled'] and paths):
            return
        peer_text = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        peer_bytes = protocol.read_id(peer) if isinstance(peer, str) else peer
        stamp = self._clipboard_stamp_now()
        if hasattr(self, "clipboard_file_paste") and not self.clipboard_file_paste.should_offer(
            peer_text, paths, stamp=stamp
        ):
            return
        link = self._peers_up.get(peer_text)
        paste_enabled = bool(self.file_settings().get("clipboard_file_paste", False))
        paste_capable = (
            link is not None
            and protocol.CLIPBOARD_FILE_PASTE_CAPABILITY in link.caps
            and protocol.CLIPBOARD_FILE_PASTE_CAPABILITY in getattr(link, "_own_caps", link.caps)
        )
        if paste_enabled and paste_capable:
            self.file_transfers.offer_clipboard(peer_bytes, paths)
        else:
            self.file_transfers.offer(peer_bytes, paths)

    def _send_file(self, peer, message):
        route, caps = self._file_route(peer)
        if route is None or "files_v1" not in caps:
            return False
        # A drag signal rides this channel in either transfer mode; only v2 control frames need files_v2.
        if (protocol.read_file(message, max_frame_bytes=protocol.FILE_FRAME_BYTES) is None
                and protocol.read_file_drag(message) is None and "files_v2" not in caps):
            return False
        kind, channel = route
        return bool(channel.post(message) if kind == "outbound" else channel.send(peer, message))

    def _desktop_peer(self, peer, *, receiving=False):
        try:
            text = protocol.peer_id_text(peer)
        except (TypeError, ValueError):
            return None
        return next((entry for entry in self.book.peers()
                     if entry.get("id") == text and entry.get("in_use", True) is True
                     and entry.get("port", 0) != 0
                     and entry.get("platform") in ("macos", "windows", "linux")
                     and entry.get("allow_drive" if receiving else "send") is True), None)

    def send_desktop_action(self, peer, action, desktop=None):
        if (not feature_flags.BEAM_ENABLED or "desktop_actions_v1" not in CAPABILITIES
                or self._desktop_peer(peer) is None):
            return False
        try:
            message = protocol.desktop_action_msg(action, desktop)
        except ValueError:
            return False
        text = protocol.peer_id_text(peer)
        link = self._peers_up.get(text)
        if link is not None and link.live() and "desktop_actions_v1" in link.caps:
            return bool(link.post(message))
        responder = self.responder
        if responder is not None and "desktop_actions_v1" in (responder.caps_of(protocol.read_id(text)) or ()):
            return bool(responder.send(protocol.read_id(text), message))
        return False

    def receive_desktop_action(self, peer, message, source=None):
        read = protocol.read_desktop_action(message)
        if read is None:
            return False
        try:
            text = protocol.peer_id_text(peer)
        except (TypeError, ValueError):
            return False

        def session():
            if source is not None:
                return source.desktop_action_session() if self._peers_up.get(text) is source else None
            responder = self.responder
            return responder.desktop_action_session(protocol.read_id(text)) if responder is not None else None

        original = session()

        def allowed():
            endpoint = self.beam_endpoint
            if endpoint is not None and endpoint.runtime is not None and endpoint.runtime.input_fenced:
                return False
            if (not feature_flags.BEAM_ENABLED or "desktop_actions_v1" not in CAPABILITIES
                    or self._desktop_peer(text, receiving=True) is None):
                return False
            return original is not None and session() is original

        return bool(allowed() and self.local_actions.command(read["action"], read.get("desktop"),
                                                              allowed=allowed))

    def _file_route(self, peer):
        """One negotiated channel owns a transfer; never combine caps or redirect a queued frame."""
        text = protocol.id_text(peer)
        try:
            entry = next((entry for entry in self.book.peers()
                          if entry.get("id") == text and entry.get("in_use", True)), None)
            if entry is None or (entry.get("group_id") and not self.book.group_payload_allowed(peer, {"type": protocol.MSG_FILE})):
                return None, frozenset()
        except (AttributeError, TypeError):
            return None, frozenset()
        link = self._peers_up.get(text)
        if link is not None and link.live() and "files_v1" in link.caps:
            return ("outbound", link), frozenset(link.caps)
        responder = self.responder
        caps = frozenset(responder.caps_of(peer) or ()) if responder is not None else frozenset()
        if responder is not None and "files_v1" in caps:
            return ("responder", responder), caps
        return None, frozenset()

    def file_channel_caps(self, peer):
        return self._file_route(peer)[1]

    def file_link_changed(self, peer, up):
        self._refresh_file_peer(peer)

    def _refresh_file_peer(self, peer):
        if not peer:
            return
        with self._file_links_lock:
            _route, caps = self._file_route(peer)
            before = self._file_peer_caps.get(peer)
            if "files_v1" in caps:
                frozen = frozenset(caps)
                self._file_peer_caps[peer] = frozen
                if before != frozen:
                    self.logger.info("File channel capabilities: %s", ", ".join(sorted(frozen)))
                    self.file_transfers.peer_up(peer, frozen)
            elif before is not None:
                self._file_peer_caps.pop(peer, None)
                self.file_transfers.peer_down(peer)
                if getattr(self, "file_drag", None) is not None:
                    self.file_drag.service.peer_down(peer)

    def file_peers(self):
        with self._file_links_lock:
            supported = tuple(self._file_peer_caps)
        return [(peer, self._name_of(protocol.id_text(peer))) for peer in supported]

    def files_settings_changed(self):
        self.file_transfers.settings_changed()

    def audio_settings_changed(self):
        if self.audio_service is None:
            return
        settings = self.book._load() or {}
        peers = []
        for entry in settings.get("peers", []):
            peer = protocol.read_id(entry.get("id"))
            route, caps = self._file_route(peer) if peer is not None else (None, ())
            peers.append(dict(entry, connected=route is not None, caps=caps))
        setup = getattr(self, "paired_setup", None)
        self.audio_service.configure(settings.get("audio_follow"), peers, own_id=settings.get("machine_id"),
                                     setup=setup.queue if setup else None,
                                     hide_addresses=settings.get("hide_addresses", False))

    def _crossing_engine(self):
        """This Mac's zones for every machine it sends to (WIRE.md section 8), keeping the arrival grace
        of the engine it replaces: a link up or a save just after a landing must not end it."""
        engine = self._fresh_crossing_engine()
        previous = getattr(self, "crossing", None)
        if isinstance(previous, crossing.CrossingEngine):
            engine.keep_grace(previous)
        return engine

    def _crossing_holds(self):
        reader = getattr(self.book, "_read_only", None)
        settings = reader() if callable(reader) else {}
        if (not isinstance(settings, dict)
                or not isinstance(settings.get("crossing_desk"), dict)
                or not isinstance(settings.get("crossing_own"), dict)
                or not settings.get("machine_id")):
            return []
        try:
            doc = desk_zones.runtime_document(profiles.effective_zone_document(settings), settings)
            return desk_zones.held_regions(doc, settings["machine_id"])
        except Exception:
            return []

    def _fresh_crossing_engine(self):
        """A controller made from a Config alone has the flat crossing settings for its one machine."""
        if self._memory is not None:
            if not self.cfg.send_to_windows:
                self.local_actions_backend.reserved_ways = []
                return crossing.CrossingEngine(resistance_px=self.cfg.crossing["resistance_px"],
                                               block_while_dragging=self.cfg.crossing["block_while_dragging"], ways=[])
            engine = crossing.CrossingEngine.from_config(self.cfg.crossing)
            self.local_actions_backend.reserved_ways = engine.ways
            return engine
        all_peers = self.reverse_crossing_settings({"peers": self.book.peers()})["peers"]
        zones = self.book.zones()
        holds = self._crossing_holds()
        self.local_actions_backend.reserved_ways = crossing.CrossingEngine.from_zones(
            self.cfg.crossing, zones, all_peers, holds=holds).ways
        peers = [entry for entry in all_peers
                 if entry.get("in_use", True) is True and entry.get("send") is True]
        return crossing.CrossingEngine.from_zones(self.cfg.crossing, zones, peers, holds=holds)

    def zones_changed(self):
        """A machine's side or zones changed in the settings: the engine is built again from them."""
        self.crossing = self._crossing_engine()
        if hasattr(self, "display_peers"):
            self.refresh_display_peers()
        self._refresh_shake()

    def _display_peer_settings(self):
        if not feature_flags.VM_DISPLAY_ENABLED:
            return {}
        # A new document over the saved one, copying only the layout entry given this Mac's real
        # displays: every reader below only reads it, and a whole deepcopy here twice a second was
        # the largest single cost of an idle Mac with the settings open.
        with self.book.lock:
            settings = dict(self.book._load() or {})
        own = settings.get("machine_id")
        screens = self._current_displays() or ()
        actual = {str(index): dict(x=round(left), y=round(top), w=round(right - left), h=round(bottom - top))
                  for index, (left, top, right, bottom) in enumerate(screens)}
        layout = settings.get("layout", {})
        if own in layout:
            settings["layout"] = {**layout, own: {**layout[own], "displays": actual}}
        return settings

    def _display_peer_ready(self, peer):
        link = self._peers_up.get(peer)
        return bool(link is not None and link.live() and not getattr(link, "peer_locked", False)
                    and {"display_peer_v1", "displays"} <= set(link.caps)
                    and {"display_peer_v1", "displays"} <= set(getattr(link, "_own_caps", ()))
                    and self._ready(peer) and self._crossing_ready(peer)
                    and self.input_ready and not self.receiving
                    and getattr(self.cfg, "input_mode", "both") == "both"
                    and not self.cfg.ignored_inputs)

    def refresh_display_peers(self, observe=False):
        with self._display_peer_lock:
            settings = self._display_peer_settings()
            own_screens = settings.get("layout", {}).get(settings.get("machine_id"), {}).get("displays", {})
            if observe:
                self._display_peer_viewers = display_peer_mac.observe(self.quartz, own_screens)
                self._display_peer_observed_at = self.clock()
            for display, viewer in list(self._display_peer_confirmed.items()):
                if self._display_peer_viewers.get(display) != viewer:
                    self._display_peer_confirmed.pop(display, None)
                    self.display_peers.deactivate(display)
            result = self.display_peers.refresh(settings, paused=self.crossing_held and not self.redirecting)
            for display in set(self._display_peer_confirmed) & set(result["inactive"]):
                self._display_peer_confirmed.pop(display, None)
                self.display_peers.deactivate(display)
            engine_config = (self.cfg.crossing["resistance_px"],
                             self.cfg.crossing["block_while_dragging"])
            if result["routes"] != self._display_peer_result["routes"] or engine_config != self._display_peer_engine_config:
                previous = self._display_peer_engine
                zones = [route["zone"] for route in result["routes"]]
                self._display_peer_engine = crossing.CrossingEngine.from_zones(
                    self.cfg.crossing, zones, settings.get("peers", []))
                self._display_peer_engine.keep_grace(previous)
                self._display_peer_engine_config = engine_config
            self._display_peer_result = result
            visit = self._display_peer_visit
            if visit is not None and visit not in result["routes"]:
                self._return_local()
            return copy.deepcopy(result)

    def activate_display_peer(self, display):
        if not feature_flags.VM_DISPLAY_ENABLED:
            return False
        """The UI confirms scaling and capture policy for the current fullscreen viewer only."""
        with self._display_peer_lock:
            self.refresh_display_peers(observe=True)
            viewer = self._display_peer_viewers.get(display)
            if viewer is None or self.crossing_held:
                return False
            if not self.display_peers.activate(self._display_peer_settings(), display):
                return False
            self._display_peer_confirmed[display] = viewer
            self.refresh_display_peers()
            changed = getattr(self, "on_display_peer_changed", None)
            if changed is not None:
                changed()
            return True

    def deactivate_display_peer(self, display=None):
        with self._display_peer_lock:
            if display is None:
                self._display_peer_confirmed.clear()
            else:
                self._display_peer_confirmed.pop(display, None)
            self.display_peers.deactivate(display)
            if self._display_peer_visit is not None and (
                    display is None or self._display_peer_visit["host_display"] == display):
                self._return_local()
            self._display_peer_engine.reset()
            self.refresh_display_peers()

    def install_headless_viewer(self, runtime, *, route=None, offer=None, reciprocal_accepted=False):
        """Install one explicitly authorised headless route; peer offers alone never arm it."""
        if not feature_flags.HEADLESS_ENABLED:
            return False
        if runtime is None or not callable(getattr(runtime, "begin", None)):
            return False
        if (route is None) != (offer is None):
            return False
        with self._display_peer_lock:
            if self._headless_runtime is not None:
                return False
            self._headless_runtime = runtime
            self._wake_outbound()
            if route is not None:
                if not isinstance(route, dict) or not isinstance(offer, dict) or reciprocal_accepted is not True:
                    self._headless_runtime = None
                    return False
                self._headless_pending = {
                    "runtime": runtime, "route": copy.deepcopy(route), "offer": copy.deepcopy(offer),
                    "reciprocal_accepted": reciprocal_accepted,
                }
                self.refresh_display_peers()
            return True

    def install_phone_video_source(self, source, *, indicator):
        """Native qualification owner supplies a visible, synchronous sharing indicator."""
        if (not feature_flags.PHONE_VIDEO_ENABLED or getattr(self, 'video_service', None) is not None
                or not callable(indicator) or getattr(source, 'supported', source.available()) is not True):
            return False
        from core.video_source_service import VideoSourceService
        runtime = getattr(getattr(self, 'beam_endpoint', None), 'runtime', None)
        if runtime is None:
            return False
        service = VideoSourceService(source,
            local_approval=lambda serial: not self.receiving and not self.redirecting
                and not self.owner.away and runtime.local_approval(serial),
            safe=lambda: not self.stop_event.is_set(), indicator=indicator, clock=self.clock,
            background=True, available=lambda: not self.screen_stream_service.busy(),
            lock=self.screen_stream_service.lock)
        self.video_service = service
        responder = getattr(self, 'responder', None)
        if responder is not None:
            responder._video_service = service
        return True

    def create_headless_viewer_runtime(self, media_session, channel, *, sock=None, service_key=None,
                                       dispatch=None, restore=None):
        """Create the disabled-by-default Mac adapter for an already admitted headless link."""
        if not feature_flags.HEADLESS_ENABLED:
            return None
        from core.headless_runtime import ViewerRuntime
        from headless_viewer import HeadlessViewer

        if sock is None and service_key is not None:
            service = self.headless_service
            socket_for = getattr(service, "socket_for", None)
            if not callable(socket_for):
                raise ValueError("headless service does not expose the accepted media socket")
            sock = socket_for(service_key, False)
        return ViewerRuntime(
            self.owner, media_session, channel,
            HeadlessViewer(release_input=input_injector_mac.release_all),
            dispatch=dispatch or self._headless_dispatch,
            restore=restore or self._restore_headless_lease,
            clock=self.clock, sock=sock,
            schedule_native=lambda callback: AppHelper.callAfter(callback),
        )

    def install_headless_session(self, config, grants, allow_create=False):
        """Opt in one locally configured headless role; normal startup stays capability-free."""
        if not feature_flags.HEADLESS_ENABLED:
            return False
        from core import headless_media, headless_runtime, protocol

        fields = {"role", "peer_id", "mode", "source_display", "side", "contact_span", "target_span"}
        if (not isinstance(config, dict) or set(config) != fields
                or config.get("role") not in ("source", "viewer")
                or type(allow_create) is not bool or self.headless_service is not None
                or not callable(getattr(grants, "permits", None))
                or not callable(getattr(grants, "authorise", None))):
            return False
        peer_id = protocol.read_id(config.get("peer_id"))
        if peer_id is None or not isinstance(config.get("source_display"), str):
            return False
        try:
            mode = headless_media.validate_mode(config.get("mode"))
        except (TypeError, ValueError):
            return False
        if (not config["source_display"].isascii() or not 1 <= len(config["source_display"]) <= 64
                or config["side"] not in ("left", "right", "top", "bottom") or not self.input_ready):
            return False

        source_factory = viewer_factory = route_factory = None
        if config["role"] == "source":
            if not callable(getattr(grants, "revoke", None)):
                return False
            source_factory = self._headless_source_factory(grants, allow_create)
        else:
            viewer_factory = lambda media, channel, sock: self.create_headless_viewer_runtime(
                media, channel, sock=sock)
            route_factory = lambda offer: self._headless_route_for_offer(config, mode, offer)
        try:
            coordinator = headless_runtime.SessionCoordinator(
                self.identity()["caps"] + [headless_media.CAPABILITY], role=config["role"],
                peer_id=protocol.id_text(peer_id), mode=mode, source_factory=source_factory,
                viewer_factory=viewer_factory, install_viewer=self.install_headless_viewer,
                route_factory=route_factory, local_context=self._headless_local_context,
                on_source_unsafe=self._headless_source_unsafe,
                schedule=lambda callback: AppHelper.callAfter(callback), clock=self.clock,
            )
        except (TypeError, ValueError, OSError, RuntimeError):
            self.logger.exception("Could not install the locally configured headless session")
            return False
        self.headless_service = coordinator
        self._wake_outbound()
        with self._links_lock:
            for link in self.links.values():
                link._headless_service = coordinator
                if (link.live() and callable(getattr(link, "_headless_allowed", None))
                        and link._headless_allowed()):
                    try:
                        sock = link._sock
                        coordinator.attach(link, link._session, link.peer_id,
                                           sock.getpeername()[0], link._caps, link.post)
                    except (AttributeError, OSError, ValueError):
                        self.logger.exception("Could not attach the opted-in headless service to an authenticated link")
        responder = getattr(self, "responder", None)
        if responder is not None:
            responder._headless_service = coordinator
            required = {"headless_display_v1", "display_peer_v1", "displays"}
            with responder._lock:
                authenticated = list(responder._links.values())
            for link in authenticated:
                if required <= set(link.caps) and required <= set(link.own_caps):
                    try:
                        coordinator.attach(link, link.session, protocol.id_text(link.peer_id),
                                           link.sock.getpeername()[0], link.caps, link.post)
                    except (AttributeError, OSError, ValueError):
                        self.logger.exception("Could not attach the opted-in headless responder to an authenticated link")
        if self.started:
            self._sync_links()
        if config["role"] == "viewer":
            self._start_headless_viewer_pump(coordinator)
        return True

    def _start_headless_viewer_pump(self, coordinator):
        token = object()
        self._headless_viewer_pump_token = token

        def tick():
            if (self._headless_viewer_pump_token is not token
                    or self.headless_service is not coordinator or self.stop_event.is_set()):
                return
            try:
                coordinator.tick()
            except Exception:
                self.logger.exception("The opted-in headless viewer tick failed")
            if (self._headless_viewer_pump_token is token
                    and self.headless_service is coordinator and not self.stop_event.is_set()):
                try:
                    AppHelper.callLater(1 / 120, tick)
                except Exception:
                    self._headless_viewer_pump_token = None
                    self.logger.exception("Could not reschedule the opted-in headless viewer tick")

        try:
            AppHelper.callLater(1 / 120, tick)
        except Exception:
            self._headless_viewer_pump_token = None
            self.logger.exception("Could not schedule the opted-in headless viewer tick")

    def _headless_source_unsafe(self):
        responder = getattr(self, "responder", None)
        if responder is not None:
            responder.rearm()

    @staticmethod
    def _headless_source_factory(grants, allow_create):
        from pathlib import Path
        from core.headless_source import CtypesMacAdapter, HeadlessSource

        def source_factory():
            resources = Path(os.path.realpath(sys.executable)).parent.parent / "Resources" / "headless-source"
            library, query = resources / "libheadless-source.dylib", resources / "headless-mode-query"
            if not library.is_file() or not query.is_file():
                override = os.environ.get("BEAMER_HEADLESS_SOURCE_LIBRARY")
                if not override or not os.path.isabs(override):
                    raise RuntimeError("headless source runtime resources are unavailable")
                library = Path(override)
                query = library.parent / "headless-mode-query"
            native = CtypesMacAdapter(library, mode_query_executable=query, allow_create=allow_create)
            return HeadlessSource(grants, native)

        source_factory.allow_create = allow_create
        return source_factory

    def _headless_local_context(self):
        if self._headless_session_state is None:
            from headless_session_state import MacHeadlessSessionState

            self._headless_session_state = MacHeadlessSessionState(
                on_locked=self._headless_session_lock_event)
            self._headless_session_state.start()
        return self._headless_session_state.context(paused=self.crossing_held and not (self.redirecting or self.receiving))

    def _headless_session_lock_event(self, reason):
        import input_injector_mac

        try:
            input_injector_mac.release_all()
        finally:
            service = self.headless_service
            if service is not None:
                try:
                    service.suspend()
                except Exception:
                    self.logger.exception("Could not stop headless media after the local session locked")
            AppHelper.callAfter(self._headless_emergency, reason)

    def _headless_route_for_offer(self, config, mode, offer):
        from core import headless_routes

        try:
            configured_peer = protocol.read_id(config["peer_id"])
            offered_peer = bytes.fromhex(offer.get("source")) if isinstance(offer, dict) else None
        except (KeyError, TypeError, ValueError):
            return None
        if (not isinstance(offer, dict) or offer.get("mode") != mode
                or offered_peer != configured_peer):
            return None
        try:
            displays = {}
            safe_source_bounds = None
            for index, display_id in enumerate(desktop_mac.display_ids(self.quartz)):
                rect = self.quartz.CGDisplayBounds(display_id)
                values = (rect.origin.x, rect.origin.y, rect.size.width, rect.size.height)
                if any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) or int(value) != value for value in values):
                    return None
                x, y, width, height = (int(value) for value in values)
                if str(index) == config["source_display"]:
                    safe = self._headless_safe_area_bounds(display_id, (x, y, width, height))
                    if safe is None:
                        return None
                    x, y, width, height = safe
                    safe_source_bounds = safe
                displays[str(index)] = {"x": x, "y": y, "w": width, "h": height}
            if config["source_display"] not in displays:
                return None
            result = headless_routes.compile_route(
                displays=displays, machine_id=protocol.id_text(self.identity()["id"]),
                peer=config["peer_id"], source_display=config["source_display"],
                output_display=offer["display"], side=config["side"],
                contact_span=config["contact_span"], target_span=config["target_span"],
                live=self._headless_crossing_ready(config["peer_id"]), authorised=True,
                paused=self.crossing_held and not self.redirecting,
            )
            route = result["route"]
            if route is not None and safe_source_bounds is not None:
                route["overlay_lease"]["safe_bounds"] = safe_source_bounds
            return route
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _headless_safe_area_bounds(display_id, display_bounds):
        result = KVMController._headless_safe_area_info(display_id, display_bounds)
        return None if result is None else result[0]

    @staticmethod
    def _headless_safe_area_info(display_id, display_bounds):
        from AppKit import NSScreen

        screen = next((candidate for candidate in NSScreen.screens()
                       if int(candidate.deviceDescription().get("NSScreenNumber", -1)) == display_id), None)
        if screen is None:
            return None
        frame = screen.frame()
        frame_values = (frame.origin.x, frame.origin.y, frame.size.width, frame.size.height)
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or int(value) != value for value in frame_values):
            return None
        frame_values = tuple(int(value) for value in frame_values)
        if frame_values[2:] != display_bounds[2:]:
            return None
        safe_area = getattr(screen, "safeAreaInsets", None)
        insets = safe_area() if callable(safe_area) else types.SimpleNamespace(top=0, left=0, bottom=0, right=0)
        edges = (insets.top, insets.left, insets.bottom, insets.right)
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or int(value) != value or value < 0 for value in edges):
            return None
        top, left, bottom, right = (int(value) for value in edges)
        x, y, width, height = display_bounds
        if left + right >= width or top + bottom >= height:
            return None
        safe_bounds = (x + left, y + top, width - left - right, height - top - bottom)
        return safe_bounds, (top, left, bottom, right)

    def _headless_crossing_ready(self, peer):
        pending = self._headless_pending
        route = pending["route"] if pending is not None else self._headless_route
        if not isinstance(route, dict) or route.get("zone", {}).get("peer") != peer:
            return self._display_peer_ready(peer)
        link = self._peers_up.get(peer)
        return bool(link is not None and link.live() and not getattr(link, "peer_locked", False)
                    and {"headless_display_v1", "display_peer_v1", "displays"} <= set(link.caps)
                    and {"headless_display_v1", "display_peer_v1", "displays"}
                    <= set(getattr(link, "_own_caps", ()))
                    and self._ready(peer) and self._crossing_ready(peer)
                    and self.input_ready and not self.receiving
                    and getattr(self.cfg, "input_mode", "both") == "both"
                    and not self.cfg.ignored_inputs)

    def _headless_route_step(self, route, x, y, dx, dy, now=None):
        """Feed one private crossing engine using only the viewer's exact safe viewport."""
        try:
            zone = route["zone"]
            safe_bounds = route["overlay_lease"]["safe_bounds"]
            if (not isinstance(safe_bounds, (tuple, list)) or len(safe_bounds) != 4
                    or any(type(value) is not int for value in safe_bounds)):
                return None
            left, top, width, height = safe_bounds
            if width <= 0 or height <= 0:
                return None
            index = int(zone["display"])
            if str(index) != zone["display"]:
                return None
            physical = self._current_displays() or ()
            if not 0 <= index < len(physical):
                return None
            source = physical[index]
            if any(not math.isfinite(value) for value in source):
                return None
            source_left, source_top, source_right, source_bottom = source
            safe_display = (left, top, left + width, top + height)
            if (left < source_left or top < source_top or safe_display[2] > source_right
                    or safe_display[3] > source_bottom):
                return None
            displays = list(physical)
            displays[index] = safe_display
            bounds = (min(rect[0] for rect in displays), min(rect[1] for rect in displays),
                      max(rect[2] for rect in displays), max(rect[3] for rect in displays))
            peer = zone["peer"]
            signature = (repr(zone), tuple(safe_bounds), self.cfg.crossing["resistance_px"],
                         self.cfg.crossing["block_while_dragging"])
            if signature != self._headless_crossing_engine_config:
                previous = self._headless_crossing_engine
                self._headless_crossing_engine = crossing.CrossingEngine.from_zones(
                    self.cfg.crossing, [zone], [{"id": peer, "side": zone["side"]}])
                self._headless_crossing_engine.keep_grace(previous)
                self._headless_crossing_engine_config = signature
            previous = (x - dx, y - dy)
            inside = lambda point: (safe_display[0] <= point[0] < safe_display[2]
                                    and safe_display[1] <= point[1] < safe_display[3])
            if not inside((x, y)) and not inside(previous):
                self._headless_crossing_engine.reset()
                return None
            engine = self._headless_crossing_engine
            step = engine.feed(x, y, dx, dy, bounds, self.clock() if now is None else now,
                               dragging=False, displays=displays,
                               ready=self._headless_crossing_ready)
            pin = step.pin or engine._seam_pin
            if pin is not None:
                step = dataclasses.replace(step, pin=engine._pin_point(*pin, safe_display))
            if not (step.crossed or step.hold or step.pressure > 0):
                return None
            return engine, step, safe_display, displays
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return None

    def _headless_output_descriptor(self, display):
        """Bind an enumerated departure display to its actual CoreGraphics output identity."""
        try:
            ids = tuple(int(value) for value in desktop_mac.display_ids(self.quartz))
            index = int(display)
            if str(index) != str(display) or not 0 <= index < len(ids):
                return None
            display_id = ids[index]
            if not display_id or not self.quartz.CGDisplayIsActive(display_id):
                return None
            width = int(self.quartz.CGDisplayPixelsWide(display_id))
            height = int(self.quartz.CGDisplayPixelsHigh(display_id))
            bounds = self.quartz.CGDisplayBounds(display_id)
            topology = []
            for item in ids:
                rect = self.quartz.CGDisplayBounds(item)
                rect_values = (rect.origin.x, rect.origin.y, rect.size.width, rect.size.height)
                if any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) or int(value) != value for value in rect_values):
                    return None
                safe_info = self._headless_safe_area_info(item, tuple(int(value) for value in rect_values))
                if safe_info is None:
                    return None
                safe_bounds, safe_insets = safe_info
                topology.append((item, int(self.quartz.CGDisplayPixelsWide(item)),
                                 int(self.quartz.CGDisplayPixelsHigh(item)), rect.origin.x,
                                 rect.origin.y, rect.size.width, rect.size.height,
                                 safe_bounds, safe_insets))
            key = tuple(topology)
            selected_safe_info = self._headless_safe_area_info(
                display_id, (int(bounds.origin.x), int(bounds.origin.y),
                             int(bounds.size.width), int(bounds.size.height)))
            if selected_safe_info is None:
                return None
            safe_bounds, safe_insets = selected_safe_info
        except Exception:
            return None
        if width <= 0 or height <= 0:
            return None
        if key != self._headless_topology_key:
            self._headless_topology_key = key
            self._headless_topology_generation += 1
        return {
            "display_id": display_id, "width": width, "height": height,
            "generation": self._headless_topology_generation,
            "safe_bounds": safe_bounds, "safe_area_insets": safe_insets,
            "bounds": (float(bounds.origin.x), float(bounds.origin.y),
                       float(bounds.size.width), float(bounds.size.height)),
        }

    def _begin_headless(self, route, edge_offset, pin):
        pending = self._headless_pending
        if pending is None or route != pending["route"]:
            return False
        lease_info = route.get("overlay_lease", {})
        display = lease_info.get("viewer_output")
        output = self._headless_output_descriptor(display)
        if output is None:
            self._headless_emergency("output_unavailable")
            return False
        expected_safe = lease_info.get("safe_bounds")
        if (not isinstance(expected_safe, (tuple, list))
                or tuple(expected_safe) != tuple(output.get("safe_bounds", ()))):
            self._headless_emergency("safe_area_changed")
            return False
        lease = {
            "cursor": tuple(pin) if pin is not None else None,
            "departure_display": display,
            "output": copy.deepcopy(output),
            "overlay_lease": copy.deepcopy(lease_info),
        }
        try:
            started = pending["runtime"].begin(
                route, pending["offer"], lease=lease, edge_offset=edge_offset,
                reciprocal_accepted=pending["reciprocal_accepted"], output=output)
        except Exception:
            self._headless_emergency("prepare_failed")
            return False
        if started is not True:
            self._headless_emergency("prepare_failed")
            return False
        self._headless_route = copy.deepcopy(route)
        self._headless_output = copy.deepcopy(output)
        self._headless_pending = None
        return True

    def _headless_dispatch(self, actions):
        self._step(lambda _owner: actions)

    def _restore_headless_lease(self, lease):
        if isinstance(lease, dict) and lease.get("cursor") is not None:
            self._warp_cursor_to(tuple(lease["cursor"]))
        self._headless_runtime = None
        self._headless_pending = None
        self._headless_route = None
        self._headless_output = None
        self._display_peer_engine.reset()
        self.refresh_display_peers()

    def _headless_emergency(self, reason, peer=None):
        runtime = self._headless_runtime
        pending = self._headless_pending
        route = pending.get("route") if pending is not None else self._headless_route
        peer_id = route.get("zone", {}).get("peer") if isinstance(route, dict) else None
        if peer is not None and peer_id not in (None, peer):
            return False
        if runtime is None:
            return False
        self._headless_pending = None
        try:
            runtime.emergency(reason)
        except Exception:
            self.logger.exception("headless viewer emergency release failed")
        service = self.headless_service
        if service is not None:
            try:
                service.suspend()
            except (AttributeError, RuntimeError):
                self.logger.exception("Could not suspend the opted-in headless session")
        self._headless_runtime = None
        self._headless_route = None
        self._headless_output = None
        self._headless_crossing_engine.reset()
        self._headless_crossing_engine_config = None
        return True

    def _handle_display_peer_mouse(self, event_type, event):
        if self.redirecting or self.receiving:
            return False
        with self.book.lock:
            if (not self.book._load().get("display_peers")
                    and self._headless_pending is None and self._headless_route is None):
                return False
        result = self.refresh_display_peers()
        if not result["routes"] and self._headless_pending is None and self._headless_route is None:
            return False
        quartz = self.quartz
        x, y = quartz.CGEventGetLocation(event)
        dx = quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaX)
        dy = quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaY)
        headless = (self._headless_pending or {}).get("route") or self._headless_route
        headless_step = (self._headless_route_step(headless, x, y, dx, dy)
                         if isinstance(headless, dict) else None)
        if headless_step is not None:
            engine, step, _safe_display, screens = headless_step
        else:
            engine = self._display_peer_engine
            screens = self._current_displays()
            step = engine.feed(x, y, dx, dy, self._current_desktop_bounds(), self.clock(),
                               dragging=False, displays=screens, ready=self._headless_crossing_ready)
        if not (step.crossed or step.hold or step.pressure > 0):
            return False
        self.local_screens.reset()
        self.local_actions.cancel()
        self.crossing.reset()
        # Every reserved seam clamps even the first low-pressure delta. It must never reach
        # the viewer while pressure, drag blocking or full-screen hold postpones ownership.
        selected = engine._selected_way
        route = next((route for route in result["routes"]
                      if route["zone"]["peer"] == step.peer
                      and route["zone"]["target_display"] == step.display
                      and route["zone"]["display"] == step.source_display
                      and route["zone"]["side"] == step.mac_edge), None) if step.crossed else None
        if step.crossed and route is None:
            candidate = (self._headless_pending or {}).get("route") or self._headless_route
            if (isinstance(candidate, dict) and candidate.get("zone", {}).get("peer") == step.peer
                    and candidate["zone"].get("target_display") == step.display
                    and candidate["zone"].get("display") == step.source_display
                    and candidate["zone"].get("side") == step.mac_edge):
                route = candidate
        pin = step.pin or engine._seam_pin
        if pin is None and selected is not None:
            screens = screens or ()
            source = screens[int(selected.display)]
            pin = engine._pin_point(x, y, source)
        if pin is not None:
            self._warp_cursor_to(pin)
        elif step.crossed:
            self.deactivate_display_peer(route["host_display"] if route is not None else None)
            return True
        source_display = step.source_display if step.crossed else selected.display if selected else None
        app_hold = self.app_hold()
        fullscreen_hold = (app_hold is not None and (
            self._display_peer_fullscreen_display is None or self._display_peer_fullscreen_display == source_display))
        if fullscreen_hold:
            self._log_app_hold(app_hold)
        if (fullscreen_hold or self._home_presses or (self.cfg.crossing.get("block_while_dragging", True)
                and event_type != quartz.kCGEventMouseMoved)):
            engine.reset()
            return True
        if step.crossed and route is not None:
            if self._headless_pending is not None and route == self._headless_pending["route"]:
                if not self._begin_headless(route, step.offset, pin):
                    self._alert("Beamer", crossing_gate.explanation("viewer", self._name_of(route["zone"]["peer"])))
                    engine.reset()
                else:
                    self._notify_crossing("cross", step)
                return True
            if self._headless_route is not None and route == self._headless_route:
                runtime = self._headless_runtime
                if runtime is None:
                    self._headless_emergency("runtime_missing")
                else:
                    runtime.close("return")
                self._notify_crossing("cross", step)
                return True
            with self._display_peer_lock:
                self.refresh_display_peers(observe=True)
                return_zone = self.display_peers.begin(route)
                if return_zone is None or not self._display_peer_ready(route["zone"]["peer"]):
                    self._alert("Beamer", crossing_gate.explanation("display", self._name_of(route["zone"]["peer"])))
                    engine.reset()
                    return True
                self._display_peer_visit = route
                self._display_peer_recovery = pin
                if not self.set_redirecting(True, edge=step.edge, offset=step.offset, peer=step.peer,
                                            reason="VM display", display=step.display, side=step.side,
                                            display_peer=return_zone):
                    self._return_local()
                else:
                    self._notify_crossing("cross", step)
        elif step.pressure:
            self._notify_crossing("tick" if step.tick else "pressure", step)
        return True

    def publish_desk(self):
        """Send every desk register changed since the last publish, whatever changed it: a crossing
        event, a pairing, a peer removed, a load that reconciled. Receivers ignore one they hold."""
        with self.book.lock:
            desk = profiles.desk_message(self.book._load())
        # The first publish sends the whole desk: it is what any linked peer was last told.
        held, self._desk_published = getattr(self, "_desk_published", {}), desk
        paths = profiles.changed_paths(held, desk)
        if paths:
            self._send_desk(profiles.desk_message({"crossing_desk": desk}, paths))

    def crossing_capable(self):
        known = getattr(self, "_crossing_known_caps", {})
        known.update({peer: frozenset(link.caps) for peer, link in list(self._peers_up.items())
                      if peer not in getattr(self, "_reverse_peers", ())})
        if self.responder is not None:
            known.update({protocol.id_text(peer): self.responder.caps_of(peer) or frozenset()
                          for peer in self.responder.links()})
        with self.book.lock:
            settings = self.book._load()
            peers = {entry.get("id") for entry in settings.get("peers", [])}
            inferred = {entry.get("id") for entry in settings.get("peers", [])
                        if entry.get("id") not in known and entry.get("from_1_4") is not True
                        and entry.get("id") in settings.get("layout", {})}
        self._crossing_known_caps = {peer: caps for peer, caps in known.items() if peer in peers}
        capable = inferred | {peer for peer, caps in self._crossing_known_caps.items() if "layout" in caps}
        capable.add(protocol.id_text(self.identity()["id"]))
        return capable

    def _save_crossing(self, outcome, capable):
        if not outcome["changed"]:
            return
        store = getattr(self.book._save, "__self__", None)
        if store is not None and hasattr(store, "_config"):
            store._crossing_capable = capable
        self.book._save(outcome["settings"])
        if store is not None and hasattr(store, "_config"):
            from settings_store import MOVED_CROSSING

            saved = store._config(store.current())
            if outcome.get("send_preferences"):
                outcome["config"] = saved
                return
            # Crossing events own peer ways, not local controls awaiting their debounced save.
            with self._cfg_lock:
                self.cfg = dataclasses.replace(self.cfg,
                    design_set_at=max(self.cfg.design_set_at, saved.design_set_at),
                    design_by=saved.design_by if saved.design_set_at >= self.cfg.design_set_at else self.cfg.design_by,
                    crossing={
                    **self.cfg.crossing,
                    **{name: saved.crossing[name] for name in MOVED_CROSSING},
                    crossing_resistance.KEY: saved.crossing.get(crossing_resistance.KEY),
                    screen_options.LANDING: saved.crossing.get(screen_options.LANDING),
                })

    def crossing_event(self, handler, *args, arrived=None, **kwargs):
        """Compute and save atomically, releasing the book before taking responder locks."""
        capable = self.crossing_capable()
        parameters = inspect.signature(handler).parameters
        if "capable" in parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
            capable = kwargs.setdefault("capable", capable)
        with self.book.lock:
            raw = self.book._load()
            local_edit = getattr(handler, "__name__", "") in ("drop", "edit_ways", "draw", "leave_out", "put_back")
            viewed = self.reverse_crossing_settings(raw) if local_edit else raw
            outcome = handler(viewed, *args, **kwargs)
            if viewed is not raw:
                outcome["settings"] = peerlist.crossing_saved(raw, outcome["settings"])
                outcome["changed"] = outcome["settings"] != raw
            if outcome.get("send_preferences"):
                self._record_profile_services(outcome, raw)
            self._save_crossing(outcome, capable)
        return self.carry_crossing(outcome, source=kwargs.get("source"), arrived=arrived, saved=True)

    def carry_crossing(self, outcome, source=None, arrived=None, saved=False):
        """Save, rebuild and re-arm before publishing a crossing event's messages."""
        if not (outcome["changed"] or outcome["tell"] or outcome["send_picture"] or outcome["forward_picture"]
                or outcome.get("send_desk") or outcome.get("forward") or outcome.get("answer")):
            return outcome
        if outcome["changed"] and not saved:
            capable = self.crossing_capable()
            with self.book.lock:
                if outcome.get("send_preferences"):
                    self._record_profile_services(outcome, self.book._load())
                self._save_crossing(outcome, capable)
        config = outcome.get("config")
        if config is not None:
            self.apply_settings(config)
            if outcome["clipboard_changed"]:
                self.clipboard_settings_changed()
            if outcome["files_changed"]:
                self.files_settings_changed()
            if outcome["audio_changed"]:
                self.audio_settings_changed()
        else:
            self.zones_changed()
        server = self.responder
        if server is not None:
            server.peers_changed()
            server.rearm()
        with self.book.lock:
            held = copy.deepcopy(self.book._load())
        for peer in outcome["tell"]:
            entry = ways._entry(held, peer)
            if entry is None or entry.get("side") not in crossing.EDGES:
                continue
            sent = self.send_arrangement(peer, entry["side"], entry.get("side_set_at", 0), entry.get("side_by"))
            if not sent and server is not None:
                server.send(protocol.read_id(peer), protocol.arrangement_v6(
                    entry["side"], int(entry.get("side_set_at", 0)),
                    protocol.read_id(entry.get("side_by")) or bytes(self.identity()["id"]),
                    way_back=self.way_back(peer), way_back_by=protocol.read_id(self.way_back_by(peer))))
        if outcome["send_picture"]:
            for message in self.announce():
                if message.get("type") == protocol.MSG_SETTINGS:
                    self._send_crossing_picture(message["data"])
        if outcome["forward_picture"] and arrived is not None:
            self._send_crossing_picture(arrived, source=source)
        self.publish_desk()
        if outcome.get("send_design"):
            for message in self.announce():
                if message.get("type") == protocol.MSG_SETTINGS:
                    self.send_settings(message["data"], include_inbound=True)
        if outcome.get("forward"):
            self._send_desk(outcome["forward"], source=source)
        if outcome.get("answer") and source is not None:
            self._send_desk(outcome["answer"], target=source)
        return outcome

    @staticmethod
    def _record_profile_services(outcome, held):
        saved = outcome["settings"]
        for service, keys in (
            ("clipboard", ("clipboard_send_enabled", "clipboard_receive_enabled", "clipboard_excluded_apps")),
            ("files", ("files_receive", "files_max_mib", "files_destination")),
            ("audio", ("audio_follow",)),
        ):
            outcome[service + "_changed"] = any(held.get(key) != saved.get(key) for key in keys)

    def profiles_capable(self):
        known = getattr(self, "_profiles_known_caps", {})
        known.update({peer: frozenset(link.caps) for peer, link in list(self._peers_up.items())
                      if peer not in getattr(self, "_reverse_peers", ())})
        if self.responder is not None:
            known.update({protocol.id_text(peer): self.responder.caps_of(peer) or frozenset()
                          for peer in self.responder.links()})
        peers = {entry.get("id") for entry in self.book.peers()}
        self._profiles_known_caps = {peer: caps for peer, caps in known.items() if peer in peers}
        return {peer for peer, caps in self._profiles_known_caps.items() if "profiles" in caps}

    def _desk_envelope(self):
        for message in self.announce():
            if message.get("type") == protocol.MSG_SETTINGS:
                return message["data"]
        cfg = self.cfg
        return settings_sync.message_data(cfg.same_on_both, cfg.same_set_at,
            by=cfg.same_by or protocol.id_text(self.identity()["id"]), groups=cfg.same_groups)

    def _send_desk(self, desk, source=None, target=None):
        frames = profiles.frames(desk)
        if not frames:
            return
        envelope = self._desk_envelope()
        outbound = set()
        for peer, link in list(self._peers_up.items()):
            if peer == source or (target is not None and peer != target) or "profiles" not in link.caps or not link.live():
                continue
            for frame in frames:
                data = settings_sync.desk_message_data(envelope, frame)
                link.post(protocol.settings_msg(settings_sync.for_capabilities(
                    data, link.caps, own_id=protocol.id_text(self.identity()["id"]))))
            outbound.add(peer)
        if self.responder is not None:
            for ident in self.responder.links():
                peer = protocol.id_text(ident)
                caps = self.responder.caps_of(ident) or ()
                if peer == source or peer in outbound or (target is not None and peer != target) or "profiles" not in caps:
                    continue
                for frame in frames:
                    data = settings_sync.desk_message_data(envelope, frame)
                    self.responder.send(ident, protocol.settings_msg(settings_sync.for_capabilities(
                        data, caps, own_id=protocol.id_text(self.identity()["id"]))))

    def send_desk_to(self, peer):
        with self.book.lock:
            desk = profiles.desk_message(self.book._load())
        self._send_desk(desk, target=peer)

    def reset_desk_peer(self, peer):
        self.desk_last_heard.pop(peer, None)
        self.desk_link_times[peer] = time.time()

    def receive_desk(self, data, source, *, linked=None, live=None, gone=None, now=None, before_select=None):
        now = time.time() if now is None else now
        link = self._peers_up.get(source)
        caps = getattr(link, "caps", ()) if link is not None else ()
        state = profiles.read_desk_state(data, now=now, capabilities=caps)
        if state is None:
            return None
        if linked is None:
            link = self._peers_up.get(source)
            linked = bool(link is not None and link.live()) or bool(self.responder is not None
                and protocol.read_id(source) in self.responder.links())
        if linked and before_select is not None and "active" in state:
            with self.book.lock:
                settings = self.book._load()
                held = settings.get("crossing_desk", {}).get("active")
                entry = ways._entry(settings, source)
                selecting = (entry is not None and entry.get("allow_drive") is True
                             and state["active"]["value"] != profiles.active_id(settings)
                             and profiles._pair(state["active"]) > profiles._pair(held))
            if selecting:
                before_select()
        outcome = self.crossing_event(crossing_state.desk_arrived, state, source=source,
            linked=linked, platform="mac", live=live, gone=gone, now=now)
        if linked and outcome["accepted"]:
            self.desk_last_heard[source] = True
        return outcome

    def _send_crossing_picture(self, data, source=None):
        capable = self.crossing_capable()
        outbound = set()
        for peer, link in list(self._peers_up.items()):
            if peer != source and peer in capable and link.live():
                link.post(protocol.settings_msg(settings_sync.for_capabilities(
                    data, link.caps, own_id=protocol.id_text(self.identity()["id"]))))
                outbound.add(peer)
        if self.responder is not None:
            for ident in self.responder.links():
                peer = protocol.id_text(ident)
                if peer != source and peer in capable and peer not in outbound:
                    caps = self.responder.caps_of(ident) or ()
                    self.responder.send(ident, protocol.settings_msg(settings_sync.for_capabilities(
                        data, caps, own_id=protocol.id_text(self.identity()["id"]))))

    def crossing_link_up(self, peer):
        return self.crossing_event(crossing_state.link_up, peer, platform="mac",
            own_displays=self.crossing_display_map(), now=time.time())

    def crossing_display_map(self):
        try:
            return desktop_mac.measured_display_map()
        except RuntimeError:
            with self.book.lock:
                return copy.deepcopy(self.book._load().get("layout", {}).get(
                    protocol.id_text(self.identity()["id"]), {}).get("displays", {}))

    def identify_screens(self):
        self.crossing_displays_changed()
        with self.book.lock:
            settings = copy.deepcopy(self.book._load() or {})
        layout = ways.derive_layout(settings, gap=0)
        if settings.get("layout_set_at", 0):
            layout.update(settings.get("layout") or {})
        own = protocol.id_text(self.identity()["id"])
        self._show_identify_screens(identify_screens.display_numbers(layout.get(own)))
        desktops = {entry.get("id") for entry in peerlist.desktops(self.book.peers())}
        sent = set()
        for peer, link in list(self._peers_up.items()):
            if peer in desktops and link.live() and "identify_screens" in link.caps:
                link.post(protocol.identify_screens_msg(identify_screens.display_numbers(layout.get(peer))))
                sent.add(peer)
        if self.responder is not None:
            for ident in self.responder.links():
                peer = protocol.id_text(ident)
                if peer in desktops and peer not in sent and "identify_screens" in (self.responder.caps_of(ident) or ()):
                    self.responder.send(ident, protocol.identify_screens_msg(
                        identify_screens.display_numbers(layout.get(peer))))

    def receive_identify_screens(self, peer, labels):
        if isinstance(peer, bytes):
            peer = protocol.id_text(peer)
        if peer in {entry.get("id") for entry in peerlist.desktops(self.book.peers())}:
            self._show_identify_screens(labels)

    def _show_identify_screens(self, labels):
        if self.on_identify_screens is not None:
            self.on_identify_screens(dict(labels))

    def crossing_displays_changed(self):
        displays = self.crossing_display_map()
        if displays == getattr(self, "_crossing_displays", None):
            return
        self.deactivate_display_peer()
        self._displays_cache = None
        self.crossing_event(crossing_state.displays_changed, platform="mac",
            own_displays=displays, now=time.time())
        self._crossing_displays = copy.deepcopy(displays)

    def _ready(self, peer):
        """Whether `peer` can take this Mac's input now: its link is up and it accepts input."""
        link = self._peers_up.get(peer) if peer else None
        return link is not None and link.live() and self._accepts.get(peer, False)

    def reverse_crossing_settings(self, settings):
        responder = self.responder
        if not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or responder is None:
            return settings
        return {**settings, "peers": peerlist.crossing_peers(
            settings.get("peers", []), ready=responder.reverse_targets())}

    def accept_reverse(self, peer):
        """The user's Accept of a phone's offer."""
        return bool(getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and self.responder is not None
                    and self.responder.accept_reverse(protocol.read_id(peer)))

    def stop_reverse(self, peer):
        return bool(self.responder is not None and self.responder.stop_reverse(protocol.read_id(peer)))

    def reverse_changed(self, link, ready):
        if not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False):
            return
        peer = link.peer_id
        if ready and (self.responder is None or self.responder.reverse_link(protocol.read_id(peer)) is not link):
            return
        if ready and link.target() is None:
            ready = False   # a late "ready" overtaken by a Stop on another thread: act on the truth
        self._reverse_peers.add(peer)
        if ready:
            was_ready = self._peers_up.get(peer) is link
            self._peers_up[peer] = link
            self._up_names[peer] = link.peer_name
            self._accepts[peer] = True
            if not was_ready:
                self._step(lambda owner: owner.link_up(peer, True, relay=False))
        elif self._peers_up.get(peer) is link:
            self._peers_up.pop(peer, None)
            self._accepts.pop(peer, None)
            try:
                self._forget_held(peer)
            finally:
                self._step(lambda owner: owner.link_down(peer))
        self.zones_changed()
        callback = getattr(self, "on_status_change", None)
        if callback is not None:
            callback()

    def _reverse_navigate(self, messages, down, repeat=False):
        """Escape or Home while driving a phone that granted navigation goes to the phone as back
        or home, through the owner's step and the delivery filter, and not to this Mac. A release
        goes with its press: one whose press stayed here stays here too."""
        keys = [m for m in messages or () if m.get("type") in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]
        if len(keys) != 1:
            return False
        held = self.__dict__.setdefault("_reverse_nav_keys", set())
        key = str((keys[0].get("data") or {}).get("key") or "").lower()
        peer = self.owner.on
        if not down:
            if key not in held:
                return False
            held.discard(key)
        elif key in held and repeat:
            # Autorepeat of a press that went to the phone: swallowed, never sent again, so a held
            # Escape is one back and not a stream of them.
            return True
        else:
            # A fresh press of a key whose release went home and never came back through here:
            # the stale entry must not take this press's release from the local app.
            held.discard(key)
            link = self._peers_up.get(peer) if peer is not None else None
            if (not getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) or not self.owner.away
                    or peer not in getattr(self, "_reverse_peers", ()) or key not in reverse_desktop.NAVIGATE_KEYS
                    or link is None or not getattr(link, "navigates", lambda: False)()):
                return False
            held.add(key)
        if peer is not None and peer in getattr(self, "_reverse_peers", ()):
            message = {"type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP, "data": {"key": key}}
            self._step(lambda owner: [owner_module.Send(peer, message)])
        return True

    def reverse_message(self, link, message):
        if self._peers_up.get(link.peer_id) is not link or not link.live():
            return
        kind = message.get("type")
        if kind == protocol.MSG_ACCEPT:
            read = protocol.read_accept(message)
            if read is not None:
                self._step(lambda owner: owner.accept(link.peer_id, read))
        elif kind == protocol.MSG_REFUSE:
            read = protocol.read_refuse(message)
            if read is not None:
                self._step(lambda owner: owner.refuse(link.peer_id, read))

    def _held_back(self, peer):
        with self._owner_lock:
            return self.owner.held_back(peer, edge=False)

    def _crossing_ready(self, peer):
        """Whether a zone to `peer` has a wall now: its link is up, this Mac sends to it, and it is not
        held back after a refusal, as Windows' zones are, since a push that cannot take it must not pin
        the pointer and glow as if it would. One that does not accept input keeps its wall, so the push
        says why it cannot cross. The one machine of a Config-built controller is its primary link's."""
        if peer is None:
            link = self._primary_link
            peer = link.peer_id if link is not None else None
        link = self._peers_up.get(peer) if peer else None
        if link is None or not link.live() or not self._may_send(peer) or self._secure_input_holds(peer):
            return False
        with self._owner_lock:
            return not self.owner.held_back(peer)

    def _crossing_trace_readiness(self, peer):
        """Explain the readiness gate without returning peer credentials or settings."""
        if peer is None:
            link = self._primary_link
            peer = link.peer_id if link is not None else None
        link = self._peers_up.get(peer) if peer else None
        if link is None:
            return "missing_link"
        if not link.live():
            return "link_down"
        if not self._may_send(peer):
            return "sending_disabled"
        if self._secure_input_holds(peer):
            return "secure_input"
        with self._owner_lock:
            if self.owner.held_back(peer):
                return "refusal_holdback"
        return "ready"

    def _may_send(self, peer):
        """Whether this Mac's direction switch for `peer` is on, as the settings have it this moment:
        its link goes only at the next sync."""
        if not self.book.group_input_allowed(peer):
            return False
        if self._memory is not None:
            return bool(self.cfg.send_to_windows)
        return any(entry.get("id") == peer and entry.get("in_use", True) is True and entry.get("send") is True
                   for entry in self.reverse_crossing_settings({"peers": self.book.peers()})["peers"])

    def _zone_peer(self, step):
        """The machine a push through a zone goes to; a Config-built controller's one machine has no id in its zones."""
        if step.peer is not None:
            return step.peer
        link = self._primary_link
        return link.peer_id if link is not None else None

    def _shortcut_peer(self):
        """The machine the shortcut, the Send button and the menu's own item send input to (core/ways.py)."""
        if self._memory is not None:
            link = self._primary_link
            return link.peer_id if link is not None and link.peer_id else None
        peers = self.reverse_crossing_settings({"peers": self.book.read()})["peers"]
        return ways.shortcut_peer(peers, self._last_peer, self._ready)

    def _shortcut_cycle(self, mode=None):
        settings = self.reverse_crossing_settings(self.book._load() or {})
        peers = settings.get("peers", [])
        derived = ways.derive_layout(settings, gap=0)
        layout = derived if not settings.get("layout_set_at", 0) else {
            **derived, **(settings.get("layout") or {})
        }
        shelf = {entry.get("id") for entry in peers if entry.get("left_out") is True
                 or entry.get("in_use", True) is False
                 or getattr(self.links.get(entry.get("token")), "kind", "") == "forgotten"}
        layout = {peer: tile for peer, tile in layout.items() if peer not in shelf}
        states = ways.compile_layout(settings, layout).get("tiles", {})
        own = protocol.id_text(self.identity()["id"])
        positions = {peer: tuple(tile[key] for key in ("x", "y", "w", "h"))
                     for peer, tile in layout.items() if peer == own or (
                         states.get(peer, {}).get("state") in ("edge", "part", "corner")
                         and ways.has_way(settings, peer))
                     or states.get(peer, {}).get("state") in ("between", "set-elsewhere")}
        return ways.shortcut_order(peers, own, positions,
                                   mode or self.cfg.crossing.get("shortcut_goes_to", "last"))

    def _cycle_target(self, mode=None):
        order = self._shortcut_cycle() if mode is None else self._shortcut_cycle(mode)
        target, skipped = ways.next_target(self.cfg.crossing, order,
                                           protocol.peer_id_text(self.owner.on) if self.owner.on else None, self._ready,
                                           held=self._held_back)
        self._announce_shortcut_skips(skipped)
        return target

    def _mouse_shortcut(self, name, down):
        action = self.mouse_shortcuts.button(name, down, away=self.pointer_redirecting,
            back=self.cfg.mouse_back_home, forward=self.cfg.mouse_forward_cycle)
        if action == "home":
            self.set_redirecting(False, reason="mouse back")
        elif action == "next":
            target = self._cycle_target(mode="next")
            self.set_redirecting(target is not None, peer=target, reason="mouse forward")
        return action is not None

    def _announce_shortcut_skips(self, skipped):
        for ident in skipped:
            self._alert("Beamer", tr("Skipped {name}: not connected.").format(name=self._name_of(ident)))

    def _link_of(self, peer):
        """The link to `peer`, up or not; None when this Mac has none to it."""
        link = self._peers_up.get(peer) if peer else None
        if link is not None:
            return link
        for candidate in list(self.links.values()):
            if candidate.peer_id == peer or (candidate.entry() or {}).get("id") == peer:
                return candidate
        return None

    def _in_question(self):
        """The machine the window's status speaks of: where input is, else where the shortcut would send it."""
        return self.owner.on or self._shortcut_peer()

    def _inbound_peer_ids(self):
        """Peer ids with a live inbound link to this Mac's responder."""
        responder = getattr(self, "responder", None)
        if responder is None:
            return set()
        links_attr = getattr(responder, "links", None)
        raw = links_attr() if callable(links_attr) else links_attr
        if not raw:
            return set()
        ids = set()
        for peer in raw:
            if isinstance(peer, bytes):
                ids.add(protocol.id_text(peer))
            elif isinstance(peer, str) and peer:
                ids.add(peer)
        return ids

    def _status_peer_id(self):
        """The peer id the window's status speaks of, including inbound-only paired computers."""
        peer = self._in_question()
        if peer:
            return peer
        link = self._primary_link
        if link is not None:
            ident = link.peer_id or (link.entry() or {}).get("id") or None
            if ident:
                return ident
        inbound = self._inbound_peer_ids()
        if inbound:
            for entry in peerlist.desktops(self.book.read()):
                ident = entry.get("id")
                if entry.get("in_use", True) is True and ident in inbound:
                    return ident
        return None

    def peer_connected(self, peer):
        """Whether `peer` has any live link to this Mac, outbound or inbound."""
        if isinstance(peer, bytes):
            peer = protocol.id_text(peer)
        if not peer:
            return False
        link = self._link_of(peer)
        if link is not None and link.live():
            return True
        return peer in self._inbound_peer_ids()

    def _status_link(self):
        link = self._link_of(self._in_question())
        return link if link is not None else self._primary_link

    # The machine, as its links say it

    def identity(self):
        """This machine as a `hello` says it: the app's, or a synthetic one for a controller made
        from a Config alone."""
        if self._identity_fn is not None:
            identity = dict(self._identity_fn())
            if getattr(self, "file_drag", None) is not None:
                identity["caps"] = ["file_drag_v1" if cap == "ping_rtt" else cap for cap in identity["caps"]]
            if self.audio_service is not None and self.audio_service.offered:
                identity["caps"] = list(identity["caps"]) + [
                    "audio_follow_v1", "audio_refusal_v1",
                    protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY,
                    protocol.AUDIO_PLAY_ON_CAPABILITY,
                ]
            if getattr(getattr(self.book, "group_runtime", None), "enabled", False):
                identity["caps"] = list(identity["caps"]) + [group_runtime.CAPABILITY]

            if self.headless_service is not None and "headless_display_v1" not in identity["caps"]:
                identity["caps"] = list(identity["caps"]) + ["headless_display_v1"]
            if getattr(self, 'video_service', None) is not None and 'video-v1' not in identity['caps']:
                identity['caps'] = list(identity['caps']) + ['video-v1']
            stream = getattr(self, 'screen_stream_service', None)
            if stream is not None and (stream.can_source() or stream.can_view()):
                identity['caps'] = stream.capabilities(identity['caps'])
            identity["caps"] = feature_flags.headless_capabilities(identity["caps"])
            return identity
        settings = self.book._load() or {}
        ident = protocol.read_id(settings.get("machine_id")) or _random_id()
        caps = list(CAPABILITIES)
        if self.audio_service is not None and self.audio_service.offered:
            caps.extend(("audio_follow_v1", "audio_refusal_v1",
                         protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY,
                         protocol.AUDIO_PLAY_ON_CAPABILITY))
        if self.headless_service is not None and "headless_display_v1" not in caps:
            caps.append("headless_display_v1")
        if getattr(self, 'video_service', None) is not None:
            caps.append('video-v1')
        stream = getattr(self, 'screen_stream_service', None)
        if stream is not None and (stream.can_source() or stream.can_view()):
            caps = stream.capabilities(caps)
        return {"id": ident, "name": socket.gethostname().split(".")[0] or "Mac", "platform": OWN_PLATFORM,
                "app": "1.5.0", "caps": feature_flags.headless_capabilities(caps), "port": self.cfg.port}

    @property
    def own_port(self):
        """The port this Mac listens on and announces: its own setting, never a machine's."""
        return int(self.identity()["port"])

    @property
    def peer_label(self):
        """The machine the window's status speaks of (where input is, else where the shortcut would
        send it), as the window shows it: its name, with the end of its id where two share one; the
        first machine when neither is known, None when nothing is paired."""
        peer = self._status_peer_id()
        if peer:
            label = self._label(lambda entry: entry.get("id") == peer)
            if label:
                return label
        return self._label(lambda entry: entry.get("token") == self._primary_token)

    @property
    def on_label(self):
        """The machine this Mac's input is on, or None at home."""
        on = self.owner.on
        return self._label(lambda peer: on is not None and peer.get("id") == on)

    @property
    def driver_label(self):
        """The machine driving this Mac, or None."""
        driver = self.driver
        return self._label(lambda peer: driver is not None and peer.get("id") == driver)

    def _label(self, wanted):
        peers = self.book.read()
        labels = peerlist.labels(peers)
        return next((labels[peer["token"]] for peer in peers if wanted(peer)), None)

    @property
    def connection_status(self):
        link = self._status_link()
        if link is not None and link.peer_locked:
            return tr("Unlocking {name}…").format(name=self.peer_label or tr("the other computer"))
        if link is not None and link is not self._primary_link and link.status:
            return link.status
        return self._connection_status

    @connection_status.setter
    def connection_status(self, value):
        changed = value != getattr(self, "_connection_status", None)
        self._connection_status = value
        callback = getattr(self, "on_status_change", None)
        if changed and callback is not None:
            callback()

    @property
    def status_kind(self):
        """What the link to the machine in question last did, as core.link.OutboundLink.kind says it."""
        link = self._status_link()
        return link.kind if link is not None else "none"

    @property
    def via_tunnel(self):
        link = self._status_link()
        return bool(link is not None and link.via_tunnel and link.live())

    @property
    def windows_locked(self):
        link = self._status_link()
        return bool(link is not None and link.peer_locked)

    @property
    def peer_settings(self):
        """Whether every machine with a link up keeps Same on all machines, None while no link is up:
        one that does not is left out of it, and the window says so."""
        # A driven phone (a ReverseLink, with no caps) is not a machine that keeps settings.
        reverse = getattr(self, "_reverse_peers", ())
        live = [link for peer, link in list(self._peers_up.items()) if peer not in reverse and link.live()]
        if not live:
            return None
        return all("settings" in link.caps for link in live)

    @property
    def foreground_app(self):
        return getattr(self, "_foreground_app", None)

    @foreground_app.setter
    def foreground_app(self, app):
        self._foreground_app = app

    def crossing_excluded_apps(self):
        apps = getattr(self.cfg, "crossing_excluded_apps", None)
        if apps:
            return apps
        return self.cfg.crossing.get("crossing_excluded_apps", ())

    @property
    def full_screen_app(self):
        """The full-screen or excluded foreground app holding the edges, or None."""
        hold = self.app_hold()
        return hold[1] if hold is not None else None

    @property
    def excluded_crossing_app(self):
        return crossing_gate.app_hold_reason(
            foreground_app=self.foreground_app, excluded_apps=self.crossing_excluded_apps())

    def app_hold(self):
        """(reason, app name) for the app holding the edges, or None; see crossing_gate.app_hold."""
        return crossing_gate.app_hold(
            hold_full_screen=bool(self.cfg.crossing.get("hold_full_screen", False)),
            full_screen_app=getattr(self, "_full_screen_app", None),
            foreground_app=getattr(self, "_foreground_app", None),
            excluded_apps=self.crossing_excluded_apps(),
        )

    def _log_app_hold(self, hold):
        """One info line when an app holds an armed crossing (#76): the reason, the app and the
        front app's bundle id, again only when one of those changes or after APP_HOLD_LOG_SECONDS,
        so a hold that flickers with focus or a modifier cannot fill the log."""
        if hold is None:
            return
        bundle = getattr(self, "front_app_bundle", None) or "unknown"
        key, now = (hold[0], hold[1], bundle), self.clock()
        last = getattr(self, "_app_hold_logged", None)
        if last is not None and last[0] == key and now - last[1] < APP_HOLD_LOG_SECONDS:
            return
        self._app_hold_logged = key, now
        self.logger.info("crossing held by app: reason=%s app=%r bundle=%s", *key)

    @full_screen_app.setter
    def full_screen_app(self, name):
        self._full_screen_app = name

    def _on_awdl_status_change(self):
        callback = getattr(self, "on_status_change", None)
        if callback is not None:
            callback()

    def on_sleep(self):
        awdl = getattr(self, "awdl_controller", None)
        if awdl is not None:
            awdl.on_sleep()

    def on_wake(self):
        awdl = getattr(self, "awdl_controller", None)
        if awdl is not None:
            awdl.on_wake()

    @staticmethod
    def _link_local_address(link):
        local = getattr(link, "_wifi_local", "") or getattr(link, "local_address", "")
        if local:
            return local
        sock = getattr(link, "_sock", None)
        return protocol.local_socket_address(sock) if sock is not None else ""

    def _notify_audio_focus(self, peer_id):
        audio = getattr(self, "audio_service", None)
        notify = getattr(audio, "on_focus_changed", None)
        if callable(notify):
            try:
                notify(peer_id)
            except Exception:
                self.logger.debug("audio_service.on_focus_changed failed", exc_info=True)

    def _shared_driving_allowed(self):
        if not getattr(self.cfg, "shared_pointer_mode", False):
            return False
        responder = self.responder
        return responder is None or not getattr(responder, "exclusive_driven", responder.driven)

    def _on_responder_shared_focus(self, peer_bytes, read):
        peer = protocol.id_text(peer_bytes) if isinstance(peer_bytes, bytes) else peer_bytes
        self._step(lambda owner: owner.shared_focus(peer, read))

    @property
    def connected(self):
        peer = self._status_peer_id()
        if peer is not None:
            return self.peer_connected(peer)
        link = self._status_link()
        return link is not None and link.live()

    @property
    def input_ready(self):
        return self.event_tap is not None and self.input_error is None

    def input_capture_state(self):
        with self.capture_lock:
            return self.input_ready, self.input_error

    def capture_permissions_changed(self):
        with self.capture_lock:
            run_loop = self.tap_run_loop if self.event_tap is not None else None
            self._capture_permissions_changed = self.event_tap is None or run_loop is not None
            self.input_error = None
        if run_loop is not None:
            self.quartz.CFRunLoopStop(run_loop)

    def _tap_enabled(self, tap):
        checker = getattr(self.quartz, "CGEventTapIsEnabled", None)
        if tap is None or checker is None:
            return None
        try:
            return bool(checker(tap))
        except Exception:
            self.logger.debug("could not query whether the event tap is enabled", exc_info=True)
            return None

    def check_capture(self):
        tap = self.event_tap
        if self._tap_enabled(tap) is not False:
            return
        try:
            self.quartz.CGEventTapEnable(tap, True)
        except Exception:
            self.logger.debug("could not re-enable the event tap", exc_info=True)
        if self._tap_enabled(tap) is False and self.event_tap is tap:
            self.logger.warning("macOS will not re-enable the event tap; starting input capture again")
            self.capture_permissions_changed()

    def _secure_input_holds(self, peer, fresh=False):
        if (getattr(self.cfg, "mouse_only", False) or getattr(self.cfg, "input_mode", "both") == "mouse"
                or peer in getattr(self, "_reverse_peers", ())):
            return False
        now = self.clock()
        if fresh or not 0 <= now - self._secure_input_at < SECURE_INPUT_MAX_AGE_SECONDS:
            self._secure_input_on = bool(self._secure_input())
            self._secure_input_at = now
        return self._secure_input_on

    def _barred_here(self, peer):
        if desktop_mac.session_away(self.quartz):
            return "session_locked"
        return "secure_input" if self._secure_input_holds(peer, fresh=True) else None

    def _secure_input_refusal(self):
        app = desktop_mac.secure_input_app(self.quartz)
        return (tr("Cannot switch: {name} is keeping the keyboard to itself").format(name=app) if app
                else tr("Cannot switch: an app is keeping the keyboard to itself"))

    def session_left(self):
        if self.redirecting:
            self.logger.info("this Mac was locked, slept or changed user; input returned to this Mac")
        self.set_redirecting(False, came_home=False)

    def _check_away_allowed(self):
        now = self.clock()
        if not 0 <= now - self._session_checked_at < SESSION_CHECK_SECONDS:
            self._session_checked_at = now
            if desktop_mac.session_away(self.quartz):
                self.session_left()
                return
        if self._secure_input_holds(self.owner.on, fresh=True):
            app = desktop_mac.secure_input_app(self.quartz)
            self.logger.warning("macOS secure input is on (%s); input returned to this Mac", app or "no app named")
            if self.set_redirecting(False):
                self._alert("Beamer", tr("{name} is keeping the keyboard to itself. Input returned to this Mac").format(name=app)
                            if app else tr("An app is keeping the keyboard to itself. Input returned to this Mac"))

    def session_changed(self, front):
        if not front:
            self.cancel_beam_capture("context_change")
            self._return_local()
            for link in list(self.links.values()):
                link.flush(0.3)
        self.session_away = not front
        self._sync_links()

    def accessibility_changed(self, granted):
        if not granted:
            self._force_local("Accessibility was switched off")
            return
        with self.capture_lock:
            tap = self.event_tap
            if tap is not None and not self.quartz.CGEventTapIsEnabled(tap):
                self.quartz.CGEventTapEnable(tap, True)

    @property
    def wifi_pause_peer(self):
        """The name of a machine whose link shows Wi-Fi pauses (AWDL) now, or None. The link the
        input is on first, so its name is the one in the hint."""
        links = [link for link in list(self._peers_up.values()) if getattr(link, "wifi_pauses", False)]
        if not links:
            return None
        on = self._peers_up.get(self.owner.on)
        link = on if on in links else links[0]
        return self._label(lambda entry: entry.get("id") == link.peer_id) or link.peer_name or None

    @property
    def round_trip_ms(self):
        """The smoothed input round trip, or None whenever a figure would not be honest: input
        is not on another machine, the link is down, or nothing fresh has been acknowledged for a
        few seconds. The upper median of the last few trips, so an even count rounds towards the
        slower one. The responder holds each `ack` for however long it waited to batch it and says
        so (`held_us`), which the link has already taken off."""
        link = self._peers_up.get(self.owner.on) if self.redirecting else None
        if link is None or not link.live():
            return None
        trips = sorted(link.round_trips(ROUND_TRIP_MAX_AGE_SECONDS)[-ROUND_TRIP_SAMPLES:])
        if not trips:
            return None
        return int(round(trips[len(trips) // 2] * 1000))

    def start(self):
        if self.started:
            return
        # Login can leave the pointer parked against a live zone for minutes.
        # Restore the physical pointer before any link can accept a crossing.
        self._waiting_for_interior_motion = True
        self._return_local()
        self.started = True
        workers = (
            ("connection", self._connection_worker),
            ("outbound", self._outbound_worker),
            ("beam-results", self._beam_results_worker),
        )
        for name, target in workers:
            thread = threading.Thread(
                target=self._thread_entry,
                args=(name, target),
                name=f"Beamer-{name}",
                daemon=True,
            )
            self.threads.append(thread)
            thread.start()
        recover = getattr(self.awdl_controller, "recover", None)
        if recover is not None:
            recover()
        for link in list(self.links.values()):
            link.start()

    def start_input_capture(self):
        """Spawn the event-tap thread and return immediately. This must never
        block, since it is called from the AppKit main thread. A separate
        watcher thread waits for tap_ready and records failure so a slow or
        failed tap creation can't freeze the UI."""
        with self.capture_lock:
            if self.stop_event.is_set():
                return False
            if self.capture_thread is not None and self.capture_thread.is_alive():
                return self.input_ready
            self.tap_ready = threading.Event()
            self._capture_permissions_changed = False
            self.threads[:] = [thread for thread in self.threads if thread.ident is None or thread.is_alive()]
            thread = threading.Thread(
                target=self._input_thread_entry,
                name="Beamer-event-tap",
                daemon=True,
            )
            self.capture_thread = thread
            self.threads.append(thread)
            thread.start()
            watcher = threading.Thread(
                target=self._capture_ready_watcher,
                args=(self.tap_ready,),
                name="Beamer-event-tap-watcher",
                daemon=True,
            )
            self.threads.append(watcher)
            watcher.start()
        return True

    def _capture_ready_watcher(self, ready):
        if ready.wait(timeout=2.0):
            return
        # Ownership recovery must finish before the worker can publish a live tap.
        with self._capture_activation_lock:
            with self.capture_lock:
                if ready is not self.tap_ready or ready.is_set() or self._capture_permissions_changed:
                    return
                reason = tr("Input capture did not start within two seconds.")
                self.input_error = reason
            self._force_local(reason)
        self._capture_status_changed()

    def _capture_status_changed(self):
        callback = getattr(self, "on_status_change", None)
        if callback is not None:
            try:
                callback()
            except Exception:
                self.logger.exception("Could not report input capture status")

    def configure_beam_capture(self, kind, identifier, *, enabled):
        """Set the explicit Labs trigger; this never prompts for macOS permissions."""
        switch_keycode = getattr(self, "trigger_code", None)
        self.beam_capture.configure(kind, identifier, enabled=bool(enabled and feature_flags.BEAM_ENABLED),
                                    switch_keycode=switch_keycode)

    def cancel_beam_capture(self, reason):
        if reason not in {"route_change", "menu_change", "disconnect", "sleep", "permission_loss",
                          "escape", "second_input", "modal", "drag", "disabled", "context_change",
                          "timeout", "overflow", "invalid_input"}:
            raise ValueError("Unsupported Beam cancellation reason")
        result = self.beam_capture.cancel(reason)
        if self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.stop_all()
        if result == GateEvent.CANCELLED:
            self._queue_beam_feedback(CaptureResult(result, reason=reason))
        return result

    def _queue_beam_feedback(self, result):
        if result.event not in (GateEvent.ARMED, GateEvent.CANCELLED):
            return
        if result.event == GateEvent.ARMED and result.context is None:
            result = CaptureResult(result.event, context=self.beam_capture.context)
        try:
            self._beam_results.put_nowait(('feedback', result))
        except queue.Full:
            # Feedback must never delay physical event delivery or action cancellation.
            pass

    def _beam_context(self, point):
        own_id = protocol.id_text(self.identity()["id"])
        destination = self.owner.on if self.redirecting and self.owner.on else own_id
        captured = self.beam_capture.context
        anchor = captured.anchor if captured is not None else point
        revision = 0
        if destination == own_id:
            endpoint = self.beam_endpoint
            if endpoint is not None:
                revision = endpoint.store.collection_revision
        else:
            link = self._link_of(destination)
            client = getattr(link, "beam_client", None) if link is not None else None
            menu = client.menu if client is not None else None
            if menu is not None and menu.get("owner_id") == destination:
                revision = menu["collection_revision"]
        return CaptureContext(
            own_id, destination, self._beam_route_generation, revision, anchor,
        )

    def _handle_beam_input(self, event_type, event, *, allow_start=True):
        quartz = self.quartz
        beam_event = None
        if event_type in (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp, quartz.kCGEventFlagsChanged):
            keycode = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventKeycode))
            if event_type == quartz.kCGEventFlagsChanged:
                down = self.translator._modifier_transition(keycode, event)
            else:
                down = event_type == quartz.kCGEventKeyDown
            kind = "escape" if keycode == 0x35 else "key"
            beam_event = BeamInputEvent(kind, keycode, down, injected=self._was_injected(event))
        elif event_type in (
            quartz.kCGEventLeftMouseDown, quartz.kCGEventLeftMouseUp,
            quartz.kCGEventRightMouseDown, quartz.kCGEventRightMouseUp,
            quartz.kCGEventOtherMouseDown, quartz.kCGEventOtherMouseUp,
        ):
            button = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGMouseEventButtonNumber))
            down = event_type in (quartz.kCGEventLeftMouseDown, quartz.kCGEventRightMouseDown,
                                  quartz.kCGEventOtherMouseDown)
            beam_event = BeamInputEvent("button", button, down, injected=self._was_injected(event))
        elif event_type in self.translator.movement_event_types:
            if not self.beam_capture.should_filter(BeamInputEvent("move")):
                return None
            point = tuple(quartz.CGEventGetLocation(event))
            is_drag = event_type in (quartz.kCGEventLeftMouseDragged, quartz.kCGEventRightMouseDragged,
                                     quartz.kCGEventOtherMouseDragged)
            button = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGMouseEventButtonNumber)) if is_drag else None
            trigger_drag = (is_drag and self.beam_capture.trigger_kind == "button"
                            and button == self.beam_capture.trigger_id)
            beam_event = BeamInputEvent("move" if not is_drag or trigger_drag else "drag",
                                        point=point, injected=self._was_injected(event))
        elif event_type == quartz.kCGEventScrollWheel:
            beam_event = BeamInputEvent("scroll", injected=self._was_injected(event))
        if beam_event is None:
            if not self.beam_capture.gate.is_active:
                return None
            beam_event = BeamInputEvent("other", injected=self._was_injected(event))

        if not self.beam_capture.should_filter(beam_event):
            return None

        point = beam_event.point
        if point is None:
            try:
                point = tuple(quartz.CGEventGetLocation(event))
            except Exception:
                point = (0.0, 0.0)
        capture_context_needed = self.beam_capture.gate.is_active or (
            allow_start and beam_event.kind == self.beam_capture.trigger_kind and beam_event.down is True
        )
        context = self._beam_context(point) if capture_context_needed else None
        if self.beam_capture.gate.is_active and context is not None:
            self.beam_capture.context_changed(context)
        if (beam_event.kind == "move" and not self.beam_capture.gate.is_active
                and self.beam_capture.gate.needs_rearm):
            self.beam_capture.neutral(
                point, away_from_edge=self._beam_away_from_edge(point), now=self.clock(),
            )
        file_drag = getattr(self, "file_drag", None)
        dragging = bool(capture_context_needed and file_drag is not None and file_drag.capture())
        result = self.beam_capture.handle(
            beam_event, context=context,
            held_inputs=self.beam_capture.held_inputs,
            now=self.clock(), dragging=dragging, defer_completion=True, allow_start=allow_start,
        )
        gate = self.beam_capture.gate
        if self.beam_capture.context is not None or gate.deadline is not None or gate.rearm_deadline is not None:
            self._wake_beam_results()
        return result

    def _beam_away_from_edge(self, point):
        try:
            displays = self._current_displays() or ()
            x, y = point
            for left, top, right, bottom in displays:
                if left <= x < right and top <= y < bottom:
                    return min(x - left, right - x, y - top, bottom - y) >= 48
        except Exception:
            self.logger.debug("could not determine whether the pointer cleared a display edge", exc_info=True)
        return False

    def _wake_beam_results(self):
        if getattr(self, "_beam_results_resting", False):
            self._beam_results_resting = False
            try:
                self._beam_results.put_nowait(("wake",))
            except queue.Full:
                pass

    def _beam_results_worker(self):
        while not self.stop_event.is_set():
            captured = self.beam_capture.context
            if captured is not None:
                current = self._beam_context(captured.anchor)
                if current != captured:
                    self.beam_capture.context_changed(current)
                    continue
            try:
                item = self._beam_results.get_nowait()
            except queue.Empty:
                item = None
            if item is not None:
                if item[0] == "finish":
                    self._report_beam_capture_result(dataclasses.replace(
                        self.beam_capture.finish(now=item[1]), intervention_epoch=item[2]))
                elif item[0] == 'feedback':
                    self._report_beam_capture_result(item[1])
                continue
            deadline = self.beam_capture.gate.deadline
            if deadline is not None and self.clock() >= deadline:
                self._report_beam_capture_result(self.beam_capture.expire(now=self.clock()))
                continue
            rearm_deadline = self.beam_capture.gate.rearm_deadline
            if rearm_deadline is not None and self.clock() >= rearm_deadline:
                self.beam_capture.complete_rearm(now=self.clock())
                continue
            try:
                deadlines = [value for value in (deadline, rearm_deadline) if value is not None]
                if deadlines:
                    wait = max(0.001, min(0.1, min(deadlines) - self.clock()))
                elif captured is not None:
                    wait = 0.1
                else:
                    # With no capture and nothing timed there is nothing to poll: this woke ten
                    # times a second for the life of the app. The flag is
                    # raised before the state is read again, and _handle_beam_input changes the
                    # state before it reads the flag, so a capture starting now always wakes it.
                    self._beam_results_resting = True
                    gate = self.beam_capture.gate
                    if (self.stop_event.is_set() or self.beam_capture.context is not None
                            or gate.deadline is not None or gate.rearm_deadline is not None):
                        continue
                    wait = None
                item = self._beam_results.get(timeout=wait)
            except queue.Empty:
                continue
            finally:
                self._beam_results_resting = False
            if item[0] == "finish":
                self._report_beam_capture_result(dataclasses.replace(
                    self.beam_capture.finish(now=item[1]), intervention_epoch=item[2]))
            elif item[0] == 'feedback':
                self._report_beam_capture_result(item[1])

    def _report_beam_capture_result(self, result):
        endpoint = self.beam_endpoint
        callback = self.on_beam_capture_result
        if callback is not None:
            try:
                callback(result)
            except Exception:
                self.logger.exception("Beam capture result callback failed")
        if result.shape and endpoint is not None and endpoint.runtime is not None:
            status = endpoint.runtime.dispatch_capture(result,
                lambda: self._beam_context(result.context.anchor), send_remote=self._send_beam_capture,
                complete=lambda completed: self._beam_status(completed.status))
            if status != 'accepted': self._beam_status(status)

    def _beam_status(self, status):
        callback = self.on_beam_status
        if callback is not None:
            callback(status)

    def _send_beam_capture(self, result):
        link = self._link_of(result.context.destination_id)
        client = getattr(link, 'beam_client', None)
        menu = client.menu if client is not None else None
        message = self.beam_endpoint.runtime.remote_request(result, menu,
            capability=client.capability if client is not None else None)
        return 'accepted' if message is not None and link.post(message) else 'unsupported_context'

    def stop(self):
        if getattr(self, 'video_service', None) is not None:
            self.video_service.close()
            self.video_service = None
        if getattr(self, 'screen_stream_service', None) is not None:
            self.screen_stream_service.close()
        dissolve = getattr(self, "cursor_dissolve", None)
        if dissolve is not None:
            dissolve.finish()
        cancel_routes = getattr(getattr(self, "responder", None), "cancel_key_routes", None)
        if cancel_routes is not None:
            cancel_routes()

        self._headless_viewer_pump_token = None
        self._headless_emergency("stopped")
        if self.headless_service is not None:
            try:
                self.headless_service.stop()
            except (AttributeError, RuntimeError):
                self.logger.exception("Could not stop the opted-in headless session")
        if self._headless_session_state is not None:
            self._headless_session_state.stop()
            self._headless_session_state = None
        if self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.close()
        if self.audio_service is not None:
            self.audio_service.close()
        awdl = getattr(self, "awdl_controller", None)
        if awdl is not None:
            awdl.stop()
        app_beam_feature = getattr(self, 'app_beam_feature', None)
        if app_beam_feature is not None:
            app_beam_feature.close()
        self.cancel_beam_capture("disabled")
        self.local_actions.cancel()
        self.idle_pointer.cancel()
        self._return_local()
        if getattr(self, "file_drag", None) is not None:
            self.file_drag.close()
        self.file_transfers.close()
        # The let-go and what is ahead of it may be waiting behind a clipboard read: sent first.
        deadline = time.monotonic() + 1.0
        while (self._clip_wait or self._pasteboard_busy) and time.monotonic() < deadline:
            time.sleep(0.01)
        for link in list(self.links.values()):
            link.flush(0.3)
        self._beam_results_resting = False
        self._outbound_resting = False
        self.stop_event.set()
        self._clear_stopped_retry()
        # Enqueue unconditionally: shutdown can race the worker's transition to rest.
        for pending, wake in ((self._beam_results, ("wake",)), (self.outbound, _OUTBOUND_WAKE)):
            try:
                pending.put_nowait(wake)
            except queue.Full:
                pass
        for link in list(self.links.values()):
            link.stop()
        run_loop = self.tap_run_loop
        if run_loop is not None:
            try:
                self.quartz.CFRunLoopStop(run_loop)
            except Exception:
                self.logger.exception("failed to stop the event-tap run loop")
        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(timeout=1.5)

    def update_config(self, cfg):
        self._reset_local_screens()
        self._return_local()
        self._step(lambda owner: owner.set_input_mode(getattr(cfg, "input_mode", "both")))
        with self._cfg_lock:
            self.cfg = cfg
        sources_changed = getattr(self.responder, "input_sources_changed", None)
        if sources_changed is not None:
            sources_changed()
        routes_changed = getattr(self.responder, "key_routes_changed", None)
        if routes_changed is not None:
            routes_changed()
        sync_changed = getattr(self.responder, "keyboard_sync_changed", None)
        if sync_changed is not None:
            sync_changed()
        self.local_actions.replace(cfg.virtual_desktops)
        frame_clock.set_divisor(effects.frame_divisor(cfg.crossing.get("frame_rate")))
        self.trigger_code = KEY_NAME_TO_CODE[cfg.trigger_key]
        self.last_trigger_down = 0.0
        self.trigger_suppressed = False
        self.translator.modifier_down.clear()
        self.translator.printable_down.clear()
        self.translator.dead_keys.reset()
        self.translator.remote_caps_lock = None
        self.translator.reset_mouse_accumulators()
        self._fn_language.reset()
        if not getattr(cfg, "keyboard_sync", False):
            self._keyboard_sync.shortcuts.clear()
        self.escape_home.set_enabled(bool(getattr(cfg, "escape_home", False)))
        self._escape_home_swallowed = False
        awdl = getattr(self, "awdl_controller", None)
        if awdl is not None:
            awdl.set_enabled(bool(getattr(cfg, "disable_awdl_while_linked", False)))
        with self._owner_lock:
            self.owner.set_shared_pointer_mode(bool(getattr(cfg, "shared_pointer_mode", False)))
        self.ignore_gate.configure(cfg.ignored_inputs, mouse_only=cfg.mouse_only or cfg.input_mode == "mouse")
        if self._memory is not None:
            self._memory.follow(cfg)
        self.crossing = self._crossing_engine()
        self._refresh_shake()
        self._crossing_failed = False
        self._drain_outbound()
        self._clear_stopped_retry()
        self._sync_links()
        # A link made to an address that is no longer the saved one goes, and comes back to the new.
        for link in list(self.links.values()):
            entry = link.entry()
            if link.live() and entry is not None and link.dialled != (entry.get("host"), entry.get("port")):
                link.drop(tr("Settings saved; reconnecting"))
            if self.started and not self.stop_event.is_set() and self._link_stopped(link):
                link.start()
            else:
                link.refresh()
        self.connection_status = tr("Settings saved; reconnecting")
        self.logger.info("settings updated; redirect mode returned to local")
        self.files_settings_changed()

    def apply_settings(self, cfg):
        """Everything that does not change which PC this is or how it is reached, applied without
        touching the link: the trigger, key map, crossing and how it looks and feels. The settings
        window calls this as each control changes; update_config is for a new address or token,
        which has to reconnect."""
        self.cancel_beam_capture("context_change")
        mode = getattr(cfg, "input_mode", "both")
        if mode != self.owner.input_mode:
            self._return_local()
            self._step(lambda owner: owner.set_input_mode(mode))
        self._reset_local_screens()
        with self._cfg_lock:
            self.cfg = cfg
        sources_changed = getattr(self.responder, "input_sources_changed", None)
        if sources_changed is not None:
            sources_changed()
        routes_changed = getattr(self.responder, "key_routes_changed", None)
        if routes_changed is not None:
            routes_changed()
        sync_changed = getattr(self.responder, "keyboard_sync_changed", None)
        if sync_changed is not None:
            sync_changed()
        self.local_actions.replace(cfg.virtual_desktops)
        frame_clock.set_divisor(effects.frame_divisor(cfg.crossing.get("frame_rate")))
        # No machine's side goes from here: the flat settings only mirror the first machine's, and a
        # new first machine's would be the default. Sides go from the window, one machine at a time
        # (`send_arrangement`), and with every link that comes up.
        self.trigger_code = KEY_NAME_TO_CODE[cfg.trigger_key]
        if "shortcut" not in cfg.crossing.get("methods", ()):
            self.last_trigger_down = 0.0
            self.trigger_suppressed = False
        self.ignore_gate.configure(cfg.ignored_inputs, mouse_only=cfg.mouse_only or cfg.input_mode == "mouse")
        if self._memory is not None:
            self._memory.follow(cfg)
        self.crossing = self._crossing_engine()
        self._refresh_shake()
        if self.redirecting:
            self._follow_caps_lock(self.owner.on)
        if not getattr(cfg, "keyboard_sync", False):
            self._fn_language.reset()
            self._keyboard_sync.shortcuts.clear()
        self.escape_home.set_enabled(bool(getattr(cfg, "escape_home", False)))
        self._escape_home_swallowed = False
        awdl = getattr(self, "awdl_controller", None)
        if awdl is not None:
            awdl.set_enabled(bool(getattr(cfg, "disable_awdl_while_linked", False)))
        with self._owner_lock:
            self.owner.set_shared_pointer_mode(bool(getattr(cfg, "shared_pointer_mode", False)))
        self._crossing_failed = False
        self.refresh_display_peers()

    def _refresh_shake(self):
        with self.book.lock:
            settings = self.book._load() or {}
            enabled = profiles.shake_on(settings) if "crossing_own" in settings else True
            sensitivity = profiles.shake_sensitivity(settings) if "crossing_own" in settings else 100
        enabled = enabled and getattr(self.cfg, "input_mode", "both") != "keyboard"
        self.shake.set_stroke(shake.stroke_at_sensitivity(shake.STROKE_MAC, sensitivity))
        if enabled != self._shake_enabled:
            self._shake_enabled = enabled
            if enabled and self.redirecting:
                self.shake.arm(self.clock())
                with self._shake_presses_lock:
                    self.shake.held(self.clock(), bool(self._shake_presses))
            else:
                self.shake.disarm()

    def _shake_input_event(self, event_type, event):
        quartz = self.quartz
        if event_type in (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp, quartz.kCGEventFlagsChanged):
            code = quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventKeycode)
            down = event_type == quartz.kCGEventKeyDown
            if event_type == quartz.kCGEventFlagsChanged:
                down = False if code == CAPS_LOCK_KEY_CODE else self.translator._modifier_transition(code, event)
            press = ("key", code)
        else:
            button = self.translator.button_of(event_type, event)
            if button is None:
                if event_type in (quartz.kCGEventLeftMouseDragged, quartz.kCGEventRightMouseDragged,
                                  quartz.kCGEventOtherMouseDragged) and getattr(self, "file_drag", None) is not None:
                    self.file_drag.wake()
                if event_type == quartz.kCGEventScrollWheel:
                    self.shake.scroll(self.clock())
                return
            press, down = ("button", button[0]), button[1]
        with self._shake_presses_lock:
            if down:
                self._shake_press_seq += 1
                self._shake_presses[press] = self._shake_press_seq
                if press == ("button", "left") and getattr(self, "file_drag", None) is not None:
                    self.file_drag.prepare()
            else:
                self._shake_presses.pop(press, None)
            self.shake.held(self.clock(), bool(self._shake_presses))

    def _shake_reconcile_input_state(self):
        """Keep only the presses still physically down: their releases while a peer drove this Mac
        never reached the tap."""
        quartz, source = self.quartz, self.quartz.kCGEventSourceStateHIDSystemState
        numbers = {"left": 0, "right": 1, **{name: number for number, name in WIRE_OTHER_BUTTONS.items()}}

        def down(kind, value):
            if kind == "key":
                return quartz.CGEventSourceKeyState(source, value)
            return quartz.CGEventSourceButtonState(source, numbers[value] if value in numbers else int(value) - 1)

        with self._shake_presses_lock:
            presses = self._shake_presses.copy()
        released = {press: seq for press, seq in presses.items() if not down(*press)}
        with self._shake_presses_lock:
            # HID polling must not erase a fresh down delivered meanwhile by the tap.
            for press, seq in released.items():
                if self._shake_presses.get(press) == seq:
                    del self._shake_presses[press]
            self.shake.held(self.clock(), bool(self._shake_presses))

    def _shake_motion(self, dx, dy):
        if not self.pointer_redirecting or not self._shake_enabled or not self.shake.motion(self.clock(), dx, dy):
            return False
        peer = self.owner.on
        name = self._name_of(peer)
        self.set_redirecting(False, came_home=True)
        self.home_hold.motion(self.clock())
        self._shook = True
        on_shake = getattr(self, "on_shake", None)
        if callable(on_shake):
            AppHelper.callAfter(on_shake, self._pointer_location())
        # Off the event tap: a settings write in its callback could outlast the tap's timeout.
        threading.Thread(target=self._shake_notice, args=(name,), name="Beamer-shake-notice", daemon=True).start()
        return True

    def _shake_notice(self, name):
        """The first three shakes say what happened and where to turn it off."""
        with self.book.lock:
            settings = copy.deepcopy(self.book._load())
            count = settings.get("shake_notices", 0)
            count = count if type(count) is int and count >= 0 else 0
            if count < 3:
                settings["shake_notices"] = count + 1
                self.book._save(settings)
        if count < 3:
            self._alert(tr("Beamer"), tr("Input returned from {name}. Change Shake to come home on Crossing.").format(name=name))
        self.logger.info("shook home from %s", name)

    def set_redirecting(self, value, edge=None, offset=None, came_home=True, peer=None, reason=None,
                        display=None, side=None, display_peer=None, notch_return=None):
        """`edge` and `offset` are the edge of the other machine and fraction along it a
        crossing arrives at; absent for the shortcut, when it leaves its pointer where it is.
        `peer` is the machine to send input to: a zone's, or one a menu names; without it, the
        machine the shortcut picks (core/ways.py).

        Input coming home this way is a switch, the shortcut or the menu, and says so through
        on_crossing as "home" with where the pointer is, for the arrival that shows it.
        `came_home` is False for the ways back that show their own: a crossing that lands here
        (it arrives through the owner as a `switch`), and another machine taking this Mac over."""
        value = bool(value)
        if value and self._display_peer_visit is not None and display_peer is None:
            self.deactivate_display_peer()
        onward = value and self.redirecting and peer is not None and peer != self.owner.on
        if value != self.redirecting or onward:
            self._beam_route_generation += 1
            self.cancel_beam_capture("route_change")
        if not value:
            self._go_generation += 1
        if value == self.redirecting and not onward:
            return False
        if value:
            # A menu naming another machine while input is away moves it straight there (WIRE.md
            # section 5, "Moving input"): the owner lets go of the one it leaves in the same route.
            return self._redirect(edge, offset, peer, reason=reason, display=display, side=side,
                                  display_peer=display_peer, notch_return=notch_return)
        self._return_local()
        self.logger.info("input returned to this Mac")
        if came_home:
            display, centering = self._shortcut_landing()
            if return_edge.should_centre_arrival(centering, via_edge=False):
                self.center_pointer(display)
            pin = self._capture_cursor_pin_point()
            if pin is not None:
                self._notify_crossing("home", crossing.Step(pin=(pin[0], pin[1])))
        return True

    def _cannot_reach(self, peer):
        """Why a switch to `peer` cannot start, in the words its link last used."""
        link = self._link_of(peer)
        if link is None or link is self._primary_link:
            status = self.connection_status
        else:
            status = link.status or tr("Waiting to connect")
        name = self._name_of(peer) if peer else None
        return status if not name or name in status else f"{name}: {status}"

    def _redirect(self, edge, offset, peer=None, reason=None, display=None, side=None, display_peer=None,
                  notch_return=None):
        self.logger.info("crossing start method=%s edge=%s",
                         reason if reason in ("edge", "shortcut", "menu") else ("edge" if edge in crossing.EDGES else "shortcut"),
                         edge if edge in crossing.EDGES else "none")
        peer = peer or self._shortcut_peer()
        link = self._peers_up.get(peer) if peer else None
        if link is None or not link.live():
            self.logger.info("crossing result=refused reason=not_connected")
            self.logger.warning("cannot redirect: %s is not connected", self._name_of(peer) if peer else "the other machine")
            self._alert("Beamer", tr("Cannot switch — {status}").format(status=self._cannot_reach(peer)))
            return False
        barred = self._barred_here(peer)
        if barred is not None:
            self.logger.info("crossing result=refused reason=%s", barred)
            if barred == "secure_input":
                self._alert("Beamer", self._secure_input_refusal())
            return False
        shared_allowed = getattr(self, "_shared_driving_allowed", None)
        if self.receiving and not (shared_allowed is not None and shared_allowed()):
            if display_peer is not None:
                self.logger.info("crossing result=refused reason=display_peer_driven")
                self._alert("Beamer", crossing_gate.explanation("driven", self._name_of(peer)))
                return False
            # Driven, so this Mac sends its owner home first and drives once the owner has let go
            # (the responder ends it by force after a second): a machine never does both.
            send_home = self.send_peer_home
            if send_home is not None and send_home():
                self.logger.info("crossing result=deferred reason=letting_go")
                self._go_after_let_go(edge, offset, peer=peer, display=display, side=side, notch_return=notch_return)
                return True
            self.logger.info("crossing result=refused reason=driver_unreachable")
            self.logger.warning("cannot redirect: another machine is driving this Mac and cannot be reached")
            self._alert("Beamer", crossing_gate.explanation("driven", self._name_of(peer)))
            return False
        if not self._may_send(peer):
            self.logger.info("crossing result=refused reason=send_disabled")
            self._alert("Beamer", crossing_gate.explanation("disabled", self._name_of(peer)))
            self.logger.info("cannot redirect: sending this Mac's input to %s is switched off", self._name_of(peer))
            return False
        self.redirect_started_at = self.clock()
        reverse = peer in getattr(self, "_reverse_peers", ())
        if reverse and display_peer is not None:
            return False
        if not reverse:
            self._note_clipboard()
        self._move_reason = reason or ("edge" if edge is not None else "shortcut")
        try:
            mode = "mouse" if reverse else getattr(self.cfg, "input_mode", "both")
            def go(owner):
                actions = owner.set_input_mode(mode) if reverse or owner.on in getattr(self, "_reverse_peers", ()) else []
                actions += owner.go(peer, edge, offset, display=display, side=side,
                                    **({"display_peer": display_peer} if display_peer is not None else {}),
                                    **({"notch_return": notch_return} if notch_return is not None else {}))
                if reverse and not owner.away:
                    actions += owner.set_input_mode(getattr(self.cfg, "input_mode", "both"))
                return actions
            self._step(go)
        finally:
            self._move_reason = None
        if not self.redirecting or self.owner.on != peer:
            if self.owner.held_back(peer):
                self.logger.info("crossing result=refused reason=held_back")
                self._alert("Beamer", crossing_gate.explanation("held", self._name_of(peer)))
            return False
        responder = self.responder
        exclusively_driven = (
            responder is not None
            and (getattr(responder, "exclusive_driven", responder.driven)
                 if getattr(self.cfg, "shared_pointer_mode", False) else responder.driven)
        )
        if exclusively_driven:
            # A take on this Mac was being decided as this Mac's own began: it won the race, so
            # this Mac's input goes home (WIRE.md section 4, "a machine never drives and is driven at once").
            self.logger.info("crossing result=refused reason=driver_race")
            self._alert("Beamer", crossing_gate.explanation("driven", self._name_of(peer)))
            self.logger.warning("another machine took this Mac as it began to drive; input comes home")
            self._return_local()
            return False
        return True

    def _go_after_let_go(self, edge, offset, step=None, peer=None, reason=None, display=None, side=None,
                         notch_return=None):
        if self._letting_go:
            self.logger.info("crossing result=refused reason=let_go_pending")
            return
        self._letting_go = True
        generation = self._go_generation

        def wait_then_go():
            try:
                end = time.monotonic() + LET_GO_WAIT_SECONDS
                while self.receiving and not self.stop_event.is_set() and time.monotonic() < end:
                    self.stop_event.wait(0.02)
                if generation != self._go_generation:
                    self.logger.info("crossing result=refused reason=cancelled")
                    self._drag19_trace_owner_state("deferred_ownership_result", request="set_redirecting",
                                                   reply=False, refusal="cancelled", peer=peer, edge=edge,
                                                   **self._drag19_pending_owner_trace_fields(peer, edge))
                    return
                if self.receiving or self.stop_event.is_set():
                    refusal = "stopped" if self.stop_event.is_set() else "let_go_timeout"
                    self.logger.info("crossing result=refused reason=%s", refusal)
                    self.logger.warning("the machine driving this Mac did not let go; the move is dropped")
                    if refusal == "let_go_timeout":
                        self._alert("Beamer", crossing_gate.explanation("driven", self._name_of(peer)))
                    self._drag19_trace_owner_state("deferred_ownership_result", request="set_redirecting",
                                                   reply=False, refusal=refusal, peer=peer, edge=edge,
                                                   **self._drag19_pending_owner_trace_fields(peer, edge))
                    return
                switched = self.set_redirecting(True, edge, offset, peer=peer, reason=reason,
                                                display=display, side=side, notch_return=notch_return)
                self._drag19_trace_owner_state("deferred_ownership_result", request="set_redirecting",
                                               reply=switched, peer=peer, edge=edge,
                                               **self._drag19_pending_owner_trace_fields(peer, edge))
                if switched and step is not None:
                    self._notify_crossing("cross", step)
            finally:
                self._letting_go = False
                pending = self._drag19_pending_owner_request
                if pending is not None and pending.get("edge") == edge and pending.get("peer") == peer:
                    self._drag19_pending_owner_request = None

        threading.Thread(target=wait_then_go, name="Beamer-let-go", daemon=True).start()

    def _return_local(self):
        """Every way input comes back to this Mac ends here: the switch home,
        a dropped link, a crashed worker, a disabled tap, a settings change.
        The cursor association is the part that must not be skipped -- a
        path that only cleared `redirecting` left the pointer decoupled from
        the hand, frozen on screen while the keyboard already worked. The machine the
        input was on is told too, while its link is up: it keeps treating this Mac as
        driving, with whatever keys it was holding still down, until it hears
        otherwise. On a dead link the responder hands back by itself."""
        dissolve = getattr(self, "cursor_dissolve", None)
        if dissolve is not None:
            dissolve.finish()
        self._headless_emergency("local_return")
        if getattr(self, "file_drag", None) is not None:
            self.file_drag.service.source_home()
        effects = []
        taken = False
        try:
            with self._owner_lock:
                if getattr(self.owner, "resuming", None) is not None:
                    effects = self._execute(self.owner.cancel_resume())
                else:
                    effects = self._execute(self.owner.go(None) if self.owner.away else [])
                self._effects_lock.acquire()
                taken = True
        except Exception:
            self.logger.exception("telling the other machine its input is home failed")
        if not taken:
            self._effects_lock.acquire()
        try:
            self._apply_effects(effects)
        finally:
            try:
                self._local_cleanup()
            finally:
                self._effects_lock.release()

    def _local_cleanup(self):
        recovery = self._display_peer_recovery
        if self._display_peer_visit is not None:
            self.display_peers.cancel()
            self._display_peer_visit = None
            self._display_peer_recovery = None
            self._display_peer_engine.reset()
            self._display_peer_engine.start_grace(self.clock())
        if recovery is not None:
            self._warp_cursor_to(recovery)
        self.local_actions.cancel()
        self._local_action_pointer = None
        self.redirecting = False
        self.translator.dead_keys.reset()
        self.translator.remote_caps_lock = None
        self._fn_language.reset()
        self.escape_home.reset()
        self._set_cursor_follows_mouse(True)
        self.cursor_pin_point = None
        self.translator.reset_mouse_accumulators()
        self.ignore_gate.reset()
        self.crossing.reset()
        self._reset_local_screens()
        notify_audio = getattr(self, "_notify_audio_focus", None)
        if notify_audio is not None:
            notify_audio(None)

    def set_receiving(self, value):
        """Another machine has taken input on this Mac, or given it back. Input is
        returned to this Mac's own hardware first: whatever the owner is about to
        do with the pointer, it must not read as a push against the edge."""
        value = bool(value)
        if value == self.receiving:
            return
        self.local_actions.cancel()
        self._reset_local_screens()
        if value and self.redirecting and not self._shared_driving_allowed():
            self.set_redirecting(False, came_home=False)
        self.receiving = value
        self.crossing.reset()
        if value:
            self.idle_pointer.cancel()
            if not self.redirecting:
                self._notify_audio_focus(None)
        else:
            self._shake_reconcile_input_state()
            # A press made while the peer drove this Mac woke nothing; one still held now needs the tick.
            if ("button", "left") in self._shake_presses and getattr(self, "file_drag", None) is not None:
                self.file_drag.prepare()
            if not self.stop_event.is_set() and self.cfg.hide_idle_pointer:
                self.idle_pointer.driver_left()

    def toggle_pause(self):
        link = self._peers_up.get(self.owner.on)
        cap = protocol.CROSSING_HOLD_CAPABILITY
        supported = link is not None and cap in link.caps and cap in link._own_caps
        self._step(lambda state: state.toggle_crossing_hold(supported))
        self.crossing.reset()
        self.local_actions.cancel()
        if self.responder is not None:
            self.responder.crossing_hold_changed()
        return self.crossing_paused

    def set_escape_home(self, enabled, on_escape=None):
        """Configure triple-Esc come-home; off until opted in."""
        self.escape_home.set_enabled(bool(enabled))
        self._escape_home_swallowed = False
        if on_escape is not None:
            self.on_escape_home = on_escape

    def _pointer_location(self):
        x, y = self.quartz.CGEventGetLocation(self.quartz.CGEventCreate(None))
        return round(x), round(y)

    def _enqueue_control(self, message):
        """Queue a message the event tap made itself, which must never block. Best-effort: a
        momentarily full queue drops it (logged)."""
        try:
            self.outbound.put_nowait(message)
        except queue.Full:
            self.logger.error("outbound queue full; dropped control message %r", message.get("type"))

    def _leave_park_point(self, pointer=None):
        """Centre of the display `pointer` left from, in Quartz points."""
        displays = self._current_displays()
        if displays:
            monitors = [
                return_edge.Rect(
                    int(round(d[0])), int(round(d[1])),
                    max(1, int(round(d[2] - d[0]))),
                    max(1, int(round(d[3] - d[1]))),
                )
                for d in displays
            ]
        else:
            bounds = self._current_desktop_bounds()
            monitors = [
                return_edge.Rect(
                    int(round(bounds[0])), int(round(bounds[1])),
                    max(1, int(round(bounds[2] - bounds[0]))),
                    max(1, int(round(bounds[3] - bounds[1]))),
                )
            ]
        point = (int(round(pointer[0])), int(round(pointer[1]))) if pointer is not None else None
        parked = return_edge.leave_park_position(monitors, point)
        return (float(parked[0]), float(parked[1])) if parked is not None else pointer

    def _capture_cursor_pin_point(self):
        """Snapshot the cursor's current location as the point that will be
        warped back to for the rest of this redirect session (see
        _warp_cursor_to_pin). Returns None -- logged once -- if Quartz can't
        tell us where the cursor is; callers must treat that as "no pinning
        available" rather than raise, the same fail-open posture as the rest
        of this module's Quartz calls."""
        try:
            probe = self.quartz.CGEventCreate(None)
            return self.quartz.CGEventGetLocation(probe)
        except Exception:
            self.logger.exception("failed to capture the cursor pin point")
            return None

    def _set_cursor_follows_mouse(self, follows):
        try:
            status = self.quartz.CGAssociateMouseAndMouseCursorPosition(follows)
        except Exception:
            self.logger.exception("failed to toggle local cursor association")
            return
        self.logger.debug("CGAssociateMouseAndMouseCursorPosition(%s) returned status %r", follows, status)
        # CGAssociateMouseAndMouseCursorPosition's return value was
        # previously ignored outright, which is how a macOS version where
        # this call is silently ineffective (see _warp_cursor_to_pin, the
        # belt-and-braces compensation for exactly that) went unnoticed.
        # Logged once -- not every redirect toggle -- purely as a
        # diagnostic breadcrumb.
        if not self._cursor_assoc_status_logged:
            self._cursor_assoc_status_logged = True
            self.logger.info(
                "CGAssociateMouseAndMouseCursorPosition(%s) returned status %r (0 == success; logged once per run)",
                follows,
                status,
            )

    def _warp_cursor_to_pin(self):
        """Belt-and-braces compensation for CGAssociateMouseAndMouseCursorPosition
        not holding on every macOS version: forcibly snap the (still
        Association-decoupled, in theory) local cursor back to the pinned
        point after every captured mouse move/drag while redirecting, so it
        cannot visibly wander even when the association call was a no-op."""
        point = self.cursor_pin_point
        if point is None:
            return
        try:
            status = self.quartz.CGWarpMouseCursorPosition(point)
        except Exception:
            self.logger.exception("failed to warp the cursor back to the pin point")
            return
        if status != 0 and not self._cursor_warp_error_logged:
            self._cursor_warp_error_logged = True
            self.logger.warning("CGWarpMouseCursorPosition returned error %r", status)

    def _file_offered(self, row):
        peer = self._name_of(protocol.id_text(bytes.fromhex(row["peer"])))
        message = (tr("{peer} dropped {name}. Open Transfers to check progress or accept the transfer.")
                   if row.get("dropped") else
                   tr("{peer} wants to send {name}. Accept it on the Transfers page."))
        self._alert(core_alpha.titled("Beamer"), message.format(peer=peer, name=row["name"]))

    def _file_receive_consent(self, row):
        if self.on_file_receive_consent is not None:
            self.on_file_receive_consent(row)

    def _file_send_notice(self, row):
        peer = self._name_of(protocol.id_text(bytes.fromhex(row["peer"])))
        message = send_status_text(row["state"], peer, row["error"])
        if self._transfer_notices.allow(message):
            self._alert(core_alpha.titled("Beamer"), message)

    def _alert(self, title, message):
        callback = self.on_user_alert
        if callback is None:
            return
        try:
            callback(title, message)
        except Exception:
            self.logger.exception("on_user_alert callback failed")

    def _ssh_notice(self, kind, detail):
        # macOS always has `open`, so only a failed launch reaches here.
        self._alert("Beamer", tr("Could not open a terminal for {target}").format(target=detail))

    @staticmethod
    def _launch_ssh(argv, flags):
        subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, creationflags=flags)
        return "accepted"

    def _thread_entry(self, name, target):
        try:
            target()
        except BaseException:
            self._return_local()
            self.logger.exception("background thread %s crashed; input forced local", name)

    def _event_tap_worker(self):
        with objc.autorelease_pool():
            self._run_event_tap()

    def _input_thread_entry(self):
        try:
            self._event_tap_worker()
        except BaseException as exc:
            with self.capture_lock:
                self.event_tap = None
                if not self._capture_permissions_changed:
                    self.input_error = str(exc) or type(exc).__name__
            self._return_local()
            self.logger.exception("input capture stopped; input forced local")
        finally:
            cancel_routes = getattr(getattr(self, "responder", None), "cancel_key_routes", None)
            if cancel_routes is not None:
                cancel_routes()
            with self.capture_lock:
                self.event_tap = self.tap_source = self.tap_run_loop = None
                self.tap_ready.set()
                if self.capture_thread is threading.current_thread():
                    self.capture_thread = None
            self._capture_status_changed()

    def _run_event_tap(self):
        # The permissions refresh can start capture before the link workers.
        if not self.started:
            self._waiting_for_interior_motion = True
            self._return_local()
        quartz = self.quartz
        event_types = (
            quartz.kCGEventKeyDown,
            quartz.kCGEventKeyUp,
            quartz.kCGEventFlagsChanged,
            quartz.kCGEventMouseMoved,
            quartz.kCGEventLeftMouseDragged,
            quartz.kCGEventRightMouseDragged,
            quartz.kCGEventOtherMouseDragged,
            quartz.kCGEventLeftMouseDown,
            quartz.kCGEventLeftMouseUp,
            quartz.kCGEventRightMouseDown,
            quartz.kCGEventRightMouseUp,
            quartz.kCGEventOtherMouseDown,
            quartz.kCGEventOtherMouseUp,
            quartz.kCGEventScrollWheel,
        )
        event_mask = 0
        for event_type in event_types:
            event_mask |= quartz.CGEventMaskBit(event_type)
        # Gesture events (pinch/swipe/etc., see gestures.py) have no public
        # kCGEventType* constant, so there is nothing to pass to
        # CGEventMaskBit -- these are the private NSEventType raw values,
        # bit-shifted directly. Harmless to request even if this macOS
        # version never delivers them (best-effort only); SmartMagnify's
        # value (32) needs the shift done in Python's arbitrary-precision
        # ints rather than a 32-bit C bitwise-or, hence not routed through
        # CGEventMaskBit here.
        for gesture_type in gestures.GESTURE_EVENT_TYPES:
            event_mask |= 1 << gesture_type
        # Media/volume keys arrive as NSSystemDefined, which likewise has no
        # public kCGEventType constant (see media_keys.py).
        event_mask |= 1 << media_keys.NX_SYSDEFINED_EVENT_TYPE
        tap = source = run_loop = None
        try:
            tap = quartz.CGEventTapCreate(
                quartz.kCGSessionEventTap,
                # Let scroll processors such as Mos consume the wheel and post their frames first.
                quartz.kCGTailAppendEventTap,
                quartz.kCGEventTapOptionDefault,
                event_mask,
                self.tap_callback_ref,
                None,
            )
            if tap is None:
                raise RuntimeError("CGEventTapCreate failed")
            source = quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
            if source is None:
                raise RuntimeError("CFMachPortCreateRunLoopSource failed")
            run_loop = quartz.CFRunLoopGetCurrent()
            self.tap_source = source
            self.tap_run_loop = run_loop
            quartz.CFRunLoopAddSource(run_loop, source, quartz.kCFRunLoopCommonModes)
            quartz.CGEventTapEnable(tap, True)
            self._drag19_install_annotated_tap(run_loop)
            with self._capture_activation_lock, self.capture_lock:
                self.input_error = None
                self._capture_permissions_changed = False
                self.event_tap = tap
                self.tap_ready.set()
            self._capture_status_changed()
            quartz.CFRunLoopRun()
            if not self.stop_event.is_set():
                raise RuntimeError("event-tap run loop exited unexpectedly")
        except BaseException:
            self.tap_ready.set()
            raise
        finally:
            if self._drag19_annotated_source is not None:
                quartz.CFRunLoopRemoveSource(self.tap_run_loop, self._drag19_annotated_source,
                                            quartz.kCFRunLoopCommonModes)
                self._drag19_annotated_source = None
            if self._drag19_annotated_tap is not None:
                quartz.CFMachPortInvalidate(self._drag19_annotated_tap)
                self._drag19_annotated_tap = None
            if tap is not None:
                with self.capture_lock:
                    if self.event_tap is tap:
                        self.event_tap = None
                if run_loop is not None:
                    quartz.CFRunLoopRemoveSource(run_loop, source, quartz.kCFRunLoopCommonModes)
                quartz.CFMachPortInvalidate(tap)

    def _drag19_install_annotated_tap(self, run_loop):
        quartz = self.quartz
        try:
            mask = 0
            for kind in (quartz.kCGEventLeftMouseDown, quartz.kCGEventLeftMouseUp,
                         quartz.kCGEventLeftMouseDragged, quartz.kCGEventMouseMoved):
                mask |= quartz.CGEventMaskBit(kind)
            tap = quartz.CGEventTapCreate(
                quartz.kCGAnnotatedSessionEventTap, quartz.kCGTailAppendEventTap,
                quartz.kCGEventTapOptionListenOnly, mask, self._drag19_annotated_callback_ref, None)
            if tap is None:
                self.logger.warning("DRAG19 annotated tap unavailable")
                return
            self._drag19_annotated_tap = tap
            source = quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
            if source is None:
                quartz.CFMachPortInvalidate(tap)
                self._drag19_annotated_tap = None
                self.logger.warning("DRAG19 annotated tap source unavailable")
                return
            self._drag19_annotated_source = source
            quartz.CFRunLoopAddSource(run_loop, source, quartz.kCFRunLoopCommonModes)
            quartz.CGEventTapEnable(tap, True)
        except Exception:
            self.logger.warning("DRAG19 annotated tap setup failed", exc_info=True)

    def _drag19_annotated_callback(self, proxy, event_type, event, refcon):
        try:
            quartz = self.quartz
            if event_type in (quartz.kCGEventTapDisabledByTimeout, quartz.kCGEventTapDisabledByUserInput):
                if self._drag19_annotated_tap is not None:
                    quartz.CGEventTapEnable(self._drag19_annotated_tap, True)
                return event
            if self.clock() < self._drag19_trace_until:
                transition = event_type in (quartz.kCGEventLeftMouseDown, quartz.kCGEventLeftMouseUp)
                if transition:
                    self._drag19_annotated_moves = 0
                else:
                    self._drag19_annotated_moves += 1
                if transition or self._drag19_annotated_moves == 1 or self._drag19_annotated_moves % 25 == 0:
                    field = quartz.CGEventGetIntegerValueField
                    point = quartz.CGEventGetLocation(event)
                    self.logger.info(
                        "DRAG19 annotated tap: type=%d injected=%s eventNumber=%d clickState=%d "
                        "sourceState=%d targetPid=%d windowUnder=%d location=(%.0f, %.0f) pressed=%d",
                        event_type, self._was_injected(event), field(event, quartz.kCGMouseEventNumber),
                        field(event, quartz.kCGMouseEventClickState), field(event, quartz.kCGEventSourceStateID),
                        field(event, quartz.kCGEventTargetUnixProcessID),
                        field(event, quartz.kCGMouseEventWindowUnderMousePointer), point.x, point.y,
                        quartz.CGEventSourceButtonState(quartz.kCGEventSourceStateCombinedSessionState, 0))
        except Exception:
            pass
        return event

    def _event_tap_callback(self, proxy, event_type, event, refcon):
        trace_until = self._drag19_trace_until
        if trace_until <= 0 or self.clock() >= trace_until:
            self._drag19_trace_until = 0.0
            self._drag19_trace_sample = False
            try:
                return self._event_tap_callback_inner(proxy, event_type, event, refcon)
            except BaseException:
                cancel_routes = getattr(getattr(self, "responder", None), "cancel_key_routes", None)
                if cancel_routes is not None:
                    cancel_routes()
                self._return_local()
                self.logger.exception("event-tap callback failed; input forced local")
                return event
        trace_sample = self._drag19_trace_begin(event_type, event)
        self._drag19_trace_sample = trace_sample
        try:
            result = self._event_tap_callback_inner(proxy, event_type, event, refcon)
        except BaseException:
            cancel_routes = getattr(getattr(self, "responder", None), "cancel_key_routes", None)
            if cancel_routes is not None:
                cancel_routes()
            self._return_local()
            self.logger.exception("event-tap callback failed; input forced local")
            self._drag19_trace_gate("callback_exception", event_type, event)
            self._drag19_trace_sample = False
            return event
        try:
            self._drag19_trace_gate(
                "tap_return", event_type, event,
                returned="event" if result is event else "none" if result is None else "other")
        except Exception:
            pass
        finally:
            self._drag19_trace_sample = False
        return result

    def _drag19_trace_begin(self, event_type, event):
        """Sample one movement in 25 while retaining every mouse transition."""
        try:
            quartz = self.quartz
            mouse_types = (quartz.kCGEventLeftMouseDown, quartz.kCGEventLeftMouseUp,
                           quartz.kCGEventLeftMouseDragged, quartz.kCGEventMouseMoved)
            if self.clock() >= self._drag19_trace_until or event_type not in mouse_types:
                return False
            transition = event_type in (quartz.kCGEventLeftMouseDown, quartz.kCGEventLeftMouseUp)
            if transition:
                self._drag19_trace_moves = 0
            else:
                self._drag19_trace_moves += 1
            sample = transition or self._drag19_trace_moves == 1 or self._drag19_trace_moves % 25 == 0
            if sample:
                self._drag19_trace_gate("tap_entry", event_type, event)
            return sample
        except Exception:
            return False

    def _drag19_trace_gate(self, reason, event_type, event, **fields):
        """Write caller-attributed, content-free records only while drag tracing is active."""
        trace_until = self._drag19_trace_until
        if trace_until <= 0:
            return
        try:
            if self.clock() >= trace_until:
                self._drag19_trace_until = 0.0
                return
            force = fields.pop("force", False)
            if force:
                count = self._drag19_trace_gate_counts.get(reason, 0) + 1
                self._drag19_trace_gate_counts[reason] = count
                if count != 1 and count % 25:
                    return
            elif not getattr(self, "_drag19_trace_sample", False) and reason != "tap_entry":
                return
            quartz = self.quartz
            point = quartz.CGEventGetLocation(event)
            x, y = point.x, point.y
        except Exception:
            try:
                quartz = self.quartz
                x, y = event.get("location", (None, None))
            except Exception:
                x, y = None, None
        try:
            values = {
                "caller": fields.pop("caller", "mac_app.bridge.KVMController._event_tap_callback"),
                "reason": reason,
                "type": event_type,
                "mark": quartz.CGEventGetIntegerValueField(event, quartz.kCGEventSourceUserData),
                "position": (x, y),
                "delta": (quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaX),
                          quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaY)),
            }
            values.update(fields)
            self.logger.info("DRAG19 crossing trace: %s", values)
        except Exception:
            return

    def _drag19_trace_event_fields(self, event_type, event):
        try:
            point = self.quartz.CGEventGetLocation(event)
            return {
                "type": event_type,
                "mark": self.quartz.CGEventGetIntegerValueField(event, self.quartz.kCGEventSourceUserData),
                "position": (point.x, point.y),
                "delta": (self.quartz.CGEventGetDoubleValueField(event, self.quartz.kCGMouseEventDeltaX),
                          self.quartz.CGEventGetDoubleValueField(event, self.quartz.kCGMouseEventDeltaY)),
            }
        except Exception:
            return {}

    def _drag19_pending_owner_trace_fields(self, peer, edge):
        pending = self._drag19_pending_owner_request
        if pending is None or pending.get("peer") != peer or pending.get("edge") != edge:
            return {}
        return {"trace_id": pending.get("trace_id"), "event": pending.get("event", {})}

    def _drag19_trace_owner_state(self, reason, **fields):
        """Record an asynchronous ownership response without retaining an event-tap object."""
        try:
            if self.clock() >= self._drag19_trace_until:
                return
            count = self._drag19_trace_gate_counts.get(reason, 0) + 1
            self._drag19_trace_gate_counts[reason] = count
            if count != 1 and count % 25:
                return
            values = {
                "caller": "mac_app.bridge.KVMController._drag19_trace_owner_state",
                "reason": reason,
                "owner_on": self.owner.on,
                "redirecting": self.redirecting,
                "receiving": self.receiving,
                "owner_away": self.owner.away,
            }
            values.update(fields)
            self.logger.info("DRAG19 crossing trace: %s", values)
        except Exception:
            return

    def _event_tap_callback_inner(self, proxy, event_type, event, refcon):
        research = getattr(self, 'research', None)
        if research is not None and not self._was_injected(event) and event_type in (
                self.quartz.kCGEventKeyDown, self.quartz.kCGEventMouseMoved,
                self.quartz.kCGEventLeftMouseDown, self.quartz.kCGEventRightMouseDown,
                self.quartz.kCGEventOtherMouseDown, self.quartz.kCGEventScrollWheel,
                self.quartz.kCGEventLeftMouseDragged, self.quartz.kCGEventRightMouseDragged):
            research.activity()
        injected = self._was_injected(event)
        if not injected:
            recording = self._recording_key_event(event_type, event)
            if recording is not None:
                self._last_tap_event_at = self.clock()
                self._last_tap_event_type = event_type
                self._last_tap_disabled_reason = None
                return None if recording else event
        if feature_flags.VM_DISPLAY_ENABLED and self._display_peer_visit is not None and not injected:
            try:
                self.refresh_display_peers(observe=True)
            except Exception:
                self.deactivate_display_peer()
                self.logger.exception("VM viewer observation failed; input returned home")
        result = self._event_tap_input(proxy, event_type, event, refcon)
        # All physical input has one capture path. Unsupported gestures, input-method releases
        # and unnamed buttons must not fall through into a hypervisor's second input path.
        if feature_flags.VM_DISPLAY_ENABLED and not injected and self._display_peer_visit is not None and self.redirecting:
            if event_type in (self.quartz.kCGEventMouseMoved, self.quartz.kCGEventLeftMouseDragged,
                              self.quartz.kCGEventLeftMouseDown, self.quartz.kCGEventLeftMouseUp):
                self._drag19_trace_gate("vm_display_capture", event_type, event,
                                        caller="mac_app.bridge.KVMController._event_tap_callback_inner",
                                        force=True)
            return None
        return result

    def _event_tap_input(self, proxy, event_type, event, refcon):
        try:
            injected = self._was_injected(event)
            traced_mouse = event_type in (self.quartz.kCGEventMouseMoved,
                                          self.quartz.kCGEventLeftMouseDragged,
                                          self.quartz.kCGEventLeftMouseDown,
                                          self.quartz.kCGEventLeftMouseUp)
            if event_type not in (
                self.quartz.kCGEventTapDisabledByTimeout,
                self.quartz.kCGEventTapDisabledByUserInput,
            ):
                self._last_tap_event_at = self.clock()
                self._last_tap_event_type = event_type
                self._last_tap_disabled_reason = None
            if injected:
                self._reset_local_screens()
                if traced_mouse:
                    self._drag19_trace_gate("injected_event", event_type, event,
                                            caller="mac_app.bridge.KVMController._event_tap_input")
            if event_type in (
                self.quartz.kCGEventTapDisabledByTimeout,
                self.quartz.kCGEventTapDisabledByUserInput,
            ):
                self._last_tap_disabled_reason = (
                    "timeout"
                    if event_type == self.quartz.kCGEventTapDisabledByTimeout
                    else "user_input"
                )
                self.cancel_beam_capture("permission_loss")
                cancel_routes = getattr(getattr(self, "responder", None), "cancel_key_routes", None)
                if cancel_routes is not None:
                    cancel_routes()
                # Input is local from here, so the cursor follows the hand
                # again; a re-enabled tap is never a reason to keep it pinned.
                self._return_local()
                self.logger.error("macOS disabled the event tap; input forced local")
                if self.event_tap is not None:
                    self.quartz.CGEventTapEnable(self.event_tap, True)
                    self.check_capture()
                return event
            if not injected:
                route_key = getattr(self, "_route_key_event", None)
                decision = route_key(event_type, event) if route_key is not None else None
                if decision is not None:
                    if traced_mouse:
                        self._drag19_trace_gate("key_route_consumed", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input")
                    return None if decision else event
            if self.beam_capture.gate.is_active and self.receiving:
                self.cancel_beam_capture("context_change")
            if not injected:
                endpoint = self.beam_endpoint
                runtime = None
                if endpoint is not None and endpoint.runtime is not None:
                    runtime = endpoint.runtime
                    if event_type in (self.quartz.kCGEventKeyDown, self.quartz.kCGEventKeyUp,
                                      self.quartz.kCGEventFlagsChanged):
                        code = int(self.quartz.CGEventGetIntegerValueField(event, self.quartz.kCGKeyboardEventKeycode))
                        name = SPECIAL_KEY_NAMES.get(code) or keyboard_layout.char_for(code) or PRINTABLE_KEY_FALLBACKS.get(code)
                        down = (self.translator._modifier_transition(code, event)
                                if event_type == self.quartz.kCGEventFlagsChanged
                                else event_type == self.quartz.kCGEventKeyDown)
                        runtime.physical_input('key', name, down)
                    else:
                        button = self.translator.button_of(event_type, event)
                        if button is not None:
                            runtime.physical_input('button', *button)
                        else:
                            runtime.physical_input()
                    if runtime.input_fenced:
                        if traced_mouse:
                            self._drag19_trace_gate("runtime_input_fenced", event_type, event,
                                                    caller="mac_app.bridge.KVMController._event_tap_input")
                        return event
                beam_result = self._handle_beam_input(event_type, event,
                                                     allow_start=not self.receiving and self._display_peer_visit is None)
                if beam_result is not None and beam_result.capture is not None:
                    self._queue_beam_feedback(beam_result.capture)
                if beam_result is not None and beam_result.disposition == CaptureDisposition.CONSUME:
                    if beam_result.release_pending:
                        try:
                            self._beam_results.put_nowait(("finish", self.clock(),
                                runtime.capture_epoch() if runtime is not None else None))
                        except queue.Full:
                            self.cancel_beam_capture("overflow")
                    if traced_mouse:
                        self._drag19_trace_gate("beam_capture_consumed", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input")
                    return None
            if not self.receiving and not injected:
                self._shake_input_event(event_type, event)
            if not injected:
                button = self.translator.button_of(event_type, event)
                if button is not None and self._mouse_shortcut(*button):
                    if traced_mouse:
                        self._drag19_trace_gate("mouse_shortcut", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input")
                    return None
            if not injected and self._handle_jump_key(event_type, event):
                if traced_mouse:
                    self._drag19_trace_gate("jump_key", event_type, event,
                                            caller="mac_app.bridge.KVMController._event_tap_input")
                return None
            if not injected:
                fn_watcher = getattr(self, "_fn_language", None)
                if fn_watcher is not None:
                    fn_target = self._fn_sync_target()
                    consume_fn, toggle_fn = fn_watcher.feed(event_type, event, enabled=fn_target)
                    if toggle_fn:
                        try:
                            self.outbound.put_nowait({"type": "_toggle_input_language", "target": fn_target})
                        except queue.Full:
                            self._connection_failed(tr("outbound event queue filled"))
                            return event
                    if consume_fn:
                        return None
            if self.receiving and not (self.redirecting and getattr(self, "_shared_driving_allowed", lambda: False)()):
                # The PC is driving this Mac over the other link. Everything
                # passes through untouched: crossing must not read a pointer
                # the PC is moving as a push against this Mac's own edge,
                # which would send input straight back where it came from.
                # The one exception is this Mac's own trigger key, which
                # sends the PC's input home -- so a return edge that never
                # fires cannot strand the PC's mouse here.
                if (
                    event_type in (self.quartz.kCGEventKeyDown, self.quartz.kCGEventKeyUp, self.quartz.kCGEventFlagsChanged)
                    and "shortcut" in self.cfg.crossing.get("methods", ())
                    and not injected
                    and self.quartz.CGEventGetIntegerValueField(event, self.quartz.kCGKeyboardEventKeycode) == self.trigger_code
                ):
                    result = self.translator.key_result(event_type, event, self.trigger_code, {})
                    if result.is_trigger:
                        return self._handle_trigger(result, event)
                # And this Mac's own pointer, which can push through the edge to take it back
                # across; the PC's events carry the injected mark and never reach the edge. Its
                # clicks go the same way, since a click is what resets a push.
                if (
                    event_type not in (self.quartz.kCGEventKeyDown, self.quartz.kCGEventKeyUp, self.quartz.kCGEventFlagsChanged)
                    and event_type != media_keys.NX_SYSDEFINED_EVENT_TYPE
                    and not self.gesture_translator.wants(event_type)
                    and not injected
                ):
                    if traced_mouse:
                        self._drag19_trace_gate("receiving_local_pointer", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input")
                    return self._handle_local_mouse(event_type, event)
                if traced_mouse:
                    self._drag19_trace_gate("receiving_passthrough", event_type, event,
                                            caller="mac_app.bridge.KVMController._event_tap_input")
                return event
            if self.gesture_translator.wants(event_type):
                if self.redirecting and not self.owner.away:
                    self._repair_redirecting_disagreement()
                    if traced_mouse:
                        self._drag19_trace_gate("owner_state_disagreement", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True)
                    return event
                handled = self._handle_gesture_event(event_type, event)
                if handled is None and self.redirecting and not self.owner.away:
                    # Input came home while it was converted: this one is the user's.
                    self._repair_redirecting_disagreement()
                    return event
                return handled
            if event_type == media_keys.NX_SYSDEFINED_EVENT_TYPE:
                if injected:
                    return event
                if self.redirecting and not self.owner.away:
                    self._repair_redirecting_disagreement()
                    return event
                handled = self._handle_system_event(event)
                if handled is None and self.redirecting and not self.owner.away:
                    # Input came home while it was converted: this one is the user's.
                    self._repair_redirecting_disagreement()
                    return event
                return handled
            if injected:
                # One Beamer itself posted for the PC, on its way to an app
                # here.
                return event
            captured_entry = None
            was_in_momentum = getattr(self.translator, "_in_momentum", False)
            if event_type in (
                self.quartz.kCGEventKeyDown,
                self.quartz.kCGEventKeyUp,
                self.quartz.kCGEventFlagsChanged,
            ):
                keycode = self.quartz.CGEventGetIntegerValueField(event, self.quartz.kCGKeyboardEventKeycode)
                result = self.translator.key_result(
                    event_type,
                    event,
                    self.trigger_code if "shortcut" in self.cfg.crossing.get("methods", ()) else None,
                    {},
                    compose=(self.keyboard_redirecting and not self.cfg.mouse_only
                             and ignored.key(keycode) not in self.cfg.ignored_inputs),
                )
                if result.is_trigger:
                    return self._handle_trigger(result, event)
                if keycode == 0x35 and not result.is_down and getattr(self, "_escape_home_swallowed", False):
                    self._escape_home_swallowed = False
                    return None
                if self.redirecting and not self.owner.away:
                    self._repair_redirecting_disagreement()
                    return event
                entry = ignored.key(keycode)
                if keycode in INPUT_METHOD_KEY_CODES and not (self.redirecting and result.is_down):
                    # A tap goes whole on the press. Its release, and the key at home, stay here.
                    return event
                captured = self._captured_press(entry, result.is_down, repeat=result.is_repeat)
                if captured is not None:
                    return None if captured else event
                if result.is_down and not self.keyboard_redirecting:
                    self._remember_press(entry, result.messages, captured=False)
                had = len(result.messages)
                result.messages = self._after_home_presses(result.messages, repeat=result.is_repeat)
                if (self.redirecting and not self.owner.sends("keyboard")
                        and (self.owner.on in getattr(self, "_reverse_peers", ()) or self.__dict__.get("_reverse_nav_keys"))
                        and self._reverse_navigate(result.messages, result.is_down, repeat=result.is_repeat)):
                    return None
                if self.redirecting and not self.owner.sends("keyboard"):
                    if not result.is_down:
                        self.ignore_gate.keeps(entry, False)
                    for message in result.messages:
                        self._enqueue_control(message)
                    return event
                if self.redirecting:
                    kept = self.ignore_gate.keeps(entry, result.is_down)
                    if keycode == CAPS_LOCK_KEY_CODE or keycode in INPUT_METHOD_KEY_CODES:
                        # One event per toggle, always read as down and sent as a press and its
                        # release, so it is a whole press to the gate too: a lone down would pin
                        # its route until input came home, whatever the list said by then.
                        self.ignore_gate.keeps(entry, False)
                    if (keycode == CAPS_LOCK_KEY_CODE and result.is_down and not result.is_repeat
                            and getattr(self.translator, "remote_caps_lock", None) is not None):
                        # Sent on, or kept on this Mac by the ignored list: the letters follow it.
                        self.translator.remote_caps_lock = not self.translator.remote_caps_lock
                    if kept:
                        if result.is_down:
                            self._remember_press(entry, result.messages, captured=False)
                        return event
                    if result.is_down:
                        esc = getattr(self, "escape_home", None)
                        if esc is not None and esc.on_key(self.clock(), is_escape=(keycode == 0x35), is_repeat=result.is_repeat):
                            self._escape_home_swallowed = True
                            peer = self.owner.on
                            self.set_redirecting(False, reason="escape_home")
                            on_escape = getattr(self, "on_escape_home", None)
                            if on_escape is not None and peer is not None:
                                try:
                                    on_escape(peer)
                                except Exception:
                                    self.logger.exception("escape_home callback failed")
                            return None
                elif not result.is_down and self.ignore_gate.keeps(ignored.key(keycode), False):
                    return event
                messages = result.messages
                if had and not messages:
                    # The release of a key pressed here, while the input was home, stays here.
                    return event
                if (result.is_down and self.keyboard_redirecting
                        and any(message["type"] == protocol.MSG_KEYDOWN for message in messages)
                        and not any(message["type"] == protocol.MSG_KEYUP for message in messages)):
                    captured_entry = entry
            else:
                if self.redirecting and not self.owner.away:
                    self._repair_redirecting_disagreement()
                    if traced_mouse:
                        self._drag19_trace_gate("owner_state_disagreement", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True)
                    return event
                button = self.translator.button_of(event_type, event)
                if button is not None:
                    entry = ignored.button(button[0])
                    carried = not button[1] and entry in self._carried_releases
                    captured = self._captured_press(entry, button[1])
                    if captured is not None:
                        if traced_mouse:
                            self._drag19_trace_gate("captured_button_route", event_type, event,
                                                    caller="mac_app.bridge.KVMController._event_tap_input",
                                                    force=True, captured=captured, button=button[0])
                        if captured:
                            # Sent to the peer; a carried release also ends the press here.
                            return event if carried else None
                        return event if self.pointer_redirecting else self._handle_local_mouse(event_type, event)
                if not self.pointer_redirecting:
                    if button is not None:
                        if button[1]:
                            self._remember_press(entry, self.translator.mouse_messages(event_type, event), captured=False)
                            self._home_presses.add(("button", button[0]))
                        else:
                            self.ignore_gate.keeps(entry, False)
                            if ("button", button[0]) in self._home_presses:
                                self._home_presses.discard(("button", button[0]))
                            else:
                                self._enqueue_control({"type": protocol.MSG_MOUSEUP, "data": {"button": button[0]}})
                    return self._handle_local_mouse(event_type, event)
                if button is not None and not button[1] and ("button", button[0]) in self._home_presses:
                    self._home_presses.discard(("button", button[0]))
                    if traced_mouse:
                        self._drag19_trace_gate("home_button_release", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True, button=button[0])
                    return event
                if button is not None and button[1]:
                    self._home_presses.discard(("button", button[0]))
                if button is not None and self.ignore_gate.keeps(ignored.button(button[0]), button[1]):
                    if button[1]:
                        self._remember_press(entry, self.translator.mouse_messages(event_type, event), captured=False)
                    if traced_mouse:
                        self._drag19_trace_gate("ignored_button_gate", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True, button=button[0], down=button[1])
                    return event
                link = self._link_of(self.owner.on)
                cap = protocol.SCROLL_PHASES_CAPABILITY
                phased = (link is not None and cap in link.caps and cap in getattr(link, "_own_caps", ()))
                messages = self.translator.mouse_messages(event_type, event, motion=self._shake_motion, phases=phased)
                if getattr(self, "_shook", False):
                    # The motion that fired the shake belongs to neither machine: input is home now
                    # and the pointer stays where it was captured.
                    self._shook = False
                    if traced_mouse:
                        self._drag19_trace_gate("shake_crossing_consumed", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True)
                    return None
                if button is not None and not messages:
                    # A button the wire has no name for stays on this Mac, as one does on the PC,
                    # rather than being swallowed and reaching neither.
                    if traced_mouse:
                        self._drag19_trace_gate("unnamed_button_passthrough", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True)
                    return event
                if button is not None and button[1]:
                    captured_entry = entry
            if not self.redirecting:
                for message in messages:
                    self._enqueue_control(message)
                if traced_mouse:
                    self._drag19_trace_gate("home_input_passthrough", event_type, event,
                                            caller="mac_app.bridge.KVMController._event_tap_input")
                return event
            explicit_boundary = any(message.get("type") == protocol.MSG_SCROLL
                                    and (message["data"].get("phase") or message["data"].get("momentum"))
                                    for message in messages)
            if (was_in_momentum and not getattr(self.translator, "_in_momentum", False)
                    and not explicit_boundary and hasattr(self.outbound, "mutex")):
                with self.outbound.mutex:
                    while self.outbound.queue and self.outbound.queue[-1].get("type") == protocol.MSG_SCROLL:
                        self.outbound.queue.pop()
            for message in messages:
                try:
                    if getattr(self, "file_drag", None) is not None:
                        self.file_drag.service.source_input(message)
                    self.outbound.put_nowait(message)
                except queue.Full:
                    self._connection_failed(tr("outbound event queue filled"))
                    if traced_mouse:
                        self._drag19_trace_gate("outbound_queue_full", event_type, event,
                                                caller="mac_app.bridge.KVMController._event_tap_input",
                                                force=True)
                    return event
            if traced_mouse:
                self._drag19_trace_gate("pointer_forwarded_to_peer", event_type, event,
                                        caller="mac_app.bridge.KVMController._event_tap_input",
                                        messages=len(messages))
            if captured_entry is not None:
                self._remember_press(captured_entry, messages, captured=True)
            if self.redirecting and event_type in self.translator.movement_event_types:
                self._warp_cursor_to_pin()
            if not self.redirecting:
                return event
            if not self.owner.away:
                self._repair_redirecting_disagreement()
                return event
            return None
        except BaseException:
            cancel_routes = getattr(getattr(self, "responder", None), "cancel_key_routes", None)
            if cancel_routes is not None:
                cancel_routes()
            self._return_local()
            self.logger.exception("event-tap callback failed; input forced local")
            return event

    def _remember_press(self, entry, messages, captured):
        releases = {protocol.MSG_KEYDOWN: protocol.MSG_KEYUP, protocol.MSG_MOUSEDOWN: protocol.MSG_MOUSEUP}
        if any(message["type"] in releases.values() for message in messages):
            return
        held = [{"type": releases[message["type"]], "data": dict(message["data"])}
                for message in messages if message["type"] in releases]
        if held:
            (self._captured_presses if captured else self._local_presses)[entry] = held

    def release_press_home(self, entry):
        """A press that went to a peer is released at home after all: the owner claimed it for a
        file coming home under it, so its release ends the native drop here."""
        # The flag, not the pop, is what the tap thread reads: a release landing between the two
        # dictionary operations would otherwise still take the captured route.
        self._home_releases.add(entry)
        self._carried_releases.discard(entry)
        self._captured_presses.pop(entry, None)
        self._local_presses.pop(entry, None)

    def carry_press_away(self, entry):
        """A press made at home went to a peer with the file drag under it, so its release
        goes there too and ends the drop."""
        held = self._local_presses.get(entry) or [{"type": protocol.MSG_MOUSEUP, "data": {"button": "left"}}]
        self._home_releases.discard(entry)
        # macOS delivered the press, so it must see the release too (windows-36: after a drop the
        # session still read the left button held and the next drag failed).
        self._carried_releases.add(entry)
        # Captured before the local record goes: a release on the tap thread meanwhile finds it.
        self._captured_presses[entry] = held
        self._local_presses.pop(entry, None)

    def _captured_press(self, entry, down, repeat=False):
        """Raw presses retain their original route and spelling while queued ownership changes."""
        if down and not repeat:
            self._home_releases.discard(entry)
            self._carried_releases.discard(entry)
            for release in self._captured_presses.pop(entry, ()):
                self._enqueue_control(release)
            self._local_presses.pop(entry, None)
            return None
        if not down and entry in self._home_releases:
            self._home_releases.discard(entry)
            self._carried_releases.discard(entry)
            self._captured_presses.pop(entry, None)
            self._local_presses.pop(entry, None)
            self.ignore_gate.keeps(entry, False)
            return False
        captured = entry in self._captured_presses
        held = self._captured_presses.get(entry) if captured else self._local_presses.get(entry)
        if held is None:
            return None
        if not down:
            self._carried_releases.discard(entry)
            self._captured_presses.pop(entry, None)
            self._local_presses.pop(entry, None)
            for message in held:
                data = message["data"]
                self._home_presses.discard(("key", data["key"]) if message["type"] == protocol.MSG_KEYUP
                                          else ("button", data["button"]))
        retained = self.ignore_gate.keeps(entry, down)
        if not captured:
            return False
        messages = held if not down else [dict(message, type=protocol.MSG_KEYDOWN) for message in held]
        for message in messages:
            try:
                native_files = getattr(self, "file_drag", None)
                if native_files is not None and not retained:
                    native_files.service.source_input(message)
                self.outbound.put_nowait(dict(message, _retained=True) if retained else message)
            except queue.Full:
                self._connection_failed(tr("outbound event queue filled"))
                break
        return True

    def _after_home_presses(self, messages, repeat=False):
        """A press made while the input was home is released at home: at home its key is noted,
        and once the input has left, the release of a noted key is taken out of what is sent
        (WIRE.md section 4, "a key or button pressed on the owner while its input was at home is
        released at home")."""
        if not self.keyboard_redirecting:
            # What comes back is the releases of keys that were not pressed here: pressed while the
            # input was away, they are the owner's to match against what it swallows.
            unmatched = []
            for message in messages:
                if message["type"] == protocol.MSG_TEXT:
                    continue
                ident = ("key", message["data"]["key"])
                if message["type"] == protocol.MSG_KEYDOWN:
                    self._home_presses.add(ident)
                elif ident in self._home_presses:
                    self._home_presses.discard(ident)
                else:
                    unmatched.append(message)
            return unmatched
        kept = []
        for message in messages:
            ident = ("key", message["data"].get("key"))
            if message["type"] == protocol.MSG_KEYUP and ident in self._home_presses:
                self._home_presses.discard(ident)
                continue
            if message["type"] == protocol.MSG_KEYDOWN:
                if repeat and ident in self._home_presses:
                    continue
                # Pressed now, with the input away: any earlier press of it at home is over.
                self._home_presses.discard(ident)
            kept.append(message)
        return kept

    def _was_injected(self, event):
        """Whether this event was posted by input_injector_mac: either it
        carries INJECTED_MARK in its source user data, or it is an unmarked
        scroll event from this process (scroll events leave source user data
        at 0 so smooth-scrolling tools such as Mos can write their own marker
        across CGEventCreateCopy). Never raises: an event whose source cannot
        be read is treated as the hand's, which is the safe way round -- the
        worst case is a crossing that should not have fired, not a keyboard
        that stops working."""
        try:
            quartz = self.quartz
            user_data = quartz.CGEventGetIntegerValueField(
                event, quartz.kCGEventSourceUserData
            )
            if user_data == INJECTED_MARK:
                return True
            if user_data != 0:
                return False
            pid_field = getattr(quartz, "kCGEventSourceUnixProcessID", None)
            if pid_field is None:
                return False
            get_type = getattr(quartz, "CGEventGetType", None)
            scroll_type = getattr(quartz, "kCGEventScrollWheel", None)
            if get_type is not None and scroll_type is not None and get_type(event) != scroll_type:
                return False
            source_pid = quartz.CGEventGetIntegerValueField(event, pid_field)
            return bool(source_pid) and source_pid == os.getpid()
        except Exception:
            return False

    def _reset_local_screens(self, monitors=None):
        self.local_screens.reset()
        self._local_screens_pointer = None
        if monitors is not None:
            self._local_screens_monitors = tuple(monitors)
            self._local_screens_display_map = None

    def _explain_edge(self, event, reason=None):
        if self.on_user_alert is None or not self.crossing.armed:
            return
        try:
            q = self.quartz
            x, y = q.CGEventGetLocation(event)
            dx = q.CGEventGetDoubleValueField(event, q.kCGMouseEventDeltaX)
            dy = q.CGEventGetDoubleValueField(event, q.kCGMouseEventDeltaY)
            # Hit testing records the selected zone and bounds for the next crossing.
            target = copy.copy(self.crossing)._target(x, y, self._current_desktop_bounds(),
                                                       self.notch_range, self._current_displays())
            if not target:
                return
            edge, _, _, _, peer = target
            if not reason:
                readiness = self._crossing_trace_readiness(peer)
                if readiness == "ready":
                    return
                reason = {"sending_disabled": "disabled", "refusal_holdback": "held",
                          "secure_input": "secure_input"}.get(readiness, "offline")
            outward = {"left": -dx, "right": dx, "top": -dy, "bottom": dy}.get(edge, 0)
            if self._blocked_push.allow(peer, reason, outward):
                name = self._name_of(peer or getattr(self._primary_link, "peer_id", None))
                self._alert("Beamer", self._secure_input_refusal() if reason == "secure_input" else
                            crossing_gate.explanation(reason, name, getattr(self.cfg, "crossing_modifier", ""), mac=True))
        except Exception:
            self.logger.debug("Could not identify the paused edge", exc_info=True)

    def _handle_local_mouse(self, event_type, event):
        """Crossing lives on the local side of the tap: while the pointer is
        pushing against an armed edge, the event is swallowed and the pointer
        warped back to where the push began, which is the resistance; at
        breakthrough input moves to Windows. Everything else passes through.
        Fails open twice over: the caller's handler already returns the event
        on any exception, and a failure here also switches crossing off for
        CROSSING_RETRY_SECONDS or until the next settings save, so one broken
        geometry call cannot log an exception per mouse move -- and a passing
        one cannot leave the edge dead until someone thinks to save a setting."""
        responder = getattr(self, "responder", None)
        if ((self.redirecting and self.owner.input_mode != "both")
                or (self.receiving and responder is not None and responder.split_inputs)):
            self._drag19_trace_gate("input_ownership_mode", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse",
                                    force=True,
                                    redirecting=self.redirecting, receiving=self.receiving)
            return event
        if self.home_hold.blocks(self.clock()):
            self.local_actions.cancel()
            if event_type in self.translator.movement_event_types:
                self.home_hold.motion(self.clock())
            self.crossing.reset()
            self.local_screens.reset()
            self._local_screens_pointer = None
            self._drag19_trace_gate("home_hold", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            return event
        remote_failed = self._crossing_failed and self.clock() - self._crossing_failed_at < CROSSING_RETRY_SECONDS
        if not remote_failed:
            self._crossing_failed = False
        if not self.crossing.armed:
            remote_armed = False
        else:
            remote_armed = True
        if self.crossing_held or self.drawing_hold:
            if event_type in self.translator.movement_event_types:
                self._explain_edge(event, "paused" if self.crossing_held else "drawing")
            self.local_actions.cancel()
            self.crossing.reset()
            self.local_screens.reset()
            self._local_screens_pointer = None
            self._drag19_trace_gate("crossing_or_drawing_hold", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse",
                                    force=True,
                                    crossing_held=self.crossing_held, drawing_hold=self.drawing_hold)
            return event
        if event_type not in self.translator.movement_event_types:
            self.local_actions.cancel()
            self.crossing.reset()
            self.local_screens.reset()
            self._local_screens_pointer = None
            if feature_flags.VM_DISPLAY_ENABLED:
                self._display_peer_engine.reset()
            self._drag19_trace_gate("not_movement", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            return event
        if self._waiting_for_interior_motion:
            # No timeout. A delayed first event, a warp or a link rebuild must
            # not count as moving away from the edge. Check each screen so an
            # internal seam cannot pin the first local move either.
            q = self.quartz
            x, y = q.CGEventGetLocation(event)
            if (q.CGEventGetDoubleValueField(event, q.kCGMouseEventDeltaX)
                    or q.CGEventGetDoubleValueField(event, q.kCGMouseEventDeltaY)):
                screens = self._current_displays() or (self._current_desktop_bounds(),)
                inset = return_edge.ARRIVAL_GRACE_PX
                if any(left + inset <= x < right - inset and top + inset <= y < bottom - inset
                       for left, top, right, bottom in screens):
                    self._waiting_for_interior_motion = False
            return event
        gate_held = self._modifier_crossing_held(event)
        if gate_held:
            self._drag19_trace_gate("modifier_gate", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            self.crossing.reset()
            if feature_flags.VM_DISPLAY_ENABLED:
                self._display_peer_engine.reset()
        if feature_flags.VM_DISPLAY_ENABLED and not gate_held and self._handle_display_peer_mouse(event_type, event):
            self._drag19_trace_gate("display_peer_handled", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            return None
        local_cfg = self.cfg.crossing
        local_hold = local_cfg.get("own_screens_hold_full_screen", False)
        local_active = not self.redirecting and len(self._current_displays() or ()) > 1
        if not local_active:
            self.local_screens.reset()
            self._local_screens_pointer = None
        app_hold = self.app_hold() if remote_armed and not gate_held and not remote_failed else None
        self._log_app_hold(app_hold)
        candidates = self.crossing.peers if remote_armed and not gate_held and not remote_failed and app_hold is None else ()
        ready_peers = {peer for peer in candidates if self._crossing_ready(peer)}
        remote_ready = bool(ready_peers)
        if remote_armed and not remote_ready and not remote_failed:
            self._explain_edge(event, "modifier" if gate_held else app_hold[0] if app_hold else None)
        trace_active = bool(self._drag19_trace_until)
        readiness = ([(peer, self._crossing_trace_readiness(peer)) for peer in self.crossing.peers]
                     if trace_active and (self._drag19_trace_sample or not remote_ready) else [])
        if self._drag19_trace_until:
            self._drag19_trace_gate("pre_crossing_gates", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse",
                                    force=True,
                                    armed=remote_armed, failed_backoff=remote_failed, modifier_held=gate_held,
                                    full_screen=bool(self.full_screen_app), readiness=readiness,
                                    local_active=local_active)
        actions_active = self.local_actions.enabled
        if not local_active and not remote_ready and not actions_active:
            self.crossing.reset()
            self.local_screens.reset()
            self._local_screens_pointer = None
            self._drag19_trace_gate("no_active_crossing_or_action", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            return event
        try:
            quartz = self.quartz
            location = quartz.CGEventGetLocation(event)
        except Exception:
            self.local_screens.reset()
            self._local_screens_pointer = None
            if not self._cursor_read_error_logged:
                self.logger.warning("could not read the cursor position; skipping this edge event", exc_info=True)
                self._cursor_read_error_logged = True
            self._drag19_trace_gate("cursor_read_failed", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            return event
        self._cursor_read_error_logged = False
        try:
            x, y = location[0], location[1]
            dx = quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaX)
            dy = quartz.CGEventGetDoubleValueField(event, quartz.kCGMouseEventDeltaY)
            if feature_flags.VM_DISPLAY_ENABLED:
                represented = {route["host_display"] for route in self._display_peer_result["routes"]}
                screens = self._current_displays() or ()
                if any(str(index) in represented and left <= x < right and top <= y < bottom
                       for index, (left, top, right, bottom) in enumerate(screens)):
                    self.crossing.reset()
                    self.local_actions.cancel()
                    self._drag19_trace_gate("display_peer_screen", event_type, event,
                                            caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
                    return event
            if actions_active:
                if self.receiving:
                    self.local_actions.cancel()
                    self._local_action_pointer = None
                else:
                    origin = local_actions_mac.motion_origin(self._local_action_pointer, (x, y), dx, dy,
                                                             self.local_actions_backend.displays())
                    self._local_action_pointer = (x, y)
                    consumed, suppress_all = self.local_actions.motion(dx, dy, pointer=origin)
                    if consumed or suppress_all:
                        self.crossing.reset()
                        self.local_screens.reset()
                        self._drag19_trace_gate("local_action", event_type, event,
                                                caller="mac_app.bridge.KVMController._handle_local_mouse",
                                                force=True,
                                                consumed=consumed, suppress_all=suppress_all)
                        return None if consumed else event
            target = remote_ready and self.crossing._target(
                x, y, self._current_desktop_bounds(), self.notch_range, self._current_displays(),
                ready=ready_peers.__contains__, previous=self._local_screens_pointer or (x - dx, y - dy),
                delta=(dx, dy))
            reserved = target is not None and target is not False
            selected_way = getattr(self.crossing, "_selected_way", None)
            if self._drag19_trace_until:
                self._drag19_trace_gate("target_selection", event_type, event,
                                        caller="mac_app.bridge.KVMController._handle_local_mouse",
                                        reserved=reserved,
                                        target=target,
                                        selected_peer=getattr(selected_way, "peer", None),
                                        selected_edge=getattr(selected_way, "edge", None),
                                        selected_display=getattr(selected_way, "display", None),
                                        zone_count=len(getattr(self.crossing, "ways", ())))
            if local_active and not reserved:
                display_bounds = self._current_displays() or ()
                monitor_signature = tuple(display_bounds)
                if monitor_signature != self._local_screens_monitors:
                    self._reset_local_screens(monitor_signature)
                monitors = [return_edge.Rect(round(left), round(top), round(right - left), round(bottom - top))
                            for left, top, right, bottom in display_bounds]
                display_map = getattr(self, "_local_screens_display_map", None)
                if display_map is None:
                    display_map = {}
                    book = getattr(self, "book", None)
                    if book is not None and hasattr(book, "_load"):
                        try:
                            with book.lock:
                                stored = book._load() or {}
                            own_id = stored.get("machine_id")
                            raw_displays = stored.get("layout", {}).get(own_id, {}).get("displays", {})
                            for key, rect in raw_displays.items():
                                if isinstance(rect, dict) and all(k in rect for k in ("x", "y", "w", "h")):
                                    display_map[str(key)] = return_edge.Rect(
                                        round(rect["x"]), round(rect["y"]), round(rect["w"]), round(rect["h"]))
                        except Exception:
                            display_map = {}
                    self._local_screens_display_map = display_map
                cr_cfg = local_cfg.get(crossing_resistance.KEY)
                own_enabled = crossing_resistance.own_screens_enabled(local_cfg)
                before = self._local_screens_pointer or (x - dx, y - dy)
                outcome = self.local_screens.feed(
                    monitors, before, dx, dy,
                    enabled=own_enabled,
                    seam_distance=lambda source, target, first, second: crossing_resistance.own_screen_distance(
                        cr_cfg,
                        crossing_resistance.monitor_id(display_map, source, first),
                        crossing_resistance.monitor_id(display_map, target, second),
                        local_cfg["resistance_px"],
                        enabled=own_enabled,
                    ),
                    centre_landing=lambda target, index: screen_options.landing_mode(
                        local_cfg.get(screen_options.LANDING),
                        str(crossing_resistance.monitor_id(display_map, target, index)),
                        local_cfg.get("cursor_centering")) == "always",
                    hold=bool(local_hold and self._full_screen_app is not None),
                    paused=self.crossing_held or self.redirecting,
                    dragging=(event_type != quartz.kCGEventMouseMoved),
                    bypass_while_dragging=bool(local_cfg.get("own_screens_drag_bypass", True)),
                )
                if outcome.action in (return_edge.HOLD, return_edge.CROSS):
                    self._warp_cursor_to(outcome.position)
                    self._local_screens_pointer = outcome.position
                    self.crossing.reset()
                    self.crossing._last_x, self.crossing._last_y = outcome.position
                    source_display = None
                    src_id = getattr(outcome, "display", None)
                    dst_id = getattr(outcome, "target_display", None)
                    if src_id is not None and str(src_id).isdigit():
                        index = int(src_id)
                        if 0 <= index < len(monitors):
                            monitor = monitors[index]
                            source_display = (monitor.x, monitor.y, monitor.x + monitor.width,
                                              monitor.y + monitor.height)
                            src_id = crossing_resistance.monitor_id(display_map, monitor, index)
                    if dst_id is not None and str(dst_id).isdigit():
                        t_index = int(dst_id)
                        if 0 <= t_index < len(monitors):
                            dst_id = crossing_resistance.monitor_id(display_map, monitors[t_index], t_index)
                    callback = self.on_local_screens
                    if callback is not None:
                        try:
                            seam_pos = getattr(outcome, "seam_position", None) or before
                            callback(outcome.action, outcome.edge, outcome.pressure, seam_pos,
                                     crossing_resistance.own_screen_distance(
                                         cr_cfg, src_id, dst_id, local_cfg["resistance_px"],
                                         enabled=own_enabled),
                                     source_display)
                        except Exception:
                            self.logger.exception("local screen feedback callback failed")
                    self._drag19_trace_gate("local_screen_return_edge", event_type, event,
                                            caller="mac_app.bridge.KVMController._handle_local_mouse",
                                            force=True, action=outcome.action, edge=outcome.edge,
                                            pressure=outcome.pressure, pin=outcome.position)
                    return None
                self._local_screens_pointer = (x, y)
            elif reserved:
                self._reset_local_screens()
            if not remote_ready:
                self._drag19_trace_gate("peer_not_ready_or_edge_unarmed", event_type, event,
                                        caller="mac_app.bridge.KVMController._handle_local_mouse",
                                        force=True,
                                        armed=remote_armed, failed_backoff=remote_failed,
                                        full_screen=bool(self.full_screen_app), readiness=readiness)
                return event
            native_files = getattr(self, "file_drag", None)
            carrying = native_files is not None and native_files.capture()
            capture_pending = None
            if (native_files is not None and event_type == quartz.kCGEventLeftMouseDragged
                    and not carrying):
                capture_pending = lambda peer: native_files.service.capable(
                    protocol.read_id(peer or getattr(self._primary_link, "peer_id", None)))
            step = self.crossing.feed(
                x,
                y,
                dx,
                dy,
                self._current_desktop_bounds(),
                self.clock(),
                notch_range=self.notch_range,
                dragging=event_type != quartz.kCGEventMouseMoved,
                # Each display's own edges count where nothing lies beyond them, and Part of the
                # edge measures its thirds along the pointer's display.
                displays=self._current_displays(),
                ready=self._crossing_ready,
                capture_pending=capture_pending,
                carrying=carrying,
            )
            if len(ready_peers) < len(candidates) and not self.crossing.touching:
                self._explain_edge(event)
            elif (not carrying and event_type != quartz.kCGEventMouseMoved and step.pass_drag
                  and not self.crossing._drag_capture_contact and self.crossing.block_while_dragging):
                self._explain_edge(event, "drag")
            if self._drag19_trace_until:
                self._drag19_trace_gate("crossing_step", event_type, event,
                                        caller="mac_app.bridge.KVMController._handle_local_mouse",
                                        force=bool(step.crossed or step.hold),
                                        crossed=step.crossed, hold=step.hold, pressure=step.pressure,
                                        wall=self.crossing._wall(), edge=step.edge, peer=step.peer,
                                        via=step.via, display=step.display, side=step.side,
                                        mac_edge=step.mac_edge, region=step.region)
        except Exception:
            self._crossing_failed = True
            self._crossing_failed_at = self.clock()
            self.crossing.reset()
            self.local_screens.reset()
            self._local_screens_pointer = None
            self.logger.exception("crossing failed; edge switching is off for %.0fs", CROSSING_RETRY_SECONDS)
            self._drag19_trace_gate("crossing_exception", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse", force=True)
            return event
        if step.pass_drag:
            self._warp_cursor_to(step.pin)
            quartz.CGEventSetLocation(event, step.pin)
            return event
        if step.crossed:
            if carrying:
                self._warp_cursor_to(step.pin)
                quartz.CGEventSetLocation(event, step.pin)
                target_peer = self._zone_peer(step)
                crossed = self._cross_file_drag(step, target_peer)
                self._drag19_trace_gate("file_crossing_request", event_type, event,
                                        caller="mac_app.bridge.KVMController._handle_local_mouse",
                                        force=True,
                                        peer=target_peer, accepted=crossed, edge=step.edge)
                return event
            notch_return = self._edge_notch_return(step)
            if self.receiving and not getattr(self, "_shared_driving_allowed", lambda: False)():
                # Another machine is driving this Mac and this Mac's own pointer pushed through:
                # that machine's input goes home first, and this Mac's follows it across once it
                # has let go (WIRE.md section 4).
                send_home = self.send_peer_home
                self.logger.info("crossing start method=edge edge=%s", step.edge if step.edge in crossing.EDGES else "none")
                send_home_result = send_home() if send_home is not None else False
                self._drag19_trace_gate("ownership_request_reply", event_type, event,
                                        caller="mac_app.bridge.KVMController._handle_local_mouse",
                                        force=True,
                                        request="send_peer_home", posted=send_home_result,
                                        owner_on=self.owner.on, redirecting=self.redirecting,
                                        receiving=self.receiving, owner_away=self.owner.away,
                                        peer=self._zone_peer(step), edge=step.edge)
                if not send_home_result:
                    self.logger.info("crossing result=refused reason=driver_unreachable")
                    self.logger.warning("cannot cross: another machine is driving this Mac and cannot be reached")
                    return event
                self._drag19_trace_request_id += 1
                self._drag19_pending_owner_request = {
                    "request": "send_peer_home",
                    "trace_id": self._drag19_trace_request_id,
                    "owner_peer": getattr(self, "driver", None),
                    "peer": self._zone_peer(step),
                    "edge": step.edge,
                    "event": self._drag19_trace_event_fields(event_type, event),
                }
                self._go_after_let_go(step.edge, step.offset, step, peer=self._zone_peer(step), reason="edge",
                                      display=getattr(step, "display", None), side=getattr(step, "side", None),
                                      notch_return=notch_return)
                return event
            if self.set_redirecting(True, edge=step.edge, offset=step.offset, peer=self._zone_peer(step), reason="edge",
                                    display=getattr(step, "display", None), side=getattr(step, "side", None),
                                    notch_return=notch_return):
                self._drag19_trace_gate("ownership_request_reply", event_type, event,
                                        caller="mac_app.bridge.KVMController._handle_local_mouse",
                                        force=True,
                                        request="set_redirecting", reply=True,
                                        owner_on=self.owner.on, redirecting=self.redirecting,
                                        receiving=self.receiving, owner_away=self.owner.away,
                                        peer=self._zone_peer(step), edge=step.edge)
                self._notify_crossing("cross", step)
                return None
            self._drag19_trace_gate("ownership_request_reply", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse",
                                    force=True,
                                    request="set_redirecting", reply=False,
                                    owner_on=self.owner.on, redirecting=self.redirecting,
                                    receiving=self.receiving, owner_away=self.owner.away,
                                    peer=self._zone_peer(step), edge=step.edge)
            return event
        if step.hold:
            self._warp_cursor_to(step.pin)
            self._notify_crossing("tick" if step.tick else "pressure", step)
            self._drag19_trace_gate("pressure_hold", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse",
                                    force=True,
                                    pressure=step.pressure, wall=self.crossing._wall(),
                                    pin=step.pin, tick=step.tick)
            return None
        if step.pressure > 0:
            self._notify_crossing("tick" if step.tick else "pressure", step)
        if self._drag19_trace_until:
            self._drag19_trace_gate("crossing_not_triggered", event_type, event,
                                    caller="mac_app.bridge.KVMController._handle_local_mouse",
                                    pressure=step.pressure, wall=self.crossing._wall(),
                                    reserved=reserved)
        return event

    def _edge_notch_return(self, step):
        if step.via != "notch":
            return None
        peer = self._zone_peer(step)
        entry = ways._entry({"peers": self.book.peers() if self.book is not None else []}, peer) or {}
        return crossing.notch_return_span(step, self.notch_range, self._current_desktop_bounds(),
                                          enabled=entry.get("notch_return") is not False)

    def _cross_file_drag(self, step, peer):
        notch_return = self._edge_notch_return(step)
        accepted = self.file_drag.cross(peer, step.edge, step.offset, step.display, step.side,
                                        **({"notch_return": notch_return} if notch_return is not None else {}))
        if accepted:
            self._notify_crossing("cross", step)
        return accepted

    def file_drag_captured(self):
        """AppKit confirmed the selected files after the event tap delivered drag entry."""
        step = self.crossing.take_pending_file_cross()
        if (step is not None and not self.pointer_redirecting and not self.crossing_held
                and not self.drawing_hold and self.app_hold() is None):
            peer = self._zone_peer(step)
            if self._crossing_ready(peer):
                self._cross_file_drag(step, peer)

    def _modifier_crossing_held(self, event):
        if (not feature_flags.MODIFIER_CROSSING_ENABLED or self.redirecting or self.receiving):
            return False
        required = getattr(self.cfg, "crossing_modifier", "")
        if not required:
            return False
        quartz = self.quartz
        flags = quartz.CGEventGetFlags(event)
        held = {name for name, mask in (
            ("shift", quartz.kCGEventFlagMaskShift), ("ctrl", quartz.kCGEventFlagMaskControl),
            ("alt", quartz.kCGEventFlagMaskAlternate), ("cmd", quartz.kCGEventFlagMaskCommand),
        ) if flags & mask}
        return not crossing_gate.allows(required, held)

    def _recording_key_event(self, event_type, event):
        quartz = self.quartz
        if event_type not in (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp, quartz.kCGEventFlagsChanged):
            return None
        code = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventKeycode))
        if (not self.jump_recording and code not in self._recording_keys
                and code not in self._recording_claimed_keys):
            return None
        result = self.translator.key_result(event_type, event, None, {}, compose=False)
        if code in self._recording_claimed_keys:
            if not result.is_down:
                self._recording_claimed_keys.discard(code)
            return True
        if code not in self._recording_keys:
            name = SPECIAL_KEY_NAMES.get(code)
            prior_route = name in getattr(getattr(self, "responder", None), "_key_route_presses", {})
            if prior_route:
                routed = self._route_key_event(event_type, event)
                if routed is not None:
                    return routed
            if code in self._jump_swallowed:
                if not result.is_down:
                    self._jump_swallowed.discard(code)
                return True
            entry = ignored.key(code)
            if entry in self._captured_presses:
                return self._captured_press(entry, result.is_down, result.is_repeat)
            if prior_route:
                return False
            if not result.is_down:
                routed = self._route_key_event(event_type, event)
                if routed is not None:
                    return routed
        if result.is_down and code != CAPS_LOCK_KEY_CODE:
            self._recording_keys.add(code)
        else:
            self._recording_keys.discard(code)
        # A recorder can close on key-down; its repeats and release still belong to this Mac.
        return False

    def _handle_jump_key(self, event_type, event):
        """Moves input to the peer named by a local jump chord and consumes its key press."""
        quartz = self.quartz
        if event_type not in (quartz.kCGEventKeyDown, quartz.kCGEventKeyUp):
            return False
        keycode = int(quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventKeycode))
        if event_type == quartz.kCGEventKeyUp and keycode in self._jump_swallowed:
            self._jump_swallowed.discard(keycode)
            return True
        if event_type == quartz.kCGEventKeyDown and keycode in self._jump_swallowed:
            return True
        if event_type != quartz.kCGEventKeyDown or self.jump_recording:
            return False
        # A key already down when its modifiers arrive repeats; it is not a press of the chord.
        if quartz.CGEventGetIntegerValueField(event, quartz.kCGKeyboardEventAutorepeat):
            return False
        key = SPECIAL_KEY_NAMES.get(keycode) or PRINTABLE_KEY_FALLBACKS.get(keycode)
        if key is None:
            character = self.translator._unicode_character(event, keycode)
            key = character.lower() if character and len(character) == 1 else None
        if key is None or key in ("shift", "shift_r", "alt", "alt_r", "ctrl", "ctrl_r", "cmd", "cmd_r"):
            return False
        flags = quartz.CGEventGetFlags(event)
        modifiers = []
        for name, mask in (("ctrl", quartz.kCGEventFlagMaskControl), ("alt", quartz.kCGEventFlagMaskAlternate),
                           ("shift", quartz.kCGEventFlagMaskShift), ("cmd", quartz.kCGEventFlagMaskCommand)):
            if flags & mask:
                modifiers.append(name)
        chord = ways.jump_chord(modifiers, key)
        if chord is None:
            return False
        if chord == self.cfg.crossing.get("pause_chord", ""):
            self._jump_swallowed.add(keycode)
            self.toggle_pause()
            return True
        if chord == self.cfg.crossing.get("home_chord", "ctrl+alt+shift+h"):
            self._jump_swallowed.add(keycode)
            if self.receiving and not (self.redirecting and getattr(self, "_shared_driving_allowed", lambda: False)()):
                if self.send_peer_home is not None:
                    self.send_peer_home()
            else:
                self.set_redirecting(False)
            return True
        peer = ways.jump_peer(self.book.peers(), chord)
        if peer is None:
            if not self.local_actions.queue_hotkey(chord):
                return False
            self._jump_swallowed.add(keycode)
            return True
        self._jump_swallowed.add(keycode)
        if self.owner.on == peer:
            self.set_redirecting(False)
        else:
            self.set_redirecting(True, peer=peer, reason=f"jump chord {chord}")
        return True

    def _current_desktop_bounds(self):
        now = self.clock()
        if self._bounds_cache is None or now - self._bounds_at > DESKTOP_BOUNDS_MAX_AGE_SECONDS:
            self._bounds_cache = self.desktop_bounds()
            self._bounds_at = now
        return self._bounds_cache

    def _current_displays(self):
        now = self.clock()
        if self._displays_cache is None or now - self._displays_at > DESKTOP_BOUNDS_MAX_AGE_SECONDS:
            quartz = self.quartz
            try:
                displays = [
                    (rect.origin.x, rect.origin.y, rect.origin.x + rect.size.width, rect.origin.y + rect.size.height)
                    for rect in (quartz.CGDisplayBounds(display) for display in desktop_mac.display_ids(quartz))
                ]
            except Exception:
                # Without them the engine measures against the whole desktop, as it always could.
                return None
            self._displays_cache = displays or None
            self._displays_at = now
        return self._displays_cache

    def _default_desktop_bounds(self):
        quartz = self.quartz
        left = top = float("inf")
        right = bottom = float("-inf")
        for display in desktop_mac.display_ids(quartz):
            rect = quartz.CGDisplayBounds(display)
            left = min(left, rect.origin.x)
            top = min(top, rect.origin.y)
            right = max(right, rect.origin.x + rect.size.width)
            bottom = max(bottom, rect.origin.y + rect.size.height)
        return (left, top, right, bottom)

    def _shortcut_landing(self, display=None):
        settings = getattr(getattr(self, "cfg", None), "crossing", {})
        overrides = settings.get(screen_options.LANDING)
        if display is None and overrides:
            try:
                rects = {str(index): return_edge.Rect(left, top, right - left, bottom - top)
                         for index, (left, top, right, bottom) in enumerate(self._current_displays() or ())}
                display = screen_options.display_at(rects, self._pointer_location())
            except Exception:
                self.logger.debug("could not tell which screen the pointer is on", exc_info=True)
        return display, screen_options.landing_mode(overrides, display, settings.get("cursor_centering"))

    def center_pointer(self, display=None):
        """Centre the pointer on the main display: the local control `center_home` command (#24)
        calls this once input is home. The same point a shortcut arrival with centring lands on."""
        try:
            point = crossing.CrossingEngine.arrival_point(
                None, None, self._current_desktop_bounds(), displays=self._current_displays(),
                display=display, center=True)
        except Exception:
            self.logger.exception("failed to centre the pointer")
            return
        self._warp_cursor_to(point)

    def _warp_cursor_to(self, point):
        try:
            status = self.quartz.CGWarpMouseCursorPosition(point)
            # As in desktop_mac.set_cursor_position, cancel Quartz's suppression
            # of physical motion after a warp. Remote pinning uses its own path.
            if status == 0 and not self.pointer_redirecting:
                self._set_cursor_follows_mouse(True)
        except Exception:
            self.logger.exception("failed to warp the cursor")
            return
        if status != 0 and not self._cursor_warp_error_logged:
            self._cursor_warp_error_logged = True
            self.logger.warning("CGWarpMouseCursorPosition returned error %r", status)

    def _notify_crossing(self, kind, step):
        callback = self.on_crossing
        if callback is None:
            return
        try:
            callback(kind, step)
        except Exception:
            self.logger.exception("on_crossing callback failed")

    def crossing_pressure_now(self):
        """Current pressure as a fraction, decayed to now, for the glow to fade
        against after the last mouse event."""
        return self.crossing.pressure_at(self.clock())

    def _route_key_event(self, event_type, event):
        responder = getattr(self, "responder", None)
        route = getattr(responder, "route_key", None)
        if route is None:
            return None
        if event_type == media_keys.NX_SYSDEFINED_EVENT_TYPE:
            try:
                decoded = _on_main_thread(lambda: self.system_event_converter(event))
                media = None if decoded is None else media_keys.decode(*decoded)
            except Exception:
                self.logger.debug("failed to read a routed media key", exc_info=True)
                return None
            if media is not None:
                name, down, _repeat = media
                return route(name, down)
        elif event_type in (self.quartz.kCGEventKeyDown, self.quartz.kCGEventKeyUp):
            code = self.quartz.CGEventGetIntegerValueField(event, self.quartz.kCGKeyboardEventKeycode)
            name = SPECIAL_KEY_NAMES.get(code)
            if name is not None:
                return route(name, event_type == self.quartz.kCGEventKeyDown)
        return None

    def _handle_system_event(self, event):
        """Forward recognised media and brightness presses; unrelated system-defined events pass through."""
        if not self.keyboard_redirecting:
            return event
        try:
            decoded = _on_main_thread(lambda: self.system_event_converter(event))
        except Exception:
            self.logger.debug("failed to convert a system-defined event", exc_info=True)
            return event
        if decoded is None:
            return event
        media = media_keys.decode(*decoded)
        if media is None:
            return event
        name, is_down, _is_repeat = media
        policy_allows = media_key_policy.permits_send(
            self.cfg.crossing.get("media_policy", media_key_policy.DEFAULT))
        if not policy_allows and (is_down or name not in self._media_forwarded):
            return event
        if self.ignore_gate.keeps(ignored.media(name), is_down):
            return event
        message_type = protocol.MSG_KEYDOWN if is_down else protocol.MSG_KEYUP
        wire_name = name
        try:
            self.outbound.put_nowait({"type": message_type, "data": {"key": wire_name}})
        except queue.Full:
            self._connection_failed(tr("outbound event queue filled"))
            return event
        if is_down:
            self._media_forwarded.add(name)
        else:
            self._media_forwarded.discard(name)
        if not self.redirecting:
            return event
        return None

    def _handle_gesture_event(self, event_type, event):
        """Handle one gesture-family event (magnify/swipe/etc., see
        gestures.py). When not redirecting, passed through untouched -- no
        conversion is even attempted, matching every other event type's
        local behaviour. While redirecting, converting to a readable form
        can fail (AppKit missing, or the conversion itself raising, since
        this is unsupported API surface): that failure fails open, passing
        this one event through locally rather than forcing a full
        disconnect, and capture continues for the next event either way."""
        if not self.pointer_redirecting:
            return event
        if event_type == gestures.DOCK_CONTROL_TYPE:
            # Swallowed whichever way classification goes: passing it on
            # would open Mission Control or switch Spaces on the Mac while
            # the user is looking at Windows.
            fields = self._read_dock_event(event)
            messages = self.dock_classifier.translate(fields) if fields is not None else []
        elif event_type == gestures.GESTURE_TYPE:
            fields = self._read_cg_gesture_event(event)
            if fields is None or fields.get(gestures.GESTURE_FIELD_HID_TYPE) != gestures.GESTURE_ZOOM_HID_TYPE:
                return event
            messages = self.gesture_translator.translate_cg_gesture(fields)
        else:
            gesture_view = self._convert_gesture_event(event)
            if gesture_view is None:
                return event
            messages = self.gesture_translator.translate(event_type, gesture_view)
        if not self._gesture_capture_logged:
            self._gesture_capture_logged = True
            self.logger.info("gesture capture active; logged once per run")
        for message in messages:
            try:
                self.outbound.put_nowait(message)
            except queue.Full:
                self._connection_failed(tr("outbound event queue filled"))
                return event
        if not self.redirecting:
            return event
        return None

    def handle_overlay_gesture(self, event_type, gesture_view):
        """Counterpart to _handle_gesture_event for gestures captured by the
        overlay NSPanel's ordinary AppKit responder methods (magnifyWithEvent_
        / swipeWithEvent_, see kvm_bridge_app.py) rather than the CGEventTap
        -- macOS 27 beta was observed not to deliver gesture event types 29-32
        to the tap, so the overlay remains a fallback for those NSEvents.

        Called from the AppKit main thread while the tap thread runs
        concurrently; thread-safe for the same reason the tap path is: it
        only translates the event and put_nowait()s onto the outbound
        queue, never blocking and never touching anything the tap thread
        also mutates apart from that queue. Silently a no-op when not
        redirecting, and never raises -- a broken conversion or translation
        must not be able to crash the AppKit main thread."""
        if not self.pointer_redirecting:
            return
        if not self._overlay_gesture_capture_logged:
            self._overlay_gesture_capture_logged = True
            self.logger.info("gesture capture active (overlay); logged once per run")
        try:
            messages = self.gesture_translator.translate(event_type, gesture_view)
        except Exception:
            self.logger.exception("overlay gesture translation failed")
            return
        for message in messages:
            try:
                self.outbound.put_nowait(message)
            except queue.Full:
                self._connection_failed(tr("outbound event queue filled"))
                return

    def _convert_gesture_event(self, event):
        try:
            return _on_main_thread(lambda: self.gesture_event_converter(event))
        except Exception:
            self.logger.debug("failed to convert a gesture event", exc_info=True)
            return None

    def _read_dock_event(self, event):
        try:
            return self.dock_event_reader(event)
        except Exception:
            self.logger.debug("failed to read a DockControl event", exc_info=True)
            return None

    def _read_cg_gesture_event(self, event):
        try:
            quartz = self.quartz
            return {
                gestures.GESTURE_FIELD_HID_TYPE: quartz.CGEventGetIntegerValueField(
                    event, gestures.GESTURE_FIELD_HID_TYPE
                ),
                gestures.GESTURE_FIELD_MAGNIFICATION: quartz.CGEventGetDoubleValueField(
                    event, gestures.GESTURE_FIELD_MAGNIFICATION
                ),
                gestures.GESTURE_FIELD_PHASE: quartz.CGEventGetIntegerValueField(
                    event, gestures.GESTURE_FIELD_PHASE
                ),
            }
        except Exception:
            self.logger.debug("failed to read a type-29 gesture event", exc_info=True)
            return None

    def _default_dock_event_reader(self, event):
        quartz = self.quartz
        return types.SimpleNamespace(
            hid=quartz.CGEventGetIntegerValueField(event, gestures.DOCK_FIELD_HID_TYPE),
            motion=quartz.CGEventGetIntegerValueField(event, gestures.DOCK_FIELD_MOTION),
            phase=quartz.CGEventGetIntegerValueField(event, gestures.DOCK_FIELD_PHASE),
            progress=quartz.CGEventGetDoubleValueField(event, gestures.DOCK_FIELD_PROGRESS),
            # Both axes carry the same value on the ended event; either is the direction.
            velocity=quartz.CGEventGetDoubleValueField(event, gestures.DOCK_FIELD_VELOCITY_X),
        )

    def _handle_trigger(self, result, event):
        was_redirecting = self.redirecting
        suppress = was_redirecting or self.trigger_suppressed
        changed = False
        if result.is_down and not result.is_repeat:
            # A shortcut that did not register left no trace, so whether the key
            # reached the tap at all could not be told from the log.
            self.logger.info("shortcut key pressed (%s, input %s)", self.cfg.trigger_style,
                             f"on {self._name_of(self.owner.on)}" if self.owner.on else "home")
        if self.cfg.trigger_style == "hold":
            # Input is on Windows for exactly as long as the key is down. The
            # key itself never reaches either machine: it would be a stray
            # modifier on Windows, and on the Mac a press with nothing else is
            # what people use to switch for a single keystroke.
            if result.is_repeat:
                return None
            self._trigger_press_claimed = bool(result.is_down)
            if result.is_down:
                order = self._shortcut_cycle()
                target, skipped = ways.hold_target(
                    self.cfg.crossing, order, self._last_peer, self._ready, held=self._held_back)
                self._announce_shortcut_skips(skipped)
                # None from a cycle with machines in it means every one refused a moment ago: a peer
                # of None would fall back to the shortcut's machine, which may be outside the cycle.
                # An empty cycle (one machine, no layout) still goes to the shortcut's machine.
                if target is not None or not any(ident is not None for ident in order):
                    self.set_redirecting(True, peer=target, reason="hold")
            else:
                self.set_redirecting(False)
            return None
        if result.is_down and not result.is_repeat:
            now = self.clock()
            threshold = self.cfg.double_tap_ms / 1000.0
            if self.last_trigger_down and now - self.last_trigger_down <= threshold:
                mode = self.cfg.crossing.get("shortcut_goes_to", "last")
                target = None if mode == "last" else self._cycle_target()
                native_files = getattr(self, "file_drag", None)
                # A file being dragged goes with input, as it does at the edge.
                if (not was_redirecting and native_files is not None and (mode == "last" or target is not None)
                        and native_files.carry(target or self._shortcut_peer(), reason="shortcut double-tap")):
                    changed = True
                elif mode == "last":
                    changed = self.set_redirecting(not was_redirecting, reason="shortcut double-tap")
                else:
                    changed = self.set_redirecting(target is not None,
                                                   peer=target, reason="shortcut double-tap")
                self.last_trigger_down = 0.0
            else:
                self.last_trigger_down = now
            suppress = was_redirecting or changed
            self.trigger_suppressed = suppress
        elif not result.is_down:
            suppress = was_redirecting or self.trigger_suppressed
            self.trigger_suppressed = False
        self._trigger_press_claimed = bool(result.is_down and suppress)
        return None if suppress else event

    # The links, and what the owner decides

    def _key_route_links(self):
        with self._links_lock:
            return tuple(self.links.values())

    @staticmethod
    def _link_stopped(link):
        running = getattr(link, "running", None)
        if running is not None:
            return not running
        return bool(getattr(link, "stopped", False))

    @staticmethod
    def _entry_wants_outbound(entry):
        return (
            entry is not None
            and entry.get("in_use", True) is True
            and (entry.get("send") is True or bool(entry.get("group_id")))
        )

    def _should_retry_stopped_link(self, link):
        if not self.started or self.stop_event.is_set():
            return False
        with self._links_lock:
            if self.links.get(link.token) is not link:
                return False
        try:
            entry = link.entry()
        except Exception:
            return True
        return self._entry_wants_outbound(entry)

    def _stopped_retry_delay(self, attempt):
        base = max(
            0.05,
            min(
                float(getattr(self.cfg, "reconnect_interval_s", 2.0)),
                link_module.STOPPED_BACKOFF_BASE_SECONDS,
            ),
        )
        return link_module.retry_backoff_seconds(
            attempt, base=base, maximum=link_module.STOPPED_BACKOFF_MAX_SECONDS
        )

    def _clear_stopped_retry(self, token=None):
        timers = []
        with self._links_lock:
            if token is None:
                for state in self._stopped_retry.values():
                    if state.get("timer") is not None:
                        timers.append(state["timer"])
                self._stopped_retry.clear()
            else:
                state = self._stopped_retry.pop(token, None)
                if state is not None and state.get("timer") is not None:
                    timers.append(state["timer"])
        for timer in timers:
            timer.cancel()

    def _schedule_stopped_link_retry(self, link, *, immediate=False):
        if not self._should_retry_stopped_link(link):
            return None
        old_timer = None
        with self._links_lock:
            if not self.started or self.stop_event.is_set() or self.links.get(link.token) is not link:
                return None
            state = self._stopped_retry.get(link.token)
            if state is not None and state.get("timer") is not None and not immediate:
                return state["due"]
            if state is not None and state.get("timer") is not None:
                old_timer = state["timer"]
            attempt = 0 if state is None else state["attempts"]
            delay = 0.0 if immediate else self._stopped_retry_delay(attempt)
            due = self.clock() + delay
            timer = threading.Timer(delay, self._retry_stopped_link, args=(link.token, link))
            timer.daemon = True
            self._stopped_retry[link.token] = {
                "attempts": attempt + 1,
                "delay": delay,
                "due": due,
                "timer": timer,
            }
        if old_timer is not None:
            old_timer.cancel()
        try:
            label = self._label(lambda entry: entry.get("token") == link.token)
        except Exception:
            label = None
        self.logger.info(
            "retrying stopped link to %s in %.2fs (attempt %d)",
            label or tr("a paired computer"),
            delay,
            attempt + 1,
        )
        timer.start()
        return due

    def _retry_stopped_link(self, token, link):
        with self._links_lock:
            state = self._stopped_retry.get(token)
            if state is not None:
                state["timer"] = None
            if not self.started or self.stop_event.is_set() or self.links.get(token) is not link:
                return
        if not self._should_retry_stopped_link(link):
            self._clear_stopped_retry(token)
            return
        if self._link_stopped(link):
            link.start()
        elif not link.live():
            link.refresh()

    def drain_setup_reconnects(self):
        with self._links_lock:
            reconnected = tuple(self.__dict__.get("_reconnected_setup_peers", ()))
            missing = tuple(self.__dict__.get("_missing_media_grant_peers", ()))
            self.__dict__.setdefault("_reconnected_setup_peers", set()).clear()
            self.__dict__.setdefault("_missing_media_grant_peers", set()).clear()
        return reconnected, missing

    def _on_key_route_link_changed(self, link=None):
        if self.responder is not None:
            self.responder.key_route_link_changed(link)
        session = getattr(link, "_session", None)
        if (link is not None and session is not None and link.live()
                and getattr(link, "accepts_input", False) and link._paired_media_capable()
                and not media_key_policy.MEDIA_KEYS.issubset(link.key_route_grants)
                and getattr(link, "_checked_media_session", None) is not session):
            link._checked_media_session = session
            with self._links_lock:
                self.__dict__.setdefault("_missing_media_grant_peers", set()).add(link.peer_id)
        callback = getattr(self, "on_status_change", None)
        if callback is not None:
            callback()

    def on_inbound_link(self, peer, up):
        """When a peer connects inbound, nudge any stopped or waiting outbound link to it."""
        if not up or not self.started or self.stop_event.is_set():
            return
        peer_text = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        lock = getattr(self, "_links_lock", None)
        if lock is not None:
            with lock:
                self.__dict__.setdefault("_reconnected_setup_peers", set()).add(peer_text)
        else:
            self.__dict__.setdefault("_reconnected_setup_peers", set()).add(peer_text)
        callback = getattr(self, "on_status_change", None)
        if callback is not None:
            callback()
        link = self._link_of(peer_text)
        if link is None or link.live():
            return
        if self._link_stopped(link):
            self._schedule_stopped_link_retry(link)
        else:
            link.refresh()

    def _sync_links(self):
        """One link per peer with `send` on, made and ended to match the peers as the book has them
        now. Cheap, and called every couple of seconds as well as when the settings change."""
        all_peers = self.book.peers()
        peers = peerlist.desktops(all_peers)
        known = {protocol.read_id(peer.get("id")) for peer in all_peers if peer.get("in_use", True) is True}
        known.discard(None)
        with self._file_links_lock:
            removed = self._file_known_peers - known
            self._file_known_peers = known
            for peer in removed:
                self._file_peer_caps.pop(peer, None)
        for peer in removed:
            self.file_transfers.forget_peer(peer)
        wanted = {peer["token"] for peer in peers if peer.get("token") and peer.get("in_use", True) is True
                  and (peer.get("send") is True or peer.get("group_id"))}
        first = next((peer["token"] for peer in peers
                      if peer.get("token") and peer.get("in_use", True) is True and peer.get("send") is True), None)
        if self.session_away:
            wanted, first = set(), None
        schedule_retry = []
        restart_now = []
        with self._links_lock:
            gone = [self.links.pop(token) for token in [token for token in self.links if token not in wanted]]
            if not self.stop_event.is_set():
                hardware = {"hardware": self._hardware} if self._hardware is not None else {}
                if getattr(self, '_wifi_check', None) is not None:
                    hardware['wifi_check'] = self._wifi_check
                if getattr(self, 'portal_peek_service', None) is not None:
                    hardware['portal_peek_service'] = self.portal_peek_service
                if getattr(self, 'app_beam_service', None) is not None:
                    hardware['app_beam_service'] = self.app_beam_service
                if getattr(self, 'screen_view_service', None) is not None:
                    hardware['screen_view_service'] = self.screen_view_service
                if getattr(self, 'video_service', None) is not None:
                    hardware['video_service'] = self.video_service
                if getattr(self, 'screen_stream_service', None) is not None:
                    hardware['screen_stream_service'] = self.screen_stream_service
                if self.audio_service is not None:
                    hardware["audio_service"] = self.audio_service
                if self.beam_endpoint is not None:
                    hardware['beam_endpoint'] = self.beam_endpoint
                if self.headless_service is not None:
                    hardware['headless_service'] = self.headless_service
                for token in wanted - set(self.links):
                    link = self.link_factory(
                        token, self.book, self.identity,
                        state=self._link_state, up=self._link_up, message=self._link_message,
                        socket_factory=self.socket_factory,
                        tunnel=self._connect_via_ssh_fallback if token == first else None,
                        clock=self.clock, reconnect_seconds=self.cfg.reconnect_interval_s, **hardware,
                        large=lambda link, began: self.owner.expects_clipboard(link.peer_id, began),
                        key_route_changed=self._on_key_route_link_changed,
                    )
                    self.links[token] = link
                    if self.started:
                        link.start()
                if self.started:
                    now = self.clock()
                    for token, link in list(self.links.items()):
                        if token not in wanted or not self._link_stopped(link):
                            continue
                        state = self._stopped_retry.get(token)
                        if state is None:
                            schedule_retry.append(link)
                        elif state.get("timer") is None and now >= state["due"]:
                            restart_now.append(link)
            self._primary_token = first
            self._primary_link = self.links.get(first)
        for link in gone:
            self._clear_stopped_retry(link.token)
            # Without waiting: a link thread can be in a 3 second connect, and this runs on the
            # main thread when a window removes or switches off machines.
            link.stop(wait=False)
            self._forget_link(link)
        for link in schedule_retry:
            self._schedule_stopped_link_retry(link)
        for link in restart_now:
            if self._should_retry_stopped_link(link) and self._link_stopped(link):
                link.start()

    def peers_changed(self):
        """The peers changed under the links (a pairing made or removed): bring the links in step,
        and tell every peer we can send to who else this machine has (`paired`)."""
        self._clear_stopped_retry()
        self._sync_links()
        self.zones_changed()
        self.publish_desk()
        for link in list(self.links.values()):
            if self.started and not self.stop_event.is_set() and self._link_stopped(link):
                link.start()
            else:
                link.refresh()
            if link.live():
                self._announce_paired(link)
        self._paired_ids = self._pairing_ids()

    def _forget_link(self, link):
        self._drop_up(link)

    def _drop_up(self, link, resume=False):
        """The link is no longer one this Mac can send on: forget it and tell the owner. `resume`:
        it ended as a Windows desktop switch does, so the owner waits for it to come back."""
        dissolve = getattr(self, "cursor_dissolve", None)
        if dissolve is not None:
            dissolve.finish()
        peer = link.peer_id
        if feature_flags.HEADLESS_ENABLED:
            self._headless_emergency("link_lost", peer=peer)
        if feature_flags.VM_DISPLAY_ENABLED:
            with self._display_peer_lock:
                assignments = self._display_peer_settings().get("display_peers", {}).get("assignments", {})
                for display, assignment in assignments.items():
                    if assignment.get("peer") == (protocol.id_text(peer) if isinstance(peer, bytes) else peer):
                        self.deactivate_display_peer(display)
        context = self.beam_capture.context
        if context is not None and context.destination_id == peer:
            self.cancel_beam_capture("disconnect")
        if peer and self._peers_up.get(peer) is link:
            self._peers_up.pop(peer, None)
            awdl = getattr(self, "awdl_controller", None)
            if awdl is not None:
                awdl.on_link_down(peer)
            runtime = getattr(self.book, "group_runtime", None)
            if runtime is not None:
                runtime.connection(peer, False, route="outbound")
            self.reset_desk_peer(peer)
            self._refresh_file_peer(protocol.read_id(peer))
            self._forget_held(peer)
            self._step(lambda owner: owner.link_down(peer, resume=resume))
            if resume == "network" and self.owner.resuming == peer:
                redial = getattr(link, "redial_now", None)
                if callable(redial):
                    redial(duration=owner_module.NETWORK_RESUME_WAIT,
                           interval=owner_module.NETWORK_RESUME_REDIAL)
                else:
                    link.refresh()
            elif resume and getattr(link, "_secure_endpoint", False):
                # Back on the ordinary desktop after sign-in or UAC: dial its listener now, not
                # after the link's two-second reconnect wait.
                link.refresh()
            callback = getattr(self, 'on_status_change', None)
            if callback is not None:
                callback()
        elif peer and self.owner.resuming == peer and resume == "network":
            self._step(lambda owner: owner.resume_failed(peer, transient=True))
            if self.owner.resuming == peer:
                redial = getattr(link, "redial_now", None)
                if callable(redial):
                    redial(duration=owner_module.NETWORK_RESUME_WAIT,
                           interval=owner_module.NETWORK_RESUME_REDIAL)
        elif peer and self.owner.resuming == peer and resume:
            # That PC answered and closed again: its desktop is still switching (locking passes
            # through the sign-in desktop). Dial again shortly; the owner's wait bounds the tries.
            redial = threading.Timer(owner_module.RESUME_REDIAL,
                                     lambda: self.owner.resuming == peer and link.refresh())
            redial.daemon = True
            redial.start()
        elif peer and self.owner.resuming == peer:
            # A further failure of a link the owner was waiting on: nothing came back.
            self._step(lambda owner: owner.resume_failed(peer, transient=False))

    def _connection_worker(self):
        while not self.stop_event.is_set():
            try:
                self._sync_links()
                self._announce_changes()
                self._follow_the_peers()
            except Exception:
                self.logger.exception("keeping the links in step failed")
            self.stop_event.wait(self.cfg.reconnect_interval_s)

    def _follow_the_peers(self):
        """A peer that changed address after a router restart still beacons under its name: the link
        itself decides whether to try that address (down for ten seconds, once in thirty)."""
        discovery = self.discovery
        if discovery is None or not self.links:
            return
        machines = list(discovery.pcs())
        for link in list(self.links.values()):
            link.follow(machines)

    def _connect_via_ssh_fallback(self):
        try:
            return self.socket_factory(
                (SSH_FALLBACK_HOST, SSH_FALLBACK_PORT),
                timeout=CONNECT_TIMEOUT_SECONDS,
            )
        except OSError as exc:
            raise OSError(
                errno.EHOSTUNREACH,
                "Open /Applications/Beamer Tunnel.command",
            ) from exc

    def _name_of(self, peer):
        return self._label(lambda entry: entry.get("id") == peer) or self._up_names.get(peer) or tr("the other computer")

    # Link callbacks: each on a link's own thread

    def _link_state(self, link, up, text):
        kind = getattr(link, "kind", None)
        cancelled = not up and kind == "off"
        retry_stopped = cancelled and self._should_retry_stopped_link(link)
        if link.token == self._primary_token:
            if cancelled:
                if retry_stopped or not self.connected:
                    self.connection_status = tr("Waiting to connect")
            else:
                self.connection_status = text
        if not up:
            try:
                label = self._label(lambda entry: entry.get("token") == link.token)
            except Exception:
                label = None
            if cancelled:
                self.logger.info(
                    "link to %s: %s",
                    label or tr("a paired computer"),
                    text,
                )
            else:
                self.logger.warning(
                    "link to %s: %s",
                    label or tr("a paired computer"),
                    text,
                )
            try:
                platform = (link.entry() or {}).get("platform")
            except Exception:
                platform = None
            network_resume = bool(
                callable(getattr(link, "redial_now", None))
                and getattr(self, "_network_resume_enabled", True)
            )
            resume_mode = owner_module.resume_mode_for(
                platform, kind, network_resume=network_resume
            ) or False
            self._drop_up(link, resume=resume_mode)
            if retry_stopped:
                self._schedule_stopped_link_retry(link)
        callback = getattr(self, 'on_status_change', None)
        if callback is not None:
            callback()

    def _link_up(self, link, fields):
        if self.links.get(link.token) is not link:
            # Its machine went while the handshake finished: it must not take a place in the owner.
            return
        self._clear_stopped_retry(link.token)
        peer = protocol.id_text(fields["id"])
        self.clipboard_channel.forget(peer)
        self._up_names[peer] = fields["name"]
        self._accepts[peer] = bool(fields["accepts"])
        self._peers_up[peer] = link
        forget = getattr(self.clipboard, "forget_sync", None)
        if forget is not None:
            forget()
        shared_cap = getattr(protocol, "SHARED_POINTER_CAPABILITY", "shared_pointer_v1")
        link_caps = getattr(link, "caps", ())
        shared_ok = (shared_cap in link_caps and shared_cap in getattr(link, "_own_caps", link_caps))
        wide_cap = getattr(protocol, "WIDE_RESISTANCE_CAPABILITY", "resistance_2000_v1")
        extra = {"shared_pointer": True} if shared_ok else {}
        if wide_cap in link_caps:
            extra["wide_resistance"] = True
        self._step(lambda owner: owner.link_up(peer, fields["accepts"], **extra))
        if self.links.get(link.token) is not link:
            # Its machine went after the check above, and `_sync_links` ran its `_drop_up` before
            # this registered the link: undo what that could not see.
            if self._peers_up.get(peer) is link:
                del self._peers_up[peer]
            self._forget_held(peer)
            self._step(lambda owner: owner.link_down(peer))
            return
        awdl = getattr(self, "awdl_controller", None)
        if awdl is not None:
            local_addr_fn = getattr(self, "_link_local_address", None)
            local_addr = local_addr_fn(link) if local_addr_fn is not None else ""
            awdl.on_link_up(peer, local_addr or None, on_wifi=getattr(link, "on_wifi", None))
        self.logger.info("connected to %s", fields["name"])
        # The handshake may have just given a migrated machine its id, and its zones with it.
        self.zones_changed()
        self._announce_to(link, fields)
        self._peer_up(link, fields)
        self._refresh_file_peer(fields["id"])
        lock = getattr(self, "_links_lock", None)
        if lock is not None:
            with lock:
                self.__dict__.setdefault("_reconnected_setup_peers", set()).add(peer)
        else:
            self.__dict__.setdefault("_reconnected_setup_peers", set()).add(peer)
        if link.token == self._primary_token:
            self._primary_up(link, fields)
        callback = getattr(self, 'on_status_change', None)
        if callback is not None:
            callback()

    def _peer_up(self, link, fields):
        """Any machine's link is up: a hook for WakingController, which learns its hardware address."""

    def _primary_up(self, link, fields):
        """The primary peer's link is up: its saved address is the one now in use. A hook for
        WakingController, which learns the hardware address."""
        entry = link.entry() or {}
        host = entry.get("host")
        with self._cfg_lock:
            changed = bool(host) and host != self.cfg.host
            if changed:
                self.cfg = dataclasses.replace(self.cfg, host=host)
        if changed:
            callback = self.on_host_learned
            if callback is not None:
                try:
                    callback(host)
                except Exception:
                    self.logger.exception("saving the peer's new address failed")

    def _announce_to(self, link, fields):
        """What this Mac tells a peer the moment the link is up (WIRE.md section 3)."""
        runtime = getattr(self.book, "group_runtime", None)
        if runtime is not None and not getattr(link, "_secure_endpoint", False):
            runtime.connection(link.peer_id, True, link.caps.intersection(getattr(link, "_own_caps", ())), route="outbound")
        # `paired` goes before the shared picture: the receiver admits third-party tiles only from
        # the paired list it holds, and a picture is applied once per stamp.
        self._announce_paired(link)
        self.profiles_capable()
        self.reset_desk_peer(link.peer_id)
        self.crossing_link_up(link.peer_id)
        if "profiles" in link.caps:
            self.send_desk_to(link.peer_id)
        if "settings" in link.caps and "layout" not in link.caps:
            for message in self.announce():
                if message.get("type") == protocol.MSG_SETTINGS:
                    link.post(dict(message, data=settings_sync.for_capabilities(
                        message.get("data", {}), link.caps, own_id=protocol.id_text(self.identity()["id"]))))

    def _pairing_ids(self):
        return tuple(peerlist.paired_ids(self.book.peers()))

    def _announce_paired(self, link):
        ids = [protocol.read_id(ident) for ident in peerlist.paired_ids(self.book.peers(), exclude=link.peer_id)]
        link.post(protocol.paired_msg(ids))

    def _announce_changes(self):
        """Who this Mac has changed (a pairing made or removed): every live peer is told again."""
        ids = self._pairing_ids()
        if ids == self._paired_ids:
            return
        self._paired_ids = ids
        for link in list(self.links.values()):
            if link.live():
                self._announce_paired(link)

    def _link_message(self, link, message):
        kind = message.get("type")
        if kind == protocol.MSG_PING and protocol.read_ping(message) is not None:
            callback = getattr(self, "on_response_time", None)
            if callback is not None:
                callback()
        peer = link.peer_id
        try:
            if kind in group_runtime.MESSAGE_TYPES:
                runtime = getattr(self.book, "group_runtime", None)
                if (runtime is not None and self._peers_up.get(peer) is link and link.live()
                        and group_runtime.CAPABILITY in link.caps and group_runtime.CAPABILITY in getattr(link, "_own_caps", ())
                        and not getattr(link, "_secure_endpoint", False)):
                    runtime.handle(peer, message)
                return
            if not self.book.group_payload_allowed(peer, message):
                return
            if kind == 'desk_power':
                research = getattr(self, 'research', None)
                if research is not None:
                    research.receive(protocol.read_id(peer), message,
                        lambda: self._peers_up.get(peer) is link and link.live())
            elif kind == 'beam_invoke_result':
                self._beam_status(message['data']['status'])
            elif kind == clipboard_sync.MESSAGE:
                if clipboard_sync.CAPABILITY in link.caps:
                    began = getattr(message, "began_at", self.clock())
                    self.clipboard_channel.receive(peer, message, (began, self._clipboard_stamp_now(), link))
            elif kind == "file":
                if "files_v1" in link.caps:
                    self.file_transfers.receive(protocol.read_id(peer), message)
            elif kind == protocol.MSG_FILE_DRAG:
                if getattr(self, "file_drag", None) is not None:
                    self.file_drag.service.receive(protocol.read_id(peer), message)
            elif kind == protocol.MSG_DESKTOP_ACTION:
                if (self._peers_up.get(peer) is link and "desktop_actions_v1" in link.caps
                        and "desktop_actions_v1" in CAPABILITIES):
                    self.receive_desktop_action(peer, message, source=link)
            elif kind == protocol.MSG_SWITCH:
                read = protocol.read_switch(message)
                if read is not None:
                    self._note_clipboard()
                    data = {**read, "next": protocol.id_text(read["next"])}
                    self._step(lambda owner: owner.switch(peer, data))
            elif kind == protocol.MSG_CROSSING_HOLD_RESULT:
                read = protocol.read_crossing_hold(message, result=True)
                cap = protocol.CROSSING_HOLD_CAPABILITY
                if (read is not None and self._peers_up.get(peer) is link and link.live()
                        and cap in link.caps and cap in link._own_caps):
                    self._step(lambda state: state.crossing_hold_result(peer, read))
            elif kind == protocol.MSG_SHARED_FOCUS:
                read = protocol.read_shared_focus(message)
                cap = protocol.SHARED_POINTER_CAPABILITY
                if (read is not None and self._peers_up.get(peer) is link and link.live()
                        and cap in link.caps and cap in getattr(link, "_own_caps", link.caps)):
                    self._step(lambda owner: owner.shared_focus(peer, read))
            elif kind == protocol.MSG_ACCEPT:
                read = protocol.read_accept(message)
                if read is not None and self._peers_up.get(peer) is link:
                    self._note_clipboard()
                    def accept(owner):
                        wait = owner._wait
                        actions = owner.accept(peer, read) + owner.clipboard_pending()
                        if (wait is not None and wait.peer == peer and wait.route == read['route']
                                and owner._wait is None and owner.on == peer and self._peers_up.get(peer) is link):
                            confirm = getattr(link, 'confirm_audio_control', None)
                            if confirm is not None:
                                confirm(read['route'])
                        if (wait is not None and not wait.chain and owner._wait is None
                                and owner.on == wait.peer and owner._headless_pending is None):
                            self.logger.info("crossing result=accepted reason=acknowledged edge=%s",
                                             wait.edge if wait.edge in crossing.EDGES else "none")
                        return actions
                    self._step(accept)
            elif kind == protocol.MSG_REFUSE:
                read = protocol.read_refuse(message)
                if read is not None:
                    self._step(lambda owner: owner.refuse(peer, read))
            elif kind == protocol.MSG_ACCEPTS:
                read = protocol.read_accepts(message)
                if read is not None:
                    self._accepts[peer] = read["accepts"]
                    self._step(lambda owner: owner.accepts(peer, read["accepts"]))
            elif kind == protocol.MSG_CLIPBOARD:
                if not self.clipboard_settings()['receive_enabled']:
                    return
                began = getattr(message, "began_at", self.clock())
                read = protocol.read_clipboard(message)
                if read is not None:
                    # Rebuilt from what was read: the owner sends it on to the machine input is on.
                    clean = protocol.clipboard_msg(read["text"], read["image"])
                    self._step(lambda owner: owner.clipboard_arrived(peer, began, clean))
            elif kind == protocol.MSG_ARRANGEMENT:
                self._handle_arrangement(message, peer)
            elif kind == protocol.MSG_SETTINGS:
                data = message.get("data")
                if isinstance(data, dict) and "settings" in link.caps and self.on_settings is not None:
                    self.on_settings(data, peer)
            elif kind == protocol.MSG_IDENTIFY_SCREENS:
                labels = protocol.read_identify_screens(message)
                if labels is not None and "identify_screens" in link.caps:
                    self.receive_identify_screens(peer, labels)
            elif kind == protocol.MSG_PAIRED:
                ids = protocol.read_paired(message)
                if ids is not None:
                    texts = [protocol.id_text(ident) for ident in ids]
                    self.book.store_paired(peer, texts)
                    if self.on_paired is not None:
                        self.on_paired(peer, texts)
            elif kind == key_routes.REFUSED:
                if self._peers_up.get(peer) is link:
                    data = message["data"]
                    self._alert("Beamer", key_routes.refusal_text(data["key"], data["reason"], self._name_of(peer)))
            elif kind == input_blocked.MESSAGE:
                read = input_blocked.read(message)
                notices = self.__dict__.setdefault("_input_blocked_notices", input_blocked.DriverNotices())
                if (read is not None and input_blocked.CAPABILITY in link.caps
                        and notices.allow(peer, self._last_peer, time.monotonic(),
                                              admin_offer=read["admin_setting"])):
                    text = input_blocked.text(read, self._name_of(peer))
                    self.logger.warning("%s", text)
                    self._alert("Beamer", text)
                elif input_blocked.is_clear(message) and input_blocked.CAPABILITY in link.caps:
                    self._step(lambda owner: owner.unblocked(peer))
            else:
                self.logger.debug("ignoring inbound message of type %r", kind)
        except Exception:
            self.logger.exception("handling a %r from the other machine failed", kind)

    def _handle_arrangement(self, message, peer):
        """A machine changed which edge of its screen faces this one. Handed to the app, which owns
        the settings file, as (that machine's id, its edge, the stamp, who made it); nothing is
        applied here."""
        read = protocol.read_arrangement_v6(message, time.time())
        if read is None or self.on_arrangement is None or not peer:
            return
        args = (peer, read["edge"], read["set_at"], protocol.id_text(read["by"]), read.get("way_back"))
        if read.get("way_back_by"):
            args += (protocol.id_text(read["way_back_by"]),)
        self.on_arrangement(*args)

    def way_back(self, peer):
        """Whether one of this Mac's zones in use leads to `peer` and can fire: what every `arrangement`
        to it says as `way_back` (WIRE.md section 8)."""
        with self.book.lock:
            return ways.has_way({"peers": self.book.peers(), "zones": self.book.zones()}, peer)

    def way_back_by(self, peer):
        with self.book.lock:
            return ways.way_back_by({"machine_id": protocol.id_text(self.identity()["id"]),
                                     "peers": self.book.peers(), "zones": self.book.zones()}, peer)

    def send_arrangement(self, peer, mac_edge, set_at, by=None):
        """Tell `peer` which edge of this Mac faces it, stamped `set_at` by `by` (a b64 id, this Mac when
        None), with whether a way leads there, over this Mac's own link to it. Sent straight out: it is
        not input, and it goes whether or not input is redirected. False when that link is not up; the
        app then tries the link the peer opened."""
        link = self._peers_up.get(peer) if peer else None
        if link is None or not link.live():
            return False
        author = protocol.read_id(by) or bytes(self.identity()["id"])
        return link.post(protocol.arrangement_v6(
            mac_edge, int(set_at), author, way_back=self.way_back(peer),
            way_back_by=protocol.read_id(self.way_back_by(peer)),
        ))

    def send_settings(self, data, source=None, *, include_inbound=False):
        """Tell every peer that keeps Same on all machines this Mac's state, but `source` (the peer
        it came from, when this is a newer state passed on)."""
        source = protocol.id_text(source) if isinstance(source, bytes) else source
        sent = False
        outbound = set()
        for peer, link in list(self._peers_up.items()):
            if peer != source and "settings" in link.caps and link.live():
                sent = link.post(protocol.settings_msg(settings_sync.for_capabilities(
                    data, link.caps, own_id=protocol.id_text(self.identity()["id"])))) or sent
                outbound.add(peer)
        if include_inbound and self.responder is not None:
            for ident in self.responder.links():
                peer = protocol.id_text(ident)
                caps = self.responder.caps_of(ident) or ()
                if peer != source and peer not in outbound and "settings" in caps:
                    sent = self.responder.send(ident, protocol.settings_msg(settings_sync.for_capabilities(
                        data, caps, own_id=protocol.id_text(self.identity()["id"])))) or sent
        return sent

    # The owner

    def _step(self, call):
        """One call into the owner, its messages sent, and then what it asks for here (the
        pointer, an alert) done in the order it was decided in, whichever thread decided it."""
        with self._owner_lock:
            self.owner.resistance_px = int(self.crossing.resistance_px)
            effects = self._execute(call(self.owner))
            self._effects_lock.acquire()
        try:
            self._apply_effects(effects)
        finally:
            self._effects_lock.release()

    def _execute(self, actions):
        """Under `_owner_lock`: send what the owner says to send, and return the rest."""
        if getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and not self.owner.away and any(
                isinstance(action, owner_module.Moved) and action.to is None and action.left in getattr(self, "_reverse_peers", ())
                for action in actions):
            self.owner.set_input_mode(getattr(self.cfg, "input_mode", "both"))
        effects = []
        for action in actions:
            if not isinstance(action, (owner_module.Send, owner_module.SendClipboard, owner_module.SetClipboard, owner_module.Drop)):
                effects.append(action)
                continue
            try:
                if isinstance(action, owner_module.Drop):
                    self._drop(action.peer)
                elif isinstance(action, (owner_module.Send, owner_module.SendClipboard)):
                    self._deliver(action)
                else:
                    self._on_pasteboard(lambda message=action.message: self._set_clipboard(message))
            except Exception:
                # One message that cannot go must not stop the move it belongs to: its Moved is next.
                self.logger.exception("carrying out %s failed", type(action).__name__)
        # Every owner call that can set a deadline returns its actions through here.
        self._wake_outbound()
        return effects

    def _apply_effects(self, effects):
        self._report_crossing_hold()
        for effect in effects:
            if isinstance(effect, owner_module.Moved):
                self._on_moved(effect)
            elif isinstance(effect, owner_module.Unreachable):
                self._on_unreachable(effect)

    def _report_crossing_hold(self):
        reason = self.owner.crossing_hold_reason
        if reason == getattr(self, "_crossing_hold_reason", ""):
            return
        self._crossing_hold_reason = reason
        messages = {
            "unsupported": tr("The other computer does not support holding crossing. Input stays where it is."),
            "unstable": tr("Wait for the crossing to finish, then press Pause crossing again."),
            "rejected": tr("The other computer could not hold this input visit."),
            "timeout": tr("The other computer did not confirm the crossing hold."),
            "local_held": tr("Crossing is still paused on the other computer."),
        }
        if reason in messages:
            self._alert(tr("Pause crossing"), messages[reason])

    def _deliver(self, action):
        """Sends in the order the owner gave them, except that reading the pasteboard (which can take
        seconds, while the event tap waits for the owner's lock) is done on a thread of its own:
        what follows a clipboard read for the same peer waits for it, and everything else goes on."""
        if action.peer in getattr(self, "_reverse_peers", ()):
            if isinstance(action, owner_module.SendClipboard):
                return
            driving = self.owner.on == action.peer
            verdict = reverse_desktop.deliverable(action.message, action.peer, driving)
            if verdict != "send":
                if verdict == "drop":
                    # Not the let-go focus (that one reaches ReverseLink.post and keeps the Accept).
                    link = self._peers_up.get(action.peer)
                    if link is not None:
                        link.drop("user")
                return
        bundle = (action.message.get('bundle') if isinstance(action, owner_module.Send)
                  and action.message.get('type') == 'clipboard_bundle' else None)
        epoch = getattr(action, "clipboard_epoch", None)
        generation = stamp = None
        if bundle is not None:
            if not self.owner.allows_clipboard(epoch):
                return
            stamp = action.message.get('_clipboard_stamp', self._clipboard_stamp_now())
            action = owner_module.Send(action.peer, {**action.message, '_clipboard_stamp': stamp}, clipboard_epoch=epoch)
        if isinstance(action, owner_module.SendClipboard):
            if not self.owner.allows_clipboard(epoch):
                return
            stamp = self._clipboard_stamp
            generation = self.owner._visit_route
        with self._clip_lock:
            waiting = self._clip_wait.get(action.peer)
            if waiting is not None:
                if (isinstance(action, owner_module.Send) and waiting
                        and isinstance(waiting[-1], owner_module.Send)):
                    previous = waiting[-1].message
                    merged = None
                    if (action.message.get("type") == protocol.MSG_MOUSEMOVE
                            and previous.get("type") == protocol.MSG_MOUSEMOVE):
                        link = self._peers_up.get(action.peer)
                        caps = link.caps if link is not None else ()
                        merged = protocol.coalesce_mousemove(previous, action.message,
                                                             preserve_path="motion_path" in caps)
                    elif (action.message.get("type") == protocol.MSG_SCROLL
                          and previous.get("type") == protocol.MSG_SCROLL):
                        merged = protocol.coalesce_scroll(previous, action.message)
                    if merged is not None:
                        waiting[-1] = owner_module.Send(action.peer, merged)
                        return
                waiting.append((action, generation, stamp, epoch) if isinstance(action, owner_module.SendClipboard) else action)
                return
            if isinstance(action, owner_module.SendClipboard) or bundle is not None:
                waiting = self._clip_wait[action.peer] = collections.deque()
                try:
                    self._on_pasteboard_locked(
                        lambda peer=action.peer, bundle=bundle, stamp=stamp, generation=generation, epoch=epoch:
                        self._clipboard_then_rest(peer, waiting, bundle, stamp, generation, epoch)
                    )
                except RuntimeError:
                    # No thread at shutdown: nothing must wait behind a read that never starts.
                    del self._clip_wait[action.peer]
                    raise
                return
        self._send(action)

    def _on_pasteboard(self, job):
        with self._clip_lock:
            self._on_pasteboard_locked(job)

    def _on_pasteboard_locked(self, job):
        """Under `_clip_lock`: `job` done after every pasteboard job before it, on the one thread
        that does them, started when there is none."""
        self._pasteboard_jobs.append(job)
        if self._pasteboard_busy:
            return
        try:
            threading.Thread(target=self._pasteboard_worker, name="Beamer-clipboard", daemon=True).start()
        except RuntimeError:
            self._pasteboard_jobs.pop()
            raise
        self._pasteboard_busy = True

    def _pasteboard_worker(self):
        while True:
            with self._clip_lock:
                if not self._pasteboard_jobs:
                    self._pasteboard_busy = False
                    return
                job = self._pasteboard_jobs.popleft()
            try:
                # A continuously busy queue need not let this thread's native pool drain.
                with objc.autorelease_pool():
                    job()
            except Exception:
                self.logger.exception("pasteboard work failed")

    def _clipboard_then_rest(self, peer, waiting, bundle=None, stamp=None, generation=None, epoch=None):
        """The clipboard for `peer`, then what `waiting` held behind it, in order. `waiting` belongs to
        the link it was made on: once that link is lost (`_forget_held`) none of it is sent, as the
        machine that reconnects will be taken afresh. A clipboard asked for again takes its turn
        among the pasteboard's other work, behind any write decided before it."""
        sent = False
        current_stamp = self._clipboard_stamp_now()
        if bundle is None and current_stamp is not None and current_stamp == self._clipboard_written_stamp:
            # A known peer write queued before this read may replace its original source stamp.
            stamp = current_stamp
        try:
            for attempt in range(3):
                if not self.owner.allows_clipboard(epoch):
                    sent = None
                    break
                if generation is not None and (self.owner.on != peer or self.owner._visit_route != generation):
                    break
                if attempt:
                    time.sleep(0.05)
                    if stamp is None or self._clipboard_stamp_now() != stamp:
                        break
                try:
                    sent = self._send_clipboard(peer, waiting, bundle, stamp, generation, epoch)
                except Exception:
                    if attempt == 2:
                        self.logger.exception("the clipboard could not be sent")
                        self.clipboard_channel.note('error', 'send', detail='read', peer=peer)
                if sent is not False:
                    break
        finally:
            if sent is False and bundle is None:
                with self._owner_lock:
                    self.owner.clipboard_failed(peer)
        while True:
            with self._clip_lock:
                if self._clip_wait.get(peer) is not waiting:
                    return
                if not waiting:
                    del self._clip_wait[peer]
                    return
                action = waiting.popleft()
                generation = stamp = next_epoch = None
                if isinstance(action, tuple):
                    action, generation, stamp, next_epoch = action
                else:
                    next_epoch = getattr(action, "clipboard_epoch", None)
                bundle = (action.message.get('bundle') if isinstance(action, owner_module.Send)
                          and action.message.get('type') == 'clipboard_bundle' else None)
                if isinstance(action, owner_module.SendClipboard) or bundle is not None:
                    if bundle is not None:
                        stamp = action.message.get('_clipboard_stamp')
                    self._on_pasteboard_locked(
                        lambda bundle=bundle, stamp=stamp, generation=generation, next_epoch=next_epoch:
                        self._clipboard_then_rest(peer, waiting, bundle, stamp, generation, next_epoch)
                    )
                    return
            try:
                self._send(action)
            except Exception:
                self.logger.exception("a message held behind the clipboard could not be sent")

    def _drop(self, peer):
        """A hand-over given up before its answer: that machine's link is closed, which ends any
        ownership a late accept began there, and it reconnects (WIRE.md section 5)."""
        self._forget_held(peer)
        link = self._peers_up.get(peer)
        if link is not None:
            link.drop(owner_module.DROPPED)

    def _forget_held(self, peer):
        """`peer`'s link is lost: what waited for its clipboard is for a link that is gone."""
        if hasattr(self, "_keyboard_sync"):
            self._keyboard_sync.forget(peer)
        self.clipboard_channel.forget(peer)
        with self._clip_lock:
            self._clip_wait.pop(peer, None)
        for held in tuple(self._sent_names):
            if held[0] == peer:
                self._sent_names.pop(held, None)

    def _fn_sync_target(self):
        """Visit token (peer, visit_route) while keyboard input is redirected to a peer with
        input_language and keyboard_sync is on; None otherwise."""
        if not getattr(self.cfg, "keyboard_sync", False) or not self.keyboard_redirecting:
            return None
        peer = self.owner.on
        link = self._peers_up.get(peer) if peer else None
        if link is None or protocol.INPUT_LANGUAGE_CAPABILITY not in link.caps:
            return None
        return (peer, self.owner._visit_route)

    def _send(self, send):
        if not getattr(self.cfg, "keyboard_sync", False) or not hasattr(self, "_keyboard_sync"):
            if hasattr(self, "_keyboard_sync"):
                self._keyboard_sync.forget(send.peer)
            self._send_part(send)
            return
        link = self._peers_up.get(send.peer)
        if link is None:
            return
        for message in self._keyboard_sync.messages(
            send.peer, send.message, enabled=True, caps=link.caps
        ):
            self._send_part(owner_module.Send(send.peer, message, clipboard_epoch=send.clipboard_epoch))

    def _send_part(self, send):
        link = self._peers_up.get(send.peer)
        if link is None:
            return
        message = send.message
        if message.get("type") == protocol.MSG_FOCUS and "physical_display_v1" in link.caps:
            from core.physical_displays import display_at
            try:
                source = display_at(self.crossing_display_map(), desktop_mac.cursor_position())
            except (RuntimeError, OSError, TypeError, ValueError):
                source = None
            if source is not None:
                message = {**message, "data": {**message["data"], "source_display": source}}
        if not self.book.group_payload_allowed(send.peer, message, outgoing=True):
            return
        if message.get("type") in protocol.INPUT_TYPES and not self.book.group_input_allowed(send.peer):
            return
        if message.get("type") == protocol.MSG_TEXT and "_pressed_keys" in message:
            message = dict(message)
            message.pop("_pressed_keys")
            # Only wire-owned modifiers participate. Home-owned and ignored keys never reach this table.
            modifiers = sorted({name for (peer, _physical), name in self._sent_names.items()
                                if peer == send.peer and name in {
                                    "shift", "shift_r", "ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r"}})
            parts = ([{"type": protocol.MSG_KEYUP, "data": {"key": key}} for key in modifiers]
                     + [message]
                     + [{"type": protocol.MSG_KEYDOWN, "data": {"key": key}} for key in reversed(modifiers)])
            for part in parts:
                if not link.send_input(part):
                    if link.live():
                        link.drop(tr("The outbound queue filled"))
                    return
            return
        if message.get("type") == protocol.MSG_KEYDOWN and message.get("data", {}).get("key") == "tab":
            for transition in self._switcher_transition(send.peer, link):
                if not link.send_input(transition):
                    if link.live():
                        link.drop(tr("The outbound queue filled"))
                    return
        if message.get('type') == 'clipboard_bundle':
            if not self.owner.allows_clipboard(send.clipboard_epoch):
                return
            if message.get('_clipboard_stamp', self._clipboard_stamp_now()) != self._clipboard_stamp_now():
                return
            bundle = message['bundle']
            if clipboard_sync.CAPABILITY not in link.caps:
                convert = getattr(self.clipboard, 'legacy_bundle', None)
                if convert is not None:
                    bundle = convert(bundle)
            self.clipboard_channel.send(send.peer, bundle, link.caps)
            return
        if message.get('type') == protocol.MSG_CLIPBOARD:
            if not self.clipboard_settings()['send_enabled'] or not self.owner.allows_clipboard(send.clipboard_epoch):
                return
        if message.get("type") == gestures.CHORD:
            receiver = "mac" if keytable.is_mac(link.peer_platform) else "windows"
            for part in gestures.chord_for(message["data"]["action"], receiver):
                if message.get("_pointer_gesture") and part["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
                    part["data"]["pointer_gesture"] = True
                if not link.send_input(part):
                    if link.live():
                        link.drop(tr("The outbound queue filled"))
                    return
            return
        if message.get("type") in protocol.INPUT_TYPES:
            message = self._for_peer(message, link)
            if message is None:
                return
            sent = link.send_input(message)
        else:
            sent = link.post(message)
        if not sent and link.live():
            link.drop(tr("The outbound queue filled"))

    def _switcher_transition(self, peer, link):
        sent = {physical: name for (sent_peer, physical), name in self._sent_names.items() if sent_peer == peer}
        messages, held_as = special_keys.switcher_transitions(OWN_PLATFORM, link.peer_platform, sent)
        for physical, name in held_as.items():
            self._sent_names[(peer, physical)] = name
        return messages

    def _key_style(self):
        return config_module.key_map_style(self.cfg.key_map) or self.cfg.key_map

    def _for_peer(self, message, link):
        """A captured input message as the peer it is going to names it: modifiers by the key
        table (WIRE.md section 7), and media keys only to a peer that acts on them."""
        if message.get("type") == protocol.MSG_SCROLL:
            cap = protocol.SCROLL_PHASES_CAPABILITY
            if cap not in link.caps or cap not in getattr(link, "_own_caps", ()):
                data = {key: value for key, value in message["data"].items() if key not in ("phase", "momentum")}
                return dict(message, data=data)
            return message
        if message.get("type") not in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
            return message
        data = dict(message["data"])
        key = data.get("key")
        if key in MEDIA_KEY_NAMES:
            if "media_keys" not in link.caps and message["type"] == protocol.MSG_KEYDOWN:
                self._alert("Beamer", key_routes.refusal_text(key, "unsupported", self._name_of(link.peer_id)))
            return message if "media_keys" in link.caps else None
        held = (link.peer_id, key)
        if message["type"] == protocol.MSG_KEYUP and held in self._sent_names:
            sent = {physical: name for (peer, physical), name in self._sent_names.items() if peer == held[0]}
            name = special_keys.release_key(key, sent)
            self._sent_names.pop(held)
            if name is None:
                return None
        elif message["type"] == protocol.MSG_KEYDOWN and held in self._sent_names:
            name = self._sent_names[held]
        else:
            name = keytable.wire_name(key, OWN_PLATFORM, link.peer_platform, self._key_style())
            name = special_keys.wire_name(name, OWN_PLATFORM, link.peer_platform)
            if name is None:
                return None
            if message["type"] == protocol.MSG_KEYDOWN:
                self._sent_names[held] = name
        data["key"] = name
        return {"type": message["type"], "data": data}

    def _on_moved(self, moved):
        if moved.to is not None:
            self.logger.info("crossing result=%s reason=%s edge=%s",
                             "accepted" if moved.why == "switch" else "pending",
                             "acknowledged" if moved.why == "switch" else "take_sent",
                             moved.edge if moved.edge in crossing.EDGES else "none")
        else:
            why = moved.why if moved.why in (*owner_module.REFUSALS, "refused", "no_answer", "link_lost", "asked",
                                            "switch", "taken_over", "split_unsupported", "display_peer_unsupported", "buffer_overflow") else "unknown"
            self.logger.info("crossing return result=%s reason=%s edge=%s",
                             "returned" if why in ("asked", "switch", "link_lost", "taken_over") else "refused",
                             why, moved.edge if moved.edge in crossing.EDGES else "none")
        if (getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and moved.to in getattr(self, "_reverse_peers", ())
                and (self.owner.on != moved.to or not self._ready(moved.to))):
            return
        display_peer_return = feature_flags.VM_DISPLAY_ENABLED and self._display_peer_visit is not None
        capture_context = self.beam_capture.context
        if capture_context is not None:
            next_destination = (protocol.id_text(moved.to) if isinstance(moved.to, bytes)
                                else moved.to or protocol.id_text(self.identity()["id"]))
            if capture_context.destination_id != next_destination:
                self._beam_route_generation += 1
                self.cancel_beam_capture("route_change")
        destination = self._name_of(moved.to) if moved.to is not None else "home"
        # The log names the destination's landing edge, not this Mac's departure edge. Unnamed, a take
        # through this Mac's right edge read as a left-edge crossing, causing both attempts to push
        # an edge with no zone. A move to a named display lands
        # on its `side` (arrival_point); a headless visit's `edge` is then this Mac's departure side.
        landing = moved.side if moved.display is not None and moved.side in crossing.EDGES else moved.edge
        self.logger.info(
            "move applied: to %s from %s why %s%s (thread %s)",
            destination,
            self._name_of(moved.left) if moved.left is not None else "home",
            moved.why,
            (f" at the {landing} edge of {'this Mac' if moved.to is None else destination}"
             if isinstance(landing, str) else ""),
            threading.current_thread().name,
        )
        if moved.why == "switch":
            self.logger.info("move started by peer request")
        elif moved.to is not None:
            cause = self._move_reason or ("edge" if moved.edge else "shortcut")
            self.logger.info("move started by %s", cause)
        if moved.to is not None:
            self._last_tap_event_at = self.clock()
            from core import return_edge as _return_edge
            cfg = getattr(self, "cfg", None)
            crossing_cfg = getattr(cfg, "crossing", None)
            park_on_leave = _return_edge.normalise_centre_pointer_on_leave(
                crossing_cfg.get("centre_pointer_on_leave") if isinstance(crossing_cfg, dict) else False
            )
            # A shortcut home leaves the pointer parked at the departure edge unless centred on leave.
            if moved.edge in crossing.EDGES and self.owner.sends("mouse"):
                self._waiting_for_interior_motion = not park_on_leave
            with self._repair_lock:
                self._repair_disagreement_seen = False
            if not self.redirecting:
                self.redirect_started_at = self.clock()
                self.redirecting = True
                if self.owner.sends("mouse"):
                    current_pin = self._capture_cursor_pin_point()
                    self.cursor_pin_point = (
                        self._leave_park_point(current_pin) if park_on_leave else current_pin
                    )
                    self._set_cursor_follows_mouse(False)
                    self.pointer.hide()
                    if park_on_leave:
                        self._warp_cursor_to_pin()
            # Again for a hand-over from one machine to another, which leaves `redirecting` as it is.
            follow = getattr(self, "_follow_caps_lock", None)
            if follow is not None:
                follow(moved.to)
            self._last_peer = moved.to
            notify_audio = getattr(self, "_notify_audio_focus", None)
            if notify_audio is not None:
                notify_audio(moved.to)
            self.logger.info("redirecting input to %s", self._name_of(moved.to))
            callback = getattr(self, 'on_status_change', None)
            if callback is not None:
                callback()
            return
        if moved.why == "switch" and moved.edge in crossing.EDGES:
            # Before the cleanup hands the pointer back to the hand, so no event lands between.
            self._waiting_for_interior_motion = True
            self.crossing.start_grace(self.clock())
        self._local_cleanup()
        from core.link_trace import dump_peer
        dump_peer(moved.left, moved.why)
        other = ""
        if isinstance(moved.other, bytes) and moved.other != bytes(self.identity()["id"]):
            other = peerlist.label_for(self.book.peers(), peer_id=protocol.id_text(moved.other))
        name = self._name_of(moved.left)
        text = peerlist.refusal_text("desktop_switch" if moved.desktop_switch else moved.why, name, other)
        if moved.why == "taken_over":
            text = (tr("{machine} took over {name}").format(machine=other, name=name) if other else
                    tr("Another computer took over {name}").format(name=name))
        if text is None and moved.why in WHY_TEXT:
            text = tr(WHY_TEXT[moved.why]).format(name=name)
        if text is not None:
            self.logger.warning("%s; input returned to this Mac", text)
            self._alert("Beamer", text)
        if moved.why == "switch":
            def current():
                with self._owner_lock:
                    return moved.route is not None and self.owner.on is None and self.owner.route == moved.route
            self._arrive(moved.edge, moved.offset, moved.display, moved.side, moved.left,
                         prefer_notch=getattr(moved, "notch_return", False) and not display_peer_return,
                         current=current)

    def _arrive(self, edge, offset, display=None, side=None, peer=None, prefer_notch=False, current=None):
        """The other machine sent input back: land the pointer where it left, `edge` being the edge
        of this Mac to arrive at and `offset` the fraction along it, or below the notch when the
        active notch visit returns through its own stretch. Without an edge the pointer stays where
        it was and the arrival says so."""
        peer = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        crossed = edge in crossing.EDGES and isinstance(offset, (int, float)) and not isinstance(offset, bool)
        cfg = getattr(self, "cfg", None)
        settings = getattr(cfg, "crossing", {})
        if crossed:
            centering = screen_options.landing_mode(settings.get(screen_options.LANDING), display,
                                                   settings.get("cursor_centering"))
        else:
            display, centering = self._shortcut_landing(display)
        point = None
        via = None
        way = None
        if crossed:
            try:
                arrival_edge = edge
                notch = self.notch_range
                at_notch = bool(prefer_notch and notch is not None and peer)
                if at_notch:
                    edge = "top"
                    via = "notch"
                    point = crossing.CrossingEngine.notch_arrival_point(
                        notch, self.notch_depth, self._current_desktop_bounds(), displays=self._current_displays())
                else:
                    via = "edge"
                    point = crossing.CrossingEngine.arrival_point(
                        edge, offset, self._current_desktop_bounds(), displays=self._current_displays(),
                        display=display, side=side,
                        center=return_edge.should_centre_arrival(centering, via_edge=True))
                from core import crossing_designs
                identity_fn = getattr(self, "identity", None)
                identity = identity_fn() if callable(identity_fn) else None
                own_id = protocol.id_text(identity["id"]) if isinstance(identity, dict) and "id" in identity else None
                designs = cfg.crossing.get("crossing_designs") if cfg is not None and hasattr(cfg, "crossing") else None
                way = crossing_designs.arrival_way(designs, peer, own_id, arrival_edge, offset, notch=at_notch)
            except Exception:
                self.logger.exception("failed to place the pointer on arrival")
            else:
                self._warp_cursor_to(point)
                sync = getattr(self, "_sync_after_arrival_warp", None)
                if callable(sync):
                    sync(point, crossed=True)
        elif return_edge.should_centre_arrival(centering, via_edge=False):
            try:
                point = crossing.CrossingEngine.arrival_point(
                    None, None, self._current_desktop_bounds(), displays=self._current_displays(),
                    display=display, center=True)
            except Exception:
                self.logger.exception("failed to centre the pointer on shortcut arrival")
            else:
                self._warp_cursor_to(point)
                sync = getattr(self, "_sync_after_arrival_warp", None)
                if callable(sync):
                    sync(point, crossed=False)
        # `pin` is where the pointer landed, for the arrival effect; None when it was not placed.
        self._notify_crossing("arrive", crossing.Step(
            mac_edge=edge if edge in crossing.EDGES else None,
            offset=offset if crossed else None,
            pin=point,
            via=via,
            way=way,
            peer=peer if isinstance(peer, str) else None,
            arrival_current=current,
        ))

    def _sync_after_arrival_warp(self, point, *, crossed):
        """Clear local seam/crossing tracking to the landed point after an arrival warp."""
        local_screens = getattr(self, "local_screens", None)
        if local_screens is not None:
            local_screens.reset()
        self._local_screens_pointer = point
        self._local_action_pointer = None
        engine = getattr(self, "crossing", None)
        if engine is not None:
            engine.reset()
            engine._last_x, engine._last_y = point
        if crossed:
            self._waiting_for_interior_motion = True

    def _on_unreachable(self, unreachable):
        from core.link_trace import dump_peer
        dump_peer(unreachable.peer, unreachable.why)
        name = self._name_of(unreachable.peer)
        why = unreachable.why
        if why == "unreachable" and self._accepts.get(unreachable.peer) is False:
            why = "not_allowed"
        self.logger.info("crossing result=refused reason=%s",
                         why if why in (*owner_module.REFUSALS, "refused", "no_answer", "link_lost", "unreachable") else "unknown")
        other = ""
        if isinstance(unreachable.other, bytes) and unreachable.other != bytes(self.identity()["id"]):
            other = peerlist.label_for(self.book.peers(), peer_id=protocol.id_text(unreachable.other))
        text = peerlist.refusal_text(why, name, other)
        if text is None:
            text = tr(WHY_TEXT.get(why, N_("{name} could not be reached"))).format(name=name)
        self.logger.warning("%s", text)
        self._alert("Beamer", text)

    # The clipboard (WIRE.md section 5)

    def _clipboard_stamp_now(self):
        stamp = getattr(self.clipboard, "change_stamp", None)
        if stamp is None:
            return None
        try:
            return stamp()
        except Exception:
            self.logger.exception("could not read the clipboard's change stamp")
            return None

    def _note_clipboard(self):
        """Before this Mac takes a peer: if the clipboard changed by its owner's hand since this
        Mac last wrote it from a peer, no peer holds what it holds now."""
        stamp = self._clipboard_stamp_now()
        if stamp is not None and stamp != self._clipboard_stamp:
            self._clipboard_stamp = stamp
            self.clipboard_channel.forget()
            with self._owner_lock:
                self.owner.clipboard_changed()
            return True
        return False

    def _send_clipboard(self, peer, waiting, bundle=None, expected_stamp=None, generation=None, epoch=None):
        """Negotiate a guarded native read or relay, holding input until the peer applies it."""
        if not self.owner.allows_clipboard(epoch):
            return None
        if not self.book.group_payload_allowed(peer, {"type": clipboard_sync.MESSAGE}, outgoing=True):
            self.clipboard_channel.note('blocked', 'send', detail='pairing', peer=peer)
            return
        if self._peers_up.get(peer) is None:
            return
        stamp = self._clipboard_stamp_now()
        if ((bundle is not None or expected_stamp is not None) and expected_stamp != stamp
                or generation is not None and (self.owner.on != peer or self.owner._visit_route != generation)):
            return
        caps = self._peers_up[peer].caps
        if bundle is None:
            bundle = clipboard_sync.read_bundle(self.clipboard, self.clipboard_settings(),
                                                legacy=clipboard_sync.CAPABILITY not in caps)
        elif clipboard_sync.CAPABILITY not in caps:
            convert = getattr(self.clipboard, 'legacy_bundle', None)
            if convert is not None:
                bundle = convert(bundle)
        with self._clip_lock:
            if self._clip_wait.get(peer) is not waiting:
                return False
        if not self.owner.allows_clipboard(epoch):
            return None
        link = self._peers_up.get(peer)
        if link is None:
            return
        if (self._clipboard_stamp_now() != stamp
                or generation is not None and (self.owner.on != peer or self.owner._visit_route != generation)):
            return
        if bundle.get('blocked'):
            self.clipboard_channel.note('blocked', 'send', detail=bundle['reason'], peer=peer)
            return None
        if not (bundle.get('representations') or bundle.get('files')):
            return None
        if bundle.get('files') and not bundle.get('blocked'):
            self.clipboard_files(peer, bundle['files'])
            self.clipboard_channel.note('complete', 'send', detail=N_('Copied files offered in Transfers; acceptance required.'))
            return True
        sent = self.clipboard_channel.send(peer, bundle, link.caps)
        if not sent and self.clipboard_channel.status()['state'] == 'blocked':
            return None
        if sent and clipboard_sync.CAPABILITY in link.caps:
            return self.clipboard_channel.wait(peer)
        return sent

    def _set_clipboard(self, message):
        if not self.clipboard_settings()['receive_enabled']:
            return False
        bundle = message.get('bundle') if message.get('type') == 'clipboard_bundle' else clipboard_sync.legacy_bundle(message)
        if bundle is None:
            return False
        started_stamp = self._clipboard_stamp_now()
        for attempt in range(3):
            if attempt:
                time.sleep(0.05)
                if started_stamp is None or self._clipboard_stamp_now() != started_stamp:
                    break
            try:
                written = clipboard_sync.apply_bundle(self.clipboard, bundle, expected_stamp=started_stamp,
                                                      allowed=lambda: self.clipboard_settings()['receive_enabled'])
            except Exception:
                written = False
                if attempt == 2:
                    self.logger.exception("failed to set the local clipboard from an inbound message")
            if written:
                stamp = getattr(self.clipboard, "write_stamp", self._clipboard_stamp_now)()
                with self._owner_lock:
                    self._clipboard_stamp = stamp
                    self._clipboard_written_stamp = stamp
                return True
        self.logger.warning("failed to set the local clipboard from an inbound message")
        with self._owner_lock:
            self.owner.clipboard_changed()
        return False

    # The outbound worker

    def _outbound_timeout(self):
        # The flag is raised before the state is read, and a waker changes the state before it
        # reads the flag, so one of the two always sees the other and no wake is lost.
        self._outbound_resting = True
        stop_event = getattr(self, "stop_event", None)
        if stop_event is not None and stop_event.is_set():
            self._outbound_resting = False
            return 0.0
        if (self.redirecting or self.headless_service is not None or self._headless_runtime is not None
                or self.owner.deadline() is not None):
            self._outbound_resting = False
            return OUTBOUND_TICK_SECONDS
        return None

    def _wake_workers(self):
        self._wake_outbound()
        self._wake_beam_results()

    def _wake_outbound(self):
        if getattr(self, "_outbound_resting", False):
            self._outbound_resting = False
            try:
                self.outbound.put_nowait(_OUTBOUND_WAKE)
            except queue.Full:
                pass

    def _outbound_worker(self):
        while not self.stop_event.is_set():
            message = None
            consumed = 0
            try:
                try:
                    message = self.outbound.get(timeout=self._outbound_timeout())
                except queue.Empty:
                    if not self.stop_event.is_set():
                        self._owner_tick()
                    continue
                finally:
                    self._outbound_resting = False
                if message is _OUTBOUND_WAKE:
                    message = None
                    self.outbound.task_done()
                    if not self.stop_event.is_set():
                        self._owner_tick()
                    continue
                consumed = 1
                if (isinstance(message, dict) and not message.get("_retained")
                        and message.get("type") == protocol.MSG_SCROLL
                        and hasattr(self.outbound, "mutex")):
                    with self.outbound.mutex:
                        while self.outbound.queue:
                            following = self.outbound.queue[0]
                            if (not isinstance(following, dict) or following.get("_retained")
                                    or following.get("type") != protocol.MSG_SCROLL):
                                break
                            merged = protocol.coalesce_scroll(message, following)
                            if merged is None:
                                break
                            message = merged
                            self.outbound.queue.popleft()
                            consumed += 1
                        self.outbound.not_full.notify_all()
                self._process_outbound(message)
                message = None
                self._owner_tick()
            except Exception:
                # One bad message or tick must not end the only thread that drains this queue:
                # nothing restarts it, and the tap would keep swallowing input into a queue nobody reads.
                kind = message.get("type") if isinstance(message, dict) else message
                self._force_local(
                    f"outbound message {kind!r} failed" if message is not None else "the owner's timer failed"
                )
                self.logger.exception("outbound worker recovered")
            finally:
                for _ in range(consumed):
                    self.outbound.task_done()

    def _owner_tick(self):
        self._check_tap_watchdog()
        if self.redirecting and not self.receiving and self._note_clipboard():
            self._step(lambda owner: owner.clipboard_pending())

        if self.headless_service is not None:
            try:
                if getattr(self.headless_service, "role", None) != "viewer":
                    self.headless_service.tick()
            except (AttributeError, RuntimeError):
                self.logger.exception("The opted-in headless session tick failed")
        runtime = self._headless_runtime
        if runtime is not None:
            pending = self._headless_pending
            route = pending.get("route") if pending is not None else self._headless_route
            peer = route.get("zone", {}).get("peer") if isinstance(route, dict) else None
            link = self._peers_up.get(peer) if peer is not None else None
            locked = link is not None and getattr(link, "peer_locked", False)
            output = pending.get("output") if pending is not None else self._headless_output
            selected = route.get("overlay_lease", {}).get("viewer_output") if isinstance(route, dict) else None
            current_output = self._headless_output_descriptor(selected) if selected is not None else None
            output_changed = (output is not None and (current_output is None
                              or current_output.get("display_id") != output.get("display_id")
                              or current_output.get("width") != output.get("width")
                              or current_output.get("height") != output.get("height")
                              or current_output.get("generation") != output.get("generation")))
            if peer is not None and (link is None or not link.live() or locked):
                self._headless_emergency("peer_locked" if locked else "link_lost", peer=peer)
            elif output_changed or not self.input_ready:
                self._headless_emergency("output_changed" if output_changed else "local_input_unavailable",
                                         peer=peer)
            elif self.headless_service is None:
                runtime.tick()
        deadline = self.owner.deadline()
        if deadline is not None and self.clock() >= deadline:
            self._step(lambda owner: owner.tick())

    def _seconds_since_tap_input(self):
        ages = []
        for attr, _label in TAP_HID_EVENT_LABELS:
            code = getattr(self.quartz, attr, None)
            if code is None:
                continue
            try:
                age = float(self.quartz.CGEventSourceSecondsSinceLastEventType(
                    self.quartz.kCGEventSourceStateHIDSystemState, code))
            except Exception:
                continue
            if math.isfinite(age):
                ages.append(age)
        return min(ages) if ages else None

    def _check_tap_watchdog(self):
        if not self.redirecting:
            self._hid_unseen_since = None
            return
        self._check_away_allowed()
        if not self.redirecting:
            self._hid_unseen_since = None
            return
        try:
            seconds_ago = float(self.quartz.CGEventSourceSecondsSinceLastEventType(
                self.quartz.kCGEventSourceStateHIDSystemState,
                self.quartz.kCGAnyInputEventType,
            ))
        except Exception:
            self.logger.debug("could not read the last HID event time", exc_info=True)
            return
        now = self.clock()
        latest_hid_event = now - seconds_ago
        if latest_hid_event <= self._last_tap_event_at + TAP_HID_CLOCK_SLACK_SECONDS:
            self._hid_unseen_since = None
            return
        tap_input_ago = self._seconds_since_tap_input()
        if tap_input_ago is not None:
            latest_hid_event = now - tap_input_ago
            if latest_hid_event <= self._last_tap_event_at + TAP_HID_CLOCK_SLACK_SECONDS:
                self._hid_unseen_since = None
                return
        # The HID system stamps an event before the tap is called with it, so the first input after
        # a pause is always newer than the tap's last event for a few milliseconds. Comparing the two
        # times alone sent input home 18 ms after a touch that ended a 14 s pause. The
        # tap is dead only when input it has not seen stays unseen for the whole stall time.
        if self._hid_unseen_since is None or self._hid_unseen_since <= self._last_tap_event_at:
            self._hid_unseen_since = latest_hid_event
        if now - self._hid_unseen_since <= TAP_HID_STALL_SECONDS:
            return
        import math as _math

        hid_event_labels = TAP_HID_EVENT_LABELS
        last_tap = self._last_tap_event_at
        gap = latest_hid_event - last_tap
        unseen_for = now - self._hid_unseen_since
        disabled_reason = getattr(self, "_last_tap_disabled_reason", None) or "none"
        last_tap_raw = getattr(self, "_last_tap_event_type", None)
        last_tap_event = "unknown"
        if last_tap_raw is not None:
            last_tap_event = str(last_tap_raw)
            for attr, label in hid_event_labels + (
                ("kCGEventTapDisabledByTimeout", "tap_disabled_by_timeout"),
                ("kCGEventTapDisabledByUserInput", "tap_disabled_by_user_input"),
            ):
                if getattr(self.quartz, attr, None) == last_tap_raw:
                    last_tap_event = label
                    break
        ages = []
        for attr, label in hid_event_labels:
            code = getattr(self.quartz, attr, None)
            if code is None:
                continue
            try:
                age = float(self.quartz.CGEventSourceSecondsSinceLastEventType(
                    self.quartz.kCGEventSourceStateHIDSystemState,
                    code,
                ))
            except Exception:
                continue
            if _math.isfinite(age):
                ages.append((age, label))
        if not ages or len({age for age, _label in ages}) <= 1:
            event_type = "unknown"
        else:
            best_age, best_label = min(ages, key=lambda item: item[0])
            event_type = best_label if best_age <= seconds_ago + 0.05 else "other"

        tap_enabled_before = self._tap_enabled(self.event_tap)
        self._hid_unseen_since = None
        self.logger.warning("the event tap is not receiving input while redirected")
        with self._owner_lock:
            peer = self.owner.on
        self._return_local()
        from core.link_trace import dump_peer
        dump_peer(peer, "tap_unresponsive")
        tap = self.event_tap
        reenable_result = "no_tap"
        if tap is not None:
            try:
                self.quartz.CGEventTapEnable(tap, True)
            except Exception as exc:
                reenable_result = f"error:{type(exc).__name__}"
                self.logger.debug("could not re-enable the event tap", exc_info=True)
            else:
                enabled_after = self._tap_enabled(tap)
                if enabled_after is True:
                    reenable_result = "enabled"
                elif enabled_after is False:
                    reenable_result = "still_disabled"
                else:
                    reenable_result = "requested"
        self.logger.info(
            "tap watchdog evidence: latest_hid=%.3f last_tap=%.3f gap=%.3fs unseen_for=%.3fs "
            "event_type=%s last_tap_event=%s tap_disabled=%s tap_enabled_before=%s reenable=%s",
            latest_hid_event,
            last_tap,
            gap,
            unseen_for,
            event_type,
            last_tap_event,
            disabled_reason,
            "unknown" if tap_enabled_before is None else str(tap_enabled_before).lower(),
            reenable_result,
        )
        if reenable_result == "still_disabled":
            self.check_capture()

    def _process_outbound(self, message):
        """Handle one dequeued item: input the tap captured, which the owner routes (to the machine
        it is on, held for a hand-over, or dropped when it has already come home)."""
        if message.get("_retained"):
            message = dict(message)
            message.pop("_retained")
            self._step(lambda owner: owner.input(message, retained=True))
            return
        kind = message.get("type")
        if kind == "_toggle_input_language":  # fn_language.TOGGLE
            target = message.get("target")
            if not target or target != self._fn_sync_target():
                return

            def admit(operation):
                with self._owner_lock:
                    return bool(target == self._fn_sync_target() and operation())

            current = keyboard_sync.normalise_language(
                keyboard_layout.current_language(),
                allowed=self._keyboard_sync.languages,
            )
            changed = self._keyboard_sync.toggle_language(
                select=lambda language: keyboard_layout.select_language(language, admit=admit),
            )
            if target != self._fn_sync_target():
                return
            if changed:
                self._step(lambda owner: owner.input(changed) if target == self._fn_sync_target() else [])
                self.logger.info("Fn selected input language %s", changed["data"]["language"])
            else:
                language = "EN" if current == "ru" else "RU" if current == "en" else "RU/EN"
                self._alert(
                    "Beamer",
                    tr(
                        "Could not select the {language} keyboard layout. Enable it in your operating system or select it manually."
                    ).format(language=language),
                )
            return
        runtime = self._headless_runtime
        if runtime is not None and runtime.local_input_suppressed:
            runtime.input(message)
            return
        if kind in (protocol.MSG_KEYUP, protocol.MSG_MOUSEUP):
            # Whether or not the input is away: the release of a key pressed there that arrives
            # after it came home is what lets the owner stop swallowing it.
            self._step(lambda owner: owner.input(message))
            return
        if not self.redirecting:
            return
        def route(owner):
            if owner.away:
                return owner.input(message)
            self._repair_redirecting_disagreement()
            return []

        self._step(route)

    def _repair_redirecting_disagreement(self):
        """The tap is about to swallow input as redirected while the owner says it is home. Starts
        one repair and nothing else: the tap thread never logs, formats a stack or takes the owner's
        or the effects lock, since anything that stalls it holds the user's keyboard."""
        with self._repair_lock:
            if self._repair_running:
                # Asked again while one runs: it looks once more before it ends.
                self._repair_again = True
                return
            self._repair_running = True
            self._repair_again = False
        try:
            threading.Thread(target=self._repair, name="Beamer-repair", daemon=True).start()
        except BaseException:
            with self._repair_lock:
                self._repair_running = False

    def _repair(self):
        """Puts redirecting right if the two views still disagree once every move in flight has
        been applied: checked under the owner's and the effects lock, so the gap of an ordinary
        return, or a take that landed since, is left alone. The first disagreement of an episode is
        logged with every thread's stack, so the next one names its cause."""
        while True:
            self._repair_once()
            with self._repair_lock:
                if not self._repair_again:
                    self._repair_running = False
                    return
                self._repair_again = False

    def _repair_once(self):
        try:
            # Both held through the check, as _step holds them between deciding a move and
            # applying it, so a return in flight is never read as a disagreement.
            with self._owner_lock, self._effects_lock:
                diverged = self.redirecting and not self.owner.away
                if diverged:
                    self._local_cleanup()
            with self._repair_lock:
                log = diverged and not self._repair_disagreement_seen
                if diverged:
                    self._repair_disagreement_seen = True
            if log:
                frames = sys._current_frames()
                stacks = ["Thread %s:\n%s" % (thread.name, "".join(traceback.format_stack(frames[thread.ident])))
                          for thread in threading.enumerate() if thread.ident in frames]
                self.logger.error("redirecting while the owner says input is home; input forced local\n%s",
                                  "\n".join(stacks))
        except Exception:
            self.logger.exception("putting redirecting right failed")

    def _force_local(self, reason):
        self.cancel_beam_capture("permission_loss")
        self._headless_emergency("permission_loss")
        self._return_local()
        self.logger.error("%s; input forced local", reason)

    def _connection_failed(self, reason):
        self.cancel_beam_capture("disconnect")
        was_redirecting = self.redirecting
        link = self._peers_up.get(self.owner.on) or self._primary_link
        self._return_local()
        self.connection_status = reason
        if link is not None:
            link.drop(reason)
        self.logger.error("%s; connection dropped and input forced local", reason)
        if was_redirecting:
            self._alert("Beamer", tr("Input returned to this Mac"))

    def _drain_outbound(self):
        while True:
            try:
                self.outbound.get_nowait()
            except queue.Empty:
                return
            else:
                self.outbound.task_done()
