import ctypes as c
import importlib
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

from core import secure_approval as approval

with patch.object(c, "WinDLL", side_effect=lambda *args, **kwargs: Mock(), create=True), \
        patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True):
    window = importlib.import_module("secure_approval_win")


COMPARING = approval.View(approval.COMPARE, "4031782", "synthetic")


class ApprovalWindowTests(unittest.TestCase):
    def setUp(self):
        self.side = Mock()
        self.side.view.return_value = COMPARING
        self.user = self.enterContext(patch.object(window, "u32", MagicMock()))
        self.dialog = window.Dialog(self.side, "Studio Mac")
        self.dialog.text = self.dialog.digits = self.dialog.leave = 1
        self.dialog.match = self.dialog.window = 2
        self.dialog.refresh()

    def origin(self, value):
        def answer(pointer):
            pointer._obj.originId = value
            return 1

        self.user.GetCurrentInputMessageSource.side_effect = answer

    def test_the_corner_cross_and_alt_f4_do_the_same_as_cancel(self):
        for leave in (lambda: self.dialog._message(2, window._WM_CLOSE, 0, 0),
                      lambda: self.dialog._message(2, window._WM_COMMAND, window._CANCEL, 0)):
            self.side.reset_mock()
            self.user.DestroyWindow.reset_mock()
            self.dialog.window, self.dialog.by_hand = 2, True
            self.assertEqual(leave(), 0)
            self.side.cancel.assert_called_once()
            self.side.approve.assert_not_called()
            self.user.DestroyWindow.assert_called_once()
            self.assertIsNone(self.dialog.window)
        self.dialog.window, self.dialog.by_hand = 2, False
        self.dialog._message(2, window._WM_CLOSE, 0, 0)
        self.assertIsNone(self.dialog.window)
        for origin in (0, 1):
            self.origin(origin)
            self.assertTrue(window.allowed(0x00A1))

    def test_only_a_real_key_or_mouse_button_can_answer(self):
        self.origin(2)
        for message in (0x0100, 0x0104, 0x0201, 0x0202, 0x0246, 0x00A1, 0x00A2):
            self.assertFalse(self.dialog.handle(message, window.allowed(message)))
        self.dialog.press(window._MATCH)
        self.dialog.press(window._CANCEL)
        self.assertTrue(self.dialog.handle(window._WM_COMMAND, window.allowed(window._WM_COMMAND)))
        self.dialog.press(window._MATCH)
        self.side.approve.assert_not_called()
        self.side.cancel.assert_not_called()
        self.origin(1)
        self.assertTrue(self.dialog.handle(0x0202, window.allowed(0x0202)))
        self.dialog.press(window._MATCH)
        self.side.approve.assert_called_once_with(COMPARING)

    def test_windows_must_say_the_input_came_from_hardware(self):
        self.assertTrue(window.from_hardware(1))
        for origin in (0, 2, 4):
            self.assertFalse(window.from_hardware(origin))
        self.user.GetCurrentInputMessageSource.return_value = 0
        self.assertFalse(window.from_hardware())

    def test_the_digits_shown_are_the_ones_approved(self):
        self.side.view.return_value = approval.View(approval.COMPARE, "0000000", "another")
        self.dialog.by_hand = True
        self.dialog.press(window._MATCH)
        self.side.approve.assert_called_once_with(COMPARING)

    def test_nothing_can_be_approved_before_or_after_the_comparison(self):
        for view in (approval.View(approval.WAITING), approval.View(approval.CONFIRMED, "4031782", "synthetic"),
                     approval.View(approval.DONE), approval.View(approval.FAILED, reason=approval.EXPIRED)):
            self.side.view.return_value = view
            self.dialog.refresh()
            self.dialog.by_hand = True
            self.dialog.press(window._MATCH)
            self.assertEqual(self.user.EnableWindow.call_args.args[1], False)
        self.side.approve.assert_not_called()

    def test_a_finished_screen_closes_itself(self):
        self.side.view.return_value = approval.View(approval.DONE)
        self.dialog.refresh()
        self.dialog.refresh()
        self.assertIsNotNone(self.dialog.window)
        self.dialog.ended_at -= window.END_SECONDS
        self.dialog.refresh()
        self.assertIsNone(self.dialog.window)
        self.user.DestroyWindow.assert_called_once()

    def test_leaving_the_private_desktop_cancels(self):
        def message(pointer, *_):
            pointer._obj.message = window._WM_TIMER
            return 1

        self.user.GetMessageW.side_effect = message
        self.dialog.loop(lambda: False)
        self.side.cancel.assert_called_once()
        self.assertIsNone(self.dialog.window)

    def test_the_desktop_admits_only_the_system_and_administrators(self):
        self.assertEqual(window.DESKTOP_SDDL, "D:P(A;;GA;;;SY)(A;;GA;;;BA)")
        with patch.object(window, "_own_desktop", side_effect=OSError("synthetic")), \
                patch.object(window, "Dialog") as dialog:
            with self.assertRaises(OSError):
                window.show(self.side, "Studio Mac")
            dialog.assert_not_called()
        self.side.cancel.assert_called_once()
        self.user.CloseDesktop.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "Windows desktops")
    def test_a_program_running_as_the_user_cannot_open_the_desktop(self):
        import subprocess
        probe = """
import ctypes as c, sys, uuid
sys.path[:0] = ['win_app', '.']
import secure_approval_win as window
if window.a32 and c.windll.shell32.IsUserAnAdmin():
    print('administrator'); raise SystemExit
name = 'BeamerApprovalTest-' + uuid.uuid4().hex
handle = window._own_desktop(name)
for access in (0x0002, 0x0008, 0x0080, 0x0100, 0x20000):
    opened = window.u32.OpenDesktopW(name, 0, False, access)
    print('opened' if opened else 'refused')
window.u32.CloseDesktop(handle)
"""
        root = window.__file__.rsplit("win_app", 1)[0]
        result = subprocess.run([sys.executable, "-B", "-c", probe], cwd=root, capture_output=True, text=True, timeout=60)
        self.assertIn(result.stdout.split(), (["administrator"], ["refused"] * 5), result.stderr)


    @unittest.skipUnless(sys.platform == "win32", "Windows desktops")
    def test_closing_the_real_window_cancels(self):
        import subprocess
        probe = """
import sys, uuid
sys.path[:0] = ['win_app', '.']
from core import secure_approval as approval
import secure_approval_win as window
class Side:
    cancelled = 0
    def view(self): return approval.View(approval.COMPARE, '4031782', 'synthetic')
    def cancel(self): self.cancelled += 1
own = window._own_desktop('BeamerApprovalTest-' + uuid.uuid4().hex)
assert window.u32.SetThreadDesktop(own)
side = Side()
dialog = window.Dialog(side, 'Studio Mac')
dialog.build()
window.u32.PostMessageW(dialog.window, 0x0112, 0xF060, 0)
dialog.loop(lambda: True)
print(side.cancelled, dialog.window)
dialog.release()
"""
        root = window.__file__.rsplit("win_app", 1)[0]
        result = subprocess.run([sys.executable, "-B", "-c", probe], cwd=root, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.stdout.split(), ["1", "None"], result.stderr)


if __name__ == "__main__":
    unittest.main()
