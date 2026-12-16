"""A Mac driving a locked Windows PC keeps the input there through its desktop switches: the
password box and the sign-in each close the link, and the Mac takes the PC again on the next link
rather than reporting a lost link and bringing the input home (GitHub #65)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import owner, protocol
from test_mac_links import Base


class SecureDesktopResumeTests(Base):
    def setUp(self):
        super().setUp()
        self.refreshed = []
        self.link.refresh = lambda: self.refreshed.append(True)

    def drive(self, **fields):
        self.up(**fields)
        self.controller.set_redirecting(True, edge="left", offset=0.5)
        self.link.arrives(self.controller, protocol.accept_msg(self.controller.owner.route))
        self.link.posted.clear()

    def switch_desktop(self, secure_before):
        self.link._secure_endpoint = secure_before
        self.link.down(self.controller, "Office PC closed the connection", kind="closed")

    def test_the_password_box_and_the_sign_in_keep_the_input_on_the_pc(self):
        self.drive()
        for secure_before in (False, True):
            with self.subTest(secure_before=secure_before):
                self.switch_desktop(secure_before)
                self.assertTrue(self.controller.redirecting)
                self.assertEqual(self.controller.owner.resuming, self.peer)
                self.link._secure_endpoint = not secure_before
                self.up()
                focus = self.focus()
                self.assertEqual(focus["target"], self.peer)
                self.assertNotIn("edge", focus)
                self.link.arrives(self.controller, protocol.accept_msg(self.controller.owner.route))
                self.assertTrue(self.controller.redirecting)
                self.link.posted.clear()
        self.assertEqual(self.alerts, [])
        # Only the secure listener's close is redialled at once; the ordinary one falls back itself.
        self.assertEqual(self.refreshed, [True])

    def test_a_pc_that_does_not_come_back_brings_the_input_home(self):
        self.drive()
        self.switch_desktop(False)
        self.link.down(self.controller, "Office PC refused the connection", kind="refused")
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self.alerts, ["Lost the link to Office PC. If Windows is waiting for a sign-in or permission, use the keyboard on Office PC."])

    def test_locking_closes_the_fallback_too_and_the_pc_is_dialled_again(self):
        self.drive()
        self.switch_desktop(False)
        timers = []

        class Now:
            def __init__(self, seconds, call):
                timers.append(seconds)
                self.call = call
                self.daemon = False

            def start(self):
                self.call()

        with mock.patch("bridge.threading.Timer", Now):
            self.link.down(self.controller, "Office PC closed the connection", kind="closed")
        self.assertEqual(timers, [owner.RESUME_REDIAL])
        self.assertEqual(self.refreshed, [True])
        self.assertTrue(self.controller.redirecting)
        self.link._secure_endpoint = False
        self.up()
        self.assertEqual(self.focus()["target"], self.peer)
        self.assertEqual(self.alerts, [])

    def test_the_wait_ends_as_a_lost_link(self):
        self.drive()
        self.switch_desktop(True)
        self.clock.value += owner.RESUME_WAIT + 0.1
        self.controller._owner_tick()
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self.alerts, ["Lost the link to Office PC. If Windows is waiting for a sign-in or permission, use the keyboard on Office PC."])

    def test_a_mac_or_a_stalled_link_still_comes_home_at_once(self):
        self.drive(platform="macos")
        self.link.down(self.controller, "Office PC closed the connection", kind="closed")
        self.assertFalse(self.controller.redirecting)
        self.alerts.clear()
        self.drive()
        self.link.down(self.controller)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self.alerts, ["Lost the link to Office PC. Check that Beamer is open there. It will reconnect automatically."])
        self.assertEqual(self.refreshed, [])


if __name__ == "__main__":
    unittest.main()
