"""Hyprland receiver using compositor-advertised virtual input protocols.

Pairing and Beamer's receive-input policy remain the authority. Unlike the
RemoteDesktop portal, these protocols have no separate system permission dialog.
No uinput device, privileged helper, shell command or compositor configuration
change is needed. Hyprland's portal has no Clipboard interface, so each session
starts clipboard_portal's Wayland fallback and stops it when the session ends.
"""

import logging
import queue
import threading
import time

import desktop_portal
from core import keytable
from core.i18n import tr
from inject_portal import WaylandLayout, _notify_clipboard_state, _notify_clipboard_stop, wayland_steps
from inject_x11 import KeyState, plan_key
from wayland_virtual import Connection

LOGGER = logging.getLogger(__name__)
on_problem = None
on_permission = None
MAX_PENDING = 512
# How long a failed session-keyboard reopen waits before the input loop tries again.
CARRIER_RETRY_SECONDS = 5

KEYMAP = '''xkb_keymap {
 xkb_keycodes { include "evdev+aliases(qwerty)" };
 xkb_types { include "complete" };
 xkb_compatibility { include "complete" };
 xkb_symbols { include "pc+us+inet(evdev)" };
};'''

MODIFIERS = frozenset((42, 54, 29, 97, 56, 100, 125, 126))
BUTTONS = {'left': 0x110, 'right': 0x111, 'middle': 0x112, 'back': 0x113, 'forward': 0x114}
NAME_TO_CODE = {name: code for code, name in keytable.EVDEV_NAMES.items()}
NAME_TO_CODE.update({'escape': 1, 'return': 28, 'spotlight': 125, 'search': 125})
US_TO_CODE = {value: code for code, value in keytable.EVDEV_US.items()}


def _keymap(text):
    from xkb_x11 import Keymap
    return Keymap.from_text(text)


def character_keymap(character):
    point = ord(character)
    if point < 32 or 0xd800 <= point <= 0xdfff or point > 0x10ffff:
        raise ValueError('Invalid virtual keyboard character')
    return '''xkb_keymap {
 xkb_keycodes { minimum = 8; maximum = 9; <BEAM> = 9; };
 xkb_types { type "ONE_LEVEL" { modifiers = None; map[None] = Level1; }; };
 xkb_compatibility {};
 xkb_symbols { key <BEAM> { type="ONE_LEVEL", [ U%04X ] }; };
};''' % point


class Remote:
    def __init__(self, connect=Connection, keymap=_keymap, carrier=Connection):
        self._connect, self._keymap, self._carry = connect, keymap, carrier
        self._carrier = None
        self._carrier_retry_at = 0.
        self._commands = queue.Queue(MAX_PENDING)
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False
        self._failed = False
        self._generation = 0
        self.ready = threading.Event()
        self._mover = lambda x, y: self.submit(lambda session: session.place(x, y))
        self.native = self.layout = self.keyboard = None
        self.pressed, self.buttons = set(), set()
        self.characters = {}
        self.chord_characters = {}
        self.state = KeyState()
        self.locks = 0
        self._release_keys, self._release_characters, self._release_buttons = set(), set(), set()

    def start(self):
        with self._lock:
            if self._closed or self._failed or (self._thread and self._thread.is_alive()):
                return
            self._thread = threading.Thread(target=self._run, name='Beamer-Hyprland-input', daemon=True)
            self._thread.start()

    def submit(self, fn):
        with self._lock:
            if self._closed or self._failed:
                return
            try:
                self._commands.put_nowait((self._generation, fn))
            except queue.Full:
                # Dropping an up-event can leave input held. End this generation instead.
                self._generation += 1
                self._clear_queue()
                self._commands.put_nowait((self._generation, lambda session: session.release()))
        self.start()

    def _clear_queue(self):
        while True:
            try:
                self._commands.get_nowait()
            except queue.Empty:
                return

    def release_all(self):
        with self._lock:
            self._generation += 1
            self._clear_queue()
            if not self._closed and not self._failed:
                self._commands.put_nowait((self._generation, lambda session: session.release()))

    def request_again(self):
        with self._lock:
            if self._closed or (self._thread and self._thread.is_alive()):
                return
            self._failed = False
        self.start()

    def stop(self):
        with self._lock:
            self._closed = True
            self._generation += 1
            self._clear_queue()
            self._commands.put_nowait((self._generation, None))
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(3)
        if not (self._thread and self._thread.is_alive()):
            self._drop_carrier()

    def _input_ready(self):
        return self.ready.is_set()

    def _hold_carrier(self):
        """Keeps one silent Beamer keyboard bound on a connection of its own for the session.

        Hyprland sends a key only to keyboards a client has already bound, and a client releases
        its keyboard once the seat has none. Every device of a connection goes when that connection
        ends, so a protocol error or a reconnect would empty a seat Beamer alone populates, and the
        first key after it would be lost. This keyboard never sends anything.
        It cannot help the first connection of a session onto an already empty seat."""
        if self._carry is None:
            return
        if self._carrier is not None:
            try:
                self._carrier.drain()
                return
            except Exception:
                LOGGER.info('Beamer\'s Hyprland seat keyboard connection ended; opening another')
                self._drop_carrier()
        self._carrier_retry_at = time.monotonic() + CARRIER_RETRY_SECONDS
        try:
            carrier = self._carry()
        except Exception as exc:
            LOGGER.warning('Beamer cannot hold a Hyprland seat keyboard: %s', exc)
            return
        try:
            carrier.keyboard(KEYMAP)
            carrier.roundtrip()
        except Exception as exc:
            carrier.close()
            LOGGER.warning('Beamer cannot hold a Hyprland seat keyboard: %s', exc)
            return
        self._carrier = carrier

    def _drop_carrier(self):
        carrier, self._carrier = self._carrier, None
        if carrier is not None:
            carrier.close()

    def _run(self):
        try:
            self._hold_carrier()
            self.native = self._connect()
            self.layout = WaylandLayout(self._keymap(KEYMAP))
            self.keyboard = self.native.keyboard(KEYMAP)
            self._recover_releases()
            # Hyprland's portal has no Clipboard interface, and this backend opens no RemoteDesktop
            # session to report that. Report it here, on this worker thread as inject_portal does,
            # so clipboard_portal starts its Wayland fallback without holding up the caller.
            _notify_clipboard_state(False)
            self.ready.set()
            desktop_portal.set_mover(self._mover)
            self._permission('ready')
            while True:
                self.native.drain()
                if self._carrier is not None:
                    try:
                        self._carrier.drain()
                    except Exception:
                        self._hold_carrier()
                elif self._carry is not None and time.monotonic() >= self._carrier_retry_at:
                    self._hold_carrier()
                try:
                    generation, fn = self._commands.get(timeout=.1)
                except queue.Empty:
                    if self._closed:
                        break
                    continue
                if fn is None or self._closed:
                    break
                if generation == self._generation:
                    fn(self)
        except Exception as exc:
            with self._lock:
                self._failed = True
                self._generation += 1
                self._clear_queue()
            sentence = tr('Beamer cannot receive Hyprland input: {error}').format(error=exc)
            LOGGER.warning('%s', sentence)
            if on_problem:
                on_problem(sentence)
            self._permission('unavailable', sentence, True)
        finally:
            self.ready.clear()
            _notify_clipboard_stop()
            desktop_portal.clear_mover(self._mover)
            try:
                self.release()
            except Exception:
                LOGGER.exception('Could not release Hyprland input before disconnect')
            finally:
                if self.layout is not None:
                    close = getattr(self.layout.keymap, 'close', None)
                    if close:
                        close()
                if self.native is not None:
                    self.native.close()
                self.native = self.layout = self.keyboard = None
                if self._closed:
                    self._drop_carrier()

    @staticmethod
    def _permission(status, detail='', retryable=False):
        if on_permission:
            try:
                on_permission(status, detail, retryable)
            except Exception:
                LOGGER.exception('Could not report Hyprland input state')

    def _modifiers(self):
        mask = 0
        for code in self.pressed:
            if code in MODIFIERS:
                mask |= self.layout.keymap.modifier_mask(code + 8)
        self.native.modifiers(self.keyboard, mask, self.locks)

    def _recover_releases(self):
        # Hyprland can retain seat-wide presses after a virtual device disconnects.
        for code in sorted(self._release_keys):
            self.native.key(self.keyboard, code, False)
        for character in sorted(self._release_characters):
            keyboard = self.native.keyboard(character_keymap(character))
            self.native.key(keyboard, 1, False)
            self.native.destroy_keyboard(keyboard)
        for code in sorted(self._release_buttons):
            self.native.button(code, False)
        if self._release_keys or self._release_characters or self._release_buttons:
            self._modifiers()
        self.native.roundtrip()
        self._release_keys.clear()
        self._release_characters.clear()
        self._release_buttons.clear()

    def _keys(self, steps):
        for code, down in steps:
            if not down and code not in self.pressed:
                continue
            if down:
                self.pressed.add(code)
            self.native.key(self.keyboard, code, down)
            if not down:
                self.native.roundtrip()
                self.pressed.discard(code)
                if code == 58:
                    self.locks ^= 2
                elif code == 69:
                    self.locks ^= 16
            self._modifiers()

    def key(self, name, down, us=None, cased=False):
        if len(name) == 1:
            if not down and name in self.chord_characters:
                self._keys([(self.chord_characters.pop(name), False)])
                return
            if not down and name in self.characters:
                keyboard = self.characters[name]
                self.native.key(keyboard, 1, False)
                self.native.roundtrip()
                self.characters.pop(name)
                self.native.destroy_keyboard(keyboard)
                self._modifiers()
                return
            chord = any(code in self.pressed for code in (29, 97, 56, 100, 125, 126))
            if chord and us in US_TO_CODE:
                if down:
                    self.chord_characters[name] = US_TO_CODE[us]
                self._keys([(US_TO_CODE[us], down)])
                return
            if self.layout.find(name, 0, self.locks) is None:
                if down and name not in self.characters:
                    if len(self.characters) >= 32:
                        raise RuntimeError('Too many held Unicode keys')
                    keyboard = self.native.keyboard(character_keymap(name))
                    self.characters[name] = keyboard
                    self.native.modifiers(keyboard, 0, 0)
                    self.native.key(keyboard, 1, True)
                return
        self._keys(wayland_steps(plan_key(name, down, us, self.state, self.layout, 0, self.locks, cased=cased)))

    def text(self, text):
        generation = self._generation
        held = sorted(self.pressed)
        state = self.state
        characters, chords = self.characters, self.chord_characters
        locks = self.locks
        self._keys([(code, False) for code in held])
        for keyboard in characters.values():
            self.native.key(keyboard, 1, False)
        if characters:
            self.native.roundtrip()
        self.characters, self.chord_characters = {}, {}
        self.locks = locks
        self._modifiers()
        self.state = KeyState()
        try:
            for character in text:
                if self._closed or generation != self._generation:
                    break
                name = {'\n': 'enter', '\t': 'tab'}.get(character, character)
                self.key(name, True)
                self.key(name, False)
        finally:
            self._release_keyboard()
            self.locks = locks
            if not self._closed and generation == self._generation:
                self.state = state
                self.characters, self.chord_characters = characters, chords
                self._keys([(code, True) for code in held])
                for keyboard in characters.values():
                    self.native.key(keyboard, 1, True)
                self._modifiers()
            else:
                for keyboard in characters.values():
                    self.native.destroy_keyboard(keyboard)

    def place(self, x, y):
        displays = desktop_portal.monitors()
        left, top = min(r.x for r in displays), min(r.y for r in displays)
        right = max(r.x + r.width for r in displays)
        bottom = max(r.y + r.height for r in displays)
        self.native.absolute(x, y, (left, top, right - left, bottom - top))
        desktop_portal.note_position(x, y)

    def move(self, dx, dy):
        x, y = desktop_portal.cursor_position()
        self.native.motion(dx, dy)
        desktop_portal.note_position(x + dx, y + dy)

    def button(self, name, down):
        code = BUTTONS.get(name)
        if code is None or (not down and code not in self.buttons):
            return
        if down:
            self.buttons.add(code)
        self.native.button(code, down)
        if not down:
            self.native.roundtrip()
            self.buttons.discard(code)

    def _release_keyboard(self):
        held, characters = set(self.pressed), set(self.characters)
        try:
            if self.native is not None:
                if self.keyboard is not None:
                    self._keys([(code, False) for code in sorted(self.pressed)])
                for keyboard in self.characters.values():
                    self.native.key(keyboard, 1, False)
                    self.native.destroy_keyboard(keyboard)
                if held or characters:
                    self.native.roundtrip()
        except Exception:
            self._release_keys.update(held)
            self._release_characters.update(characters)
            raise
        finally:
            self.pressed.clear()
            self.characters.clear()
            self.chord_characters.clear()
            self.state = KeyState()

    def release(self):
        try:
            self._release_keyboard()
        finally:
            try:
                if self.native is not None:
                    for code in sorted(self.buttons):
                        self.native.button(code, False)
                    if self.buttons:
                        self.native.roundtrip()
            except Exception:
                self._release_buttons.update(self.buttons)
                raise
            finally:
                self.buttons.clear()


_remote = None
_remote_lock = threading.Lock()


def remote():
    global _remote
    with _remote_lock:
        if _remote is None:
            _remote = Remote()
        return _remote


def start(): remote().start()
def can_receive_input():
    session = _remote
    return session is not None and session.ready.is_set()


def request_again(): remote().request_again()
def stop():
    if _remote is not None:
        _remote.stop()
    _notify_clipboard_stop()


def inject_key(name, down, us=None): remote().submit(lambda session: session.key(name, down, us))


def inject_cased_key(name, down, us=None):
    """A key from a peer with the `caps_case` capability (WIRE.md section 2): each letter is typed in
    the case it arrived in, whatever this session's Caps Lock (inject_x11.plan_key with `cased`)."""
    remote().submit(lambda session: session.key(name, down, us, cased=True))

def inject_text(text): remote().submit(lambda session: session.text(text))
def inject_mouse_move(dx, dy): remote().submit(lambda session: session.move(dx, dy))
def move_to(x, y): remote().submit(lambda session: session.place(x, y))
def inject_mouse_button(button, down): remote().submit(lambda session: session.button(button, down))
def inject_scroll(dy, dx=0., mode='line'):
    remote().submit(lambda session: session.native.scroll(dy, dx, mode, 0, 0))


def inject_scroll_phased(dy, dx, phase, momentum):
    remote().submit(lambda session: session.native.scroll(dy, dx, 'pixel', phase, momentum))


def push(x, y, moves, wanted):
    def apply(session):
        if wanted():
            session.place(x, y)
            for dx, dy in moves:
                if session._closed or not wanted():
                    break
                session.move(dx, dy)
    remote().submit(apply)


def inject_gesture(name, swipe=None):
    LOGGER.debug('Hyprland virtual input has no gesture injection: %s', name)


def release_all():
    if _remote is not None:
        _remote.release_all()
