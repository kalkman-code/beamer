"""The Mac explains why input returned from a PC that Windows would not let Beamer drive."""

import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bridge
from core import input_blocked, protocol

RIG = protocol.id_text(bytes(range(21, 37)))


class InputBlockedNoticeTests(unittest.TestCase):
    def setUp(self):
        self.controller = object.__new__(bridge.KVMController)
        self.controller.book = SimpleNamespace(group_payload_allowed=lambda *_args: True)
        self.controller.logger = logging.getLogger("uipi1-test")
        self.controller._name_of = lambda peer: "Desk" if peer == RIG else "?"
        self.controller.on_user_alert = mock.Mock()
        self.controller._last_peer = RIG

    def link(self, capable=True):
        return SimpleNamespace(peer_id=RIG, live=lambda: True, post=mock.Mock(),
                               caps={input_blocked.CAPABILITY} if capable else set())

    def test_the_mac_offers_the_capability(self):
        self.assertIn(input_blocked.CAPABILITY, bridge.CAPABILITIES)

    def test_notice_from_the_pc_shows_on_the_mac(self):
        self.controller._link_message(self.link(), input_blocked.message("system", "NVIDIA Container"))
        self.controller.on_user_alert.assert_called_once()
        title, text = self.controller.on_user_alert.call_args.args
        self.assertEqual(title, "Beamer")
        self.assertIn("Your pointer came back from Desk.", text)
        self.assertIn("NVIDIA Container on Desk is a system window", text)

    def test_admin_offer_names_the_pc_once_per_controller_session(self):
        notice = input_blocked.message("admin", "Taskmgr", admin_setting=True)
        with mock.patch.object(bridge.time, "monotonic", side_effect=[10, 70]):
            self.controller._link_message(self.link(), notice)
            self.controller._link_message(self.link(), notice)
        self.controller.on_user_alert.assert_called_once_with(
            "Beamer", "Your pointer came back from Desk. Windows blocked input to an administrator window. "
            "On Desk, choose Restart with admin in Readiness.")

    def test_link_without_the_capability_or_a_bad_message_shows_nothing(self):
        self.controller._link_message(self.link(False), input_blocked.message("system", "x"))
        self.controller._link_message(self.link(), {"type": input_blocked.MESSAGE, "data": {"kind": "lock"}})
        self.controller.on_user_alert.assert_not_called()

    def test_clear_lifts_the_hold_without_an_alert(self):
        owner = mock.Mock()
        self.controller._step = lambda step: step(owner)
        self.controller._link_message(self.link(False), input_blocked.clear_message())
        owner.unblocked.assert_not_called()
        self.controller._link_message(self.link(), input_blocked.clear_message())
        owner.unblocked.assert_called_once_with(RIG)
        self.controller.on_user_alert.assert_not_called()

    def test_a_machine_this_mac_did_not_drive_cannot_raise_it_and_repeats_are_held_back(self):
        self.controller._last_peer = protocol.id_text(bytes(range(40, 56)))
        self.controller._link_message(self.link(), input_blocked.message("system", "x"))
        self.controller.on_user_alert.assert_not_called()
        self.controller._last_peer = RIG
        for _ in range(4):
            self.controller._link_message(self.link(), input_blocked.message("system", "x"))
        self.controller.on_user_alert.assert_called_once()


if __name__ == "__main__":
    unittest.main()
