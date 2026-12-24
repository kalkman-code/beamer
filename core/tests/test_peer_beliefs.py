
import copy
import logging
import threading
import unittest
from unittest import mock

from core import link as link_module
from core import pairing, peerlist, protocol
from core.tests.responder_harness import B, C, HERE, Machine, entry, wait_for
from core.tests.test_link import Side


class PeerBeliefTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("FORGOTTEN_AFTER_SECONDS", 0.6), ("FORGOTTEN_RETRY_SECONDS", 0.2)):
            patcher = mock.patch.object(link_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def machine(self, *peers):
        machine = Machine(list(peers) or [entry(B, "Near")]).start()
        self.addCleanup(machine.stop)
        return machine

    def dial(self, machine):
        side = Side(machine, linked=True)
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        return side, link

    def refused_for_a_while(self, side, link, seconds=1.5):
        self.assertTrue(wait_for(lambda: side.states and not side.states[-1][0], 3.0), side.states)
        threading.Event().wait(seconds)
        self.assertFalse(link.live())

    def assert_still_paired(self, side, link):
        self.assertIsNone(peerlist.dormant_reason(side.peer()))
        self.assertNotEqual(link.kind, "forgotten")
        self.assertFalse([text for _up, text in side.states if "no longer has this pairing" in text])

    def test_connection_switched_off_there_is_not_blamed_on_the_version(self):
        machine = self.machine()
        side, link = self.dial(machine)
        self.assertTrue(wait_for(lambda: side.ups))
        machine.settings.data["peers"][0]["in_use"] = False
        machine.responder.peers_changed()
        self.refused_for_a_while(side, link)
        self.assert_still_paired(side, link)
        self.assertEqual(link.kind, "closed")
        self.assertIn("Check Computers there.", side.last_text())
        self.assertFalse([text for _up, text in side.states if "Update Beamer" in text])
        machine.settings.data["peers"][0]["in_use"] = True
        self.assertTrue(wait_for(link.live, 3.0))

    def test_a_first_refusal_still_names_the_version(self):
        machine = self.machine(entry(B, "Near", in_use=False))
        side = Side(machine, linked=False)
        side.peer()["linked"] = False
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: link.kind == "unreadable", 3.0), side.states)

    def test_a_locked_computer_still_has_the_pairing(self):
        machine = self.machine()
        available = [True]
        machine.responder._available = lambda: available[0]
        side, link = self.dial(machine)
        self.assertTrue(wait_for(lambda: side.ups))
        available[0] = False
        machine.responder._check_available()
        self.refused_for_a_while(side, link)
        self.assert_still_paired(side, link)
        self.assertFalse(machine.responder.links())
        available[0] = True
        self.assertTrue(wait_for(link.live, 3.0))

    def test_a_computer_that_cannot_save_still_has_the_pairing(self):
        machine = self.machine(entry(B, "Before a rename"))
        machine.responder._book._save = mock.Mock(side_effect=OSError(28, "No space left on device"))
        side, link = self.dial(machine)
        self.refused_for_a_while(side, link)
        self.assert_still_paired(side, link)

    def test_a_removed_pairing_is_still_recognised(self):
        machine = self.machine()
        side, link = self.dial(machine)
        self.assertTrue(wait_for(lambda: side.ups))
        machine.settings.data["peers"] = []
        machine.responder.peers_changed()
        self.assertTrue(wait_for(lambda: link.kind == "forgotten", 4.0), side.states)
        self.assertEqual(side.peer()["dormant_reason"], "forgotten")

    def test_another_computer_at_the_saved_address_is_not_a_removed_pairing(self):
        machine = self.machine(entry(C, "Third"))
        side = Side(machine, linked=True, host_pinned=True)
        link = side.link()
        self.addCleanup(link.stop)
        link.follow([{"name": "Kitchen", "address": "127.0.0.1", "port": machine.port}])
        link.start()
        self.refused_for_a_while(side, link)
        self.assert_still_paired(side, link)
        self.assertEqual(link.kind, "different")
        self.assertIn("Check its address in Computers.", side.last_text())

    def test_the_same_computer_heard_at_the_saved_address_can_have_removed_the_pairing(self):
        machine = self.machine(entry(C, "Third"))
        side = Side(machine, linked=True, host_pinned=True)
        link = side.link()
        self.addCleanup(link.stop)
        link.follow([{"name": "Far", "address": "127.0.0.1", "port": machine.port}])
        link.start()
        self.assertTrue(wait_for(lambda: link.kind == "forgotten", 4.0), side.states)


class RepairKeepsChoicesTests(unittest.TestCase):
    def repaired(self, **choices):
        old = entry(B, "Desk", dormant=True, dormant_reason="forgotten", **choices)
        settings = {"machine_id": protocol.id_text(HERE), "peers": [old], "zones": [], "layout": {}}
        new = pairing.peer_entry(B, "Desk", "macos", 24820, "new", "192.0.2.9", 1790000001)
        peerlist.add_peer(settings, new, copy.deepcopy(old))
        return settings["peers"][0]

    def test_control_switched_off_here_stays_off(self):
        new = self.repaired(allow_drive=False, send=False)
        self.assertIs(new["allow_drive"], False)
        self.assertIs(new["send"], False)

    def test_app_context_shortcut_and_crossing_choices_stay(self):
        context = {"send": False, "receive": False}
        ways = {"edge": False, "thirds": [], "edges": [], "corner": False, "corners": [], "notch": True}
        new = self.repaired(desktop_context=context, jump_key="ctrl+alt+1", shortcut_cycle=False, ways=ways)
        self.assertEqual(new["desktop_context"], context)
        self.assertEqual(new["jump_key"], "ctrl+alt+1")
        self.assertIs(new["shortcut_cycle"], False)
        self.assertEqual(new["ways"]["notch"], True)

    def test_pairing_directly_after_a_group_uses_the_usual_permissions(self):
        new = self.repaired(allow_drive=False, send=False, group_id="0" * 32)
        self.assertIs(new["allow_drive"], True)
        self.assertIs(new["send"], True)
        self.assertNotIn("group_id", new)


if __name__ == "__main__":
    unittest.main()
