"""Exercise the real platform decisions through AST, without importing GUI modules."""

import logging
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from core import crossing_gate, crossing_resistance, feature_flags, local_screens, return_edge, screen_options
from core.tests.app_methods import load_methods
from core.tests.test_mobile_pairing_config import selected_nodes
from mac_app.crossing import CrossingEngine, Ways


MONITORS = [return_edge.Rect(0, 0, 100, 100), return_edge.Rect(100, 0, 100, 100)]


class LocalScreenPlatformDecisions(unittest.TestCase):
    def mac(self, **settings):
        controller_type = load_methods("mac_app/bridge.py", "KVMController",
                                       ["_handle_local_mouse", "_reset_local_screens", "_handle_display_peer_mouse",
                                        "_edge_notch_return", "_modifier_crossing_held", "_drag19_trace_gate", "_log_app_hold"],
                                       dict(return_edge=return_edge, feature_flags=feature_flags,
                                            crossing_resistance=crossing_resistance, screen_options=screen_options,
                                            crossing_gate=crossing_gate, CROSSING_RETRY_SECONDS=5,
                                            APP_HOLD_LOG_SECONDS=60.0))
        controller = controller_type()
        controller_type.crossing_held = property(lambda app: app.crossing_paused)
        controller_type.app_hold = lambda app: ("full_screen", app.full_screen_app) if app.full_screen_app else None
        self.positions = []
        controller.clock = lambda: 10.0
        controller._drag19_trace_until = 0.0
        controller.home_hold = SimpleNamespace(blocks=lambda now: False)
        controller.crossing = SimpleNamespace(armed=False, reset=lambda: None, peers=[])
        controller.local_screens = local_screens.LocalScreens(controller.clock)
        controller._local_screens_pointer = None
        controller._local_screens_monitors = None
        controller._modifier_crossing_held = lambda _event: False
        controller._crossing_failed = False
        controller._crossing_failed_at = 0
        controller._waiting_for_interior_motion = False
        controller._explain_edge = lambda *args, **kwargs: None
        controller._cursor_read_error_logged = False
        controller.crossing_paused = False
        controller.drawing_hold = False
        controller.full_screen_app = None
        controller._full_screen_app = None
        controller.redirecting = False
        controller.receiving = False
        controller.book = SimpleNamespace(lock=threading.RLock(), _load=lambda: {})
        controller._headless_pending = controller._headless_route = None
        controller._display_peer_result = {"routes": [], "inactive": {}}
        controller.responder = None
        controller.owner = SimpleNamespace(input_mode="both", on=None, away=False)
        controller.cfg = SimpleNamespace(crossing_modifier="", crossing={"resistance_px": 20, **settings})
        controller.translator = SimpleNamespace(movement_event_types={1})
        controller.quartz = SimpleNamespace(CGEventGetLocation=lambda event: event["point"],
                                            CGEventGetDoubleValueField=lambda event, field: event[field],
                                            kCGEventMouseMoved=1,
                                            kCGMouseEventDeltaX="dx", kCGMouseEventDeltaY="dy")
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 0, 200, 100)]
        controller._warp_cursor_to = lambda position: self.positions.append(position)
        controller.on_local_screens = None
        controller.local_actions = SimpleNamespace(enabled=False, cancel=lambda: None)
        controller.logger = logging.getLogger(__name__)
        return controller

    def test_mac_unpaired_first_move_holds_then_crosses_without_redirecting(self):
        controller = self.mac(own_screens_resistance=True)
        self.assertIsNone(controller._handle_local_mouse(1, dict(point=(105, 50), dx=10, dy=0)))
        self.assertEqual(self.positions[-1], (99, 50))
        self.assertIsNone(controller._handle_local_mouse(1, dict(point=(129, 50), dx=30, dy=0)))
        self.assertGreaterEqual(self.positions[-1][0], 104)
        self.assertFalse(controller.redirecting)

    def test_mac_zero_resistance_passes_without_warp_and_nonzero_maps_unequal_screens(self):
        controller = self.mac(own_screens_resistance=True)
        controller.cfg.crossing["resistance_px"] = 0
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 0, 200, 200)]
        event = dict(point=(105, 25), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, event), event)
        self.assertEqual(self.positions, [])

        # With non-zero resistance, breakthrough still maps proportionally onto the taller display.
        controller.cfg.crossing["resistance_px"] = 5
        controller._local_screens_pointer = None
        self.assertIsNone(controller._handle_local_mouse(1, dict(point=(105, 25), dx=10, dy=0)))
        self.assertEqual(self.positions[-1], (105, 50))

    def test_mac_per_seam_zero_and_own_screens_toggle_pass_without_warp_with_peer_present(self):
        # Reporter layout: Mac Retina (1440x900) + external QG241Y (1920x1080), peer to the left.
        controller = self.mac(
            resistance_px=120,
            own_screens_resistance=False,
            own_screens_drag_bypass=True,
            crossing_resistance={"same": False, "distances": {crossing_resistance.pair("0", "", "1"): 0}},
        )
        controller._current_displays = lambda: [(0, 0, 1440, 900), (1440, 0, 3360, 1080)]
        controller._current_desktop_bounds = lambda: (0, 0, 3360, 1080)
        controller.notch_range = None
        controller._crossing_ready = lambda peer: True
        controller.crossing = CrossingEngine(resistance_px=120, ways=[
            Ways("ubuntu-peer", frozenset({"edge"}), "left", frozenset(), "top_left",
                 "0", "0", "right", (0, 1), (0, 1))])
        callbacks = []
        controller.on_local_screens = lambda *args: callbacks.append(args)

        # Sliding across the Mac's own display seam at 0 px passes untouched: no warp, no callback.
        event = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, event), event)
        self.assertEqual(self.positions, [])
        self.assertEqual(callbacks, [])

        controller.cfg.crossing["own_screens_resistance"] = True
        controller.cfg.crossing[crossing_resistance.KEY] = {"same": True, "distances": {}}
        controller.cfg.crossing["resistance_px"] = 0
        controller._local_screens_pointer = None
        event2 = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, event2), event2)
        self.assertEqual(self.positions, [])
        self.assertEqual(callbacks, [])
        controller.cfg.crossing["resistance_px"] = 120

        controller.cfg.crossing[crossing_resistance.KEY] = {
            "same": False, "distances": {crossing_resistance.pair("0", "", "1"): 80},
        }
        controller.cfg.crossing["own_screens_resistance"] = False
        controller._local_screens_pointer = None
        event3 = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, event3), event3)
        self.assertEqual(self.positions, [])
        self.assertEqual(callbacks, [])
        controller.cfg.crossing["own_screens_resistance"] = True
        controller._local_screens_pointer = None
        self.assertIsNone(controller._handle_local_mouse(1, dict(point=(1445, 450), dx=10, dy=0)))
        self.assertEqual(self.positions[-1], (1439, 450))
        self.assertEqual(len(callbacks), 1)

        # Dragging across that 80 px seam with bypass ON passes untouched; bypass OFF holds.
        controller.translator = SimpleNamespace(movement_event_types={1, 2})
        controller.local_screens.reset()
        controller._local_screens_pointer = None
        drag_event = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(2, drag_event), drag_event)
        controller.cfg.crossing["own_screens_drag_bypass"] = False
        controller._local_screens_pointer = None
        self.assertIsNone(controller._handle_local_mouse(2, dict(point=(1445, 450), dx=10, dy=0)))

    SEAM = crossing_resistance.pair("0", "", "1")
    MAPS = (("same on", {"same": True, "distances": {}}),
            ("same off, seam set", {"same": False, "distances": {SEAM: 60}}),
            ("same off, seam unset", {"same": False, "distances": {}}))

    def test_mac_own_screens_switch_off_or_missing_means_no_resistance_at_all(self):
        for stored in ("missing", False):
            for name, overrides in self.MAPS:
                with self.subTest(stored=stored, map=name):
                    settings = {"resistance_px": 120, crossing_resistance.KEY: overrides}
                    if stored != "missing":
                        settings["own_screens_resistance"] = stored
                    controller = self.mac(**settings)
                    callbacks = []
                    controller.on_local_screens = lambda *args: callbacks.append(args)
                    for dx in (1, 10, 400):
                        controller._local_screens_pointer = None
                        event = dict(point=(99 + dx, 50), dx=dx, dy=0)
                        self.assertIs(controller._handle_local_mouse(1, event), event)
                    self.assertEqual(self.positions, [])
                    self.assertEqual(callbacks, [])

    def test_mac_own_screens_switch_on_uses_the_distance_the_user_set(self):
        for name, overrides, distance in (("same on", {"same": True, "distances": {}}, 120),
                                          ("same off, seam set", {"same": False, "distances": {self.SEAM: 60}}, 60),
                                          ("same off, seam unset", {"same": False, "distances": {}}, 120)):
            with self.subTest(map=name):
                controller = self.mac(resistance_px=120, own_screens_resistance=True,
                                      **{crossing_resistance.KEY: overrides})
                callbacks = []
                controller.on_local_screens = lambda *args: callbacks.append(args)
                self.assertIsNone(controller._handle_local_mouse(
                    1, dict(point=(98 + distance, 50), dx=distance - 1, dy=0)))
                self.assertEqual(self.positions[-1], (99, 50))
                self.assertEqual(callbacks[-1][0], return_edge.HOLD)
                self.assertEqual(callbacks[-1][4], distance)
                self.assertIsNone(controller._handle_local_mouse(1, dict(point=(101, 50), dx=2, dy=0)))
                self.assertGreaterEqual(self.positions[-1][0], 100)
                self.assertEqual(callbacks[-1][0], return_edge.CROSS)

    def test_mac_own_screens_switch_applies_live_without_rebuilding_anything(self):
        controller = self.mac(resistance_px=120)
        tracker = controller.local_screens

        def push():
            controller._local_screens_pointer = None
            controller.local_screens.reset()
            event = dict(point=(109, 50), dx=10, dy=0)
            return controller._handle_local_mouse(1, event) is None

        self.assertFalse(push())
        controller.cfg.crossing["own_screens_resistance"] = True
        self.assertTrue(push())
        controller.cfg.crossing["own_screens_resistance"] = False
        self.assertFalse(push())
        self.assertIs(controller.local_screens, tracker)

    def test_mac_own_screens_switch_leaves_a_crossing_to_another_computer_unchanged(self):
        def run(**settings):
            controller = self.mac(resistance_px=40, **settings)
            controller._current_desktop_bounds = lambda: (0, 0, 200, 100)
            controller.notch_range = None
            controller._crossing_ready = lambda peer: True
            controller.crossing = CrossingEngine(resistance_px=40, ways=[
                Ways("peer", frozenset({"edge"}), "right", frozenset(), "top_right",
                     "1", "remote", "left", (0, 1), (0, 1))])
            transfers = []
            controller._zone_peer = lambda step: step.peer
            controller.set_redirecting = lambda *args, **kwargs: transfers.append(kwargs) or True
            controller._notify_crossing = lambda *args: None
            controller._crossing_feedback = lambda *args, **kwargs: None
            passed = []
            for _ in range(8):
                event = dict(point=(199, 50), dx=10, dy=0)
                passed.append(controller._handle_local_mouse(1, event) is event)
                if transfers:
                    break
            return passed, len(transfers), list(self.positions)

        missing = run()
        self.assertEqual(missing[1], 1, "the paired computer was never reached")
        self.assertGreater(len(missing[0]), 1, "the paired computer's edge gave no resistance")
        self.assertEqual(run(own_screens_resistance=False), missing)
        self.assertEqual(run(own_screens_resistance=True), missing)

    def test_mac_configured_crossing_takes_precedence_over_local_mapping(self):
        controller = self.mac()
        controller.cfg.crossing["resistance_px"] = 0
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 0, 200, 200)]
        controller._current_desktop_bounds = lambda: (0, 0, 200, 200)
        controller.notch_range = None
        controller._crossing_ready = lambda peer: True
        controller.crossing = CrossingEngine(resistance_px=0, ways=[
            Ways("peer", frozenset({"edge"}), "right", frozenset(), "top_right",
                 "0", "remote", "left", (0, 1), (.2, .8))])
        transfers = []
        controller._zone_peer = lambda step: step.peer
        controller.set_redirecting = lambda *args, **kwargs: transfers.append(kwargs) or True
        controller._notify_crossing = lambda *args: None
        event = dict(point=(105, 25), dx=10, dy=0)
        self.assertIsNone(controller._handle_local_mouse(1, event))
        self.assertEqual(self.positions, [])
        self.assertEqual(transfers[0]["display"], "remote")
        self.assertAlmostEqual(transfers[0]["offset"], .2 + .6 * (25 / 99), places=4)

    def test_mac_local_warp_replaces_stale_crossing_motion_history(self):
        controller = self.mac(own_screens_resistance=True)
        controller.cfg.crossing["resistance_px"] = 5
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 0, 200, 200)]
        controller._current_desktop_bounds = lambda: (0, 0, 200, 200)
        controller.notch_range = None
        controller._crossing_ready = lambda peer: True
        controller.crossing = CrossingEngine(resistance_px=0, ways=[
            Ways("peer", frozenset({"edge"}), "right", frozenset(), "top_right",
                 "0", "remote", "left", (.5, .7), (0, 1))])
        controller.crossing._last_x, controller.crossing._last_y = (95, 60)
        self.assertIsNone(controller._handle_local_mouse(1, dict(point=(105, 10), dx=10, dy=0)))
        self.assertEqual(self.positions[-1], (105, 20))
        self.assertEqual((controller.crossing._last_x, controller.crossing._last_y), (105, 20))
        event = dict(point=(115, 20), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, event), event)
        self.assertFalse(controller._crossing_failed)

    def test_mac_full_screen_hold_works_when_resistance_is_disabled(self):
        controller = self.mac(own_screens_hold_full_screen=True)
        controller.cfg.crossing["resistance_px"] = 0
        controller._full_screen_app = "Synthetic full-screen app"
        event = dict(point=(105, 50), dx=10, dy=0)
        self.assertIsNone(controller._handle_local_mouse(1, event))
        self.assertEqual(self.positions, [(99, 50)])

    def test_mac_paused_local_seam_passes_the_original_event(self):
        controller = self.mac()
        controller.crossing_paused = True
        event = dict(point=(105, 50), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, event), event)
        self.assertEqual(self.positions, [])

    def test_mac_split_session_keeps_local_pointer_free_at_own_screen_seam(self):
        for receiving in (False, True):
            with self.subTest(receiving=receiving):
                controller = self.mac()
                controller.receiving = receiving
                controller.redirecting = not receiving
                controller.owner.input_mode = "keyboard"
                controller.responder = SimpleNamespace(split_inputs=True)
                event = dict(point=(105, 50), dx=200, dy=0)
                self.assertIs(controller._handle_local_mouse(1, event), event)
                self.assertEqual(self.positions, [])

    def qt(self, **settings):
        sender_type = load_methods("win_app/sender.py", "LinkSender",
                                   ["_press_local_screens", "_setting", "_crossing_distance", "_resistance"],
                                   dict(crossing_resistance=crossing_resistance, screen_options=screen_options,
                                        return_edge=return_edge, LOGGER=logging.getLogger(__name__)))
        sender = sender_type()
        sender_type.crossing_held = property(lambda app: app.crossing_paused)
        self.positions = []
        sender._config = SimpleNamespace(**{"crossing_resistance_px": 20,
                                            "own_screens_hold_full_screen": False, **settings})
        sender.crossing_paused = False
        sender._local_full_screen_active = False
        sender._local_screens = local_screens.LocalScreens(lambda: 10.0)
        sender._cached_monitors = lambda: MONITORS
        sender._desktop_module = lambda: SimpleNamespace(
            set_cursor_position=lambda x, y: self.positions.append((x, y)))
        sender._own_screens_pressure_callback = None
        return sender

    def test_qt_unpaired_motion_holds_and_lands_locally(self):
        sender = self.qt(own_screens_resistance=True)
        self.assertTrue(sender._press_local_screens(10, 0, (95, 50)))
        self.assertEqual(self.positions[-1], (99, 50))
        self.assertTrue(sender._press_local_screens(30, 0, (99, 50)))
        self.assertGreaterEqual(self.positions[-1][0], 104)

    def test_qt_zero_resistance_passes_without_warp_and_nonzero_maps_unequal_screens(self):
        sender = self.qt(own_screens_resistance=True)
        sender._config.crossing_resistance_px = 0
        sender._cached_monitors = lambda: [MONITORS[0], return_edge.Rect(100, 0, 100, 200)]
        self.assertFalse(sender._press_local_screens(10, 0, (95, 25)))
        self.assertEqual(self.positions, [])

        sender._config.crossing_resistance_px = 5
        self.assertTrue(sender._press_local_screens(10, 0, (95, 25)))
        self.assertEqual(self.positions[-1], (105, 50))

    def test_qt_own_screens_switch_off_or_missing_means_no_resistance_at_all(self):
        for stored in ("missing", False):
            for name, overrides in self.MAPS:
                with self.subTest(stored=stored, map=name):
                    settings = dict(crossing_resistance_px=120, crossing_resistance=overrides)
                    if stored != "missing":
                        settings["own_screens_resistance"] = stored
                    sender = self.qt(**settings)
                    sender._cached_display_map = lambda: {}
                    pressure = []
                    sender._own_screens_pressure_callback = lambda *args: pressure.append(args)
                    for dx in (1, 10, 400):
                        self.assertFalse(sender._press_local_screens(dx, 0, (99, 50)))
                    self.assertEqual(self.positions, [])
                    self.assertTrue(all(args[1] == 0.0 and args[2] is False for args in pressure))

    def test_qt_own_screens_switch_on_uses_the_distance_the_user_set(self):
        for name, overrides, distance in (("same on", {"same": True, "distances": {}}, 120),
                                          ("same off, seam set", {"same": False, "distances": {self.SEAM: 60}}, 60),
                                          ("same off, seam unset", {"same": False, "distances": {}}, 120)):
            with self.subTest(map=name):
                sender = self.qt(crossing_resistance_px=120, own_screens_resistance=True,
                                 crossing_resistance=overrides)
                sender._cached_display_map = lambda: {"0": MONITORS[0], "1": MONITORS[1]}
                self.assertTrue(sender._press_local_screens(distance - 1, 0, (99, 50)))
                self.assertEqual(self.positions[-1], (99, 50))
                self.assertTrue(sender._press_local_screens(2, 0, (99, 50)))
                self.assertGreaterEqual(self.positions[-1][0], 100)

    def test_qt_own_screens_switch_applies_live_without_rebuilding_anything(self):
        sender = self.qt(crossing_resistance_px=120)
        tracker = sender._local_screens

        def push():
            sender._local_screens.reset()
            return sender._press_local_screens(10, 0, (99, 50))

        self.assertFalse(push())
        sender._config.own_screens_resistance = True
        self.assertTrue(push())
        sender._config.own_screens_resistance = False
        self.assertFalse(push())
        self.assertIs(sender._local_screens, tracker)

    def test_qt_own_screens_switch_leaves_a_crossing_to_another_computer_unchanged(self):
        peer = "peer-id"
        outward = crossing_resistance.pair("1", peer, "0")
        for name, overrides, expected in (("same on", {"same": True, "distances": {outward: 72}}, 120),
                                          ("same off", {"same": False, "distances": {outward: 72, self.SEAM: 60}}, 72)):
            for stored in ("missing", False, True):
                with self.subTest(map=name, stored=stored):
                    settings = dict(crossing_resistance_px=120, crossing_resistance=overrides)
                    if stored != "missing":
                        settings["own_screens_resistance"] = stored
                    sender = self.qt(**settings)
                    self.assertEqual(sender._crossing_distance("1", peer, "0"), expected)
                    self.assertEqual(sender._resistance(), 120)

    def test_qt_configured_crossing_reserves_the_seam_before_local_mapping(self):
        reserved = selected_nodes("win_app/capture_win.py", ("reserved_seam_position",), {})
        sender_type = load_methods("win_app/sender.py", "LinkSender", ["on_own_screen_motion"], {})
        sender = sender_type()
        sender.redirecting = False
        sender.local_actions = None
        sender._buttons_held = set()
        sender._refresh_display_peers = lambda: None
        source = return_edge.Rect(0, 0, 100, 100)
        sender._cached_display_map = lambda: {"0": source}
        model = return_edge.ReturnEdge("right", 2000, display="0", target_span=(.2, .8))
        sender._display_peer_models = []
        sender.zone_models = lambda: [model]
        positions = []
        sender._desktop_module = lambda: SimpleNamespace(set_cursor_position=lambda *point: positions.append(point))
        sender._press_local_screens = mock.Mock(return_value=False)
        with mock.patch.dict("sys.modules", {"capture_win": SimpleNamespace(**reserved)}):
            self.assertTrue(sender.on_own_screen_motion(10, 0, (95, 25)))
        self.assertEqual(positions, [(99, 25)])
        sender._press_local_screens.assert_not_called()

    def test_qt_blocked_drag_does_not_reserve_an_ordinary_crossing(self):
        reserved = selected_nodes("win_app/capture_win.py", ("reserved_seam_position",), {})
        sender_type = load_methods("win_app/sender.py", "LinkSender", ["on_own_screen_motion"], {})
        sender = sender_type()
        sender.redirecting = False
        sender.local_actions = None
        sender._buttons_held = {"left"}
        sender._setting = lambda key, default: True
        sender._still_dragging = lambda: True
        sender._refresh_display_peers = lambda: None
        source = return_edge.Rect(0, 0, 100, 100)
        sender._cached_display_map = lambda: {"0": source}
        model = return_edge.ReturnEdge("right", 2000, display="0")
        sender._display_peer_models = []
        sender.zone_models = lambda: [model]
        positions = []
        sender._desktop_module = lambda: SimpleNamespace(set_cursor_position=lambda *point: positions.append(point))
        sender._press_local_screens = mock.Mock(return_value=False)
        with mock.patch.dict("sys.modules", {"capture_win": SimpleNamespace(**reserved)}):
            self.assertFalse(sender.on_own_screen_motion(10, 0, (95, 25)))
            self.assertEqual(positions, [])
            sender.file_drag = SimpleNamespace(capture=lambda: True)
            self.assertTrue(sender.on_own_screen_motion(10, 0, (95, 25)))
            self.assertEqual(positions, [(99, 25)])

    def test_corner_mapping_reserves_both_walls(self):
        reserved = selected_nodes("win_app/capture_win.py", ("reserved_seam_position",), {})
        source = return_edge.Rect(0, 0, 100, 100)
        for corner in return_edge.CORNERS:
            vertical, horizontal = corner.split("_")
            x, dx = (4, -10) if horizontal == "left" else (95, 10)
            y, dy = (4, -10) if vertical == "top" else (95, 10)
            model = return_edge.CornerPush(corner, horizontal, display="0")
            for delta, expected in (((dx, 0), (0 if dx < 0 else 99, y)),
                                    ((0, dy), (x, 0 if dy < 0 else 99))):
                with self.subTest(corner=corner, delta=delta):
                    held = reserved["reserved_seam_position"]((x, y), (x + delta[0], y + delta[1]),
                                                               {"0": source}, [model])
                    self.assertEqual(held, expected)

    def test_qt_unpaired_multiscreen_mapping_starts_capture_except_on_wayland(self):
        for wayland in (False, True):
            with self.subTest(wayland=wayland):
                window_type = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_needs_capture"],
                    dict(platform_parts=SimpleNamespace(WAYLAND=wayland),
                         QApplication=SimpleNamespace(screens=lambda: [object(), object()])))
                window = window_type()
                window._config = SimpleNamespace(crossing_resistance_px=0,
                    own_screens_hold_full_screen=False, virtual_desktops={})
                window._any_send = lambda: False
                self.assertEqual(window._needs_capture(), not wayland)

    def test_qt_hotplug_rechecks_capture_without_a_peer(self):
        window_type = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_displays_changed"], {})
        window = window_type()
        window.local_actions = SimpleNamespace(cancel=lambda: None)
        window._refresh_own_displays = window._reconcile_displays = lambda: None
        window._config = object()
        events = []
        window._start_sending = lambda config: events.append("start")
        window._stop_sending = lambda: events.append("stop")
        for needed in (True, False):
            window._needs_capture = lambda: needed
            window._displays_changed()
        self.assertEqual(events, ["start", "stop"])

    def test_qt_hold_is_independent_of_resistance_and_pause_bypasses_it(self):
        sender = self.qt()
        sender._config.crossing_resistance_px = 0
        sender._config.own_screens_hold_full_screen = True
        sender._local_full_screen_active = True
        self.assertTrue(sender._press_local_screens(200, 0, (99, 50)))
        self.assertEqual(self.positions[-1], (99, 50))
        sender.crossing_paused = True
        self.assertFalse(sender._press_local_screens(200, 0, (99, 50)))

    def test_windows_hook_uses_tracked_point_even_when_cursor_already_moved(self):
        sender = self.qt(own_screens_resistance=True)
        cursor = [105, 50]
        sender._desktop_module = lambda: SimpleNamespace(
            set_cursor_position=lambda x, y: cursor.__setitem__(slice(None), [x, y]))

        def read_cursor(point):
            point.x, point.y = cursor
            return True

        hook_type = load_methods("win_app/capture_win.py", "Hooks", ["_mouse_proc"], dict(
            HC_ACTION=0, WM_MOUSEMOVE=512, LLMHF_INJECTED=1, INJECTED_MARK=123, RIG_POINTER_MARK=None, RESERVED_TEST_MOUSE_TAG=124,
            POINT=lambda: SimpleNamespace(x=0, y=0), MSLLHOOKSTRUCT=object,
            ctypes=SimpleNamespace(cast=lambda event, kind: SimpleNamespace(contents=event),
                                   POINTER=lambda kind: kind, byref=lambda point: point),
            user32=SimpleNamespace(GetCursorPos=read_cursor, CallNextHookEx=lambda *args: 0),
            LOGGER=logging.getLogger(__name__)))
        hook = hook_type()
        hook._touchpad = None
        hook._last_mouse_point = (95, 50)
        hook._on_mouse = lambda *args: False
        hook._on_seam = None
        hook._on_own_motion = lambda dx, dy, before: sender._press_local_screens(dx, dy, before)
        event = SimpleNamespace(flags=0, dwExtraInfo=0, pt=SimpleNamespace(x=105, y=50), mouseData=0)
        self.assertEqual(hook._mouse_proc(0, 512, event), 1)
        self.assertEqual(cursor, [99, 50])
        self.assertEqual(hook._last_mouse_point, (99, 50))
        event.pt.x = 129
        cursor[0] = 129
        self.assertEqual(hook._mouse_proc(0, 512, event), 1)
        self.assertGreaterEqual(cursor[0], 104)

        event.flags = 1
        event.pt.x = 20
        cursor[0] = 20
        self.assertEqual(hook._mouse_proc(0, 512, event), 0)
        self.assertEqual(hook._last_mouse_point, (20, 50))

    def test_qt_local_only_settings_start_hooks_without_any_peer(self):
        window_type = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                                  ["_needs_capture", "_start_sending"],
                                  dict(Config=object, platform_parts=SimpleNamespace(WAYLAND=False),
                                       QApplication=SimpleNamespace(screens=lambda: MONITORS),
                                       LOGGER=logging.getLogger(__name__)))
        window = window_type()
        window._config = SimpleNamespace(crossing_resistance_px=20, own_screens_hold_full_screen=False,
                                         portal_peek_enabled=False)
        window._any_send = lambda: False
        window._configure_trigger = lambda config: None
        window._configure_shake = lambda: None
        events = []
        window.portal_feature = SimpleNamespace(runtime=SimpleNamespace(
            set_enabled=lambda enabled: events.append(('portal', enabled))))
        window.hooks = SimpleNamespace(start=lambda: events.append("hooks"))
        window.sender = SimpleNamespace(start=lambda config: events.append("sender"))
        window._start_sending(window._config)
        self.assertEqual(events, [('portal', False), "hooks", "sender"])
