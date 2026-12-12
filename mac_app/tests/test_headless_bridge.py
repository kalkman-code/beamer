"""Explicit headless-viewer hooks in the Mac bridge."""

from types import SimpleNamespace
import unittest
from unittest import mock

import bridge as bridge_module
from bridge_fakes import FakeClock, FakeQuartz, make_config, PAIRED_TOKEN
from core import protocol
from fake_link import PEER_ID, FakeLink
from test_bridge import make_controller


class Runtime:
    local_input_suppressed = True

    def __init__(self):
        self.begins = []
        self.inputs = []
        self.emergencies = []

    def begin(self, route, offer, **kwargs):
        self.begins.append((route, offer, kwargs))
        return True

    def input(self, message):
        self.inputs.append(message)

    def emergency(self, reason):
        self.emergencies.append(reason)


class HeadlessBridgeTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.controller = make_controller(self.clock, cleanup=self.addCleanup)
        self.addCleanup(self.controller.stop_event.set)

    def test_service_is_injected_without_advertising_it_by_default(self):
        service = object()
        seen = []

        def factory(token, book, identity, **kwargs):
            seen.append(kwargs.get("headless_service"))
            kwargs.pop("headless_service", None)
            return FakeLink(token, book, identity, **kwargs)

        controller = make_controller(self.clock, make_config(PAIRED_TOKEN),
                                     link_factory=factory, headless_service=service, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        self.assertIs(controller.headless_service, service)
        self.assertEqual(seen, [service])
        self.assertNotIn("headless_display_v1", bridge_module.CAPABILITIES)

    @mock.patch.object(bridge_module.feature_flags, "HEADLESS_ENABLED", True)
    def test_local_session_install_is_explicit_and_uses_a_fail_closed_source_factory(self):
        self.assertIsNone(self.controller.headless_service)
        self.assertNotIn("headless_display_v1", self.controller.identity()["caps"])
        coordinator = SimpleNamespace(service=object(), tick=lambda: None, stop=lambda: None)
        config = {
            "role": "source", "peer_id": protocol.id_text(PEER_ID),
            "mode": {"width": 1920, "height": 1080,
                     "visible": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                     "scale": 1, "codec": "hevc", "profile": "main", "level": "4.1",
                     "cadence": 30, "rate_bps": 5_000_000,
                     "max_access_unit": 4 * 1024 * 1024, "colour": "bt709-sdr420-8"},
            "source_display": "0", "side": "right", "contact_span": [0.0, 1.0],
            "target_span": [0.0, 1.0],
        }
        grants = SimpleNamespace(permits=lambda _viewer: False, authorise=lambda *_a, **_k: None,
                                 revoke=lambda *_a, **_k: None)
        with (mock.patch("core.headless_runtime.SessionCoordinator", return_value=coordinator) as build,
              mock.patch.object(type(self.controller), "input_ready", new_callable=mock.PropertyMock,
                                return_value=True),
              mock.patch.object(self.controller, "_headless_local_context",
                                return_value={"logged_in": False, "unlocked": False,
                                              "paused": True, "session_id": ""})):
            self.assertTrue(self.controller.install_headless_session(config, grants))
        self.assertIs(self.controller.headless_service, coordinator)
        self.assertIn("headless_display_v1", self.controller.identity()["caps"])
        self.assertEqual(build.call_args.kwargs["role"], "source")
        self.assertEqual(build.call_args.kwargs["local_context"](), {
            "logged_in": False, "unlocked": False, "paused": True, "session_id": ""})
        self.assertFalse(build.call_args.kwargs["source_factory"].allow_create)
        responder = SimpleNamespace(rearm=mock.Mock())
        self.controller.responder = responder
        build.call_args.kwargs["on_source_unsafe"]()
        responder.rearm.assert_called_once_with()

    @mock.patch.object(bridge_module.feature_flags, "HEADLESS_ENABLED", True)
    def test_runtime_uses_the_accepted_socket_from_the_injected_service(self):
        service = mock.Mock()
        sock = mock.Mock()
        service.socket_for.return_value = sock
        self.controller.headless_service = service
        viewer = object()
        with (mock.patch("headless_viewer.HeadlessViewer", return_value=viewer),
              mock.patch("core.headless_runtime.ViewerRuntime", return_value="runtime") as runtime):
            result = self.controller.create_headless_viewer_runtime(
                object(), object(), service_key="authenticated-link")
        self.assertEqual(result, "runtime")
        service.socket_for.assert_called_once_with("authenticated-link", False)
        self.assertIs(runtime.call_args.kwargs["sock"], sock)

    @mock.patch.object(bridge_module.feature_flags, "HEADLESS_ENABLED", True)
    def test_viewer_runtime_schedules_native_work_on_the_appkit_queue(self):
        callback = mock.Mock()
        queued = []
        with (mock.patch("headless_viewer.HeadlessViewer", return_value=object()),
              mock.patch("core.headless_runtime.ViewerRuntime", return_value="runtime") as runtime,
              mock.patch.object(bridge_module.AppHelper, "callAfter",
                                side_effect=lambda fn: queued.append(fn))):
            self.assertEqual(self.controller.create_headless_viewer_runtime(object(), object()), "runtime")
            schedule_native = runtime.call_args.kwargs["schedule_native"]
            schedule_native(callback)
        self.assertEqual(len(queued), 1)
        self.assertIs(queued[0], callback)

    @mock.patch.object(bridge_module.feature_flags, "HEADLESS_ENABLED", True)
    def test_viewer_coordinator_uses_coalesced_ui_pump_and_stops_after_app_stop(self):
        coordinator = SimpleNamespace(service=object(), tick=mock.Mock(), stop=mock.Mock())
        config = {
            "role": "viewer", "peer_id": protocol.id_text(PEER_ID),
            "mode": {"width": 1920, "height": 1080,
                     "visible": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                     "scale": 1, "codec": "hevc", "profile": "main", "level": "4.1",
                     "cadence": 30, "rate_bps": 5_000_000,
                     "max_access_unit": 4 * 1024 * 1024, "colour": "bt709-sdr420-8"},
            "source_display": "0", "side": "right", "contact_span": [0.0, 1.0],
            "target_span": [0.0, 1.0],
        }
        grants = SimpleNamespace(permits=lambda _viewer: False, authorise=lambda *_a, **_k: None)
        callbacks = []
        with (mock.patch("core.headless_runtime.SessionCoordinator", return_value=coordinator),
              mock.patch.object(type(self.controller), "input_ready", new_callable=mock.PropertyMock,
                                return_value=True),
              mock.patch.object(self.controller, "_headless_local_context", return_value={}),
              mock.patch.object(bridge_module.AppHelper, "callLater",
                                side_effect=lambda delay, fn: callbacks.append((delay, fn)))):
            self.assertTrue(self.controller.install_headless_session(config, grants))
            self.assertEqual(len(callbacks), 1)
            self.assertAlmostEqual(callbacks[0][0], 1 / 120)
            callbacks.pop(0)[1]()
            coordinator.tick.assert_called_once_with()
            self.assertEqual(len(callbacks), 1)
            self.assertAlmostEqual(callbacks[0][0], 1 / 120)

            self.controller._headless_emergency = mock.Mock()
            self.controller.local_actions.cancel = mock.Mock()
            self.controller.idle_pointer.cancel = mock.Mock()
            self.controller._return_local = mock.Mock()
            self.controller.cancel_beam_capture = mock.Mock()
            self.controller.file_transfers.close = mock.Mock()
            self.controller.stop()
            callbacks.pop(0)[1]()
        coordinator.tick.assert_called_once_with()
        self.assertEqual(callbacks, [])

    def test_local_session_lock_releases_input_and_preserves_authenticated_attachment(self):
        events = []
        service = SimpleNamespace(suspend=lambda: events.append("suspend"))
        self.controller.headless_service = service
        with (mock.patch.object(bridge_module.input_injector_mac, "release_all",
                                side_effect=lambda: events.append("release")),
              mock.patch.object(bridge_module.AppHelper, "callAfter",
                                side_effect=lambda callback, reason: events.append((callback, reason)))):
            self.controller._headless_session_lock_event("screen_locked")
        self.assertEqual(events[0:2], ["release", "suspend"])
        self.assertEqual(events[2][1], "screen_locked")

    def test_viewer_emergency_suspends_service_without_detaching_links(self):
        runtime = Runtime()
        service = mock.Mock()
        self.controller.headless_service = service
        self.controller._headless_runtime = runtime
        self.controller._headless_route = {"zone": {"peer": PEER_ID.hex()}}
        self.assertTrue(self.controller._headless_emergency("screen_locked"))
        self.assertEqual(runtime.emergencies, ["screen_locked"])
        service.suspend.assert_called_once_with()
        service.stop.assert_not_called()

    def test_route_factory_matches_hex_offer_identity_to_crossing_peer_identity(self):
        config = {"peer_id": protocol.id_text(PEER_ID), "source_display": "0", "side": "right",
                  "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}
        mode = {"codec": "hevc", "width": 1920}
        offer = {"source": PEER_ID.hex(), "mode": mode, "display": "remote-output"}
        bounds = SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                 size=SimpleNamespace(width=1920, height=1080))
        with (mock.patch.object(bridge_module.desktop_mac, "display_ids", return_value=[42]),
              mock.patch.object(self.controller.quartz, "CGDisplayBounds", return_value=bounds,
                                create=True),
              mock.patch.object(self.controller, "_headless_safe_area_bounds",
                                return_value=(0, 0, 1920, 1080)),
              mock.patch.object(self.controller, "_headless_crossing_ready", return_value=True)):
            route = self.controller._headless_route_for_offer(config, mode, offer)
        self.assertEqual(route["zone"]["peer"], protocol.id_text(PEER_ID))
        offer["source"] = bytes(b"Z" * 16).hex()
        with mock.patch.object(self.controller, "_headless_crossing_ready", return_value=True):
            self.assertIsNone(self.controller._headless_route_for_offer(config, mode, offer))

    def test_route_factory_uses_safe_area_bounds_for_the_viewer_output(self):
        config = {"peer_id": protocol.id_text(PEER_ID), "source_display": "0", "side": "right",
                  "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}
        mode = {"codec": "hevc", "width": 3456}
        offer = {"source": PEER_ID.hex(), "mode": mode, "display": "remote-output"}
        bounds = SimpleNamespace(origin=SimpleNamespace(x=0, y=1117),
                                 size=SimpleNamespace(width=1728, height=1117))
        frame = SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                size=SimpleNamespace(width=1728, height=1117))
        insets = SimpleNamespace(top=32, left=0, bottom=0, right=0)
        screen = SimpleNamespace(deviceDescription=lambda: {"NSScreenNumber": 42},
                                 frame=lambda: frame, safeAreaInsets=lambda: insets)
        appkit = SimpleNamespace(NSScreen=SimpleNamespace(screens=lambda: [screen]))
        captured = {}

        def compile_route(**kwargs):
            captured.update(kwargs)
            return {"route": {"return_zone": {}, "overlay_lease": {}}}

        with (mock.patch.dict("sys.modules", {"AppKit": appkit}),
              mock.patch.object(bridge_module.desktop_mac, "display_ids", return_value=[42]),
              mock.patch.object(self.controller.quartz, "CGDisplayBounds", return_value=bounds,
                                create=True),
              mock.patch.object(self.controller, "_headless_crossing_ready", return_value=True),
              mock.patch("core.headless_routes.compile_route", side_effect=compile_route)):
            self.assertIsNotNone(self.controller._headless_route_for_offer(config, mode, offer))
        self.assertEqual(captured["displays"]["0"], {"x": 0, "y": 1149, "w": 1728, "h": 1085})

    def test_output_descriptor_generation_tracks_safe_area_changes(self):
        bounds = SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                 size=SimpleNamespace(width=1728, height=1117))
        frame = SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                size=SimpleNamespace(width=1728, height=1117))
        insets = SimpleNamespace(top=32, left=0, bottom=0, right=0)
        screen = SimpleNamespace(deviceDescription=lambda: {"NSScreenNumber": 42},
                                 frame=lambda: frame, safeAreaInsets=lambda: insets)
        appkit = SimpleNamespace(NSScreen=SimpleNamespace(screens=lambda: [screen]))
        with (mock.patch.dict("sys.modules", {"AppKit": appkit}),
              mock.patch.object(bridge_module.desktop_mac, "display_ids", return_value=[42]),
              mock.patch.object(self.controller.quartz, "CGDisplayIsActive", return_value=True,
                                create=True),
              mock.patch.object(self.controller.quartz, "CGDisplayPixelsWide", return_value=3456,
                                create=True),
              mock.patch.object(self.controller.quartz, "CGDisplayPixelsHigh", return_value=2234,
                                create=True),
              mock.patch.object(self.controller.quartz, "CGDisplayBounds", return_value=bounds,
                                create=True)):
            first = self.controller._headless_output_descriptor("0")
            first_generation = first["generation"]
            insets.top = 40
            second = self.controller._headless_output_descriptor("0")
        self.assertNotEqual(first["safe_area_insets"], second["safe_area_insets"])
        self.assertGreater(second["generation"], first_generation)

    def test_raw_coregraphics_display_id_resolves_only_to_its_active_current_index(self):
        with (mock.patch.object(bridge_module.desktop_mac, "display_ids", return_value=[11, 42]),
              mock.patch.object(self.controller.quartz, "CGDisplayIsActive",
                                side_effect=lambda display_id: display_id == 42, create=True)):
            self.assertEqual(bridge_module.desktop_mac.display_index_for_id("42", self.controller.quartz), "1")
            self.assertIsNone(bridge_module.desktop_mac.display_index_for_id("11", self.controller.quartz))
            self.assertIsNone(bridge_module.desktop_mac.display_index_for_id("99", self.controller.quartz))
            self.assertIsNone(bridge_module.desktop_mac.display_index_for_id("042", self.controller.quartz))

    def test_headless_crossing_ignores_notch_strip_and_maps_offset_from_safe_viewport(self):
        peer = protocol.id_text(PEER_ID)
        route = {
            "zone": {"peer": peer, "kind": "edge", "display": "0", "side": "right",
                     "target_display": "remote", "target_side": "left",
                     "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]},
            "overlay_lease": {"viewer_output": "0", "safe_bounds": (0, 1149, 1728, 1085)},
        }
        self.controller.cfg.crossing["resistance_px"] = 0
        self.controller._headless_route = route
        self.controller._headless_runtime = mock.Mock()
        caps = {"headless_display_v1", "display_peer_v1", "displays"}
        self.controller._peers_up[peer] = SimpleNamespace(
            live=lambda: True, peer_locked=False, caps=caps, _own_caps=caps)
        event = {"location": (1727, 1120), FakeQuartz.kCGMouseEventDeltaX: 5,
                 FakeQuartz.kCGMouseEventDeltaY: 0}
        with (mock.patch.object(self.controller, "_current_displays",
                                return_value=[(0, 1117, 1728, 2234)]),
              mock.patch.object(self.controller, "_current_desktop_bounds",
                                return_value=(0, 1117, 1728, 2234)),
              mock.patch.object(self.controller, "refresh_display_peers",
                                return_value={"routes": [], "inactive": {}}),
              mock.patch.object(self.controller, "_display_peer_ready", return_value=False),
              mock.patch.object(self.controller, "_ready", return_value=True),
              mock.patch.object(self.controller, "_crossing_ready", return_value=True),
              mock.patch.object(type(self.controller), "input_ready", new_callable=mock.PropertyMock,
                                return_value=True),
              mock.patch.object(self.controller, "_warp_cursor_to"),
              mock.patch.object(self.controller, "_notify_crossing")):
            self.assertFalse(self.controller._handle_display_peer_mouse(
                FakeQuartz.kCGEventMouseMoved, event))
            self.controller._headless_runtime.close.assert_not_called()
            event["location"] = (1727, 1691)
            self.assertTrue(self.controller._handle_display_peer_mouse(
                FakeQuartz.kCGEventMouseMoved, event))
        self.controller._headless_runtime.close.assert_called_once_with("return")

    @mock.patch.object(bridge_module.feature_flags, "HEADLESS_ENABLED", True)
    def test_approved_route_begins_on_exact_output_routes_input_and_stops_safely(self):
        runtime = Runtime()
        peer = protocol.id_text(PEER_ID)
        route = {
            "zone": {"peer": peer, "display": "0", "side": "right", "target_display": "remote"},
            "overlay_lease": {"viewer_output": "0", "safe_bounds": (0, 0, 1920, 1080)},
        }
        offer = {"type": "headless_offer"}
        with mock.patch.object(self.controller, "refresh_display_peers",
                               return_value={"routes": [], "inactive": {}}):
            self.assertTrue(self.controller.install_headless_viewer(
                runtime, route=route, offer=offer, reciprocal_accepted=True))
        self.assertFalse(self.controller.install_headless_viewer(Runtime()))

        bounds = SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                 size=SimpleNamespace(width=1920, height=1080))
        frame = SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                size=SimpleNamespace(width=1920, height=1080))
        screen = SimpleNamespace(deviceDescription=lambda: {"NSScreenNumber": 42}, frame=lambda: frame,
                                 safeAreaInsets=lambda: SimpleNamespace(top=0, left=0, bottom=0, right=0))
        appkit = SimpleNamespace(NSScreen=SimpleNamespace(screens=lambda: [screen]))
        with (mock.patch.object(bridge_module.desktop_mac, "display_ids", return_value=[42]),
              mock.patch.dict("sys.modules", {"AppKit": appkit}),
              mock.patch.object(self.controller.quartz, "CGDisplayIsActive",
                                return_value=True, create=True),
              mock.patch.object(self.controller.quartz, "CGDisplayPixelsWide",
                                return_value=1920, create=True),
              mock.patch.object(self.controller.quartz, "CGDisplayPixelsHigh",
                                return_value=1080, create=True),
              mock.patch.object(self.controller.quartz, "CGDisplayBounds",
                                return_value=bounds, create=True)):
            self.assertTrue(self.controller._begin_headless(route, 0.5, (99, 50)))

        self.assertEqual(len(runtime.begins), 1)
        self.assertEqual(runtime.begins[0][2]["output"]["display_id"], 42)
        self.assertEqual(runtime.begins[0][2]["output"]["width"], 1920)
        message = {"type": protocol.MSG_KEYDOWN, "data": {"key": "a"}}
        self.controller._process_outbound(message)
        self.assertEqual(runtime.inputs, [message])
        self.controller.stop()
        self.assertEqual(runtime.emergencies, ["stopped"])
        self.assertIsNone(self.controller._headless_runtime)


if __name__ == "__main__":
    unittest.main()
