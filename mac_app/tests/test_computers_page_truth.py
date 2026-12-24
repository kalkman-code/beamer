
import unittest

import tcc_guard  # noqa: F401
import test_crossing_page_machines as fixture
from core import pairing


class ComputersPageTruthTests(fixture.Page):
    def test_connect_with_nothing_paired_does_not_say_saved(self):
        window = self.build([])
        window._select_page("computers")
        window.host_field.setStringValue_("192.0.2.77")
        window.port_field.setStringValue_("25000")
        window.connect_(None)
        self.assertEqual(self.store.current()["peers"], [])
        self.assertEqual(window.message_label.text, "Pair a computer on Computers. Beamer connects automatically.")

    def test_network_help_names_this_mac_s_own_port(self):
        window = self.build([(fixture.BEE, "Bee", "left", {"port": 25999})])
        window._select_page("computers")
        window.panel._toggle_sheet()
        window.panel._toggle_network_help()
        text = window.panel.network_help.text
        self.assertIn(f"TCP connection port {self.controller.own_port}.", text)
        self.assertNotIn("25999", text)

    def test_pair_nearby_says_when_the_network_port_is_taken(self):
        window = self.build([])
        window._select_page("computers")
        identity = self.controller.identity()
        service = pairing.PairingService("Mac", bytes(identity["id"]), identity["platform"], lambda: 24820,
                                         self.controller.book.peers, self.store.add_peer, bind_port=0, tcp_port=0,
                                         announce_to=("127.0.0.1", 9))
        service.error = "[Errno 48] Address already in use"
        window.panel.service = service
        window.panel.pair_nearby()
        self.assertEqual(window.panel.nearby_status_label.text,
                         "Pairing is not available: [Errno 48] Address already in use")
        self.assertEqual(service.nearby_status["state"], "inactive")

    def test_a_new_name_for_this_mac_is_the_one_links_and_pairing_use(self):
        window = self.build([(fixture.BEE, "Bee", "left")])
        window._rename_own("Study Mac")
        self.assertEqual(self.controller.identity()["name"], "Study Mac")


if __name__ == "__main__":
    unittest.main()
