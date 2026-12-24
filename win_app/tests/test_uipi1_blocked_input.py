"""A driven PC whose input Windows blocks sends its driver home and says why.

Use the observed NVIDIA tray menu identity (NVDisplay.Container.exe, system integrity 16384).
When it took the foreground, injected moves vanished, SetCursorPos was refused at crossings,
and neither computer explained what happened."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import blocked_input
import input_injector
from core import input_blocked, protocol
from input_blocker import ForegroundBlocker, GAMEINPUT_WINDOW_CLASS
from sender import LinkSender


MAC = bytes(range(1, 17))
NVIDIA_MENU = ForegroundBlocker(hwnd=0x40A2C, pid=6804, window_class="NotificationIconWindowClass",
                                process_name="NVDisplay.Container.exe", elevated=True, integrity=0x4000)
TASK_MANAGER = ForegroundBlocker(hwnd=0x5011E, pid=4120, window_class="TaskManagerWindow",
                                 process_name="Taskmgr.exe", elevated=True, integrity=0x3000)
# Minecraft holding its own cursor drops moves even when unelevated.
MINECRAFT = ForegroundBlocker(hwnd=0x7A3F0, pid=27064, window_class="SDL_app", process_name="javaw.exe",
                              elevated=False, integrity=0x2000)


class BlockingKindTests(unittest.TestCase):
    def test_system_window_blocks_even_an_elevated_beamer(self):
        self.assertEqual(NVIDIA_MENU.blocking(), "system")
        self.assertEqual(NVIDIA_MENU.blocking(receiver_elevated=True), "system")

    def test_administrator_window_blocks_only_an_unelevated_beamer(self):
        self.assertEqual(TASK_MANAGER.blocking(), "admin")
        self.assertIsNone(TASK_MANAGER.blocking(receiver_elevated=True))

    def test_a_window_that_refuses_messages_blocks_when_its_token_is_unreadable(self):
        unread = ForegroundBlocker(hwnd=5, window_class="TRAY", query_error=5, refuses_messages=True)
        self.assertEqual(unread.blocking(), "system")
        self.assertEqual(unread.blocking(receiver_elevated=True), "system")
        self.assertIn("is a system-level window", unread.message())
        for answer in (False, None):
            self.assertIsNone(ForegroundBlocker(hwnd=5, query_error=5, refuses_messages=answer).blocking())
        self.assertIsNone(ForegroundBlocker(hwnd=5, window_class=GAMEINPUT_WINDOW_CLASS, query_error=5,
                                            refuses_messages=True).blocking())

    def test_unproven_or_ordinary_foregrounds_never_count(self):
        for blocker in (MINECRAFT, ForegroundBlocker(), ForegroundBlocker(hwnd=5, query_error=5),
                        ForegroundBlocker(hwnd=5, window_class=GAMEINPUT_WINDOW_CLASS, integrity=0x4000)):
            with self.subTest(blocker=blocker):
                self.assertIsNone(blocker.blocking())


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.clock = [100.0]
        self.calls = []
        self.driver = MAC
        self.caps = {input_blocked.CAPABILITY}
        self.guard = blocked_input.BlockedInputGuard(
            driver=lambda: self.driver, caps_of=lambda peer: self.caps,
            send=lambda peer, message: self.calls.append(("send", peer, message)) or True,
            send_home=lambda: self.calls.append(("home",)) or True,
            admin_setting=lambda: True, app_title=lambda blocker: "NVIDIA Container",
            clock=lambda: self.clock[0])

    def test_nvidia_menu_tells_the_driver_why_then_sends_it_home(self):
        self.assertTrue(self.guard.blocked(NVIDIA_MENU, "system"))
        self.assertEqual([call[0] for call in self.calls], ["send", "home"])
        read = input_blocked.read(self.calls[0][2])
        self.assertEqual(self.calls[0][1], MAC)
        self.assertEqual(read, {"kind": "system", "app": "NVIDIA Container", "admin_setting": False})

    def test_a_refused_crossing_is_told_why_at_most_every_twenty_seconds(self):
        for _ in range(3):
            self.guard.refused(MAC, NVIDIA_MENU, "system")
        self.assertEqual([call[0] for call in self.calls], ["send"])
        self.assertEqual(input_blocked.read(self.calls[0][2])["app"], "NVIDIA Container")
        self.clock[0] += 20
        self.guard.refused(MAC, NVIDIA_MENU, "system")
        self.assertEqual([call[0] for call in self.calls], ["send", "send"])

    def test_the_end_of_a_block_tells_only_capable_drivers_and_rearms_the_send_home(self):
        self.guard.blocked(NVIDIA_MENU, "system")
        self.guard.cleared([MAC])
        self.assertTrue(input_blocked.is_clear(self.calls[-1][2]))
        self.assertTrue(self.guard.blocked(TASK_MANAGER, "admin"))
        count = len(self.calls)
        self.caps = set()
        self.guard.cleared([MAC])
        self.assertEqual(len(self.calls), count)

    def test_administrator_window_offers_the_setting(self):
        self.guard.blocked(TASK_MANAGER, "admin")
        self.assertTrue(input_blocked.read(self.calls[0][2])["admin_setting"])

    def test_broken_notification_still_returns_input(self):
        self.guard._send = mock.Mock(side_effect=OSError("link closing"))
        with self.assertLogs(blocked_input.LOGGER, level="ERROR"):
            self.assertTrue(self.guard.blocked(TASK_MANAGER, "admin"))
        self.assertEqual(self.calls, [("home",)])

    def test_nothing_happens_when_nobody_drives_this_pc(self):
        self.driver = None
        self.assertFalse(self.guard.blocked(NVIDIA_MENU, "system"))
        self.assertEqual(self.calls, [])

    def test_an_older_driver_still_gets_its_pointer_back(self):
        self.caps = {"clipboard"}
        self.assertTrue(self.guard.blocked(NVIDIA_MENU, "system"))
        self.assertEqual(self.calls, [("home",)])

    def test_moves_in_flight_send_home_once_and_each_bounce_is_told_at_most_every_twenty_seconds(self):
        for _ in range(30):
            self.guard.blocked(NVIDIA_MENU, "system")
        self.assertEqual([call[0] for call in self.calls], ["send", "home"])
        self.clock[0] += 5  # Crossed back while the menu is still open: home again, quietly.
        self.guard.blocked(NVIDIA_MENU, "system")
        self.assertEqual([call[0] for call in self.calls], ["send", "home", "home"])
        self.clock[0] += 15
        self.guard.blocked(NVIDIA_MENU, "system")
        self.assertEqual([call[0] for call in self.calls], ["send", "home", "home", "send", "home"])

    def test_a_refusal_while_home_is_throttled_does_not_use_up_the_notice(self):
        self.guard.blocked(NVIDIA_MENU, "system")
        self.clock[0] += 19.8
        self.guard.blocked(NVIDIA_MENU, "system")  # Home again, quietly.
        self.clock[0] += 0.3
        self.guard.blocked(NVIDIA_MENU, "system")  # A move still in flight: nothing at all.
        self.clock[0] += 5
        self.guard.blocked(NVIDIA_MENU, "system")  # The next bounce is told.
        self.assertEqual([call[0] for call in self.calls], ["send", "home", "home", "send", "home"])

    def test_a_late_signal_after_the_window_closed_is_dropped(self):
        explorer = ForegroundBlocker(hwnd=0xD0002E, pid=5120, window_class="CabinetWClass",
                                     process_name="explorer.exe", elevated=False, integrity=0x2000)
        self.assertTrue(blocked_input.still_blocking(NVIDIA_MENU, "system", current=NVIDIA_MENU, elevated=False))
        self.assertFalse(blocked_input.still_blocking(NVIDIA_MENU, "system", current=explorer, elevated=False))
        self.assertFalse(blocked_input.still_blocking(TASK_MANAGER, "admin", current=TASK_MANAGER, elevated=True))

    def test_unknown_kinds_are_ignored(self):
        self.assertFalse(self.guard.blocked(MINECRAFT, "unknown"))
        self.assertEqual(self.calls, [])

    def test_a_failing_app_title_still_names_the_process(self):
        self.guard._app_title = mock.Mock(side_effect=OSError(5, "denied"))
        self.guard.blocked(NVIDIA_MENU, "system")
        self.assertEqual(input_blocked.read(self.calls[0][2])["app"], "NVDisplay.Container")


class UnreadableForegroundTests(unittest.TestCase):
    def read(self, *, posted, error, registered=0xC123):
        import input_blocker
        user, kernel = mock.Mock(), mock.Mock()
        user.GetForegroundWindow.return_value = 0x99
        user.GetClassNameW.return_value = 0
        user.RegisterWindowMessageW.return_value = registered
        user.PostMessageW.return_value = posted

        def owner(_hwnd, pid):
            pid._obj.value = 4242
            return 1

        user.GetWindowThreadProcessId.side_effect = owner
        kernel.OpenProcess.return_value = None
        with mock.patch.object(input_blocker, "user32", user), \
                mock.patch.object(input_blocker, "kernel32", kernel), \
                mock.patch.object(input_blocker, "advapi32", mock.Mock()), \
                mock.patch.object(input_blocker.ctypes, "set_last_error", create=True), \
                mock.patch.object(input_blocker, "_last_error", return_value=error):
            return input_blocker.foreground_blocker(), user

    def test_access_denied_proves_the_block(self):
        blocker, user = self.read(posted=0, error=5)
        self.assertEqual(blocker.blocking(), "system")
        user.PostMessageW.assert_called_once_with(0x99, 0xC123, 0, 0)

    def test_a_delivered_message_or_another_error_does_not(self):
        self.assertIsNone(self.read(posted=1, error=5)[0].blocking())
        self.assertIsNone(self.read(posted=0, error=1400)[0].blocking())
        blocker, user = self.read(posted=0, error=5, registered=0)
        self.assertIsNone(blocker.blocking())
        user.PostMessageW.assert_not_called()


class ForegroundWatchTests(unittest.TestCase):
    """This PC drives the Mac; an elevated window takes the foreground and the hooks go quiet."""

    def setUp(self):
        self.hwnd = 0x10010
        self.current = ForegroundBlocker(hwnd=0x10010, pid=5120, window_class="CabinetWClass",
                                         process_name="explorer.exe", elevated=False, integrity=0x2000)
        self.reads = 0
        self.elevated = False

        def read():
            self.reads += 1
            return self.current

        self.watch = blocked_input.ForegroundWatch(foreground_hwnd=lambda: self.hwnd, read_blocker=read,
                                                   elevated=lambda: self.elevated)

    def test_ordinary_foreground_keeps_input_away_and_reads_its_token_once(self):
        for _ in range(20):
            self.assertIsNone(self.watch.check())
        self.assertEqual(self.reads, 1)

    def test_task_manager_taking_the_foreground_brings_input_home(self):
        self.assertIsNone(self.watch.check())
        self.hwnd, self.current = TASK_MANAGER.hwnd, TASK_MANAGER
        self.assertEqual(self.watch.check(), (TASK_MANAGER, "admin"))
        self.assertEqual(self.watch.check(), (TASK_MANAGER, "admin"))
        self.assertEqual(self.reads, 2)

    def test_an_elevated_beamer_keeps_input_away_from_an_admin_window_but_not_a_system_one(self):
        self.elevated = True
        self.hwnd, self.current = TASK_MANAGER.hwnd, TASK_MANAGER
        self.assertIsNone(self.watch.check())
        self.hwnd, self.current = NVIDIA_MENU.hwnd, NVIDIA_MENU
        self.assertEqual(self.watch.check(), (NVIDIA_MENU, "system"))

    def test_a_foreground_that_changed_while_reading_is_not_trusted(self):
        self.hwnd = 0x999
        self.current = NVIDIA_MENU
        self.assertIsNone(self.watch.check())
        self.current = ForegroundBlocker(hwnd=self.hwnd, elevated=True)
        self.assertEqual(self.watch.check(), (self.current, "admin"))

    def test_temporary_token_failure_does_not_mask_an_admin_window(self):
        self.current = ForegroundBlocker(hwnd=self.hwnd, query_error=5)
        self.assertIsNone(self.watch.check())
        self.current = ForegroundBlocker(hwnd=self.hwnd, query_error=5, elevated=True)
        self.assertEqual(self.watch.check(), (self.current, "admin"))

    def test_no_foreground_and_reset(self):
        self.hwnd = 0
        self.assertIsNone(self.watch.check())
        self.assertEqual(self.reads, 0)
        self.hwnd, self.current = NVIDIA_MENU.hwnd, NVIDIA_MENU
        self.watch.check()
        self.watch.reset()
        self.watch.check()
        self.assertEqual(self.reads, 2)

    def test_home_text_says_what_happened_on_this_pc(self):
        text = input_blocked.home_text("admin", "Taskmgr.exe", admin_setting=True)
        self.assertIn("Taskmgr runs as administrator and took this PC's mouse and keyboard", text)
        self.assertIn("choose Restart with admin in Readiness", text)
        self.assertNotIn("Control administrator", input_blocked.home_text("admin", "Taskmgr.exe"))
        self.assertIn("Esc closes a menu", input_blocked.home_text("system", "NVIDIA Container"))


class InjectorReportTests(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.blocked = []
        self.notices = []
        for patch in (
            mock.patch.object(input_injector, "on_blocked", lambda blocker, kind: self.blocked.append((blocker, kind))),
            mock.patch.object(input_injector, "on_problem", self.notices.append),
            mock.patch.object(input_injector, "_problem_notified", {}),
            mock.patch.object(input_injector, "_problem_at", float("-inf")),
            mock.patch.object(input_injector, "_problem_logged", None),
            mock.patch.object(input_injector, "is_elevated", return_value=False),
            mock.patch.object(input_injector.time, "monotonic", lambda: self.clock[0]),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_refusal_under_a_system_window_reports_the_block(self):
        input_injector.report_input_problem(NVIDIA_MENU, operation="SetCursorPos")
        self.assertEqual(self.blocked, [(NVIDIA_MENU, "system")])
        self.assertEqual(self.notices, [])
        input_injector.notify_input_problem(NVIDIA_MENU)
        self.assertIn("NVDisplay.Container.exe is a system-level window", self.notices[0])

    def test_refusal_under_an_ordinary_window_does_not(self):
        input_injector.report_input_problem(MINECRAFT, operation="SendInput")
        self.assertEqual(self.blocked, [])

    def test_every_refusal_reaches_the_guard_even_while_the_notice_is_quiet(self):
        for _ in range(3):
            input_injector.report_input_problem(NVIDIA_MENU, operation="SetCursorPos")
            input_injector.notify_input_problem(NVIDIA_MENU)
        self.assertEqual(len(self.blocked), 3)
        self.assertEqual(len(self.notices), 1)

    def test_the_same_window_is_told_again_after_an_hour(self):
        # One NVIDIA tray window stayed open overnight and was never reported again.
        input_injector.notify_input_problem(NVIDIA_MENU)
        self.clock[0] += input_injector.PROBLEM_REARM_SECONDS - 1
        input_injector.notify_input_problem(NVIDIA_MENU)
        self.assertEqual(len(self.notices), 1)
        self.clock[0] += 1
        input_injector.notify_input_problem(NVIDIA_MENU)
        self.assertEqual(len(self.notices), 2)

    def test_a_failing_guard_never_breaks_the_injector(self):
        with mock.patch.object(input_injector, "on_blocked", mock.Mock(side_effect=RuntimeError("boom"))):
            input_injector.report_input_problem(NVIDIA_MENU)


class DroppedMovesTests(unittest.TestCase):
    """SendInput says the moves went, and the pointer does not move."""

    def setUp(self):
        self.foreground = NVIDIA_MENU
        self.reports = []
        native = mock.Mock()
        native.GetCursorPos.side_effect = self._cursor
        native.GetForegroundWindow.return_value = 0x40A2C
        native.MonitorFromPoint.return_value = 1
        for patch in (
            mock.patch.object(input_injector, "user32", native),
            mock.patch.object(input_injector, "_moves", input_injector._fresh_moves()),
            mock.patch.object(input_injector, "_window_class", return_value="NotificationIconWindowClass"),
            mock.patch.object(input_injector, "_foreground_process_name", return_value="pid 6804"),
            mock.patch.object(input_injector, "release_gameinput_foreground", return_value=False),
            mock.patch.object(input_injector, "foreground_blocker", side_effect=lambda: self.foreground),
            mock.patch.object(input_injector, "is_elevated", return_value=False),
            mock.patch.object(input_injector, "report_input_problem",
                              side_effect=lambda blocker=None, **kw: self.reports.append((blocker, kw))),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _cursor(point):
        point._obj.x, point._obj.y = 3218, 1500
        return 1

    def _push(self, moves):
        for _ in range(moves):
            input_injector._check_moves_land(0, -4)

    def test_nvidia_menu_dropping_moves_is_reported_once(self):
        self._push(input_injector.DROPPED_MOVES + 20)
        self.assertEqual(self.reports, [(NVIDIA_MENU, {"operation": "SendInput move"})])

    def test_a_game_holding_its_cursor_keeps_the_visit(self):
        self.foreground = MINECRAFT
        self._push(input_injector.DROPPED_MOVES + 20)
        self.assertEqual(self.reports, [])

    def test_too_few_dropped_moves_are_not_a_block(self):
        self._push(input_injector.DROPPED_MOVES)
        self.assertEqual(self.reports, [])


class DriverNoticeTests(unittest.TestCase):
    """A Windows driver shows the same sentence the Mac does."""

    def _sender(self, caps, last_on=MAC):
        return SimpleNamespace(links=SimpleNamespace(caps=lambda peer: caps), _alert=mock.Mock(),
                               _name=lambda peer: "Desk", _last_on=protocol.id_text(last_on),
                               _book=SimpleNamespace(group_payload_allowed=lambda peer, message: True))

    def test_capable_link_alerts_and_older_link_ignores(self):
        message = input_blocked.message("system", "NVIDIA Container")
        sender = self._sender({input_blocked.CAPABILITY})
        LinkSender.on_message(sender, MAC, message)
        sender._alert.assert_called_once()
        self.assertIn("NVIDIA Container on Desk is a system window", sender._alert.call_args.args[0])
        sender = self._sender(set())
        LinkSender.on_message(sender, MAC, message)
        sender._alert.assert_not_called()

    def test_clear_lifts_the_hold_without_an_alert(self):
        import threading
        sender = self._sender({input_blocked.CAPABILITY})
        sender._lock, sender._owner = threading.RLock(), mock.Mock()
        sender._queue, sender._report, sender._arm_locked = mock.Mock(), mock.Mock(), mock.Mock()
        LinkSender.on_message(sender, MAC, input_blocked.clear_message())
        sender._owner.unblocked.assert_called_once_with(MAC)
        sender._alert.assert_not_called()

    def test_only_the_machine_driven_last_may_say_so_and_not_in_a_loop(self):
        message = input_blocked.message("system", "NVIDIA Container")
        sender = self._sender({input_blocked.CAPABILITY}, last_on=bytes(range(40, 56)))
        LinkSender.on_message(sender, MAC, message)
        sender._alert.assert_not_called()
        sender = self._sender({input_blocked.CAPABILITY})
        for _ in range(5):
            LinkSender.on_message(sender, MAC, message)
        sender._alert.assert_called_once()


if __name__ == "__main__":
    unittest.main()
