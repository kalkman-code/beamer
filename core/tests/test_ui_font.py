import unittest

from core import ui_font


class UiFontTests(unittest.TestCase):
    def test_constants_and_normalise_valid_choices(self):
        self.assertEqual(ui_font.SETTING, "ui_font")
        self.assertEqual(ui_font.CHOICES, ("default", "system", "readable"))
        for choice in ui_font.CHOICES:
            self.assertEqual(ui_font.normalise(choice), choice)
            self.assertEqual(ui_font.normalise(f"  {choice.upper()}  "), choice)

    def test_normalise_falls_back_to_default_on_unknown_or_invalid_values(self):
        for bad in (None, True, False, 0, 1.5, {}, [], "", "   ", "vernier", "comic sans", "custom"):
            with self.subTest(value=bad):
                self.assertEqual(ui_font.normalise(bad), "default")

    def test_platform_family_mapping_without_available_filter(self):
        self.assertEqual(ui_font.resolve("default", platform="win32"), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(ui_font.resolve("default", platform="darwin"), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(ui_font.resolve("default", platform="linux"), ("Hanken Grotesk", "B612 Mono"))

        self.assertEqual(ui_font.resolve("system", platform="win32"), ("Segoe UI", "Consolas"))
        self.assertEqual(ui_font.resolve("system", platform="darwin"), ("SF Pro Text", "SF Mono"))
        self.assertEqual(ui_font.resolve("system", platform="linux"), ("Sans Serif", "Monospace"))

        self.assertEqual(ui_font.resolve("readable", platform="win32"), ("Verdana", "Consolas"))
        self.assertEqual(ui_font.resolve("readable", platform="darwin"), ("Verdana", "Menlo"))
        self.assertEqual(ui_font.resolve("readable", platform="linux"), ("DejaVu Sans", "DejaVu Sans Mono"))

    def test_unknown_choice_resolves_as_default(self):
        self.assertEqual(
            ui_font.resolve("unknown-key", platform="win32"),
            ui_font.resolve("default", platform="win32"),
        )

    def test_available_family_fallback_when_bundled_fonts_missing(self):
        self.assertEqual(
            ui_font.resolve("default", platform="win32", available={"Segoe UI", "Consolas"}),
            ("Segoe UI", "Consolas"),
        )
        self.assertEqual(
            ui_font.resolve("default", platform="darwin", available={"Helvetica Neue", "Menlo"}),
            ("SF Pro Text", "SF Mono"),
        )
        self.assertEqual(
            ui_font.resolve("default", platform="linux", available={"DejaVu Sans", "DejaVu Sans Mono"}),
            ("DejaVu Sans", "DejaVu Sans Mono"),
        )

    def test_available_family_prefers_bundled_for_default_and_system_for_system(self):
        win_all = {"Hanken Grotesk", "B612 Mono", "Segoe UI", "Consolas", "Verdana"}
        self.assertEqual(ui_font.resolve("default", platform="win32", available=win_all), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(ui_font.resolve("system", platform="win32", available=win_all), ("Segoe UI", "Consolas"))
        self.assertEqual(ui_font.resolve("readable", platform="win32", available=win_all), ("Verdana", "Consolas"))

        mac_all = {"Hanken Grotesk", "B612 Mono", "Helvetica Neue", "Menlo", "Verdana"}
        self.assertEqual(ui_font.resolve("default", platform="darwin", available=mac_all), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(ui_font.resolve("system", platform="darwin", available=mac_all), ("SF Pro Text", "SF Mono"))
        self.assertEqual(ui_font.resolve("readable", platform="darwin", available=mac_all), ("Verdana", "Menlo"))

    def test_linux_system_font_override_from_desktop_environment(self):
        available = {"Hanken Grotesk", "B612 Mono", "Ubuntu", "Ubuntu Mono", "DejaVu Sans", "DejaVu Sans Mono"}
        self.assertEqual(
            ui_font.resolve(
                "system",
                platform="linux",
                available=available,
                system_sans="Ubuntu",
                system_mono="Ubuntu Mono",
            ),
            ("Ubuntu", "Ubuntu Mono"),
        )
        # Bundled font names must not hijack the system choice if passed back as system_sans.
        self.assertEqual(
            ui_font.resolve(
                "system",
                platform="linux",
                available=available,
                system_sans="Hanken Grotesk",
                system_mono="B612 Mono",
            ),
            ("Ubuntu", "Ubuntu Mono"),
        )
        # Minimal container with only bundled fonts still resolves to generic system aliases.
        self.assertEqual(
            ui_font.resolve("system", platform="linux", available={"Hanken Grotesk", "B612 Mono"}),
            ("Sans Serif", "Monospace"),
        )

    def test_cleartype_weight_mapping(self):
        self.assertEqual(ui_font.cleartype_weight(300), 400)
        self.assertEqual(ui_font.cleartype_weight(400), 400)
        self.assertEqual(ui_font.cleartype_weight(500), 500)
        self.assertEqual(ui_font.cleartype_weight(550), 600)
        self.assertEqual(ui_font.cleartype_weight(600), 600)
        self.assertEqual(ui_font.cleartype_weight(650), 700)
        self.assertEqual(ui_font.cleartype_weight(700), 700)
        self.assertEqual(ui_font.cleartype_weight(900), 700)
        for bad in (None, True, "600"):
            self.assertEqual(ui_font.cleartype_weight(bad), 400)

    def test_windows_script_fallback_chain_for_bundled_sans_keeps_latin_resolution(self):
        expected = ("Segoe UI", "Microsoft YaHei UI", "Yu Gothic UI", "Malgun Gothic")
        self.assertEqual(ui_font.WINDOWS_SANS_FALLBACKS, expected)
        self.assertEqual(ui_font.sans_fallbacks("Hanken Grotesk", platform="win32"), expected)
        self.assertEqual(ui_font.sans_fallbacks("hanken grotesk", platform="win32"), expected)
        self.assertEqual(
            ui_font.family_chain("Hanken Grotesk", platform="win32"),
            ("Hanken Grotesk", *expected),
        )
        # Non-Windows platforms, non-bundled Windows choices and monospace stay single-family.
        self.assertEqual(ui_font.sans_fallbacks("Hanken Grotesk", platform="darwin"), ())
        self.assertEqual(ui_font.sans_fallbacks("Hanken Grotesk", platform="linux"), ())
        self.assertEqual(ui_font.sans_fallbacks("Segoe UI", platform="win32"), ())
        self.assertEqual(ui_font.sans_fallbacks("Verdana", platform="win32"), ())
        self.assertEqual(ui_font.family_chain("Hanken Grotesk", platform="darwin"), ("Hanken Grotesk",))
        self.assertEqual(ui_font.family_chain("Hanken Grotesk", platform="linux"), ("Hanken Grotesk",))
        self.assertEqual(ui_font.family_chain("Segoe UI", platform="win32"), ("Segoe UI",))
        self.assertEqual(ui_font.family_chain("B612 Mono", platform="win32", monospace=True), ("B612 Mono",))
        # Primary Latin resolution is unchanged whether bundled fonts are present or absent.
        self.assertEqual(
            ui_font.resolve("default", platform="win32", available={"Hanken Grotesk", "B612 Mono", *expected}),
            ("Hanken Grotesk", "B612 Mono"),
        )
        self.assertEqual(
            ui_font.resolve("default", platform="win32", available=set()),
            ("Segoe UI", "Consolas"),
        )
        for family in expected:
            self.assertTrue(ui_font.is_sans_family(family))

    def test_ui_font_is_excluded_from_shared_settings(self):
        from core import settings_sync

        for keys in settings_sync.GROUP_KEYS.values():
            self.assertNotIn(ui_font.SETTING, keys)


class MacThemeUiFontTests(unittest.TestCase):
    def _load_root_theme(self, available_families):
        import importlib.util
        import sys
        import types
        from pathlib import Path
        from unittest import mock

        class FakeFont:
            def __init__(self, family, size, weight_num, *, fixed_pitch=False):
                self._family = family
                self._size = float(size)
                self._weight = weight_num
                self._fixed = fixed_pitch

            def familyName(self):
                return self._family

            def pointSize(self):
                return self._size

            def isFixedPitch(self):
                return self._fixed

        class FakeFontManager:
            def __init__(self, families):
                self._families = list(families)

            def availableFontFamilies(self):
                return list(self._families)

            def fontWithFamily_traits_weight_size_(self, family, _traits, weight, size):
                if family not in self._families:
                    return None
                return FakeFont(family, size, weight, fixed_pitch=(family in ("B612 Mono", "Menlo")))

            def weightOfFont_(self, font_obj):
                return font_obj._weight

        manager = FakeFontManager(available_families)
        system_weights = {0.0: 5, 0.23: 6, 0.3: 8, 0.4: 9}

        class FakeNSFont:
            @staticmethod
            def systemFontOfSize_weight_(size, weight):
                return FakeFont(".AppleSystemUIFont", size, system_weights[weight], fixed_pitch=False)

            @staticmethod
            def monospacedSystemFontOfSize_weight_(size, weight):
                return FakeFont(".AppleSystemUIFontMonospaced", size, system_weights[weight], fixed_pitch=True)

        class FakeHashTable:
            def __init__(self):
                self._items = []

            def addObject_(self, item):
                self._items.append(item)

            def allObjects(self):
                return list(self._items)

        fake_appkit = types.ModuleType("AppKit")
        fake_appkit.NSFontWeightRegular = 0.0
        fake_appkit.NSFontWeightMedium = 0.23
        fake_appkit.NSFontWeightSemibold = 0.3
        fake_appkit.NSFontWeightBold = 0.4
        fake_appkit.NSFontManager = types.SimpleNamespace(sharedFontManager=lambda: manager)
        fake_appkit.NSFont = FakeNSFont
        fake_appkit.NSHashTable = types.SimpleNamespace(weakObjectsHashTable=FakeHashTable)
        fake_appkit.NSObject = object

        fake_objc = types.ModuleType("objc")
        fake_objc.pyobjc_id = id

        root = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("_test_root_theme", root / "theme.py")
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"AppKit": fake_appkit, "objc": fake_objc}):
            spec.loader.exec_module(module)
        return module, FakeFont

    def test_mac_theme_init_and_live_font_switching(self):
        mac_theme, FakeFont = self._load_root_theme(["Hanken Grotesk", "B612 Mono", "Verdana", "Menlo"])
        mac_theme.init_fonts()
        self.assertEqual((mac_theme.sans(), mac_theme.mono()), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(mac_theme.font(13, 550).familyName(), "Hanken Grotesk")
        self.assertEqual(mac_theme.font(13, 550)._weight, 8)
        self.assertEqual(mac_theme.font(13, 650)._weight, 9)

        class FakeView:
            def __init__(self, current_font=None, children=()):
                self._font = current_font
                self._children = list(children)
                self.needs_layout = False
                self.needs_display = False
                self.refreshed = 0

            def isHidden(self):
                return False

            def respondsToSelector_(self, name):
                # Objective-C selector names, as AppKit answers them (#82: "setFont_" never matched).
                return name in ("font", "setFont:") and self._font is not None

            def font(self):
                return self._font

            def setFont_(self, value):
                self._font = value

            def refresh_fonts(self):
                self.refreshed += 1

            def setNeedsLayout_(self, flag):
                self.needs_layout = bool(flag)

            def setNeedsDisplay_(self, flag):
                self.needs_display = bool(flag)

            def subviews(self):
                return list(self._children)

        title = FakeView(mac_theme.font(15, 600))
        code = FakeView(mac_theme.mono_font(13, 400))
        icon = FakeView(FakeFont("Zapf Dingbats", 14, 5))
        root = FakeView(None, children=(title, code, icon))

        self.assertTrue(mac_theme.apply_ui_font("system", view=root))
        self.assertEqual((mac_theme.sans(), mac_theme.mono()), ("SF Pro Text", "SF Mono"))
        self.assertEqual(title.font().familyName(), ".AppleSystemUIFont")
        self.assertEqual(title.font().pointSize(), 15.0)
        self.assertEqual(title.font()._weight, 8)
        self.assertEqual(code.font().familyName(), ".AppleSystemUIFontMonospaced")
        self.assertEqual(code.font().pointSize(), 13.0)
        self.assertEqual(icon.font().familyName(), "Zapf Dingbats")
        self.assertTrue(title.needs_layout and title.needs_display)
        self.assertEqual(root.refreshed, 1)

        self.assertTrue(mac_theme.apply_ui_font("readable", view=root))
        self.assertEqual((mac_theme.sans(), mac_theme.mono()), ("Verdana", "Menlo"))
        self.assertEqual(title.font().familyName(), "Verdana")
        self.assertEqual(code.font().familyName(), "Menlo")

        self.assertTrue(mac_theme.apply_ui_font("default", view=root))
        self.assertEqual((mac_theme.sans(), mac_theme.mono()), ("Hanken Grotesk", "B612 Mono"))
        self.assertEqual(title.font().familyName(), "Hanken Grotesk")
        self.assertEqual(code.font().familyName(), "B612 Mono")


if __name__ == "__main__":
    unittest.main()
