"""The secure worker's OS boundary, without injecting into a live desktop."""

import ctypes
from ctypes import wintypes
import importlib
import sys
import unittest
from unittest.mock import Mock, patch

from core.return_edge import Rect

if sys.platform == "win32":
    import secure_desktop_win as secure
else:
    secure = None


@unittest.skipUnless(sys.platform == "win32", "Windows secure desktop native tests")
class DesktopGateTests(unittest.TestCase):
    def setUp(self):
        secure._service_seen[:] = [float("-inf"), None]

    def test_service_state_is_asked_once_per_two_seconds(self):
        """Three Service Control Manager calls per check, twice per input event, was 140 us of a
        receiver's 150 us per event on the PC; the desktop name is still read every time."""
        clock = [100.0]
        with patch.object(secure, "service_running", return_value=True) as service, patch.object(
            secure, "input_desktop_name", side_effect=["Default", "Winlogon", "Default", "Default"]
        ) as desktop:
            self.assertTrue(secure.normal_desktop_available(clock=lambda: clock[0]))
            clock[0] += 1.9
            self.assertFalse(secure.normal_desktop_available(clock=lambda: clock[0]))
            self.assertEqual(service.call_count, 1)
            self.assertEqual(desktop.call_count, 2)
            clock[0] += 0.2
            service.return_value = False
            self.assertTrue(secure.normal_desktop_available(clock=lambda: clock[0]))
            self.assertEqual(service.call_count, 2)
            self.assertEqual(desktop.call_count, 2, "a service known to be absent needs no desktop read")

    def test_reset_service_cache_forces_immediate_service_recheck(self):
        clock = [100.0]
        with patch.object(secure, "service_running", return_value=False) as service, patch.object(
            secure, "input_desktop_name", return_value=None
        ):
            self.assertTrue(secure.normal_desktop_available(clock=lambda: clock[0]))
            self.assertEqual(service.call_count, 1)
            service.return_value = True
            clock[0] += 0.1
            self.assertTrue(secure.normal_desktop_available(clock=lambda: clock[0]))
            secure.reset_service_cache()
            self.assertFalse(secure.normal_desktop_available(clock=lambda: clock[0]))
            self.assertEqual(service.call_count, 2)

    def test_nobody_signed_in_or_an_unknown_answer_is_not_a_signed_in_session(self):
        clock, people = [0.0], {1: "", 2: "synthetic"}
        self.enterContext(patch.object(secure, "_signed_in", [float("-inf"), None, False]))
        console = self.enterContext(patch.object(secure, "active_console_session", return_value=1))
        user = Mock(side_effect=people.__getitem__)

        def asked():
            return secure.someone_signed_in(clock=lambda: clock[0], user=user)

        self.assertFalse(asked())
        people[1] = "synthetic"
        self.assertFalse(asked())
        clock[0] += secure.SIGNED_IN_SECONDS
        self.assertTrue(asked())
        self.assertTrue(asked())
        self.assertEqual(user.call_count, 2)
        for session in (0, 0xFFFFFFFF):
            console.return_value = session
            self.assertFalse(asked())
        console.return_value = 2
        self.assertTrue(asked())
        user.side_effect = OSError("synthetic")
        clock[0] += secure.SIGNED_IN_SECONDS
        self.assertFalse(asked())

    def test_requires_own_active_console_and_winlogon(self):
        for current, console, name, expected in (
            (1, 1, "Winlogon", True), (1, 1, "Default", False),
            (1, 2, "Winlogon", False), (0, 0, "Winlogon", False),
            (1, 0xFFFFFFFF, "Winlogon", False), (1, 1, None, False),
        ):
            with self.subTest(current=current, console=console, name=name):
                self.assertEqual(secure.secure_desktop_matches(current, console, name), expected)

    def test_normal_receiver_unchanged_without_running_service(self):
        with patch.object(secure, "service_running", return_value=False), patch.object(
            secure, "input_desktop_name", side_effect=AssertionError("must not inspect")
        ):
            self.assertTrue(secure.normal_desktop_available())

    def test_normal_receiver_fails_closed_with_unknown_desktop(self):
        with patch.object(secure, "service_running", return_value=True):
            for name, expected in (("Default", True), ("Winlogon", False), (None, False)):
                with patch.object(secure, "input_desktop_name", return_value=name):
                    self.assertEqual(secure.normal_desktop_available(), expected)

    def test_unknown_service_and_desktop_state_never_opens_normal_input(self):
        with patch.object(secure, "service_running", return_value=None), patch.object(
            secure, "input_desktop_name", return_value=None
        ):
            self.assertFalse(secure.normal_desktop_available())

    def test_handover_needs_a_running_service_and_an_approved_peer(self):
        from core import protocol
        peer = b"owner-peer-id!!!"
        listed = lambda: frozenset((protocol.id_text(peer),))
        for state, approved, expected in (
            (True, listed, True), (True, lambda: frozenset(), False), (True, lambda: frozenset(("other",)), False),
            (False, listed, False), (None, listed, False),
        ):
            with self.subTest(state=state, expected=expected):
                secure._service_seen[:] = [float("-inf"), None]
                with patch.object(secure, "service_running", return_value=state):
                    self.assertIs(secure.hands_over_to_service(peer, approved=approved), expected)

    def test_approved_peer_list_reads_only_non_empty_text(self):
        self.assertEqual(secure.approved_peer_ids(read=lambda: ["abc", " ", "", 5, " def "]), frozenset(("abc", "def")))
        self.assertEqual(secure.approved_peer_ids(read=lambda: ["abc def"]), frozenset(("abc", "def")))

    def test_released_modifier_does_not_affect_next_key(self):
        injector = secure.SecureInjector(bind=lambda: True, send=lambda inputs: None)
        injector.inject_key("ctrl", True)
        injector.inject_key("ctrl", False)
        self.assertEqual(injector._mods, set())

    def test_binding_refusal_never_calls_input_sink(self):
        calls = []
        injector = secure.SecureInjector(bind=lambda: False, send=lambda inputs: calls.extend(inputs))
        with self.assertRaises(PermissionError):
            injector.inject_mouse_move(3, 4)
        self.assertEqual(calls, [])

    def test_buttons_and_keys_are_released_after_disconnect(self):
        calls = []
        injector = secure.SecureInjector(bind=lambda: True, send=lambda inputs: calls.extend(inputs))
        injector.inject_key("ctrl", True)
        injector.inject_mouse_button("left", True)
        injector.release_all()
        self.assertEqual(len(calls), 4)
        self.assertTrue(calls[2].union.ki.dwFlags & 2)
        self.assertEqual(calls[3].union.mi.dwFlags, 4)
        injector.release_all()
        self.assertEqual(len(calls), 4)

    def test_lost_desktop_never_replays_held_input(self):
        calls = []
        allowed = [True]
        injector = secure.SecureInjector(bind=lambda: allowed[0], send=lambda inputs: calls.extend(inputs))
        injector.inject_key("shift", True)
        allowed[0] = False
        injector.release_all()
        allowed[0] = True
        injector.release_all()
        self.assertEqual(len(calls), 1)

    def test_unknown_keys_and_buttons_do_not_send(self):
        calls = []
        injector = secure.SecureInjector(bind=lambda: True, send=lambda inputs: calls.extend(inputs))
        injector.inject_key("run_command", True)
        injector.inject_mouse_button("arbitrary", True)
        self.assertEqual(calls, [])

    def test_native_input_layout_and_read_only_probe(self):
        self.assertEqual(ctypes.sizeof(secure.INPUT), 40)
        self.assertIsInstance(secure.current_session(), int)
        self.assertIsInstance(secure.active_console_session(), int)
        self.assertIn(secure.input_desktop_name(), (None, "Default", "Winlogon", "Disconnect"))

    def test_winlogon_geometry_refuses_outside_bound_winlogon_desktop(self):
        with patch.object(secure, "bind_secure_desktop", return_value=False):
            for call in (secure.monitors, secure.display_map, secure.cursor_position,
                         lambda: secure.set_cursor_position(0, 0)):
                with self.subTest(call=call), self.assertRaises(PermissionError):
                    call()


class WinlogonDesktopAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform == "win32":
            cls.secure = secure
        else:
            with patch.object(ctypes, "WinDLL", side_effect=lambda *args, **kwargs: Mock(), create=True):
                cls.secure = importlib.import_module("secure_desktop_win")

    def setUp(self):
        self.u32 = Mock()
        self.k32 = Mock()
        self.k32.GetCurrentThreadId.return_value = 42
        self.enterContext(patch.object(self.secure, "u32", self.u32))
        self.enterContext(patch.object(self.secure, "k32", self.k32))
        self.enterContext(patch.object(self.secure, "MONITORENUMPROC", side_effect=lambda cb: cb))
        self.enterContext(patch.object(ctypes, "get_last_error", return_value=5, create=True))
        self.enterContext(patch.object(ctypes, "WinError", side_effect=lambda code: OSError(code, "win32"), create=True))

    def test_bind_secure_desktop_switches_thread_to_winlogon_when_available(self):
        self.u32.GetThreadDesktop.return_value = 100
        with patch.object(self.secure, "secure_desktop_available", return_value=True), \
                patch.object(self.secure, "desktop_name", return_value="Winlogon"):
            self.assertTrue(self.secure.bind_secure_desktop())
        self.u32.OpenDesktopW.assert_not_called()
        self.u32.SetThreadDesktop.assert_not_called()

        self.u32.OpenDesktopW.return_value = 200
        self.u32.SetThreadDesktop.return_value = 1
        with patch.object(self.secure, "secure_desktop_available", return_value=True), \
                patch.object(self.secure, "desktop_name", side_effect=["Default", "Winlogon"]):
            self.assertTrue(self.secure.bind_secure_desktop())
        self.u32.OpenDesktopW.assert_called_once_with("Winlogon", 0, False, self.secure._DESKTOP_BIND_ACCESS)
        self.u32.SetThreadDesktop.assert_called_once_with(200)
        self.u32.CloseDesktop.assert_called_once_with(200)

        self.u32.reset_mock()
        self.u32.OpenDesktopW.return_value = 201
        self.u32.SetThreadDesktop.return_value = 0
        with patch.object(self.secure, "secure_desktop_available", return_value=True), \
                patch.object(self.secure, "desktop_name", return_value="Default"):
            self.assertFalse(self.secure.bind_secure_desktop())
        self.u32.CloseDesktop.assert_called_once_with(201)

        self.u32.reset_mock()
        with patch.object(self.secure, "secure_desktop_available", return_value=False):
            self.assertFalse(self.secure.bind_secure_desktop())
        self.u32.OpenDesktopW.assert_not_called()
        self.u32.SetThreadDesktop.assert_not_called()

    def test_monitors_and_display_map_enumerate_winlogon_rects_with_negative_origins(self):
        rectangles = [wintypes.RECT(-1920, 100, 0, 1180), wintypes.RECT(0, 0, 1920, 1080)]

        def enumerate_monitors(_dc, _clip, callback, _lparam):
            for index, rect in enumerate(rectangles):
                callback(index + 1, None, ctypes.pointer(rect), 0)
            return 1

        self.u32.EnumDisplayMonitors.side_effect = enumerate_monitors
        with patch.object(self.secure, "bind_secure_desktop", return_value=True):
            self.assertEqual(self.secure.monitors(), [
                Rect(-1920, 100, 1920, 1080),
                Rect(0, 0, 1920, 1080),
            ])
            self.assertEqual(self.secure.display_map(), {
                "0": Rect(-1920, 100, 1920, 1080),
                "1": Rect(0, 0, 1920, 1080),
            })
        self.u32.EnumDisplayMonitors.side_effect = None
        self.u32.EnumDisplayMonitors.return_value = 0
        with patch.object(self.secure, "bind_secure_desktop", return_value=True), self.assertRaises(OSError):
            self.secure.monitors()

    def test_cursor_position_and_set_cursor_position_on_winlogon(self):
        def read_pos(out_point):
            out_point._obj.x = -12
            out_point._obj.y = 540
            return 1

        self.u32.GetCursorPos.side_effect = read_pos
        self.u32.SetCursorPos.return_value = 1
        with patch.object(self.secure, "bind_secure_desktop", return_value=True):
            self.assertEqual(self.secure.cursor_position(), (-12, 540))
            self.secure.set_cursor_position(0, 540)
        self.u32.SetCursorPos.assert_called_once_with(0, 540)

        self.u32.GetCursorPos.side_effect = None
        self.u32.GetCursorPos.return_value = 0
        self.u32.SetCursorPos.return_value = 0
        with patch.object(self.secure, "bind_secure_desktop", return_value=True):
            with self.assertRaises(OSError):
                self.secure.cursor_position()
            with self.assertRaises(OSError):
                self.secure.set_cursor_position(0, 540)

    def test_geometry_calls_refuse_when_secure_desktop_is_unavailable(self):
        with patch.object(self.secure, "bind_secure_desktop", return_value=False):
            for call in (self.secure.monitors, self.secure.display_map, self.secure.cursor_position,
                         lambda: self.secure.set_cursor_position(10, 20)):
                with self.subTest(call=call), self.assertRaises(PermissionError):
                    call()
        self.u32.EnumDisplayMonitors.assert_not_called()
        self.u32.GetCursorPos.assert_not_called()
        self.u32.SetCursorPos.assert_not_called()


if __name__ == "__main__":
    unittest.main()
