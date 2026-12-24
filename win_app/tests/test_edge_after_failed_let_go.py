import threading
import unittest

from links_rig import B, Rig


class EdgeAfterFailedLetGo(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(cursor=(0, 500))
        self.sender = self.rig.sender
        self.rig.driven = True
        self.reachable = True

        def send_home():
            self.rig.driven = not self.reachable
            return self.reachable

        self.sender.send_peer_home = send_home

    def push(self):
        for _ in range(4):
            self.sender.on_motion(-30, 0)
        for thread in threading.enumerate():
            if thread.name == "Beamer-links-home":
                thread.join(5)

    def test_the_edge_works_after_the_move_that_followed_the_let_go_was_refused(self):
        self.sender.hold_input = lambda _keyboard, _pointer: self.rig.driven
        self.push()
        self.assertFalse(self.sender.redirecting)
        self.sender.hold_input = lambda _keyboard, _pointer: True
        self.push()
        self.assertEqual(self.sender.owner, B)

    def test_the_edge_works_after_the_driver_could_not_be_reached(self):
        self.reachable = False
        self.push()
        self.assertFalse(self.sender.redirecting)
        self.rig.driven = False
        self.push()
        self.assertEqual(self.sender.owner, B)


if __name__ == "__main__":
    unittest.main()
