"""Wayland injection and its clipboard on fakes: key steps for a desktop that repeats keys itself
and whose keymap cannot change, the wheel in libei's units, and the RemoteDesktop session against
a scripted portal and libei: the remembered permission, the devices, the pointer kept on the
displays, keys and buttons let go, a refusal said in the app's words, and the clipboard both ways."""

import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import clipboard_portal
import desktop_portal
import inject_portal
import portal
from core.return_edge import Rect
from core.tests import waiting
from inject_x11 import MAP, NO_REPEAT, PRESS, RELEASE, REPEAT
from portal_fakes import FakeBus, FakeDevice, FakeEi, vardict, wait_for

SESSION = "/org/freedesktop/portal/desktop/session/1_42/beamer2"


class FakeKeymap:
    """A US keymap's letters and digits, as xkb_x11.Keymap answers: keycodes are evdev + 8, the
    Shift bit is 1 and Caps Lock 2."""

    KEYS = {38: ("a", "A"), 10: ("1", "!"), 39: ("s", "S")}
    min_keycode, max_keycode = 8, 255

    def keysym(self, keycode, mods, group):
        pair = self.KEYS.get(keycode)
        if pair is None:
            return 0
        upper = bool(mods & 1) != bool(mods & 2 and pair[0].isalpha())  # Caps Lock turns letters only
        return ord(pair[1] if upper else pair[0])

    def text(self, keysym):
        return chr(keysym) if keysym else None

    def empty(self, keycode):
        return keycode not in self.KEYS

    def core_mods(self, mask):
        return mask


class StepsTest(unittest.TestCase):
    def test_caps_capitals_keep_wayland_chord_keycodes(self):
        for locks in (0, 2):
            for modifier in ("ctrl", "alt", "cmd"):
                with self.subTest(locks=locks, modifier=modifier):
                    state = inject_portal.KeyState()
                    state.mods_down.add(modifier)
                    layout = inject_portal.WaylandLayout(FakeKeymap())
                    down = inject_portal.plan_key("A", True, None, state, layout, 0, locks)
                    state.mods_down.clear()
                    up = inject_portal.plan_key("A", False, None, state, layout, 0, locks)
                    self.assertEqual(inject_portal.wayland_steps(down), [(30, True)])
                    self.assertEqual(inject_portal.wayland_steps(up), [(30, False)])

    def test_input_method_names_press_and_release_evdev_122_and_123(self):
        for name, code in (("hangul", 122), ("hanja", 123)):
            with self.subTest(name=name):
                state = inject_portal.KeyState()
                layout = inject_portal.WaylandLayout(FakeKeymap())
                down = inject_portal.plan_key(name, True, None, state, layout, 0, 0)
                up = inject_portal.plan_key(name, False, None, state, layout, 0, 0)
                self.assertEqual(inject_portal.wayland_steps(down), [(code, True)])
                self.assertEqual(inject_portal.wayland_steps(up), [(code, False)])

    def test_a_key_with_shift_worked_around_it_is_let_go_at_once_and_repeat_and_map_mean_nothing(self):
        steps = [(NO_REPEAT, 38), (PRESS, 50), (PRESS, 38), (RELEASE, 50), (REPEAT, 38), (MAP, 200, 0x41, False)]
        self.assertEqual(inject_portal.wayland_steps(steps), [(42, True), (30, True), (30, False), (42, False)])

    def test_the_wheel_in_120ths_with_the_fraction_carried_and_pixels_as_they_are(self):
        carry = [0.0, 0.0]
        self.assertEqual(inject_portal.scroll_steps(1, 0, "line", carry), ("discrete", 0, -120))
        self.assertEqual(inject_portal.scroll_steps(0.004, 0, "line", carry), ("discrete", 0, 0))
        self.assertEqual(inject_portal.scroll_steps(0.005, 1, "line", carry), ("discrete", -120, -1))
        self.assertEqual(inject_portal.scroll_steps(-3.5, -2, "pixel", carry), ("pixels", 2.0, 3.5))

    def test_a_layout_with_no_key_for_a_character_has_no_spare_to_map(self):
        layout = inject_portal.WaylandLayout(FakeKeymap())
        self.assertEqual(layout.spare(), [])
        state = inject_portal.KeyState()
        self.assertEqual(inject_portal.plan_key("é", True, None, state, layout, 0, 0), [])


class RussianKeymap(FakeKeymap):
    """FakeKeymap with ф/Ф on the A key: no key types a Latin "a"."""

    KEYS = {38: ("\u0444", "\u0424"), 10: ("1", "!")}


def wayland_typed(presses, keymap, locks):
    """What the desktop types for (evdev code, down) presses with the locks as they are."""
    shift, out = False, []
    for code, down in presses:
        if code == 42:
            shift = down
        elif down:
            out.append(keymap.text(keymap.keysym(code + 8, locks | (1 if shift else 0), 0)))
    return "".join(out)


class CasedKeyTest(unittest.TestCase):
    """GitHub #64 on a Wayland receiver: from a `caps_case` peer each letter comes out in the case
    it arrived in, whatever the desktop's Caps Lock, and Caps Lock (evdev 58) is never pressed."""

    def plan(self, name, locks, keymap=None, us="a", state=None):
        layout = inject_portal.WaylandLayout(keymap or FakeKeymap())
        return inject_portal.wayland_steps(inject_portal.plan_key(
            name, True, us, state or inject_portal.KeyState(), layout, 0, locks, cased=True))

    def test_letters_keep_the_senders_case_with_the_desktops_lock_on_or_off(self):
        for keymap in (FakeKeymap(), RussianKeymap()):
            for locks in (0, 2):
                for letter in ("a", "A"):
                    with self.subTest(keymap=type(keymap).__name__, locks=locks, letter=letter):
                        presses = self.plan(letter, locks, keymap)
                        want = letter if type(keymap) is FakeKeymap else (
                            "\u0444" if letter.islower() else "\u0424")
                        self.assertEqual(wayland_typed(presses, keymap, locks), want)
                        self.assertNotIn(58, [code for code, _down in presses])

    def test_explicit_shift_and_the_key_let_go_at_once(self):
        self.assertEqual(self.plan("a", 2), [(42, True), (30, True), (30, False), (42, False)])
        self.assertEqual(self.plan("A", 2), [(30, True)])
        self.assertEqual(self.plan("a", 2, RussianKeymap()), [(42, True), (30, True), (30, False), (42, False)])
        # The legacy path keeps the desktop's own lock on the key at the letter's place.
        legacy = inject_portal.wayland_steps(inject_portal.plan_key(
            "a", True, "a", inject_portal.KeyState(), inject_portal.WaylandLayout(RussianKeymap()), 0, 2))
        self.assertEqual(wayland_typed(legacy, RussianKeymap(), 2), "\u0424")

    def test_the_receiver_takes_the_cased_path_for_a_caps_case_pair_only(self):
        from unittest import mock
        from core import protocol, receiver
        both = frozenset({protocol.CAPS_CASE_CAPABILITY})
        link = mock.Mock(caps=both, own_caps=both)
        self.assertEqual(receiver._key_injector(link, inject_portal), inject_portal.inject_cased_key)
        link.own_caps = frozenset()
        self.assertEqual(receiver._key_injector(link, inject_portal), inject_portal.inject_key)


class ReplacementKeymap:
    min_keycode, max_keycode = 8, 60

    def __init__(self, layout):
        self.codes = {29: "y", 52: "z"} if layout == "us" else {29: "z", 52: "y"}

    def keysym(self, code, mods, group):
        value = self.codes.get(code)
        return ord(value.upper() if mods & 1 else value) if value else 0

    def text(self, symbol):
        return chr(symbol) if symbol else None

    def core_mods(self, mask):
        return mask


class KeyboardReplacementTest(unittest.TestCase):
    def remote(self):
        remote = inject_portal.Remote.__new__(inject_portal.Remote)
        remote._reset()
        remote._keymap = ReplacementKeymap
        remote.ei = FakeEi()
        return remote

    def add(self, remote, name, layout):
        device = FakeDevice(name, {inject_portal.CAP_KEYBOARD}, keymap=layout)
        remote._ei_event(("device_added", device))
        remote._ei_event(("device_resumed", device))
        return device

    def type_y(self, remote):
        for down in (True, False):
            steps = inject_portal.plan_key("y", down, "y", remote.state, remote.layout,
                                           remote.group, remote.locks)
            remote.keys(inject_portal.wayland_steps(steps))

    def test_every_keymap_opened_is_closed_when_replaced_or_the_session_ends(self):
        opened, closed = [], []

        class CountedKeymap(ReplacementKeymap):
            def __init__(self, layout):
                super().__init__(layout)
                opened.append(self)

            def close(self):
                closed.append(self)

        remote = self.remote()
        remote._keymap = CountedKeymap
        for number in range(50):
            device = self.add(remote, str(number), "us")
            self.assertEqual(len(opened) - len(closed), 1)
            remote._ei_event(("device_paused", device))
            remote._ei_event(("device_removed", device))
            self.assertEqual(len(opened) - len(closed), 0)
        self.add(remote, "last", "us")
        remote._reset()
        self.assertEqual(len(opened), 51)
        self.assertEqual(closed, opened)

    def test_replaced_keyboard_uses_its_new_keymap(self):
        remote = self.remote()
        previous = self.add(remote, "old", "us")
        self.type_y(remote)
        remote.ei.sent.clear()
        remote._ei_event(("device_paused", previous))
        remote._ei_event(("device_removed", previous))
        replacement = self.add(remote, "new", "de")
        remote._ei_event(("modifiers", replacement, 0, 0, 0, 0))
        self.type_y(remote)
        self.assertEqual(remote.ei.sends("key"), [
            ("key", "new", 44, True), ("key", "new", 44, False),
        ])


class MemoryTokens:
    def __init__(self, token=""):
        self.token = token

    def read(self):
        return self.token

    def write(self, token):
        self.token = token


@unittest.skipIf(sys.platform == "win32", "the Wayland back ends select on pipes, which Windows cannot; they run only on Linux")
class RemoteTest(unittest.TestCase):
    def setUp(self):
        desktop_portal._position = None
        desktop_portal._zones = []
        desktop_portal._regions = []
        desktop_portal._captured = False
        desktop_portal._mover = None
        self.problems = []
        inject_portal.on_problem = self.problems.append
        self.bus = FakeBus(versions={inject_portal.INTERFACE: 2, inject_portal.CLIPBOARD: 1})
        self.bus.answers["CreateSession"] = (0, {"session_handle": SESSION})
        self.bus.answers["Start"] = (0, {"devices": 3, "clipboard_enabled": True, "restore_token": "new"})
        self.bus.returns["ConnectToEIS"] = (99,)
        self.ei = FakeEi()
        self.tokens = MemoryTokens("old")
        self.remote = inject_portal.Remote(connect=lambda: self.bus, ei=lambda fd: self.ei, tokens=self.tokens,
                                           keymap=lambda text: FakeKeymap())
        inject_portal._remote = self.remote
        clipboard_portal.forget_sync()

    def tearDown(self):
        self.remote.stop()
        inject_portal._remote = None
        inject_portal.on_problem = None

    def up(self):
        self.remote.start()
        wait_for(self.remote.ready.is_set, what="the session")
        self.absolute = FakeDevice("absolute", {2, 16, 32}, regions=[(0, 0, 1920, 1080, 1.0)])
        self.pointer = FakeDevice("pointer", {1, 16, 32})
        self.keyboard = FakeDevice("keyboard", {4}, keymap="xkb_keymap {}")
        devices = (self.absolute, self.pointer, self.keyboard)
        self.ei.feed(("seat", 7), *[("device_added", d) for d in devices], *[("device_resumed", d) for d in devices])
        wait_for(lambda: len(self.ei.sends("start")) == 3, what="the devices to emulate")
        wait_for(lambda: self.remote.layout is not None, what="the layout")

    def test_the_session_asks_with_the_kept_permission_and_keeps_the_new_one(self):
        self.up()
        names = [method for _interface, method, _body in self.bus.calls if method not in ("Get",)]
        self.assertEqual(names[:5], ["CreateSession", "SelectDevices", "RequestClipboard", "Start", "ConnectToEIS"])
        options = self.bus.made("SelectDevices")[0][1]
        self.assertEqual((options["restore_token"], options["persist_mode"], options["types"]), (("s", "old"), ("u", 2), ("u", 3)))
        self.assertEqual(self.tokens.token, "new")
        self.assertEqual(desktop_portal.monitors()[0].width, 1920)

    def test_second_session_uses_updated_restore_token(self):
        self.up()
        self.assertEqual(self.tokens.token, "new")
        self.remote.stop()
        bus2 = FakeBus(versions={inject_portal.INTERFACE: 2, inject_portal.CLIPBOARD: 1})
        bus2.answers["CreateSession"] = (0, {"session_handle": SESSION})
        bus2.answers["Start"] = (0, {"devices": 3, "clipboard_enabled": True, "restore_token": "token_run_2"})
        bus2.returns["ConnectToEIS"] = (99,)
        remote2 = inject_portal.Remote(connect=lambda: bus2, ei=lambda fd: self.ei, tokens=self.tokens,
                                       keymap=lambda text: FakeKeymap())
        try:
            remote2.start()
            wait_for(remote2.ready.is_set, what="second session")
            select_calls = bus2.made("SelectDevices")
            self.assertEqual(len(select_calls), 1)
            options2 = select_calls[0][1]
            self.assertEqual((options2["restore_token"], options2["persist_mode"]), (("s", "new"), ("u", 2)))
            self.assertEqual(self.tokens.token, "token_run_2")
        finally:
            remote2.stop()

    def test_clipboard_version_zero_still_requests_clipboard_before_start(self):
        self.bus.versions[inject_portal.CLIPBOARD] = 0
        self.up()
        self.assertEqual(len(self.bus.made("RequestClipboard")), 1)

    def test_remote_desktop_version_zero_attempts_the_required_calls_without_v2_options(self):
        self.bus.versions[inject_portal.INTERFACE] = 0
        self.up()
        options = self.bus.made("SelectDevices")[0][1]
        self.assertNotIn("persist_mode", options)
        self.assertEqual(len(self.bus.made("ConnectToEIS")), 1)

    def test_the_pointer_lands_moves_and_stays_on_the_displays(self):
        self.up()
        desktop_portal.set_cursor_position(100, 100)
        inject_portal.inject_mouse_move(10, -5)
        inject_portal.inject_mouse_move(5000, 0)
        wait_for(lambda: len(self.ei.sends("absolute")) == 3, what="three moves")
        self.remote.ask(lambda _: True)
        self.assertEqual([item[2:] for item in self.ei.sends("absolute")], [(100.0, 100.0), (110.0, 95.0), (1919.0, 95.0)])
        self.assertEqual(desktop_portal.cursor_position(), (1919, 95))

    def test_a_push_places_then_moves_relatively_on_the_session_thread(self):
        # KWin 6.7.5 gives absolute motion a zero delta (pointer_input.cpp processMotionAbsolute)
        # and its barrier spy fires only on a non-zero one, so an absolute push never captures.
        self.up()
        inject_portal.push(200, 300, [(10, 0), (0, -5)], lambda: True)
        wait_for(lambda: len(self.ei.sends("motion")) == 2, what="the shortcut push")
        self.assertEqual([item[1:] for item in self.ei.sends("absolute")], [("absolute", 200.0, 300.0)])
        self.assertEqual([item[1:] for item in self.ei.sends("motion")],
                         [("pointer", 10, 0), ("pointer", 0, -5)])
        self.assertEqual(desktop_portal.cursor_position(), (210, 295))

    def test_a_queued_push_is_dropped_when_its_capture_deadline_passes(self):
        checked = threading.Event()

        def wanted():
            checked.set()
            return False

        desktop_portal.set_cursor_position(100, 100)
        inject_portal.push(200, 300, [(10, 0), (0, -5)], wanted)
        self.up()
        wait_for(checked.is_set, what="the queued push to be checked")
        self.assertEqual(self.ei.sends("absolute"), [])

    def test_leftward_arrival_at_the_right_edge_continues_inward(self):
        from core.return_edge import Rect, arrival_position

        self.up()
        point = arrival_position([Rect(0, 0, 1920, 1080)], "right", 0.3)
        desktop_portal.set_cursor_position(*point)
        inject_portal.inject_mouse_move(-40, 0)
        wait_for(lambda: len(self.ei.sends("absolute")) == 2, what="arrival and inward move")
        self.remote.ask(lambda _: True)
        self.assertEqual([item[2:] for item in self.ei.sends("absolute")],
                         [(1919.0, 324.0), (1879.0, 324.0)])
        self.assertEqual(desktop_portal.cursor_position(), (1879, 324))

    def test_a_nominated_display_landing_is_translated_to_libei_region_coordinates(self):
        self.up()
        desktop_portal._screens = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1280, 720)]
        desktop_portal.set_zones([Rect(0, 0, 1920, 1080), Rect(1920, 0, 1280, 720)])
        desktop_portal.set_regions([Rect(0, 0, 960, 540), Rect(960, 0, 2560, 1440)])
        self.addCleanup(desktop_portal.set_zones, [])
        self.addCleanup(desktop_portal.set_regions, [])
        self.addCleanup(setattr, desktop_portal, "_screens", [])

        self.remote.place(2560, 360)

        self.assertEqual(self.ei.sends("absolute")[-1][2:], (2241.0, 721.0))

    def test_ambiguous_display_mapping_does_not_send_an_absolute_pointer_move(self):
        self.up()
        desktop_portal._screens = [Rect(x, 0, 1920, 1080) for x in (0, 1920, 3840, 5760)]
        desktop_portal.set_zones([Rect(0, 0, 3840, 2160), Rect(3840, 0, 960, 540),
                                  Rect(4800, 0, 960, 540), Rect(5760, 0, 960, 540)])
        self.addCleanup(desktop_portal.set_zones, [])
        self.addCleanup(setattr, desktop_portal, "_screens", [])
        desktop_portal.note_position(400, 300)
        before = len(self.ei.sends("absolute"))

        self.remote.place(100, 100)
        desktop_portal.set_cursor_position(150, 200)
        self.remote.ask(lambda _: True)

        self.assertEqual(len(self.ei.sends("absolute")), before)
        self.assertEqual(desktop_portal.position(), (400, 300))

    def test_place_keeps_cached_position_when_device_is_missing_or_ei_raises(self):
        self.up()
        desktop_portal.note_position(400, 300)
        before = len(self.ei.sends("absolute"))

        saved_devices = list(self.remote._devices)
        self.remote._devices = [self.pointer]
        try:
            self.remote.place(100, 100)
        finally:
            self.remote._devices = saved_devices
        self.assertEqual(len(self.ei.sends("absolute")), before)
        self.assertEqual(desktop_portal.position(), (400, 300))

        for method in ("absolute", "frame"):
            with self.subTest(failing=method):
                original = getattr(self.ei, method)
                def fail(*_args):
                    raise OSError(f"synthetic {method} failure")
                setattr(self.ei, method, fail)
                try:
                    with self.assertRaises(OSError):
                        self.remote.place(120, 220)
                finally:
                    setattr(self.ei, method, original)
                self.assertEqual(desktop_portal.position(), (400, 300))

    def test_nothing_is_moved_for_real_while_the_capture_holds_the_pointer(self):
        self.up()
        desktop_portal.set_captured(True)
        desktop_portal.set_cursor_position(300, 300)
        inject_portal.inject_mouse_button("left", True)
        wait_for(lambda: self.ei.sends("button"), what="the button")
        self.assertEqual(self.ei.sends("absolute"), [])
        self.assertEqual(desktop_portal.cursor_position(), (300, 300))

    def test_keys_play_by_evdev_code_with_shift_worked_around_and_all_are_let_go(self):
        self.up()
        inject_portal.inject_key("A", True)
        inject_portal.inject_key("A", False)
        inject_portal.inject_key("ctrl", True)
        inject_portal.inject_key("A", True)  # under a chord the peer's own Shift is never touched
        inject_portal.inject_mouse_button("left", True)
        inject_portal.release_all()
        wait_for(lambda: len(self.ei.sends("button")) == 2, what="the release")
        keys = [item[2:] for item in self.ei.sends("key")]
        self.assertEqual(keys, [(42, True), (30, True), (30, False), (42, False), (29, True), (30, True),
                                (29, False), (30, False)])
        self.assertEqual([item[2:] for item in self.ei.sends("button")], [(0x110, True), (0x110, False)])

    def freeze_clock(self):
        now = [1000.0]
        self.enterContext(mock.patch.object(inject_portal, "time", SimpleNamespace(monotonic=lambda: now[0])))
        return now

    def round_trip(self):
        self.assertTrue(self.remote.ask(lambda _: True, default=False, timeout=waiting.HANG_SECONDS))

    def answer_locks(self, press, release):
        now = self.freeze_clock()
        sent = self.ei.key
        read = self.ei.events
        replies = []

        def key(device, code, down):
            sent(device, code, down)
            if code == 58:
                replies.append(("modifiers", device) + (press if down else release))

        def events():
            if replies:
                now[0] += 0.03
                return [replies.pop(0)]
            return read()

        self.ei.key = key
        self.ei.events = events

    def test_a_letter_right_after_caps_lock_waits_for_the_desktop_to_say_it_is_on(self):
        # KWin 6.7.5: A typed as Shift+a under the new Caps Lock came out as a.
        self.up()
        self.answer_locks(press=(2, 0, 2, 0), release=(0, 0, 2, 0))
        for down in (True, False):
            inject_portal.inject_key("caps_lock", down)
        inject_portal.inject_key("A", True, "a")
        inject_portal.inject_key("A", False, "a")
        wait_for(lambda: len(self.ei.sends("key")) >= 4, what="the letter")
        self.assertEqual([item[2:] for item in self.ei.sends("key")], [(58, True), (58, False), (30, True), (30, False)])

    def test_the_desktops_word_on_the_press_is_not_taken_for_the_release(self):
        self.up()
        self.ei.feed(("modifiers", self.keyboard, 0, 0, 2, 0))
        wait_for(lambda: self.remote.locks == 2, what="Caps Lock on")
        self.answer_locks(press=(2, 0, 2, 0), release=(0, 0, 0, 0))
        for down in (True, False):
            inject_portal.inject_key("caps_lock", down)
        inject_portal.inject_key("a", True, "a")
        inject_portal.inject_key("a", False, "a")
        wait_for(lambda: len(self.ei.sends("key")) >= 4, what="the letter")
        self.assertEqual([item[2:] for item in self.ei.sends("key")], [(58, True), (58, False), (30, True), (30, False)])

    def test_a_desktop_that_never_says_still_gets_the_letter(self):
        now = self.freeze_clock()
        self.up()
        for down in (True, False):
            inject_portal.inject_key("caps_lock", down)
        inject_portal.inject_key("S", True, "s")
        wait_for(lambda: len(self.ei.sends("key")) == 2, what="the lock key")
        now[0] += inject_portal.LOCK_SECONDS - 0.01
        self.round_trip()
        self.round_trip()
        self.assertEqual(len(self.ei.sends("key")), 2, "the letter did not wait for the desktop")
        now[0] += 0.02
        wait_for(lambda: len(self.ei.sends("key")) >= 3, what="the letter")
        self.assertEqual([item[2:] for item in self.ei.sends("key")], [(58, True), (58, False), (31, True)])

    def test_old_compositor_without_own_modifier_reports_types_caps_case_on_and_off(self):
        self.up()
        for key, us in (("caps_lock", None), ("A", "a"), ("caps_lock", None), ("a", "a")):
            inject_portal.inject_key(key, True, us)
            inject_portal.inject_key(key, False, us)
        wait_for(lambda: len(self.ei.sends("key")) >= 8, what="both lock transitions and letters")
        self.assertEqual([item[2:] for item in self.ei.sends("key")],
                         [(58, True), (58, False), (30, True), (30, False),
                          (58, True), (58, False), (30, True), (30, False)])

    def test_inject_cased_key_types_the_senders_case_under_the_desktops_caps_lock(self):
        self.up()
        self.ei.feed(("modifiers", self.keyboard, 0, 0, 2, 0))
        wait_for(lambda: self.remote.locks == 2, what="Caps Lock on")
        for letter in ("a", "A"):
            inject_portal.inject_cased_key(letter, True, "a")
            inject_portal.inject_cased_key(letter, False, "a")
        wait_for(lambda: len(self.ei.sends("key")) >= 6, what="both letters")
        presses = [item[2:] for item in self.ei.sends("key")]
        self.assertEqual(presses, [(42, True), (30, True), (30, False), (42, False), (30, True), (30, False)])
        self.assertEqual(wayland_typed(presses, FakeKeymap(), 2), "aA")

    def test_old_compositor_without_own_modifier_reports_tracks_num_lock(self):
        self.up()
        for down in (True, False):
            inject_portal.inject_key("num_lock", down)
        inject_portal.inject_key("a", True, "a")
        wait_for(lambda: len(self.ei.sends("key")) >= 3, what="the letter after Num Lock")
        self.assertEqual(self.remote.locks, inject_portal.NUM_LOCK_MASK)

    def test_old_compositor_without_own_modifier_reports_keeps_overlapping_lock_toggles(self):
        self.up()
        for key, down in (("caps_lock", True), ("num_lock", True), ("caps_lock", False), ("num_lock", False)):
            inject_portal.inject_key(key, down)
        inject_portal.inject_key("a", True, "a")
        wait_for(lambda: len(self.ei.sends("key")) >= 5, what="the letter after both locks")
        self.assertEqual(self.remote.locks, inject_portal.LOCK_MASK | inject_portal.NUM_LOCK_MASK)

    def test_authoritative_modifier_reply_overrides_the_predicted_lock_toggle(self):
        self.up()
        self.answer_locks(press=(2, 0, 0, 0), release=(0, 0, 0, 0))
        for key in ("caps_lock", "A"):
            inject_portal.inject_key(key, True)
            inject_portal.inject_key(key, False)
        wait_for(lambda: len(self.ei.sends("key")) >= 6, what="the letter under reported locks")
        self.assertEqual(self.remote.locks, 0)
        self.assertEqual([item[2:] for item in self.ei.sends("key")],
                         [(58, True), (58, False), (42, True), (30, True), (30, False), (42, False)])

    def test_old_clipboard_struct_variant_preserves_privacy_markers(self):
        self.up()
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                      (SESSION, {"mime_types": ("(as)", (["text/plain", "org.nspasteboard.ConcealedType"],)),
                                 "session_is_owner": ("b", False)}))
        wait_for(lambda: self.remote.offered, what="the private copy")
        self.assertEqual(clipboard_portal.changed_contents(), (None, None))
        self.assertEqual(self.bus.made("SelectionRead"), [])

    def test_old_clipboard_struct_variant_reads_text_and_image_once(self):
        self.up()
        for mime, payload, expected in (("text/plain", b"external text", ("external text", None)),
                                         ("image/png", b"synthetic png", (None, b"synthetic png"))):
            with self.subTest(mime=mime):
                before = self.remote.changes
                self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                              (SESSION, {"mime_types": ("(as)", ([mime],)), "session_is_owner": ("b", False)}))
                wait_for(lambda: self.remote.changes != before, what="the external copy")
                def selection(_body):
                    read, write = os.pipe()
                    os.write(write, payload)
                    os.close(write)
                    return (read,)
                self.bus.returns["SelectionRead"] = selection
                self.assertEqual(clipboard_portal.changed_contents(), expected)
                self.assertEqual(clipboard_portal.changed_contents(), (None, None))

    def test_text_is_typed_with_the_peers_modifiers_let_go_around_it(self):
        self.up()
        inject_portal.inject_key("ctrl", True)
        inject_portal.inject_text("a!")
        wait_for(lambda: len(self.ei.sends("key")) >= 9, what="the text")
        keys = [item[2:] for item in self.ei.sends("key")]
        self.assertEqual(keys, [(29, True), (29, False), (30, True), (30, False),
                                (42, True), (2, True), (42, False), (2, False), (29, True)])

    def test_the_wheel_goes_out_as_clicks(self):
        self.up()
        inject_portal.inject_scroll(-2, 0, "line")
        wait_for(lambda: self.ei.sends("scroll_discrete"), what="the wheel")
        self.assertEqual(self.ei.sends("scroll_discrete")[0][2:], (0, 240))

    def test_a_refusal_forgets_the_permission_and_says_so_in_the_apps_words(self):
        self.bus.answers["Start"] = (1, {})
        self.remote.start()
        wait_for(lambda: self.problems, what="the refusal")
        self.assertEqual(self.problems, [inject_portal.REFUSED])
        self.assertEqual(self.tokens.token, "")
        self.assertIsNone(clipboard_portal.change_stamp())
        self.assertEqual(clipboard_portal.get_contents(), (None, None))

    def test_a_desktop_without_remote_control_over_libei_is_said_plainly(self):
        self.bus.versions[inject_portal.INTERFACE] = 1
        self.remote.start()
        wait_for(lambda: self.problems, what="the problem")
        self.assertEqual(self.problems, [inject_portal.NO_PORTAL])

    def test_beamers_clipboard_is_written_to_the_app_that_pastes_it(self):
        self.up()
        before = clipboard_portal.change_stamp()
        self.assertTrue(clipboard_portal.set_contents("hello\r\nthere", None))
        self.assertEqual(clipboard_portal.change_stamp(), before + 1)
        offered = self.bus.made("SetSelection")[0][1]["mime_types"][1]
        self.assertIn("text/plain;charset=utf-8", offered)
        read, write = os.pipe()
        self.bus.returns["SelectionWrite"] = (write,)
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                      (SESSION, vardict({"mime_types": offered, "session_is_owner": True})))
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionTransfer", (SESSION, "text/plain;charset=utf-8", 4))
        with os.fdopen(read, "rb") as handle:
            self.assertEqual(handle.read(), b"hello\nthere")
        wait_for(lambda: self.bus.made("SelectionWriteDone"), what="the transfer to finish")
        self.assertEqual(self.bus.made("SelectionWriteDone")[0][1:], (4, True))
        self.assertEqual(clipboard_portal.change_stamp(), before + 1)  # its own echo is no change
        self.assertEqual(clipboard_portal.changed_contents(), (None, None))

    def test_portal_write_stamp_stays_at_beamers_write_after_a_local_copy(self):
        self.up()
        before = clipboard_portal.change_stamp()
        self.assertTrue(clipboard_portal.set_bundle({"representations": {"text/plain": b"remote"}}))
        self.assertTrue(callable(getattr(clipboard_portal, "write_stamp", None)))
        written = clipboard_portal.write_stamp()
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                      (SESSION, vardict({"mime_types": ["text/plain"], "session_is_owner": False})))
        wait_for(lambda: clipboard_portal.change_stamp() == written + 1, what="the local copy")
        self.assertEqual(written, before + 1)
        self.assertEqual(clipboard_portal.write_stamp(), written)

    def test_legacy_portal_write_does_not_sync_a_newer_local_copy(self):
        self.up()
        original_ask = self.remote.ask
        copied = False

        def interleaved_ask(work, *args, **kwargs):
            nonlocal copied
            result = original_ask(work, *args, **kwargs)
            written = result is True or (isinstance(result, tuple) and bool(result) and result[0] is True)
            if written and not copied:
                self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                              (SESSION, vardict({"mime_types": ["text/plain"], "session_is_owner": False})))
                wait_for(lambda: self.remote.changes == 1, what="the local copy")
                copied = True
            return result

        self.remote.ask = interleaved_ask

        def selection(_body):
            read, write = os.pipe()
            threading.Thread(target=lambda: (os.write(write, b"local immediately after portal write"), os.close(write))).start()
            return (read,)

        self.bus.returns["SelectionRead"] = selection
        self.assertTrue(clipboard_portal.set_contents("remote", None))
        self.assertEqual(clipboard_portal.changed_contents(), ("local immediately after portal write", None))

    def test_another_apps_copy_is_read_once_and_moves_the_stamp(self):
        self.up()
        before = clipboard_portal.change_stamp()
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                      (SESSION, vardict({"mime_types": ["UTF8_STRING", "text/plain;charset=utf-8"], "session_is_owner": False})))
        wait_for(lambda: clipboard_portal.change_stamp() == before + 1, what="the copy")

        def selection(body):
            read, write = os.pipe()
            threading.Thread(target=lambda: (os.write(write, b"from another app"), os.close(write))).start()
            return (read,)

        self.bus.returns["SelectionRead"] = selection
        self.assertEqual(clipboard_portal.changed_contents(), ("from another app", None))
        self.assertEqual(self.bus.made("SelectionRead")[0][1], "text/plain;charset=utf-8")
        self.assertEqual(clipboard_portal.changed_contents(), (None, None))
        self.assertEqual(clipboard_portal.get_contents(), ("from another app", None))

    def test_an_app_that_never_hands_the_clipboard_over_costs_one_read(self):
        self.up()
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionOwnerChanged",
                      (SESSION, vardict({"mime_types": ["text/plain"], "session_is_owner": False})))
        wait_for(lambda: self.remote.offered, what="the copy")
        read, write = os.pipe()
        self.bus.returns["SelectionRead"] = (read,)
        saved = clipboard_portal.TIMEOUT_SECONDS
        clipboard_portal.TIMEOUT_SECONDS = 0.2
        try:
            self.assertEqual(clipboard_portal._read_fd(read, clipboard_portal.TIMEOUT_SECONDS), None)
        finally:
            clipboard_portal.TIMEOUT_SECONDS = saved
            os.close(write)

    def test_the_session_closing_lets_go_and_says_so(self):  # closed from the desktop
        self.up()
        inject_portal.inject_key("shift", True)
        wait_for(lambda: self.ei.sends("key"), what="the key")
        self.bus.emit(SESSION, portal.SESSION, "Closed", ())
        wait_for(lambda: self.problems, what="the problem")
        self.assertEqual(self.problems[0], inject_portal.CLOSED)
        wait_for(lambda: not self.remote._thread.is_alive(), what="the session down")
        self.assertEqual(self.ei.sends("key")[-1][2:], (42, False))
        self.assertTrue(self.ei.closed and self.bus.closed)


    def permissions(self):
        states = []
        inject_portal.on_permission = lambda *state: states.append(state)
        self.addCleanup(setattr, inject_portal, "on_permission", None)
        return states

    def test_a_stop_whose_input_connection_closes_first_offers_the_request_and_stays_stopped(self):
        states = self.permissions()
        self.up()
        saved = inject_portal.RETRY_SECONDS
        inject_portal.RETRY_SECONDS = 0.0
        self.addCleanup(setattr, inject_portal, "RETRY_SECONDS", saved)
        read, receive = self.ei.events, self.bus.receive
        disconnected, closed = threading.Event(), threading.Event()

        def events():
            found = read()
            if ("disconnect",) in found:
                disconnected.set()
            return found

        def hear(timeout):
            if disconnected.is_set() and not closed.is_set():
                closed.set()
                self.bus.emit(SESSION, portal.SESSION, "Closed", ())
            return receive(timeout)

        self.ei.events, self.bus.receive = events, hear
        self.ei.feed(("disconnect",))
        wait_for(lambda: self.problems, what="the problem")
        self.assertEqual(self.problems, [inject_portal.CLOSED])
        self.assertEqual(states[-1], ("unavailable", inject_portal.CLOSED, True))
        wait_for(lambda: not self.remote._thread.is_alive(), what="the session down")
        self.bus.closed = False
        thread = self.remote._thread
        inject_portal.inject_key("ctrl", True)
        self.assertIs(self.remote._thread, thread)
        self.assertEqual(len(self.bus.made("CreateSession")), 1)

    def test_a_stop_whose_closed_signal_comes_first_offers_the_request(self):
        states = self.permissions()
        self.up()
        self.bus.emit(SESSION, portal.SESSION, "Closed", ())
        self.ei.feed(("disconnect",))
        wait_for(lambda: self.problems, what="the problem")
        self.assertEqual(self.problems, [inject_portal.CLOSED])
        self.assertEqual(states[-1], ("unavailable", inject_portal.CLOSED, True))

    def test_stop_while_connecting_never_reopens_on_the_next_input(self):
        def stopped(body):
            self.bus.emit(body[0], portal.SESSION, "Closed", ())
            raise portal.PortalError("Invalid session")

        states = self.permissions()
        self.bus.returns["ConnectToEIS"] = stopped
        self.remote.start()
        wait_for(lambda: not self.remote._thread.is_alive(), what="the stopped session")
        self.assertEqual(states[-1], ("unavailable", inject_portal.CLOSED, True))
        self.remote._retry_at = 0
        self.bus.closed = False
        inject_portal.can_receive_input()
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(len(self.bus.made("CreateSession")), 1)

    def test_a_vanished_session_without_a_closed_signal_requires_a_new_request(self):
        states = self.permissions()
        self.up()
        self.ei.feed(("disconnect",))
        wait_for(lambda: not self.remote._thread.is_alive(), what="the stopped session")
        self.remote._retry_at = 0
        self.bus.closed = False
        self.ei = FakeEi()
        inject_portal.can_receive_input()
        self.assertEqual(states[-1], ("unavailable", inject_portal.CLOSED, True))
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(len(self.bus.made("CreateSession")), 1)
        self.remote.request_again()
        wait_for(self.remote.ready.is_set, what="explicit request")
        self.assertEqual(len(self.bus.made("CreateSession")), 2)

    def test_a_session_closed_under_its_dialog_offers_the_request_and_works_again(self):
        states = self.permissions()
        granted = self.bus.answers["Start"]
        self.bus.answers["Start"] = None
        self.remote.start()
        wait_for(lambda: self.bus.made("Start"), what="the dialog")
        self.bus.emit(SESSION, portal.SESSION, "Closed", ())
        wait_for(lambda: self.problems, what="the problem")
        self.assertEqual(self.problems, [inject_portal.CLOSED])
        self.assertEqual(states[-1], ("unavailable", inject_portal.CLOSED, True))
        self.bus.closed = False
        self.bus.answers["Start"] = granted
        self.remote.request_again()
        wait_for(lambda: states[-1][0] == "ready", what="the second request")

    def lose_input_and_ask_again(self, token):
        self.bus.answers["Start"] = (0, {"devices": 3, "restore_token": token})
        states = self.permissions()
        self.up()
        self.ei.feed(("disconnect",))
        wait_for(lambda: states[-1][0] == "unavailable", what="the ended session")
        self.assertTrue(states[-1][2])
        wait_for(lambda: not self.remote._thread.is_alive(), what="the session down")
        self.bus.closed = False
        self.ei = FakeEi()
        self.remote.request_again()
        wait_for(lambda: states[-1][0] == "ready", what="the session asked for again")

    def test_a_lost_input_connection_offers_the_request_with_a_kept_permission(self):
        self.lose_input_and_ask_again("new")

    def test_a_lost_input_connection_offers_the_request_with_no_kept_permission(self):
        self.lose_input_and_ask_again("")


# Review fixes

    def test_a_paste_the_portal_fails_costs_that_paste_and_not_the_session(self):
        self.up()
        clipboard_portal.set_contents("x", None)

        def broken(body):
            raise portal.PortalError("stale serial")

        self.bus.returns["SelectionWrite"] = broken
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionTransfer", (SESSION, "text/plain", 9))
        wait_for(lambda: self.bus.made("SelectionWriteDone"), what="the failed transfer answered")
        self.assertEqual(self.bus.made("SelectionWriteDone")[0][1:], (9, False))
        self.assertTrue(self.remote.ready.is_set())
        self.assertEqual(self.problems, [])

    def test_a_session_that_ended_opens_again_without_asking_but_a_refusal_stands(self):
        self.up()
        self.bus.versions[portal.SESSION] = 1
        saved = inject_portal.RETRY_SECONDS
        inject_portal.RETRY_SECONDS = 0.0
        try:
            self.ei.feed(("disconnect",))
            wait_for(lambda: self.problems, what="the problem")
            wait_for(lambda: not self.remote.ready.is_set(), what="the session down")
            self.bus.closed = False
            self.ei = FakeEi()
            inject_portal.inject_key("ctrl", True)
            wait_for(self.remote.ready.is_set, what="the session again")
        finally:
            inject_portal.RETRY_SECONDS = saved

    def _connect_again(self):
        self.ready_meanwhile = inject_portal.can_receive_input()
        second = self.second_bus = FakeBus(versions=self.bus.versions)
        second.answers, second.returns, second.calls = self.bus.answers, self.bus.returns, self.bus.calls
        return second

    def _replace_keyboard(self, ei, *more):
        self.replacement = FakeDevice("replacement", {4}, keymap="xkb_keymap {}")
        ei.feed(("device_paused", self.keyboard), ("device_removed", self.keyboard),
                ("device_added", self.replacement), *more)

    def _change_layout_while_holding(self, *names):
        self.up()
        self.remote._connect = self._connect_again
        self.first, self.second = self.ei, FakeEi()
        for name in names:
            inject_portal.inject_key(name, True)
        wait_for(lambda: len(self.first.sends("key")) == len(names), what="the held keys")
        self.ei = self.second
        self._replace_keyboard(self.first)

    def _bring_up_second(self):
        keyboard = FakeDevice("second keyboard", {4}, keymap="xkb_keymap {}")
        pointer = FakeDevice("second pointer", {2, 16, 32}, regions=[(0, 0, 1920, 1080, 1.0)])
        self.second.feed(("device_added", keyboard), ("device_added", pointer),
                         ("device_resumed", keyboard), ("device_resumed", pointer))

    def test_a_key_held_through_a_gnome_layout_change_is_let_go_by_a_new_session(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self._change_layout_while_holding("a", "ctrl")
            wait_for(lambda: len(self.bus.made("ConnectToEIS")) == 2, what="a new session")
            wait_for(self.remote.ready.is_set, what="the session again")
            self.assertTrue(self.first.closed)
            self.assertTrue(self.ready_meanwhile)
            inject_portal.inject_key("a", False)
            inject_portal.inject_key("s", True)
            inject_portal.inject_key("s", False)
            self._bring_up_second()
            wait_for(lambda: len(self.second.sends("key")) == 2, what="typing after it")
        self.assertEqual([item[2:] for item in self.second.sends("key")], [(31, True), (31, False)])
        self.assertEqual(self.bus.made("SelectDevices")[1][1]["restore_token"], ("s", "new"))
        self.assertEqual(self.problems, [])

    def _stays_stopped(self, states, sessions=1):
        wait_for(lambda: not self.remote._thread.is_alive(), what="the stopped session")
        self.assertEqual(states[-1], ("unavailable", inject_portal.CLOSED, True))
        self.remote._retry_at = 0
        self.assertFalse(inject_portal.can_receive_input())
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(len(self.bus.made("CreateSession")), sessions)

    def test_a_stop_with_a_key_held_never_opens_a_new_session(self):
        states = self.permissions()
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self.up()
            self.remote._connect = self._connect_again
            inject_portal.inject_key("a", True)
            wait_for(lambda: self.ei.sends("key"), what="the held key")
            self.ei.feed(("device_paused", self.keyboard), ("device_removed", self.keyboard), ("disconnect",))
            self._stays_stopped(states)

    def test_a_stop_heard_with_a_layout_change_never_opens_a_new_session(self):
        for how in ("disconnect", "closed", "signal"):
            with self.subTest(how=how), mock.patch("linux_desktop.desktop", return_value="gnome"):
                self.tearDown()
                self.setUp()
                states = self.permissions()
                self.up()
                self.remote._connect = self._connect_again
                inject_portal.inject_key("a", True)
                wait_for(lambda: self.ei.sends("key"), what="the held key")
                if how == "disconnect":
                    self._replace_keyboard(self.ei, ("disconnect",))
                    self._stays_stopped(states)
                    continue

                def stop(_body):
                    if how == "closed":
                        self.bus.failures["Close"] = portal.PortalError("No such object")
                    else:
                        self.bus.emit(SESSION, portal.SESSION, "Closed", ())
                    return 0, {"devices": 3, "clipboard_enabled": True, "restore_token": "new"}

                self.bus.answers["Start"] = stop
                self._replace_keyboard(self.ei)
                self._stays_stopped(states, sessions=2)
                self.assertTrue(self.bus.closed and self.second_bus.closed)

    def test_the_old_session_stays_open_until_the_new_one_can_hear_a_stop(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self._change_layout_while_holding("a")
            wait_for(lambda: self.bus.made("Close"), what="the old session to close")
            wait_for(self.remote.ready.is_set, what="the session again")
        names = [method for _interface, method, _body in self.bus.calls]
        self.assertEqual(names.count("ConnectToEIS"), 2)
        self.assertGreater(names.index("Close"), len(names) - 1 - names[::-1].index("ConnectToEIS"))
        self.assertTrue(self.bus.closed)

    def test_held_keys_are_let_go_when_the_new_session_waits_for_an_answer(self):
        saved = inject_portal.REOPEN_SECONDS
        inject_portal.REOPEN_SECONDS = 0.05
        self.addCleanup(setattr, inject_portal, "REOPEN_SECONDS", saved)
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self.up()
            self.remote._connect = self._connect_again
            inject_portal.inject_key("a", True)
            wait_for(lambda: self.ei.sends("key"), what="the held key")
            self.first, self.ei = self.ei, FakeEi()
            self.bus.answers["Start"] = None
            self._replace_keyboard(self.first)
            wait_for(lambda: self.first.closed and self.bus.closed, what="the old session to close")
            self.assertFalse(self.second_bus.closed)

    def test_input_waits_between_the_old_keyboard_and_its_replacement(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self.freeze_clock()
            self.up()
            self.remote._connect = self._connect_again
            self.remote._eis_at = float("-inf")
            inject_portal.inject_key("a", True)
            wait_for(lambda: self.ei.sends("key"), what="the held key")
            self.first, self.second = self.ei, FakeEi()
            self.remote._ei_factory = lambda fd: self.second
            self.first.feed(("device_paused", self.keyboard), ("device_removed", self.keyboard))
            wait_for(lambda: self.remote._keyboard_device is None, what="the keyboard to go")
            inject_portal.inject_key("s", True)
            inject_portal.inject_key("s", False)
            self.round_trip()
            self.first.feed(("device_added", FakeDevice("replacement", {4}, keymap="xkb_keymap {}")))
            wait_for(lambda: len(self.bus.made("ConnectToEIS")) == 2, what="a new session")
            self._bring_up_second()
            wait_for(lambda: len(self.second.sends("key")) == 2, what="the waiting input")
        self.assertEqual([item[2:] for item in self.second.sends("key")], [(31, True), (31, False)])

    def _change_layout_after_a_release(self, seconds):
        now = self.freeze_clock()
        self.up()
        self.remote._connect = self._connect_again
        for down in (True, False):
            inject_portal.inject_key("a", down)
        wait_for(lambda: len(self.ei.sends("key")) == 2, what="the key and its release")
        now[0] += seconds
        first, self.ei = self.ei, FakeEi()
        self._replace_keyboard(first)

    def test_a_release_sent_as_gnome_changes_the_layout_is_not_trusted(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self._change_layout_after_a_release(0)
            wait_for(lambda: len(self.bus.made("ConnectToEIS")) == 2, what="a new session")

    def test_a_layout_change_well_after_the_last_key_keeps_the_session(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self._change_layout_after_a_release(inject_portal.RELEASE_SECONDS + 0.1)
            wait_for(lambda: self.replacement in self.remote._added, what="the replacement")
            self.round_trip()
        self.assertEqual(len(self.bus.made("ConnectToEIS")), 1)

    def test_a_new_session_that_cannot_open_no_longer_takes_input(self):
        def broken():
            raise OSError("no session bus")

        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self.up()
            self.remote._connect = broken
            inject_portal.inject_key("a", True)
            wait_for(lambda: self.ei.sends("key"), what="the held key")
            self._replace_keyboard(self.ei)
            wait_for(lambda: self.problems, what="the problem")
            wait_for(lambda: not self.remote._thread.is_alive(), what="the thread to end")
        self.assertFalse(inject_portal.can_receive_input())

    def test_a_layout_change_with_nothing_held_keeps_the_session(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self._change_layout_while_holding()
            self.remote.ask(lambda _: True)
        self.assertEqual(len(self.bus.made("ConnectToEIS")), 1)

    def test_a_held_key_elsewhere_or_without_a_remembered_permission_keeps_the_session(self):
        for desktop, token in (("kde", "new"), ("gnome", "")):
            with self.subTest(desktop=desktop, token=token), \
                    mock.patch("linux_desktop.desktop", return_value=desktop):
                self.tearDown()
                self.setUp()
                self.bus.answers["Start"] = (0, {"devices": 3, "clipboard_enabled": True, "restore_token": token})
                self._change_layout_while_holding("a")
                self.remote.ask(lambda _: True)
                self.assertEqual(len(self.bus.made("ConnectToEIS")), 1)

    def test_text_beamer_put_on_the_clipboard_survives_the_new_session(self):
        with mock.patch("linux_desktop.desktop", return_value="gnome"):
            self.up()
            self.remote._connect = self._connect_again
            self.remote.ask(lambda session: session.set_selection({"text/plain": b"kept"}))
            inject_portal.inject_key("a", True)
            wait_for(lambda: self.ei.sends("key"), what="the held key")
            first, self.ei = self.ei, FakeEi()
            self._replace_keyboard(first)
            wait_for(lambda: len(self.bus.made("SetSelection")) == 2, what="the clipboard offered again")
            self.assertEqual(self.remote.ask(lambda session: session.offer), {"text/plain": b"kept"})

    def test_nothing_queues_once_the_desktop_has_refused(self):
        self.bus.answers["Start"] = (1, {})
        self.remote.start()
        wait_for(lambda: self.problems, what="the refusal")
        for _ in range(50):
            inject_portal.inject_mouse_move(1, 1)
        self.assertEqual(self.remote._commands.qsize(), 0)

    def test_input_sent_before_the_devices_resume_is_played_once_they_do(self):
        self.remote.start()
        wait_for(self.remote.ready.is_set, what="the session")
        inject_portal.inject_key("ctrl", True)
        wait_for(lambda: self.remote._held, what="the input waiting for devices")
        self.round_trip()
        self.assertEqual(self.ei.sends("key"), [])
        self.keyboard = FakeDevice("keyboard", {4}, keymap="xkb_keymap {}")
        self.absolute = FakeDevice("absolute", {2, 16, 32}, regions=[(0, 0, 1920, 1080, 1.0)])
        self.ei.feed(("device_added", self.keyboard), ("device_added", self.absolute),
                     ("device_resumed", self.keyboard), ("device_resumed", self.absolute))
        wait_for(lambda: self.ei.sends("key"), what="the held key")
        self.assertEqual(self.ei.sends("key")[0][1:], ("keyboard", 29, True))

    def test_buttons_and_the_wheel_go_to_the_devices_that_have_them(self):
        self.remote.start()
        wait_for(self.remote.ready.is_set, what="the session")
        motion = FakeDevice("motion", {1})
        buttons = FakeDevice("buttons", {32})
        wheel = FakeDevice("wheel", {16})
        keyboard = FakeDevice("keyboard", {4}, keymap="xkb_keymap {}")
        devices = (motion, buttons, wheel, keyboard)
        self.ei.feed(*[("device_added", d) for d in devices], *[("device_resumed", d) for d in devices])
        wait_for(lambda: len(self.ei.sends("start")) == 4, what="the devices")
        inject_portal.inject_mouse_button("left", True)
        inject_portal.inject_scroll(1, 0, "line")
        wait_for(lambda: self.ei.sends("scroll_discrete"), what="the wheel")
        self.assertEqual(self.ei.sends("button")[0][1], "buttons")
        self.assertEqual(self.ei.sends("scroll_discrete")[0][1], "wheel")

    def test_an_fd_answered_after_its_caller_gave_up_is_closed(self):
        self.up()
        read, write = os.pipe()
        gate = threading.Event()

        def slow(session):
            waiting.happened(gate)
            return read

        self.addCleanup(gate.set)
        self.assertIsNone(self.remote.ask(slow, timeout=0.1, discard=os.close))
        gate.set()
        wait_for(lambda: _closed(read), what="the late fd closed")
        os.close(write)

    def test_a_paste_that_never_reads_is_given_up_on(self):
        self.up()
        saved = inject_portal.WRITE_SECONDS
        inject_portal.WRITE_SECONDS = 0.3
        try:
            clipboard_portal.set_contents("y" * 200000, None)
            read, write = os.pipe()
            self.bus.returns["SelectionWrite"] = (write,)
            self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, "SelectionTransfer", (SESSION, "text/plain", 5))
            wait_for(lambda: self.bus.made("SelectionWriteDone"), what="the transfer given up")
            self.assertEqual(self.bus.made("SelectionWriteDone")[0][1:], (5, False))
            os.close(read)
        finally:
            inject_portal.WRITE_SECONDS = saved

    def test_input_after_a_stop_does_not_open_the_session_again(self):
        self.up()
        self.remote.stop()
        thread = self.remote._thread
        inject_portal.inject_key("ctrl", True)
        self.assertIs(self.remote._thread, thread)
        self.assertFalse(self.remote._thread is not None and self.remote._thread.is_alive())



    def test_a_button_held_on_a_device_the_desktop_removes_is_forgotten_not_played(self):
        self.up()
        inject_portal.inject_mouse_button("left", True)
        wait_for(lambda: self.ei.sends("button"), what="the press")
        holder = next(d for d in (self.pointer, self.absolute) if d.name == self.ei.sends("button")[0][1])
        self.ei.feed(("device_removed", holder))
        wait_for(lambda: holder not in self.remote._devices, what="the device to go")
        inject_portal.inject_mouse_button("left", False)
        inject_portal.inject_key("ctrl", True)
        wait_for(lambda: self.ei.sends("key"), what="the session carrying on")
        self.assertEqual(len(self.ei.sends("button")), 1)

    def test_a_release_is_admitted_however_full_the_queue(self):
        self.up()
        inject_portal.inject_key("ctrl", True)
        inject_portal.inject_mouse_button("left", True)
        wait_for(lambda: self.ei.sends("key") and self.ei.sends("button"), what="the presses")
        saved = inject_portal.MAX_PENDING
        inject_portal.MAX_PENDING = 0
        try:
            inject_portal.inject_mouse_move(5, 5)  # dropped: the queue is full
            inject_portal.inject_key("ctrl", False)
            inject_portal.inject_mouse_button("left", False)
            wait_for(lambda: len(self.ei.sends("key")) == 2 and len(self.ei.sends("button")) == 2, what="the releases")
        finally:
            inject_portal.MAX_PENDING = saved
        self.assertEqual([item[2:] for item in self.ei.sends("key")], [(29, True), (29, False)])

    def test_a_full_queue_keeps_the_mouse_motion_that_leaves_the_edge(self):
        saved = inject_portal.MAX_PENDING
        self.remote._thread = threading.current_thread()
        inject_portal.MAX_PENDING = 1
        try:
            inject_portal.inject_mouse_move(3, 0)
            inject_portal.inject_mouse_move(5, 0)

            self.assertEqual(self.remote._commands.qsize(), 1)
            work, answer, _marker = self.remote._commands.get_nowait()
            self.assertIsNone(answer)

            class Pointer:
                def __init__(self):
                    self.moves = []

                def move_by(self, dx, dy):
                    self.moves.append((dx, dy))

            pointer = Pointer()
            work(pointer)
            self.assertEqual(pointer.moves, [(8, 0)])
        finally:
            self.remote._thread = None
            inject_portal.MAX_PENDING = saved

    def test_a_full_queue_keeps_a_reversal_that_leaves_the_edge(self):
        saved = inject_portal.MAX_PENDING
        self.remote._thread = threading.current_thread()
        inject_portal.MAX_PENDING = 1
        try:
            inject_portal.inject_mouse_move(-5, 0)
            inject_portal.inject_mouse_move(5, 0)

            self.assertEqual(self.remote._commands.qsize(), 2)
            moves = [self.remote._commands.get_nowait()[0] for _ in range(2)]

            class Pointer:
                def __init__(self):
                    self.x = 0

                def move_by(self, dx, _dy):
                    self.x = max(0, self.x + dx)

            pointer = Pointer()
            for work in moves:
                work(pointer)
            self.assertEqual(pointer.x, 5)
        finally:
            self.remote._thread = None
            inject_portal.MAX_PENDING = saved

    def test_full_queue_moves_merge_only_when_both_axes_keep_their_direction(self):
        saved = inject_portal.MAX_PENDING
        self.remote._thread = threading.current_thread()
        inject_portal.MAX_PENDING = 1
        try:
            inject_portal.inject_mouse_move(3, 4)
            inject_portal.inject_mouse_move(5, 6)
            self.assertEqual(self.remote._commands.qsize(), 1)
            work, _answer, _marker = self.remote._commands.get_nowait()
            self.assertEqual((work.dx, work.dy), (8, 10))

            inject_portal.inject_mouse_move(3, 4)
            inject_portal.inject_mouse_move(5, -6)
            self.assertEqual(self.remote._commands.qsize(), 2)
        finally:
            self.remote._thread = None
            inject_portal.MAX_PENDING = saved

    def test_move_slack_bounds_full_queue_reversals(self):
        saved_pending = inject_portal.MAX_PENDING
        saved_slack = inject_portal.MOVE_SLACK
        self.remote._thread = threading.current_thread()
        inject_portal.MAX_PENDING = 1
        inject_portal.MOVE_SLACK = 2
        try:
            for dx in (1, -1, 1, -1, 1, -1):
                inject_portal.inject_mouse_move(dx, 0)
            self.assertEqual(self.remote._commands.qsize(), inject_portal.MAX_PENDING + inject_portal.MOVE_SLACK)
        finally:
            self.remote._thread = None
            inject_portal.MAX_PENDING = saved_pending
            inject_portal.MOVE_SLACK = saved_slack

    def test_a_missing_library_is_said_once_and_never_retried(self):
        def missing():
            raise RuntimeError("libei is not installed; Beamer needs it to capture and play input on Wayland")

        factory = lambda fd: self.ei  # noqa: E731
        factory.preflight = missing
        self.remote._ei_factory = factory
        saved = inject_portal.RETRY_SECONDS
        inject_portal.RETRY_SECONDS = 0.0
        try:
            self.remote.start()
            wait_for(lambda: self.problems, what="the problem")
            wait_for(lambda: not self.remote._thread.is_alive(), what="the thread to end")
            thread = self.remote._thread
            for _ in range(5):
                inject_portal.inject_key("ctrl", True)
                self.assertIs(self.remote._thread, thread)
            self.assertEqual(len(self.problems), 1)
            self.assertIn("libei", self.problems[0])
            self.assertEqual(self.bus.made("CreateSession"), [])
        finally:
            inject_portal.RETRY_SECONDS = saved

    def test_a_session_the_user_stopped_from_the_desktop_stays_stopped(self):
        self.up()
        saved = inject_portal.RETRY_SECONDS
        inject_portal.RETRY_SECONDS = 0.0
        try:
            self.bus.emit(SESSION, portal.SESSION, "Closed", ())
            wait_for(lambda: self.problems, what="the problem")
            wait_for(lambda: not self.remote.ready.is_set(), what="the session down")
            self.bus.closed = False  # a new connection could be made
            wait_for(lambda: not self.remote._thread.is_alive(), what="the thread to end")
            thread = self.remote._thread
            inject_portal.inject_key("ctrl", True)
            self.assertIs(self.remote._thread, thread)
            self.assertEqual(len(self.bus.made("CreateSession")), 1)
        finally:
            inject_portal.RETRY_SECONDS = saved

    def test_a_session_with_no_remembered_permission_is_not_reopened_to_ask_again(self):
        self.bus.answers["Start"] = (0, {"devices": 3, "clipboard_enabled": True})  # the box unticked: no token
        self.up()
        saved = inject_portal.RETRY_SECONDS
        inject_portal.RETRY_SECONDS = 0.0
        try:
            self.ei.feed(("disconnect",))
            wait_for(lambda: self.problems, what="the problem")
            wait_for(lambda: not self.remote.ready.is_set(), what="the session down")
            self.bus.closed = False  # a new connection could be made
            wait_for(lambda: not self.remote._thread.is_alive(), what="the thread to end")
            thread = self.remote._thread
            inject_portal.inject_key("ctrl", True)
            self.assertIs(self.remote._thread, thread)
            self.assertEqual(len(self.bus.made("CreateSession")), 1)
        finally:
            inject_portal.RETRY_SECONDS = saved


def _closed(fd):
    try:
        os.fstat(fd)
    except OSError:
        return True
    return False


class DesktopTest(unittest.TestCase):
    def test_a_point_off_every_display_is_brought_to_the_nearest(self):
        displays = [desktop_portal.Rect(0, 0, 1920, 1080), desktop_portal.Rect(1920, 200, 1280, 1024)]
        self.assertEqual(desktop_portal.clamp_to(displays, 1920, 100), (1919, 100))
        self.assertEqual(desktop_portal.clamp_to(displays, 3300, 700.4), (3199, 700))
        self.assertEqual(desktop_portal.clamp_to(displays, 2500, 1500), (2500, 1223))
        self.assertEqual(desktop_portal.clamp_to([], 5, 6), (5, 6))


if __name__ == "__main__":
    unittest.main()
