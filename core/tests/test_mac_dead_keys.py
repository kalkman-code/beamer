"""Dead accents survive separate Mac tap events without native framework imports."""

from types import SimpleNamespace
import ctypes
import sys
import unittest
from unittest.mock import patch

from core import capture_types, protocol
from core.tests.test_keypad_identity import mac_translator
from core.tests.app_methods import load_methods


class MacDeadKeyTests(unittest.TestCase):
    def setUp(self):
        self.translator, self.injector = mac_translator()
        self.layout = self.injector.keyboard_layout
        self.namespace = self.translator.key_result.__globals__
        self.namespace.update(keyboard_layout=self.layout, CHORD_MODIFIER_KEY_CODES={54, 55, 58, 59, 61, 62})
        self.translator.modifier_down = set()
        self.translator._unicode_character = lambda event, code: event.get("unicode")
        self.translator.quartz.CGEventGetFlags = lambda event: event.get("flags", 0)
        # Spanish ISO: acute and shifted diaeresis share a key; grave is separate.
        self.translations = {(39, 0): capture_types.DeadKey("´"),
                             (39, 2): capture_types.DeadKey("¨"),
                             (50, 0): capture_types.DeadKey("`"),
                             (14, 0): "e", (14, 2): "E", (0, 0): "a",
                             (32, 0): "u", (34, 0): "i", (31, 0): "o", (49, 0): " ", (7, 0): "x"}
        self.layout.install({39: None, 50: None}, self.translations)
        self.addCleanup(self.layout.install, {})

    def feed(self, code, down=True, repeat=False, text=None, flags=0, compose=True):
        return self.translator.key_result(10 if down else 11,
            {9: code, 8: int(repeat), "unicode": text, "flags": flags}, None, {}, compose=compose).messages

    def accent(self, accent_code=39, flags=0):
        self.assertEqual(self.feed(accent_code, flags=flags), [])
        self.assertEqual(self.feed(accent_code, False, flags=flags), [])

    def test_separate_dead_press_and_release_compose_each_reported_accent(self):
        for dead, flags, base, want in ((39, 0, 0, "á"), (39, 0, 14, "é"),
                                      (39, 0, 34, "í"), (39, 0, 31, "ó"), (39, 0, 32, "ú"),
                                      (39, 1 << 17, 32, "ü"), (50, 0, 0, "à")):
            with self.subTest(want=want):
                # The tap can report just the base after a pause, or an already composed char.
                for raw in (self.translations[base, 0], want):
                    self.accent(dead, flags)
                    self.assertEqual(self.feed(base, text=raw), [{"type": "text", "data": {"text": want}}])
                    self.assertEqual(self.feed(base, False, text="x"), [])

    def test_space_repeated_dead_key_and_unsupported_base_preserve_visible_text(self):
        self.accent()
        self.assertEqual(self.feed(49), [{"type": "text", "data": {"text": "´"}}])
        self.feed(49, False)
        self.accent()
        self.assertEqual(self.feed(39), [{"type": "text", "data": {"text": "´"}}])
        self.feed(39, False)
        self.accent()
        self.assertEqual(self.feed(7, text="x"), [{"type": "text", "data": {"text": "´x"}}])
        self.assertEqual(self.feed(7, repeat=True, text="x"), [{"type": "text", "data": {"text": "x"}}])
        self.assertEqual(self.feed(7, False), [])

    def test_shortcut_cancellation_and_local_or_layout_changes_clear_the_pending_accent(self):
        self.accent()
        self.translator.modifier_down.add(55)
        self.assertEqual(self.feed(14, text="e")[0]["data"]["key"], "e")
        self.feed(14, False)
        self.translator.modifier_down.clear()
        self.accent()
        self.feed(0, compose=False, text="a")
        self.feed(0, False, compose=False, text="a")
        self.assertEqual(self.feed(14, text="e")[0]["data"]["key"], "e")
        self.feed(14, False)
        self.accent()
        self.layout.install({})
        self.assertEqual(self.feed(14, text="e")[0]["data"]["key"], "e")

    def test_composed_text_survives_the_wire_and_home_filter_without_a_key_lookup(self):
        self.accent()
        message = self.feed(14, text="e")[0]
        message["data"]["seq"] = 1
        read = protocol.read_input(protocol.parse_message(protocol.dumps_message(message)))
        self.assertEqual(read["text"], "é")
        cls = load_methods("mac_app/bridge.py", "KVMController", ["_after_home_presses"], {"protocol": protocol})
        controller = cls()
        controller._home_presses = set()
        controller.redirecting = False
        controller.keyboard_redirecting = False
        self.assertEqual(controller._after_home_presses([message]), [])
        controller.redirecting = True
        controller.keyboard_redirecting = True
        self.assertEqual(controller._after_home_presses([message]), [message])

    def test_option_pressed_during_an_ordinary_hold_cannot_swallow_its_release(self):
        self.assertEqual(self.feed(14, text="e")[0]["data"]["key"], "e")
        self.translations[14, 8] = capture_types.DeadKey("´")
        self.layout.install({39: None, 50: None}, self.translations)
        self.assertEqual(self.feed(14, repeat=True, flags=1 << 19)[0]["data"]["key"], "e")
        self.assertEqual(self.feed(14, False, flags=1 << 19)[0]["type"], "keyup")
        self.assertEqual(self.translator.printable_down, {})

    def test_ctrl_during_composed_hold_turns_repeats_into_balanced_shortcuts(self):
        self.accent()
        self.feed(14, text="e")
        self.translator.modifier_down.add(59)
        self.assertEqual(self.feed(14, repeat=True, text="e"),
                         [{"type": "keydown", "data": {"key": "e", "us": "e"}}])
        self.assertEqual(self.feed(14, False, text="e"),
                         [{"type": "keyup", "data": {"key": "e", "us": "e"}}])
        self.assertEqual(self.translator.printable_down, {})

    @unittest.skipUnless(sys.platform == "darwin", "reads installed macOS layouts without selecting them")
    def test_native_spanish_and_german_dead_key_tables_compose_without_mac_dead_state(self):
        carbon = self.layout._Carbon()
        lib, core = carbon.carbon, carbon.core
        lib.TISCreateInputSourceList.restype = ctypes.c_void_p
        lib.TISCreateInputSourceList.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        core.CFArrayGetCount.restype = ctypes.c_long
        core.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        core.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        core.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        core.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        id_key = ctypes.c_void_p.in_dll(lib, "kTISPropertyInputSourceID").value
        sources = lib.TISCreateInputSourceList(None, True)
        found = set()
        try:
            for index in range(core.CFArrayGetCount(sources)):
                source = core.CFArrayGetValueAtIndex(sources, index)
                name_ref = lib.TISGetInputSourceProperty(source, id_key)
                name = ctypes.create_string_buffer(256)
                if not name_ref or not core.CFStringGetCString(name_ref, name, len(name), 0x08000100):
                    continue
                source_id = name.value.decode()
                if source_id not in ("com.apple.keylayout.Spanish-ISO", "com.apple.keylayout.Spanish",
                                      "com.apple.keylayout.German"):
                    continue
                translations = carbon.layout_translations(source)
                self.layout.install(carbon.layout_chars(source), translations)
                accent = next(code for (code, mods), value in translations.items()
                              if mods == 0 and isinstance(value, capture_types.DeadKey) and value.character == "´")
                base = next(code for (code, mods), value in translations.items() if mods == 0 and value == "e")
                self.translator.dead_keys.reset()
                self.accent(accent)
                self.assertEqual(self.feed(base, text="e"), [{"type": "text", "data": {"text": "é"}}])
                self.feed(base, False)
                if isinstance(translations.get((accent, 4)), capture_types.DeadKey):
                    self.accent(accent, 1 << 16)
                    self.assertEqual(self.feed(base, text="E", flags=1 << 16),
                                     [{"type": "text", "data": {"text": "É"}}])
                    self.feed(base, False, flags=1 << 16)
                found.add(source_id)
        finally:
            core.CFRelease(sources)
        self.assertIn("com.apple.keylayout.Spanish-ISO", found)
        self.assertIn("com.apple.keylayout.German", found)

    def test_dead_key_table_composes_layout_entries_and_falls_back_without_a_table(self):
        self.layout.install({39: None, 50: None}, {
            (39, 0): capture_types.DeadKey("'", {"a": "á", "c": "ç", "s": "'s"}),
            (39, 2): capture_types.DeadKey('"', {"a": "ä", "t": '"t'}),
            (50, 0): capture_types.DeadKey("´"),
            (0, 0): "a", (8, 0): "c", (1, 0): "s", (17, 0): "t", (7, 0): "x", (49, 0): " ",
        })
        for dead, flags, base, text, want in (
            (39, 0, 0, "a", "á"),
            (39, 0, 8, "c", "ç"),
            (39, 0, 1, "s", "'s"),
            (39, 0, 7, "x", "'x"),
            (39, 1 << 17, 0, "a", "ä"),
            (39, 1 << 17, 17, "t", '"t'),
            (50, 0, 0, "a", "á"),
            (50, 0, 7, "x", "´x"),
        ):
            with self.subTest(dead=dead, flags=flags, base=text):
                self.accent(dead, flags)
                self.assertEqual(self.feed(base, text=text), [{"type": "text", "data": {"text": want}}])
                self.feed(base, False, text=text)
        self.accent(39)
        self.assertEqual(self.feed(49), [{"type": "text", "data": {"text": "'"}}])
        self.feed(49, False)

    def test_layout_results_override_unicode_composition_and_preserve_spacing_fallbacks(self):
        compositions = {"a": "á", "c": "ç", "n": "'n", "s": "'s", "z": "'z"}
        bases = ((0, "a"), (8, "c"), (45, "n"), (1, "s"), (6, "z"), (7, "x"))
        results = {(code, 0): compositions[base] for code, base in bases if base in compositions}
        translations = {(39, 0): capture_types.DeadKey("'", compositions=results)}
        translations.update({(code, 0): base for code, base in bases})
        self.layout.install({39: None}, translations)
        for code, base in bases:
            with self.subTest(base=base):
                self.accent()
                self.assertEqual(self.feed(code, text=base),
                                 [{"type": "text", "data": {"text": compositions.get(base, "'" + base)}}])
                self.feed(code, False)

    def test_layout_results_distinguish_same_base_from_different_keys_and_modifiers(self):
        translations = {(39, 0): capture_types.DeadKey("'", compositions={
            (8, 0): "ç", (8, 4): "Ç", (9, 0): "'c", (8, 14): "'c"}),
            (8, 0): "c", (8, 4): "C", (9, 0): "c", (8, 14): "c"}
        self.layout.install({39: None}, translations)
        for code, flags, expected in ((8, 0, "ç"), (8, 1 << 16, "Ç"), (9, 0, "'c"), (8, 11 << 16, "'c")):
            with self.subTest(code=code, flags=flags):
                self.accent()
                self.assertEqual(self.feed(code, text="c", flags=flags),
                                 [{"type": "text", "data": {"text": expected}}])
                self.feed(code, False, flags=flags)

    def test_carbon_reads_each_ordinary_key_and_modifier_once_per_dead_state(self):
        carbon = self.layout._Carbon.__new__(self.layout._Carbon)
        carbon.layout_data_key = 1
        carbon.carbon = SimpleNamespace(TISGetInputSourceProperty=lambda *_: 1, LMGetKbdType=lambda: 0)
        carbon.core = SimpleNamespace(CFDataGetBytePtr=lambda _: 1)
        calls = []
        ordinary = {(0, 0): "a", (0, 2): "A", (8, 0): "c", (8, 4): "C", (8, 14): "c", (45, 0): "n", (49, 0): " "}
        expected = {(0, 0): "á", (0, 2): "Á", (8, 0): "ç", (8, 4): "Ç", (8, 14): "'c", (45, 0): "'n", (49, 0): "'"}

        def translate(_layout, code, _kbd_type, options, modifiers=0, dead_state=0):
            if dead_state:
                calls.append((dead_state, code, modifiers))
                return expected.get((code, modifiers), ""), 0
            if code in (39, 50) and modifiers == 0:
                return ("'", 0) if options else ("", 7)
            return ordinary.get((code, modifiers), ""), 0

        carbon.translate = translate
        translations = carbon.layout_translations(None)
        self.assertEqual(translations[39, 0].compositions, expected)
        self.assertIs(translations[39, 0].compositions, translations[50, 0].compositions)
        self.assertEqual(calls.count((7, 0, 0)), 1)
        self.assertEqual(set(calls), {(7, code, modifiers) for code, modifiers in ordinary})

    def test_layout_translations_builds_dead_key_table_after_ordinary_keys_and_skips_chained_keys(self):
        carbon = self.layout._Carbon.__new__(self.layout._Carbon)
        carbon.layout_data_key = 1
        carbon.carbon = SimpleNamespace(TISGetInputSourceProperty=lambda _source, _key: 1, LMGetKbdType=lambda: 0)
        carbon.core = SimpleNamespace(CFDataGetBytePtr=lambda data: data)
        dead_code, a_code, c_code, s_code, chained_code = self.layout.LAYOUT_KEY_CODES[:5]
        ordinary = {a_code: ("a", 0), c_code: ("c", 0), s_code: ("s", 0), chained_code: ("x", 0)}
        composed = {a_code: ("á", 0), c_code: ("ç", 0), s_code: ("'s", 0), chained_code: ("", 17)}

        def translate(_layout, code, _kbd_type, options, modifiers=0, dead_state=0):
            if modifiers != 0:
                return "", 0
            if dead_state:
                return composed.get(code, ("", 0))
            if code == dead_code:
                return ("'", 0) if options == self.layout._K_UC_KEY_TRANSLATE_NO_DEAD_KEYS else ("", 1)
            return ordinary.get(code, ("", 0))

        carbon.translate = translate
        translations = carbon.layout_translations(1)
        dead = translations[dead_code, 0]
        self.assertEqual(dead.character, "'")
        self.assertEqual(dead.compositions, {(a_code, 0): "á", (c_code, 0): "ç", (s_code, 0): "'s"})

    @unittest.skipUnless(sys.platform == "darwin", "reads installed macOS layouts without selecting them")
    def test_us_international_dead_key_table_composes_despite_ascii_spacing(self):
        carbon = self.layout._Carbon()
        lib, core = carbon.carbon, carbon.core
        lib.TISCreateInputSourceList.restype = ctypes.c_void_p
        lib.TISCreateInputSourceList.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        core.CFArrayGetCount.restype = ctypes.c_long
        core.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        core.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        core.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        core.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        id_key = ctypes.c_void_p.in_dll(lib, "kTISPropertyInputSourceID").value
        sources = lib.TISCreateInputSourceList(None, True)
        found = False
        try:
            for index in range(core.CFArrayGetCount(sources)):
                source = core.CFArrayGetValueAtIndex(sources, index)
                name_ref = lib.TISGetInputSourceProperty(source, id_key)
                name = ctypes.create_string_buffer(256)
                if not name_ref or not core.CFStringGetCString(name_ref, name, len(name), 0x08000100):
                    continue
                if name.value.decode() != "com.apple.keylayout.USInternational-PC":
                    continue
                translations = carbon.layout_translations(source)
                self.layout.install(carbon.layout_chars(source), translations)
                acute = next(code for (code, mods), value in translations.items()
                             if mods == 0 and isinstance(value, capture_types.DeadKey) and value.character == "'")
                grave = next(code for (code, mods), value in translations.items()
                             if mods == 0 and isinstance(value, capture_types.DeadKey) and value.character == "`")
                for key, dead_flags, base_flags, ch, want in (
                    (acute, 0, 0, "a", "á"), (acute, 0, 0, "c", "ç"), (acute, 1 << 16, 1 << 16, "c", "Ç"),
                    (acute, 0, 1 << 16, "c", "Ç"), (acute, 0, 0, "n", "'n"), (acute, 0, 0, "s", "'s"),
                    (acute, 0, 0, "z", "'z"), (acute, 1 << 17, 0, "t", '"t'),
                    # GitHub #54's own cases: Shift+' a is ä, ` a is à and Shift+` a is ã.
                    (acute, 1 << 17, 0, "a", "ä"), (grave, 0, 0, "a", "à"), (grave, 1 << 17, 0, "a", "ã"),
                ):
                    base = next(code for (code, mods), value in translations.items() if mods == 0 and value == ch)
                    self.translator.dead_keys.reset()
                    self.accent(key, dead_flags)
                    self.assertEqual(self.feed(base, text=ch, flags=base_flags),
                                     [{"type": "text", "data": {"text": want}}], (ch, dead_flags, base_flags))
                    self.feed(base, False, flags=base_flags)
                found = True
        finally:
            core.CFRelease(sources)
        if not found:
            self.skipTest("US International is not installed")


if __name__ == "__main__":
    unittest.main()
