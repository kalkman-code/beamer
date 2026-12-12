"""The Wi-Fi pause (AWDL) hint on the Mac: the route check, the controller's hook and property, and
the Readiness page line that appears and clears. The detector itself is core/tests/test_wifi_pauses.

    cd mac_app && PYTHONPATH=tests .venv/bin/python -m unittest tests.test_wifi_pause_hint
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hardware_mac
from bridge import KVMController
from bridge_fakes import PAIRED_TOKEN, FakeClipboard, FakeClock, FakeQuartz, make_config, quiet_logger, stop_controller
from fake_link import FakeLink, bring_up


class RouteCheck(unittest.TestCase):
    def check(self, interface="en0", kind=hardware_mac.IFRTYPE_FUNCTIONAL_WIFI_INFRA, awdl=True):
        with mock.patch.object(hardware_mac, "_interface_table",
                               return_value=({"192.0.2.5": interface} if interface else {}, {})), \
                mock.patch.object(hardware_mac, "_functional_type", return_value=kind) as functional, \
                mock.patch.object(hardware_mac, "_media_active", return_value=awdl) as media:
            result = hardware_mac.wifi_with_awdl_at("192.0.2.5")
        return result, functional, media

    def test_wifi_with_awdl_active(self):
        result, functional, media = self.check()
        self.assertIs(result, True)
        self.assertEqual(functional.call_args.args[1], "en0")
        self.assertEqual(media.call_args.args[1], "awdl0")

    def test_ethernet(self):
        self.assertIs(self.check(kind=2)[0], False)

    def test_awdl_inactive(self):
        self.assertIs(self.check(awdl=False)[0], False)

    def test_an_unknown_interface(self):
        self.assertIs(self.check(interface=None)[0], False)

    def test_a_failing_ioctl_is_unknown_not_an_error(self):
        with mock.patch.object(hardware_mac, "_functional_type", side_effect=OSError(6, "Device not configured")):
            self.assertIs(hardware_mac.wifi_with_awdl_at("192.0.2.5"), False)

    def test_no_address(self):
        self.assertIs(hardware_mac.wifi_with_awdl_at(""), False)

    def test_the_real_ioctls_read_this_macs_interfaces(self):
        """Read only: what `ifconfig -v` prints as "type" and "status". A wrong request number or
        offset would read awdl0 as something other than AWDL, or loopback as something else."""
        import socket
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(probe.close)
        self.assertEqual(hardware_mac._functional_type(probe, "lo0"), 1)   # IFRTYPE_FUNCTIONAL_LOOPBACK
        self.assertIs(hardware_mac.wifi_with_awdl_at("127.0.0.1"), False)
        try:
            socket.if_nametoindex("awdl0")
        except OSError:
            self.skipTest("this Mac has no awdl0")
        self.assertEqual(hardware_mac._functional_type(probe, "awdl0"), 4)  # IFRTYPE_FUNCTIONAL_WIFI_AWDL
        self.assertIn(hardware_mac._media_active(probe, "awdl0"), (True, False))


class WatchedLink(FakeLink):
    def __init__(self, *args, wifi_check=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.wifi_check = wifi_check
        self.wifi_pauses = False


class ControllerHook(unittest.TestCase):
    def controller(self, **kwargs):
        controller = KVMController(
            make_config(PAIRED_TOKEN), logger=quiet_logger(), quartz=FakeQuartz, clock=FakeClock(),
            clipboard=FakeClipboard("hello"), desktop_bounds=lambda: (0, 0, 1920, 1080), **kwargs)
        self.addCleanup(stop_controller, controller)
        return controller

    def test_each_link_is_handed_the_check(self):
        check = lambda host: True
        self.assertIs(self.controller(link_factory=WatchedLink, wifi_check=check)._primary_link.wifi_check, check)

    def test_no_check_is_not_passed_to_links_that_do_not_take_one(self):
        self.assertIsNotNone(self.controller(link_factory=FakeLink)._primary_link)

    def test_the_peer_named_is_the_one_whose_link_pauses(self):
        controller = self.controller(link_factory=WatchedLink, wifi_check=lambda host: True)
        link = bring_up(controller)
        self.assertIsNone(controller.wifi_pause_peer)
        link.wifi_pauses = True
        self.assertEqual(controller.wifi_pause_peer, "Office PC")
        link.down(controller)
        self.assertIsNone(controller.wifi_pause_peer)


class ReadinessHint(unittest.TestCase):
    def setUp(self):
        from design_offscreen import offscreen_control_window
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_the_hint_appears_under_the_link_state_and_clears(self):
        from design_offscreen import settle
        control = self.control
        control._select_page("readiness")
        link = bring_up(control.controller)
        control.refresh()
        settle(control.window)
        hint = control.wifi_hint
        self.assertTrue(hint.view.isHiddenOrHasHiddenAncestor())
        panel = control.readiness_panels["link"]
        self.assertTrue(hint.view.isDescendantOf_(panel.view))
        link.wifi_pauses = True
        control.refresh(timed=True)
        settle(control.window)
        self.assertFalse(hint.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(hint.ink, "amber")
        self.assertIn("Wi-Fi pauses are delaying input to Office PC.", hint.text)
        for words in ("AirDrop and AirPlay Receiver can share this Mac's Wi-Fi radio.",
                      "Set AirDrop to Contacts Only or No One and turn off AirPlay Receiver in System Settings > General > AirDrop & Continuity, or use Ethernet.",
                      "A router on 5 GHz channel 44 or 149 can reduce them."):
            self.assertIn(words, hint.text)
        # Changing the router channel reduced the pauses without eliminating them.
        self.assertNotRegex(hint.text, r"(channel|router)[^.]*(fix|stop|remove|cure)")
        self.assertGreater(hint.view.frame().size.height, 0)
        state = control.state_detail.view
        self.assertLess(hint.view.convertRect_toView_(hint.view.bounds(), None).origin.y,
                        state.convertRect_toView_(state.bounds(), None).origin.y)
        link.wifi_pauses = False
        control.refresh(timed=True)
        settle(control.window)
        self.assertTrue(hint.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(hint.text, "")


if __name__ == "__main__":
    unittest.main()
