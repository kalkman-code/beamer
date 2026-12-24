import unittest

from links_rig import B, CAPS, Rig
from core import input_blocked, protocol


class EdgeAfterBlockedWindow(unittest.TestCase):
    def test_the_edge_works_as_soon_as_the_other_computer_says_its_window_closed(self):
        rig = Rig()
        rig.links.caps_of[B] = CAPS | {input_blocked.CAPABILITY}
        self.assertTrue(rig.sender.go(B))
        rig.inbound(B, protocol.refuse_msg(rig.sender._owner.route, "sent_home"))
        rig.sender.tick()
        rig.push()
        self.assertFalse(rig.sender.redirecting)
        rig.alerts.clear()
        rig.inbound(B, input_blocked.clear_message())
        rig.push()
        self.assertEqual(rig.sender.owner, B)
        self.assertEqual(rig.alerts, [])


if __name__ == "__main__":
    unittest.main()
