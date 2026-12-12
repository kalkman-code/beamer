"""Receiver lifecycle and dispatch without opening a listener or injecting input."""
import threading
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from core import protocol
import windows_input as inbound

PEER = bytes([1]) * 16
OTHER = bytes([2]) * 16
PHONE = bytes([3]) * 16


class ReceiverLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.controller = mock.Mock(driver=None, receiving=False, own_port=24820,
                                    _peers_up={}, notch_range=None)
        self.controller.cfg = NS(pointer_speed=1.0, scroll_speed=1.0, reverse_scroll=False,
                                 keyboard_source="local", pointer_source="local",
                                 independent_sources=False, crossing={})
        self.controller.book.lock = threading.RLock()
        self.raw = {"peers": [{"id": protocol.id_text(PEER), "platform": "windows", "port": 24820,
                                "token": protocol.id_text(bytes(range(32))), "in_use": True}], "zones": []}
        self.controller.book._load.side_effect = lambda: self.raw
        self.controller.book.peers.side_effect = lambda: self.raw["peers"]
        self.controller.book.group_runtime = None
        self.controller.identity.return_value = {"id": OTHER}
        self.awake_factory = self.enterContext(mock.patch.object(inbound, "ReceiveAwake"))
        self.server = self.enterContext(mock.patch.object(inbound, "LinkResponder")).return_value
        self.server.input_scale = None
        self.server.listening = False
        self.server.links.return_value = []
        self.log = mock.Mock()
        self.wire = inbound.WindowsInput(self.controller, logger=self.log)

    def test_listener_reuses_unchanged_geometry_and_rearms_only_changed_peer_policy(self):
        self.wire.sync(self.controller.cfg)
        self.server.start.assert_called_once_with(24820)
        self.server.listening = True
        original_scale = self.server.input_scale
        self.wire.sync(self.controller.cfg)
        self.server.rearm.assert_not_called()
        self.assertIs(self.server.input_scale, original_scale)
        self.raw["peers"][0]["in_use"] = False
        self.wire.sync(self.controller.cfg)
        self.server.peers_changed.assert_called_once_with()
        self.server.rearm.assert_called_once_with()
        self.controller.cfg.scroll_speed = 2.0
        self.wire.sync(self.controller.cfg)
        self.assertIsNot(self.server.input_scale, original_scale)
        self.server.start.assert_called_once()

    def test_speed_change_tells_the_app_once_and_a_failing_callback_leaves_the_listener_running(self):
        calls = []
        self.wire.speeds_callback = lambda: calls.append("speeds")
        self.wire.sync(self.controller.cfg)
        self.wire.sync(self.controller.cfg)
        self.assertEqual(calls, ["speeds"])
        self.controller.cfg.pointer_speed = 2.5
        self.wire.sync(self.controller.cfg)
        self.assertEqual(calls, ["speeds", "speeds"])
        self.wire.speeds_callback = mock.Mock(side_effect=OSError("link closed"))
        self.controller.cfg.reverse_scroll = True
        self.controller.own_port = 24821
        self.wire.sync(self.controller.cfg)
        self.server.start.assert_called_with(24821)

    def test_port_change_stops_old_listener_before_starting_new_one(self):
        self.wire.sync(self.controller.cfg)
        self.server.reset_mock()
        self.controller.own_port = 24821
        self.wire.sync(self.controller.cfg)
        self.assertEqual(self.server.mock_calls[:2], [mock.call.input_sources_changed(), mock.call.stop()])
        self.server.start.assert_called_once_with(24821)

    def test_start_failure_is_reported_and_can_be_retried(self):
        self.server.start.side_effect = OSError("port unavailable")
        self.wire.sync(self.controller.cfg)
        self.log.exception.assert_called_once()
        self.server.start.side_effect = None
        self.wire.sync(self.controller.cfg)
        self.assertEqual(self.server.start.call_count, 2)

    def test_stop_releases_remote_keys_and_clears_receiving_even_if_release_fails(self):
        with mock.patch.object(inbound.input_injector_mac, "release_all", side_effect=OSError("unavailable")) as release:
            self.wire.stop()
        self.server.stop.assert_called_once_with()
        self.awake_factory.return_value.close.assert_called_once_with()
        self.controller.set_receiving.assert_called_once_with(False)
        release.assert_called_once_with()
        self.log.exception.assert_called_once()
        self.assertIsNone(self.wire._running_for)

    def test_owner_changes_update_wake_assertion_and_report_only_a_changed_driver(self):
        self.wire._on_owner(PEER)
        self.awake_factory.return_value.update.assert_called_with(True)
        self.assertEqual(self.controller.driver, protocol.id_text(PEER))
        self.controller.set_receiving.assert_called_with(True)
        self.controller.on_status_change.assert_called_once_with()
        self.wire._on_owner(PEER)
        self.controller.on_status_change.assert_called_once()
        self.wire._on_owner(None)
        self.assertIsNone(self.controller.driver)
        self.awake_factory.return_value.update.assert_called_with(False)

    def test_peer_settings_ignores_phone_links_and_unknown_capabilities(self):
        self.raw["peers"].append({"id": protocol.id_text(PHONE), "platform": "ios", "port": 0})
        self.server.links.return_value = [PHONE, PEER]
        self.server.caps_of.side_effect = lambda peer: {"settings"} if peer == PHONE else None
        self.assertIsNone(self.wire.peer_settings)
        self.server.caps_of.side_effect = lambda peer: set()
        self.assertFalse(self.wire.peer_settings)
        self.server.caps_of.side_effect = lambda peer: {"settings"}
        self.assertTrue(self.wire.peer_settings)

    def test_settings_callback_accepts_only_a_paired_desktop(self):
        callback = self.wire.settings_callback = mock.Mock()
        self.wire._on_settings(PHONE, {"on": True})
        callback.assert_not_called()
        self.wire._on_settings(PEER, {"on": True})
        callback.assert_called_once_with({"on": True}, protocol.id_text(PEER))

    def test_missing_callbacks_are_safe_and_pointer_refusal_is_preserved(self):
        self.wire._on_phone_layout(PEER, {"type": "layout"})
        self.wire._on_settings(PEER, {})
        self.wire._on_arrangement(PEER, {})
        self.assertFalse(self.wire._on_pointer_style({"style": "dot"}))
        self.wire.pointer_style_callback = lambda state: False
        self.assertFalse(self.wire._on_pointer_style({"style": "dot"}))
        self.wire.pointer_style_callback = lambda state: None
        self.assertTrue(self.wire._on_pointer_style({"style": "dot"}))

    def test_pairing_callback_persists_peer_ids_before_notifying_presentation(self):
        calls = mock.Mock()
        calls.attach_mock(self.controller.book.store_paired, "store")
        self.wire.paired_callback = calls.notify
        self.wire._on_paired(PEER, [OTHER])
        args = (protocol.id_text(PEER), [protocol.id_text(OTHER)])
        self.assertEqual(calls.mock_calls, [mock.call.store(*args), mock.call.notify(*args)])

    def test_inbound_link_updates_group_route_and_skips_reset_while_outbound_is_live(self):
        group = self.controller.book.group_runtime = mock.Mock()
        link = self.controller._peers_up[protocol.id_text(PEER)] = mock.Mock()
        link.live.return_value = True
        self.wire._on_link(PEER, False)
        group.connection.assert_called_once_with(PEER, False, self.server.group_caps_of.return_value, route="inbound")
        self.controller.reset_desk_peer.assert_not_called()
        self.controller.file_link_changed.assert_called_once_with(PEER, False)
        link.live.return_value = False
        self.wire._on_link(PEER, False)
        self.controller.reset_desk_peer.assert_called_once_with(protocol.id_text(PEER))

    def test_arrangement_dispatch_preserves_the_optional_way_back_author(self):
        callback = self.wire._arrangement_callback = mock.Mock()
        payload = {"edge": "left", "set_at": 7, "by": OTHER, "way_back": "right", "way_back_by": PEER}
        self.wire._on_arrangement(PEER, payload)
        callback.assert_called_once_with(protocol.id_text(PEER), "left", 7, protocol.id_text(OTHER),
                                         "right", protocol.id_text(PEER))
