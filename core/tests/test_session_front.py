import ctypes
import os
import socket
import unittest
from types import SimpleNamespace
from unittest import mock

from core import node_input, node_receiver_runtime, protocol, session_front
from core.tests import responder_harness as harness
from core.tests import test_node_input, test_node_receiver_runtime


class GateTests(unittest.TestCase):
    def setUp(self):
        self.now, self.answer, self.reads, self.heard = 0.0, True, [], []
        self.front = session_front.SessionFront(lambda: self.reads.append(1) or self.answer,
                                                changed=self.heard.append, clock=lambda: self.now)

    def test_it_asks_at_most_once_a_second_and_reports_each_change_once(self):
        self.assertTrue(self.front())
        self.answer = False
        self.assertTrue(self.front())
        self.assertEqual(len(self.reads), 1)
        self.now = 1.0
        self.assertFalse(self.front())
        self.now = 2.0
        self.assertFalse(self.front())
        self.answer = True
        self.now = 3.0
        self.assertTrue(self.front())
        self.assertEqual(self.heard, [False, True])

    def test_a_system_that_cannot_say_changes_nothing(self):
        self.answer = None
        self.assertTrue(self.front())
        self.front.note(False)
        self.now = 10.0
        self.assertFalse(self.front())

    def test_a_probe_that_fails_changes_nothing(self):
        front = session_front.SessionFront(mock.Mock(side_effect=OSError))
        self.assertTrue(front())

    def test_a_notice_from_the_system_is_kept_while_the_probe_catches_up(self):
        self.front.note(False)
        self.assertFalse(self.front())
        self.assertEqual(self.reads, [])
        self.answer = False
        self.now = 5.0
        self.assertFalse(self.front())
        self.assertEqual(self.heard, [False])


class ProbeTests(unittest.TestCase):
    def test_mac_reads_the_console_flag(self):
        for session, expected in (({"kCGSSessionOnConsoleKey": True}, True), ({"kCGSSessionOnConsoleKey": False}, False),
                                  ({}, False), (None, None)):
            quartz = SimpleNamespace(CGSessionCopyCurrentDictionary=lambda session=session: session)
            self.assertIs(session_front.mac_front(quartz), expected)

    def windows(self, state, answered=True, found=True):
        held = ctypes.c_int(state)
        freed = []

        def query(_server, session, kind, out, size):
            self.assertEqual((session.value, kind), (3, 8))
            if not answered:
                return 0
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(held)
            ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32))[0] = 4
            return 1

        def own_session(pid, out):
            self.assertEqual(pid.value, os.getpid())
            ctypes.cast(out, ctypes.POINTER(ctypes.c_uint32))[0] = 3
            return int(found)

        result = session_front.windows_front(
            SimpleNamespace(ProcessIdToSessionId=own_session),
            SimpleNamespace(WTSQuerySessionInformationW=query, WTSFreeMemory=freed.append))
        self.assertEqual(len(freed), int(answered and found))
        return result

    def test_windows_counts_an_active_session_and_not_a_switched_out_one(self):
        self.assertTrue(self.windows(0))
        for state in (1, 4, 5):
            self.assertFalse(self.windows(state))
        self.assertIsNone(self.windows(0, answered=False))
        self.assertIsNone(self.windows(0, found=False))

    def linux(self, *, process=None, display=None, active=None, environ=()):
        asked = []

        def name(value):
            def function(_argument, out):
                if value is None:
                    return -61
                buffer = ctypes.create_string_buffer(value)
                self.buffers.append(buffer)
                ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(buffer)
                return 0
            return function

        self.buffers = []
        library = SimpleNamespace(
            sd_pid_get_session=name(process), sd_uid_get_display=name(display),
            sd_session_is_active=lambda session: asked.append(session.value) or (active or {}).get(session.value, -6))
        return session_front.LinuxFront(library, free=lambda _pointer: None, environ=dict(environ))(), asked

    def test_linux_asks_the_login_manager_about_its_own_session(self):
        self.assertEqual(self.linux(process=b"2", active={b"2": 1}), (True, [b"2"]))
        self.assertEqual(self.linux(process=b"2", active={b"2": 0}), (False, [b"2"]))

    def test_linux_started_by_the_user_manager_falls_back_to_the_desktop_session(self):
        self.assertEqual(self.linux(environ={"XDG_SESSION_ID": "4"}.items(), active={b"4": 0}), (False, [b"4"]))
        self.assertEqual(self.linux(display=b"5", active={b"5": 1}), (True, [b"5"]))

    def test_linux_without_a_login_manager_cannot_say(self):
        self.assertEqual(self.linux(), (None, []))
        with mock.patch.object(session_front, "_login_library", return_value=None):
            self.assertIsNone(session_front.LinuxFront()())


class SharedComputerTests(unittest.TestCase):
    def machine(self, front, peers):
        machine = harness.Machine(peers)
        machine.responder._session_front = front
        self.addCleanup(machine.stop)
        return machine

    def initiator(self, machine, peer=harness.B):
        initiator = harness.Initiator(machine, peer)
        self.addCleanup(initiator.sock.close)
        initiator.handshake()
        return initiator

    @staticmethod
    def heard(initiator, kind):
        return [message for message in list(initiator.inbox.queue) if message.get("type") == kind]

    def test_leaving_lets_go_says_so_and_gives_the_port_to_the_person_in_front(self):
        front = [True]
        ann = self.machine(lambda: front[0], [harness.entry(harness.B, "Bee")]).start()
        bee = self.initiator(ann)
        bee.take()
        self.assertTrue(harness.wait_for(lambda: self.heard(bee, protocol.MSG_ACCEPT)))
        bee.key("keydown", "a")
        self.assertTrue(harness.wait_for(lambda: ("key", "a", True) in ann.injector.seen()))
        front[0] = False
        ann.responder.session_left()
        self.assertIn(("key", "a", False), ann.injector.seen())
        self.assertTrue(harness.wait_for(bee.closed.is_set))
        self.assertEqual([protocol.read_refuse(message) for message in self.heard(bee, protocol.MSG_REFUSE)],
                         [{"route": 1, "why": "sent_home"}])
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", ann.port), timeout=2)

        ben = self.machine(lambda: True, [harness.entry(harness.C, "Sea")])
        ben.responder.start(ann.port)
        ben.port = ann.port
        self.assertTrue(harness.wait_for(lambda: ben.responder.listening_port == ann.port))
        sea = self.initiator(ben, harness.C)
        sea.take()
        self.assertTrue(harness.wait_for(lambda: self.heard(sea, protocol.MSG_ACCEPT)))
        sea.key("keydown", "b")
        self.assertTrue(harness.wait_for(lambda: ("key", "b", True) in ben.injector.seen()))
        self.assertNotIn(("key", "b", True), ann.injector.seen())
        ben.stop()

        front[0] = True
        ann.responder.start(ann.port)
        self.assertTrue(harness.wait_for(lambda: ann.responder.listening_port == ann.port))
        back = self.initiator(ann)
        back.take()
        self.assertTrue(harness.wait_for(lambda: self.heard(back, protocol.MSG_ACCEPT)))

    def test_before_the_app_has_followed_the_switch_no_take_and_no_key_gets_in(self):
        front = [True]
        ann = self.machine(lambda: front[0], [harness.entry(harness.B, "Bee")]).start()
        bee = self.initiator(ann)
        bee.take()
        self.assertTrue(harness.wait_for(lambda: self.heard(bee, protocol.MSG_ACCEPT)))
        front[0] = False
        bee.key("keydown", "a")
        self.assertTrue(harness.wait_for(lambda: len(self.heard(bee, protocol.MSG_REFUSE)) == 1))
        bee.take()
        self.assertTrue(harness.wait_for(lambda: len(self.heard(bee, protocol.MSG_REFUSE)) == 2))
        self.assertEqual({protocol.read_refuse(message)["why"] for message in self.heard(bee, protocol.MSG_REFUSE)},
                         {"sent_home"})
        self.assertNotIn(("key", "a", True), ann.injector.seen())


class NodeTests(unittest.TestCase):
    def test_a_managed_node_closes_its_input_and_comes_back(self):
        case = test_node_input.NodeInputTests()
        case.setUp()
        front = [True]
        runtime = node_input.Runtime(case.session, lambda _runtime: case.backend, session_front=lambda: front[0])
        runtime.start()
        self.assertTrue(runtime.input_ready())
        front[0] = False
        self.assertFalse(runtime.input_ready())
        runtime.refresh()
        runtime.refresh()
        case.backend.server.session_left.assert_called_once_with()
        case.backend.close.assert_called_once_with()
        front[0] = True
        runtime.refresh()
        self.assertEqual(case.backend.start.call_count, 2)
        self.assertTrue(runtime.input_ready())

    def test_a_receiver_only_node_gives_up_the_port_and_comes_back(self):
        case = test_node_receiver_runtime.NodeRuntimeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.enrol()
        front, servers = [True], []

        def factory(*_args, **options):
            servers.append(mock.Mock(options=options))
            return servers[-1]

        runtime = node_receiver_runtime.NodeRuntime(
            case.path, platform="macos", app_version="test", server_factory=factory,
            parts=mock.Mock(), session_front=lambda: front[0])
        runtime.start()
        self.assertTrue(servers[0].options["session_front"]())
        front[0] = False
        runtime.refresh()
        runtime.refresh()
        servers[0].session_left.assert_called_once_with()
        self.assertIsNone(runtime.server)
        front[0] = True
        runtime.refresh()
        self.assertEqual(len(servers), 2)
        servers[1].start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
