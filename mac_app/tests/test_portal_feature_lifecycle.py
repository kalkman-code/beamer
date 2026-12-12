"""Portal permissions and link renegotiation with inert capture and timer seams."""
import threading
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import portal_feature_mac as portal
from core import protocol, return_edge

PEER = protocol.id_text(bytes([1]) * 16)


class PortalLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(portal.feature_flags, "LIVE_PORTALS_ENABLED", True))
        self.capture = self.enterContext(mock.patch.object(portal, "PortalCapture")).return_value
        self.runtime = self.enterContext(mock.patch.object(portal, "PortalRuntime")).return_value
        self.runtime.enabled, self.runtime.approaching, self.runtime.frame_view = False, False, None
        self.runtime.set_enabled.side_effect = lambda value: setattr(self.runtime, "enabled", bool(value))
        self.timer = self.enterContext(mock.patch.object(portal, "AppTimer")).return_value
        self.outbound, self.inbound = mock.Mock(), mock.Mock()
        self.controller = mock.Mock(links={"out": self.outbound}, _links_lock=threading.RLock(),
            redirecting=False, receiving=False, crossing_paused=False, full_screen_app=None, notch_range=None)
        self.controller.responder._lock = threading.RLock()
        self.controller.responder._links = {"in": self.inbound}
        self.controller.owner.away = False
        self.controller.home_hold.blocks.return_value = False
        self.controller.book.peers.return_value = [dict(id=PEER, platform="macos", port=24820, allow_drive=True)]
        self.controller.book.zones.return_value = []
        self.controller.cfg.crossing = {"glow_style": "glow", "glow": True}
        self.controller.crossing.ways = []
        self.controller._current_displays.return_value = [(0, 0, 1920, 1080)]
        self.settings = {"portal_peek_enabled": False}
        self.tray = mock.Mock(controller=self.controller, _quitting=False)
        self.tray.settings_store.current.side_effect = lambda: self.settings
        self.feature = portal.PortalFeature(self.tray)
        self.addCleanup(self.feature.close)

    def test_local_permission_success_persists_then_renegotiates_existing_links(self):
        self.capture.request_permission.return_value = True
        self.settings["portal_peek_enabled"] = True
        self.feature.change(True)
        self.capture.request_permission.assert_called_once_with()
        self.tray.settings_store.set_portal_peek.assert_called_once_with(True)
        self.assertTrue(self.runtime.enabled)
        self.assertTrue(self.tray.control_window.portal_peek_switch.value)
        self.outbound.drop.assert_called_once_with("Portal screen-sharing preference changed")
        self.inbound.close.assert_called_once_with()

    def test_permission_and_persistence_failures_never_enable_capture_or_drop_links(self):
        for permission_error, save_error in ((True, False), (False, True)):
            with self.subTest(permission_error=permission_error):
                self.capture.request_permission.side_effect = OSError("denied") if permission_error else None
                self.capture.request_permission.return_value = True
                self.tray.settings_store.set_portal_peek.side_effect = OSError("read only") if save_error else None
                self.feature.change(True)
                self.assertFalse(self.runtime.enabled)
                self.assertFalse(self.tray.control_window.portal_peek_switch.value)
        self.capture.set_enabled.assert_called_with(False)
        self.outbound.drop.assert_not_called()
        self.inbound.close.assert_not_called()

    def test_disabling_never_prompts_and_clears_the_saved_capture_preference(self):
        self.feature.change(False)
        self.capture.request_permission.assert_not_called()
        self.tray.settings_store.set_portal_peek.assert_called_once_with(False)
        self.capture.set_enabled.assert_called_once_with(False)
        self.tray.control_window.portal_peek_note.view.setStringValue_.assert_called_once_with("")

    def test_tick_invalidates_snapshot_once_per_geometry_or_style_change(self):
        self.settings["portal_peek_enabled"] = True
        self.feature.tick()
        self.assertEqual(self.feature.monitors, (return_edge.Rect(0, 0, 1920, 1080),))
        self.runtime.leave.assert_called_once_with(force=True)
        self.feature.tick()
        self.runtime.leave.assert_called_once()
        self.controller._current_displays.return_value = [(0, 0, 1280, 720)]
        self.feature.tick()
        self.assertEqual(self.runtime.leave.call_count, 2)
        self.assertEqual(self.runtime.refresh.call_count, 3)

    def test_quitting_does_not_query_displays_or_restart_capture(self):
        self.tray._quitting = True
        self.feature.tick()
        self.controller._current_displays.assert_not_called()
        self.runtime.refresh.assert_not_called()
        self.timer.start.assert_not_called()

    def test_disabled_or_unavailable_geometry_discards_the_previous_snapshot(self):
        self.runtime.approaching = True
        self.feature.tick()
        self.runtime.leave.assert_called_once_with(preserve_arrival=False)
        self.settings["portal_peek_enabled"] = True
        self.controller._current_displays.side_effect = OSError("display removed")
        self.feature.tick()
        self.assertIn(mock.call(force=True), self.runtime.leave.call_args_list)
        self.tray.effects_overlay.portal_peek.assert_called_with(None, None)

    def test_route_models_include_only_ready_peers_and_their_enabled_shapes(self):
        self.controller.notch_range = (900, 1000)
        common = dict(peer=PEER, display=None, target_display=None, target_side=None,
                      contact_span=None, target_span=None, edge="right", corner="top_right",
                      parts=return_edge.PARTS[:1])
        self.controller.crossing.ways = [NS(**common, methods=("corner", "edge", "notch")),
                                          NS(**common, methods=("part",))]
        self.controller._crossing_ready.return_value = True
        models = self.feature.models()
        self.assertEqual([type(model) for _, model in models],
                         [return_edge.CornerPush, return_edge.ReturnEdge, return_edge.SpanEdge, return_edge.PartEdge])
        self.assertTrue(all(peer == PEER for peer, _ in models))
        self.controller._crossing_ready.return_value = False
        self.assertEqual(self.feature.models(), [])
