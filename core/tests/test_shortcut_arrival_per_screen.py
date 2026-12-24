
import unittest

from core import screen_options
from core.return_edge import Rect
from core.tests.responder_harness import B, FakeDesktop, Initiator, Machine, entry, wait_for

SCREENS = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1280, 1024)]


class ShortcutArrivalTests(unittest.TestCase):
    def arrive(self, cursor, overrides, centering):
        machine = Machine([entry(B, "Mac")], desktop=FakeDesktop(SCREENS, cursor)).start()
        self.addCleanup(machine.stop)
        machine.responder._screen_landing_provider = lambda: overrides
        machine.responder._cursor_centering_provider = lambda: centering
        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake()
        link.take()
        self.assertIsNotNone(link.expect("accept"))
        self.assertTrue(wait_for(lambda: machine.arrivals))
        return machine.desktop.placed

    def test_a_screen_set_to_its_centre_is_centred_though_the_rest_are_not(self):
        self.assertEqual(self.arrive((2000, 500), {"1": "always"}, "off"), [(2560, 512)])
        self.assertEqual(self.arrive((100, 500), {"1": "always"}, "off"), [])

    def test_a_screen_set_to_stay_is_left_though_the_rest_are_centred(self):
        self.assertEqual(self.arrive((2000, 500), {"1": "off"}, "always"), [])
        self.assertEqual(self.arrive((100, 500), {"1": "off"}, "always"), [(960, 540)])


if __name__ == "__main__":
    unittest.main()
