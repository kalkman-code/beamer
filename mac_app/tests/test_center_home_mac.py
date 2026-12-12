"""#24: the local control `center_home` command centres the Mac's pointer once input is home.

Before, the Mac's DesktopBackend found neither a `center_pointer` on the controller nor a desktop
to measure, so it answered ok and left the pointer where it was.
"""

import unittest
from unittest import mock

from bridge import KVMController
from bridge_fakes import FakeClipboard, FakeClock, FakeQuartz, make_config, quiet_logger, stop_controller
from core.local_control import DesktopBackend, handle_request
from fake_link import FakeLink


class CenterHomeTests(unittest.TestCase):
    def setUp(self):
        FakeQuartz.reset_cursor_spies()
        self.controller = KVMController(
            make_config(), logger=quiet_logger(), quartz=FakeQuartz, clock=FakeClock(),
            clipboard=FakeClipboard(), link_factory=FakeLink, desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, self.controller)
        self.backend = DesktopBackend(self.controller, lambda: [], mac=True)

    def test_center_home_warps_to_the_desktop_centre_without_display_list(self):
        self.assertTrue(handle_request({"command": "center_home"}, self.backend)["ok"])
        self.assertEqual(FakeQuartz.warp_calls[-1:], [(960.0, 540.0)])

    def test_center_home_centres_on_the_main_display(self):
        # CGGetActiveDisplayList puts the main display first.
        displays = [(0.0, 0.0, 1440.0, 900.0), (1440.0, 0.0, 3360.0, 1080.0)]
        with mock.patch.object(self.controller, "_current_displays", return_value=displays):
            self.assertTrue(self.backend.center_home())
        self.assertEqual(FakeQuartz.warp_calls[-1:], [(720.0, 450.0)])

    def test_center_home_does_not_warp_when_input_stays_away(self):
        with mock.patch.object(self.controller, "set_redirecting"), \
                mock.patch.object(type(self.controller), "redirecting", new_callable=mock.PropertyMock,
                                  return_value=True):
            self.assertFalse(self.backend.center_home())
        self.assertEqual(FakeQuartz.warp_calls, [])


if __name__ == "__main__":
    unittest.main()
