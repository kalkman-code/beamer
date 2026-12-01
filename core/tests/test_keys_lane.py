"""The keys lane (this patch): a peer's keyboard writing on the responder without owning it.
`keys {on}` switches the lane on and off; keyboard input from the lane's link is injected while
nobody owns the machine, mouse input is not, and held keys are released when the lane stops."""

import time
import unittest

from core import protocol, receiver
from core.tests.responder_harness import B, Initiator, Machine, entry, wait_for


class KeysLaneCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine([entry(B, "Bee")]).start()
        self.addCleanup(self.machine.stop)
        self.link = Initiator(self.machine, B)
        self.addCleanup(self.link.close)
        self.link.handshake()

    def lane(self):
        link = Initiator(self.machine, B)
        self.addCleanup(link.close)
        link.handshake()
        return link

    def injected(self):
        return self.machine.injector.seen()


class LaneOn(KeysLaneCase):
    def test_keyboard_is_injected_without_ownership(self):
        self.link.send(protocol.keys_msg(True))
        seq = self.link.key("keydown", "a")
        self.assertIsNotNone(self.link.acked(seq))
        self.assertIn(("key", "a", True), self.injected())
        seq = self.link.key("keyup", "a")
        self.link.acked(seq)
        self.assertIn(("key", "a", False), self.injected())

    def test_text_is_injected(self):
        self.link.send(protocol.keys_msg(True))
        seq = self.link.input(protocol.text_msg("hi"))
        self.link.acked(seq)
        self.assertIn(("text", "hi"), self.injected())

    def test_mouse_is_not_injected(self):
        self.link.send(protocol.keys_msg(True))
        seq = self.link.input(protocol.mousemove_msg(40, 0))
        self.link.acked(seq)
        self.assertEqual([call for call in self.injected() if call[0] == "move"], [])

    def test_keyboard_is_dropped_before_the_lane_is_on(self):
        seq = self.link.key("keydown", "a")
        self.link.acked(seq)
        self.assertEqual(self.injected(), [])

    def test_keys_off_releases_what_is_held(self):
        self.link.send(protocol.keys_msg(True))
        seq = self.link.key("keydown", "a")
        self.link.acked(seq)
        self.link.send(protocol.keys_msg(False))
        self.assertTrue(wait_for(lambda: ("key", "a", False) in self.injected()))

    def test_the_clipboard_arrives_on_the_lane(self):
        self.link.send(protocol.keys_msg(True))
        self.link.send(protocol.clipboard_msg("typed on the laptop", None))
        self.assertTrue(wait_for(lambda: self.machine.clipboard.text == "typed on the laptop"))

    def test_clipboard_is_dropped_when_the_lane_is_off(self):
        self.link.send(protocol.clipboard_msg("typed on the laptop", None))
        time.sleep(0.3)
        self.assertEqual(self.machine.clipboard.text, "here")

    def test_a_key_held_when_the_link_dies_is_released(self):
        self.link.send(protocol.keys_msg(True))
        seq = self.link.key("keydown", "shift")
        self.link.acked(seq)
        self.link.close()
        self.assertTrue(wait_for(lambda: ("key", "shift", False) in self.injected()))


class LaneAndOwner(KeysLaneCase):
    def test_an_owner_taking_the_pointer_stops_the_lane_and_releases_it(self):
        self.link.send(protocol.keys_msg(True))
        seq = self.link.key("keydown", "a")
        self.link.acked(seq)
        owner = self.lane()
        route = owner.take()
        self.assertEqual(owner.answer(route)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: ("key", "a", False) in self.injected()))
        seq = self.link.key("keydown", "b")
        self.link.acked(seq)
        self.assertNotIn(("key", "b", True), self.injected())


if __name__ == "__main__":
    unittest.main()
