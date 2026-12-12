"""Native menu binding changes without creating or showing a window."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import kvm_bridge_app
from core.shortcut_customiser import application_defaults


class _MenuOwner(AppKit.NSObject):
    pass


def menu_commands(menu):
    result = {}
    for item in menu.itemArray():
        if item.hasSubmenu():
            result.update(menu_commands(item.submenu()))
        elif item.action():
            result[(str(item.action()), item.tag())] = item
    return result


class ApplicationShortcutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.old_menu = AppKit.NSApp.mainMenu()
        self.old_windows_menu = AppKit.NSApp.windowsMenu()
        self.owner = _MenuOwner.alloc().init()
        self.owner.controller = SimpleNamespace(cfg=SimpleNamespace(application_shortcuts={}))

    def tearDown(self):
        AppKit.NSApp.setMainMenu_(self.old_menu)
        AppKit.NSApp.setWindowsMenu_(self.old_windows_menu)

    def build(self, overrides):
        self.owner.controller.cfg.application_shortcuts = overrides
        kvm_bridge_app.install_main_menu(self.owner)
        return menu_commands(AppKit.NSApp.mainMenu())

    def test_menu_override_disable_and_reset_apply_immediately(self):
        items = self.build({"quit": "ctrl+alt+k", "close": "", "page:features": "ctrl+shift+f9"})
        quit_item = items[("quitApp:", 0)]
        self.assertEqual(quit_item.keyEquivalent(), "k")
        self.assertEqual(quit_item.keyEquivalentModifierMask(),
                         AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption)
        self.assertEqual(items[("performClose:", 0)].keyEquivalent(), "")
        features_index = kvm_bridge_app.pages.KEYS.index("features")
        page_item = items[("showPage:", features_index)]
        self.assertEqual(page_item.keyEquivalent(), AppKit.NSF9FunctionKey)
        self.assertEqual(page_item.keyEquivalentModifierMask(),
                         AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagShift)
        defaults = self.build({})
        self.assertEqual(defaults[("quitApp:", 0)].keyEquivalent(), "q")
        self.assertEqual(defaults[("quitApp:", 0)].keyEquivalentModifierMask(),
                         AppKit.NSEventModifierFlagCommand)
        self.assertEqual(defaults[("performClose:", 0)].keyEquivalent(), "w")
        # Overview changes sidebar positions; the existing Features shortcut stays Command-2.
        self.assertEqual(defaults[("showPage:", features_index)].keyEquivalent(), "2")

    def test_typing_navigation_and_function_keys_have_native_equivalents(self):
        for key, native in (("plus", "+"), ("space", " "), ("backspace", "\x7f"),
                            ("delete", AppKit.NSDeleteFunctionKey), ("left", AppKit.NSLeftArrowFunctionKey),
                            ("f12", AppKit.NSF12FunctionKey)):
            with self.subTest(key=key):
                item = self.build({"quit": "cmd+" + key})[("quitApp:", 0)]
                self.assertEqual(item.keyEquivalent(), native)

    def test_phone_has_no_keyboard_binding_and_page_indices_stay_unchanged(self):
        items = self.build({})
        page_items = {index: item for (action, index), item in items.items() if action == "showPage:"}
        for index, page in enumerate(kvm_bridge_app.pages.PAGES):
            expected = application_defaults("mac").get("page:" + page[0], "").split("+")[-1]
            self.assertEqual(page_items[index].keyEquivalent(), expected)


if __name__ == "__main__":
    unittest.main()
