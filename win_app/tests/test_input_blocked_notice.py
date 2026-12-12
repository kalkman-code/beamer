import ctypes
import unittest
from unittest import mock

import desktop_win as desktop
import input_injector as injector


class BlockedInputNoticeTests(unittest.TestCase):
    def setUp(self):
        self.notice = mock.Mock()
        self.enterContext(mock.patch.object(injector, "on_problem", self.notice, create=True))
        self.enterContext(mock.patch.object(injector, "_problem_at", float("-inf"), create=True))
        self.enterContext(mock.patch.object(injector, "_problem_notified", {}, create=True))
        self.enterContext(mock.patch.object(injector, "_problem_logged", None, create=True))
        self.enterContext(mock.patch.object(injector, "foreground_class", return_value="SyntheticBlockedWindow"))
        self.enterContext(mock.patch.object(injector, "release_gameinput_foreground", return_value=False,
                                             create=True))
        self.enterContext(mock.patch.object(ctypes, "get_last_error", return_value=0, create=True))
        self.enterContext(mock.patch.object(ctypes, "set_last_error", create=True))
        self.enterContext(mock.patch.object(desktop, "_refused_under", [None]))

    def test_successful_cursor_placement_does_not_show_a_blocked_notice(self):
        native = mock.Mock()
        native.SetCursorPos.return_value = 1
        with mock.patch.object(desktop, "user32", native):
            desktop.set_cursor_position(100, 200)
        self.notice.assert_not_called()

    def test_refused_cursor_placement_shows_the_blocked_notice(self):
        native = mock.Mock()
        native.SetCursorPos.return_value = 0
        with mock.patch.object(desktop, "user32", native):
            desktop.set_cursor_position(100, 200)
        self.notice.assert_called_once()

    def test_refused_sendinput_shows_the_blocked_notice(self):
        native = mock.Mock()
        native.SendInput.return_value = 0
        with mock.patch.object(injector, "user32", native):
            with self.assertRaises(OSError):
                injector._send_input(injector._keybd_input(0x43, 0x2E, 0))
        self.notice.assert_called_once()
