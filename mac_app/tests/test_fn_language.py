import ctypes
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fn_language
import keyboard_layout
from bridge_fakes import FakeQuartz as Q


def fn(down):
    return {
        Q.kCGKeyboardEventKeycode: fn_language.FN_CODE,
        "flags": fn_language.FN_FLAG if down else 0,
    }


class FnTapTests(unittest.TestCase):
    def setUp(self):
        self.tap = fn_language.FnTap(Q)

    def feed(self, event, enabled=True, kind=Q.kCGEventFlagsChanged):
        return self.tap.feed(kind, event, enabled=enabled)

    def test_watcher_alias_and_reset(self):
        self.assertIs(fn_language.FnLanguageWatcher, fn_language.FnTap)
        self.feed(fn(True))
        self.assertTrue(self.tap.held)
        self.tap.reset()
        self.assertFalse(self.tap.held)
        self.assertFalse(self.tap.captured)
        self.assertFalse(self.tap.used)
        self.assertEqual(self.tap.pressed, set())

    def test_one_bare_tap_toggles_once_on_release_even_with_duplicate_down(self):
        self.assertEqual(self.feed(fn(True)), (True, False))
        self.assertEqual(self.feed(fn(True)), (True, False))
        self.assertEqual(self.feed(fn(False)), (True, True))
        self.assertEqual(self.feed(fn(False)), (False, False))

    def test_local_press_or_changed_target_cannot_toggle(self):
        for start, end in ((False, True), (True, False), (("pc", 1), ("pc", 2))):
            with self.subTest(start=start, end=end):
                self.feed(fn(True), start)
                self.assertFalse(self.feed(fn(False), end)[1])

    def test_function_flag_on_arrows_and_f_keys_is_not_a_physical_fn_press(self):
        # Arrows, Home/End/PageUp/PageDown, Forward Delete, and F1..F12 all carry FN_FLAG.
        codes = (0x7B, 0x7C, 0x7D, 0x7E, 0x73, 0x77, 0x74, 0x79, 0x75,
                 0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D, 0x67, 0x6F)
        for code in codes:
            self.assertEqual(
                self.feed({Q.kCGKeyboardEventKeycode: code, "flags": fn_language.FN_FLAG}, kind=Q.kCGEventKeyDown),
                (False, False),
            )
            self.assertEqual(
                self.feed({Q.kCGKeyboardEventKeycode: code, "flags": fn_language.FN_FLAG}, kind=Q.kCGEventKeyUp),
                (False, False),
            )
        self.assertEqual(self.feed(fn(False)), (False, False))

    def test_fn_plus_f_keys_pass_f_keys_through_without_toggling(self):
        # Holding Fn while pressing F1..F12 must never consume the F-key or toggle language.
        for f_code in (0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D, 0x67, 0x6F):
            with self.subTest(f_code=hex(f_code)):
                self.tap.reset()
                self.assertEqual(self.feed(fn(True)), (True, False))
                self.assertEqual(
                    self.feed({Q.kCGKeyboardEventKeycode: f_code, "flags": fn_language.FN_FLAG}, kind=Q.kCGEventKeyDown),
                    (False, False),
                )
                self.assertEqual(
                    self.feed({Q.kCGKeyboardEventKeycode: f_code, "flags": fn_language.FN_FLAG}, kind=Q.kCGEventKeyUp),
                    (False, False),
                )
                self.assertEqual(self.feed(fn(False)), (True, False))

    def test_fn_chords_and_mouse_buttons_do_not_toggle(self):
        cases = [
            (Q.kCGEventKeyDown, {Q.kCGKeyboardEventKeycode: 0x7B}),
            (Q.kCGEventFlagsChanged, {Q.kCGKeyboardEventKeycode: 0x37, "flags": Q.kCGEventFlagMaskCommand}),
            (Q.kCGEventLeftMouseDown, {}),
            (Q.kCGEventScrollWheel, {}),
            (14, {}),  # NSSystemDefined (Apple hardware media/brightness key)
        ]
        for kind, event in cases:
            with self.subTest(kind=kind):
                self.tap = fn_language.FnTap(Q)
                self.feed(fn(True))
                self.assertEqual(self.feed(event, kind=kind), (False, False))
                self.assertEqual(self.feed(fn(False)), (True, False))

    def test_mouse_motion_or_caps_lock_does_not_cancel_bare_fn_tap(self):
        # Pointer jitter during a bare Fn tap must still toggle.
        self.assertEqual(self.feed(fn(True)), (True, False))
        self.assertEqual(self.feed({}, kind=Q.kCGEventMouseMoved), (False, False))
        self.assertEqual(self.feed(fn(False)), (True, True))

        # Active Caps Lock (bit 16) is not a chord modifier.
        caps = 1 << 16
        self.assertEqual(self.feed({Q.kCGKeyboardEventKeycode: fn_language.FN_CODE, "flags": fn_language.FN_FLAG | caps}), (True, False))
        self.assertEqual(self.feed({Q.kCGKeyboardEventKeycode: fn_language.FN_CODE, "flags": caps}), (True, True))

    def test_keys_or_modifiers_already_held_do_not_toggle(self):
        self.feed({Q.kCGKeyboardEventKeycode: 0}, kind=Q.kCGEventKeyDown)
        self.feed(fn(True))
        self.assertEqual(self.feed(fn(False)), (True, False))
        self.tap = fn_language.FnTap(Q)
        self.feed({**fn(True), "flags": fn_language.FN_FLAG | Q.kCGEventFlagMaskAlternate})
        self.assertEqual(self.feed(fn(False)), (True, False))


class MacKeyboardLayoutLanguageTests(unittest.TestCase):
    def setUp(self):
        self._saved_carbon = keyboard_layout._carbon
        self._saved_language = keyboard_layout._language
        self._saved_chars = dict(keyboard_layout._chars)
        self._saved_translations = dict(keyboard_layout._translations)

    def tearDown(self):
        keyboard_layout._carbon = self._saved_carbon
        keyboard_layout._language = self._saved_language
        keyboard_layout.install(self._saved_chars, self._saved_translations)

    def test_carbon_modifiers_preserves_caps_lock_bit_4(self):
        self.assertEqual(keyboard_layout.carbon_modifiers(0), 0)
        self.assertEqual(keyboard_layout.carbon_modifiers(1 << 16), 4)   # Caps Lock
        self.assertEqual(keyboard_layout.carbon_modifiers(1 << 17), 2)   # Shift
        self.assertEqual(keyboard_layout.carbon_modifiers(1 << 19), 8)   # Option
        self.assertEqual(keyboard_layout.carbon_modifiers((1 << 16) | (1 << 17) | (1 << 19)), 14)

    def test_refresh_updates_language_and_handles_minimal_fake_carbon(self):
        fake = SimpleNamespace(
            current_language=lambda allowed=None: "ru",
            current_chars=lambda: {0x00: "ф"},
            current_translations=lambda: {},
        )
        keyboard_layout._carbon = fake
        self.assertTrue(keyboard_layout.refresh())
        self.assertEqual(keyboard_layout.current_language(), "ru")

        # Minimal fake without current_language() (matches test_caps_lock.py fixture).
        minimal = SimpleNamespace(current_chars=lambda: {})
        keyboard_layout._carbon = minimal
        self.assertFalse(keyboard_layout.refresh())

    def test_select_language_on_main_thread_switches_and_confirms(self):
        state = {"active": "en", "selected": []}

        class FakeCarbon:
            def current_language(self, *, allowed=None):
                return state["active"]

            def current_chars(self):
                return {0x00: "ф" if state["active"] == "ru" else "a"}

            def current_translations(self):
                return {}

            def enabled_languages(self, *, allowed=None):
                return ("en", "ru")

            def select_language(self, language, *, allowed=None):
                state["selected"].append(language)
                if language in ("en", "ru"):
                    state["active"] = language
                    return True
                return False

        keyboard_layout._carbon = FakeCarbon()
        self.assertTrue(keyboard_layout.refresh())
        self.assertEqual(keyboard_layout.current_language(), "en")
        self.assertEqual(keyboard_layout.installed_languages(), ("en", "ru"))

        # Already active is a no-op.
        self.assertTrue(keyboard_layout.select_language("en"))
        self.assertEqual(state["selected"], [])

        # Switching to Russian selects, refreshes, and updates cached language.
        self.assertTrue(keyboard_layout.select_language("ru-RU"))
        self.assertEqual(state["selected"], ["ru"])
        self.assertEqual(keyboard_layout.current_language(), "ru")

        # Unsupported or invalid language returns False without touching Carbon.
        self.assertFalse(keyboard_layout.select_language("xx"))
        self.assertEqual(state["selected"], ["ru"])

    def test_select_language_missing_source_returns_false(self):
        class FakeCarbon:
            def current_language(self, *, allowed=None):
                return "en"

            def current_chars(self):
                return {0x00: "a"}

            def current_translations(self):
                return {}

            def select_language(self, language, *, allowed=None):
                return False

        keyboard_layout._carbon = FakeCarbon()
        keyboard_layout.refresh()
        with self.assertLogs("Beamer", level="WARNING"):
            self.assertFalse(keyboard_layout.select_language("ru"))
        self.assertEqual(keyboard_layout.current_language(), "en")

    def test_select_language_off_main_thread_dispatches_and_cancels_on_timeout(self):
        keyboard_layout._language = "en"
        calls = []

        # 1) Normal dispatch completes before timeout.
        with mock.patch.object(keyboard_layout, "_select_language", side_effect=lambda lang, allowed=None: (calls.append(lang), True)[1]), \
                mock.patch.object(keyboard_layout, "_dispatch_on_main", side_effect=lambda fn: fn()):
            out = []
            t = threading.Thread(target=lambda: out.append(keyboard_layout.select_language("ru", timeout=0.5)))
            t.start()
            t.join(2.0)
            self.assertEqual(out, [True])
            self.assertEqual(calls, ["ru"])

        # 2) Timed-out queued callback is cancelled and must not run later.
        queued = []
        calls.clear()
        with mock.patch.object(keyboard_layout, "_select_language", side_effect=lambda lang, allowed=None: (calls.append(lang), True)[1]), \
                mock.patch.object(keyboard_layout, "_dispatch_on_main", side_effect=queued.append), \
                self.assertLogs("Beamer", level="WARNING"):
            out = []
            t = threading.Thread(target=lambda: out.append(keyboard_layout.select_language("ru", timeout=0.01)))
            t.start()
            t.join(2.0)
            self.assertEqual(out, [False])
        self.assertEqual(len(queued), 1)
        queued[0]()  # Late delivery after cancellation must do nothing.
        self.assertEqual(calls, [])

    def test_carbon_ctypes_tis_filtering_and_cfrelease(self):
        # Exercise _Carbon's CoreFoundation/TIS helpers with pure-Python ctypes stubs.
        carbon = keyboard_layout._Carbon.__new__(keyboard_layout._Carbon)
        carbon.languages_key = 1
        carbon.source_id_key = 2
        carbon.enabled_key = 3
        carbon.select_capable_key = 4

        # Three sources: disabled Russian, enabled US (no languages -> source_id fallback),
        # and enabled selectable RussianWin.
        props = {
            (101, 1): 1001, (101, 2): 2001, (101, 3): 0, (101, 4): 1,
            (102, 1): 0,    (102, 2): 2002, (102, 3): 1, (102, 4): 1,
            (103, 1): 1003, (103, 2): 2003, (103, 3): 1, (103, 4): 1,
        }
        arrays = {
            9000: [101, 102, 103],
            1001: [3001],
            1003: [3003],
        }
        strings = {
            2001: b"com.apple.keylayout.Russian",
            2002: b"com.apple.keylayout.US",
            2003: b"com.apple.keylayout.RussianWin",
            3001: b"ru",
            3003: b"ru-RU",
        }
        released = []
        selected = []

        def cf_get_cstring(ref, buf, size, _enc):
            raw = strings.get(ref)
            if raw is None or len(raw) >= size:
                return False
            buf.value = raw
            return True

        carbon.carbon = SimpleNamespace(
            TISCopyCurrentKeyboardInputSource=lambda: 102,
            TISCreateInputSourceList=lambda _filter, _all: 9000,
            TISGetInputSourceProperty=lambda src, key: props.get((src, key), 0),
            TISSelectInputSource=lambda src: (selected.append(src), 0)[1],
        )
        carbon.core = SimpleNamespace(
            CFArrayGetCount=lambda ref: len(arrays.get(ref, ())),
            CFArrayGetValueAtIndex=lambda ref, idx: arrays[ref][idx],
            CFStringGetCString=cf_get_cstring,
            CFBooleanGetValue=lambda ref: bool(ref),
            CFRelease=released.append,
        )

        self.assertEqual(carbon.current_language(), "en")
        self.assertEqual(carbon.enabled_languages(), ("en", "ru"))
        self.assertTrue(carbon.select_language("ru"))
        # Source 101 was disabled, so selectable 103 must be chosen.
        self.assertEqual(selected, [103])
        # Every Copy/Create handle must be released.
        self.assertEqual(released, [102, 9000, 9000])

    @unittest.skipUnless(sys.platform == "darwin", "reads macOS TIS input sources without switching")
    def test_real_macos_tis_reads_enabled_and_current_language_without_switching(self):
        carbon = keyboard_layout._Carbon()
        enabled = carbon.enabled_languages(allowed=None)
        current = carbon.current_language(allowed=None)
        self.assertIsInstance(enabled, tuple)
        self.assertTrue(all(isinstance(code, str) and 2 <= len(code) <= 3 for code in enabled))
        if current is not None:
            self.assertIsInstance(current, str)
            self.assertTrue(2 <= len(current) <= 3)


if __name__ == "__main__":
    unittest.main()
