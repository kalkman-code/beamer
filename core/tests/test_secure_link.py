import copy
from dataclasses import replace
import errno
import socket
import unittest
from unittest import mock

from core import protocol, secure_desktop
from core.link import CONNECT_SECONDS, HANDSHAKE_SECONDS, LinkEnded
from core.secure_enrolment import DriverApproval, ServiceApproval
from core.secure_grants import Grant, Pair, ServiceGrantPolicy, approve
from core.secure_link import SecureInputOff, ServiceKeyLink
from core.tests.responder_harness import B, C, HERE, TOKENS, FakeDesktop, FakeInjector, Machine, entry, wait_for
from core.tests.test_link import Scripted, Side, scripted_session
from core.tests.test_secure_desktop import source
from core.tests.test_secure_enrolment import MemoryStore, exchange
from core.tests.test_secure_grants import DRIVER, OTHER, PATH


class ServiceKeyLinkTests(unittest.TestCase):
    def setUp(self):
        self.settings = source()
        self.side = Side(platform="windows")
        self.pair = Pair.at_pc(self.settings, DRIVER)
        self.store = MemoryStore()
        self.attempts = []
        self.ports = {}
        self.link = ServiceKeyLink(TOKENS[B], self.side.book, self.side.identity, service_keys=self.store,
                                   socket_factory=self.dial, reconnect_seconds=60)
        self.addCleanup(self.link.stop)

    def dial(self, endpoint, timeout):
        self.attempts.append(endpoint)
        if endpoint[1] not in self.ports:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "synthetic")
        return socket.create_connection(("127.0.0.1", self.ports[endpoint[1]]), timeout)

    def connect(self):
        self.link.start()
        self.assertTrue(wait_for(self.link.live, CONNECT_SECONDS + HANDSHAKE_SECONDS), self.link.kind)

    def enrol(self):
        pc = ServiceApproval(self.pair)
        driver = DriverApproval(Pair.at_driver(self.side.identity(), self.side.peer()))
        left, right = pc.offer(), driver.offer()
        pc.select(right)
        driver.select(left)
        exchange(pc, driver)
        self.assertEqual(pc.comparison, driver.comparison)
        pc.confirm(*pc.comparison)
        driver.confirm(*driver.comparison)
        exchange(pc, driver)
        snapshot = []
        active = pc.finish(driver.accept(pc.issue(), self.store),
                           lambda grant: snapshot.append(approve(None, self.settings, PATH, "PC", grant)))
        driver.complete(active, self.store)
        return snapshot[0]

    def start_receiver(self, snapshot):
        self.enterContext(mock.patch.object(secure_desktop, "_remote_source", return_value=True))
        self.injector = FakeInjector()
        policy = ServiceGrantPolicy(snapshot, lambda: self.settings, app_version="test")
        self.receiver = secure_desktop.create_receiver(policy, injector=self.injector, desktop=FakeDesktop(),
                                                      available=lambda: True, status_callback=lambda *_: None)
        self.receiver.start(0)
        self.addCleanup(self.receiver.stop)
        self.assertTrue(wait_for(lambda: self.receiver.listening_port is not None))
        self.ports[secure_desktop.SECURE_PORT] = self.receiver.listening_port

    def test_comparison_to_input_keeps_ordinary_settings_unchanged(self):
        before = copy.deepcopy(self.side.settings.data)
        self.start_receiver(self.enrol())
        self.connect()
        self.assertEqual([port for _, port in self.attempts], [24820, 24822])
        self.assertEqual(self.link.token, TOKENS[B])
        self.assertEqual(self.link.key_id, protocol.key_id(TOKENS[B]))
        self.assertEqual(self.link._session.key_id, protocol.key_id(self.store.load(self.pair).token))
        self.link.post(protocol.focus_v6(1, HERE))
        self.assertTrue(wait_for(lambda: self.receiver.owner == B))
        self.link.post(protocol.clipboard_msg("synthetic"))
        self.link.send_input({"type": protocol.MSG_TEXT, "data": {"text": "synthetic"}})
        self.link.send_input(protocol.key_msg("keydown", "shift"))
        self.link.send_input(protocol.key_msg("keyup", "shift"))
        self.assertTrue(wait_for(lambda: ("key", "shift", False) in self.injector.seen()))
        self.assertEqual(self.injector.seen(), [("key", "shift", True), ("key", "shift", False)])
        self.assertEqual(self.side.settings.data, before)
        self.assertEqual(self.side.settings.saves, 0)

    def test_ordinary_service_does_not_get_a_second_try_with_the_pairing_key(self):
        old = Machine([entry(B, "Driver")], own=HERE).start()
        self.addCleanup(old.stop)
        self.ports[secure_desktop.SECURE_PORT] = old.port
        self.store.save(Grant.issue(self.pair))
        with self.assertRaises(LinkEnded):
            self.link._connect_primary(self.side.peer(), "127.0.0.1", 24820, False)
        self.assertEqual([p for _, p in self.attempts], [24820, 24822])
        self.assertEqual(old.responder.links(), set())
        self.assertFalse(self.link.live())

    def focused(self):
        self.start_receiver(self.enrol())
        self.connect()
        self.link.post(protocol.focus_v6(1, HERE))
        self.assertTrue(wait_for(lambda: self.receiver.owner == B))
        self.link.send_input(protocol.key_msg("keydown", "shift"))
        self.assertTrue(wait_for(lambda: ("key", "shift", True) in self.injector.seen()))

    def assert_released(self):
        self.assertTrue(wait_for(lambda: not self.link.live(), 4))
        self.assertTrue(wait_for(lambda: ("key", "shift", False) in self.injector.seen()))
        self.assertIsNone(self.receiver.owner)
        self.assertEqual(self.side.settings.saves, 0)

    def test_driver_forget_drops_active_input(self):
        self.focused()
        self.store.forget(self.pair)
        self.assert_released()

    def test_driver_renewal_drops_active_input_using_the_previous_key(self):
        self.focused()
        self.store.save(Grant.issue(self.pair))
        self.assert_released()

    def test_driver_store_becoming_unavailable_ends_control(self):
        self.focused()
        with mock.patch.object(self.store, "load", side_effect=OSError("locked")):
            self.assert_released()

    def test_old_driver_cannot_control_a_service_using_new_grants(self):
        self.start_receiver(self.enrol())
        old = self.side.link(socket_factory=self.dial)
        old.uses_secure_service = True
        self.addCleanup(old.stop)
        with self.assertRaises(LinkEnded):
            old._connect_primary(self.side.peer(), "127.0.0.1", 24820, False)
        self.assertEqual([port for _, port in self.attempts], [24820, 24822])
        self.assertEqual(self.receiver.links(), set())
        self.assertEqual(self.injector.seen(), [])
        self.assertEqual(self.side.settings.saves, 0)

    def test_normal_link_never_opens_the_service_key_store(self):
        normal = Machine([entry(B, "Driver")], own=HERE).start()
        self.addCleanup(normal.stop)
        self.ports[24820] = normal.port
        with mock.patch.object(self.store, "load") as load:
            self.connect()
            self.assertEqual(self.link._session.key_id, protocol.key_id(TOKENS[B]))
            load.assert_not_called()
            self.link.stop()
        self.assertEqual([p for _, p in self.attempts], [24820])

    def test_missing_locked_or_other_pair_keys_send_no_service_preamble(self):
        self.link._secure_endpoint = True
        for result, error in ((None, SecureInputOff),
                              (Grant.issue(replace(self.pair, driver=OTHER)), protocol.AuthenticationError),
                              (OSError("synthetic"), protocol.AuthenticationError)):
            sock = mock.Mock()
            with mock.patch.object(self.store, "load", side_effect=[result]), \
                    self.assertRaises(error):
                self.link._handshake(sock, self.side.peer(), "127.0.0.1", 0, False, 24822)
            sock.sendall.assert_not_called()

    def test_a_locked_older_pc_gets_no_key_and_the_reason_says_what_to_do(self):
        old = Machine([entry(B, "Driver")], own=HERE).start()
        self.addCleanup(old.stop)
        self.ports[secure_desktop.SECURE_PORT] = old.port
        self.link.start()
        self.assertTrue(wait_for(lambda: self.link.kind == "stopped"))
        self.assertIn("update both computers", self.link.status)
        self.assertEqual(old.responder.links(), set())
        self.assertFalse(self.link.live())

    def test_a_pc_without_the_service_keeps_the_ordinary_reason(self):
        self.link.start()
        self.assertTrue(wait_for(lambda: self.link.kind == "refused"))

    def test_only_a_saved_windows_endpoint_can_request_the_key(self):
        for secure, direct, tunnel, host, port, changes in (
            (False, False, False, "127.0.0.1", 24822, {}),
            (True, False, False, "127.0.0.1", 24820, {}),
            (True, True, False, "127.0.0.1", 24822, {}),
            (True, False, True, "127.0.0.1", 24822, {}),
            (True, False, False, "127.0.0.2", 24822, {}),
            (True, False, False, "127.0.0.1", 24822, {"port": 24822}),
            (True, False, False, "127.0.0.1", 24822, {"platform": "macos"}),
            (True, False, False, "127.0.0.1", 24822, {"in_use": False}),
            (True, False, False, "127.0.0.1", 24822, {"send": False}),
            (True, False, False, "127.0.0.1", 24822, {"token": TOKENS[C]}),
        ):
            self.link._secure_endpoint, self.link.via_tunnel = secure, tunnel
            with mock.patch.object(self.store, "load") as load, self.assertRaises(protocol.AuthenticationError):
                self.link._handshake(mock.Mock(), dict(self.side.peer(), **changes), host, 0, direct, port)
            load.assert_not_called()

    def test_changed_key_or_wrong_identity_at_welcome_rejects_without_saving(self):
        for mode in ("renew", "forget", "wrong_id", "wrong_platform", "extra_caps"):
            grant = Grant.issue(self.pair)
            self.store.save(grant)
            answered = []

            def respond(sock):
                session, hello = scripted_session(sock, grant.token)
                answered.append(hello)
                if mode == "renew":
                    self.store.save(Grant.issue(self.pair))
                elif mode == "forget":
                    self.store.saved.clear()
                welcome = protocol.welcome_v6(C if mode == "wrong_id" else HERE, "PC",
                                              "linux" if mode == "wrong_platform" else "windows",
                                              "test", ["clipboard"] if mode == "extra_caps" else [], True)
                protocol.send_msg(sock, session, welcome)

            endpoint = Scripted(respond)
            self.addCleanup(endpoint.stop)
            self.ports[secure_desktop.SECURE_PORT] = endpoint.port
            with self.subTest(mode=mode), self.assertRaises(LinkEnded) as caught:
                self.link._connect(self.side.peer(), "127.0.0.1", 24822, False, secure=True)
            self.assertEqual(caught.exception.kind, "unauthenticated")
            self.assertEqual(len(answered), 1)
            self.assertFalse(answered[0]["caps"])
            self.assertEqual(self.side.settings.saves, 0)
