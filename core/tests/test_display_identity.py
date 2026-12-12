import unittest
from types import SimpleNamespace

from core import display_identity, input_sources, node_overview, pairing, peerlist, protocol


class DisplayIdentityTests(unittest.TestCase):
    def test_explicit_fields_keep_real_address_only_when_visible(self):
        name, address = "example-host", "192.0.2.10"
        self.assertEqual(display_identity.present(name, address, hide=False, neutral="This PC"),
                         (name, address))
        self.assertEqual(display_identity.present(name, address, hide=True, neutral="This PC"),
                         ("This PC", ""))

    def test_status_masks_exact_names_fully_qualified_names_and_addresses(self):
        message = ("Wake Example-Host.example.invalid at [2001:db8::1]:24820 "
                   "(192.0.2.10, 00:00:5e:00:53:02), then wait until 10:24:50.")
        names = ("example-host", "example")
        self.assertEqual(display_identity.redact(message, False, names), message)
        self.assertEqual(display_identity.redact(message, True, names),
                         "Wake ••• at ••• (•••, •••), then wait until 10:24:50.")

    def test_status_masks_unpadded_mac_and_whole_endpoints(self):
        message = "Error:2001:db8::1 at example-host:24820 via 192.0.2.10:24820 (MAC 2:0:0:0:0:1)."
        self.assertEqual(display_identity.redact(message, True, ("example-host",)),
                         "Error:••• at ••• via ••• (MAC •••).")

    def test_hidden_pairing_diagnostics_mask_an_unlisted_hostname_and_lan_ip(self):
        message = "Could not bind 192.0.2.5 for pairing-fixture.example."
        shown = display_identity.redact(message, True)
        self.assertNotIn("192.0.2.5", shown)
        self.assertNotIn("pairing-fixture.example", shown)

    def test_status_keeps_words_that_only_contain_the_hostname(self):
        self.assertEqual(display_identity.redact("example-hosted meets example-host.", True, ("example-host",)),
                         "example-hosted meets •••.")

    def test_neutral_paired_names_keep_the_computers_distinct(self):
        peers = [
            dict(token="phone", id="phone", name="example-phone", platform="ios", port=0),
            dict(token="first", id="one", name="example-host", label="Example desk", host="192.0.2.10"),
            dict(token="second", id="two", name="example-other", host="192.0.2.11"),
        ]
        self.assertEqual(peerlist.labels(peers), {"phone": "example-phone", "first": "Example desk", "second": "example-other"})
        self.assertEqual(peerlist.labels(peers, hide=True), {"phone": "Phone 1", "first": "Computer 2", "second": "Computer 3"})
        self.assertEqual(peerlist.label_for(peers, host="192.0.2.11", hide=True), "Computer 3")

    def test_pairing_messages_keep_state_without_echoing_discovered_identity(self):
        entry = dict(name="example-host", label="192.0.2.10")
        self.assertEqual(peerlist.host_outcome_text("paired", entry), "Paired with 192.0.2.10.")
        self.assertEqual(peerlist.host_outcome_text("paired", entry, hide=True), "Paired with another computer.")
        error = pairing.PairingError(pairing.ERROR_NOT_PAIRING)
        self.assertIn("is not showing a code", peerlist.pairing_error_text(error, "example-host", hide=True))
        self.assertNotIn("example-host", peerlist.pairing_error_text(error, "example-host", hide=True))

    def test_input_source_choices_keep_unavailable_state_and_peer_id(self):
        ident = protocol.id_text(bytes(range(16)))
        peers = [dict(id=ident, name="example-host", host="192.0.2.10", in_use=False)]
        self.assertEqual(input_sources.choices(peers, [ident], hide=True)[-1],
                         (ident, "Computer 2 — unavailable"))

    def test_node_offer_uses_a_neutral_name_and_keeps_the_original_offer(self):
        offer = dict(peer_id="one")
        session = SimpleNamespace(overview_offers=lambda: [offer])
        peers = [dict(id="one", name="example-host", host="192.0.2.10")]
        state = node_overview.snapshot(session, dict(peers=peers, hide_addresses=True))
        self.assertEqual(state.caption, "Let Computer 2 control this computer")
        self.assertIs(state.offer, offer)
