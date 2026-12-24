
import os
import sys
import unittest

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import screen_options
from core.return_edge import Rect
from tests.links_rig import B, Rig

SCREENS = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1280, 1024)]


class ShortcutLandingTests(unittest.TestCase):
    def home(self, cursor, **config):
        rig = Rig(cursor=cursor, monitors=SCREENS, centre_pointer_on_leave=False, **config)
        self.assertTrue(rig.sender.go(B))
        rig.accept_take(B)
        rig.desktop.placed.clear()
        rig.sender.set_redirecting(False)
        rig.flush()
        return rig.desktop.placed

    def test_a_screen_set_to_its_centre_is_centred_though_the_rest_are_not(self):
        chosen = {screen_options.LANDING: {"1": "always"}, "cursor_centering": "off"}
        self.assertEqual(self.home((2000, 500), **chosen), [(2560, 512)])
        self.assertEqual(self.home((100, 500), **chosen), [])

    def test_a_screen_set_to_stay_is_left_though_the_rest_are_centred(self):
        chosen = {screen_options.LANDING: {"1": "off"}, "cursor_centering": "always"}
        self.assertEqual(self.home((2000, 500), **chosen), [])
        self.assertEqual(len(self.home((100, 500), **chosen)), 1)


if __name__ == "__main__":
    unittest.main()
