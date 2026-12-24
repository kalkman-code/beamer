"""Exercise missing portal interfaces against the real responder and portal threads."""

import os
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import capture_portal
import desktop_portal
import inject_hyprland
import inject_portal
import portal
from core.tests.responder_harness import B, Initiator, Machine, entry
from core.tests import waiting
from portal_fakes import FakeBus, FakeDevice, FakeEi, wait_for
from test_inject_portal import FakeKeymap, MemoryTokens, SESSION


@unittest.skipIf(sys.platform == "win32", "Wayland sessions select on pipes")
class GH72Permissions(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus(versions={inject_portal.INTERFACE: 2})
        self.bus.answers["CreateSession"] = (0, {"session_handle": SESSION})
        self.bus.answers["Start"] = (0, {"devices": 3, "restore_token": "kept"})
        self.bus.returns["ConnectToEIS"] = (99,)
        self.ei = FakeEi()
        self.remote = inject_portal.Remote(connect=lambda: self.bus, ei=lambda _fd: self.ei,
                                           tokens=MemoryTokens(), keymap=lambda _text: FakeKeymap())
        held = patch.multiple(inject_portal, _remote=self.remote, on_problem=None, on_permission=None)
        held.start()
        self.addCleanup(held.stop)
        for name, value in {"_position": None, "_zones": [], "_regions": [], "_captured": False,
                            "_mover": None}.items():
            holder = patch.object(desktop_portal, name, value)
            holder.start()
            self.addCleanup(holder.stop)
        self.addCleanup(self.remote.stop)
        self.machine = Machine([entry(B, "Windows", platform="windows")]).start()
        self.machine.responder._injector = inject_portal
        self.addCleanup(self.machine.stop)
        self.link = Initiator(self.machine)
        self.addCleanup(self.link.close)
        self.link.handshake(self.link.hello(platform="windows"))

    def missing(self, interface):
        return portal.PortalError(
            f'{interface}.CreateSession: org.freedesktop.DBus.Error.UnknownMethod: '
            f'No such interface "{interface}" on object at path /org/freedesktop/portal/desktop')

    def capture_missing(self):
        bus = FakeBus()
        failure = self.missing(capture_portal.INTERFACE)
        bus.failures["CreateSession"] = failure
        failures = []
        hooks = capture_portal.Hooks(lambda *_: False, lambda *_: False, lambda *_: None,
                                     connect=lambda: bus, ei=lambda _fd: FakeEi(), tokens=MemoryTokens())
        hooks.on_failure = failures.append
        self.addCleanup(hooks.stop)
        hooks.start()
        wait_for(lambda: failures, what="the missing InputCapture interface")
        self.assertIsInstance(failures[0], capture_portal.CaptureUnavailable)
        return failure

    def ready(self):
        self.remote.start()
        wait_for(self.remote.ready.is_set, what="RemoteDesktop startup")
        pointer = FakeDevice("pointer", {2, 16, 32}, regions=[(0, 0, 1920, 1080, 1.0)])
        keyboard = FakeDevice("keyboard", {4}, keymap="fixture")
        self.ei.feed(("seat", 7), ("device_added", pointer), ("device_resumed", pointer),
                     ("device_added", keyboard), ("device_resumed", keyboard))
        wait_for(lambda: len(self.ei.sends("start")) == 2, what="remote devices")

    def refused(self):
        route = self.link.take()
        self.assertEqual(self.link.answer(route),
                         ("refuse", {"route": route, "why": "not_allowed", "input_permission": "remote_desktop"}))
        self.assertIsNone(self.machine.responder.owner)

    def test_missing_both_portals_refuses_control_instead_of_accepting_dropped_input(self):
        with self.assertLogs(capture_portal.LOGGER, level="ERROR") as capture_logs:
            capture_failure = self.capture_missing()
        self.assertEqual(len(capture_logs.records), 1)
        self.assertEqual(capture_logs.records[0].getMessage(), "Keyboard and mouse capture stopped")
        self.assertIsInstance(capture_logs.records[0].exc_info[1], capture_portal.CaptureUnavailable)
        self.assertIs(capture_logs.records[0].exc_info[1].__cause__, capture_failure)
        self.bus.versions.clear()
        remote_failure = self.missing(inject_portal.INTERFACE)
        self.bus.failures["CreateSession"] = remote_failure
        with self.assertLogs(inject_portal.LOGGER, level="ERROR") as remote_logs:
            self.remote.start()
            wait_for(lambda: self.remote.problem, what="the missing RemoteDesktop interface")
        self.assertEqual(len(remote_logs.records), 1)
        self.assertEqual(remote_logs.records[0].getMessage(), "Remote control stopped")
        self.assertIs(remote_logs.records[0].exc_info[1], remote_failure)
        self.refused()

    def test_pending_remote_permission_does_not_take_the_windows_pointer(self):
        self.bus.answers["CreateSession"] = None
        self.remote.start()
        wait_for(lambda: self.bus.made("CreateSession"), what="the pending permission request")
        self.refused()

    def test_refused_remote_permission_does_not_take_the_windows_pointer(self):
        self.bus.answers["Start"] = (1, {})
        self.remote.start()
        wait_for(lambda: self.remote.problem, what="the permission refusal")
        self.refused()

    def test_missing_capture_preserves_the_working_windows_to_linux_direction(self):
        with self.assertLogs(capture_portal.LOGGER, level="ERROR") as logged:
            failure = self.capture_missing()
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].getMessage(), "Keyboard and mouse capture stopped")
        self.assertIsInstance(logged.records[0].exc_info[1], capture_portal.CaptureUnavailable)
        self.assertIs(logged.records[0].exc_info[1].__cause__, failure)
        self.ready()
        route = self.link.take()
        self.assertEqual(self.link.answer(route), ("accept", {"route": route, "crossing_local_held": False}))
        inject_portal.inject_mouse_move(0, 0)
        wait_for(lambda: self.ei.sends("absolute"), what="initial pointer placement")
        before = len(self.ei.sends("absolute"))
        self.link.move(10, 5)
        wait_for(lambda: len(self.ei.sends("absolute")) > before, what="forwarded mouse motion")
        self.assertEqual(self.ei.sends("absolute")[-1][2:], (970.0, 545.0))

    def test_lost_remote_permission_returns_the_owner_on_the_next_input(self):
        self.ready()
        route = self.link.take()
        self.assertEqual(self.link.answer(route), ("accept", {"route": route, "crossing_local_held": False}))
        self.bus.emit(SESSION, portal.SESSION, "Closed", ())
        wait_for(lambda: self.remote.problem, what="the ended remote session")
        self.link.move(10, 5)
        self.assertEqual(self.link.expect("refuse"), {"route": route, "why": "not_allowed", "input_permission": "remote_desktop"})
        self.assertIsNone(self.machine.responder.owner)

    def test_an_owner_can_let_go_while_remote_permission_is_lost(self):
        self.ready()
        route = self.link.take()
        self.assertEqual(self.link.answer(route), ("accept", {"route": route, "crossing_local_held": False}))
        self.bus.emit(SESSION, portal.SESSION, "Closed", ())
        wait_for(lambda: self.remote.problem, what="the ended remote session")
        self.link.let_go()
        wait_for(lambda: self.machine.responder.owner is None, what="released ownership")

    def test_an_unavailable_virtual_input_backend_also_refuses_control(self):
        def unsupported():
            raise RuntimeError("This Wayland desktop has no virtual pointer protocol")

        session = inject_hyprland.Remote(connect=unsupported, carrier=None)
        self.addCleanup(session.stop)
        self.machine.responder._injector = inject_hyprland
        with patch.multiple(inject_hyprland, _remote=session, on_problem=None, on_permission=None):
            session.start()
            wait_for(lambda: session._failed, what="the unavailable virtual input backend")
            self.refused()

    def test_crossing_retries_a_transient_disconnect_with_saved_permission(self):
        self.ready()
        self.bus.versions[portal.SESSION] = 1
        self.ei.feed(("disconnect",))
        wait_for(lambda: not self.remote._thread.is_alive(), what="the failed session to finish")
        self.remote._retry_at = 0
        self.bus = FakeBus(versions={inject_portal.INTERFACE: 2})
        entered, proceed = threading.Event(), threading.Event()
        self.addCleanup(proceed.set)

        def create(_body):
            entered.set()
            proceed.wait(waiting.HANG_SECONDS)
            return 0, {"session_handle": SESSION}

        self.bus.answers["CreateSession"] = create
        self.bus.answers["Start"] = (0, {"devices": 3, "restore_token": "kept"})
        self.bus.returns["ConnectToEIS"] = (99,)
        self.ei = FakeEi()
        self.refused()
        self.assertTrue(waiting.happened(entered), "a later crossing must retry the saved session")
        proceed.set()
        wait_for(self.remote.ready.is_set, what="restored receiving permission")
        route = self.link.take()
        self.assertEqual(self.link.answer(route), ("accept", {"route": route, "crossing_local_held": False}))


if __name__ == "__main__":
    unittest.main()
