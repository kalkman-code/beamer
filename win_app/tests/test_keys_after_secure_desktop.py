
import ctypes
import unittest
from unittest.mock import Mock, patch

import capture_win
import desktop_win
from links_rig import B, Rig
from core import protocol
from core.tests.test_windows_accent_releases import HookData

WIN, L, CTRL, ALT, C_KEY, TWO = (0x5B, 0x5B), (0x4C, 0x26), (0xA2, 0x1D), (0xA4, 0x38), (0x43, 0x2E), (0x32, 0x03)
LETTERS = {0x4C: "l", 0x43: "c", 0x32: "2"}


class SecureDesktopTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(cursor=(0, 500))
        self.sender = self.rig.sender
        self.held = set()
        self.default_desktop = True
        user32 = Mock()
        user32.CallNextHookEx.return_value = 99
        user32.GetCursorPos.return_value = 0
        user32.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk in self.held else 0
        self.hooks = capture_win.Hooks(self.hook_key, Mock(), Mock())
        for change in (
            patch.object(capture_win, "user32", user32),
            patch.object(capture_win, "POINT", ctypes.c_long * 2, create=True),
            patch.object(capture_win, "KBDLLHOOKSTRUCT", HookData, create=True),
            patch.object(capture_win, "_to_unicode", lambda vk, _scan, _state: LETTERS.get(vk)),
            patch.object(desktop_win, "_on_default_desktop", lambda: self.default_desktop),
        ):
            self.enterContext(change)

    def hook_key(self, name, down, vk, us):
        return self.sender.handle_jump_key(name, down, vk) or self.sender.on_key(name, down, vk, us)

    def key(self, key, down):
        data = HookData(*key, 0, 0, 0)
        return self.hooks._keyboard_proc(
            capture_win.HC_ACTION, capture_win.WM_KEYDOWN if down else capture_win.WM_KEYUP, ctypes.byref(data))

    def tap(self, key):
        self.key(key, True)
        self.key(key, False)

    def secure_desktop(self, still_held=()):
        for default in (False, True):
            self.default_desktop = default
            self.held = {vk for vk, _scan in still_held}
            self.hooks._window_proc(10, capture_win.WM_MODIFIER_RESYNC, 0, 0)

    def cross(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()

    def keys(self):
        return [(m["type"], m["data"]["key"]) for m in self.rig.sent(B)
                if m["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]

    def test_the_first_l_after_locking_with_win_l_is_typed_on_the_other_computer(self):
        self.key(WIN, True)
        self.key(L, True)
        self.secure_desktop()
        self.cross()
        self.tap(L)
        self.assertEqual(self.keys(), [("keydown", "l"), ("keyup", "l")])

    def test_the_first_copy_after_ctrl_alt_del_keeps_its_ctrl(self):
        self.key(CTRL, True)
        self.key(ALT, True)
        self.secure_desktop()
        self.cross()
        self.key(CTRL, True)
        self.tap(C_KEY)
        self.key(CTRL, False)
        ctrl = capture_win.key_name(*CTRL, self.hooks._state, None)
        self.assertEqual(self.keys(), [("keydown", ctrl), ("keydown", "c"), ("keyup", "c"), ("keyup", ctrl)])

    def test_a_plain_digit_after_ctrl_alt_del_does_not_jump(self):
        name = "+".join(sorted({"cmd", "alt"}, key=("alt", "shift", "cmd").index))
        self.rig.settings.data["peers"][0]["jump_key"] = name + "+2"
        self.sender.refresh()
        self.key(CTRL, True)
        self.key(ALT, True)
        self.secure_desktop()
        self.tap(TWO)
        self.assertFalse(self.sender.redirecting)

    def test_keys_the_other_computer_holds_are_let_go_there(self):
        self.cross()
        self.key(CTRL, True)
        self.secure_desktop()
        self.assertEqual([kind for kind, _key in self.keys()], ["keydown", "keyup"])

    def test_a_windows_key_let_go_on_the_lock_screen_is_not_tapped_on_the_other_computer(self):
        for platform in ("macos", "linux"):
            with self.subTest(platform=platform):
                self.sender.set_redirecting(False)
                self.sender._peers[B]["platform"] = platform
                self.cross()
                before = len(self.keys())
                with patch("sender.sys.platform", "win32"):
                    self.key(WIN, True)
                    self.assertIsNotNone(self.sender._pending_windows_key)
                    self.secure_desktop()
                    self.assertEqual(self.keys()[before:], [])
                    self.assertIsNone(self.sender._pending_windows_key)
                    self.tap(WIN)
                    self.assertEqual([kind for kind, _key in self.keys()[before:]], ["keydown", "keyup"])

    def test_a_key_pressed_here_before_the_visit_is_not_let_go_on_the_other_computer(self):
        self.key(C_KEY, True)
        self.cross()
        self.secure_desktop()
        self.assertEqual(self.keys(), [])

    def test_a_key_still_held_on_return_stays_held(self):
        self.key(CTRL, True)
        self.secure_desktop(still_held=(CTRL,))
        self.assertIn(CTRL[0], self.sender._keys_down)
        self.key(CTRL, False)
        self.assertNotIn(CTRL[0], self.sender._keys_down)


if __name__ == "__main__":
    unittest.main()
