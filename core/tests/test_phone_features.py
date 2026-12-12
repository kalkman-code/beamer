"""Desktop-only product gates leave saved phone trust intact and unavailable at runtime."""

import copy
import unittest
from unittest import mock

from core import feature_flags, pairing, peerlist, protocol, receiver
from core.desktop_context import DesktopContextFeed


def saved_peer(number, platform="windows", port=24820):
    return pairing.peer_entry(bytes([number]) * 16, "Synthetic peer", platform, port,
                              pairing._b64(bytes([number]) * 32), "192.0.2.10", 100)


class PhoneFeatureGateTests(unittest.TestCase):
    def setUp(self):
        self.gate = mock.patch.object(feature_flags, "PHONE_FEATURES", False)
        self.gate.start()
        self.addCleanup(self.gate.stop)
        self.desktop = saved_peer(2)
        self.phone = saved_peer(3, "ios", 0)
        self.settings = {"peers": [self.desktop, self.phone], "zones": [],
                         "machine_id": protocol.id_text(bytes([1]) * 16)}
        self.before = copy.deepcopy(self.settings)
        self.saved = []
        self.book = receiver.PeerBook(lambda: self.settings, self.saved.append)

    def service(self, **changes):
        options = dict(name="Synthetic desktop", identity=bytes([1]) * 16, platform="windows",
                       port_getter=lambda: 24820, peers=self.book.peers, store=mock.Mock())
        options.update(changes)
        return pairing.PairingService(**options)

    def test_saved_phone_is_not_runtime_trust(self):
        self.assertEqual(self.book.peers(), [self.desktop])
        self.assertEqual(self.book.read(), [self.desktop])
        self.assertIsNone(self.book.find(protocol.key_id(self.phone["token"])))
        self.assertEqual(self.settings, self.before)

    def test_phone_cannot_bypass_filter_through_admission(self):
        outcome, entry = self.book.admit(protocol.key_id(self.phone["token"]), bytes([1]) * 16,
                                        bytes([3]) * 16, {"name": "Changed name"})
        self.assertEqual(outcome, receiver.GONE)
        self.assertIsNone(entry)
        self.assertEqual(self.settings, self.before)
        self.assertEqual(self.saved, [])

    def test_stale_phone_with_a_desktop_port_is_still_ignored(self):
        self.phone["port"] = 24820
        self.assertEqual(self.book.peers(), [self.desktop])

    def test_phone_normalisation_changes_no_saved_field(self):
        self.phone.update(host="192.0.2.3", send=True, side="left", way_back="right")
        before = copy.deepcopy(self.settings)
        self.assertFalse(peerlist.normalise_phones(self.settings))
        self.assertEqual(self.settings, before)

    def test_enabling_product_gate_restores_phone_runtime(self):
        with mock.patch.object(feature_flags, "PHONE_FEATURES", True):
            self.assertEqual(self.book.peers(), [self.desktop, self.phone])
            self.assertEqual(self.book.find(protocol.key_id(self.phone["token"])), self.phone)

    def test_capabilities_keep_desktop_portals_and_drop_phone_offers(self):
        caps = ["files_v1", "portal_peek_v1", "phone_layout_v1", "phone_layout_macros_v1",
                "pointer_style", "desktop_context_v1"]
        self.assertEqual(feature_flags.headless_capabilities(caps), ["files_v1", "portal_peek_v1"])

    def test_phone_beacon_is_never_discovered(self):
        service = self.service()
        beacon = dict(type=pairing.MSG_BEACON, name="Synthetic phone", port=24820,
                      platform="android", pairing=pairing.PAIRING_V3)
        service._note_beacon(beacon, ("192.0.2.3", 24822))
        self.assertEqual(service.machines(), [])

    def test_desktop_beacon_is_still_discovered(self):
        service = self.service()
        beacon = dict(type=pairing.MSG_BEACON, name="Synthetic desktop", port=24820,
                      platform="macos", pairing=pairing.PAIRING_V3)
        service._note_beacon(beacon, ("192.0.2.3", 24822))
        self.assertEqual(len(service.machines()), 1)

    def test_phone_pairing_request_cannot_reach_host_or_store(self):
        service = self.service()
        request = dict(type=pairing.MSG_PAIR_START, platform="ios", port=0, pair="synthetic")
        with mock.patch.object(service.host, "handle") as host:
            reply, paired, fresh = service._host_handle(request, "192.0.2.3", "udp")
        host.assert_not_called()
        service.store.assert_not_called()
        self.assertIsNone(reply)
        self.assertIsNone(paired)
        self.assertFalse(fresh)

    def test_phone_service_does_not_start_discovery(self):
        service = self.service(platform="ios", port_getter=lambda: 0)
        with mock.patch.object(pairing.Discovery, "start") as start:
            service.start()
        start.assert_not_called()

    def test_phone_only_server_cannot_open_a_pairing_listener(self):
        service = self.service(pairing_version=pairing.PAIRING_SERVER)
        with mock.patch.object(service, "_open_listener") as listen:
            with self.assertRaises(pairing.PairingError):
                service.begin_pairing()
        listen.assert_not_called()
        self.assertIsNone(service.code)
        self.assertIsNone(service.qr_text("192.0.2.3"))

    def test_phone_codes_are_unavailable(self):
        service = self.service()
        with mock.patch.object(service, "qr_text") as qr:
            self.assertEqual(service.pocket_qr_texts(), {})
        qr.assert_not_called()

    def test_phone_context_feed_starts_no_collector_or_capture(self):
        server, adapter = mock.Mock(), mock.Mock()
        feed = DesktopContextFeed(server, adapter)
        with mock.patch("core.desktop_context.threading.Thread") as thread:
            feed.start()
        thread.assert_not_called()
        self.assertIsNone(feed._thread)
        server.context_targets.assert_not_called()
        adapter.snapshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
