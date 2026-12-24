import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import blocked_input
import blocked_release
import input_injector
import kvm_bridge_win as kvm
from input_blocker import ForegroundBlocker


MENU = ForegroundBlocker(hwnd=10, pid=6804, window_class="TRAY", query_error=5, refuses_messages=True)
ADMIN = ForegroundBlocker(hwnd=11, pid=4120, window_class="TaskManagerWindow", elevated=True, integrity=0x3000)
OWN, APP, SHELL = 90, 50, 60


class FakeWindows:
    def __init__(self, *, menu=True, ends=True, activates=True, behind=APP):
        self.front, self.menu, self.ends, self.activates = MENU.hwnd, menu, ends, activates
        self.behind = behind
        self.visible, self.calls = {APP, SHELL}, []

    def create(self):
        self.calls.append("create")
        return OWN

    def destroy(self, hwnd):
        self.calls.append("destroy")
        if self.front == hwnd:
            self.front = MENU.hwnd

    def minimise(self, hwnd):
        self.calls.append("minimise")

    def restore(self, hwnd):
        self.calls.append("restore")
        if self.activates and not self.menu:
            self.front = hwnd

    def foreground(self):
        return self.front

    def set_foreground(self, hwnd):
        self.calls.append(("front", hwnd))
        if self.front != OWN:
            return False
        self.front = hwnd
        return True

    def shell(self):
        return SHELL

    def usable(self, hwnd):
        return hwnd in self.visible

    def menu_open(self):
        return self.menu

    def blink_desktop(self):
        self.calls.append("blink")
        if self.menu and self.ends:
            self.menu, self.front = False, self.behind


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.windows = FakeWindows()

    def _sleep(self, seconds):
        self.now += seconds

    def _release(self, previous=APP):
        return blocked_release.BlockRelease(
            blocks=lambda: self.windows.front == MENU.hwnd, previous=lambda: previous, windows=self.windows,
            clock=lambda: self.now, sleep=self._sleep)

    def test_an_open_menu_ends_and_the_window_used_before_is_back_in_front(self):
        self.assertTrue(self._release().release(MENU, "system"))
        self.assertFalse(self.windows.menu)
        self.assertEqual(self.windows.front, APP)
        self.assertEqual(self.windows.calls, ["blink"])

    def test_a_menu_with_no_app_behind_it_leaves_the_desktop_in_front(self):
        self.windows = FakeWindows(behind=0)
        self.assertTrue(self._release(0).release(MENU, "system"))
        self.assertEqual(self.windows.front, SHELL)

    def test_the_program_that_owned_the_menu_goes_behind_too(self):
        self.windows = FakeWindows(behind=MENU.hwnd)
        self.assertTrue(self._release().release(MENU, "system"))
        self.assertEqual(self.windows.front, APP)

    def test_a_normal_system_window_goes_behind_without_leaving_the_desktop(self):
        self.windows = FakeWindows(menu=False)
        self.assertTrue(self._release().release(MENU, "system"))
        self.assertEqual(self.windows.front, APP)
        self.assertEqual(self.windows.calls, ["create", "minimise", "restore", ("front", APP), "destroy"])

    def test_the_desktop_is_used_when_the_earlier_window_is_gone(self):
        for previous in (0, 77):
            with self.subTest(previous=previous):
                self.windows = FakeWindows(menu=False)
                self.assertTrue(self._release(previous).release(MENU, "system"))
                self.assertEqual(self.windows.front, SHELL)

    def test_a_menu_that_stays_open_is_reported_as_blocked_and_leaves_nothing_behind(self):
        for windows in (FakeWindows(ends=False), FakeWindows(menu=False, activates=False)):
            with self.subTest(menu=windows.menu):
                self.windows, started = windows, self.now
                self.assertFalse(self._release().release(MENU, "system"))
                self.assertEqual(windows.calls[-1], "destroy")
                self.assertLess(self.now - started, 0.6)

    def test_administrator_windows_are_left_alone(self):
        self.assertFalse(self._release().release(ADMIN, "admin"))
        self.assertEqual(self.windows.calls, [])

    def test_a_window_that_keeps_coming_back_is_given_up_for_a_while(self):
        release = self._release()
        for _ in range(blocked_release.REPEATS):
            self.windows.front, self.windows.menu = MENU.hwnd, True
            self.assertTrue(release.release(MENU, "system"))
        self.windows.front, self.windows.menu = MENU.hwnd, True
        self.assertFalse(release.release(MENU, "system"))
        self.now += blocked_release.REPEAT_SECONDS
        self.assertTrue(release.release(MENU, "system"))

    def test_a_windows_failure_is_not_a_release(self):
        self.windows = FakeWindows(menu=False)
        self.windows.minimise = Mock(side_effect=OSError(5, "denied"))
        with self.assertLogs(blocked_release.LOGGER, level="ERROR"):
            self.assertFalse(self._release().release(MENU, "system"))
        self.assertEqual(self.windows.calls[-1], "destroy")


@unittest.skipUnless(sys.platform == "win32", "Windows API declarations")
class NativeTests(unittest.TestCase):
    def test_the_calls_are_declared_without_touching_a_window(self):
        windows = blocked_release.NativeWindows()
        self.assertFalse(windows.usable(0))
        self.assertEqual(blocked_release.ctypes.sizeof(blocked_release._GUITHREADINFO), 72)

    def _user(self, desktop="Default", back=(True,)):
        user = Mock()
        user.OpenInputDesktop.return_value, user.CreateDesktopW.return_value = 1, 2

        def name(handle, kind, buffer, size, needed):
            buffer.value = desktop
            return 1
        user.GetUserObjectInformationW.side_effect = name
        answers = list(back)
        user.SwitchDesktop.side_effect = lambda handle: True if handle == 2 else answers.pop(0)
        return user

    def test_the_switch_goes_there_and_straight_back_while_input_waits(self):
        windows, held = blocked_release.NativeWindows(), []
        user = windows._user = self._user(back=(False, True))
        create = user.CreateDesktopW
        create.side_effect = lambda *_: held.append(input_injector.desktop_gate.locked()) or 2
        windows.blink_desktop()
        self.assertEqual([call.args[0] for call in user.SwitchDesktop.call_args_list], [2, 1, 1])
        self.assertEqual([call.args[0] for call in user.CloseDesktop.call_args_list], [2, 1])
        self.assertTrue(create.call_args.args[0].startswith(input_injector.RELEASE_DESKTOP))
        self.assertEqual((held, input_injector.desktop_gate.locked()), ([True], False))

    def test_input_and_the_pointer_position_wait_for_the_switch_to_end(self):
        import desktop_win
        native = Mock()
        native.SendInput.return_value = native.SetCursorPos.return_value = native.GetCursorPos.return_value = 1
        calls = ((native.SendInput, lambda: input_injector._send_input(input_injector.INPUT())),
                 (native.SetCursorPos, lambda: desktop_win.set_cursor_position(1, 2)),
                 (native.GetCursorPos, desktop_win.cursor_position))
        with patch.object(input_injector, "user32", native), patch.object(desktop_win, "user32", native):
            for call, run in calls:
                worker = threading.Thread(target=run)
                with input_injector.desktop_gate:
                    worker.start()
                    worker.join(0.05)
                    call.assert_not_called()
                worker.join(2)
                call.assert_called_once()

    def test_the_lock_screen_is_never_left(self):
        windows = blocked_release.NativeWindows()
        user = windows._user = self._user(desktop="Winlogon")
        windows.blink_desktop()
        user.CreateDesktopW.assert_not_called()
        user.SwitchDesktop.assert_not_called()
        user.CloseDesktop.assert_called_once_with(1)

    def test_links_stay_up_during_the_switch_with_the_secure_service_running(self):
        import secure_desktop_win as secure
        for name, available in ((input_injector.RELEASE_DESKTOP + "1", True), ("Default", True),
                                ("Winlogon", False), (None, False)):
            with self.subTest(name=name), patch.object(secure, "_service_state", return_value=True), \
                    patch.object(secure, "input_desktop_name", return_value=name):
                self.assertIs(secure.normal_desktop_available(), available)


class BridgeTests(unittest.TestCase):
    def _window(self, released, owner=b"peer"):
        return SimpleNamespace(
            _closing=False, server=Mock(owner=owner), blocked_input=Mock(), _foreground_timer=Mock(),
            _foreground_watch=Mock(), _block_release=Mock(release=Mock(return_value=released)),
            _blocked_crossings=False)

    def _blocked(self, window, kind="system"):
        with patch.object(blocked_input, "still_blocking", return_value=True), \
                patch.object(kvm.platform_parts.injector, "notify_input_problem", create=True) as notify:
            kvm.WindowsApplication._on_input_blocked(window, MENU, kind)
        return notify

    def test_a_released_block_keeps_the_person_across_and_says_nothing(self):
        window = self._window(True)
        self._blocked(window).assert_not_called()
        window.blocked_input.blocked.assert_not_called()
        self.assertFalse(window._blocked_crossings)

    def test_a_block_that_stays_sends_the_person_home_and_says_why(self):
        window = self._window(False)
        self._blocked(window).assert_called_once_with(MENU)
        window.blocked_input.blocked.assert_called_once_with(MENU, "system")
        self.assertTrue(window._blocked_crossings)

    def test_nothing_is_released_when_nobody_is_across(self):
        window = self._window(True, owner=None)
        window.blocked_input.blocked.return_value = False
        self._blocked(window)
        window._block_release.release.assert_not_called()

    def test_a_refused_crossing_releases_the_block_and_reopens_the_edge(self):
        window = self._window(True)
        window._foreground_watch.check.return_value = (MENU, "system")
        kvm.WindowsApplication._on_crossing_blocked(window, b"peer")
        window.blocked_input.cleared.assert_called_once_with(window.server.input_unblocked.return_value)
        window.blocked_input.refused.assert_not_called()
        self.assertFalse(window._blocked_crossings)

    def test_a_refused_crossing_that_stays_blocked_is_told_why(self):
        window = self._window(False)
        window._foreground_watch.check.return_value = (MENU, "system")
        kvm.WindowsApplication._on_crossing_blocked(window, b"peer")
        window.blocked_input.refused.assert_called_once_with(b"peer", MENU, "system")
        window.blocked_input.cleared.assert_not_called()
        self.assertTrue(window._blocked_crossings)


class NoticeTests(unittest.TestCase):
    def test_the_pc_is_told_only_after_a_release_failed(self):
        notices, blocks = [], []
        with mock.patch.multiple(input_injector, on_problem=notices.append, _problem_at=float("-inf"),
                                 on_blocked=lambda *found: blocks.append(found),
                                 _problem_logged=None, _problem_notified={}, is_elevated=lambda: False):
            input_injector.report_input_problem(MENU)
            self.assertEqual((notices, blocks), ([], [(MENU, "system")]))
            input_injector.notify_input_problem(MENU)
            input_injector.notify_input_problem(MENU)
        self.assertEqual(notices, [MENU.message()])

    def test_the_watch_remembers_the_last_ordinary_window(self):
        front = [ForegroundBlocker(hwnd=APP, pid=1, window_class="Notepad", elevated=False, integrity=0x2000)]
        watch = blocked_input.ForegroundWatch(foreground_hwnd=lambda: front[0].hwnd,
                                              read_blocker=lambda: front[0], elevated=lambda: False)
        self.assertIsNone(watch.check())
        front[0] = MENU
        self.assertEqual(watch.check(), (MENU, "system"))
        self.assertEqual(watch.ordinary, APP)
        watch.reset()
        self.assertEqual(watch.ordinary, 0)


if __name__ == "__main__":
    unittest.main()
