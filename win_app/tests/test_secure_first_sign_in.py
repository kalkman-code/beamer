import ctypes as c
import importlib
import unittest
from unittest.mock import Mock, patch

from core import feature_flags, protocol, secure_desktop
from core.link import LinkEnded
from core.secure_grants import Grant, ServiceGrantPolicy
from core.tests import test_secure_link as links
from core.tests.responder_harness import B, HERE, FakeDesktop, FakeInjector, wait_for

with patch.object(c, "WinDLL", side_effect=lambda *args, **kwargs: Mock(), create=True), \
        patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True):
    worker = importlib.import_module("secure_worker")


class FirstSignInTests(unittest.TestCase):
    dial, connect, enrol = (getattr(links.ServiceKeyLinkTests, name) for name in ("dial", "connect", "enrol"))

    def setUp(self):
        links.ServiceKeyLinkTests.setUp(self)
        self.person = self.enterContext(patch.object(worker.native, "someone_signed_in", return_value=False))
        self.desktop = self.enterContext(patch.object(worker.native, "secure_desktop_available", return_value=True))
        self.enterContext(patch.object(secure_desktop, "_remote_source", return_value=True))

    def start(self, snapshot):
        self.injector = FakeInjector()
        policy = ServiceGrantPolicy(snapshot, lambda: self.settings, app_version="test")
        self.receiver = secure_desktop.create_receiver(policy, injector=self.injector, desktop=FakeDesktop(),
                                                       available=worker.input_available, status_callback=lambda *_: None)
        self.receiver.start(0)
        self.addCleanup(self.receiver.stop)
        self.assertTrue(wait_for(lambda: self.receiver.listening_port is not None))
        self.ports[secure_desktop.SECURE_PORT] = self.receiver.listening_port

    def flag(self, value):
        self.enterContext(patch.object(feature_flags, "SECURE_SIGN_IN_TYPING_ENABLED", value))

    def refused(self):
        with self.assertRaises(LinkEnded):
            self.link._connect_primary(self.side.peer(), "127.0.0.1", 24820, False)
        self.assertEqual((self.receiver.links(), self.injector.seen()), (set(), []))

    def test_on_an_approved_computer_can_type_before_anyone_has_signed_in(self):
        self.assertIs(feature_flags.SECURE_SIGN_IN_TYPING_ENABLED, True)
        self.start(self.enrol())
        self.connect()
        self.link.post(protocol.focus_v6(1, HERE))
        self.assertTrue(wait_for(lambda: self.receiver.owner == B))
        for kind in ("keydown", "keyup"):
            self.link.send_input(protocol.key_msg(kind, "shift"))
        self.assertTrue(wait_for(lambda: self.injector.seen() == [("key", "shift", True), ("key", "shift", False)]))

    def test_off_nothing_is_accepted_until_someone_has_signed_in(self):
        self.flag(False)
        self.start(self.enrol())
        self.refused()
        self.person.return_value = True
        self.connect()

    def test_on_nothing_else_is_trusted(self):
        self.start(self.enrol())
        self.store.save(Grant.issue(self.pair))
        self.refused()
        self.store.saved.clear()
        self.refused()

    def test_on_a_withdrawn_pairing_or_another_desktop_is_refused(self):
        self.start(self.enrol())
        self.desktop.return_value = False
        self.refused()
        self.desktop.return_value = True
        self.settings["peers"] = []
        self.refused()


if __name__ == "__main__":
    unittest.main()
