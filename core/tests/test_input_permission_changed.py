import unittest

from core import protocol
from core.tests import responder_harness as harness


class InputPermissionChangedTests(unittest.TestCase):
    def setUp(self):
        self.machine = harness.Machine([harness.entry(harness.B, "Bee")])
        self.granted = True
        self.machine.responder._accessibility_granted = lambda: self.granted
        self.machine.start()
        self.addCleanup(self.machine.stop)
        self.peer = harness.Initiator(self.machine)
        self.addCleanup(self.peer.sock.close)
        self.peer.handshake()

    def heard(self, kind):
        return [message for message in list(self.peer.inbox.queue) if message.get("type") == kind]

    def drive(self):
        self.peer.take()
        self.assertTrue(harness.wait_for(lambda: self.heard(protocol.MSG_ACCEPT)))
        self.peer.key("keydown", "a")
        self.assertTrue(harness.wait_for(lambda: ("key", "a", True) in self.machine.injector.seen()))

    def test_an_idle_owner_is_let_go_and_told_which_permission_is_missing(self):
        self.drive()
        self.granted = False
        self.machine.responder.input_permission_changed()
        self.assertIsNone(self.machine.responder.owner)
        self.assertIn(("key", "a", False), self.machine.injector.seen())
        self.assertTrue(harness.wait_for(lambda: self.heard(protocol.MSG_REFUSE)))
        self.assertEqual(protocol.read_refuse(self.heard(protocol.MSG_REFUSE)[0]),
                         {"route": 1, "why": "not_allowed", "input_permission": "accessibility"})
        self.assertEqual(self.machine.owners[-1], None)
        self.assertFalse(self.peer.closed.is_set())

    def test_an_owner_is_kept_while_the_permission_stands(self):
        self.drive()
        self.machine.responder.input_permission_changed()
        self.assertEqual(self.machine.responder.owner, harness.B)
        self.assertEqual(self.heard(protocol.MSG_REFUSE), [])


if __name__ == "__main__":
    unittest.main()
